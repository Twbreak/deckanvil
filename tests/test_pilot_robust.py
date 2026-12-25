"""LLM 駕駛遇到壞掉的回答或後端錯誤時，bridge 不能斷線。"""

import json
import socket

import pytest

from deckanvil.pilot.backends import Backend, Decision
from deckanvil.pilot.bridge import PilotBridge, describe_choice
from deckanvil.pilot.prompt import answer_problem
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from featuremark import feature
from test_pilot import REQ
from test_prompt_version import _choice_actions


@pytest.mark.parametrize("kind,answer", [
    ("priority", {"action": "a1", "targets": [45]}),          # 少一層陣列
    ("priority", {"action": "a1", "targets": "p1"}),
    ("priority", {"action": "a1", "modes": 3, "x": "很多", "targets": [["p1"]]}),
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


@feature("pilot.choices")
@pytest.mark.parametrize("answer, text", [
    ({"action": "a1", "modes": [0, 3], "targets": [["s1"]]},
     "Cryptic Command（Counter target spell.；Draw a card.） → Absorb（對手的咒語，堆疊第 1 個）"),
    ({"action": "a1", "modes": [9], "targets": []}, "Cryptic Command（模式 9）"),
    ({"action": "a4", "x": 3, "targets": [["p1", 41, "p1"]]},
     "Rolling Thunder（X＝3） → 對手×2、Bear 2/2（對手的，Battlefield）"),
    ({"action": "a4", "x": 0, "targets": [[]]}, "Rolling Thunder（X＝0）"),
    ({"action": "a4", "targets": [["p1"]]}, "Rolling Thunder → 對手"),
])
def test_describe_choice_shows_modes_x_and_divided_points(answer, text):
    assert describe_choice(dict(REQ, actions=_choice_actions()), Decision(answer)) == text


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
    ("priority", {"action": "a1", "modes": [0, 2], "x": 3, "targets": []}, True),
    ("priority", {"action": "a1", "modes": None, "x": None}, True),
    ("priority", {"action": "a1", "modes": 0}, False),
    ("priority", {"action": "a1", "modes": ["0"]}, False),
    ("priority", {"action": "a1", "x": "3"}, False),
    ("priority", {"action": "a1", "x": True}, False),
    ("attack", {"attacks": [{"attacker": 12, "defender": "p1"}]}, True),
    ("attack", {"attacks": [{"attacker": 12, "defender": 45}]}, True),  # 鵬洛客，照抄 can_attack 的整數 id
    ("attack", {"attacks": [{"attacker": 12}]}, True),
    ("attack", {"attacks": [{"attacker": "Bear", "defender": "p1"}]}, False),
    ("attack", {"attacks": {"attacker": 12}}, False),
    ("block", {"blocks": [{"blocker": 1, "attacker": 12}]}, True),
    ("block", {"blocks": [{"blocker": 1}]}, False),
])
def test_answer_problem(kind, answer, ok):
    assert (answer_problem(kind, answer) is None) == ok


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
    from deckanvil.pilot.backends import parse_answer

    answer, _, problem = parse_answer(raw, kind)
    assert answer is None and problem


def test_good_llm_output_keeps_only_answer_fields():
    from deckanvil.pilot.backends import parse_answer

    answer, data, problem = parse_answer('{"reason": "r", "notes": "n", "attacks": [{"attacker": 3}]}', "attack")
    assert problem is None and answer == {"attacks": [{"attacker": 3}]} and data["notes"] == "n"


def test_ollama_truncated_output_delegates(monkeypatch):
    from deckanvil.pilot.backends import OllamaBackend

    be = OllamaBackend.__new__(OllamaBackend)
    be.model, be.num_ctx, be.think, be.keep_prompts, be.notes, be.known = "m", 4096, None, False, None, {}
    be.system = ""
    monkeypatch.setattr(be, "_post", lambda path, body: {
        "message": {"content": '{"reason": "先'}, "done_reason": "length", "prompt_eval_count": 4000})
    monkeypatch.setattr("deckanvil.pilot.backends.render_request", lambda *a: "prompt")
    d = be.decide({"kind": "attack"})
    assert d.answer.get("delegate") is True and "num_ctx" in d.error


def test_one_broken_profile_does_not_break_the_settings_page(tmp_path):
    from fastapi.testclient import TestClient

    from deckanvil.forge import ForgeEnv
    from deckanvil.pilot import settings
    from deckanvil.scryfall import CardDB
    from deckanvil.viewer.server import create_app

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


@feature("pilot.mana")
def test_mana_plan_answer():
    from deckanvil.pilot.backends import parse_answer

    raw = '{"action":"a2","pay":["11:R","12:G","pool:U","life"]}'
    answer, _, problem = parse_answer(raw, "priority")
    assert not problem and answer == {"action": "a2", "targets": None, "pay": ["11:R", "12:G", "pool:U", "life"]}
    req = dict(SAMPLE_REQUEST, mana_sources=[{"id": 11, "name": "Mountain"}, {"id": 12, "name": "Forest"}])
    choice = describe_choice(req, Decision(answer))
    assert "付 [11] Mountain R、[12] Forest G、池 U、生命" in choice
    for invalid in ({"pay": [11]}, {"pay": ["11"]}, {"pay": ["11:X"]}, {"pay": "11:R"}, {"pay": ["pool"]},
                    {"pay": ["lifes"]}):
        assert answer_problem("priority", {"action": "a1", **invalid})
    assert not answer_problem("effect_options", {"modes": [0], "pay": ["11:R"]})
    for item in ("[53]:R", "Mountain 53:R"):
        bad, _, problem = parse_answer('{"action":"a1","pay":["' + item + '"]}', "priority")
        assert not problem and bad["payment_error"] and bad["action"] == "a1"  # 選了什麼留著，補付款時用得到
