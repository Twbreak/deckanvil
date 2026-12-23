"""大量對局：好幾個 Forge 行程平行錄製、進度即時寫入、邊錄邊轉文字 log、局數上限、建議的平行數量。"""

import gzip
import json
import queue
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil.forge import ForgeEnv
from deckanvil.replaylog import ensure_text_log, game_files, replay_ids, write_text_log, read_game_text
from deckanvil.scryfall import CardDB
from deckanvil.viewer import recorder, sysinfo
from deckanvil.viewer.recorder import record_games, recorder_command, split_games
from deckanvil.viewer.runs import is_forge_pilot, read_run
from deckanvil.viewer.tourneyrun import ForgePool

from test_viewer_server import _replay, client, project  # noqa: F401 — pytest fixture

GiB = 1 << 30


def _write_game(path: Path, index: int, winner: int | None) -> None:
    data = _replay(seat_winner=winner)
    data["game"] = index
    data["steps"][0]["text"] = f"Turn {index + 1} (Ai(1)-A)"
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(data, f)


# ------------------------------------------------------------------ 局號照數字排


def test_game_1000_sorts_after_game_999(tmp_path: Path):
    run = tmp_path / "replay-x"
    (run / "games").mkdir(parents=True)
    for i in (0, 100, 999, 1000, 1001):
        _write_game(run / "games" / f"game-{i:03d}.json.gz", i, 0)
    assert [p.name for p in game_files(run)] == [
        "game-000.json.gz", "game-100.json.gz", "game-999.json.gz", "game-1000.json.gz", "game-1001.json.gz"]
    ensure_text_log(run)
    assert replay_ids(run) == ["game-000", "game-100", "game-999", "game-1000", "game-1001"]
    # 沒有 run.json（錄到一半中斷）時，結果列表也照局號排
    assert [g["id"] for g in read_run(tmp_path, "replay-x")["games"]][-3:] == ["game-999", "game-1000", "game-1001"]


def test_incremental_text_log_matches_full_conversion(tmp_path: Path):
    run = tmp_path / "replay-x"
    (run / "games").mkdir(parents=True)
    for i, w in enumerate([0, 1, None]):
        _write_game(run / "games" / f"game-{i:03d}.json.gz", i, w)
    full = (ensure_text_log(run) / "games.log").read_text(encoding="utf-8")
    shutil.rmtree(run / "analysis")
    games = [(p.name.removesuffix(".json.gz"), read_game_text(p)) for p in game_files(run)]
    assert (write_text_log(run, games) / "games.log").read_text(encoding="utf-8") == full
    assert "Game Result: Game 3 ended in a Draw" in full


# ------------------------------------------------------------------ 分給好幾個 Forge


def test_split_games_interleaves_and_keeps_small_batches_in_one_process():
    assert split_games(5, 3) == [(0, 5)]  # 每個至少 10 局
    assert split_games(25, 3) == [(0, 13), (1, 12)]
    assert split_games(1000, 3) == [(0, 334), (1, 333), (2, 333)]
    assert split_games(50, 1) == [(0, 50)]
    for games, parallel in [(1000, 3), (31, 4), (99, 8)]:
        plan = split_games(games, parallel)
        covered = sorted(first + j * len(plan) for first, n in plan for j in range(n))
        assert covered == list(range(games))  # 每一局剛好一個行程負責


def test_recorder_command_passes_game_range(tmp_path: Path):
    forge = tmp_path / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    env = ForgeEnv(forge, tmp_path / "user")
    one = recorder_command(env, tmp_path / "c", ("a.dck", "b.dck"), tmp_path / "out", 3, 7, 60)
    assert "--first" not in one and "--step" not in one
    cmd = recorder_command(env, tmp_path / "c", ("a.dck", "b.dck"), tmp_path / "out", 334, 7, 60, first=2, step=3)
    assert cmd[cmd.index("--first") + 1] == "2" and cmd[cmd.index("--step") + 1] == "3"
    assert cmd[cmd.index("--games") + 1] == "334" and cmd[-1].endswith("b.dck")


