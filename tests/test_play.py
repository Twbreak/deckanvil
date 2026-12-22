"""自己打：PlaySession（網頁 ⇄ Java 的中繼）、/api/battles 的限制、Forge 指令。不開 Forge。"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB
from deckanvil.viewer import recorder
from deckanvil.viewer.play import PlayError, PlaySession
from deckanvil.viewer.server import create_app


@pytest.fixture
def linked():
    s = PlaySession()
    host, port = s.java_args()[1].split(":")
    s.start()
    conn = socket.create_connection((host, int(port)))
    yield s, conn
    conn.close()
    s.close()


def send(conn, **m):
    conn.sendall((json.dumps(m) + "\n").encode())


def wait(session, check):
    end = time.time() + 5
    v = session.view(-1, timeout=0)
    while not check(v):
        assert time.time() < end, v
        v = session.view(v["version"], timeout=1)
    return v


def test_view_gives_the_last_board_with_the_whole_log(linked):
    session, conn = linked
    send(conn, type="state", state={"turn": 1}, log=[{"kind": "LAND", "text": "a"}], card_texts={"A": {}})
    send(conn, type="state", state=None, log=[{"kind": "LAND", "text": "b"}], card_texts={"B": {}})
    v = wait(session, lambda v: set(v["texts"]) == {"A", "B"})
    [f] = v["frames"]  # 剛打開網頁：只給最後一格，帶整局的 log
    assert f["n"] == 1 and f["state"] == {"turn": 1}  # 對手離場後沒有新盤面：留著最後一份
    assert [x["text"] for x in f["log"]] == ["a", "b"]


def test_every_step_is_kept_in_order(linked, monkeypatch):
    session, conn = linked
    monkeypatch.setattr("deckanvil.viewer.play.MAX_FRAMES", 4)
    for n in range(6):
        send(conn, type="state", state={"turn": n}, log=[{"kind": "LAND", "text": str(n)}], card_texts={str(n): {}})
    wait(session, lambda v: "5" in v["texts"])
    after = lambda n: [(f["n"], f["state"]["turn"], "".join(x["text"] for x in f["log"])) for f in session.view(-1, n, timeout=0)["frames"]]
    assert after(3) == [(4, 4, "4"), (5, 5, "5")]
    assert after(5) == []
    assert after(0) == [(2, 2, "12"), (3, 3, "3"), (4, 4, "4"), (5, 5, "5")]  # 落後太多：少播一格，log 不會少


def test_question_goes_away_only_when_that_one_is_answered(linked):
    session, conn = linked
    send(conn, type="ask", id=2, kind="text")
    send(conn, type="ask_done", id=1)
    send(conn, type="note", kind="bad")
    assert wait(session, lambda v: v["notes"])["ask"]["id"] == 2
    send(conn, type="ask_done", id=2)
    assert wait(session, lambda v: v["ask"] is None)["ask"] is None


def test_long_poll_wakes_up_on_close():
    session = PlaySession()
    threading.Timer(0.2, session.close).start()
    start = time.time()
    assert session.view(0, timeout=10)["closed"] and time.time() - start < 5


def test_act(linked):
    session, conn = linked
    send(conn, type="hello")
    wait(session, lambda v: v["hello"])
    session.act({"type": "card", "id": 3})
    assert json.loads(conn.makefile().readline()) == {"type": "card", "id": 3}
    send(conn, type="game_over", winner=0)
    wait(session, lambda v: v["result"])
    with pytest.raises(PlayError, match="已經結束"):
        session.act({"type": "ok"})
    with pytest.raises(PlayError, match="還沒準備好"):
        PlaySession().act({"type": "ok"})


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    (tmp_path / "decks").mkdir()
    for n in "ab":
        (tmp_path / "decks" / f"{n}.txt").write_text(f"About\nName {n}\n\nDeck\n60 Mountain\n", encoding="utf-8")
    monkeypatch.setattr(recorder, "record_games", lambda *a, **kw: 1 / 0)
    env = ForgeEnv(forge_dir=tmp_path / "forge", user_dir=tmp_path / "forge-user")
    return TestClient(create_app(tmp_path, env=env, db=CardDB(tmp_path / "cards.json")))


@pytest.mark.parametrize("change, problem", [
    ({"opp_pilot": "human", "mine_pilot": "forge"}, "坐我方"),
    ({"opp_pilot": "some-llm"}, "對手目前只能選 Forge AI"),
    ({"games": 2}, "一次打一局"),
])
def test_battle_rejects(client, change, problem):
    body = {"mine": "decks/a.txt", "opponent": "decks/b.txt", "games": 1, "mine_pilot": "human", **change}
    r = client.post("/api/battles", json=body)
    assert r.status_code == 400 and problem in r.json()["detail"]


def test_play_api_rejects_unknown_games_and_actions(client):
    assert client.get("/api/jobs/nope/play").status_code == 404
    assert client.post("/api/jobs/nope/play", json={"type": "ok"}).status_code == 404
    assert client.post("/api/jobs/nope/play", json={"type": "cheat"}).status_code == 422


def test_recorder_side(tmp_path):
    env = ForgeEnv(forge_dir=tmp_path / "forge", user_dir=tmp_path / "forge-user")
    with pytest.raises(ValueError, match="一次打一局"):
        recorder.record_games(env, tmp_path / "a", tmp_path / "b", games=2, db=None, human=PlaySession())
    env.forge_dir.mkdir()
    (env.forge_dir / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    cmd = recorder.play_command(env, tmp_path, ("a.dck", "b.dck"), tmp_path / "out", 5, ["--link", "127.0.0.1:9"])
    assert cmd[cmd.index(recorder.PLAY_CLASS) + 1:][2:6] == ["--seed", "5", "--link", "127.0.0.1:9"]
    assert [Path(x).name for x in cmd[-2:]] == ["a.dck", "b.dck"]


def test_page_has_a_sentence_for_every_reason():
    """WhyNot.java 送的每一種原因，play.js 都要有句子；漏了網頁只會默默當成不知道。"""
    java = (recorder.PLAY_SOURCES / "deckanvil" / "play" / "WhyNot.java").read_text(encoding="utf-8")
    page = (Path(recorder.__file__).parent / "static" / "play.js").read_text(encoding="utf-8")
    hand, target = java.split("選目標\n", 1)
    for source, table in ((hand, "WHY"), (target, "WHY_TARGET")):
        codes = set(re.findall(r'(?:reason|Verdict\.of|by)\("(\w+)"', source))
        sentences = page.split(f"const {table} = {{", 1)[1].split("\n  };", 1)[0]
        known = set(re.findall(r"^    (\w+):", sentences, re.M)) | {"not_target"}  # 不知道原因：一句固定的話
        assert len(codes) >= 7 and codes <= known, codes - known
