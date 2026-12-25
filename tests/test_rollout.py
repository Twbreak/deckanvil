"""批次指令 deckanvil rollout（需求 A2）：任務檔、好幾組配對雙方各坐一次、平行、中斷後續跑、LLM 座位平行。

不開 Java：Forge 行程用 fake_rollout.FakeRecorder 代替，牌組安裝、卡片索引、編譯都換成假的。
"""

from __future__ import annotations

import json
import re
import threading
from collections import Counter
from pathlib import Path

import pytest

from deckanvil import cli, rollout, schemas
from deckanvil.forge import ForgeEnv
from deckanvil.pilot import openai_compat, prompt, records
from deckanvil.rollout import JobError, load_job, run_rollout
from deckanvil.scryfall import CardDB
from deckanvil.viewer import recorder
from deckanvil.viewer.runs import list_runs, load_replay, read_run
from fake_rollout import FakeRecorder, winner_of
from featuremark import feature

DECK = "Deck\n4 Lightning Bolt\n56 Mountain\n"


@pytest.fixture
def proj(tmp_path: Path, monkeypatch) -> tuple[Path, ForgeEnv]:
    root = tmp_path / "proj"
    (root / "decks").mkdir(parents=True)
    for name in ("red", "blue", "green"):
        (root / "decks" / f"{name}.txt").write_text(f"About\nName {name.title()}\n\n{DECK}", encoding="utf-8")
    forge = tmp_path / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    (forge / "forge.profile.properties").write_text("", encoding="utf-8")
    monkeypatch.setattr(recorder, "build_recorder", lambda env, root, javac=None: tmp_path / "classes")
    monkeypatch.setattr(rollout, "forge_card_index", lambda env, cache: {})
    monkeypatch.setattr(rollout, "_install_deck", lambda p, env, fmt, db, used, index: (p.stem.title(), f"{p.stem}.dck"))
    monkeypatch.setattr(rollout, "prepare_card_loading", lambda env, files, log=print: False)
    monkeypatch.setattr(recorder.subprocess, "Popen", FakeRecorder)
    FakeRecorder.reset()
    return root, ForgeEnv(forge, tmp_path / "user")


def write_job(root: Path, name: str = "job", **kw) -> Path:
    job = {"schema": "deckanvil-job/1", "seed": 7, "games": 20, "swap_seats": True, "parallel": 4,
           "pairings": [{"decks": ["decks/red.txt", "decks/blue.txt"]}, {"decks": ["decks/red.txt", "decks/green.txt"]}]}
    job.update(kw)
    path = root / f"{name}.json"
    path.write_text(json.dumps(job), encoding="utf-8")
    return path


def go(root: Path, env: ForgeEnv, job_path: Path, **kw) -> dict:
    return run_rollout(load_job(job_path, root), env, db=CardDB(root / "cards.json"), cache_dir=root / "cache",
                       root=root, log=kw.pop("log", lambda *a: None), **kw)


def group_games(out: Path, gid: str) -> list[int]:
    meta = json.loads((out / "matches" / gid / "run.json").read_text(encoding="utf-8"))
    return [g["index"] for g in meta["games"]]