def test_every_recorder_process_checks_attackers_in_order(tmp_path: Path):
    """Forge AI 用「處理器數量」條執行緒決定攻擊順序；一般對局和店家賽都要固定成一條，同一個種子才會打得一樣。"""
    forge = tmp_path / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    env = ForgeEnv(forge, tmp_path / "user")
    battle = recorder_command(env, tmp_path / "c", ("a.dck", "b.dck"), tmp_path / "out", 3, 7, 60)
    serve = ForgePool(env, tmp_path / "c", 0, queue.Queue(), 60).command()
    for cmd in (battle, serve):
        assert cmd.index("-XX:ActiveProcessorCount=1") < cmd.index("ReplayRecorder")  # 放在類別名稱後面就變成程式的參數


def test_forge_levels_reach_every_forge_and_run_json(tmp_path: Path, monkeypatch):
    env, deck = _fake_env(tmp_path, monkeypatch)
    kw = {"games": 20, "db": CardDB(tmp_path / "cards.json"), "seed": 1, "cache_dir": tmp_path / "cache", "parallel": 2}
    run = record_games(env, deck, deck, out_dir=tmp_path / "level", levels={1: "Hardest"}, **kw)
    assert len(FakeForge.started) == 2
    for cmd in FakeForge.started:  # 只有選了程度的座位有；放在牌組前面
        assert cmd.count("--ai") == 1 and cmd[cmd.index("--ai") + 1] == "1=Hardest" and cmd[-1].endswith("a.dck")
    assert json.loads((run.out_dir / "run.json").read_text(encoding="utf-8"))["forge_levels"] == {"1": "Hardest"}
    FakeForge.started = []
    run = record_games(env, deck, deck, out_dir=tmp_path / "plain", **kw)  # 沒選：指令跟以前一樣
    assert all("--ai" not in cmd for cmd in FakeForge.started)
    assert json.loads((run.out_dir / "run.json").read_text(encoding="utf-8"))["forge_levels"] is None


@pytest.mark.parametrize("label, forge", [
    ("Forge AI", True), ("Forge AI・最難", True), ("Forge AI・Zany", True), ("我自己", False),
    ("Claude（claude-sonnet-5-5）", False), ("Forge AI（llama3）", False), ("Forge AI・最難（llama3）", False),
])
def test_forge_pilots_are_told_apart_from_llms(label, forge):
    assert is_forge_pilot(label) is forge


class FakeForge:
    """假的錄製器行程：照 --first／--step／--games 寫回放檔，在 stdout 印 REPLAY 進度行。"""

    started: list[list[str]] = []

    def __init__(self, cmd, **kwargs):
        FakeForge.started.append(cmd)
        arg = lambda name, default: int(cmd[cmd.index(name) + 1]) if name in cmd else default  # noqa: E731
        out = Path(cmd[cmd.index("--out") + 1])
        first, step, games = arg("--first", 0), arg("--step", 1), arg("--games", 1)
        lines = ["Read cards: 864 files\n"]
        for j in range(games):
            g = first + j * step
            name = f"game-{g:03d}.json.gz"
            _write_game(out / name, g, g % 2)
            lines.append(f"REPLAY\t{g}\t{name}\t{g % 2}\t{g + 1}\t{100 + g}\t1\n")
        self.stdout = iter(lines)
        self.returncode = 0

    def poll(self):
        return 0

    def wait(self):
        return 0

    def kill(self):
        pass


def _fake_env(tmp_path: Path, monkeypatch) -> tuple[ForgeEnv, Path]:
    forge = tmp_path / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    (forge / "forge.profile.properties").write_text("", encoding="utf-8")
    deck = tmp_path / "a.txt"
    deck.write_text("Deck\n60 Mountain\n", encoding="utf-8")
    monkeypatch.setattr(recorder, "build_recorder", lambda env, root: tmp_path / "classes")
    monkeypatch.setattr(recorder, "forge_card_index", lambda env, cache: {})
    monkeypatch.setattr(recorder, "_install_deck", lambda p, env, fmt, db, used, index: ("A", "a.dck"))
    monkeypatch.setattr(recorder.subprocess, "Popen", FakeForge)
    FakeForge.started = []
    return ForgeEnv(forge, tmp_path / "user"), deck


