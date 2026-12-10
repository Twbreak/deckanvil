"""LLM 駕駛遇到壞掉的回答或後端錯誤時，bridge 不能斷線。"""

import json
import socket
import threading

import pytest

from mtgsim.pilot.backends import Backend, Decision
from mtgsim.pilot.bridge import PilotBridge, describe_choice
from mtgsim.pilot.prompt import answer_problem
from mtgsim.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from mtgsim.pilot.skillqueue import submit_answer, _write_json
from test_pilot import REQ


@pytest.mark.parametrize("kind,answer", [
    ("priority", {"action": "a1", "targets": [45]}),          # 少一層陣列
    ("priority", {"action": "a1", "targets": "p1"}),
    ("attack", {"attacks": [{"attacker": 12}]}),               # 沒寫 defender（Java 會自動補）
    ("attack", {"attacks": [12]}),
    ("block", {"blocks": [{"blocker": 1}]}),
    ("tuck", {"cards": [[1]]}),                                 # 不能當 dict key 的值
    ("tuck", {"cards": 5}),
    ("mulligan", {"keep": 1}),
])
def test_describe_choice_never_raises(kind, answer):
    req = dict(REQ, kind=kind, hand=[{"id": 1, "name": "X"}], attackers=[{"id": 12, "name": "Bear"}],
               blockers=[{"id": 1, "name": "Wall"}])
    assert isinstance(describe_choice(req, Decision(answer)), str)


def test_describe_choice_card_target_uses_name():
    # 卡牌目標的 ref 是整數，LLM 照 schema 回字串，兩種都要對得到名稱
    for ref in ("45", 45):
        text = describe_choice(REQ, Decision({"action": "a1", "targets": [[ref]]}))
        assert text == "Play with Fire → Lyra Dawnbringer 5/5（對手的，Battlefield）"


def test_mulligan_keep_must_be_true():
    req = dict(REQ, kind="mulligan")
    assert describe_choice(req, Decision({"keep": True})) == "留下起手"
    assert describe_choice(req, Decision({"keep": 1})) == "重洗"  # Gson 會把 1 讀成 false


@pytest.mark.parametrize("kind,answer,ok", [
    ("mulligan", {"keep": True}, True),
    ("mulligan", {"keep": 1}, False),
    ("tuck", {"cards": [3, 4]}, True),
    ("tuck", {"cards": [[1]]}, False),
    ("tuck", {"cards": [True]}, False),
    ("priority", {"action": "a1", "targets": [["45"]]}, True),
    ("priority", {"action": "a1", "targets": [45]}, True),     # Java 會包成陣列
    ("priority", {"action": "pass", "targets": None}, True),
    ("priority", {"action": 1, "targets": []}, False),
    ("priority", {"action": "a1", "targets": [[{"x": 1}]]}, False),
    ("attack", {"attacks": [{"attacker": 12, "defender": "p1"}]}, True),
    ("attack", {"attacks": [{"attacker": 12}]}, True),
    ("attack", {"attacks": [{"attacker": "Bear", "defender": "p1"}]}, False),
    ("attack", {"attacks": {"attacker": 12}}, False),
    ("block", {"blocks": [{"blocker": 1, "attacker": 12}]}, True),
    ("block", {"blocks": [{"blocker": 1}]}, False),
])
def test_answer_problem(kind, answer, ok):
    assert (answer_problem(kind, answer) is None) == ok


def test_submit_answer_rejects_bad_types_and_paths(tmp_path):
    _write_json(tmp_path / "pending" / "00003-a1.json",
                {"id": "00003-a1", "kind": "attack", "fields": ["reason", "notes", "attacks"]})
    with pytest.raises(ValueError, match="attacks"):
        submit_answer("00003-a1", json.dumps({"reason": "", "attacks": [12]}), tmp_path)
    with pytest.raises(ValueError, match="id"):
        submit_answer("../../escape", json.dumps({"reason": ""}), tmp_path)
    assert not (tmp_path / "answers").exists()
    submit_answer("00003-a1", json.dumps({"reason": "", "attacks": [{"attacker": 12, "defender": "p1"}]}), tmp_path)
    assert (tmp_path / "answers" / "00003-a1.json").exists()


class ExplodingBackend(Backend):
    """第一題丟例外（像 Ollama 回應中斷），第二題回一個型別怪的答案，第三題正常。"""

    name = "boom"
    model = "boom-1"

    def __init__(self):
        self.calls = 0

    def start_game(self, hello):
        pass

    def decide(self, req):
        self.calls += 1
        if self.calls == 1:
            raise ConnectionResetError("Ollama 回應中斷")
        if self.calls == 2:
            return Decision({"action": "a1", "targets": [12]})
        return Decision({"action": "pass", "targets": []})