@feature("cli.rollout")
def test_two_pairings_both_seats_parallel_then_resume(proj):
    """完成條件：2 組配對 × 雙方各坐一次 × 20 局，平行 4 個 Forge；中途停掉再執行，局數一樣、沒有重複的局。"""
    root, env = proj
    job = write_job(root)
    FakeRecorder.stop_after = 30  # 打了 30 局就當機
    first = go(root, env, job)
    out = root / "results" / "rollout-job"
    assert first["status"] == "incomplete" and first["games_done"] == 30 and first["games_total"] == 80
    # 第一輪：4 組各開一個 Forge（平行 4），每組 20 局；再試一次時已經沒有進展
    head = FakeRecorder.started[:4]
    assert sorted(Path(c[c.index("--out") + 1]).parent.name for c in head) == ["m01", "m01-swap", "m02", "m02-swap"]
    assert all(c[c.index("--only") + 1] == ",".join(map(str, range(20))) for c in head)
    before = {g["id"]: set(group_games(out, g["id"])) for g in first["groups"]}

    FakeRecorder.started.clear()
    FakeRecorder.stop_after = None
    second = go(root, env, job)
    assert second["status"] == "done" and second["games_done"] == 80
    for cmd in FakeRecorder.started:  # 第二次只打沒打完的局
        gid = Path(cmd[cmd.index("--out") + 1]).parent.name
        assert not set(map(int, cmd[cmd.index("--only") + 1].split(","))) & before[gid]
    for g in second["groups"]:
        games = group_games(out, g["id"])
        assert games == list(range(20)), g["id"]  # 每組剛好 0～19 局，沒有重複
        assert len(list((out / "matches" / g["id"] / "games").glob("game-*.json.gz"))) == 20
        summary = json.loads((out / "matches" / g["id"] / "summary.json").read_text(encoding="utf-8"))
        m = summary["matchups"][0]
        assert m["wins"] + m["losses"] + m["draws"] == 20 and m["missing"] == 0
        assert g["wins"] == [sum(winner_of(i) == 0 for i in range(20)), sum(winner_of(i) == 1 for i in range(20))]
    # 換邊：m01-swap 的座位 0 是藍
    swap = next(g for g in second["groups"] if g["id"] == "m01-swap")
    assert swap["names"] == ["Blue", "Red"] and swap["swapped"] is True and swap["decks"] == ["decks/blue.txt", "decks/red.txt"]
    state = json.loads((out / "rollout.json").read_text(encoding="utf-8"))
    assert state["schema"] == "deckanvil-rollout/1" and state["seed"] == 7 and state["environment"]["forge"]
    assert state["job"]["games"] == 20