def test_parallel_recording_writes_one_ordered_run(tmp_path: Path, monkeypatch):
    env, deck = _fake_env(tmp_path, monkeypatch)
    monkeypatch.setattr(recorder, "CHECKPOINT_SECONDS", 0)
    out = tmp_path / "results" / "replay-bulk"
    seen, partial = [], []

    def on_game(g):
        seen.append(g.index)
        if (out / "run.json").exists():  # 進度每局都寫進 run.json（這裡把間隔設成 0）
            partial.append(json.loads((out / "run.json").read_text(encoding="utf-8")))

    run = record_games(env, deck, deck, games=35, db=CardDB(tmp_path / "cards.json"), out_dir=out, seed=7,
                       cache_dir=tmp_path / "cache", on_game=on_game, parallel=3)
    assert len(FakeForge.started) == 3
    assert sorted(seen) == list(range(35))
    assert [g.index for g in run.games] == list(range(35))
    meta = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert meta["finished"] is True and meta["processes"] == 3 and meta["seed"] == 7
    assert [g["index"] for g in meta["games"]] == list(range(35))
    assert partial and partial[-1]["finished"] is False
    assert all([g["index"] for g in p["games"]] == sorted(g["index"] for g in p["games"]) for p in partial)
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))["matchups"][0]
    assert (summary["wins"], summary["losses"]) == (18, 17)
    log = (out / "recorder.log").read_text(encoding="utf-8")
    assert "[Forge 1] $ " in log and "[Forge 3] REPLAY\t2\t" in log and "(exit code 0, 0, 0)" in log
    # 邊錄邊轉好的文字 log：依局號排，跟事後從回放轉出來的一模一樣，分析時不會再轉一次
    src = out / "analysis" / "source"
    text = (src / "games.log").read_text(encoding="utf-8")
    assert text.count("Game Result:") == 35
    assert json.loads((src / "games.json").read_text(encoding="utf-8")) == [f"game-{i:03d}" for i in range(35)]
    before = (src / "games.log").stat().st_mtime_ns
    ensure_text_log(out)
    assert (src / "games.log").stat().st_mtime_ns == before
    shutil.rmtree(out / "analysis")
    assert (ensure_text_log(out) / "games.log").read_text(encoding="utf-8") == text


def test_llm_pilots_always_use_one_process(tmp_path: Path, monkeypatch):
    env, deck = _fake_env(tmp_path, monkeypatch)
    run = record_games(env, deck, deck, games=30, db=CardDB(tmp_path / "cards.json"),
                       out_dir=tmp_path / "out", seed=1, cache_dir=tmp_path / "cache", parallel=1)
    assert len(FakeForge.started) == 1 and len(run.games) == 30
    assert "--first" not in FakeForge.started[0]


# ------------------------------------------------------------------ 對打 API 的局數上限


def _full_deck(project: Path) -> None:
    text = (project / "decks" / "red.txt").read_text(encoding="utf-8")
    (project / "decks" / "red.txt").write_text(text.replace("20 Mountain", "52 Mountain"), encoding="utf-8")


def test_more_than_50_games_needs_bulk_mode(client: TestClient, project: Path, monkeypatch):  # noqa: F811
    _full_deck(project)
    calls = []

    def fake_record(*a, **k):
        calls.append(k)
        raise RuntimeError("stop")

    monkeypatch.setattr(recorder, "record_games", fake_record)
    body = {"mine": "decks/red.txt", "opponent": "decks/red.txt", "games": 51}
    r = client.post("/api/battles", json=body)
    assert r.status_code == 400 and "大量對局" in r.json()["detail"]
    assert client.post("/api/battles", json={**body, "games": 1001, "bulk": True}).status_code == 422
    assert client.post("/api/battles", json={**body, "bulk": True, "parallel": 9}).status_code == 422

    job = client.post("/api/battles", json={**body, "games": 1000, "bulk": True, "parallel": 3}).json()
    assert job["total"] == 1000 and job["processes"] == 3
    job = client.post("/api/battles", json={**body, "games": 20, "bulk": True, "parallel": 3}).json()
    assert job["processes"] == 2
    job = client.post("/api/battles", json={**body, "games": 50, "parallel": 3}).json()  # 沒打開大量對局：一個
    assert job["processes"] == 1
    for _ in range(100):
        if len(calls) == 3:
            break
        time.sleep(0.02)
    assert sorted(k["parallel"] for k in calls) == [1, 3, 3]


# ------------------------------------------------------------------ 建議的平行數量


def test_parse_size():
    assert sysinfo.parse_size("3g") == 3 * GiB
    assert sysinfo.parse_size("3072M") == 3 * GiB
    assert sysinfo.parse_size("512k") == 512 << 10
    assert sysinfo.parse_size("1024") == 1024
    assert sysinfo.parse_size("lots") is None