def test_bridge_survives_backend_errors(tmp_path):
    bridge = PilotBridge({0: ExplodingBackend()}, tmp_path, accept_timeout=5)
    bridge.start()
    answers = []
    with socket.create_connection(("127.0.0.1", bridge.port)) as s:
        f = s.makefile("rw", encoding="utf-8", newline="\n")

        def send(msg):
            f.write(json.dumps(msg) + "\n")
            f.flush()

        send(dict(SAMPLE_HELLO, seat=0))
        for i in (1, 2, 3):
            send(dict(SAMPLE_REQUEST, id=i, seat=0))
            line = f.readline()
            assert line, f"第 {i} 題 bridge 已經斷線"
            answers.append(json.loads(line))
            send({"type": "outcome", "id": i, "status": "ok"})
        send({"type": "bye"})
    bridge.join(5)
    assert bridge.error is None
    assert answers[0]["delegate"] is True and "Ollama 回應中斷" in answers[0]["reason"]
    assert answers[1]["action"] == "a1" and answers[1]["targets"] == [12]  # 型別怪的答案照樣交給 Java 判斷
    assert answers[2]["action"] == "pass"
    lines = [json.loads(x) for x in (tmp_path / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "boom 後端錯誤" in lines[0]["error"]


@pytest.mark.parametrize("raw, kind", [
    ('{"reason": "沒寫完', "attack"),                      # 輸出被截斷
    ('["a1"]', "priority"),                                 # 不是物件
    ('{"reason": "全部進攻"}', "attack"),                    # 少了 attacks：以前會變成「不攻擊」
    ('{"reason": "x", "keep": "yes"}', "mulligan"),
])
def test_bad_llm_output_delegates_instead_of_empty_answer(raw, kind):
    from mtgsim.pilot.backends import parse_answer

    answer, _, problem = parse_answer(raw, kind)
    assert answer is None and problem


def test_good_llm_output_keeps_only_answer_fields():
    from mtgsim.pilot.backends import parse_answer

    answer, data, problem = parse_answer('{"reason": "r", "notes": "n", "attacks": [{"attacker": 3}]}', "attack")
    assert problem is None and answer == {"attacks": [{"attacker": 3}]} and data["notes"] == "n"


def test_ollama_truncated_output_delegates(monkeypatch):
    from mtgsim.pilot.backends import OllamaBackend

    be = OllamaBackend.__new__(OllamaBackend)
    be.model, be.num_ctx, be.think, be.keep_prompts, be.notes, be.known = "m", 4096, None, False, None, {}
    be.system = ""
    monkeypatch.setattr(be, "_post", lambda path, body: {
        "message": {"content": '{"reason": "先'}, "done_reason": "length", "prompt_eval_count": 4000})
    monkeypatch.setattr("mtgsim.pilot.backends.render_request", lambda req, notes, known: "prompt")
    d = be.decide({"kind": "attack"})
    assert d.answer.get("delegate") is True and "num_ctx" in d.error


def _decide_in_thread(be, req):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("d", be.decide(req)))
    t.start()
    return t, out


def test_skill_close_stops_waiting_right_away(tmp_path):
    from mtgsim.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
    from mtgsim.pilot.skillqueue import SkillBackend, wait_request

    be = SkillBackend(queue=tmp_path, timeout=600)
    be.start_game(SAMPLE_HELLO)
    t, out = _decide_in_thread(be, SAMPLE_REQUEST)
    assert wait_request(tmp_path, timeout=5)[0] == 0
    be.close()  # 網頁按「停止」時 bridge 會呼叫 close
    t.join(3)
    assert not t.is_alive() and out["d"].answer.get("delegate") is True


def test_cancelled_run_does_not_touch_next_runs_files(tmp_path):
    from mtgsim.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
    from mtgsim.pilot.skillqueue import SkillBackend, submit_answer, wait_request

    old = SkillBackend(queue=tmp_path, timeout=600)
    old.start_game(SAMPLE_HELLO)
    t_old, out_old = _decide_in_thread(old, SAMPLE_REQUEST)
    assert wait_request(tmp_path, timeout=5)[0] == 0

    new = SkillBackend(queue=tmp_path, timeout=600)  # 下一次對打：決策編號一樣從頭開始
    new.start_game(SAMPLE_HELLO)
    t_new, out_new = _decide_in_thread(new, SAMPLE_REQUEST)
    code, text = wait_request(tmp_path, timeout=5)
    assert code == 0 and "對局說明" in text  # 新的一次對打要再給一次牌表
    rid = text.split("pilot-answer ")[-1].split()[0]

    old.close()
    t_old.join(3)
    assert out_old["d"].answer.get("delegate") is True
    assert (tmp_path / "pending" / f"{rid}.json").exists()  # 舊的那次沒有刪掉新的題目
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["status"] == "running"

    submit_answer(rid, '{"reason":"r","action":"pass","targets":[]}', tmp_path)
    t_new.join(5)
    assert out_new["d"].answer == {"action": "pass", "targets": []}
    new.close()


def test_one_broken_profile_does_not_break_the_settings_page(tmp_path):
    from fastapi.testclient import TestClient

    from mtgsim.forge import ForgeEnv
    from mtgsim.pilot import settings
    from mtgsim.scryfall import CardDB
    from mtgsim.viewer.server import create_app

    good = {"id": "ok", "name": "好的", "backend": "claude", "model": "claude-sonnet-5-5"}
    path = settings.settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"profiles": [good, {"id": "bad", "name": "壞的", "backend": "gpt"}, "x"]}),
                    encoding="utf-8")
    problems = []
    assert [p["id"] for p in settings.load_profiles(tmp_path, problems)] == ["ok"]
    assert len(problems) == 2 and "gpt" in problems[0]

    client = TestClient(create_app(tmp_path, ForgeEnv(tmp_path / "forge", tmp_path / "user"),
                                   CardDB(tmp_path / "cards.json")))
    r = client.get("/api/pilot/profiles")
    assert r.status_code == 200 and len(r.json()["problems"]) == 2

    path.write_text("{壞掉", encoding="utf-8")
    problems = []
    assert settings.load_profiles(tmp_path, problems) and "讀不進來" in problems[0]
