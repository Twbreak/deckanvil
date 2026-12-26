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
from deckanvil.viewer.forgeai import ForgeAi
from deckanvil.viewer.runs import _safe, is_forge_pilot, load_replay, read_run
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
    (tmp_path / "decks" / "tiny.txt").write_text("Deck\n10 Mountain\n", encoding="utf-8")
    (tmp_path / "results").mkdir()
    FakePool.gate = None
    FakePool.delay = 0.0
    return tmp_path


def make_runner(project: Path, counts=(3, 3, 3), me="decks/green.txt", rounds=5, cut=4, events=3, sideboard=True,
                pool=FakePool, parallel=2, ai=None, pilots=None, slots=None, make_backend=None,
                levels=None) -> TourneyRunner:
    """counts：紅、藍、綠各幾個人；me 那副的第一個人排第一（「我」）。ai、levels：每個人的風格、難度（照排好的順序），預設都是 Default、Fast。
    pilots：每個人的 LLM 駕駛設定（照排好的順序，None 是 Forge AI）；slots、make_backend 交給 TourneyRunner。"""
    files = ("red.txt", "blue.txt", "green.txt")
    people = [f"decks/{f}" for f, n in zip(files, counts) for _ in range(n)]
    if me in people:
        people.insert(0, people.pop(people.index(me)))
    ai = [ForgeAi(*x) for x in zip(levels or ["Fast"] * len(people), ai or ["Default"] * len(people))]
    pilots = pilots or [None] * len(people)
    players = [(rel, project / rel, a, pp) for rel, a, pp in zip(people, ai, pilots)]
    cfg = TourneyConfig.build(players, rounds, cut, events, sideboard, seed=11, parallel=parallel)
    job = new_job(cfg, "abc12345", "20261211-120000")
    env = ForgeEnv(project / "forge", project / "forge-user")
    (project / "forge").mkdir(exist_ok=True)
    return TourneyRunner(env, None, project / "results" / job.tournament, cfg, job, cache_dir=project / "cache",
                         cancel=threading.Event(), prepare_fn=fake_prepare, pool_factory=pool, slots=slots,
                         make_backend=make_backend)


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
    assert [e["name"] for e in data["entrants"]][:3] == ["我", "玩家 2", "玩家 3"]
    assert [data["decks"][e["deck"]]["name"] for e in data["entrants"]][:4] == ["Test Green", "Test Red", "Test Red", "Test Red"]
    assert data["config"]["me"] == "decks/green.txt"
    assert data["config"]["entries"] == [{"deck": "decks/green.txt", "count": 3}, {"deck": "decks/red.txt", "count": 3},
                                         {"deck": "decks/blue.txt", "count": 3}]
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


@feature("tournament.ai")
def test_every_seat_plays_with_its_own_style(project: Path):
    FakePool.instances = []
    ai = ["Reckless", "Cautious", "Default", "Zany", "Reckless", "Default", "Experimental", "Cautious", "Default"]
    runner = make_runner(project, events=2, ai=ai)
    run_job(runner)
    assert runner.job.status == "done", runner.job.message
    data = saved(runner)
    assert [e["ai"] for e in data["entrants"]] == ai
    assert data["config"]["lineup"][0] == {"deck": "decks/green.txt", "ai": "Reckless", "level": "Fast"}
    assert [x["ai"] for x in data["config"]["lineup"]] == ai
    assert {r["player"]: r["ai"] for r in data["events"][0]["rows"]} == dict(enumerate(ai))
    submitted = FakePool.instances[-1].submitted
    assert submitted
    for _, job in submitted:  # 每一場送給 Forge 的都是雙方自己的風格
        p = runner.events[job.event].pairing(job.pairing)
        assert job.payload(120)["ai"] == [ai[p.players[0]], ai[p.players[1]]]
        meta = json.loads((job.out_dir / "run.json").read_text(encoding="utf-8"))
        assert meta["tournament"]["ai"] == [ai[p.players[0]], ai[p.players[1]]]
        assert all(is_forge_pilot(x) for x in meta["pilots"].values())  # 不是 LLM 駕駛
        assert job.payload(120)["search"] == {} and meta["forge_levels"] is None


