"""LLM 駕駛接網頁：設定檔、雙座位 bridge、決策描述。"""

import json
import socket
import threading

import pytest

from mtgsim.pilot import settings
from mtgsim.pilot.backends import Backend, Decision
from mtgsim.pilot.bridge import PilotBridge, describe_choice
from mtgsim.pilot.prompt import deck_block, system_prompt
from mtgsim.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST


def test_profiles_default_and_roundtrip(tmp_path):
    profiles = settings.load_profiles(tmp_path)
    assert {p["backend"] for p in profiles} == {"ollama", "claude"}
    profiles[0]["instructions"] = "積極攻擊"
    saved = settings.save_profiles(tmp_path, profiles)
    assert settings.load_profiles(tmp_path) == saved
    assert settings.find_profile(tmp_path, saved[0]["id"])["instructions"] == "積極攻擊"


@pytest.mark.parametrize("bad, msg", [
    ({"backend": "gpt", "name": "x", "model": "m"}, "後端"),
    ({"backend": "ollama", "name": "", "model": "m"}, "名稱"),
    ({"backend": "ollama", "name": "x", "model": ""}, "模型"),
    ({"backend": "ollama", "name": "x", "model": "m", "effort": "huge"}, "思考強度"),
    ({"backend": "ollama", "name": "x", "model": "m", "ollama_host": "ftp://a"}, "http"),
])
def test_normalize_rejects(bad, msg):
    with pytest.raises(settings.SettingsError, match=msg):
        settings.normalize(bad)


def test_duplicate_names_rejected(tmp_path):
    p = {"backend": "ollama", "name": "同名", "model": "m"}
    with pytest.raises(settings.SettingsError, match="重複"):
        settings.save_profiles(tmp_path, [dict(p, id="a"), dict(p, id="b")])


def test_describe_choice_target_names():
    d = Decision({"action": "a1", "targets": [["p1"]]})
    assert describe_choice(SAMPLE_REQUEST, d) == "Lightning Strike → 對手 Ai(2)-Azorius Control"
    assert describe_choice(SAMPLE_REQUEST, Decision({"action": "pass"})) == "讓過（進入下一個步驟）"
    assert describe_choice(SAMPLE_REQUEST, Decision({"delegate": True})) == "交給 Forge AI"


def test_deck_block_uses_seat_when_both_agents():
    hello = json.loads(json.dumps(SAMPLE_HELLO))
    for p in hello["players"]:
        p["pilot"] = "agent"
    hello["seat"] = 1
    text = deck_block(hello)
    assert text.startswith("你是 p1")
    assert "另一個 AI agent" in text


def test_system_prompt_instructions():
    assert system_prompt("") == system_prompt()
    assert "優先打臉" in system_prompt("優先打臉")


class FakeBackend(Backend):
    name = "fake"
    model = "fake-1"

    def __init__(self, action):
        self.action = action
        self.started = []
        self.closed = False

    def start_game(self, hello):
        self.started.append(hello["seat"])

    def decide(self, req):
        return Decision({"action": self.action, "targets": []}, reason=f"seat {req['seat']}", seconds=0.1)

    def close(self):
        self.closed = True


def test_bridge_routes_by_seat(tmp_path):
    b0, b1 = FakeBackend("a2"), FakeBackend("pass")
    events = []
    bridge = PilotBridge({0: b0, 1: b1}, tmp_path, on_decision=events.append, accept_timeout=5)
    assert bridge.java_args() == ["--bridge", bridge.address, "--agent", "0", "--agent", "1"]
    bridge.start()
    answers = []
    with socket.create_connection(("127.0.0.1", bridge.port)) as s:
        f = s.makefile("rw", encoding="utf-8", newline="\n")

        def send(msg):
            f.write(json.dumps(msg) + "\n")
            f.flush()

        for seat in (0, 1):
            send(dict(SAMPLE_HELLO, seat=seat))
        for i, seat in enumerate((0, 1, 0), start=1):
            send(dict(SAMPLE_REQUEST, id=i, seat=seat))
            answers.append(json.loads(f.readline()))
            send({"type": "outcome", "id": i, "status": "ok"})
        send({"type": "game_over", "game": 0, "winner": 1, "draw": False, "turns": 9, "ms": 1000})
        send({"type": "bye"})
    bridge.join(5)
    import time

    for _ in range(50):
        if b0.closed and b1.closed:
            break
        time.sleep(0.02)
    assert [a["action"] for a in answers] == ["a2", "pass", "a2"]
    assert b0.started == [0] and b1.started == [1]
    assert b0.closed and b1.closed
    assert [e.seat for e in events] == [0, 1, 0] and all(e.status == "ok" for e in events)
    assert bridge.results[0].seats[0]["decisions"] == 2 and bridge.results[0].seats[1]["decisions"] == 1
    lines = [json.loads(x) for x in (tmp_path / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["seat"] for r in lines] == [0, 1, 0]
    assert lines[0]["choice"] == "Monastery Swiftspear"