@feature("cli.rollout")
def test_cancel_keeps_finished_games(proj):
    root, env = proj
    job = write_job(root, games=12, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"]}])
    cancel = threading.Event()
    FakeRecorder.delay = 0.05
    lines = []

    def log(line: str) -> None:
        lines.append(line)
        if sum("局：" in x for x in lines) >= 5:
            cancel.set()

    first = go(root, env, job, log=log, cancel=cancel)
    assert first["status"] == "cancelled" and 5 <= first["games_done"] < 24
    second = go(root, env, job)
    assert second["status"] == "done"
    out = root / "results" / "rollout-job"
    assert group_games(out, "m01") == list(range(12)) and group_games(out, "m01-swap") == list(range(12))


@feature("cli.rollout")
def test_progress_matches_run_json_at_any_moment(proj, monkeypatch):
    """程式隨時可能被強制關掉，所以 rollout.json 的局數要跟各組 run.json 裡的一樣，不能自己數：續跑是看 run.json。"""
    root, env = proj
    out = root / "results" / "rollout-job"
    monkeypatch.setattr(recorder, "CHECKPOINT_SECONDS", 0.1)  # 每打兩三局才寫一次 run.json
    FakeRecorder.delay = 0.04
    seen = []  # 每打完一局當下：印出來的局數、rollout.json 的、run.json 合計的

    def log(line: str) -> None:
        if "局：" in line:
            state = json.loads((out / "rollout.json").read_text(encoding="utf-8"))
            saved = sum(len(group_games(out, g["id"])) for g in state["groups"] if (out / g["dir"] / "run.json").exists())
            assert state["games_done"] == sum(g["done"] for g in state["groups"])
            assert all(sum(g["wins"]) + g["draws"] == g["done"] for g in state["groups"])
            seen.append((int(line.split()[-1].split("／")[0]), state["games_done"], saved))

    done = go(root, env, write_job(root, games=10, parallel=1, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"]}]),
              log=log)
    assert [played for played, _, _ in seen] == list(range(1, 21))
    assert all(state == saved < played for played, state, saved in seen)
    assert any(played - state > 1 for played, state, _ in seen)  # run.json 真的有落後幾局的時候
    assert done["status"] == "done" and done["games_done"] == 20


@feature("cli.rollout")
def test_automatic_retry_does_not_duplicate_decisions(proj):
    """打到一半當機、同一次執行裡自動再試成功：那一局先前寫的決策要清掉，統計才不會多算。"""
    root, env = proj
    job = write_job(root, games=6, parallel=1, swap_seats=False,
                    pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["policy:student", "forge"]}],
                    policies={"student": {"backend": "forge"}})
    FakeRecorder.stop_after = 3  # 第 4 局打到一半當機
    played = []

    def log(line: str) -> None:
        if "再試一次" in line:
            FakeRecorder.stop_after = None
        if "局：" in line:
            played.append(line.split()[-1])

    assert go(root, env, job, log=log)["status"] == "done"
    assert len(FakeRecorder.started) == 2 and played == [f"{i}／6" for i in range(1, 7)]
    d = root / "results" / "rollout-job" / "matches" / "m01"
    lines = [json.loads(x) for x in (d / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x["game"] for x in lines] == list(range(6))
    assert json.loads((d / "run.json").read_text(encoding="utf-8"))["pilot_stats"]["0"]["delegated"] == 6


@feature("cli.rollout")
def test_llm_seats_run_in_parallel_with_own_bridges(proj):
    """LLM 座位也能平行：每個 Forge 行程一個 bridge 和一組駕駛；中途當機再跑，決策紀錄沒有重複。"""
    root, env = proj
    job = write_job(root, games=6, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"],
                                              "pilots": ["policy:student", "forge"]}],
                    policies={"student": {"backend": "forge"}}, stops="full")
    FakeRecorder.stop_after = 7  # 第 8 局打到一半當機
    first = go(root, env, job)
    assert first["status"] == "incomplete"
    bridges = [c[c.index("--bridge") + 1] for c in FakeRecorder.started[:4]]
    assert len(bridges) == 4 and len(set(bridges)) == 4  # 2 組 × 每組 2 個 Forge，各自一個 bridge
    assert all("--agent" in c for c in FakeRecorder.started)

    FakeRecorder.stop_after = None
    second = go(root, env, job)
    assert second["status"] == "done"
    out = root / "results" / "rollout-job"
    for gid, seat in (("m01", 0), ("m01-swap", 1)):
        d = out / "matches" / gid
        lines = [json.loads(x) for x in (d / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
        assert sorted(x["game"] for x in lines) == list(range(6))  # 每局一個決策，打到一半那局的不會重複
        assert {x["seat"] for x in lines} == {seat}
        assert sorted(p.name for p in (d / "games").glob("*.pilot.jsonl.gz")) == [
            f"game-{i:03d}.pilot.jsonl.gz" for i in range(6)]
        meta = json.loads((d / "run.json").read_text(encoding="utf-8"))
        assert meta["pilot_stats"][str(seat)]["delegated"] == 6  # 兩次跑的決策加起來，從 decisions.jsonl 重算
        assert meta["pilot_config"][str(seat)]["backend"] == "forge"
        assert meta["pilot_config"][str(seat)]["stops"] == ["all"]  # 任務檔的 stops: full
        assert meta["pilots"][str(seat)] == "student（全部交給 Forge AI）" and meta["pilots"][str(1 - seat)] == "Forge AI"


@feature("cli.rollout")
def test_resume_refuses_changed_settings_but_allows_more_games(proj):
    root, env = proj
    one = [{"decks": ["decks/red.txt", "decks/blue.txt"]}]
    job = write_job(root, games=2, pairings=one)
    assert go(root, env, job)["status"] == "done"
    deck = root / "decks" / "blue.txt"
    original = deck.read_text(encoding="utf-8")
    deck.write_text(original + "1 Island\n", encoding="utf-8")
    with pytest.raises(JobError, match="內容改過了：decks/blue.txt"):
        go(root, env, job)
    deck.write_text(original, encoding="utf-8")
    with pytest.raises(JobError, match="種子跟上次不一樣"):
        go(root, env, write_job(root, games=2, pairings=one, seed=8))
    with pytest.raises(JobError, match="駕駛改了"):
        go(root, env, write_job(root, games=2, pairings=[dict(one[0], pilots=["policy:p", "forge"])],
                                policies={"p": {"backend": "forge"}}))
    with pytest.raises(JobError, match="swap_seats"):
        go(root, env, write_job(root, games=2, pairings=one, swap_seats=False))
    FakeRecorder.started.clear()
    more = go(root, env, write_job(root, games=4, pairings=one))  # 局數可以加：只打多出來的局
    assert more["status"] == "done" and more["games_done"] == 8
    assert sorted(c[c.index("--only") + 1] for c in FakeRecorder.started) == ["2,3", "2,3"]


@feature("pilot.keep_prompts")
def test_keep_prompts_stores_what_the_server_received(proj, monkeypatch):
    """B6 完成條件：打開 keep_prompts 的批次，每個決策存的 prompt 跟伺服器收到的逐字相同，重問也是。"""
    root, env = proj
    sent = []

    def chat(url, body, timeout):
        sent.append(tuple(m["content"] for m in body["messages"]))
        return {"choices": [{"message": {"content": json.dumps({"action": "pass", "notes": f"第 {len(sent)} 則"})}}]}, False

    monkeypatch.setattr(openai_compat, "list_models", lambda url: {"ok": True, "models": [{"id": "m1"}]})
    monkeypatch.setattr(openai_compat, "chat", chat)
    FakeRecorder.statuses = lambda g, seat: ["retry", "ok"] if g % 2 else ["ok"]
    state = go(root, env, write_job(root, games=4, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"],
                                                              "pilots": ["policy:student", "forge"]}],
                                    policies={"student": {"backend": "openai", "model": "m1", "keep_prompts": True}}))
    assert state["status"] == "done" and state["prompt_version"] == schemas.PROMPT
    stored = []
    for gid in ("m01", "m01-swap"):
        out = root / "results" / "rollout-job" / "matches" / gid
        for d in records.iter_decisions(out):
            stored.append((d["start"]["system"], d["prompt"]))
            assert d["prompt"] == records.rebuild_prompt(d)
            assert d["start"]["pilot"]["prompt_version"] == schemas.PROMPT
        assert '"prompt"' not in (out / "decisions.jsonl").read_text(encoding="utf-8")
    assert len(sent) == 12 and Counter(stored) == Counter(sent)