def test_recommend_takes_the_tighter_of_cpu_and_memory():
    assert sysinfo.recommend(12, 32 * GiB, 5 * GiB, 3 * GiB)[0] == 3  # 記憶體：(5-2)/1
    assert sysinfo.recommend(4, 64 * GiB, 60 * GiB, 3 * GiB)[0] == 2  # CPU：4/2
    assert sysinfo.recommend(64, 256 * GiB, 200 * GiB, 3 * GiB)[0] == sysinfo.MAX_PARALLEL
    assert sysinfo.recommend(8, 8 * GiB, 2 * GiB, 3 * GiB)[0] == 1  # 記憶體很緊也至少一個
    best, reasons = sysinfo.recommend(16, 8 * GiB, None, 2 * GiB)  # 讀不到可用量：用總量的一半
    assert best == 2 and "總量的一半" in reasons[1]
    assert sysinfo.recommend(8, None, None, None)[0] == 4  # 什麼都讀不到：只看 CPU


def test_memory_cap_estimates_one_gb_per_forge_not_xmx():
    """-Xmx 只是上限，Forge 實際用不到：照 3 GB 算的話 16 GB 的電腦只會建議 2 個。"""
    n, why = sysinfo.memory_cap(16 * GiB, None, 3 * GiB)
    assert n == 6 and "每個 Forge 估 1 GB" in why
    assert sysinfo.memory_cap(32 * GiB, 18 * GiB, None)[0] == 16  # 沒設 -Xmx 也一樣
    n, why = sysinfo.memory_cap(16 * GiB, 5 * GiB, 512 << 20)  # -Xmx 設得比 1 GB 小：照 -Xmx
    assert n == 6 and "最多用 0.5 GB" in why
    assert sysinfo.memory_cap(None, None, 3 * GiB)[0] is None


def test_recommend_stops_at_performance_cores():
    """Apple 晶片：超過效能核心的數量不會更快（M4 實測）；效能核心比一半多時還是留一半給系統。"""
    best, reasons = sysinfo.recommend(10, 16 * GiB, None, 3 * GiB, perf_cores=4)
    assert best == 4 and "4 個效能核心" in reasons[0]
    best, reasons = sysinfo.recommend(10, 32 * GiB, None, 3 * GiB, perf_cores=8)
    assert best == 5 and "留一半" in reasons[0]
    assert sysinfo.recommend(12, 32 * GiB, 20 * GiB, 3 * GiB, perf_cores=None)[0] == 6  # 其他電腦：沒有這一條


def test_performance_cores_only_on_apple_silicon(monkeypatch):
    monkeypatch.setattr(sysinfo.sys, "platform", "win32")
    assert sysinfo.performance_cores() is None
    monkeypatch.setattr(sysinfo.sys, "platform", "linux")
    assert sysinfo.performance_cores() is None


def test_resources_api(client: TestClient):  # noqa: F811
    r = client.get("/api/system/resources").json()
    assert r["cpus"] >= 1 and 1 <= r["recommended"] <= r["max"] == sysinfo.MAX_PARALLEL
    assert r["performance_cores"] is None or 1 <= r["performance_cores"] <= r["cpus"]
    assert r["forge_xmx"] == 3 * GiB and r["reasons"]


def test_settings_page_has_bulk_mode_and_consent(client: TestClient):  # noqa: F811
    html = client.get("/").text
    for needle in ('id="opt-bulk"', 'id="opt-parallel"', 'id="sys-detect"', 'id="sys-consent"', 'data-games="1000"'):
        assert needle in html


def test_first_game_runs_a_later_range_with_its_own_numbers(tmp_path: Path, monkeypatch):
    """first_game：只跑第 5、6 局。局號決定檔名和亂數種子，所以跟整批裡的第 5、6 局一樣（A3）。"""
    env, deck = _fake_env(tmp_path, monkeypatch)
    out = tmp_path / "results" / "replay-later"
    run = record_games(env, deck, deck, games=2, db=CardDB(tmp_path / "cards.json"), out_dir=out, seed=7,
                       cache_dir=tmp_path / "cache", first_game=5)
    [cmd] = FakeForge.started
    assert cmd[cmd.index("--first") + 1] == "5" and cmd[cmd.index("--seed") + 1] == "7"
    assert [g.index for g in run.games] == [5, 6]
    assert sorted(p.name for p in (out / "games").iterdir()) == ["game-005.json.gz", "game-006.json.gz"]
