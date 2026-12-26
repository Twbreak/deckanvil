"""OpenAI 相容伺服器後端（LM Studio、llama-server…）：用本機的假伺服器測，不需要真的模型。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from deckanvil import report
from deckanvil.pilot import openai_compat, settings
from deckanvil.pilot.backends import OpenAICompatBackend, make_backend
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from featuremark import feature

ANSWER = {"reason": "對手剩 3 點，直接燒臉", "notes": "n", "action": "a1", "targets": [["p1"]], "keep": True,
          "cards": [], "attacks": [], "blocks": []}


class FakeServer:
    """假的 OpenAI 相容伺服器。requests 記下收到的每個 chat 請求。info 是 /models 每個模型多給的欄位，
    slots 有給時像 llama-server 一樣有 /props。"""

    def __init__(self, *, ollama=False, thinking=True, content=None, finish="stop", models=("m1", "m2"), info=None,
                 slots=None):
        self.requests: list[dict] = []
        self.info, self.slots = info or {}, slots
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
                    return self._json(200, {"object": "list", "data": [{"id": m, "object": "model", **fake.info}
                                                                       for m in fake.models]})
                if self.path == "/props" and fake.slots:
                    return self._json(200, {"total_slots": fake.slots})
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
    assert d.answer.get("delegate") is True and "context" in d.error and "max_tokens" not in d.error
    d = ask(OpenAICompatBackend("m1", base_url=s.base_url, sampling={"max_tokens": 50}))
    assert "max_tokens 50 或" in d.error  # 設了上限時，也可能是它太小


SAMPLING = {"temperature": 0, "top_p": 0.9, "max_tokens": 4000, "seed": 0,
            "chat_template_kwargs": {"enable_thinking": False}}


@feature("pilot.sampling")
def test_sampling_is_sent_as_is_and_recorded(server):
    """取樣參數原樣放進每個請求，並寫進駕駛設定（run.json、訓練檔用的 config）；0 也算有填。"""
    s = server(thinking=False)
    profile = settings.normalize({"backend": "openai", "name": "x", "model": "m1", "base_url": s.base_url, **SAMPLING})
    be = settings.make_backend(profile)
    assert ask(be).error is None
    assert len(s.requests) == 2  # 模型不會思考：拿掉 reasoning_effort 再送一次，取樣參數不能跟著不見
    assert "reasoning_effort" in s.requests[0] and "reasoning_effort" not in s.requests[1]
    for body in s.requests:
        assert {k: body[k] for k in SAMPLING} == SAMPLING
    assert {k: be.config()[k] for k in SAMPLING} == SAMPLING


@feature("pilot.sampling")
def test_unset_sampling_is_not_sent_or_recorded(server):
    s = server()
    profile = settings.normalize({"backend": "openai", "name": "x", "model": "m1", "base_url": s.base_url})
    be = settings.make_backend(profile)
    ask(be)
    assert set(s.requests[0]) == {"model", "messages", "response_format", "reasoning_effort", "stream"}
    assert not set(SAMPLING) & (set(profile) | set(be.config()))


@feature("pilot.sampling")
def test_server_model_info_is_recorded(server):
    """記下伺服器說的模型資訊；每次問都不一樣的欄位（created、permission）不留。"""
    vllm = {"created": 1, "owned_by": "vllm", "root": "/models/gemma-ft", "parent": None, "max_model_len": 16384,
            "permission": [{"id": "modelperm-123"}]}
    be = OpenAICompatBackend("m2", base_url=server(info=vllm).base_url)
    assert be.config()["server_model"] == {"owned_by": "vllm", "root": "/models/gemma-ft", "max_model_len": 16384}
    llama = server(info={"owned_by": "llamacpp", "meta": {"n_params": 7}}, slots=4)
    assert OpenAICompatBackend("m1", base_url=llama.base_url).config()["server_model"] == \
        {"owned_by": "llamacpp", "meta": {"n_params": 7}, "slots": 4}
    assert "server_model" not in OpenAICompatBackend("m1", base_url=server().base_url).config()  # 伺服器只給名稱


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
    assert "response_format" not in s.requests[-1]  # 報告是一般文字
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    report._run_openai(profile, "系統", "資料", lambda *a: None, schema=schema)
    assert s.requests[-1]["response_format"]["json_schema"] == {"name": "answer", "strict": True, "schema": schema}


def test_report_runner_passes_schema_to_claude(monkeypatch):
    import anthropic
    from types import SimpleNamespace as NS

    sent = []

    class Stream:
        text_stream = ["{}"]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return NS(usage=NS(input_tokens=1, output_tokens=1), stop_reason="end_turn")
    client = NS(messages=NS(stream=lambda **kw: sent.append(kw) or Stream()))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: client)
    profile = {"model": "m", "effort": "low"}
    schema = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}}, "required": ["n"], "additionalProperties": False}
    report._run_claude(profile, "s", "u", lambda *a: None)
    report._run_claude(profile, "s", "u", lambda *a: None, schema=schema)
    assert sent[0]["output_config"] == {"effort": "low"} and sent[1]["output_config"]["effort"] == "low"
    fmt = sent[1]["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["properties"] == {"n": {"type": "integer"}}  # 不支援的限制拿掉


def test_report_refuses_ollama_address(server):
    s = server(ollama=True)
    with pytest.raises(report.ReportError, match="Ollama"):
        report._run_openai({"backend": "openai", "model": "m1", "base_url": s.base_url}, "s", "u", lambda *a: None)


@feature("pilot.tactics")
def test_mcp_before_real_choice(server):
    from deckanvil.pilot import tactics, records

    lines = [[{"kind": "priority", "action": "pass"}], [{"kind": "priority", "action": "a1"}]]
    s = server(content=json.dumps(dict(ANSWER, intent="compare", simulate=lines, notes="hypothetical")))
    profile = settings.normalize(dict(backend="openai", name="T", model="m1", base_url=s.base_url, tactics=True))
    be = settings.make_backend(profile, keep_prompts=True)
    be.start_game(SAMPLE_HELLO)
    assert be.tactics and be.config()["tactics"]

    class Simulation:
        def run(self, lines):
            assert [line[0]["action"] for line in lines] == ["pass", "a1"]
            assert not be.notes
            s.content = json.dumps(dict(ANSWER, notes="committed", simulate=[]))
            return {"results": [{"status": "resolved", "decision": SAMPLE_REQUEST}, {"status": "illegal"}]}

    with tactics.connect(Simulation()) as rpc:
        assert rpc("tools/list")["tools"][0]["name"] == "forge_simulate"
        d = be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert len(s.requests) == 2
    schema = s.requests[0]["response_format"]["json_schema"]["schema"]
    assert schema["required"] == list(schema["properties"]) == [
        "intent", "reason", "simulate", "notes", "action", "pay", "modes", "x", "targets"]
    simple, advanced = schema["properties"]["simulate"]["anyOf"]
    assert "kind" not in simple["items"]["properties"] and "pay" in simple["items"]["required"]
    steps = {v["properties"]["kind"]["enum"][0]: v["required"] for v in advanced["items"]["items"]["anyOf"]}
    # 進階格式每種 kind 只帶那種決策的欄位
    assert steps["priority"] == ["kind", "action", "pay", "modes", "x", "targets"]
    assert steps["response"] == ["kind", "action", "targets", "pay"]
    assert steps["attack"] == ["kind", "attacks"] and "mulligan" not in steps
    assert "resolved" in d.prompt and "illegal" in d.prompt and "hypothetical" not in d.prompt
    assert d.answer == {"action": "a1", "targets": [["p1"]]}
    assert d.usage == {"input_tokens": 7800, "output_tokens": 280}
    assert be.notes == "committed" and be.mcp is None
    start = {"hello": SAMPLE_HELLO, "pilot": be.config()}
    assert records.rebuild_prompt({"obs": SAMPLE_REQUEST, "response": d.response}, start) == d.prompt
    ask(be)
    assert "simulate" not in s.requests[-1]["response_format"]["json_schema"]["schema"]["properties"]


def test_tactics_rejects_delegation_and_untrusted_job_fields():
    from deckanvil.pilot.tactics import Preview, connect

    preview = Preview(None, None, {})
    with connect(preview) as rpc:
        for lines in ([], [[]], [[{"kind": "priority", "delegate": True}]],
                      [[{"kind": "priority", "action": "pass", "decks": ["other"]}]],
                      [[{"kind": "attack", "attacks": []}]], [[{"kind": "priority", "action": "pass"}]] * 5):
            assert rpc("tools/call", {"name": "forge_simulate", "arguments": {"lines": lines}})["isError"]
    assert preview.calls == 0


def test_tactics_round_limit_does_not_play_hypothetical_action(server):
    lines = [[{"kind": "priority", "action": "a1"}]]
    s = server(content=json.dumps(dict(ANSWER, simulate=lines, notes="only a plan")))
    be = OpenAICompatBackend("m1", base_url=s.base_url)
    be.start_game(SAMPLE_HELLO)
    be.notes = "unchanged"
    calls = []

    def rpc(method, args):
        calls.append(method)
        return {"isError": True, "content": [{"text": "timeout"}]}

    d = be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert calls == ["tools/call", "tools/call"]
    assert d.answer == {"action": "pass"} and d.error
    assert be.notes == "unchanged" and d.notes is None
    assert len(s.requests) == 3
    assert "simulate" not in s.requests[-1]["response_format"]["json_schema"]["schema"]["properties"]


def test_tactics_sanitizes_replay_and_reuses_deal(monkeypatch):
    from deckanvil.pilot import prompt

    from types import SimpleNamespace
    from deckanvil import branch
    from deckanvil.pilot import tactics

    seeds = []

    def run(cmd, **kwargs):
        job = json.loads(kwargs["input"])
        seeds.append(job["tasks"][0]["seed"])
        row = {"type": "playout", "candidate": "0", "status": "resolved", "kept": ["secret"],
               "reason": "secret", "deal_id": "secret",
               "observation": {"kind": "priority", "state": {"name": "opponent-private"},
                               "recent": ["secret"], "previous": {"notes": "secret"}}}
        return SimpleNamespace(stdout="DECKANVIL " + json.dumps(row))

    monkeypatch.setattr(branch, "_command", lambda *args: ["java"])
    monkeypatch.setattr(tactics.subprocess, "run", run)
    preview = tactics.Preview(SimpleNamespace(forge_dir="."), None, {}, "opponent-private")
    for _ in range(prompt.MAX_SIMULATIONS + prompt.MAX_CONTINUATIONS):
        output = preview.run([[{"kind": "priority", "action": "pass"}]])
        assert "secret" not in str(output) and "opponent-private" not in str(output)
    assert len(set(seeds)) == 1
    with pytest.raises(ValueError):
        preview.run([[{"kind": "priority", "action": "pass"}]])


@feature("pilot.responses")
def test_opponent_response_uses_public_evidence(server):
    from deckanvil.pilot import tactics
    move = {"kind": "priority", "action": "a1", "targets": [["p1"]]}
    response = {"kind": "response", "action": "Counterspell", "targets": [["s1"]], "pay": ["42:U", "43:U"]}
    lines = [[move], [move, response]]
    s = server(content=json.dumps(dict(ANSWER, simulate=lines)))
    be = OpenAICompatBackend("m1", base_url=s.base_url, keep_prompts=True)
    be.tactics = True
    be.start_game(SAMPLE_HELLO)
    be.opponent_cards = ["Mana Leak", "Island"]

    class Scenario:
        def run(self, lines):
            assert lines == [[move], [move, response]]
            s.content = json.dumps(dict(ANSWER, simulate=[], action="pass", targets=[]))
            return {"results": [{"status": "game_over", "winner": 0},
                                {"status": "resolved", "decision": SAMPLE_REQUEST}]}

    with tactics.connect(Scenario()) as rpc:
        result = be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert len(s.requests) == 2 and result.answer["action"] == "pass"
    assert "Mana Leak、Island" in result.prompt
    assert "牌型線索" in s.requests[0]["messages"][-1]["content"]
    assert "持有至少一張" in result.prompt
    assert "Azorius Control" not in json.dumps(s.requests)
    assert "game_over" in result.prompt and "resolved" in result.prompt
    assert be.opponent_cards == ["Mana Leak", "Island"]


def test_invalid_response_cannot_select_opponent_cards_or_delegate():
    from deckanvil.pilot.tactics import Preview
    move = {"kind": "priority", "action": "a1"}
    response = {"kind": "response", "action": "Counterspell", "targets": [["s1"]], "pay": ["42:U", "43:U"]}
    preview = Preview(None, None, {})
    for line in ([response], [move, {k: v for k, v in response.items() if k != "pay"}],
                 [move, response, response], [move, dict(response, action="a1")],
                 [move, dict(response, delegate=True)], [move, dict(response, card=12)],
                 [move, dict(response, targets=[])], [move, dict(response, targets=[["s1", "s2"]])]):
        with pytest.raises(ValueError):
            preview.run([line])
    assert preview.calls == 0


def test_known_counterspell_does_not_force_mcp_or_change_move(server):
    from copy import deepcopy

    s = server(content=json.dumps(dict(ANSWER, intent="play", simulate=[])))
    be = OpenAICompatBackend("m1", base_url=s.base_url, keep_prompts=True)
    be.tactics = True
    be.start_game(SAMPLE_HELLO)
    req = deepcopy(SAMPLE_REQUEST)
    req["state"]["opponent"]["revealed_hand"] = [{"id": 70, "name": "Counterspell"}]

    def unexpected_rpc(*args):
        pytest.fail("風險提示不應自行啟動推演")

    result = be.decide_with_tools(req, unexpected_rpc)
    assert "Counterspell（已展示在手）" in result.prompt
    assert result.answer == {"action": "a1", "targets": [["p1"]]}
    assert len(s.requests) == 1


@pytest.mark.parametrize("intent,lines", [("play", [[{"kind": "priority", "action": "pass"}]]),
                                           ("compare", [])])
def test_inconsistent_intent_never_runs_or_commits_a_plan(server, intent, lines):
    s = server(content=json.dumps(dict(ANSWER, intent=intent, simulate=lines, notes="hypothesis")))
    be = OpenAICompatBackend("m1", base_url=s.base_url, keep_prompts=True)
    be.tactics = True
    be.start_game(SAMPLE_HELLO)
    result = be.decide_with_tools(SAMPLE_REQUEST, lambda *_: pytest.fail("ambiguous request"))
    assert len(s.requests) == 3
    assert result.error and result.answer == {"action": "pass"}
    assert not be.notes


def test_flat_comparison_preserves_model_payments_and_targets(server):
    moves = [dict(action="a1", targets=[[target]], pay=[source], modes=[], x=0)
             for target, source in [("70", "11:R"), ("p1", "12:R")]]
    s = server(content=json.dumps(dict(ANSWER, intent="compare", simulate=moves)))
    be = OpenAICompatBackend("m1", base_url=s.base_url)
    be.start_game(SAMPLE_HELLO)
    calls = []

    def rpc(method, params):
        calls.append(params["arguments"]["lines"])
        s.content = json.dumps(dict(ANSWER, intent="play", simulate=[], action="pass", targets=[]))
        return {"isError": False, "structuredContent": {"results": [{"status": "resolved"}] * 2}}

    result = be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert calls == [[[dict(kind="priority", **m)] for m in moves]]
    assert result.answer["action"] == "pass"


def test_mcp_repairs_and_resumes_only_selected_lines(server):
    from deckanvil.pilot import tactics
    from copy import deepcopy

    opening = dict(action="a1", pay=["31:R"], targets=[["p1"]], x=0, modes=[])
    other = dict(opening, action="a2")
    s = server(content=json.dumps(dict(ANSWER, intent="compare", simulate=[opening, other])))
    be = OpenAICompatBackend("m1", base_url=s.base_url)
    be.start_game(SAMPLE_HELLO)
    calls = []

    def rpc(method, params):
        calls.append(params["arguments"]["lines"])
        if len(calls) == 1:
            obs = deepcopy(SAMPLE_REQUEST)
            obs.update(kind="scry", candidates=[dict(id=72, name="Mountain")])
            results = [dict(status="illegal", payment="還欠 {1}"), dict(status="needs_choice", decision=obs)]
            s.content = json.dumps(dict(ANSWER, intent="compare", simulate=[
                dict(resume=2, arrange=[dict(id=72, to="bottom")]), dict(repair=1, pay=["31:R", "44:R"])]))
        else:
            results = [dict(status="resolved"), dict(status="game_over", winner=0)]
            s.content = json.dumps(dict(ANSWER, action="pass", targets=[]))
        return {"isError": False, "structuredContent": {"results": results}}

    d = be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert d.answer["action"] == "pass"
    assert calls[1] == [[dict(other, kind="priority"), dict(kind="scry", cards=[], bottom=[72])],
                        [dict(opening, kind="priority", pay=["31:R", "44:R"])]]
    assert calls[0][0][0]["pay"] == ["31:R"]
    schema = s.requests[1]["response_format"]["json_schema"]["schema"]
    short, advanced = schema["properties"]["simulate"]["anyOf"]
    assert [v["required"] for v in short["items"]["anyOf"]] == [
        ["repair", "pay"], ["resume", "arrange"]]
    # 補選的 schema 依那一題的候選收緊
    arrange = short["items"]["anyOf"][1]["properties"]["arrange"]
    assert arrange["minItems"] == arrange["maxItems"] == 1 and arrange["items"]["properties"]["id"]["enum"] == [72]
    # 歷程留模型自己的寫法，送給工具的是引擎的欄位（上面的 calls[1]）
    assert '"arrange": [{"id": 72, "to": "bottom"}]' in s.requests[2]["messages"][-1]["content"]
    assert advanced["items"]["type"] == "array"
    assert "resume=2" in s.requests[1]["messages"][-1]["content"]
    assert "repair=1" in s.requests[1]["messages"][-1]["content"]
    for invalid in [dict(resume=0), dict(repair=True, pay=[]), dict(resume=1, arrange=[]),
                    dict(repair=1, action="pass", pay=[])]:
        with pytest.raises(ValueError):
            tactics.expand_move(invalid, [dict(status="illegal", payment="還欠 {1}")])


@feature("pilot.errors")
def test_rejected_continuation_names_the_wrong_ids(server):
    """接續補選又被退回時，錯誤物件指出漏掉和重複的編號，欄位用模型看到的名稱；引擎原文不會出現。"""
    from copy import deepcopy

    opening = dict(action="a1", pay=["31:R"], targets=[["p1"]], x=0, modes=[])
    s = server(content=json.dumps(dict(ANSWER, intent="compare", simulate=[opening])))
    be = OpenAICompatBackend("m1", base_url=s.base_url)
    be.start_game(SAMPLE_HELLO)
    calls = []

    def rpc(method, params):
        calls.append(params["arguments"]["lines"])
        if len(calls) == 1:
            obs = deepcopy(SAMPLE_REQUEST)
            obs.update(kind="scry", candidates=[dict(id=72, name="Mountain"), dict(id=73, name="Shock")])
            s.content = json.dumps(dict(ANSWER, intent="compare", simulate=[
                dict(resume=1, arrange=[dict(id=72, to="top"), dict(id=72, to="bottom")])]))
            return {"isError": False, "structuredContent": {"results": [dict(status="needs_choice", decision=obs)]}}
        s.content = json.dumps(dict(ANSWER, action="pass", targets=[]))
        return {"isError": False, "structuredContent": {"results": [
            dict(status="illegal", error=dict(code="INVALID_CHOICE", field="cards", retryable=True))]}}

    be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert calls[1][0][-1] == dict(kind="scry", cards=[72], bottom=[72])  # 重複的照送，不替模型改
    last = s.requests[2]["messages"][-1]["content"]
    assert ('"error": {"code": "INVALID_CHOICE", "field": "arrange", "retryable": true, '
            '"missing_ids": [73], "duplicate_ids": [72]}') in last


_FLAT = dict(action="a1", pay=["11:R", "12:R"], modes=[], x=0, targets=[["p1"]])


@feature("pilot.tactics")
@pytest.mark.parametrize("simulate,reason", [
    ([dict(resume=3, arrange=[dict(id=1, to="top")])], "未知路線編號「3」：還沒有可以延續的路線"),
    ([[dict(kind="priority", action="a1", pay=[]), dict(kind="scry", cards=[1], bottom=[])]], "arrange 要是陣列"),
    ([_FLAT, [dict(kind="priority", action="pass")]], "扁平格式和進階格式不可混用"),
    ([[dict(action="pass")]], "每一步都要填 kind"),
    ([[dict(kind="attack_everything")]], "不支援的 kind「attack_everything」"),
    ([_FLAT] * 5, "最多四條路線"),
])
def test_plan_errors_tell_the_model_what_to_fix(server, simulate, reason):
    """路線格式錯了，下一輪的提示寫出具體原因，不是籠統的「推演失敗」；這些錯誤不會呼叫工具。"""
    s = server(content=json.dumps(dict(ANSWER, intent="compare", simulate=simulate)))
    be = OpenAICompatBackend("m1", base_url=s.base_url)
    be.start_game(SAMPLE_HELLO)
    be.decide_with_tools(SAMPLE_REQUEST, lambda *_: pytest.fail("格式錯的路線不該送去推演"))
    second = s.requests[1]["messages"][-1]["content"]
    assert reason in second and "推演失敗" not in second


def test_continuation_errors_name_the_line_and_fields():
    from deckanvil.pilot import tactics

    done = [dict(status="resolved", line=[dict(kind="priority", action="a1")])]
    with pytest.raises(tactics.PlanError, match="路線 1 不需要補選或修正付款"):
        tactics.expand_move(dict(resume=1, arrange=[]), done)
    with pytest.raises(tactics.PlanError, match="本題的路線編號是 1～1"):
        tactics.expand_move(dict(repair=2, pay=[]), done)
    unpaid = [dict(status="illegal", payment="還欠 {1}", line=[dict(kind="priority", action="a1")])]
    with pytest.raises(tactics.PlanError, match="路線 1 只能填 repair 和 pay"):
        tactics.expand_move(dict(repair=1, action="pass", pay=[]), unpaid)


def test_tool_returns_plan_errors_but_hides_internal_ones():
    from deckanvil.pilot import tactics

    class Internal:
        def run(self, lines):
            raise ValueError("Forge 內部狀態：對手手牌 Counterspell")

    with tactics.connect(tactics.Preview(None, None, {})) as rpc:
        bad = rpc("tools/call", {"name": "forge_simulate", "arguments": {"lines": [[{"kind": "attack", "attacks": []}]]}})
    assert bad["isError"] and bad["content"][0]["text"] == "第一步要是 priority"
    with tactics.connect(Internal()) as rpc:
        hidden = rpc("tools/call", {"name": "forge_simulate", "arguments": {"lines": [[{"kind": "priority"}]]}})
    assert hidden["isError"] and hidden["content"][0]["text"] == "無法完成推演"


# Claude 結構化輸出會退回（400）的寫法，照 https://platform.claude.com/docs/en/build-with-claude/structured-outputs/schema-rules
_CLAUDE_REJECTS = {"oneOf", "not", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
                   "minLength", "maxLength", "maxItems", "uniqueItems"}


def _claude_rejects(schema, path="$") -> list[str]:
    if isinstance(schema, list):
        return [p for i, s in enumerate(schema) for p in _claude_rejects(s, f"{path}[{i}]")]
    if not isinstance(schema, dict):
        return []
    problems = [f"{path}.{k}" for k in schema if k in _CLAUDE_REJECTS]
    if schema.get("minItems", 0) > 1:
        problems.append(f"{path}.minItems")
    if "anyOf" in schema and {"type", "properties"} & set(schema):
        problems.append(f"{path}.anyOf 旁邊有 type 或 properties")
    if schema.get("type") == "object" and schema.get("additionalProperties") is not False:
        problems.append(f"{path}.additionalProperties 不是 false")
    if any(isinstance(v, (dict, list)) for v in schema.get("enum", [])):
        problems.append(f"{path}.enum 有複合型別")
    for key, value in schema.items():
        if key == "properties":
            problems += [p for name, s in value.items() for p in _claude_rejects(s, f"{path}.{name}")]
        elif key in ("items", "anyOf", "allOf"):
            problems += _claude_rejects(value, f"{path}.{key}")
    return problems


def _count(schema, key) -> int:
    if isinstance(schema, list):
        return sum(_count(s, key) for s in schema)
    if not isinstance(schema, dict):
        return 0
    return (key in schema) + sum(_count(v, key) for k, v in schema.items() if k != "enum")


@feature("pilot.tactics")
def test_claude_gets_schemas_its_api_accepts():
    """Claude 不支援 minLength／maxLength 等限制，戰術推演的 schema 照原樣送會整題被退回、交給 Forge AI。
    送給 Claude 的每一份 schema（推演、補選、實戰）都要拿掉這些限制，其他後端照舊。"""
    from copy import deepcopy
    from types import SimpleNamespace

    import anthropic

    from deckanvil.pilot import prompt
    from deckanvil.pilot.backends import ClaudeBackend

    assert _claude_rejects(prompt.TACTICAL_SCHEMA), "檢查器要抓得到原本會被退回的 schema"
    be = ClaudeBackend.__new__(ClaudeBackend)  # 不建 API client
    be.anthropic = anthropic
    be.model, be.effort, be.instructions, be.fallbacks, be.keep_prompts = "m", "medium", "", False, False
    be.tactics = True
    sent = []
    replies = iter([dict(ANSWER, intent="compare", simulate=[_FLAT, dict(_FLAT, action="a2", targets=[])]),
                    dict(ANSWER, intent="play", simulate=[], action="a1"),
                    ANSWER])

    def create(**kw):
        sent.append(kw["output_config"]["format"]["schema"])
        text = json.dumps(next(replies), ensure_ascii=False)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1))

    def rpc(method, params):
        obs = deepcopy(SAMPLE_REQUEST)
        obs.update(kind="scry", candidates=[dict(id=72, name="Mountain")])
        return {"isError": False, "structuredContent": {"results": [
            dict(status="illegal", payment="還欠 {1}"), dict(status="needs_choice", decision=obs)]}}

    be.client = SimpleNamespace(messages=SimpleNamespace(create=create))
    be.start_game(SAMPLE_HELLO)
    req = dict(SAMPLE_REQUEST, mana_sources=[dict(id=i, name="Mountain", colors=["R"], tapped=False) for i in (11, 12, 13, 14)])
    d = be.decide_with_tools(req, rpc)
    assert d.answer["action"] == "a1" and not d.error
    be.decide(SAMPLE_REQUEST)
    tactical, followup, plain = sent
    assert tactical["properties"]["simulate"]["anyOf"][0]["items"]["properties"]["pay"]["items"]["enum"][0] == "11:R"
    assert [v["required"][0] for v in followup["properties"]["simulate"]["anyOf"][0]["items"]["anyOf"]] == [
        "repair", "resume"]
    assert "simulate" not in plain["properties"]
    for schema in sent:
        assert _claude_rejects(schema) == []
        assert _count(schema, "anyOf") <= 16  # Claude 每個請求最多 16 個聯合型別
    # 只改送給 Claude 的副本，vLLM／Ollama 仍然用長度限制擋住過長的理由和筆記
    assert prompt.TACTICAL_SCHEMA["properties"]["notes"]["maxLength"] == 160


def test_preview_replay_isolation_and_redaction(monkeypatch):
    from types import SimpleNamespace
    from deckanvil import branch
    from deckanvil.pilot import tactics

    batches = []

    def run(cmd, **kwargs):
        job = json.loads(kwargs["input"])
        batches.append(job["tasks"])
        rows = [dict(candidate="0", status="illegal", reason="pay 不夠付：還欠 {1}{R}（secret）"),
                dict(candidate="1", status="diverged", reason="secret")]
        if len(batches) == 2:
            rows = [dict(candidate="1", status="ok", winner=1, reason="secret")]
        return SimpleNamespace(stdout="\n".join("DECKANVIL " + json.dumps(dict(row, type="playout"))
                                                for row in rows))

    monkeypatch.setattr(branch, "_command", lambda *args: ["java"])
    monkeypatch.setattr(tactics.subprocess, "run", run)
    preview = tactics.Preview(SimpleNamespace(forge_dir="."), None, {})
    output = preview.run([[dict(kind="priority", action="a1")], [dict(kind="priority", action="pass")]])
    assert batches[1] == [batches[0][1]] and preview.calls == 1
    # 只回錯誤代碼和抽出的費用符號，原因的其餘文字不給模型
    assert output["results"][0]["error"] == {"code": "INSUFFICIENT_MANA", "field": "pay", "retryable": True,
                                             "missing": "{1}{R}"}
    assert output["results"][1]["status"] == "game_over"
    assert "secret" not in str(output)


def test_first_divergence_is_rechecked_once_and_never_accepted_on_mismatch(monkeypatch):
    from types import SimpleNamespace
    from deckanvil import branch
    from deckanvil.pilot import tactics

    batches = []

    def run(cmd, **kwargs):
        batches.append(json.loads(kwargs["input"]))
        return SimpleNamespace(stdout="DECKANVIL " + json.dumps(
            dict(type="playout", candidate="0", status="diverged", reason="secret")))

    monkeypatch.setattr(branch, "_command", lambda *args: ["java"])
    monkeypatch.setattr(tactics.subprocess, "run", run)
    preview = tactics.Preview(SimpleNamespace(forge_dir="."), None, {})
    output = preview.run([[dict(kind="priority", action="pass")]])
    assert len(batches) == 2 and batches[0] == batches[1]
    assert output["results"] == [{"status": "diverged", "isolated_retry": True}]


@feature("pilot.tactics")
def test_recheck_gives_a_searching_opponent_more_time(monkeypatch):
    """對手選了會試算的難度：第一次用跟實戰一樣的設定檔，分歧後換成放寬試算時間的那份再試一次。"""
    from types import SimpleNamespace
    from deckanvil import branch
    from deckanvil.pilot import tactics

    used = []

    def run(cmd, **kwargs):
        job = json.loads(kwargs["input"])
        used.append((job["ai"]["dir"], job["ai"]["profiles"], job["ai"]["search"]))
        row = dict(type="playout", candidate="0", status="diverged" if len(used) == 1 else "ok", winner=0, life=[3, 0])
        return SimpleNamespace(stdout="DECKANVIL " + json.dumps(row))

    monkeypatch.setattr(branch, "_command", lambda *args: ["java"])
    monkeypatch.setattr(tactics.subprocess, "run", run)
    ai = {"dir": "d", "profiles": {"1": "Default@Hardest"}, "search": {"1": "max"}, "retry_profiles": {"1": "Default@Hardest+"}}
    out = tactics.Preview(SimpleNamespace(forge_dir="."), None, {"ai": ai}).run([[dict(kind="priority", action="pass")]])
    assert used == [("d", {"1": "Default@Hardest"}, {"1": "max"}), ("d", {"1": "Default@Hardest+"}, {"1": "max"})]
    assert out["results"][0]["status"] == "game_over"


@feature("pilot.tactics")
def test_preview_plays_the_opponent_at_the_same_level(tmp_path, monkeypatch):
    """推演的工作要帶上對手的難度，不然另一個 Forge 用預設 AI 重打，後面每一題都分歧。"""
    import socket
    from deckanvil.pilot import tactics
    from deckanvil.pilot.backends import Backend, Decision
    from deckanvil.pilot.bridge import PilotBridge

    jobs = []
    real = tactics.Preview

    def spy(env, classes, job, hidden):
        jobs.append(job)
        return real(env, classes, job, hidden)

    class Planner(Backend):
        name, model, tactics = "rec", "rec-1", True

        def start_game(self, hello):
            pass

        def decide_with_tools(self, req, rpc):
            return Decision({"action": "pass"})

    monkeypatch.setattr(tactics, "Preview", spy)
    ai = {"profiles": {"1": "Reckless"}, "search": {}, "retry_profiles": {"1": "Reckless"}}
    bridge = PilotBridge({0: Planner()}, tmp_path, accept_timeout=5)
    bridge.preview = (None, None, [], 1, ai)
    bridge.start()
    with socket.create_connection(("127.0.0.1", bridge.port)) as sock:
        f = sock.makefile("rw", encoding="utf-8", newline="\n")
        for msg in (dict(SAMPLE_HELLO, seat=0), dict(SAMPLE_REQUEST, id=1, seat=0)):
            f.write(json.dumps(msg) + "\n")
            f.flush()
        assert f.readline()
        f.write(json.dumps({"type": "bye"}) + "\n")
        f.flush()
    bridge.join(5)
    assert bridge.error is None and [j["ai"] for j in jobs] == [ai]


def _scripted(be, s, replies):
    """每問一次模型，就換成下一個回答。"""
    replies = iter(replies)
    real = be.decide

    def decide(req):
        s.content = json.dumps(next(replies), ensure_ascii=False)
        return real(req)

    be.decide = decide


@feature("pilot.tactics")
def test_format_fixes_do_not_use_up_simulations(server):
    """格式錯了退回不算推演次數：錯一次之後還能真的推演兩次。路線編號只算真的路線。"""
    s = server()
    be = OpenAICompatBackend("m1", base_url=s.base_url, keep_prompts=True)
    be.start_game(SAMPLE_HELLO)
    compare = dict(ANSWER, intent="compare", simulate=[_FLAT])
    _scripted(be, s, [dict(compare, simulate=[_FLAT, [dict(kind="priority", action="pass")]]),
                      compare, compare, dict(ANSWER, intent="play", simulate=[])])
    calls = []

    def rpc(method, params):
        calls.append(params)
        return {"isError": False, "structuredContent": {"results": [{"status": "resolved"}]}}

    d = be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert len(calls) == 2 and len(s.requests) == 4
    from deckanvil.pilot import prompt
    assert (f"每題最多推演 {prompt.MAX_SIMULATIONS} 次" in prompt.TACTICAL_RULES
            and f"最多退回 {prompt.MAX_FORMAT_FIXES} 次" in prompt.TACTICAL_RULES
            and f"另外算，最多 {prompt.MAX_CONTINUATIONS} 次" in prompt.TACTICAL_RULES)
    assert d.answer["action"] == "a1" and not d.error
    assert d.response["budget"] == {"simulations": 2, "format_fixes": 1, "continuations": 0}
    assert d.response["plan_errors"][0]["code"] == "INVALID_PLAN_FORMAT"
    second = s.requests[1]["messages"][-1]["content"]
    assert "本題推演還剩 2 次，格式修正還剩 1 次" in second and "扁平格式和進階格式不可混用" in second
    third = s.requests[2]["messages"][-1]["content"]
    assert '"line_id": 1' in third and "本題推演還剩 1 次" in third
    final = s.requests[3]["response_format"]["json_schema"]["schema"]
    assert final["required"] == ["reason", "notes", "action", "pay", "modes", "x", "targets"]
    assert '"line_id": 2' in d.prompt


@feature("pilot.tactics")
def test_line_stops_at_the_unexpected_choice_and_can_go_on(server):
    """下一步跟引擎問的不同：路線留下走過的部分，寫明第幾步、現在要決定什麼；接著補選不佔推演次數。"""
    s = server()
    be = OpenAICompatBackend("m1", base_url=s.base_url, keep_prompts=True)
    be.start_game(SAMPLE_HELLO)
    first = [dict(kind="priority", action="a1", pay=[]), dict(kind="trigger_choices", modes=[], targets=[["92"]], x=0, pay=[])]
    compare = dict(ANSWER, intent="compare")
    _scripted(be, s, [dict(compare, simulate=[first]), dict(compare, simulate=[first]),  # 新路線的 2 次用完
                      dict(compare, simulate=[dict(resume=1, cards=[16])]),
                      dict(compare, simulate=[first]),  # 沒有推演次數了，只能接續
                      dict(ANSWER, intent="play", simulate=[])])
    ask = dict(SAMPLE_REQUEST, kind="sacrifice", min=1, max=1, prompt="支付費用", candidates=[dict(id=16, name="Goblin")])
    sent = []

    def rpc(method, params):
        line, = params["arguments"]["lines"]
        sent.append([x["kind"] for x in line])
        row = (dict(status="resolved", used=2) if line[-1]["kind"] == "sacrifice" else
               dict(status="needs_choice", used=1, mismatch=dict(step=2, planned="trigger_choices", asked="sacrifice"), decision=ask))
        return {"isError": False, "structuredContent": {"results": [row]}}

    d = be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert sent == [["priority", "trigger_choices"]] * 2 + [["priority", "sacrifice"]]
    second, third = (s.requests[i]["messages"][-1]["content"] for i in (1, 2))
    assert "第 2 步你寫的是 trigger_choices，但現在要決定的是 sacrifice" in second and "resume=1, cards" in second
    assert '"targets": [["92"]]' not in second.split("以下為假設推演")[1]  # 沒走到的步驟不留在路線裡
    assert "本題推演還剩 0 次" in third and "補選或修正付款還剩 4 次" in third
    simulate = s.requests[2]["response_format"]["json_schema"]["schema"]["properties"]["simulate"]
    assert {k for x in simulate["items"]["anyOf"] for k in x["properties"]} == {"resume", "cards"}  # 只剩接續
    assert d.answer["action"] == "a1" and not d.error
    assert d.response["budget"] == {"simulations": 2, "format_fixes": 1, "continuations": 1}


@feature("pilot.tactics")
def test_going_on_after_combat_repeats_the_automatic_passes(server):
    """攻擊後自動讓過才走到的選擇：接續時要連自動讓過的一起重走，不然會停在宣告攻擊。"""
    s = server()
    be = OpenAICompatBackend("m1", base_url=s.base_url, keep_prompts=True)
    be.start_game(SAMPLE_HELLO)
    done = dict(kind="priority", action="pass", pay=[])
    attack = dict(kind="attack", attacks=[dict(attacker=9, defender="p1")])
    compare = dict(ANSWER, intent="compare")
    _scripted(be, s, [dict(compare, simulate=[[done, attack]]), dict(compare, simulate=[dict(resume=1, cards=[16])]),
                      dict(ANSWER, intent="play", simulate=[])])
    ask = dict(SAMPLE_REQUEST, kind="sacrifice", min=1, max=1, prompt="選一個", candidates=[dict(id=16, name="Goblin")])
    sent = []

    def rpc(method, params):
        line, = params["arguments"]["lines"]
        sent.append([x.get("action") or x["kind"] for x in line])
        row = (dict(status="needs_choice", used=2, path=[0, -1, 1, -1, -1], decision=ask) if len(sent) == 1 else
               dict(status="resolved", used=6, path=[0, 1, 2, 3, 4, 5]))
        return {"isError": False, "structuredContent": {"results": [row]}}

    be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert sent == [["pass", "attack"], ["pass", "pass", "attack", "pass", "pass", "sacrifice"]]


@feature("pilot.tactics")
def test_illegal_step_is_numbered(server):
    s = server()
    be = OpenAICompatBackend("m1", base_url=s.base_url, keep_prompts=True)
    be.start_game(SAMPLE_HELLO)
    line = [dict(kind="priority", action="a1", pay=[]), dict(kind="attack", attacks=[dict(attacker=9, defender="p1")])]
    _scripted(be, s, [dict(ANSWER, intent="compare", simulate=[line]), dict(ANSWER, intent="play", simulate=[])])
    error = {"code": "INVALID_ASSIGNMENT", "field": "attacks", "retryable": True}
    be.decide_with_tools(SAMPLE_REQUEST, lambda *a: {"isError": False, "structuredContent": {
        "results": [dict(status="illegal", used=2, error=error)]}})
    assert '"step": 2' in s.requests[1]["messages"][-1]["content"]


@feature("pilot.tactics")
def test_tool_format_errors_count_as_fixes_and_end_the_loop(server):
    s = server(content=json.dumps(dict(ANSWER, intent="compare", simulate=[_FLAT])))
    be = OpenAICompatBackend("m1", base_url=s.base_url)
    be.start_game(SAMPLE_HELLO)
    calls = []

    def rpc(method, params):
        calls.append(params)
        return {"isError": True, "content": [{"type": "text", "text": "路線 1 只能填 repair 和 pay"}],
                "structuredContent": {"error": {"code": "INVALID_PLAN_FORMAT", "field": "repair", "retryable": True,
                                                "message": "路線 1 只能填 repair 和 pay"}}}

    d = be.decide_with_tools(SAMPLE_REQUEST, rpc)
    assert len(calls) == 2 and len(s.requests) == 3
    assert d.response["budget"] == {"simulations": 0, "format_fixes": 2, "continuations": 0}
    assert d.answer == {"action": "pass"} and d.error  # 最後一次仍送推演，不執行假設動作


@feature("pilot.tactics")
def test_engine_retry_does_not_reopen_simulation(tmp_path):
    """Java 退回答案再問（請求有 error）時只問實戰答案，不再給推演次數。"""
    import socket
    from deckanvil.pilot.backends import Backend, Decision
    from deckanvil.pilot.bridge import PilotBridge

    class Recorder(Backend):
        name, model, tactics = "rec", "rec-1", True
        used: list = []

        def start_game(self, hello):
            pass

        def decide(self, req):
            self.used.append("decide")
            return Decision({"action": "pass"})

        def decide_with_tools(self, req, rpc):
            self.used.append("tools")
            return Decision({"action": "a1", "targets": [["p1"]]})

    backend = Recorder()
    bridge = PilotBridge({0: backend}, tmp_path, accept_timeout=5)
    bridge.preview = (None, None, [], 1, None)
    bridge.start()
    with socket.create_connection(("127.0.0.1", bridge.port)) as sock:
        f = sock.makefile("rw", encoding="utf-8", newline="\n")
        for msg in (dict(SAMPLE_HELLO, seat=0), dict(SAMPLE_REQUEST, id=1, seat=0)):
            f.write(json.dumps(msg) + "\n")
            f.flush()
        assert f.readline()
        retry = dict(SAMPLE_REQUEST, id=1, seat=0, attempt=2, error="這組目標不合法", previous={"action": "a1"})
        for msg in ({"type": "outcome", "id": 1, "status": "retry", "error": "這組目標不合法"}, retry):
            f.write(json.dumps(msg) + "\n")
            f.flush()
        assert f.readline()
        f.write(json.dumps({"type": "bye"}) + "\n")
        f.flush()
    bridge.join(5)
    assert bridge.error is None
    assert backend.used == ["tools", "decide"]


@feature("pilot.tactics")
def test_each_decision_gets_its_own_minimal_schema(server):
    from deckanvil.pilot import prompt

    for kind in prompt.ANSWER_FIELDS:
        schema = prompt.answer_schema(kind)
        assert schema["required"] == list(schema["properties"]) == ["reason", "notes", *prompt.answer_fields(kind)]
        assert _claude_rejects(schema) == []
    assert prompt.answer_schema("unknown") is prompt.ANSWER_SCHEMA
    s = server(content=json.dumps({"reason": "好手", "notes": "", "keep": True}))
    be = OpenAICompatBackend("m1", base_url=s.base_url)
    be.start_game(SAMPLE_HELLO)
    d = be.decide(dict(SAMPLE_REQUEST, kind="mulligan", hand=[]))
    assert d.answer == {"keep": True} and not d.error
    assert s.requests[0]["response_format"]["json_schema"]["schema"]["required"] == ["reason", "notes", "keep"]
