"""LLM 駕駛設定：存在 data/pilot-settings.json 的多組設定（profile），以及模型清單、憑證狀態、測試。

網頁的「設定」分頁讀寫這裡。API key 不經過這裡：Claude 用 `ant auth login` 或環境變數
ANTHROPIC_API_KEY，這裡只回報有沒有偵測到；OpenAI 相容伺服器不送 API key（見 openai_compat）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from ..fileio import write_atomic
from . import openai_compat
from .backends import PRICES, Backend, ClaudeBackend, OllamaBackend, OpenAICompatBackend
from .bridge import describe_choice
from .sample import SAMPLE_HELLO, SAMPLE_REQUEST, SAMPLE_EXPECTED

BACKENDS = ("ollama", "openai", "claude")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
CLAUDE_MODELS = [
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5（預設，速度與品質平衡）"},
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5（最強，約 2 倍價格）"},
    {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5（最便宜、最快）"},
]
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_BASE_URL = openai_compat.DEFAULT_BASE_URL
DEFAULT_TIMEOUT = {"ollama": 300, "openai": 300, "claude": 120}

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


def settings_path(root: Path) -> Path:
    return root / "data" / "pilot-settings.json"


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


def save_profiles(root: Path, profiles: list[dict]) -> list[dict]:
    clean = [normalize(x) for x in profiles]
    ids = [x["id"] for x in clean]
    if len(set(ids)) != len(ids):
        raise SettingsError("設定的 id 重複")
    names = [x["name"] for x in clean]
    if len(set(names)) != len(names):
        raise SettingsError("設定名稱重複，請換一個名字")
    write_atomic(settings_path(root), json.dumps({"version": 1, "profiles": clean}, ensure_ascii=False, indent=2))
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
        "instructions": str(x.get("instructions") or "")[:4000],
        "stops": stops,
    }


def find_profile(root: Path, profile_id: str) -> dict:
    for p in load_profiles(root):
        if p["id"] == profile_id:
            return p
    raise SettingsError(f"找不到 LLM 設定 {profile_id}，請到「設定」分頁確認")


def make_backend(profile: dict, keep_prompts: bool = False) -> Backend:
    backend = _make_backend(profile, keep_prompts)
    backend.stops = stop_points(profile.get("stops") or DEFAULT_STOPS)
    return backend


def _make_backend(profile: dict, keep_prompts: bool) -> Backend:
    if profile["backend"] == "claude":
        return ClaudeBackend(model=profile["model"], effort=profile["effort"], instructions=profile["instructions"],
                             timeout=float(profile["timeout"]), keep_prompts=keep_prompts)
    if profile["backend"] == "openai":
        return OpenAICompatBackend(model=profile["model"], effort=profile["effort"], instructions=profile["instructions"],
                                   base_url=profile["base_url"], timeout=float(profile["timeout"]),
                                   keep_prompts=keep_prompts)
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


def claude_credentials() -> dict:
    """偵測 Claude API 憑證：環境變數，或 ant auth login 的設定檔。不回傳任何金鑰內容。"""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return {"ok": True, "source": "環境變數 ANTHROPIC_API_KEY"}
    if os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return {"ok": True, "source": "環境變數 ANTHROPIC_AUTH_TOKEN"}
    ant = shutil.which("ant")
    if ant:
        try:
            out = subprocess.run([ant, "auth", "status"], capture_output=True, text=True, timeout=10,
                                 encoding="utf-8", errors="replace").stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        if "(active)" in out:
            return {"ok": True, "source": "ant auth login"}
        return {"ok": False, "source": None,
                "hint": "ant 已安裝但沒有登入：在終端機執行 ant auth login，或設定環境變數 ANTHROPIC_API_KEY 後重新啟動 viewer"}
    return {"ok": False, "source": None,
            "hint": "沒有偵測到憑證：安裝 ant 後執行 ant auth login，或設定環境變數 ANTHROPIC_API_KEY 後重新啟動 viewer"}


def model_catalog(host: str = DEFAULT_OLLAMA_HOST, base_url: str = DEFAULT_BASE_URL) -> dict:
    return {
        "ollama": ollama_models(host),
        "openai": {**openai_compat.list_models(base_url), "base_url": base_url},
        "claude": {"models": CLAUDE_MODELS, "credentials": claude_credentials(),
                   "prices": {k: {"input": v[0], "output": v[1]} for k, v in PRICES.items()}},
        "efforts": list(EFFORTS),
        "stop_levels": [{**x, "point_labels": [STOP_POINT_LABELS.get(p, p) for p in x["points"]]} for x in STOP_LEVELS],
    }


# ---------------------------------------------------------------- 測試


def test_profile(profile: dict) -> dict:
    """用固定的範例盤面問一次，回報回答、理由、耗時、費用。會真的呼叫模型（Claude 會計費）。"""
    profile = normalize(profile)
    try:
        backend = make_backend(profile, keep_prompts=True)
    except Exception as e:  # noqa: BLE001 — 回報給網頁
        return {"ok": False, "error": str(e)}
    try:
        backend.start_game(dict(SAMPLE_HELLO))
        d = backend.decide(json.loads(json.dumps(SAMPLE_REQUEST)))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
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
