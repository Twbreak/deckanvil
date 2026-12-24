"""LLM 駕駛接網頁：設定檔、雙座位 bridge、決策描述。"""

import json
import socket

import pytest

from deckanvil.pilot import settings
from deckanvil.pilot.backends import Backend, Decision
from deckanvil.pilot.bridge import PilotBridge, describe_choice
from deckanvil.pilot.prompt import deck_block, system_prompt
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from featuremark import feature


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
    ({"backend": "ollama", "name": "x", "model": "m", "stops": "sometimes"}, "停點"),
    ({"backend": "ollama", "name": "x", "model": "m", "keep_prompts": "yes"}, "keep_prompts"),
    ({"backend": "claude", "name": "x", "model": "m", "hide_opponent": 1}, "hide_opponent 要是 true 或 false"),
])
def test_normalize_rejects(bad, msg):
    with pytest.raises(settings.SettingsError, match=msg):
        settings.normalize(bad)


@feature("pilot.sampling")
@pytest.mark.parametrize("bad, msg", [
    ({"temperature": -1}, "temperature 要是 0 以上"), ({"temperature": True}, "temperature"),
    ({"temperature": "0.7"}, "temperature"), ({"temperature": float("nan")}, "temperature"),
    ({"top_p": 0}, "top_p"), ({"top_p": 1.5}, "top_p"), ({"max_tokens": 0}, "max_tokens"),
    ({"max_tokens": 10.5}, "max_tokens"), ({"seed": "1"}, "seed"),
    ({"chat_template_kwargs": "enable_thinking=false"}, "chat_template_kwargs 要是 JSON 物件"),
    ({"backend": "ollama", "temperature": 0}, "temperature 只有 openai 後端"),
    ({"backend": "claude", "chat_template_kwargs": {"a": 1}}, "只有 openai 後端"),
])
def test_sampling_is_checked(bad, msg):
    with pytest.raises(settings.SettingsError, match=msg):
        settings.normalize({"backend": "openai", "name": "x", "model": "m", **bad})


@feature("pilot.sampling")
def test_sampling_is_left_out_unless_set():
    """沒填的欄位不出現：批次指令續跑時逐字比對駕駛設定，以前的結果才能接著跑。"""
    base = {"id": "a", "backend": "openai", "name": "x", "model": "m"}
    empty = dict.fromkeys(settings.SAMPLING)
    assert settings.normalize({**base, **empty, "chat_template_kwargs": {}}) == settings.normalize(base)
    assert not set(settings.SAMPLING) & set(settings.normalize(base))
    zero = settings.normalize({**base, "temperature": 0, "seed": 0})
    assert zero["temperature"] == 0 and zero["seed"] == 0
    # 別的後端帶著空的欄位也沒關係
    assert "seed" not in settings.normalize({**base, "backend": "ollama", "seed": None})


@pytest.mark.parametrize("switch", settings.SWITCHES)
def test_switches_are_left_out_unless_on(tmp_path, switch):
    """沒開就不出現在設定裡：批次指令續跑時逐字比對駕駛設定，多一個欄位會讓以前的結果不能接著跑。"""
    base = {"id": "a", "backend": "ollama", "name": "x", "model": "m"}
    assert switch not in settings.normalize(base)
    assert settings.normalize({**base, switch: False}) == settings.normalize(base)
    # 開著的設定從網頁存檔再讀回來還在
    saved = settings.save_profiles(tmp_path, [{**base, switch: True}])
    assert saved[0][switch] is True and settings.load_profiles(tmp_path) == saved


def test_stop_levels():
    # 舊的設定檔沒有 stops 欄位：當成精簡
    assert settings.normalize({"backend": "ollama", "name": "x", "model": "m"})["stops"] == "minimal"
    levels = {x["id"]: x["points"] for x in settings.STOP_LEVELS}
    assert list(levels) == ["minimal", "standard", "full"]
    # 加強包含精簡的所有停點；完整就是每次都問
    assert set(levels["minimal"]) < set(levels["standard"])
    assert levels["full"] == ["all"]
    # 每個停點都有給網頁顯示的名稱
    assert all(p in settings.STOP_POINT_LABELS for pts in levels.values() for p in pts)
    with pytest.raises(settings.SettingsError):
        settings.stop_points("sometimes")


