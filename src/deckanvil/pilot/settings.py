"""LLM 駕駛設定：存在 data/pilot-settings.json 的多組設定（profile），以及模型清單、憑證狀態、測試。

網頁的「設定」分頁讀寫這裡。Claude、ChatGPT、Gemini 的 API key 可以從網頁貼上，但只會進系統的密碼庫（apikeys.py），
不寫進這裡的設定檔，也不會再傳回網頁：這裡只回報有沒有存。Claude 還可以用環境變數 ANTHROPIC_API_KEY 或
`ant auth login`。OpenAI 相容伺服器（自己填位址）不送 API key（見 openai_compat）。
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from ..programs import which
from ..fileio import write_atomic
from . import apikeys, openai_compat, platforms
from .backends import PRICES, Backend, ClaudeBackend, OllamaBackend, OpenAICompatBackend, PlatformBackend
from .bridge import describe_choice
from .sample import SAMPLE_HELLO, SAMPLE_REQUEST, SAMPLE_EXPECTED

BACKENDS = ("ollama", "openai", *platforms.CLOUD)
EFFORTS = ("low", "medium", "high", "xhigh", "max")
CLAUDE_MODELS = [
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5（預設，速度與品質平衡）"},
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5（最強，約 2 倍價格）"},
    {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5（最便宜、最快）"},
]
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_BASE_URL = openai_compat.DEFAULT_BASE_URL
DEFAULT_TIMEOUT = {"ollama": 300, "openai": 300, "claude": 120, "chatgpt": 180, "gemini": 180}

# 停點：拿到優先權時要不要問 LLM。格式見 tools/agent-pilot 的 StopPoints.java：
# own:階段／opp:階段（堆疊是空的、自己／對手回合的這個步驟）、stack:opp／stack:own（回應對手／自己的咒語）、all。
# 不管哪個等級，除了「讓過」沒有其他合法動作時都不會問；調度、宣告攻擊、宣告阻擋每次都會問。
_MINIMAL = ["own:MAIN1", "own:MAIN2", "own:COMBAT_DECLARE_BLOCKERS",
            "opp:COMBAT_DECLARE_BLOCKERS", "opp:END_OF_TURN", "stack:opp"]
_STANDARD = _MINIMAL + ["own:COMBAT_BEGIN", "own:COMBAT_DECLARE_ATTACKERS",
                        "opp:UPKEEP", "opp:COMBAT_BEGIN", "opp:COMBAT_DECLARE_ATTACKERS"]
STOP_LEVELS = [
    {"id": "minimal", "label": "精簡", "points": _MINIMAL,
     "description": "只在最常用的時點問：自己的主要階段、雙方阻擋之後、對手回合結束、對手施放咒語或起動異能時。決策最少、最快。"},
    {"id": "standard", "label": "加強", "points": _STANDARD,
     "description": "再加上戰鬥前後和對手的維持步驟：可以在對手攻擊前橫置生物、對攻擊中的生物用移除，自己攻擊前先處理阻擋者。決策次數約為精簡的 1.5 倍。"},
    {"id": "full", "label": "完整", "points": ["all"],
     "description": "每次拿到優先權都問，包括抽牌步驟、戰鬥傷害、回應自己的咒語。所有合法的時機都用得到，決策次數約為精簡的 2.5～3 倍。"},
]
STOP_LEVEL_IDS = tuple(x["id"] for x in STOP_LEVELS)
DEFAULT_STOPS = "minimal"
# 打牌指示最多幾個字，超過就不給存。真正放得下多少看模型的 context，開局時算（Backend._system_parts）
MAX_INSTRUCTIONS = 40_000
# 給網頁顯示的停點名稱
STOP_POINT_LABELS = {
    "own:UPKEEP": "自己的維持步驟", "own:DRAW": "自己的抽牌步驟", "own:MAIN1": "自己的主要階段 1",
    "own:COMBAT_BEGIN": "自己的戰鬥開始", "own:COMBAT_DECLARE_ATTACKERS": "自己宣告攻擊之後",
    "own:COMBAT_DECLARE_BLOCKERS": "對手宣告阻擋之後（自己的回合）", "own:COMBAT_DAMAGE": "自己回合的戰鬥傷害",
    "own:COMBAT_END": "自己的戰鬥結束", "own:MAIN2": "自己的主要階段 2", "own:END_OF_TURN": "自己的結束步驟",
    "opp:UPKEEP": "對手的維持步驟", "opp:DRAW": "對手的抽牌步驟", "opp:MAIN1": "對手的主要階段",
    "opp:COMBAT_BEGIN": "對手的戰鬥開始（攻擊前）", "opp:COMBAT_DECLARE_ATTACKERS": "對手宣告攻擊之後",
    "opp:COMBAT_DECLARE_BLOCKERS": "自己宣告阻擋之後（對手的回合）", "opp:COMBAT_DAMAGE": "對手回合的戰鬥傷害",
    "opp:END_OF_TURN": "對手的結束步驟", "stack:opp": "對手施放咒語或起動異能時（回應）",
    "stack:own": "自己的咒語還在堆疊上時", "all": "每次拿到優先權",
}


# 選填的開關，打開才會出現在設定和紀錄裡：keep_prompts 把送出的 prompt 原文存進訓練檔，
# hide_opponent 讓模型看不到對手的牌組名稱、身分、玩家名稱。網頁的設定表單沒有，從網頁存檔時會留著
SWITCHES = ("keep_prompts", "hide_opponent", "tactics")


def switches(x: dict, name: str) -> dict:
    for k in SWITCHES:
        if x.get(k) is not None and not isinstance(x[k], bool):
            raise SettingsError(f"「{name}」的 {k} 要是 true 或 false")
    # cheatsheet（賽前筆記）預設開，所以不寫、true、false 三種都有意思：不寫是有筆記就用，true 是找不到時要提醒
    sheet = x.get("cheatsheet")
    if sheet is not None and not isinstance(sheet, bool):
        raise SettingsError(f"「{name}」的 cheatsheet 要是 true 或 false")
    return {**{k: True for k in SWITCHES if x.get(k)}, **({} if sheet is None else {"cheatsheet": sheet})}


def stop_points(level: str) -> list[str]:
    for x in STOP_LEVELS:
        if x["id"] == level:
            return list(x["points"])
    raise SettingsError(f"不認得的停點等級：{level}（可用 {'、'.join(STOP_LEVEL_IDS)}）")

DEFAULT_PROFILES = [
    {"id": "ollama-gemma4-26b", "name": "本機 gemma4:26b", "backend": "ollama", "model": "gemma4:26b",
     "effort": "medium", "num_ctx": 16384, "timeout": 300, "ollama_host": DEFAULT_OLLAMA_HOST, "instructions": ""},
    {"id": "claude-sonnet", "name": "Claude Sonnet 5.5", "backend": "claude", "model": "claude-sonnet-5-5",
     "effort": "medium", "num_ctx": 16384, "timeout": 120, "ollama_host": DEFAULT_OLLAMA_HOST, "instructions": ""},
]


class SettingsError(ValueError):
    pass


# 選填、只有 openai 後端有的欄位：原樣放進每個請求。沒填就不送（用伺服器的預設），也不會出現在設定和紀錄裡。
# 網頁的設定表單沒有這些欄位；手動寫進 data/pilot-settings.json 的，從網頁存檔時會留著
SAMPLING = ("temperature", "top_p", "max_tokens", "seed", "chat_template_kwargs")


def _sampling(x: dict, name: str, backend: str) -> dict:
    """檢查取樣參數，回傳有填的。null 和空的 chat_template_kwargs 當成沒填；temperature 0、seed 0 是有填。"""
    given = {k: x[k] for k in SAMPLING if x.get(k) is not None and x[k] != {}}
    if given and backend != "openai":  # 默默忽略的話，使用者會以為有作用
        raise SettingsError(f"「{name}」：{'、'.join(given)} 只有 openai 後端能用（這組是 {backend}）")

    def number(v) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    def whole(v) -> bool:
        return isinstance(v, int) and not isinstance(v, bool)

    rules = {
        "temperature": (lambda v: number(v) and v >= 0, " 0 以上的數字"),
        "top_p": (lambda v: number(v) and 0 < v <= 1, "大於 0、不超過 1 的數字"),
        "max_tokens": (lambda v: whole(v) and v >= 1, " 1 以上的整數"),
        "seed": (whole, "整數"),
        "chat_template_kwargs": (lambda v: isinstance(v, dict), " JSON 物件，例如 {\"enable_thinking\": false}"),
    }
    for k, v in given.items():
        ok, want = rules[k]
        if not ok(v):
            raise SettingsError(f"「{name}」的 {k} 要是{want}（現在是 {v!r}）")
    return given


def settings_path(root: Path) -> Path:
    return root / "data" / "pilot-settings.json"


# 同時跑幾局（見 slots.py）：跟著伺服器，不跟著駕駛，同一台伺服器上的駕駛共用。存在設定檔的 servers：
# {"<伺服器 key>": {"backend": "openai", "parallel": 4, "checked": {上次偵測的時間、建議值、理由}}}
MAX_LLM_PARALLEL = 16
_file_lock = threading.Lock()  # 存駕駛和記下偵測結果都是「讀整個檔、改、寫回」，不能同時做


def server_key(profile: dict) -> str:
    """駕駛用的是哪台伺服器：OpenAI 相容伺服器是位址、Ollama 是位址、付費平台每個平台算一個。"""
    if profile["backend"] in platforms.CLOUD:
        return profile["backend"]
    if profile["backend"] == "openai":
        return profile["base_url"]
    return profile["ollama_host"]


def server_label(key: str, backend: str) -> str:
    if key in platforms.CLOUD:
        return f"{platforms.label(key)} API"
    return f"{'Ollama' if backend == 'ollama' else 'OpenAI 相容伺服器'} {key}"


def _read_file(root: Path) -> dict | None:
    try:
        data = json.loads(settings_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _clean_check(c) -> dict | None:
    if not isinstance(c, dict):
        return None
    try:
        rec = int(c.get("recommended") or 0)
    except (TypeError, ValueError):
        rec = 0
    return {"time": str(c.get("time") or "")[:40], "recommended": max(0, min(MAX_LLM_PARALLEL, rec)),
            "probe": bool(c.get("probe")), "reasons": [str(r)[:300] for r in (c.get("reasons") or [])][:12]}


def _clean_servers(raw) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return out
    for key, v in raw.items():
        if not isinstance(key, str) or not isinstance(v, dict):
            continue
        try:
            n = int(v.get("parallel") or 1)
        except (TypeError, ValueError):
            n = 1
        item = {"backend": v.get("backend") if v.get("backend") in BACKENDS else None,
                "parallel": max(1, min(MAX_LLM_PARALLEL, n))}
        if (check := _clean_check(v.get("checked"))) is not None:
            item["checked"] = check
        out[key] = item
    return out


def load_servers(root: Path) -> dict[str, dict]:
    """每台伺服器的「同時跑幾局」和上次偵測結果。沒設定過的伺服器不在裡面（當作 1）。"""
    return _clean_servers((_read_file(root) or {}).get("servers"))


def server_parallel(root: Path, key: str) -> int:
    return load_servers(root).get(key, {}).get("parallel", 1)


def record_check(root: Path, key: str, backend: str, check: dict) -> None:
    """偵測完記下結果（不改同時局數；套用要使用者自己按儲存）。"""
    with _file_lock:
        data = _read_file(root) or {"version": 1, "profiles": [normalize(dict(x)) for x in DEFAULT_PROFILES]}
        servers = _clean_servers(data.get("servers"))
        item = servers.setdefault(key, {"backend": backend, "parallel": 1})
        item["backend"] = backend
        item["checked"] = _clean_check(check)
        data["servers"] = servers
        write_atomic(settings_path(root), json.dumps(data, ensure_ascii=False, indent=2))


def load_profiles(root: Path, problems: list[str] | None = None) -> list[dict]:
    """讀設定檔。某一組設定不合法時只略過那一組，原因放進 problems：
    以前會整個丟例外，設定頁打不開，也就沒辦法在頁面上修正。"""
    problems = problems if problems is not None else []
    defaults = [normalize(dict(x)) for x in DEFAULT_PROFILES]
    p = settings_path(root)
    if not p.exists():
        return defaults
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        problems.append(f"{p.name} 讀不進來（{e}），先用預設設定；按「儲存」會覆蓋這個檔案")
        return defaults
    raw = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        problems.append(f"{p.name} 裡沒有 profiles 清單，先用預設設定；按「儲存」會覆蓋這個檔案")
        return defaults
    out = []
    for i, x in enumerate(raw, 1):
        try:
            if not isinstance(x, dict):
                raise SettingsError("不是 JSON 物件")
            out.append(normalize(x))
        except SettingsError as e:
            problems.append(f"第 {i} 組設定有問題，先略過：{e}")
    return out


def save_profiles(root: Path, profiles: list[dict], servers: dict | None = None) -> list[dict]:
    """servers：{伺服器 key: {"parallel": N}}，只改同時局數；上次偵測的結果留著。沒給就不動。
    已經沒有駕駛在用的伺服器會拿掉。"""
    clean = [normalize(x) for x in profiles]
    ids = [x["id"] for x in clean]
    if len(set(ids)) != len(ids):
        raise SettingsError("設定的 id 重複")
    names = [x["name"] for x in clean]
    if len(set(names)) != len(names):
        raise SettingsError("設定名稱重複，請換一個名字")
    with _file_lock:
        old = _clean_servers((_read_file(root) or {}).get("servers"))
        backends = {server_key(p): p["backend"] for p in clean}
        merged: dict[str, dict] = {}
        for key, backend in backends.items():
            item = dict(old.get(key) or {"parallel": 1})
            item["backend"] = backend
            new = (servers or {}).get(key)
            if isinstance(new, dict) and new.get("parallel") is not None:
                try:
                    item["parallel"] = max(1, min(MAX_LLM_PARALLEL, int(new["parallel"])))
                except (TypeError, ValueError):
                    raise SettingsError("同時跑幾局要是整數") from None
            merged[key] = item
        write_atomic(settings_path(root), json.dumps({"version": 1, "profiles": clean, "servers": merged},
                                                     ensure_ascii=False, indent=2))
    return clean


def normalize(x: dict) -> dict:
    """檢查並補齊一組設定的欄位。"""
    backend = x.get("backend")
    if backend == "skill":
        raise SettingsError("Claude Code（skill）駕駛已經移除，請改用 Ollama 或 Claude API")
    if backend not in BACKENDS:
        raise SettingsError(f"不認得的後端：{backend}（可用 {'、'.join(BACKENDS)}）")
    name = str(x.get("name") or "").strip()
    if not name:
        raise SettingsError("每組設定都要有名稱")
    model = str(x.get("model") or "").strip()
    if not model:
        raise SettingsError(f"「{name}」沒有選模型")
    effort = x.get("effort") or "medium"
    if effort not in EFFORTS:
        raise SettingsError(f"「{name}」的思考強度 {effort} 不正確")
    host = str(x.get("ollama_host") or DEFAULT_OLLAMA_HOST).strip()
    stops = x.get("stops") or DEFAULT_STOPS
    if stops not in STOP_LEVEL_IDS:
        raise SettingsError(f"「{name}」的停點等級 {stops} 不正確（可用 {'、'.join(STOP_LEVEL_IDS)}）")
    if not re.match(r"^https?://", host):
        raise SettingsError(f"「{name}」的 Ollama 位址要以 http:// 或 https:// 開頭")
    try:
        base_url = openai_compat.check_base_url(str(x.get("base_url") or DEFAULT_BASE_URL))
    except ValueError:
        raise SettingsError(f"「{name}」的伺服器位址要以 http:// 或 https:// 開頭") from None

    def num(key: str, default: int, lo: int, hi: int) -> int:
        try:
            v = int(x.get(key) or default)
        except (TypeError, ValueError):
            raise SettingsError(f"「{name}」的 {key} 要是整數") from None
        return max(lo, min(hi, v))

    instructions = str(x.get("instructions") or "")
    if len(instructions) > MAX_INSTRUCTIONS:
        raise SettingsError(f"「{name}」的打牌指示有 {len(instructions):,} 個字，最多 {MAX_INSTRUCTIONS:,} 個字")

    # 選填欄位沒開就不放進去：批次指令續跑時逐字比對駕駛設定，多一個欄位會讓以前的結果不能接著跑
    optional = {**_sampling(x, name, backend), **switches(x, name)}
    return {
        "id": str(x.get("id") or uuid.uuid4().hex[:8]),
        "name": name[:60],
        "backend": backend,
        "model": model,
        "effort": effort,
        "num_ctx": num("num_ctx", 16384, 4096, 131072),
        "timeout": num("timeout", DEFAULT_TIMEOUT[backend], 10, 3600),
        "ollama_host": host.rstrip("/"),
        "base_url": base_url,
        "instructions": instructions,
        "stops": stops,
        **optional,
    }


def find_profile(root: Path, profile_id: str) -> dict:
    for p in load_profiles(root):
        if p["id"] == profile_id:
            return p
    raise SettingsError(f"找不到 LLM 設定 {profile_id}，請到「設定」分頁確認")


def make_backend(profile: dict, keep_prompts: bool = False, unload: bool = True) -> Backend:
    """unload=False：Ollama 打完不卸載模型（viewer 平行跑好幾局時，等名額都還回來才卸載，見 slots）。
    設定裡的 keep_prompts 是把送出的 prompt 存進訓練檔，不寫進 decisions.jsonl。"""
    backend = _make_backend(profile, keep_prompts or bool(profile.get("keep_prompts")))
    backend.prompts_in_decisions = keep_prompts
    backend.tactics = bool(profile.get("tactics"))
    backend.hide_opponent = bool(profile.get("hide_opponent"))
    backend.cheatsheet = profile.get("cheatsheet")
    backend.stops = stop_points(profile.get("stops") or DEFAULT_STOPS)
    if not unload and isinstance(backend, OllamaBackend):
        backend.unload = False
    return backend


def _make_backend(profile: dict, keep_prompts: bool) -> Backend:
    if profile["backend"] == "claude":
        return ClaudeBackend(model=profile["model"], effort=profile["effort"], instructions=profile["instructions"],
                             timeout=float(profile["timeout"]), keep_prompts=keep_prompts)
    if profile["backend"] in platforms.CLOUD:
        return PlatformBackend(profile["backend"], model=profile["model"], effort=profile["effort"],
                               instructions=profile["instructions"], timeout=float(profile["timeout"]),
                               keep_prompts=keep_prompts)
    if profile["backend"] == "openai":
        return OpenAICompatBackend(model=profile["model"], effort=profile["effort"], instructions=profile["instructions"],
                                   base_url=profile["base_url"], timeout=float(profile["timeout"]),
                                   keep_prompts=keep_prompts, num_ctx=profile["num_ctx"],
                                   sampling={k: profile[k] for k in SAMPLING if k in profile})
    return OllamaBackend(model=profile["model"], effort=profile["effort"], instructions=profile["instructions"],
                         host=profile["ollama_host"], num_ctx=profile["num_ctx"], timeout=float(profile["timeout"]),
                         keep_prompts=keep_prompts)


# ---------------------------------------------------------------- 模型清單與憑證


def ollama_models(host: str = DEFAULT_OLLAMA_HOST) -> dict:
    """本機 Ollama 已安裝的模型。連不到就回報錯誤，不丟例外。"""
    if not re.match(r"^https?://", host):  # 網址來自網頁的 ?host=，不能讓 urlopen 讀 file:// 之類的
        return {"ok": False, "error": f"Ollama 位址要以 http:// 或 https:// 開頭：{host}", "models": []}
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
        return {"ok": False, "error": f"連不到 Ollama（{host}）：{getattr(e, 'reason', e)}", "models": []}
    models = []
    for m in data.get("models", []):
        det = m.get("details") or {}
        models.append({
            "id": m.get("name"),
            "size_gb": round((m.get("size") or 0) / 1e9, 1),
            "params": det.get("parameter_size"),
            "quant": det.get("quantization_level"),
            "thinking": "thinking" in (m.get("capabilities") or []),
        })
    models.sort(key=lambda m: m["id"] or "")
    return {"ok": True, "models": models}


def key_status() -> dict:
    """每個平台有沒有存金鑰、密碼庫能不能用。只有「有／沒有」，不含金鑰內容。"""
    saved, problem = {}, None
    for platform in platforms.CLOUD:
        try:
            saved[platform] = apikeys.load(platform) is not None
        except apikeys.VaultError as e:
            saved[platform], problem = False, str(e)
    return {"vault": apikeys.VAULT_NAME, "problem": problem, "saved": saved}


def _ant_signed_in(ant: str) -> bool:
    """`ant auth login` 登入過沒有。沒登入時 `ant auth status` 的文字也有好幾行 (active)（網址、組織…），
    要看 JSON 的 credential；舊版沒有 JSON 時只看文字裡 Credentials 那一段。"""
    def run(*args: str) -> str:
        try:
            return subprocess.run([ant, "auth", "status", *args], capture_output=True, text=True, timeout=10,
                                  encoding="utf-8", errors="replace").stdout or ""
        except (OSError, subprocess.TimeoutExpired):
            return ""

    try:
        return bool(json.loads(run("--format", "json")).get("credential"))
    except (ValueError, AttributeError):
        block = re.search(r"^Credentials[ \t]*\n(.*?)(?:\n[ \t]*\n|\Z)", run().replace("\r\n", "\n"), re.M | re.S)
        return bool(block and "(active)" in block.group(1))


def claude_credentials() -> dict:
    """設定頁沒有存金鑰時，Claude 會用哪個憑證：環境變數，或 ant auth login。不回傳任何金鑰內容。"""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return {"ok": True, "source": "環境變數 ANTHROPIC_API_KEY"}
    if os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return {"ok": True, "source": "環境變數 ANTHROPIC_AUTH_TOKEN"}
    if (ant := which("ant")) and _ant_signed_in(ant):
        return {"ok": True, "source": "ant auth login"}
    return {"ok": False, "source": None, "hint": "還沒有憑證：在上面貼上 API key；或設定環境變數 ANTHROPIC_API_KEY、"
                                                  "執行 ant auth login，再重新啟動 DeckAnvil"}


def _platform_info(platform: str, saved: bool) -> dict:
    """設定頁要的平台資料：說明、連結、模型、價格、有沒有憑證。不會連到平台。"""
    p = platforms.PLATFORMS[platform]
    if saved:  # 順序跟 apikeys.claude_client 一樣：存的金鑰最優先
        credentials = {"ok": True, "source": f"這裡存的 API key（{apikeys.VAULT_NAME}）"}
    elif platform == "claude":
        credentials = claude_credentials()
    else:
        credentials = {"ok": False, "source": None, "hint": f"還沒有憑證：在上面貼上 {p['label']} 的 API key"}
    models = CLAUDE_MODELS if platform == "claude" else platforms.models(platform)
    return {"label": p["label"], "key_url": p["key_url"], "limits_url": p["limits_url"], "billing": p["billing"],
            "models": models, "credentials": credentials}


def model_catalog(host: str = DEFAULT_OLLAMA_HOST, base_url: str = DEFAULT_BASE_URL) -> dict:
    keys = key_status()
    return {
        "ollama": ollama_models(host),
        "openai": {**openai_compat.list_models(base_url), "base_url": base_url},
        **{p: _platform_info(p, keys["saved"][p]) for p in platforms.CLOUD},
        "keys": keys,
        "prices": {k: {"input": v[0], "output": v[1]} for k, v in PRICES.items()},
        "efforts": list(EFFORTS),
        "stop_levels": [{**x, "point_labels": [STOP_POINT_LABELS.get(p, p) for p in x["points"]]} for x in STOP_LEVELS],
    }


# ---------------------------------------------------------------- 平台的 API key


def _platform(platform: str) -> str:
    if platform not in platforms.CLOUD:
        raise SettingsError(f"不認得的平台：{platform}（可用 {'、'.join(platforms.CLOUD)}）")
    return platform


def save_key(platform: str, key: object) -> dict:
    """先用貼上的金鑰連平台看看，能用才存進密碼庫。連不上或不能用時，原本存的不動。"""
    _platform(platform)
    try:
        key = apikeys.check_format(key)
        if (owner := apikeys.owner(key)) not in (None, platform):
            raise apikeys.KeyFormatError(f"這看起來是 {platforms.label(owner)} 的金鑰，沒有送出去。"
                                         f"這裡要貼 {platforms.label(platform)} 的")
        platforms.check_key(platform, key)
        apikeys.save(platform, key)
    except (apikeys.KeyFormatError, apikeys.VaultError, platforms.PlatformError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True}


def test_key(platform: str) -> dict:
    """用存著的金鑰連平台看看（只問模型清單，不計費）。"""
    _platform(platform)
    try:
        platforms.check_key(platform, platforms.saved_key(platform))
    except platforms.PlatformError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True}


def delete_key(platform: str) -> dict:
    _platform(platform)
    try:
        apikeys.delete(platform)
    except apikeys.VaultError as e:
        return {"ok": False, "error": str(e)}
    platforms.forget_models(platform)
    return {"ok": True}


# ---------------------------------------------------------------- 測試


def test_profile(profile: dict) -> dict:
    """用固定的範例盤面問一次，回報回答、理由、耗時、費用。會真的呼叫模型（付費平台會計費）。"""
    profile = normalize(profile)
    try:
        backend = make_backend(profile, keep_prompts=True)
    except Exception as e:  # noqa: BLE001 — 回報給網頁
        return {"ok": False, "error": apikeys.scrub(e)}
    try:
        backend.start_game(dict(SAMPLE_HELLO))
        d = backend.ask(json.loads(json.dumps(SAMPLE_REQUEST)))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": apikeys.scrub(f"{type(e).__name__}: {e}")}
    finally:
        backend.close()
    action = d.answer.get("action")
    valid_ids = {a["id"] for a in SAMPLE_REQUEST["actions"]}
    return {
        "ok": d.error is None and not d.answer.get("delegate") and action in valid_ids,
        "choice": describe_choice(SAMPLE_REQUEST, d),
        "reason": d.reason,
        "answer": d.answer,
        "expected": SAMPLE_EXPECTED,
        "matches_expected": action == SAMPLE_EXPECTED["action"],
        "seconds": round(d.seconds, 1),
        "cost": round(d.cost, 5),
        "usage": d.usage,
        "error": d.error or (None if action in valid_ids or d.answer.get("delegate") else f"選了不存在的動作 {action}"),
        "prompt": d.prompt,
    }
