import gzip
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from deckanvil.analyze import analyze_results, cached_analysis
from deckanvil.forge import ForgeEnv
from deckanvil.replaylog import CAPTIONS, ensure_text_log, replay_ids
from deckanvil.scryfall import CardDB
from deckanvil.viewer.server import create_app

from test_analyze import A, B, DECK_A, DECK_B, GAME1, GAME2, P1, P2, make_log

KINDS = {v: k for k, v in CAPTIONS.items()}
_LINE = re.compile(r"^(" + "|".join(map(re.escape, KINDS)) + r"): (.*)$")


def replay_from_log(text: str, pilot_seat: int | None = None) -> dict:
    """把測試用的 forge-sim log 反過來做成回放（錄製器的格式）。pilot_seat：那一方改名成 LLM 駕駛的 Pilot(n)-。"""
    names = [P1, P2]
    if pilot_seat is not None:
        names[pilot_seat] = names[pilot_seat].replace("Ai(", "Pilot(", 1)
    steps, winner, ms = [], None, 0
    for line in text.splitlines():
        if m := re.match(r"^Game Result: Game \d+ ended in (\d+) ms\. (.+) has won!", line):
            ms, winner = int(m.group(1)), [P1, P2].index(m.group(2))
            continue
        if m := _LINE.match(line):
            body = m.group(2).replace(P1, names[0]).replace(P2, names[1])
            steps.append({"i": len(steps), "kind": KINDS[m.group(1)], "text": body, "state": {}})
    return {"schema": "deckanvil-replay/1", "source": "forge-events", "approximate": False, "game": 0, "seed": 1,
            "players": [{"seat": 0, "name": names[0], "deck": A}, {"seat": 1, "name": names[1], "deck": B}],
            "result": {"winner": winner, "turns": 6, "ms": ms, "timedOut": False, "error": None},
            "steps": steps}


def make_replay_run(tmp: Path) -> Path:
    run = tmp / "replay-test"
    (run / "games").mkdir(parents=True)
    for name, text in (("game-000", GAME1), ("game-002", GAME2)):
        with gzip.open(run / "games" / f"{name}.json.gz", "wt", encoding="utf-8") as f:
            # 第二局我方由 LLM 駕駛：名稱是 Pilot(1)-…，分析時要當成同一副牌
            json.dump(replay_from_log(text, pilot_seat=0 if name == "game-002" else None), f)
    (run / "games" / "game-001.json.gz").write_bytes(b"not gzip")  # 錄到一半中斷的檔案：略過
    decks = tmp / "decks"
    decks.mkdir()
    (decks / "a.dck").write_text(DECK_A, encoding="utf-8")
    (decks / "b.dck").write_text(DECK_B, encoding="utf-8")
    (run / "run.json").write_text(json.dumps({"kind": "replay", "deck": A, "opponent": B,
                                              "deck_files": [str(decks / "a.dck"), str(decks / "b.dck")]}),
                                  encoding="utf-8")
    return run


def test_replay_converts_to_forge_log(tmp_path):
    run = make_replay_run(tmp_path)
    src = ensure_text_log(run)
    text = (src / "games.log").read_text(encoding="utf-8")
    assert "Pilot(" not in text
    assert text.count("Game Result:") == 2
    assert f"Game Result: Game 2 ended in 800 ms. {P1} has won!" in text
    assert replay_ids(run) == ["game-000", "game-002"]  # 壞掉的 game-001 被略過
    assert (src / "deck0.dck").exists() and (src / "deck1.dck").exists()


def test_replay_analysis_matches_forge_log(tmp_path):
    """同樣的對局，從回放分析和從 forge-sim log 分析，統計要一樣。"""
    replay = make_replay_run(tmp_path / "r")
    make_log(tmp_path / "f")
    reps_r, _ = analyze_results(replay)
    reps_f, _ = analyze_results(tmp_path / "f" / "forge-test", user_dir=tmp_path / "f" / "forge-user")
    assert [r.name for r in reps_r] == [r.name for r in reps_f] == [A, B]  # 雙方各一份
    for rep_r, rep_f in zip(reps_r, reps_f):
        assert len(rep_r.games) == 2
        assert rep_r.matchups == rep_f.matchups
        assert rep_r.stats == rep_f.stats


def test_cached_analysis_regenerates_when_new_games(tmp_path):
    run = make_replay_run(tmp_path)
    data = cached_analysis(run)
    assert data["decks"][0]["matchups"][0]["games"] == 2
    with gzip.open(run / "games" / "game-003.json.gz", "wt", encoding="utf-8") as f:
        json.dump(replay_from_log(GAME2), f)
    assert cached_analysis(run)["decks"][0]["matchups"][0]["games"] == 3
    assert replay_ids(run) == ["game-000", "game-002", "game-003"]


def test_analysis_api_links_replay_games(tmp_path):
    make_replay_run(tmp_path / "results")
    env = ForgeEnv(tmp_path / "forge", tmp_path / "forge-user")
    client = TestClient(create_app(tmp_path, env, CardDB(tmp_path / "cards.json")))
    r = client.get("/api/analysis/replay-test")
    assert r.status_code == 200, r.text
    deck = r.json()["decks"][0]
    assert [g["replay"] for g in deck["games"]] == ["game-000", "game-002"]
    assert {k["replay"] for k in deck["key_games"]} <= {"game-000", "game-002"}