@feature("tournament.level")
@pytest.mark.parametrize("search", [False, True])
def test_everyone_plays_at_their_own_level_except_llms(project: Path, search):
    from deckanvil.pilot.backends import ForgeBackend

    FakePool.instances = []
    ai = ["Default", "Cautious", "Reckless", *["Default"] * 6]
    levels = ["Hardest", "Hard", "Hard", "Normal", *["Fast"] * 5] if search else None
    modes = {0: "max", 2: "on", 3: "on"} if search else {}  # 參賽者 → 怎麼試算；玩家 2 是 LLM，沒有難度
    llm = {"id": "x", "name": "測試", "backend": "forge", "model": "m"}
    runner = make_runner(project, events=1, ai=ai, levels=levels, pilots=[None, llm, *[None] * 7],
                         make_backend=lambda p, unload: ForgeBackend())
    run_job(runner)
    assert runner.job.status == "done", runner.job.message
    data = saved(runner)
    assert data["config"]["search"] is search and list_tournaments(project / "results")[0]["search"] is search
    assert [e.get("level") for e in data["entrants"]][:4] == (["Hardest", None, "Hard", "Normal"] if search
                                                             else ["Fast", None, "Fast", "Fast"])
    pool = FakePool.instances[-1]
    assert bool(pool.ai_args) is search  # 有人會試算才要換設定檔的資料夾
    seen = set()
    for _, job in pool.submitted:
        players = runner.events[0].pairing(job.pairing).players
        payload = job.payload(120)
        assert payload["search"] == {str(s): modes[p] for s, p in enumerate(players) if p in modes}
        assert payload["ai"] == [f"{ai[p]}@{levels[p]}" if p in modes else ai[p] for p in players]
        assert payload["timeout"] == (7200 if 1 in players else 600 if payload["search"] else 120)
        meta = json.loads((job.out_dir / "run.json").read_text(encoding="utf-8"))
        assert meta["forge_levels"] == ({str(s): levels[p] for s, p in enumerate(players) if p in modes} or None)
        assert meta["tournament"]["ai"] == [ai[p] for p in players]
        seen |= set(meta["pilots"].values())
    assert seen == {"測試（m）", "Forge AI"} | ({"Forge AI・最難", "Forge AI・困難・莽撞", "Forge AI・普通"} if search
                                             else {"Forge AI・快速・莽撞"})


def themed_deck(name: str, spells: list[tuple[int, str]], land: str = "Mountain") -> str:
    main = "\n".join(f"{n} {c}" for n, c in spells)
    return f"About\nName {name}\n\nDeck\n{main}\n{60 - sum(n for n, _ in spells)} {land}\n"


@feature("tournament.themes")
def test_similar_decks_share_a_theme(project: Path):
    burn = [(4, "Goblin Guide"), (4, "Monastery Swiftspear"), (4, "Lightning Bolt"), (4, "Lava Spike"),
            (4, "Rift Bolt"), (4, "Skewer the Critics"), (4, "Searing Blaze"), (4, "Eidolon of the Great Revel")]
    burn2 = burn[:6] + [(4, "Light Up the Stage"), (4, "Fireblast")]  # 換了兩組牌：6／8 一樣
    control = [(4, "Counterspell"), (4, "Brainstorm"), (4, "Ponder"), (4, "Lightning Bolt"), (4, "Snapcaster Mage")]
    for f, text in (("burn.txt", themed_deck("Burn", burn)), ("burn2.txt", themed_deck("Burn B", burn2)),
                    ("ctl.txt", themed_deck("Control", control, "Island"))):
        (project / "decks" / f).write_text(text, encoding="utf-8")
    order = ["burn", "ctl", "burn2", "burn2", "ctl", "burn2"]
    players = [(f"decks/{x}.txt", project / "decks" / f"{x}.txt", ForgeAi()) for x in order]
    cfg = TourneyConfig.build(players, 0, 6, 1, False, seed=3)
    assert [d for d, _ in cfg.decks] == ["decks/burn.txt", "decks/ctl.txt", "decks/burn2.txt"]
    assert cfg.counts() == [1, 2, 3] and cfg.me == "decks/burn.txt"
    job = new_job(cfg, "abc12345", "20261211-120000")
    env = ForgeEnv(project / "forge", project / "forge-user")
    runner = TourneyRunner(env, None, project / "results" / job.tournament, cfg, job, cache_dir=project / "cache",
                           cancel=threading.Event(), prepare_fn=fake_prepare, pool_factory=FakePool)
    run_job(runner)
    assert runner.job.status == "done", runner.job.message
    # 兩副燒牌同一個主題，代表的是用的人多的 Burn B；控制自己一個
    assert saved(runner)["themes"] == [{"decks": [0, 2], "rep": 2}, {"decks": [1], "rep": 1}]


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


def people(*decks: str, ai: str = "Default", level: str = "Fast") -> list[dict]:
    return [{"deck": f"decks/{d}.txt" if d else "", "ai": ai, "level": level} for d in decks]


