"""外部策略伺服器（HTTP 策略介面，docs/training-interface.md 的 A1）：每個決策都轉給訓練專案的伺服器回答。

給模型看什麼、怎麼解析，都由伺服器決定，這裡不用 prompt.py。格式是 deckanvil-decide/1，寫在
docs/policy-server.md；最小的伺服器只要實作 POST /decide，範例在 examples/policy_server.py。

- GET  /info        選填。開打前問一次，確認連得上，並記下伺服器說的模型資訊
- POST /start_game  選填。一局開始，可以拿來建快取前綴
- POST /decide      一個決策
- POST /end_game    選填。一局結束

start_game 的 hello、筆記、對手秀過的牌每個決策都會再附一次，所以伺服器可以不存任何狀態，
start_game 失敗也不影響對局。
"""

from __future__ import annotations

import http.client
import json
import time
from typing import Any

from .. import schemas
from . import openai_compat
from .backends import Backend, Decision, _response, parse_answer
from .errors import classify
from .openai_compat import CompatError
from .settings import DEFAULT_STOPS, SettingsError, stop_points

DEFAULT_TIMEOUT = 60
CHECK_TIMEOUT = 10  # /info、/end_game 最多等幾秒：不是在等模型算答案
MAX_NOTES = 20_000  # 筆記每個決策都會存一份、再送一次，伺服器不小心一直往後加的話會越來越大
ATTEMPTS = 2  # 連線或格式有問題時總共問幾次

_NOT_IMPLEMENTED = (404, 405, 501)  # 伺服器沒有實作選填的端點
_ERRORS = (CompatError, http.client.HTTPException, OSError, ValueError)  # TimeoutError 是 OSError
_KEYS = {"type", "url", "timeout", "stops", "model"}


def is_http(raw: dict) -> bool:
    """任務檔、駕駛設定檔裡的這組設定是不是外部策略伺服器。"""
    return raw.get("type") == "http" or raw.get("backend") == "http"