@feature("pilot.hide_opponent")
def test_hide_opponent_in_job_files(proj):
    """任務檔的 policies 可以開；走 forge 後端（不花錢）加 keep_prompts 就能先檢查模型會看到什麼。"""
    root, env = proj
    path = write_job(root, games=1, swap_seats=False,
                     pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["policy:a", "policy:b"]}],
                     policies={"a": {"backend": "forge", "keep_prompts": True, "hide_opponent": True},
                               "b": {"backend": "pass", "hide_opponent": True}})
    profiles = load_job(path, root).groups[0].profiles
    assert profiles[0]["hide_opponent"] is True and "hide_opponent" not in profiles[1]  # pass 不組 prompt
    assert go(root, env, path)["status"] == "done"
    seat0 = [d for d in records.iter_decisions(root / "results" / "rollout-job" / "matches" / "m01") if d["seat"] == 0]
    assert seat0 and all("Azorius" not in d["prompt"] and d["prompt"] == records.rebuild_prompt(d) for d in seat0)


@feature("pilot.prompt_version")
def test_resume_refuses_another_prompt_version(proj, monkeypatch):
    """打到一半時 prompt.py 升了版：不能接著跑（一批會混了兩種 prompt）。打完的可以再跑，版本維持當時的。"""
    root, env = proj
    llm = dict(games=4, swap_seats=False, policies={"p": {"backend": "forge", "keep_prompts": True}},
               pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["policy:p", "forge"]}])
    plain = dict(llm, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"]}])
    FakeRecorder.stop_after = 2
    assert go(root, env, write_job(root, "llm", **llm))["games_done"] == 2
    FakeRecorder.reset()
    FakeRecorder.stop_after = 2
    assert go(root, env, write_job(root, "plain", **plain))["games_done"] == 2
    FakeRecorder.reset()
    assert go(root, env, write_job(root, "done", **llm))["status"] == "done"
    old = schemas.PROMPT
    # 加上版本以前的 rollout.json 沒有這個欄位，等於第 1 版
    path = root / "results" / "rollout-done" / "rollout.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    del state["prompt_version"]
    path.write_text(json.dumps(state), encoding="utf-8")

    monkeypatch.setattr(prompt, "VERSION", "deckanvil-prompt/99")
    before = sorted((root / "results" / "rollout-llm" / "matches" / "m01" / "games").iterdir())
    with pytest.raises(JobError, match="prompt 版本是 " + old + ".*deckanvil-prompt/99"):
        go(root, env, root / "llm.json")
    assert sorted((root / "results" / "rollout-llm" / "matches" / "m01" / "games").iterdir()) == before  # 什麼都沒動
    assert go(root, env, root / "done.json")["prompt_version"] == "deckanvil-prompt/1"
    with pytest.raises(JobError, match="prompt 版本"):  # 再多打幾局就會混到
        go(root, env, write_job(root, "done", **dict(llm, games=5)))
    assert go(root, env, root / "plain.json")["status"] == "done"  # 雙方 Forge AI 不受影響


@feature("cli.rollout")
@pytest.mark.parametrize("change, message", [
    ({"schema": "deckanvil-job/2"}, "schema 要是 deckanvil-job/1"),
    ({"games": 0}, "games 要是 1 以上的整數"),
    ({"record": "summary"}, "還沒做（需求 D1）"),
    ({"stops": "lots"}, "stops 要是"),
    ({"pairings": []}, "至少要有一組配對"),
    ({"pairings": [{"decks": ["decks/red.txt", "decks/none.txt"]}]}, "找不到牌表 decks/none.txt"),
    ({"pairings": [{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["claude", "forge"]}]}, "不認得的駕駛"),
    ({"pairings": [{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["forge:", "forge"]}]}, "不認得的駕駛"),
    ({"pairings": [{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["policy:x", "forge"]}]}, "policies 裡沒有"),
    ({"pairings": [{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["policy:x", "forge"]}],
      "policies": {"x": {"type": "http"}}}, "沒有寫策略伺服器的位址"),
    ({"pairings": [{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["policy:x", "forge"]}],
      "policies": {"x": {"backend": "openai"}}}, "沒有選模型"),
    ({"pairings": [{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["policy:x", "forge"]}],
      "policies": {"x": {"backend": "forge", "keep_prompts": 1}}}, "keep_prompts 要是 true 或 false"),
    ({"pairings": [{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["profile:nope", "forge"]}]}, "找不到 LLM 設定"),
    ({"color": "red"}, "不認得的欄位：color"),
])
def test_job_problems_are_explained(proj, change, message):
    root, _ = proj
    with pytest.raises(JobError, match=message):
        load_job(write_job(root, **change), root)


@feature("cli.rollout")
def test_parallel_used_is_what_the_games_were_played_with(proj):
    """rollout.json 的 parallel_used 記打那些局時的平行數；打完後再跑一次（預設 1）不會被蓋掉。"""
    root, env = proj
    FakeRecorder.stop_after = 2
    state = go(root, env, write_job(root, games=4, parallel=4))
    assert 0 < state["games_done"] < 8 and state["parallel_used"] == [4]
    FakeRecorder.reset()
    assert go(root, env, write_job(root, games=4, parallel=2))["parallel_used"] == [4, 2]  # 中途改過
    again = go(root, env, write_job(root, games=4, parallel=1))
    assert again["job"]["parallel"] == 1 and again["parallel_used"] == [4, 2]

    path = root / "results" / "rollout-job" / "rollout.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    del old["parallel_used"]  # 以前的 rollout.json 沒有這個欄位，只能用最後一次任務檔裡的
    old["job"]["parallel"] = 3
    path.write_text(json.dumps(old), encoding="utf-8")
    assert go(root, env, write_job(root, games=4, parallel=1))["parallel_used"] == [3]


@feature("cli.rollout")
def test_job_resolves_policies_and_web_profiles(proj):
    root, _ = proj
    job = load_job(write_job(root, games=1, stops="standard", pairings=[
        {"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["policy:student", "profile:claude-sonnet"]}],
        policies={"student": {"backend": "openai", "base_url": "http://127.0.0.1:8000/v1", "model": "gemma-4-12b"}}),
        root)
    g, swap = job.groups
    assert g.profiles[0]["model"] == "gemma-4-12b" and g.profiles[0]["name"] == "student"
    assert g.profiles[1]["backend"] == "claude"  # 網頁「設定」的預設 LLM 設定
    assert g.profiles[0]["stops"] == g.profiles[1]["stops"] == "standard"  # 任務檔的 stops 蓋過各自的設定
    assert swap.profiles == {1: g.profiles[0], 0: g.profiles[1]} and swap.decks == g.decks[::-1]
    assert job.out == root / "results" / "rollout-job" and job.parallel == 4


@feature("cli.rollout")
def test_forge_level_goes_to_that_seat_only(proj):
    """forge:Hardest 只讓那個座位先試算，換邊時跟著換；LLM 對手也可以；沒有這個難度或風格就先說，不開 Forge。"""
    root, env = proj
    (env.forge_dir / "res" / "ai").mkdir(parents=True)
    for name in ("Default", "Hardest", "Reckless"):
        (env.forge_dir / "res" / "ai" / f"{name}.ai").write_text("", encoding="utf-8")
    pair = {"decks": ["decks/red.txt", "decks/blue.txt"]}
    level = lambda cmd: [cmd[i + 1] for i, x in enumerate(cmd) if x == "--ai"]  # noqa: E731
    policies = {"p": {"backend": "pass"}}
    out = go(root, env, write_job(root, games=1, parallel=1, policies=policies,
                                  pairings=[{**pair, "pilots": ["policy:p", "forge:Hardest"]}, {**pair, "pilots": ["forge", "forge"]}]))
    assert out["status"] == "done"
    assert sorted(map(level, FakeRecorder.started)) == [[], [], ["0=Default@Hardest"], ["1=Default@Hardest"]]
    assert sorted([cmd[i + 1] for i, x in enumerate(cmd) if x == "--search"] for cmd in FakeRecorder.started) == [[], [], ["0=max"], ["1=max"]]
    meta = json.loads((root / "results" / "rollout-job" / "matches" / "m01-swap" / "run.json").read_text(encoding="utf-8"))
    assert meta["forge_levels"] == {"0": "Hardest"} and meta["pilots"] == {"0": "Forge AI・最難", "1": "p（什麼都不做）"}

    FakeRecorder.reset()
    for typo, why in (("Harder", "沒有「Harder」這個難度（難度可用 forge:Fast、forge:Normal、forge:Hard、forge:Hardest，"),
                      ("Hard:Calm", "Forge 沒有「Calm」這個風格")):
        with pytest.raises(JobError, match=re.escape(why)):
            go(root, env, write_job(root, "typo", games=1, pairings=[{**pair, "pilots": ["forge", f"forge:{typo}"]}]))
    assert not FakeRecorder.started and not (root / "results" / "rollout-typo").exists()


@feature("cli.rollout")
@pytest.mark.parametrize("pilot, level, style, label", [
    ("forge:Hardest", "Hardest", "Default", "Forge AI・最難"),
    ("forge:Hard:Reckless", "Hard", "Reckless", "Forge AI・困難・莽撞"),
    ("forge:Reckless", "Hardest", "Reckless", "Forge AI・最難・莽撞"),  # 難度和風格分開之前的寫法，那時都用最強的試算
])
def test_forge_level_and_style_in_a_job(proj, pilot, level, style, label):
    root, _ = proj
    g = load_job(write_job(root, games=1, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": ["forge", pilot]}]), root).groups[0]
    assert (g.forge_ai[1].level, g.forge_ai[1].style) == (level, style) and list(g.forge_ai) == [1]
    assert g.pilot_name(1) == label and g.pilot_name(0) == "Forge AI"


@feature("cli.rollout")
def test_out_folder_with_other_things_is_refused(proj):
    root, env = proj
    (root / "results" / "rollout-job").mkdir(parents=True)
    (root / "results" / "rollout-job" / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(JobError, match="已經有別的東西"):
        go(root, env, write_job(root, games=1))


@feature("cli.rollout")
def test_cli_rollout(proj, monkeypatch, capsys):
    root, env = proj
    monkeypatch.chdir(root)
    write_job(root, games=3, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"]}])
    args = ["rollout", "job.json", "--forge-dir", str(env.forge_dir), "--user-dir", str(env.user_dir)]
    assert cli.main(args) == 0
    text = capsys.readouterr().out
    assert "m01-swap" in text and "95% 信賴區間" in text and "rollout-job" in text
    assert "2 組 × 每組 3 局" in text and "[m01] 第 1 局" in text
    assert cli.main(args) == 0  # 再跑一次：都打完了
    assert "都已經打完" in capsys.readouterr().out
    write_job(root, games=3, seed=99, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"]}])
    assert cli.main(args) == 2
    assert "種子跟上次不一樣" in capsys.readouterr().err


@feature("results.rollout")
def test_results_list_has_every_group(proj):
    root, env = proj
    go(root, env, write_job(root, games=2, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"]}]))
    runs = {r["id"]: r for r in list_runs(root / "results")}
    assert set(runs) == {"rollout-job~m01", "rollout-job~m01-swap"}
    r = runs["rollout-job~m01-swap"]
    assert r["batch"] == "rollout-job" and r["game_count"] == 2 and r["pairings"][0]["players"] == ["Blue", "Red"]
    detail = read_run(root / "results", "rollout-job~m01")
    assert [g["id"] for g in detail["games"]] == ["game-000", "game-001"]
    assert load_replay(root / "results", "rollout-job~m01", "game-001")["schema"] == "deckanvil-replay/1"
