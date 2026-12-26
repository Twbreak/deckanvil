"""假的付費平台（ChatGPT、Gemini、Claude 的官方 API）和假的系統密碼庫。測試不連網、不碰真的金鑰。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from deckanvil.pilot import apikeys, platforms

OFFICIAL_URLS = {**platforms.BASE_URLS, "claude": apikeys.ANTHROPIC_URL}  # conftest 換掉之前的
# 測試用的假金鑰，開頭跟真的一樣（要認得出貼錯平台），其他是亂寫的
KEYS = {"claude": "sk-ant-test-0123456789abcdef", "chatgpt": "sk-test-0123456789abcdef", "gemini": "AIzaTest0123456789abcdef"}


class FakeVault:
    """keyring 後端的三個方法。跟 Windows 的一樣，直接覆蓋時會把舊的改名留著（所以 apikeys 要先刪再存）。"""

    def __init__(self):
        self.items: dict[tuple[str, str], str] = {}
        self.broken: set[str] = set()  # 這幾個動作會失敗：get、set、delete

    def _do(self, what: str) -> None:
        if what in self.broken:
            raise OSError(f"{what} 失敗，內部訊息不該給人看")

    def get_password(self, service, username):
        self._do("get")
        return self.items.get((service, username))

    def set_password(self, service, username, password):
        self._do("set")
        if (service, username) in self.items:
            self.items[(f"{username}@{service}", username)] = self.items[(service, username)]
        self.items[(service, username)] = password

    def delete_password(self, service, username):
        self._do("delete")
        del self.items[(service, username)]


class FakePlatform:
    """一個假平台。requests 記下每個請求的 (方法, 路徑, Authorization, 內容)。

    errors 是接下來幾個請求要回的錯誤 (狀態碼, 標頭, 內容)，用完才正常回答；answer 是模型的回答，或回傳回答的函式。"""

    def __init__(self, key: str, *, models=(), answer="{}", usage=None, message=None, finish="stop"):
        self.key, self.models, self.answer, self.finish = key, list(models), answer, finish
        self.usage = usage or {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
        self.message = message or {}
        self.errors: list[tuple[int, dict, object]] = []
        self.requests: list[tuple[str, str, str | None, dict | None]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code, data, headers=None, kind="application/json"):
                body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
                self.send_response(code)
                for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), **(headers or {})}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _any(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                auth = self.headers.get("Authorization")
                fake.requests.append((self.command, self.path, auth, body))
                if fake.errors:
                    code, headers, data = fake.errors.pop(0)
                    return self._reply(code, data, headers)
                if auth != f"Bearer {fake.key}":  # 像真的平台一樣，把收到的金鑰遮一半放進訊息
                    got = (auth or "").removeprefix("Bearer ")
                    return self._reply(401, {"type": "error", "error": {
                        "message": f"Incorrect API key provided: {got[:8]}****{got[-4:]}.", "type": "invalid_request_error",
                        "code": "invalid_api_key"}})
                if self.path.split("?")[0].endswith("/models"):
                    return self._reply(200, {"object": "list", "data": [{"id": m, "object": "model", "type": "model"}
                                                                        for m in fake.models], "has_more": False})
                text = fake.answer(body) if callable(fake.answer) else fake.answer
                if not body.get("stream"):
                    return self._reply(200, {"choices": [{"index": 0, "finish_reason": fake.finish, "message": {
                        "role": "assistant", "content": text, **fake.message}}], "usage": fake.usage})
                events = [{"choices": [{"index": 0, "delta": {"content": text[:5]}}]},
                          {"choices": [{"index": 0, "delta": {"content": text[5:]}, "finish_reason": fake.finish}]},
                          {"choices": [], "usage": fake.usage}]
                data = "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events) + "data: [DONE]\n\n"
                self._reply(200, data.encode(), kind="text/event-stream")

            do_GET = do_POST = _any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def bodies(self) -> list[dict]:
        return [b for method, _, _, b in self.requests if method == "POST"]


def use(monkeypatch, platform: str, fake: FakePlatform) -> None:
    """把某個平台的官方網址換成假平台。"""
    if platform == "claude":
        monkeypatch.setattr(apikeys, "ANTHROPIC_URL", fake.url)
    else:
        monkeypatch.setitem(platforms.BASE_URLS, platform, fake.url + "/v1")