def test_stops_reach_java_args(tmp_path, monkeypatch):
    from deckanvil.pilot.bridge import stop_args

    # 不真的連 Ollama：只測設定的停點有沒有傳到後端和 Java 參數
    monkeypatch.setattr(settings, "_make_backend", lambda profile, keep_prompts: Backend())
    profile = settings.normalize({"backend": "ollama", "name": "x", "model": "m", "stops": "full"})
    backend = settings.make_backend(profile)
    assert backend.stops == ["all", "choices"]  # choices：可選費用、可選觸發也問駕駛
    plain = Backend()  # 沒設定停點：不傳，Java 端用預設（精簡）
    assert stop_args({1: backend, 0: plain}) == ["--stops", "1=all,choices"]
    bridge = PilotBridge({1: backend}, tmp_path, accept_timeout=1)
    try:
        assert bridge.java_args()[-2:] == ["--stops", "1=all,choices"]
    finally:
        bridge.close()


def test_skill_backend_removed(tmp_path):
    # Claude Code 只做分析、不駕駛：舊設定檔裡的 skill 設定讀取時略過，並說明原因
    with pytest.raises(settings.SettingsError, match="已經移除"):
        settings.normalize({"backend": "skill", "name": "x"})
    (tmp_path / "data").mkdir()
    settings.settings_path(tmp_path).write_text(json.dumps({"profiles": [
        {"id": "o", "name": "本機", "backend": "ollama", "model": "m"},
        {"id": "sk", "name": "Claude Code（skill）", "backend": "skill"}]}), encoding="utf-8")
    problems: list[str] = []
    assert [p["id"] for p in settings.load_profiles(tmp_path, problems)] == ["o"]
    assert any("已經移除" in x for x in problems)


def test_duplicate_names_rejected(tmp_path):
    p = {"backend": "ollama", "name": "同名", "model": "m"}
    with pytest.raises(settings.SettingsError, match="重複"):
        settings.save_profiles(tmp_path, [dict(p, id="a"), dict(p, id="b")])


def test_describe_choice_target_names():
    d = Decision({"action": "a1", "targets": [["p1"]]})
    assert describe_choice(SAMPLE_REQUEST, d) == "Lightning Strike → 對手（Ai(2)-Azorius Control，生命 3）"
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


def test_export_markdown_with_decisions(tmp_path):
    import gzip

    from deckanvil.export import export_markdown

    run = tmp_path / "replay-x"
    (run / "games").mkdir(parents=True)
    players = [{"seat": 0, "name": "Pilot(1)-Red", "deck": "Red"}, {"seat": 1, "name": "Ai(2)-Blue", "deck": "Blue"}]

    def state(turn, active):
        return {"turn": turn, "active": active, "players": [
            {"seat": 0, "life": 20, "zones": {"hand": [{"name": "Shock"}], "battlefield": [{"name": "Mountain"}]}},
            {"seat": 1, "life": 18, "zones": {"hand": [], "battlefield": []}}]}

    steps = [
        {"i": 0, "kind": "TURN", "text": "Turn 1 (Pilot(1)-Red)", "state": state(1, 0)},
        {"i": 1, "kind": "PHASE", "text": "phase", "state": state(1, 0)},
        {"i": 2, "kind": "LAND", "text": "Pilot(1)-Red played Mountain (33)", "state": state(1, 0)},
    ]
    replay = {"schema": "deckanvil-replay/1", "players": players, "result": {"winner": 1, "turns": 1}, "steps": steps}
    with gzip.open(run / "games" / "game-000.json.gz", "wt", encoding="utf-8") as f:
        json.dump(replay, f)
    (run / "run.json").write_text(json.dumps({
        "deck": "Red", "opponent": "Blue", "seed": 3, "pilots": {"0": "本機 gemma", "1": "Forge AI"},
        "games": [{"index": 0, "file": "game-000.json.gz", "winner": 1, "turns": 1, "ms": 1, "steps": 3}]}),
        encoding="utf-8")
    (run / "decisions.jsonl").write_text(json.dumps({
        "game": 0, "seat": 0, "log_index": 2, "kind": "priority", "turn": 1, "choice": "Mountain",
        "reason": "先上地", "status": "ok"}, ensure_ascii=False) + "\n", encoding="utf-8")
    name, text = export_markdown(tmp_path, "replay-x", type_of=lambda n: "Basic Land" if n == "Mountain" else None)
    assert name == "deckanvil-replay-x.md"
    assert "LLM 決策" in text and "我方：Red（駕駛：本機 gemma）" in text
    assert "- ▶ **我方 LLM 決策（動作）**：Mountain｜理由：先上地\n- 我方 played Mountain" in text
    assert "phase" not in text and "(33)" not in text
    assert "我方手牌 1 張：Shock" in text and "戰場：我方 1 地；對手 空" in text
