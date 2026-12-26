"""付費平台的官方 API：ChatGPT（OpenAI）和 Gemini 的 Chat Completions，加上三個平台（含 Claude）共用的金鑰檢查。

跟 openai_compat.py 分開：那邊的位址是使用者自己填的，永遠不送金鑰；這裡會送金鑰，所以網址寫死在 BASE_URLS，
不從網頁、設定檔、環境變數讀，也不跟著重新導向走。Claude 對局走官方 SDK（backends.ClaudeBackend）。

官方文件（2026-12-26 查）：
- https://developers.openai.com/api/docs/guides/structured-outputs、…/guides/rate-limits、…/guides/prompt-caching
- https://aistudio.google.com/docs/openai、…/docs/troubleshooting、…/docs/rate-limits
"""

from __future__ import annotations

import email.utils
import json
import math
import random
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from . import apikeys, openai_compat
from .apikeys import scrub

BASE_URLS = {
    "chatgpt": "https://api.openai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}

# 設定頁顯示的平台資料。models 是推薦清單（第一個是預設）；測試連線後再加上帳號能用的其他模型
PLATFORMS: dict[str, dict[str, Any]] = {
    "claude": {
        "label": "Claude",
        "key_url": "https://platform.claude.com/keys/api-keys",
        "limits_url": "https://platform.claude.com/spending/spend-limits",
        "billing": "API 用量另外計費，從 Claude Console 的額度扣，不是直接用 claude.ai 的訂閱。",
    },
    "chatgpt": {
        "label": "ChatGPT",
        "key_url": "https://platform.openai.com/api-keys",
        "limits_url": "https://platform.openai.com/settings/organization/limits",
        "billing": "API 用量另外計費，ChatGPT 訂閱不包含。",
        "models": [
            {"id": "gpt-6.2-sol", "label": "GPT-6.2 Sol（預設，速度與品質平衡）"},
            {"id": "gpt-6.3-astra", "label": "GPT-6.3 Astra（最強，約 4 倍價格）"},
            {"id": "gpt-6.1-terra", "label": "GPT-6.1 Terra（約一半價格）"},
            {"id": "gpt-6-luna", "label": "GPT-6 Luna（最便宜）"},
        ],
        # 開頭是 gpt-數字的一般模型；語音、圖片、即時對話那些不能拿來打牌
        "wanted": r"^gpt-\d",
        "unwanted": r"audio|image|realtime|transcribe|tts|search|instruct|codex|^gpt-3|^gpt-4(?!\.1|o)",
        # 對局的思考強度 → 平台的 reasoning_effort；Chat Completions 沒有 max
        "efforts": {"max": "xhigh"},
        "system_role": "developer",
    },
    "gemini": {
        "label": "Gemini",
        "key_url": "https://aistudio.google.com/apikey",
        "limits_url": "https://aistudio.google.com/spend",
        "billing": "API 用量另外計費。免費額度有每分鐘次數限制，"
                   "而且 Google 會用免費額度的內容改進產品。",
        "models": [
            {"id": "gemini-helium", "label": "Gemini Helium（預設，速度與品質平衡）"},
            {"id": "gemini-4-carbon", "label": "Gemini 4 Carbon（最強，約 3 倍價格）"},
            {"id": "gemini-4-hydrogen", "label": "Gemini 4 Hydrogen"},
            {"id": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash-Lite（便宜、快）"},
        ],
        "wanted": r"^gemini-",
        "unwanted": r"embedding|image|tts|audio|live|robotics|computer-use|veo|aqa|^gemini-[12]",
        # 只有 low／medium／high 每個 Gemini 模型都收
        "efforts": {"xhigh": "high", "max": "high"},
        "system_role": "system",
    },
}
CLOUD = tuple(PLATFORMS)  # 用平台 API key 的後端；"openai" 後端是自填位址的相容伺服器，不在裡面

RETRIES = 2  # 暫時的錯誤（太頻繁、平台忙）最多再試幾次
MAX_WAIT = 75.0  # 等得到每分鐘的次數限制；平台要求等更久就不等了，直接回報
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
# 額度用完、到了花費上限：再試也沒用
QUOTA_CODES = frozenset({"insufficient_quota", "credit_balance_exhausted", "billing_not_active",
                         "api_key_spend_limit_exceeded", "project_spend_limit_exceeded",
                         "organization_spend_limit_exceeded", "organization_usage_limit_exceeded",
                         "payment_required", "quota_exceeded"})


class PlatformError(openai_compat.CompatError):
    """平台回的錯誤。訊息已經遮掉金鑰。param 是平台說有問題的欄位。

    spent：額度用完、每天的次數用完、要等很久，短時間內再問也沒用。"""

    def __init__(self, message: str, status: int | None = None, param: str = "", spent: bool = False):
        super().__init__(message, status)
        self.param, self.spent = param, spent


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟著重新導向走：urllib 會把 Authorization 一起送到新網址。"""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _sleep(seconds: float, stop: threading.Event | None) -> bool:
    """等幾秒；等到一半被停止就回傳 True。測試會換掉。"""
    return (stop or threading.Event()).wait(seconds)


def label(platform: str) -> str:
    return PLATFORMS[platform]["label"]


def _parse_error(raw: str) -> tuple[str, str, str, list]:
    """錯誤內容 → （完整的訊息, code 和 type, param, details）。Gemini 會把整個錯誤包在陣列裡。"""
    try:
        data = json.loads(raw)
    except ValueError:
        return raw, "", "", []
    if isinstance(data, list) and data:
        data = data[0]
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict):
        return str(err or raw), "", "", []
    details = err.get("details")
    return (str(err.get("message") or ""), " ".join(str(err.get(k) or "") for k in ("code", "type", "status")),
            str(err.get("param") or ""), [d for d in details if isinstance(d, dict)] if isinstance(details, list) else [])


_UNITS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
_DURATION = r"(?:\d+(?:\.\d+)?(?:ms|h|m|s))+"


def _seconds(text: str) -> float:
    """「12h41m46.3s」「45706s」「900ms」→ 秒。"""
    return sum(float(n) * _UNITS[u] for n, u in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", text))


def _asked_wait(headers, message: str, details: list) -> float | None:
    """平台要求等幾秒，沒說就是 None。

    ChatGPT 寫在標頭。Gemini 的官方文件沒有寫 429 長什麼樣子；公開的實例（github.com/yetone/magpie/issues/9632）
    標頭沒有，時間在 details 的 RetryInfo 和訊息的「Please retry in 12h41m46.3s」裡。幾個地方都有時照最久的等。"""
    found = []
    try:
        found.append(float(headers["retry-after-ms"]) / 1000)
    except (KeyError, TypeError, ValueError):
        value = headers.get("Retry-After") or ""
        try:
            found.append(float(value))
        except ValueError:
            try:
                found.append(email.utils.parsedate_to_datetime(value).timestamp() - time.time())
            except (TypeError, ValueError):
                pass
    found += [_seconds(str(d.get("retryDelay") or "")) for d in details]
    if m := re.search(rf"(?:retry|try again) in ({_DURATION})", message, re.I):
        found.append(_seconds(m[1]))
    return max((s for s in found if s > 0), default=None)


def _quota_ids(details: list) -> str:
    """429 是哪幾種額度超過，例如 GenerateRequestsPerDayPerProjectPerModel-FreeTier。"""
    return " ".join(str(v.get("quotaId") or "") for d in details if isinstance(d.get("violations"), list)
                    for v in d["violations"] if isinstance(v, dict))


def _about(seconds: float) -> str:
    """給人看的時間，寧可多說一點。"""
    minutes = math.ceil(seconds / 60)
    if seconds < 120:
        return f"{math.ceil(seconds)} 秒"
    return f"約 {minutes} 分鐘" if minutes < 120 else f"約 {math.ceil(seconds / 3600)} 小時"


def _used_up(name: str, message: str, quota: str) -> str | None:
    """429 是每天的額度用完，或這個模型根本沒有額度：等一分鐘也沒用，說明要怎麼辦。其他情況是 None。"""
    if re.search(r"\blimit: 0(?![\d.]*\d)", message):
        return f"{name} 給這個模型的額度是 0，免費方案可能不能用它：請換一個模型，或到平台開啟付費"
    if "PerDay" in quota:
        free = "免費次數" if "FreeTier" in quota else "用量"
        return (f"{name} 今天的{free}用完了，再試也沒用：請換一個模型，或等明天再試"
                "（美國太平洋時間午夜重新計算，大約是台灣下午 3～4 點）")
    return None


def _open(platform: str, path: str, key: str, body: dict | None, timeout: float, stop: threading.Event | None = None):
    """送一個請求到平台的官方網址，回傳 urlopen 的回應（呼叫端要關掉）。暫時的錯誤會自己再試。

    等待和重試全部算在 timeout 裡；stop 設定後（使用者按停止）馬上不等了，也不再送。"""
    name = label(platform)
    data = None if body is None else json.dumps(body).encode("utf-8")
    deadline = time.monotonic() + timeout
    for attempt in range(RETRIES + 1):
        req = urllib.request.Request(BASE_URLS[platform] + path, data=data, headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}", "User-Agent": "DeckAnvil"})
        try:
            return _opener.open(req, timeout=max(1.0, deadline - time.monotonic()))
        except urllib.error.HTTPError as e:
            with e:
                full, code, param, details = _parse_error(e.read().decode("utf-8", "replace"))
            full = scrub(full, key)
            message = full[:300]
            if 300 <= e.code < 400:
                raise PlatformError(f"{name} 要轉到別的網址（HTTP {e.code}），為了不把金鑰送出去，已經停下來", e.code) from None
            if e.code == 401 or (e.code in (400, 403) and re.search(r"api[ _]key", message + code, re.I)):
                raise PlatformError(f"{name} 不接受這組 API key（HTTP {e.code}）：可能貼錯、過期、被停用，或沒有權限。"
                                    f"平台的說明：{message or '（沒有）'}", e.code) from None
            quota = _quota_ids(details)
            if e.code == 429 and (used_up := _used_up(name, full, quota)):
                raise PlatformError(used_up, e.code, spent=True) from None
            if e.code == 402 or QUOTA_CODES & set(code.split()):
                raise PlatformError(f"{name} 的額度用完，或到了你設的用量上限。平台的說明：{message or '（沒有）'}", e.code,
                                    spent=True) from None
            asked = _asked_wait(e.headers, full, details)
            if asked is None and "PerMinute" in quota:
                asked = 60.0
            what = "太頻繁或超過用量限制，" if e.code == 429 else ""
            if asked is not None and asked > MAX_WAIT and e.code in RETRY_STATUS:
                raise PlatformError(f"{name} 回應 {e.code}：{what}要等{_about(asked)}才能再試。平台的說明：{message or '（沒有）'}",
                                    e.code, spent=True) from None
            # 平台說的時間再多等一下：剛好等到那一秒可能還沒過，同時跑的幾局也不會一起送
            wait = 2.0 ** (attempt + 1) * random.uniform(0.75, 1.25) if asked is None else asked + random.uniform(0.2, 1.5)
            room = deadline - time.monotonic() - min(10.0, timeout / 4)  # 留一點時間給模型回答
            if (e.code not in RETRY_STATUS or attempt == RETRIES or wait > room
                    or (e.headers.get("x-should-retry") or "").lower() == "false"):
                if asked is not None and wait > room and attempt < RETRIES:
                    what += f"要等 {math.ceil(asked)} 秒，超過這個駕駛的逾時（{timeout:.0f} 秒），"
                raise PlatformError(f"{name} 回應 {e.code}：{what}{message or '（沒有說明）'}", e.code, param) from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise TimeoutError(str(e.reason)) from None
            raise PlatformError(f"連不到 {name}：{scrub(e.reason, key)}") from None
        if _sleep(wait, stop):
            raise PlatformError("已經停止，不再等平台")
    raise AssertionError("不會到這裡")


def saved_key(platform: str) -> str:
    """設定頁存的金鑰；沒有就丟 PlatformError 說要去哪裡貼。"""
    try:
        key = apikeys.load(platform)
    except apikeys.VaultError as e:
        raise PlatformError(str(e)) from None
    if not key:
        raise PlatformError(f"還沒有 {label(platform)} 的 API key，請到「設定 → LLM 駕駛」貼上")
    return key


def request_body(platform: str, model: str, system: str, user: str, effort: str | None, schema: dict | None = None,
                 max_tokens: int = 25_000) -> dict[str, Any]:
    """Chat Completions 的請求內容。"""
    p = PLATFORMS[platform]
    body: dict[str, Any] = {"model": model, "messages": [{"role": p["system_role"], "content": system},
                                                         {"role": "user", "content": user}]}
    if schema is not None:
        body["response_format"] = openai_compat.response_format(schema)
    if effort:
        body["reasoning_effort"] = p["efforts"].get(effort, effort)
    if platform == "chatgpt":
        body["max_completion_tokens"] = max_tokens  # 包含思考；官方建議推理模型至少留 25,000
        body["store"] = False  # 不要留在平台的 API 紀錄裡
    # Gemini 的相容端點沒有寫輸出上限怎麼設，不送，用平台的預設
    return body


def open_chat(platform: str, key: str, body: dict, timeout: float, stop: threading.Event | None = None):
    """送出 /chat/completions，回傳 (回應, 實際用的 reasoning_effort)。

    模型不收這個思考強度時（400，平台指明是 reasoning_effort）先降成 high，再不行就不送，用模型的預設。"""
    while True:
        effort = body.get("reasoning_effort")
        try:
            return _open(platform, "/chat/completions", key, body, timeout, stop), effort
        except PlatformError as e:
            if e.status != 400 or not effort or not re.search(r"reasoning[_. ]?effort|thinking[_ ]level", f"{e.param} {e}", re.I):
                raise
        body = {k: v for k, v in body.items() if k != "reasoning_effort"}
        if effort == "xhigh":
            body["reasoning_effort"] = "high"


def usage_of(u: dict) -> dict[str, int]:
    """平台的 usage → 我們的欄位（跟 Claude 一樣，input_tokens 不含快取的部分）。

    prompt_tokens 含快取讀取和寫入。思考的 token 照輸出計費；Gemini 的 completion_tokens 有沒有算進去，文件沒寫，
    所以用總數減掉輸入，兩個取大的，費用寧可高估。"""
    def n(d: Any, k: str) -> int:
        v = d.get(k) if isinstance(d, dict) else None
        return max(0, int(v)) if isinstance(v, (int, float)) else 0

    prompt, detail = n(u, "prompt_tokens"), u.get("prompt_tokens_details")
    read, write = n(detail, "cached_tokens"), n(detail, "cache_write_tokens")
    return {"input_tokens": max(0, prompt - read - write),
            "output_tokens": max(n(u, "completion_tokens"), n(u, "total_tokens") - prompt),
            "cache_read_input_tokens": read, "cache_creation_input_tokens": write}


# ---------------------------------------------------------------- 測試連線、模型清單

_found: dict[str, list[dict]] = {}  # 這次開著 DeckAnvil 時測到的模型；開設定頁不會自己去問平台


def check_key(platform: str, key: str, timeout: float = 20) -> None:
    """用這組金鑰問平台有哪些模型（不計費），並記下模型清單。金鑰不能用就丟 PlatformError。"""
    if platform == "claude":
        import anthropic

        try:
            with apikeys.anthropic_with_key(key, timeout, max_retries=1) as client:
                client.models.list(limit=1)
        except anthropic.AuthenticationError as e:
            raise PlatformError(f"Claude 不接受這組 API key（HTTP {e.status_code}）：可能貼錯、過期或被停用", e.status_code) from None
        except anthropic.APIStatusError as e:
            raise PlatformError(f"Claude 回應 {e.status_code}：{scrub(e.message, key)}", e.status_code) from None
        except anthropic.APIError as e:
            raise PlatformError(f"連不到 Claude：{scrub(e, key)}") from None
        return
    try:
        with _open(platform, "/models", key, None, timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        ids = {str(m["id"]).removeprefix("models/") for m in data["data"]}
    except TimeoutError:
        raise PlatformError(f"{label(platform)} 超過 {timeout:.0f} 秒沒有回應") from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise PlatformError(f"看不懂 {label(platform)} 的回應，請稍後再試") from None
    p = PLATFORMS[platform]
    known = {m["id"] for m in p["models"]}
    others = sorted((i for i in ids - known if re.search(p["wanted"], i) and not re.search(p["unwanted"], i)), reverse=True)
    _found[platform] = [m for m in p["models"] if m["id"] in ids] + [{"id": i, "label": i} for i in others]


def models(platform: str) -> list[dict]:
    """設定頁的模型選單：測試過連線就是帳號能用的，還沒測過是推薦清單。"""
    return _found.get(platform) or PLATFORMS[platform]["models"]


def forget_models(platform: str) -> None:
    _found.pop(platform, None)
