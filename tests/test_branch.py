"""分支重跑 deckanvil branch（需求 C1）：任務檔、題目檢查、分配工作、續跑、失敗處理、輸出格式。

不開 Forge：Java 端用 tests/fake_branch.py 這個真的子行程代替。真的重打、重新發牌在 test_forge_integration.py。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from deckanvil import branch, cli, schemas
from deckanvil.branch import JobError, parse_job, read_playouts, run_branch
from deckanvil.forge import ForgeEnv
from deckanvil.pilot import records
from deckanvil.scryfall import CardDB
from deckanvil.viewer import recorder
from featuremark import feature

DECK = "Deck\n4 Lightning Bolt\n56 Mountain\n"


def obs(id: int, kind: str = "priority", stack: tuple = (), **kw) -> dict:
    return {"id": id, "kind": kind, "state": {"turn": id, "phase": "MAIN1", "active": "you", "stack": list(stack)},
            "actions": [{"id": "a1"}, {"id": "pass"}], **kw}


def decision(id: int, answer: dict, status: str = "ok", attempt: int = 1, seat: int = 0, **kw) -> dict:
    return {"type": "decision", "game": 0, "seat": seat, "id": id, "attempt": attempt, "obs": obs(id, **kw),
            "answer": answer, "status": status}


# 第幾筆：0 座位 1 讓過、1 第 2 題先答錯、2 重問後答對、3 攻擊、4 堆疊有東西、5 最後交給 Forge AI
DECISIONS = [
    decision(1, {"action": "pass"}, seat=1),
    decision(2, {"action": "a7", "reason": "x"}, "retry"),
    decision(2, {"action": "a1", "targets": [["o1"]], "reason": "x"}, attempt=2),
    decision(3, {"attackers": []}, kind="attack"),
    decision(4, {"action": "pass"}, stack=("s1",)),
    decision(5, {"action": "a9"}, "fallback"),
]


def write_run(run: Path, **meta) -> Path:
    (run / "decks").mkdir(parents=True)
    for n in ("a", "b"):
        (run / "decks" / f"{n}.txt").write_text(DECK, encoding="utf-8")
    (run / "run.json").write_text(json.dumps({
        "seed": 99, "deck": "Red", "opponent": "Blue", "deck_snapshots": ["decks/a.txt", "decks/b.txt"],
        "games": [{"index": 0, "winner": 0, "turns": 9}], **meta}), encoding="utf-8")
    starts = [{"type": "start", "game": 0, "seat": s, "hello": {}, "pilot": {"stops": ["own:MAIN1"]}} for s in (0, 1)]
    records.write_game(records.record_path(run, 0), [{"type": "header", "schema": schemas.PILOT, "game": 0},
                                                     *starts, *DECISIONS])
    return run


class Proj:
    def __init__(self, tmp_path: Path):
        self.root, self.log = tmp_path, tmp_path / "jobs.log"
        self.env = ForgeEnv(tmp_path / "forge", tmp_path / "user")
        self.opts: dict = {"log": str(self.log)}
        self.db = CardDB(tmp_path / "cards.json")
        self.messages: list[str] = []

    def job(self, questions: list[dict] | None = None, **kw) -> dict:
        if questions is None:
            questions = [{"run": "batch~m01", "game": 0, "seat": 0, "id": 2,
                          "candidates": ["recorded", {"name": "same", "action": "a1", "targets": [["o1"]]},
                                         {"action": "pass"}]}]
        return {"schema": schemas.BRANCH_JOB, "seed": 5, "deals": 3, "parallel": 2, "questions": questions, **kw}

    def run(self, raw: dict, **opts) -> tuple[dict, list[dict]]:
        self.opts = {"log": str(self.log), **opts}
        job = parse_job(raw, self.root)
        state = run_branch(job, self.env, db=self.db, cache_dir=self.root / "cache", log=self.messages.append)
        return state, list(read_playouts(job.out))

    def sent(self) -> list[dict]:
        """假的 Forge 收到的工作；每個行程一個檔案（見 fake_branch.py），同一個行程的照順序。"""
        return [json.loads(x) for f in self.logs() for x in f.read_text(encoding="utf-8").splitlines()]

    def logs(self) -> list[Path]:
        return sorted(self.root.glob(f"{self.log.stem}-*.jsonl"), key=lambda f: f.stat().st_mtime_ns)

    def forget(self) -> None:
        for f in self.logs():
            f.unlink()


@pytest.fixture
def proj(tmp_path: Path, monkeypatch) -> Proj:
    forge = tmp_path / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    (forge / "forge.profile.properties").write_text("", encoding="utf-8")
    (tmp_path / "cards.json").write_text(json.dumps(
        {n.lower(): {"name": n, "layout": "normal"} for n in ("Lightning Bolt", "Mountain")}), encoding="utf-8")
    write_run(tmp_path / "results" / "batch" / "matches" / "m01")
    p = Proj(tmp_path)
    monkeypatch.setattr(recorder, "build_recorder", lambda env, root, javac=None: tmp_path / "classes")
    monkeypatch.setattr(branch, "forge_card_index", lambda env, cache: {"lightning bolt": [], "mountain": []})
    monkeypatch.setattr(branch, "prepare_card_loading", lambda env, files, log=print: False)
    monkeypatch.setattr(branch, "_command",
                        lambda env, classes: [sys.executable, str(Path(__file__).with_name("fake_branch.py")),
                                              json.dumps(p.opts)])
    return p


def core(rows: list[dict]) -> list[dict]:
    return [{k: v for k, v in r.items() if k not in ("ms", "replay_ms")} for r in rows]


@feature("cli.branch")
def test_every_candidate_is_played_on_the_same_deals(proj: Proj):
    state, rows = proj.run(proj.job())
    assert state["status"] == "done" and state["schema"] == schemas.BRANCH and state["environment"]["forge"]
    assert state["playouts_done"] == state["playouts_total"] == 12  # recorded、same、c2 和自動加上的 forge，各 3 次
    q = state["questions"][0]
    assert q["key"] == "batch~m01/g0/s0/d2" and q["status"] == "ok"
    # recorded 是重問之後真的打出去的那個答案，不帶理由
    assert q["candidates"]["recorded"] == {"action": "a1", "targets": [["o1"]]}
    assert q["candidates"]["forge"] == {"delegate": True} and q["warnings"] == ["opponent_face_down_kept"]
    assert [(r["candidate"], r["deal"]) for r in rows] == [(c, k) for c in ("recorded", "same", "c2", "forge")
                                                           for k in range(3)]
    assert all(r["schema"] == schemas.PLAYOUT and r["status"] == "ok" and r["won"] == (r["winner"] == 0) for r in rows)
    seeds = {k: {r["seed"] for r in rows if r["deal"] == k} for k in range(3)}
    assert all(len(s) == 1 for s in seeds.values()) and len(set.union(*seeds.values())) == 3
    by = {(r["candidate"], r["deal"]): (r["winner"], r["turns"], r["life"]) for r in rows}
    assert all(by["recorded", k] == by["same", k] for k in range(3))
    # Java 收到的是那一題為止的紀錄，target 指到第一次問的那一筆
    play = next(j for j in proj.sent() if "target" in j)
    assert play["target"] == 1 and len(play["records"]) == 2 and play["seed"] == 99 and play["game"] == 0
    assert play["agents"] == [{"seat": 0, "stops": "own:MAIN1"}, {"seat": 1, "stops": "own:MAIN1"}]
    assert "Name=Red" in Path(play["decks"][0]).read_text(encoding="utf-8")


@feature("cli.branch")
def test_result_does_not_depend_on_parallel_and_changes_with_seed(proj: Proj):
    _, one = proj.run(proj.job(parallel=1, out="p1"))
    _, four = proj.run(proj.job(parallel=4, out="p4"))
    _, other = proj.run(proj.job(seed=6, out="s6"))
    assert core(one) == core(four)
    assert not {r["seed"] for r in one} & {r["seed"] for r in other}


@feature("cli.branch")
def test_unusable_questions_are_marked_with_a_reason(proj: Proj):
    write_run(proj.root / "noseed", seed=None)
    write_run(proj.root / "diverged")
    ask = lambda run, id: {"run": run, "game": 0, "seat": 0, "id": id, "candidates": ["recorded"]}  # noqa: E731
    state, rows = proj.run(proj.job([ask("batch~m01", 3), ask("batch~m01", 4), ask("batch~m01", 77), ask("batch~m01", 5),
                                     ask("noseed", 2), {**ask("batch~m01", 2), "game": 8},
                                     ask("diverged", 2), ask("diverged", 5)], deals=1),
                           diverge={"diverged/g0": 3})
    got = {q["key"]: q["reason"] for q in state["questions"]}
    assert got == {"batch~m01/g0/s0/d3": "unsupported_kind", "batch~m01/g0/s0/d4": "stack_not_empty",
                   "batch~m01/g0/s0/d77": "not_found", "batch~m01/g0/s0/d5": None, "noseed/g0/s0/d2": "no_record",
                   "batch~m01/g8/s0/d2": "no_record",
                   "diverged/g0/s0/d2": None, "diverged/g0/s0/d5": "not_replayable"}  # 第 3 筆走樣，之前的題還能用
    assert {r["question"] for r in rows} == {k for k, v in got.items() if v is None}
    # 最後由 Forge AI 代打的題：recorded 就是 forge
    q = next(q for q in state["questions"] if q["id"] == 5 and q["reason"] is None)
    assert q["recorded_by_forge"] and q["candidates"]["recorded"] == {"delegate": True}
    assert state["games"]["batch~m01/g0"]["same_result"] is True
    assert state["games"]["diverged/g0"]["same_result"] is False and state["games"]["diverged/g0"]["at"] == 3


@feature("cli.branch")
def test_failed_playouts_are_kept_with_a_reason_and_the_rest_still_runs(proj: Proj):
    raw = proj.job([{"run": "batch~m01", "game": 0, "seat": 0, "id": 2, "key": "q",
                     "candidates": ["recorded", {"name": "bad", "action": "a99"}]}])
    _, good = proj.run({**raw, "out": "good"})
    state, rows = proj.run({**raw, "out": "bad"}, crash=["q|recorded|0"], crash_once=["q|recorded|2"],
                           timeout=["q|recorded|1"])
    by = {(r["candidate"], r["deal"]): r for r in rows}
    assert [by["recorded", k]["status"] for k in range(3)] == ["crashed", "timeout", "ok"]
    assert all(by["bad", k]["status"] == "illegal" and by["bad", k]["won"] is None for k in range(3))
    assert all(r["reason"] for r in rows if r["status"] != "ok")
    # 當掉、逾時只影響那一次，其他的跟沒出事時一樣
    fine = {(r["candidate"], r["deal"]) for r in rows if r["status"] == "ok"}
    assert fine == {("recorded", 2)} | {("forge", k) for k in range(3)}
    assert core([r for r in good if (r["candidate"], r["deal"]) in fine]) == core([r for r in rows if r["status"] == "ok"])
    assert state["playout_status"] == {"crashed": 1, "timeout": 1, "ok": 4, "illegal": 3}


@feature("cli.branch")
def test_interrupted_job_continues_without_repeating(proj: Proj, monkeypatch):
    raw = proj.job(out="run", parallel=1)
    _, whole = proj.run({**raw, "out": "whole"})
    real, seen = branch._Worker._read, []

    def read(self):
        m = real(self)
        if m and m["type"] == "playout":
            seen.append(m)
            if len(seen) == 6:
                raise KeyboardInterrupt
        return m

    monkeypatch.setattr(branch._Worker, "_read", read)
    with pytest.raises(KeyboardInterrupt):
        proj.run(raw)
    monkeypatch.setattr(branch._Worker, "_read", real)
    out = proj.root / "run"
    assert json.loads((out / "branch.json").read_text(encoding="utf-8"))["status"] == "incomplete"
    assert len(list(read_playouts(out))) == 5
    with (out / "playouts.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"schema": "寫到一半')  # 程式被強制關掉
    proj.forget()
    state, rows = proj.run(raw)
    assert core(rows) == core(whole) and state["status"] == "done"
    sent = proj.sent()
    assert sum(len(j["tasks"]) for j in sent) == 7 and all("target" in j for j in sent)  # 檢查過的局不再檢查
    # 加大 deals、加候選：只補沒打過的
    proj.forget()
    raw["questions"][0]["candidates"].append({"name": "new", "action": "a1"})
    _, more = proj.run({**raw, "deals": 4})
    assert len(more) == 20 and sum(len(j["tasks"]) for j in proj.sent()) == 8


@feature("cli.branch")
def test_resume_refuses_a_different_job(proj: Proj):
    raw = proj.job(out="run")
    proj.run(raw)
    with pytest.raises(JobError, match="種子不一樣"):
        proj.run({**raw, "seed": 6})
    with pytest.raises(JobError, match="deals 不能減少"):
        proj.run({**raw, "deals": 1})
    changed = json.loads(json.dumps(raw))
    changed["questions"][0]["candidates"][1]["action"] = "a3"
    with pytest.raises(JobError, match="候選 same 改過"):
        proj.run(changed)
    (proj.root / "other").mkdir()
    (proj.root / "other" / "x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(JobError, match="已經有別的東西"):
        proj.run({**raw, "out": "other"})


@feature("cli.branch")
@pytest.mark.parametrize("change, message", [
    ({"schema": "x"}, "schema"), ({"seed": None}, "缺少 seed"), ({"deals": 0}, "deals"), ({"typo": 1}, "typo"),
    ({"questions": []}, "至少要有一題"),
])
def test_bad_job_says_what_is_wrong(proj: Proj, change, message):
    with pytest.raises(JobError, match=message):
        parse_job({**proj.job(), **change}, proj.root)


@feature("cli.branch")
@pytest.mark.parametrize("change, message", [
    ({"run": "nope"}, "找不到結果資料夾"), ({"id": "2"}, "id 要是整數"), ({"candidates": []}, "candidates"),
    ({"candidates": ["best"]}, "不認得的候選"), ({"candidates": [{"targets": []}]}, "缺少 action"),
    ({"candidates": [{"action": "a1", "mode": 1}]}, "不認得的欄位"),
    ({"candidates": [{"action": "a1", "name": "forge"}]}, "名稱不能是"),
    ({"candidates": [{"action": "a1", "name": "x"}, {"action": "a2", "name": "x"}]}, "重複"),
])
def test_bad_question_says_what_is_wrong(proj: Proj, change, message):
    raw = proj.job()
    raw["questions"][0].update(change)
    with pytest.raises(JobError, match=message):
        parse_job(raw, proj.root)


def test_same_question_twice_is_refused(proj: Proj):
    raw = proj.job()
    with pytest.raises(JobError, match="題目重複"):
        parse_job({**raw, "questions": raw["questions"] * 2}, proj.root)


@feature("cli.branch")
def test_cli(proj: Proj, monkeypatch, capsys):
    monkeypatch.chdir(proj.root)
    monkeypatch.setattr(branch.recorder, "DEFAULT_CACHE", proj.root / "cache")
    monkeypatch.setattr(cli, "CardDB", lambda: proj.db)
    raw = proj.job()
    raw["questions"].append({"run": "batch~m01", "game": 0, "seat": 0, "id": 3, "candidates": ["recorded"]})
    (proj.root / "try.json").write_text(json.dumps(raw), encoding="utf-8")
    args = ["branch", "try.json", "--forge-dir", "forge", "--user-dir", "user"]
    assert cli.main([*args, "-n", "2", "-p", "1", "--seed", "8"]) == 0
    text = capsys.readouterr().out
    assert "可以用的題目 1／2" in text and "打完 8 次：ok 8" in text and "unsupported_kind" in text
    state = json.loads((proj.root / "results" / "branch-try-s8" / "branch.json").read_text(encoding="utf-8"))
    assert state["seed"] == 8 and state["deals"] == 2 and state["timing"][0]["parallel"] == 1
    (proj.root / "try.json").write_text("{}", encoding="utf-8")
    assert cli.main(args) == 2 and "schema" in capsys.readouterr().err


@feature("cli.branch")
def test_recorded_uses_the_payment_that_was_really_paid(proj):
    """付款由程式補正的決策（pay_fixed）：當時真的打出去的是補過的明細，照模型寫錯的重打會被當成不合法。"""
    wrong = {"action": "a1", "targets": [["o1"]], "pay": ["4:U"], "payment_error": "pay 的格式不對"}
    fixed = {**decision(2, wrong, attempt=2), "pay_fixed": {"reason": "pay 不夠付：還欠 {R}", "pay": ["4:U", "5:R"]}}
    path = records.record_path(proj.root / "results/batch/matches/m01", 0)
    records.write_game(path, [{"type": "header", "schema": schemas.PILOT, "game": 0},
                              *({"type": "start", "game": 0, "seat": s, "hello": {}, "pilot": {"stops": ["own:MAIN1"]}} for s in (0, 1)),
                              *DECISIONS[:2], fixed])
    state, _ = proj.run(proj.job())
    assert state["questions"][0]["candidates"]["recorded"] == {"action": "a1", "targets": [["o1"]], "pay": ["4:U", "5:R"]}


def test_mana_payment_is_preserved_in_branch_candidates(proj):
    job = proj.job()
    plan = {"action": "a1", "pay": ["4:U", "5:U"]}
    job["questions"][0]["candidates"].append({"name": "keep-blue", **plan})
    state, _ = proj.run(job)
    assert state["questions"][0]["candidates"]["keep-blue"] == plan
