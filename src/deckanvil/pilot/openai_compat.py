"""OpenAI 相容的 Chat Completions 端點：LM Studio、llama.cpp 的 llama-server、vLLM 等本機伺服器都支援。

只用標準函式庫，不需要 openai SDK。這裡永遠不送 API key：位址是使用者自己填的（也可能來自網頁），送金鑰就可能把它
送到任意網址。要用金鑰的 ChatGPT、Gemini 走 platforms.py，那邊的網址寫死在程式裡。

Ollama 雖然也有 /v1，但那裡沒辦法設定 context 長度（預設 4096 token），一次決策的 prompt 會被默默截斷
（2026-12-11 實測：約 1.5 萬 token 的 prompt 只剩 2,051 token，也沒有任何錯誤），所以連到 Ollama 時
直接請使用者改用 Ollama 後端。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

DEFAULT_BASE_URL = "http://127.0.0.1:1234/v1"  # LM Studio 的預設；llama-server 是 http://127.0.0.1:8080/v1
OLLAMA_HINT = ("這個位址是 Ollama，請改用「本機模型（Ollama）」：Ollama 的 OpenAI 相容端點沒辦法設定 context 長度"
               "（預設只有 4096 token），一次決策的 prompt 會被默默截斷。")


# /models 裡每個模型留下來記進紀錄的欄位。vLLM：root（實際載入的模型路徑）、parent（LoRA 的基底模型）、max_model_len；
# llama-server：meta（參數量、量化後的大小…）。created、permission 每次問都不一樣，不能留：評測比較會以為換了模型
MODEL_INFO = ("root", "parent", "max_model_len", "owned_by", "meta")


class CompatError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def check_base_url(url: str) -> str:
    """去掉結尾的 /；不是 http(s) 就丟 ValueError（網址可能來自網頁，不能讓 urlopen 讀 file:// 之類的）。"""
    url = (url or "").strip().rstrip("/")
    if not re.match(r"^https?://[^/\s]+", url):
        raise ValueError(f"伺服器位址要以 http:// 或 https:// 開頭：{url or '（空白）'}")
    return url


def _root(base_url: str) -> str:
    return re.sub(r"/v1$", "", base_url)


def _error_text(e: urllib.error.HTTPError) -> str:
    raw = e.read().decode("utf-8", "replace")
    try:
        err = json.loads(raw).get("error")
    except (ValueError, AttributeError):
        return raw[:300]
    if isinstance(err, dict):
        return str(err.get("message") or err)[:300]
    return str(err or raw)[:300]


def _open(base_url: str, path: str, body: dict | None, timeout: float):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(base_url + path, data=data, headers={"Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        raise CompatError(f"伺服器回應 {e.code}：{_error_text(e)}", e.code) from e
    except urllib.error.URLError as e:
        raise CompatError(f"連不到 {base_url}：{e.reason}") from e


def detect_ollama(base_url: str, timeout: float = 3) -> str | None:
    """位址是 Ollama 就回傳它的版本，不是（或連不到）回傳 None。"""
    try:
        with urllib.request.urlopen(_root(base_url) + "/api/version", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return str(data["version"]) if isinstance(data, dict) and data.get("version") else None


def list_models(base_url: str) -> dict:
    """伺服器上的模型（GET /models）：id，加上伺服器有給的 MODEL_INFO。連不到、或是 Ollama 時 ok 是 False、
    error 寫原因，不丟例外。"""
    try:
        base_url = check_base_url(base_url)
    except ValueError as e:
        return {"ok": False, "error": str(e), "models": []}
    try:
        with _open(base_url, "/models", None, timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (CompatError, OSError, ValueError) as e:
        return {"ok": False, "error": f"{e}（伺服器有打開嗎？位址要包含 /v1）", "models": []}
    models = {str(m["id"]): {k: m[k] for k in MODEL_INFO if m.get(k) is not None}
              for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")}
    out: dict[str, Any] = {"ok": True, "models": [{"id": i, **info} for i, info in sorted(models.items())]}
    if detect_ollama(base_url):
        out.update(ok=False, error=OLLAMA_HINT, ollama=True)
    return out


def total_slots(base_url: str, timeout: float = 3) -> int | None:
    """llama-server 同時處理幾個請求（GET /props 的 total_slots）；其他伺服器沒有這個端點，回傳 None。"""
    try:
        with urllib.request.urlopen(_root(base_url) + "/props", timeout=timeout) as r:
            return int(json.loads(r.read().decode("utf-8"))["total_slots"]) or None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def response_format(schema: dict) -> dict:
    return {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}


def reasoning_effort(effort: str) -> str:
    """OpenAI 的 reasoning_effort 只有 low／medium／high。"""
    return {"xhigh": "high", "max": "high"}.get(effort, effort)


def open_chat(base_url: str, body: dict, timeout: float):
    """送出 /chat/completions，回傳 (urlopen 的回應, 是不是拿掉 reasoning_effort 才成功)。呼叫端要關掉回應。

    不會思考的模型收到 reasoning_effort 時，有的伺服器回 400（Ollama：does not support thinking），
    所以 400 時拿掉 reasoning_effort 再送一次。"""
    try:
        return _open(base_url, "/chat/completions", body, timeout), False
    except CompatError as e:
        if e.status != 400 or "reasoning_effort" not in body:
            raise
    body = {k: v for k, v in body.items() if k != "reasoning_effort"}
    return _open(base_url, "/chat/completions", body, timeout), True


def chat(base_url: str, body: dict, timeout: float) -> tuple[dict, bool]:
    """不串流的 /chat/completions：回傳 (回應 JSON, 是不是拿掉 reasoning_effort 才成功)。"""
    resp, dropped = open_chat(base_url, {**body, "stream": False}, timeout)
    with resp:
        return json.loads(resp.read().decode("utf-8")), dropped


def stream_events(resp) -> Iterator[dict]:
    """把 server-sent events（data: {...}）一則一則解成 dict，直到 [DONE]。串流裡的錯誤丟 CompatError。"""
    for line in resp:
        line = line.decode("utf-8", "replace").strip() if isinstance(line, bytes) else line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            return
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("error"):
            err = event["error"]
            raise CompatError(str(err.get("message") if isinstance(err, dict) else err))
        yield event