def body(**kw) -> dict:
    b = {"players": people("blue", *["red"] * 4, *["blue"] * 4), "swiss_rounds": 5, "top_cut": 4, "events": 2,
         "sideboard": False, "seed": 5}
    b.update(kw)
    return b


@pytest.mark.parametrize("change,message", [
    ({"players": []}, "還沒有參賽者"),
    ({"players": people("red", "red", "blue", "blue")}, "5～64"),
    ({"players": people(*["red"] * 65)}, "5～64"),
    ({"players": people("red", "red", "", "blue", "blue")}, "玩家 3：還沒選牌組"),
    ({"players": people(*["red"] * 9, ai="Reckless")}, "我：Forge 沒有「Reckless」這個風格"),
    ({"players": people(*["red"] * 9, level="Impossible")}, "我：沒有「Impossible」這個難度"),
    ({"players": people(*["red"] * 8, "tiny")}, "decks/tiny.txt："),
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


@feature("tournament.ai")
def test_style_list_and_start_with_styles(client: TestClient, project: Path):
    assert client.get("/api/forge-ai").json()["styles"] == [{"id": "Default", "label": "預設"}]  # 找不到 Forge：只有預設
    ai_dir = project / "no-forge" / "res" / "ai"
    ai_dir.mkdir(parents=True)
    for n in ("Reckless", "Default", "Zany", "Cautious"):
        (ai_dir / f"{n}.ai").write_text("PLAY_AGGRO=false\n", encoding="utf-8")
    assert client.get("/api/forge-ai").json()["styles"] == [
        {"id": "Default", "label": "預設"}, {"id": "Cautious", "label": "謹慎"}, {"id": "Reckless", "label": "莽撞"},
        {"id": "Zany", "label": "Zany"}]
    players = people("blue", *["red"] * 4, *["blue"] * 4)
    for k, p in enumerate(players):
        p["ai"] = ("Reckless", "Cautious", "Zany")[k % 3]
    job = client.post("/api/tournaments", json=body(players=players, events=1)).json()
    deadline = time.monotonic() + 20
    while (j := client.get(f"/api/tournament-jobs/{job['id']}").json())["status"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    d = client.get(f"/api/tournaments/{j['tournament']}").json()
    assert [e["ai"] for e in d["entrants"]] == [p["ai"] for p in players]
    assert d["entrants"][0] == {"name": "我", "deck": 0, "me": True, "ai": "Reckless", "level": "Fast"}
    assert [x["name"] for x in d["decks"]] == ["Test Blue", "Test Red"] and [x["count"] for x in d["decks"]] == [5, 4]
    assert d["themes"] == [{"decks": [0], "rep": 0}, {"decks": [1], "rep": 1}]


@feature("tournament.themes")
def test_old_tournaments_get_themes_from_their_deck_copies(client: TestClient, project: Path):
    d = project / "results" / "tournament-20261201-100000-cafebabe"
    (d / "decks").mkdir(parents=True)
    spells = [(4, "Goblin Guide"), (4, "Lightning Bolt"), (4, "Lava Spike"), (4, "Rift Bolt")]
    (d / "decks" / "0-a.txt").write_text(themed_deck("A", spells), encoding="utf-8")
    (d / "decks" / "1-b.txt").write_text(themed_deck("B", spells[:3] + [(4, "Fireblast")]), encoding="utf-8")
    (d / "decks" / "2-c.txt").write_text(themed_deck("C", [(4, "Counterspell")], "Island"), encoding="utf-8")
    decks = [{"name": n, "file": f"decks/{f}.txt", "snapshot": f"decks/{k}-{f}.txt", "count": c}
             for k, (n, f, c) in enumerate((("A", "a", 2), ("B", "b", 3), ("C", "c", 1)))]
    (d / "tournament.json").write_text(json.dumps({
        "kind": "tournament", "version": 1, "created": "2026-12-01T10:00:00", "finished": True,
        "config": {"players": 6, "swiss_rounds": 0, "top_cut": 6, "events": 1, "sideboard": False, "seed": 1},
        "decks": decks, "entrants": [], "events": [], "summary": {"events": 0, "me": None, "decks": []}}),
        encoding="utf-8")
    data = client.get(f"/api/tournaments/{d.name}").json()
    assert data["themes"] == [{"decks": [0, 1], "rep": 1}, {"decks": [2], "rep": 2}]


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


# ---------------------------------------------------------------- LLM 駕駛參賽

VLLM = {"id": "local", "name": "本機 vLLM", "backend": "openai", "model": "m1", "base_url": "http://127.0.0.1:8000/v1",
        "stops": "standard"}


def forge_backends(made: list | None = None):
    """不呼叫 LLM 的駕駛（每題都交給 Forge AI），停點照設定。"""
    from deckanvil.pilot.backends import ForgeBackend
    from deckanvil.pilot.settings import stop_points

    def make(profile, keep_prompts=False, unload=True):
        assert unload is False  # 店家賽跟對打一樣：Ollama 等名額都還了才卸載
        b = ForgeBackend()
        b.stops = stop_points(profile["stops"])
        if made is not None:
            made.append(b)
        return b

    return make


def wait_until(cond, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < deadline, "等太久"
        time.sleep(0.02)


def test_match_queue_skips_llm_matches_without_slots():
    from deckanvil.pilot.slots import LlmSlots
    from deckanvil.viewer.tourneyrun import MatchJob, MatchQueue

    slots = LlmSlots(lambda key: 1)
    q = MatchQueue(slots)

    def match(name, pilot=None):
        return MatchJob(0, name, name, (Path("a.dck"), Path("b.dck")), Path(name), 1, 3, -1, False,
                        pilots=(pilot, None))

    q.put(match("llm-1", VLLM), (0, 1, 0))
    q.put(match("forge", None), (0, 1, 1))
    q.put(match("llm-2", VLLM), (0, 1, 2))
    first = q.take(0.01)
    assert first.folder == "llm-1" and first.holding == (VLLM["base_url"],)
    second = q.take(0.01)
    assert second.folder == "forge"  # 名額滿了：後面 Forge 對 Forge 的先打
    assert q.take(0.01) is None and q.waiting() == "店家賽用了 1 個"
    q.release(first)
    assert first.holding == () and slots.used(VLLM["base_url"]) == 0
    q.release(first)  # 只還一次
    third = q.take(0.01)
    assert third.folder == "llm-2" and q.waiting() is None and len(q) == 0
    q.release(third)


@feature("tournament.llm")
def test_llm_entrants_play_through_a_bridge_per_match(project: Path):
    from deckanvil.pilot.settings import stop_points
    from deckanvil.pilot.slots import LlmSlots

    made = []
    slots = LlmSlots(lambda key: 2)
    pilots = [VLLM, None, None, None, None, None]
    runner = make_runner(project, counts=(2, 2, 2), me="decks/green.txt", rounds=3, cut=0, events=1,
                         pilots=pilots, slots=slots, make_backend=forge_backends(made))
    run_job(runner)
    assert runner.job.status == "done", runner.job.message
    assert runner.job.llm and "（LLM）剛決定" in runner.job.decision and runner.job.waiting is None
    assert slots.usage() == {}  # 名額都還了
    data = saved(runner)
    assert data["entrants"][0]["pilot"] == {"id": "local", "name": "本機 vLLM", "backend": "openai", "model": "m1"}
    assert "pilot" not in data["entrants"][1]
    assert data["config"]["lineup"][0]["pilot"]["id"] == "local" and "pilot" not in data["config"]["lineup"][1]
    pool = FakePool.instances[-1]
    llm = [j for j in pool.played if any(j.pilots)]
    assert len(llm) == 3 and len(made) == 3  # 我每輪一場，每場一個新的駕駛
    for payload in pool.payloads:
        assert payload["bridge"].startswith("127.0.0.1:") and payload["timeout"] == tourneyrun.LLM_GAME_TIMEOUT
        seat = 0 if payload["agents"][0]["seat"] == 0 else 1
        assert payload["agents"] == [{"seat": seat, "stops": ",".join(stop_points("standard"))}]
    for j in pool.played:
        meta = json.loads((j.out_dir / "run.json").read_text(encoding="utf-8"))
        if not any(j.pilots):
            assert meta["pilots"] == {"0": "Forge AI", "1": "Forge AI"} and meta["decisions"] is None
            assert meta["pilot_stats"] is None and not (j.out_dir / "decisions.jsonl").exists()
            continue
        seat = 0 if j.pilots[0] else 1
        assert meta["pilots"][str(seat)] == "本機 vLLM（m1）" and meta["pilots"][str(1 - seat)] == "Forge AI"
        assert meta["pilot_config"][str(seat)]["backend"] == "forge" and meta["decisions"] == "decisions.jsonl"
        games = len(meta["games"])
        assert meta["pilot_stats"][str(seat)]["delegated"] == games  # 每局一題，都交給 Forge AI
        assert meta["tournament"]["llm"][seat]["name"] == "本機 vLLM" and meta["tournament"]["llm"][1 - seat] is None
        lines = (j.out_dir / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == games
        assert all((j.out_dir / "games" / f"game-{g:03d}.pilot.jsonl.gz").exists() for g in range(games))
        assert read_run(project / "results", f"{runner.out_dir.name}~{j.folder}")["pilots"][seat] == "本機 vLLM（m1）"


@feature("tournament.llm", "tournament.schedule")
def test_llm_matches_wait_for_slots_while_forge_matches_play(project: Path):
    from deckanvil.pilot.slots import LlmSlots

    FakePool.instances = []
    slots = LlmSlots(lambda key: 1)
    assert slots.acquire([VLLM["base_url"]], 1, "對打") == 1  # 對打佔著唯一的名額
    runner = make_runner(project, counts=(2, 2, 2), me="decks/green.txt", rounds=3, cut=0, events=2,
                         pilots=[VLLM, None, None, None, None, None], slots=slots, make_backend=forge_backends())
    t = threading.Thread(target=run_job, args=(runner,), daemon=True)
    t.start()
    wait_until(lambda: runner.job.waiting == "對打用了 1 個")
    wait_until(lambda: FakePool.instances and len(FakePool.instances[-1].played) >= 4)  # 兩屆第一輪的 Forge 對 Forge
    pool = FakePool.instances[-1]
    assert not any(any(j.pilots) for j in pool.played) and runner.job.status == "running"
    slots.release([VLLM["base_url"]], 1, "對打")
    t.join(20)
    assert runner.job.status == "done", runner.job.message
    assert runner.job.waiting is None and slots.usage() == {}
    assert sum(any(j.pilots) for j in pool.played) == 6  # 兩屆各三輪，我每輪一場
    assert saved(runner)["finished"]


@feature("pilot.absent")
def test_llm_that_ran_out_is_reported(project: Path):
    from deckanvil.pilot.backends import Backend, Decision
    from deckanvil.pilot.slots import LlmSlots

    class Spent(Backend):
        def decide(self, req):
            self.paused = "今天的免費次數用完了"
            return Decision({"delegate": True, "reason": self.paused}, error=self.paused)

    runner = make_runner(project, counts=(2, 2, 2), me="decks/green.txt", rounds=3, cut=0, events=1,
                         pilots=[VLLM, None, None, None, None, None], slots=LlmSlots(lambda key: 2),
                         make_backend=lambda *a, **kw: Spent())
    run_job(runner)
    assert runner.job.status == "done", runner.job.message
    who = f"{saved(runner)['entrants'][0]['name']}的 LLM"
    assert len(runner.job.absent) == 1 and runner.job.absent[0].startswith(f"{who} 現在沒有在打")
    [note] = [w for w in saved(runner)["warnings"] if "LLM" in w]  # 結果頁也看得到
    assert note.startswith(f"{who} 有 ") and "今天的免費次數用完了" in note and note in runner.job.warning
    assert any("回合起" in line and "由 Forge AI 代打" in line for line in runner.job.output)


@feature("tournament.llm")
def test_start_with_llm_pilots(client: TestClient, project: Path, monkeypatch):
    from deckanvil.pilot import settings as pilot_settings

    (project / "data").mkdir(exist_ok=True)
    (project / "data" / "pilot-settings.json").write_text(json.dumps(
        {"version": 1, "profiles": [VLLM], "servers": {VLLM["base_url"]: {"backend": "openai", "parallel": 2}}}),
        encoding="utf-8")
    monkeypatch.setattr(pilot_settings, "make_backend", forge_backends())
    players = people("blue", *["red"] * 4, *["blue"] * 4)
    players[3]["pilot"] = "nobody"
    r = client.post("/api/tournaments", json=body(players=players, events=1))
    assert r.status_code == 400 and "玩家 4：找不到 LLM 駕駛「nobody」" in r.json()["detail"]
    players[3]["pilot"] = "forge"
    players[0]["pilot"] = players[5]["pilot"] = "local"
    r = client.post("/api/tournaments", json=body(players=players, events=1))
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["llm"] is True
    deadline = time.monotonic() + 20
    while (j := client.get(f"/api/tournament-jobs/{job['id']}").json())["status"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert j["status"] == "done", j["message"]
    assert "（LLM）剛決定" in j["decision"] and j["waiting"] is None
    d = client.get(f"/api/tournaments/{j['tournament']}").json()
    assert [e.get("pilot", {}).get("name") for e in d["entrants"]][:6] == ["本機 vLLM", None, None, None, None,
                                                                          "本機 vLLM"]
    assert client.app.state.llm_slots.usage() == {}
    assert client.get("/api/pilot/servers").json()[0]["used"] == 0