def normalize(raw: dict, name: str, stops: str | None = None) -> dict:
    """{"type": "http", "url", …} → 駕駛設定。stops 是任務檔的停點，蓋過這裡寫的。

    不認得的欄位要擋下來：effort、instructions、取樣參數這些在這裡都沒有作用，默默忽略的話使用者會以為有。"""
    unknown = sorted(k for k in raw if k not in _KEYS | {"id", "name"} and not (k == "backend" and raw[k] == "http"))
    if unknown:
        raise SettingsError(f"「{name}」是外部策略伺服器，不能用 {'、'.join(unknown)}（可用 url、timeout、stops、model）；"
                            "prompt、思考、取樣都由伺服器自己決定")
    url = raw.get("url")
    if not isinstance(url, str) or not url.strip():
        raise SettingsError(f"「{name}」沒有寫策略伺服器的位址（url，例如 http://127.0.0.1:9000）")
    try:
        url = openai_compat.check_base_url(url)
    except ValueError:
        raise SettingsError(f"「{name}」的 url 要以 http:// 或 https:// 開頭（現在是 {url!r}）") from None
    timeout = raw.get("timeout", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600:
        raise SettingsError(f"「{name}」的 timeout 要是 1～3600 的整數（現在是 {timeout!r}）")
    model = raw.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise SettingsError(f"「{name}」的 model 要是文字（現在是 {model!r}）")
    level = stops or raw.get("stops") or DEFAULT_STOPS
    stop_points(level)  # 不認得的等級丟 SettingsError
    return {"id": name, "name": name, "backend": "http", "url": url, "timeout": timeout, "stops": level,
            **({"model": model.strip()} if model else {})}


class HttpPolicyBackend(Backend):
    """一個座位的外部策略。連不到伺服器、或伺服器上的模型跟設定寫的不一樣，建立時就丟 RuntimeError。"""

    name = "http"

    def __init__(self, url: str, timeout: float = DEFAULT_TIMEOUT, model: str | None = None):
        try:
            self.url = openai_compat.check_base_url(url)
        except ValueError as e:
            raise RuntimeError(str(e)) from None
        self.timeout = timeout
        self.info = self._get_info()
        served = self.info.get("model")
        if model and served is not None and served != model:
            raise RuntimeError(f"策略伺服器 {self.url} 上的模型是 {served}，設定寫的是 {model}")
        self.model = model or (served if isinstance(served, str) else None)
        self.hello: dict = {}
        self.start_error: str | None = None  # /start_game 為什麼失敗；沒實作不算失敗

    def _get_info(self) -> dict[str, Any]:
        try:
            with openai_compat._open(self.url, "/info", None, min(self.timeout, CHECK_TIMEOUT)) as r:
                text = r.read().decode("utf-8")
        except CompatError as e:
            if e.status in _NOT_IMPLEMENTED:
                return {}
            raise RuntimeError(f"策略伺服器有問題：{e}") from e
        except _ERRORS as e:
            raise RuntimeError(f"策略伺服器 {self.url} 有問題：{self._explain(e, CHECK_TIMEOUT)}") from e
        try:
            info = json.loads(text)
        except ValueError:
            return {}
        return info if isinstance(info, dict) else {}

    def _post(self, path: str, body: dict, timeout: float) -> str:
        with openai_compat._open(self.url, path, body, timeout) as r:
            return r.read().decode("utf-8")

    def _explain(self, e: Exception, timeout: float | None = None) -> str:
        if isinstance(e, TimeoutError):
            return f"超過 {min(self.timeout, timeout or self.timeout):g} 秒沒有回應"
        if isinstance(e, (CompatError, ValueError)):
            return str(e)
        return f"連線中斷（{type(e).__name__}: {e}）"

    def _head(self) -> dict[str, Any]:
        """每個請求都有的欄位。（run、game、seat）認得出是哪一局的哪個座位。"""
        return {"schema": schemas.DECIDE, "run": self.run, "game": self.hello.get("game"),
                "seat": self.hello.get("seat"), "seed": self.hello.get("seed")}

    def config(self) -> dict[str, Any]:
        """沒有 prompt_version、instructions：模型看到什麼由伺服器決定，跟 prompt.py 無關。"""
        return {"backend": self.name, "model": self.model, "stops": self.stops, "url": self.url,
                "timeout": self.timeout, **({"server_model": self.info} if self.info else {}),
                **({"start_error": self.start_error} if self.start_error else {})}

    def start_game(self, hello: dict) -> None:
        self.notes = ""
        self.hello = hello
        self.start_error = None
        try:
            self._post("/start_game", {**self._head(), "hello": hello}, self.timeout)
        except _ERRORS as e:
            if getattr(e, "status", None) not in _NOT_IMPLEMENTED:
                self.start_error = self._explain(e)

    def decide(self, req: dict) -> Decision:
        body = {**self._head(), "hello": self.hello, "request": req, "memory": self.memory()}
        if req.get("error"):  # 引擎退回上一次答案的原因，分類成錯誤物件（errors.py）
            body["error_info"] = classify(req["error"], req["kind"])
        t0 = time.perf_counter()
        first = problem = None
        raw: str | None = None
        for _ in range(ATTEMPTS):
            raw = None
            try:
                raw = self._post("/decide", {**body, "retry_reason": problem} if problem else body, self.timeout)
                answer, data = self._read(raw, req["kind"])
            except _ERRORS as e:
                problem = self._explain(e)
                first = first or problem
                continue
            if data.get("notes") is not None:
                self.notes = data["notes"]
            meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
            usage = {k: meta[k] for k in ("input_tokens", "output_tokens", "tokens")
                     if isinstance(meta.get(k), int) and not isinstance(meta[k], bool)}
            return Decision(answer, reason=str(data.get("reason") or ""), notes=data.get("notes"), usage=usage,
                            seconds=time.perf_counter() - t0, response=_response(content=raw), reasked=first,
                            model=meta["model"] if isinstance(meta.get("model"), str) else None)
        msg = f"策略伺服器問了 {ATTEMPTS} 次都失敗：{problem}"
        return Decision({"delegate": True, "reason": msg}, error=msg, seconds=time.perf_counter() - t0,
                        response=_response(content=raw) or None, reasked=first)

    def _read(self, raw: str, kind: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """回應 → （送回 Java 的欄位, 整個 JSON）。格式不對丟 ValueError。"""
        answer, data, problem = parse_answer(raw, kind)
        if data.get("delegate") is True:  # 伺服器自己決定交給 Forge AI，不是錯誤
            answer = {"delegate": True, "reason": str(data.get("reason") or "策略伺服器交給 Forge AI")}
        elif answer is None:
            raise ValueError(problem)
        notes = data.get("notes")
        if notes is not None and not isinstance(notes, str):
            raise ValueError("notes 要是字串")
        if notes and len(notes) > MAX_NOTES:
            raise ValueError(f"notes 最多 {MAX_NOTES} 個字（現在 {len(notes)}）")
        return answer, data

    def end_game(self, over: dict) -> None:
        body = {**self._head(), "winner": over.get("winner"), "draw": bool(over.get("draw")),
                "turns": over.get("turns"), "timed_out": bool(over.get("timed_out"))}
        try:
            self._post("/end_game", body, min(self.timeout, CHECK_TIMEOUT))
        except _ERRORS:
            pass  # 只是通知，這一局已經打完、紀錄也寫好了
