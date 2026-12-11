"""OpenAI 相容伺服器後端（LM Studio、llama-server…）：用本機的假伺服器測，不需要真的模型。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from deckanvil import report
from deckanvil.pilot import openai_compat, settings
from deckanvil.pilot.backends import OpenAICompatBackend, make_backend
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST

ANSWER = {"reason": "對手剩 3 點，直接燒臉", "notes": "n", "action": "a1", "targets": [["p1"]], "keep": True,
          "cards": [], "attacks": [], "blocks": []}


class FakeServer:
    """假的 OpenAI 相容伺服器。requests 記下收到的每個 chat 請求。"""

    def __init__(self, *, ollama=False, thinking=True, content=None, finish="stop", models=("m1", "m2")):
        self.requests: list[dict] = []
        self.ollama, self.thinking, self.finish, self.models = ollama, thinking, finish, models
        self.content = json.dumps(ANSWER, ensure_ascii=False) if content is None else content
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, data):
                body = json.dumps(data, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/version" and fake.ollama:
                    return self._json(200, {"version": "0.40.21"})
                if self.path == "/v1/models":
                    return self._json(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in fake.models]})
                self._json(404, {"error": "not found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                if "reasoning_effort" in body and not fake.thinking:
                    return self._json(400, {"error": {"message": f'"{body["model"]}" does not support thinking'}})
                if not body.get("stream"):
                    return self._json(200, {
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": fake.content},
                                     "finish_reason": fake.finish}],
                        "usage": {"prompt_tokens": 3900, "completion_tokens": 140}})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [{"choices": [{"delta": {"reasoning_content": "想一下"}}]},
                          {"choices": [{"delta": {"content": "# 結論\n"}}]},
                          {"choices": [{"delta": {"content": "換牌建議"}, "finish_reason": fake.finish}]},
                          {"choices": [], "usage": {"prompt_tokens": 9000, "completion_tokens": 800}}]
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.httpd.server_port}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    servers = []

    def make(**kw):
        s = FakeServer(**kw)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.close()


def ask(be, req=SAMPLE_REQUEST):
    be.start_game(dict(SAMPLE_HELLO))
    return be.decide(json.loads(json.dumps(req)))


def test_decision_uses_json_schema_and_stable_system_prompt(server):
    s = server()
    be = OpenAICompatBackend("m1", base_url=s.base_url + "/")
    d1, d2 = ask(be), ask(be)
    assert d1.error is None and d1.answer == {"action": "a1", "targets": [["p1"]]}
    assert d1.usage == {"input_tokens": 3900, "output_tokens": 140} and d1.cost == 0
    body = s.requests[0]
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"]["required"][0] == "reason"
    assert body["reasoning_effort"] == "medium" and body["stream"] is False
    # 系統提示（含牌表）每次一樣，伺服器才能重用前綴快取
    assert s.requests[1]["messages"][0] == body["messages"][0]
    assert d2.error is None


def test_model_that_cannot_think_drops_reasoning_effort_once(server):
    s = server(thinking=False)
    be = OpenAICompatBackend("m1", effort="max", base_url=s.base_url)
    assert ask(be).error is None and ask(be).error is None
    efforts = [r.get("reasoning_effort") for r in s.requests]
    assert efforts == ["high", None, None]  # max → high；被拒絕一次之後就不再送


def test_truncated_output_delegates_with_context_hint(server):
    s = server(content='{"reason": "先', finish="length")
    d = ask(OpenAICompatBackend("m1", base_url=s.base_url))
    assert d.answer.get("delegate") is True and "context" in d.error


def test_ollama_address_is_refused_with_hint(server):
    s = server(ollama=True)
    info = openai_compat.list_models(s.base_url)
    assert info["ok"] is False and info["ollama"] is True and "Ollama" in info["error"]
    with pytest.raises(RuntimeError, match="Ollama"):
        OpenAICompatBackend("m1", base_url=s.base_url)


def test_unknown_model_and_bad_address(server):
    s = server()
    with pytest.raises(RuntimeError, match="m1、m2"):
        OpenAICompatBackend("nope", base_url=s.base_url)
    with pytest.raises(RuntimeError, match="http"):
        OpenAICompatBackend("m1", base_url="file:///C:/Windows/win.ini")
    assert openai_compat.list_models("ftp://x")["ok"] is False


def test_server_going_away_delegates_instead_of_crashing(server):
    s = server()
    be = OpenAICompatBackend("m1", base_url=s.base_url, timeout=5)
    s.close()
    d = ask(be)
    assert d.answer.get("delegate") is True and "OpenAI 相容伺服器" in d.error


def test_settings_profile_and_catalog(server):
    s = server()
    p = settings.normalize({"backend": "openai", "name": "LM Studio", "model": "m1", "base_url": s.base_url + "/"})
    assert p["base_url"] == s.base_url and p["timeout"] == 300
    assert settings.normalize({"backend": "ollama", "name": "x", "model": "m"})["base_url"] == settings.DEFAULT_BASE_URL
    with pytest.raises(settings.SettingsError, match="伺服器位址"):
        settings.normalize({"backend": "openai", "name": "x", "model": "m", "base_url": "javascript:alert(1)"})
    cat = settings.model_catalog(base_url=s.base_url)
    assert cat["openai"]["ok"] and [m["id"] for m in cat["openai"]["models"]] == ["m1", "m2"]
    r = settings.test_profile(p)
    assert r["ok"] and r["matches_expected"], r


def test_cli_backend_needs_model(server):
    with pytest.raises(RuntimeError, match="--model"):
        make_backend("openai", None, "medium")
    s = server()
    assert make_backend("openai", "m2", "low", base_url=s.base_url).model == "m2"


def test_report_streams_from_openai_server(server):
    s = server(thinking=False, finish="length")
    progress = []
    profile = {"backend": "openai", "model": "m1", "effort": "medium", "timeout": 300, "base_url": s.base_url}
    out = report._run_openai(profile, "系統", "資料", lambda text, status: progress.append(status))
    assert out["text"] == "# 結論\n換牌建議" and out["truncated"] is True
    assert out["usage"] == {"input_tokens": 9000, "output_tokens": 800}
    assert any("思考中" in p for p in progress) and progress[-1] == "撰寫中…"
    assert s.requests[-1]["stream"] is True and "reasoning_effort" not in s.requests[-1]


def test_report_refuses_ollama_address(server):
    s = server(ollama=True)
    with pytest.raises(report.ReportError, match="Ollama"):
        report._run_openai({"backend": "openai", "model": "m1", "base_url": s.base_url}, "s", "u", lambda *a: None)
