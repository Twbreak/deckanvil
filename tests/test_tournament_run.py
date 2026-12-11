"""店家賽的執行（tourneyrun）和 API：存檔格式、比賽的回放、停止、Forge 當掉重打、啟動失敗、送出的設定檢查。

不開 Forge：FakePool 代替整個 Forge 行程池；測 ForgePool 本身時用 fake_serve.py 模仿 Java 的 --serve。
真的用 Forge 打一屆是功能清單上的手動項目（tournament.forge）。
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB
from deckanvil.viewer import tourneyrun
from deckanvil.viewer.runs import _safe, load_replay, read_run
from deckanvil.viewer.server import create_app
from deckanvil.viewer.tourneyrun import ForgePool, TourneyConfig, TourneyRunner, list_tournaments, new_job, run_job

import fake_tourney
from fake_tourney import FakePool, fake_prepare
from featuremark import feature


def deck(name: str) -> str:
    return f"About\nName {name}\n\nDeck\n60 Mountain\n\nSideboard\n2 Mountain\n"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "decks").mkdir()
    for f, name in (("red.txt", "Test Red"), ("blue.txt", "Test Blue"), ("green.txt", "Test Green")):
        (tmp_path / "decks" / f).write_text(deck(name), encoding="utf-8")
    (tmp_path / "results").mkdir()
    FakePool.gate = None
    FakePool.delay = 0.0
    return tmp_path


def make_runner(project: Path, counts=(3, 3, 3), me="decks/green.txt", rounds=5, cut=4, events=3, sideboard=True,
                pool=FakePool, parallel=2) -> TourneyRunner:
    files = ("red.txt", "blue.txt", "green.txt")
    entries = [(f"decks/{f}", project / "decks" / f, n) for f, n in zip(files, counts) if n]
    cfg = TourneyConfig(entries, me, rounds, cut, events, sideboard, seed=11, parallel=parallel)
    job = new_job(cfg, "abc12345", "20261211-120000")
    env = ForgeEnv(project / "forge", project / "forge-user")
    (project / "forge").mkdir(exist_ok=True)
    return TourneyRunner(env, None, project / "results" / job.tournament, cfg, job, cache_dir=project / "cache",
                         cancel=threading.Event(), prepare_fn=fake_prepare, pool_factory=pool)


def saved(runner: TourneyRunner) -> dict:
    return json.loads((runner.out_dir / "tournament.json").read_text(encoding="utf-8"))


def test_whole_run_is_saved_with_replays_for_every_match(project: Path):
    runner = make_runner(project)
    run_job(runner)
    job = runner.job
    assert job.status == "done", job.message
    assert job.total == 3 * (5 * 4 + 3) and job.done == job.total and job.events_done == 3
    assert job.message.startswith("完成 3 屆")
    data = saved(runner)
    assert data["schema"] == "deckanvil-tournament/1" and set(data["environment"]) >= {"deckanvil", "forge"}
    assert data["finished"] and not data["cancelled"] and not data["running"]
    assert [e["name"] for e in data["entrants"]][6:] == ["我", "Test Green #2", "Test Green #3"]
    assert all(e["finished"] for e in data["events"])
    assert len(data["events"][0]["rows"]) == 9 and data["events"][0]["rows"][0]["place"] == 1
    s = data["summary"]
    assert s["events"] == 3 and s["me"]["deck_name"] == "Test Green"
    assert s["me"]["champion"] == 0  # 紅一定贏綠
    assert {r["name"]: r["champions"] for r in s["decks"]}["Test Red"] == 3

    final = data["events"][0]["playoff"][-1][0]
    run_id = final["run"]
    assert run_id == f"{runner.out_dir.name}~e01-{final['id']}"
    run = read_run(project / "results", run_id)
    assert run["id"] == run_id and run["kind"] == "replay" and len(run["games"]) in (2, 3)
    assert all(p is not None for p in run["pairings"][0]["deck_paths"])  # 比賽資料夾裡有牌表副本
    assert load_replay(project / "results", run_id, run["games"][0]["id"])["schema"] == "deckanvil-replay/1"
    meta = json.loads((runner.out_dir / "matches" / f"e01-{final['id']}" / "run.json").read_text(encoding="utf-8"))
    assert meta["schema"] == "deckanvil-run/1" and meta["environment"] == data["environment"]
    match_dir = runner.out_dir / "matches" / f"e01-{final['id']}"
    assert json.loads((match_dir / "summary.json").read_text(encoding="utf-8"))["schema"] == "deckanvil-summary/1"
    assert meta["tournament"]["stage"] == "playoff" and meta["tournament"]["sideboard"] is True
    assert meta["games"][1]["sideboard"][0] == ["-1 Opt", "+1 Counterspell"]

    items = list_tournaments(project / "results")
    assert len(items) == 1 and items[0]["id"] == runner.out_dir.name and items[0]["events_done"] == 3
    assert items[0]["me"]["deck_name"] == "Test Green"


def test_earlier_events_are_queued_first(project: Path):
    FakePool.instances = []
    runner = make_runner(project, events=3)
    run_job(runner)
    submitted = FakePool.instances[-1].submitted
    assert len(submitted) == runner.job.total
    for priority, job in submitted:  # 佇列先拿數字小的：前面的屆、前面的輪先打
        t = runner.events[job.event]
        p = t.pairing(job.pairing)
        assert priority[0] == job.event
        assert priority[1] == (p.round if p.stage == "swiss" else t.swiss_rounds + p.round)
    assert len(list((runner.out_dir / "matches").iterdir())) == runner.job.total


@feature("tournament.schedule")
def test_one_forge_finishes_each_event_before_the_next(project: Path):
    """FakePool 只有一個工作執行緒：前面的屆一直有比賽可排（同一區打完就往下排），Forge 又等這場處理完才拿下一場，
    所以第 1 屆每一場都在第 2 屆之前打。"""
    FakePool.instances = []
    runner = make_runner(project, events=2)
    run_job(runner)
    played = [job.event for job in FakePool.instances[-1].played]
    assert len(played) == runner.job.total
    assert played == sorted(played)


def test_cancel_keeps_finished_events(project: Path):
    FakePool.delay = 0.01
    runner = make_runner(project, events=5)
    t = threading.Thread(target=run_job, args=(runner,))
    t.start()
    deadline = time.monotonic() + 20
    while runner.job.events_done < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    runner.cancel.set()
    t.join(20)
    assert runner.job.status == "done" and runner.job.message.startswith("已停止")
    data = saved(runner)
    assert data["cancelled"] and not data["finished"]
    assert 1 <= data["summary"]["events"] < 5


def serve_pool(monkeypatch):
    """真的 ForgePool，只是 Java 換成 fake_serve.py。"""
    script = str(Path(__file__).with_name("fake_serve.py"))
    monkeypatch.setattr(ForgePool, "command", lambda self: [sys.executable, script])
    return ForgePool


def test_forge_pool_protocol_and_retry_after_crash(project: Path, monkeypatch, tmp_path: Path):
    marker = tmp_path / "crashed"
    monkeypatch.setenv("FAKE_SERVE_CRASH", str(marker))
    runner = make_runner(project, counts=(2, 2, 1), rounds=0, cut=5, events=1, pool=serve_pool(monkeypatch))
    run_job(runner)
    assert runner.job.status == "done", runner.job.message
    assert marker.exists()  # 真的當掉過一次
    assert runner.job.done == 4 and runner.job.games == 8  # 重打的那場只算重打後的兩局
    data = saved(runner)
    assert data["finished"] and data["warnings"] == []
    log = (runner.out_dir / "tournament.log").read_text(encoding="utf-8")
    assert "重打" in log and "OutOfMemoryError" in log
    crashed = marker.read_text(encoding="utf-8")
    meta = json.loads((runner.out_dir / "matches" / crashed / "run.json").read_text(encoding="utf-8"))
    assert [g["index"] for g in meta["games"]] == [0, 1]


def test_forge_that_never_starts_is_an_error(project: Path, monkeypatch):
    monkeypatch.setenv("FAKE_SERVE_DIE", "1")
    runner = make_runner(project, counts=(2, 2, 1), rounds=0, cut=5, events=1, pool=serve_pool(monkeypatch))
    run_job(runner)
    assert runner.job.status == "error" and "Forge 啟動失敗" in runner.job.message
    data = saved(runner)
    assert data["error"] and not data["finished"]


def test_nested_ids_stay_inside_the_tournament(project: Path):
    runner = make_runner(project, counts=(2, 2, 1), rounds=0, cut=5, events=1)
    run_job(runner)
    results = project / "results"
    tid = runner.out_dir.name
    for bad in (f"{tid}~..", f"{tid}~../{tid}", f"{tid}~decks", "replay-x~e01-p1-m02", f"{tid}~e01-p1-m02~x"):
        with pytest.raises(FileNotFoundError):
            read_run(results, bad)
    with pytest.raises(FileNotFoundError):  # 刪除、匯出用的檢查不接受比賽 id
        _safe(results, f"{tid}~e01-p1-m02")


@pytest.fixture
def client(project: Path, monkeypatch) -> TestClient:
    fake_tourney.install(monkeypatch)
    trashed = []
    from deckanvil.viewer import server

    monkeypatch.setattr(server, "trash", lambda p: (trashed.append(p.name), __import__("shutil").rmtree(p)))
    monkeypatch.setattr(server, "recycle_problem", lambda p: None)
    app = create_app(project, ForgeEnv(project / "no-forge", project / "forge-user"), CardDB(project / "cards.json"))
    c = TestClient(app)
    c.trashed = trashed
    return c


def body(**kw) -> dict:
    b = {"entries": [{"deck": "decks/red.txt", "count": 4}, {"deck": "decks/blue.txt", "count": 5}],
         "me": "decks/blue.txt", "swiss_rounds": 5, "top_cut": 4, "events": 2, "sideboard": False, "seed": 5}
    b.update(kw)
    return b


@pytest.mark.parametrize("change,message", [
    ({"entries": []}, "還沒有加入參賽牌組"),
    ({"entries": [{"deck": "decks/red.txt", "count": 2}, {"deck": "decks/red.txt", "count": 3}]}, "重複加入"),
    ({"entries": [{"deck": "decks/red.txt", "count": 4}], "me": None}, "5～64"),
    ({"me": "decks/green.txt"}, "不在參賽牌組裡"),
    ({"top_cut": 2}, "決賽圈只能是"),
    ({"events": 0}, "屆數"),
    ({"parallel": 9}, "同時開的 Forge"),
])
def test_start_rejects_bad_settings(client: TestClient, change, message):
    r = client.post("/api/tournaments", json=body(**change))
    assert r.status_code == 400 and message in r.json()["detail"]


def test_start_follow_detail_and_delete(client: TestClient, project: Path):
    job = client.post("/api/tournaments", json=body()).json()
    deadline = time.monotonic() + 20
    while (j := client.get(f"/api/tournament-jobs/{job['id']}").json())["status"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert j["status"] == "done", j["message"]
    items = client.get("/api/tournaments").json()
    assert [i["id"] for i in items] == [j["tournament"]]
    d = client.get(f"/api/tournaments/{j['tournament']}").json()
    assert d["config"]["seed"] == 5 and len(d["events"]) == 2 and "cover" in d["decks"][0]
    assert client.get(f"/api/runs/{d['events'][0]['swiss'][0][0]['run']}").status_code == 200
    assert all(r["id"] != j["tournament"] for r in client.get("/api/runs").json())  # 結果頁不列店家賽
    assert client.get("/api/tournaments/replay-x").status_code == 404
    assert client.post(f"/api/tournaments/{j['tournament']}/delete").json() == {"deleted": j["tournament"]}
    assert client.trashed == [j["tournament"]] and client.get("/api/tournaments").json() == []


def test_only_one_tournament_at_a_time(client: TestClient):
    FakePool.gate = threading.Event()
    first = client.post("/api/tournaments", json=body())
    assert first.status_code == 200
    second = client.post("/api/tournaments", json=body())
    assert second.status_code == 409
    client.post(f"/api/tournament-jobs/{first.json()['id']}/cancel")
    FakePool.gate.set()
    deadline = time.monotonic() + 20
    while client.get(f"/api/tournament-jobs/{first.json()['id']}").json()["status"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert client.post("/api/tournaments", json=body()).status_code == 200  # 停止後可以再開
