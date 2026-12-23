"""接真的 Forge 跑 forge-check 的整套檢查（每個 Forge 行程要啟動 10 秒以上，全部約一兩分鐘）。

平常 uv run pytest 會跳過；換了 Forge 版本、改了錄製器或 LLM 駕駛之後，指定 Forge 位置再跑：

    $env:DECKANVIL_FORGE_DIR = "D:\\code\\mtg-test\\forge"; uv run pytest tests/test_forge_integration.py -s

forge-user 預設是 Forge 資料夾旁邊的 forge-user/（可以用 DECKANVIL_FORGE_USER_DIR 指定）。
卡牌索引、錄製器編譯檔、Scryfall 快取用 data/cache/（DECKANVIL_CACHE_DIR 可以換）。
失敗時報告寫在 data/forge-check/，跟 deckanvil forge-check 一樣。
"""

import os
import re
from pathlib import Path

import pytest

from deckanvil.forge import ForgeEnv
from deckanvil.forgecheck import run_checks

FORGE_DIR = os.environ.get("DECKANVIL_FORGE_DIR")
pytestmark = pytest.mark.skipif(not FORGE_DIR, reason="沒有設定 DECKANVIL_FORGE_DIR（真的 Forge 才跑）")


def test_real_forge_passes_all_checks():
    forge_dir = Path(FORGE_DIR)
    user_dir = Path(os.environ.get("DECKANVIL_FORGE_USER_DIR") or forge_dir.parent / "forge-user")
    report = run_checks(ForgeEnv(forge_dir, user_dir), cache_dir=Path(os.environ.get("DECKANVIL_CACHE_DIR", "data/cache")))
    assert report.ok, report.markdown()
    assert {s.key for s in report.steps if s.status == "ok"} >= {"install", "index", "compile", "sim", "record", "pilot"}


def _replay(run_dir: Path, game: int) -> dict:
    import gzip
    import json

    with gzip.open(run_dir / "games" / f"game-{game:03d}.json.gz", "rt", encoding="utf-8") as f:
        return json.load(f)


def _record(tmp_path: Path, name: str, decks: tuple[Path, Path] | None = None, **kw):
    from deckanvil.forgecheck import SMOKE_DECKS
    from deckanvil.scryfall import CardDB
    from deckanvil.viewer.recorder import record_games

    forge_dir = Path(FORGE_DIR)
    user_dir = Path(os.environ.get("DECKANVIL_FORGE_USER_DIR") or forge_dir.parent / "forge-user")
    cache = Path(os.environ.get("DECKANVIL_CACHE_DIR", "data/cache"))
    mine, opp = decks or SMOKE_DECKS
    return record_games(ForgeEnv(forge_dir, user_dir), mine, opp, db=CardDB(cache / "cards.json"),
                        out_dir=tmp_path / name, timeout=300, cache_dir=cache, **{"seed": 20261211, **kw})


def test_same_seed_same_game_alone_or_in_batch(tmp_path: Path):
    """A3：同一個種子的第 N 局，單獨跑和放在整批裡跑都打得一模一樣（雙方 Forge AI）。"""
    _record(tmp_path, "batch", games=3)
    _record(tmp_path, "alone", games=1, first_game=2)
    batch, alone = _replay(tmp_path / "batch", 2), _replay(tmp_path / "alone", 2)
    # 只有結束時的「Match Duration 0m : 01s」是實際耗時，每次都不同
    events = lambda r: [(s["kind"], re.sub(r"Match Duration .*", "Match Duration", s["text"]))  # noqa: E731
                        for s in r["steps"]]
    assert events(batch) == events(alone) and len(batch["steps"]) > 50
    assert [s["state"] for s in batch["steps"]] == [s["state"] for s in alone["steps"]]
    assert {k: batch["result"][k] for k in ("winner", "turns")} == {k: alone["result"][k] for k in ("winner", "turns")}


# 兩張 Flashback 都在墳場、其中一張可以打時，Forge 2.0.16 的 AI 會無窮遞迴
FLASHBACK = """Deck
4 Flashback
4 Abrade
4 Sear
4 Howlsquad Heavy
4 Burnout Bashtronaut
4 Stock Up
4 Steam Vents
4 Stormcarved Coast
4 Riverpyre Verge
24 Mountain
"""
# Howlsquad Heavy 讓好幾隻鬼怪同時必須攻擊，AI 用好幾條執行緒決定攻擊順序
GOBLINS = """Deck
1 Bitter Triumph
4 Boggart Cursecrafter
4 Boggart Mischief
4 Bolg's Company
4 Burnout Bashtronaut
3 Champion of the Weird
2 Dark Fortress
4 Eclipsed Realms
1 Grub, Storied Matriarch
4 Grub's Command
4 Howlsquad Heavy
6 Mountain
4 Mudbutton Cursetosser
2 Requiting Hex
4 Secluded Courtyard
7 Swamp
2 The Great Goblin
"""


@pytest.mark.parametrize("text, mirror, game, seed, trigger", [
    (FLASHBACK, True, 4, 20261211, "StackOverflowError: AI 遞迴超過"),
    (GOBLINS, False, 2, 20261212, None),
], ids=["recursion", "attackers"])
def test_same_seed_same_game_despite_forge_ai_bugs(tmp_path: Path, text, mirror, game, seed, trigger):
    """A3：這兩局在 2026-12-12 修正之前，每次重打都可能不一樣（見 docs/training-interface.md A3）。"""
    deck = tmp_path / "deck.txt"
    deck.write_text(text, encoding="utf-8")
    opponent = deck if mirror else Path(__file__).resolve().parents[1] / "decks" / "example-azorius-control.txt"
    runs = []
    for n in range(3):
        run = _record(tmp_path, f"run{n}", decks=(deck, opponent), games=1, only=[game], seed=seed)
        # 只有結束時的「Match Duration 0m : 01s」是實際耗時，每次都不同
        runs.append([(s["kind"], re.sub(r"Match Duration .*", "", s["text"]), s["state"])
                     for s in _replay(run.out_dir, game)["steps"]])
    if trigger:
        log = (tmp_path / "run0" / "recorder.log").read_text(encoding="utf-8")
        assert trigger in log, "這一局沒有碰到 AI 的無窮遞迴，測不到東西（Forge 修好了？）"
    assert len(runs[0]) > 50 and runs[0] == runs[1] == runs[2]


def test_same_seed_same_opening_with_llm_seat(tmp_path: Path):
    """A3：有 LLM 駕駛時，至少起手和牌庫順序一樣（洗牌發生在任何決策之前）。用 forge 後端，不呼叫 LLM。"""
    from deckanvil.pilot.backends import ForgeBackend

    _record(tmp_path, "batch", games=2, agents={0: ForgeBackend()})
    _record(tmp_path, "alone", games=1, first_game=1, agents={0: ForgeBackend()})
    hands = lambda r: [[c["name"] for c in p["zones"]["hand"]] for p in r["steps"][0]["state"]["players"]]  # noqa: E731
    batch, alone = _replay(tmp_path / "batch", 1), _replay(tmp_path / "alone", 1)
    assert hands(batch) == hands(alone) and all(hands(batch))


def test_forge_level_searches_only_on_its_own_seat(tmp_path: Path):
    """選了難度的座位出手前先試算，打法跟原本的 Forge AI 不一樣；試算不會去問 LLM 座位。用 forge 後端，不呼叫 LLM。"""
    import json

    from deckanvil.pilot.backends import ForgeBackend
    from deckanvil.viewer.forgeai import ForgeAi

    texts = lambda run: [[s["text"] for s in _replay(run.out_dir, g)["steps"]] for g in range(2)]  # noqa: E731
    plain = _record(tmp_path, "plain", games=2)
    level = _record(tmp_path, "level", games=2, forge_ai={0: ForgeAi("Hardest")})
    assert len(level.games) == 2 and texts(plain) != texts(level)
    llm = _record(tmp_path, "llm", games=2, agents={0: ForgeBackend()}, forge_ai={1: ForgeAi("Hardest")})
    asked = [json.loads(x) for x in (llm.out_dir / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(llm.games) == 2 and asked
    for a, b in zip(asked, asked[1:]):  # 試算用的複本裡沒有 log：問到那裡去的話，log_index 會往回跳
        assert a["game"] != b["game"] or a["log_index"] <= b["log_index"]


def test_every_level_and_style_plays_on_real_forge(tmp_path: Path):
    """每個會試算的難度都打得完；只選風格時打法不一樣，而且同一個種子可以重現。"""
    from deckanvil.viewer.forgeai import ForgeAi

    texts = lambda run: [re.sub(r"Match Duration .*", "", s["text"]) for s in _replay(run.out_dir, 0)["steps"]]  # noqa: E731
    for level in ("Normal", "Hard"):
        assert len(_record(tmp_path, level, games=1, forge_ai={0: ForgeAi(level, "Reckless"), 1: ForgeAi(level)}).games) == 1
    plain, *reckless = [_record(tmp_path, name, games=1, forge_ai=ai) for name, ai in (
        ("plain", None), ("a", {0: ForgeAi(style="Reckless")}), ("b", {0: ForgeAi(style="Reckless")}))]
    assert texts(reckless[0]) == texts(reckless[1]) != texts(plain)


def test_tournament_match_searches_only_when_asked(tmp_path: Path):
    """店家賽選了難度：同一場比賽打法不一樣，換備牌、三戰兩勝照常；LLM 座位照樣每一局都經過 bridge。"""
    import json
    import queue
    import time

    from deckanvil.forge import prepare_card_loading
    from deckanvil.forgecheck import SMOKE_DECKS
    from deckanvil.pilot.backends import ForgeBackend
    from deckanvil.pilot.bridge import PilotBridge
    from deckanvil.scryfall import CardDB
    from deckanvil.viewer.forgeai import PLAIN, ForgeAi, dir_args
    from deckanvil.viewer.tourneyrun import ForgePool, MatchJob, prepare

    forge_dir = Path(FORGE_DIR)
    user_dir = Path(os.environ.get("DECKANVIL_FORGE_USER_DIR") or forge_dir.parent / "forge-user")
    cache = Path(os.environ.get("DECKANVIL_CACHE_DIR", "data/cache"))
    env = ForgeEnv(forge_dir, user_dir)
    ready = prepare(env, list(SMOKE_DECKS), CardDB(cache / "cards.json"), cache)
    dck = tuple(d for _, d in ready.decks)
    prepare_card_loading(env, list(dck))

    def open_bridge(job):
        bridge = PilotBridge({0: ForgeBackend()}, job.out_dir)
        bridge.start()
        return bridge

    llm = {"id": "x", "name": "x", "backend": "forge", "model": None}
    hardest = ForgeAi("Hardest")
    jobs = [MatchJob(0, name, name, dck, tmp_path / name, 5, 3, -1, True, ai, pilots)
            for name, pilots, ai in (("plain", (None, None), (PLAIN, PLAIN)), ("search", (None, None), (hardest, hardest)),
                                     ("llm", (llm, None), (PLAIN, hardest)))]
    for job in jobs:
        (job.out_dir / "games").mkdir(parents=True)
    inbox, games = queue.Queue(), {j.folder: [] for j in jobs}
    pool = ForgePool(env, ready.classes, 1, inbox, 120, open_bridge=open_bridge, ai_args=dir_args(env, cache))
    try:
        for k, job in enumerate(jobs):
            pool.submit(job, (k,))
        left, deadline = len(jobs), time.monotonic() + 900
        while left:
            kind, job, data = inbox.get(timeout=max(1, deadline - time.monotonic()))
            assert kind not in ("fatal", "retry"), data
            if kind == "game":
                games[job.folder].append(data)
            elif kind == "match":
                assert not data.get("error"), data
                job.handled.set()
                left -= 1
    finally:
        pool.close()
    assert all(len(g) in (2, 3) for g in games.values()), games
    texts = {name: [[s["text"] for s in _replay(tmp_path / name, g["index"])["steps"]] for g in played]
             for name, played in games.items()}
    assert texts["plain"] != texts["search"]
    asked = [json.loads(x) for x in (tmp_path / "llm" / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {x["game"] for x in asked} == {g["index"] for g in games["llm"]}
    for a, b in zip(asked, asked[1:]):  # 試算沒有去問 LLM 座位（見上一個測試）
        assert a["game"] != b["game"] or a["log_index"] <= b["log_index"]


MODAL_DECK = """Deck
4 Cryptic Command
4 Izzet Charm
4 Mystic Confluence
4 Abrade
4 Collective Brutality
4 Season of the Burrow
4 Fireball
4 Forked Bolt
4 Repeal
4 Walking Ballista
4 Steam Vents
4 Godless Shrine
4 Watery Grave
4 Sacred Foundry
4 Hallowed Fountain
"""


def test_modes_x_and_targets_are_played_as_chosen(tmp_path: Path):
    """模式、X、目標、分配的點數由駕駛選，Forge 照著打，不會否決：隨機選清單上的選項打 2 局。"""
    import json
    import random

    from deckanvil.pilot.backends import Backend, Decision
    from deckanvil.pilot.settings import stop_points

    rng = random.Random(3)

    def targets(slots: list[dict], x: int | None) -> list[list[str]] | None:
        out = []
        for t in slots:
            refs = [str(c["ref"]) for c in t["candidates"] if "x" not in c or x in c["x"]]
            if len(refs) < t["min"]:
                return None  # 這個 X 沒有足夠的目標
            picked = rng.sample(refs, max(t["min"], min(1, t["max"], len(refs))))
            if t.get("divide") and picked:
                total = x if t.get("depends_on_x") else t["divide"]
                if total < len(picked):
                    return None
                picked += [picked[0]] * (total - len(picked))
            out.append(picked)
        return out

    def answer(a: dict) -> dict | None:
        x = rng.choice(a["x"]) if a.get("x") else None
        ans = {"action": a["id"]} | ({} if x is None else {"x": x})
        if not a.get("modes"):
            ans["targets"] = targets(a.get("targets", []), x)
            return ans if ans["targets"] is not None else None
        m = a["modes"]
        options = m["options"]
        if options[0].get("pawprints"):
            picked = [options[0]]
        else:
            picked = rng.choices(options, k=m["max"]) if m.get("repeat") else rng.sample(options, max(m["min"], 1))
        groups = [targets(o.get("targets", []), x) for o in picked]
        if None in groups:
            return None
        return ans | {"modes": [o["mode"] for o in picked], "targets": [g for mode in groups for g in mode]}

    class Picker(Backend):
        name = "picker"
        recent: list[str] = []

        def decide(self, req: dict) -> Decision:
            if req["kind"] != "priority":
                return Decision({"delegate": True})
            self.recent += req["recent"]
            acts = [a for a in req["actions"] if a["id"] != "pass"]
            hard = [a for a in acts if a.get("modes") or a.get("x") or a["kind"] == "land"]
            got = answer(rng.choice(hard or acts)) if acts and not req.get("error") else None
            return Decision(got or {"action": "pass"})

    deck = tmp_path / "modal.txt"
    deck.write_text(MODAL_DECK, encoding="utf-8")
    picker = Picker()
    picker.stops = stop_points("standard")
    _record(tmp_path, "modal", decks=(deck, deck), games=2, agents={0: picker})
    rows = [json.loads(x) for x in (tmp_path / "modal" / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    chosen = [r for r in rows if r["kind"] == "priority" and (r["answer"].get("modes") or r["answer"].get("x") is not None)]
    refused = [r for r in chosen if r["status"] != "ok"]
    assert len(chosen) >= 8, "這副牌沒有抽到夠多要選的牌，測不到東西"
    # 隨機選有時會付不起（多選一個模式要加付、目標越多越貴），其他的都要照著打出來
    assert len(refused) <= len(chosen) // 4 and all("付不起" in (r.get("engine_error") or "") for r in refused), refused
    assert not [x for x in picker.recent if "沒有成功執行" in x]

    steps = _replay(tmp_path / "modal", chosen[0]["game"])["steps"]
    seen = " ".join(s["text"] for g in {r["game"] for r in chosen} for s in _replay(tmp_path / "modal", g)["steps"]
                    if s["kind"] in ("STACK_ADD", "STACK_RESOLVE"))
    assert steps and all(r["choice"].split("（")[0] in seen for r in chosen if r["status"] == "ok")


def test_branch_replays_redeals_and_is_repeatable(tmp_path: Path):
    """C1：照紀錄重打跟原局一樣；同一打法當兩個候選，每次發牌的結果都相同；換平行數也一樣；每次發的牌不同。"""
    from deckanvil.branch import parse_job, read_playouts, run_branch
    from deckanvil.pilot import records
    from deckanvil.pilot.backends import Backend, Decision
    from deckanvil.scryfall import CardDB

    class First(Backend):
        """每題選第一個能打而且不用選目標的動作，其他交給 Forge AI。"""
        name = "first"

        def decide(self, req: dict) -> Decision:
            acts = [a for a in req.get("actions", []) if a["id"] != "pass" and not (a.get("targets") or a.get("modes")
                                                                                    or a.get("x"))]
            return Decision({"action": acts[0]["id"]} if acts and not req.get("error") else {"delegate": True})

    _record(tmp_path, "source", games=2, agents={0: First()})
    questions = []
    for g in range(2):
        ds = [d for d in records.read_game(records.record_path(tmp_path / "source", g))["decisions"]
              if d["obs"]["kind"] == "priority" and d["status"] == "ok" and d["attempt"] == 1
              and not d["obs"]["state"]["stack"] and "action" in d["answer"]]
        assert ds, "這一局沒有可以用的題目，測不到東西"
        for d in {x["id"]: x for x in (ds[0], ds[len(ds) // 2])}.values():
            questions.append({"run": "source", "game": g, "seat": 0, "id": d["id"], "candidates": [
                "recorded", {"name": "same", "action": d["answer"]["action"]}, {"name": "wait", "action": "pass"}]})
    forge_dir = Path(FORGE_DIR)
    user_dir = Path(os.environ.get("DECKANVIL_FORGE_USER_DIR") or forge_dir.parent / "forge-user")
    cache = Path(os.environ.get("DECKANVIL_CACHE_DIR", "data/cache"))
    got = {}
    for p in (1, 2):
        job = parse_job({"schema": "deckanvil-branch-job/1", "seed": 3, "deals": 3, "parallel": p, "out": f"p{p}",
                         "questions": questions}, tmp_path)
        state = run_branch(job, ForgeEnv(forge_dir, user_dir), db=CardDB(cache / "cards.json"), cache_dir=cache)
        assert all(q["status"] == "ok" for q in state["questions"]), state["questions"]
        assert all(g["same_result"] for g in state["games"].values()), state["games"]
        got[p] = [{k: v for k, v in r.items() if k not in ("ms", "replay_ms")} for r in read_playouts(job.out)]
    assert got[1] == got[2] and all(r["status"] == "ok" for r in got[1])
    by = {(r["question"], r["candidate"], r["deal"]): {k: v for k, v in r.items() if k != "candidate"} for r in got[1]}
    assert all(r == by[q, "same", k] for (q, c, k), r in by.items() if c == "recorded")
    assert len({r["deal_id"] for r in got[1]}) == 3 * len(questions)  # 同一題的候選共用，其他的都不同


TAPPING_DECK = """Deck
4 Waterbender Ascension
4 Siege Wurm
4 Conclave Tribunal
4 Stoke the Flames
4 Memnite
4 Ornithopter
4 Savannah Lions
4 Elite Vanguard
4 Wall of Omens
4 Raging Goblin
7 Island
7 Plains
3 Mountain
3 Forest
"""


def test_creatures_can_always_be_tapped_to_pay(tmp_path: Path):
    """召集、水馭：能橫置生物來付的動作，列得出來就一定付得起，不看 Forge AI 想不想留生物阻擋（它每次想的還不一樣）。"""
    import json

    from deckanvil.pilot.backends import Backend, Decision
    from deckanvil.pilot.settings import stop_points

    cards = ("Waterbender Ascension", "Siege Wurm", "Conclave Tribunal", "Stoke the Flames")

    class Tapper(Backend):
        name = "tapper"
        recent: list[str] = []

        def decide(self, req: dict) -> Decision:
            if req["kind"] != "priority":
                return Decision({"delegate": True})
            self.recent += req["recent"]
            # 水馭一半的回合在攻擊前用、一半留到攻擊之後：Forge AI 攻擊前不肯橫置生物，之後會扣下想留著阻擋的
            state = req["state"]
            after = state["turn"] % 4 < 2 or state["phase"].startswith("COMBAT") or state["active"] != "you"
            for a in req["actions"]:
                if (a.get("kind") != "ability" or after) and a.get("name") in cards and a["from"] in ("Battlefield", "Hand") and not req.get("error"):
                    return Decision({"action": a["id"], "targets": [[str(t["candidates"][0]["ref"])]
                                                                    for t in a.get("targets", [])]})
            return Decision({"action": "pass"} if req["state"]["active"] != "you" else {"delegate": True})

    deck = tmp_path / "tapping.txt"
    deck.write_text(TAPPING_DECK, encoding="utf-8")
    tapper = Tapper()
    tapper.stops = stop_points("full")
    _record(tmp_path, "tapping", decks=(deck, deck), games=10, agents={0: tapper})
    rows = [json.loads(x) for x in (tmp_path / "tapping" / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    chosen = [r for r in rows if r["kind"] == "priority" and any(c in (r.get("choice") or "") for c in cards)]
    assert len(chosen) >= 20, "這副牌沒有用到夠多次，測不到東西"
    assert not [r for r in chosen if r["status"] != "ok"]
    assert not [x for x in tapper.recent if "沒有成功執行" in x]
    waterbend = {r["phase"] for r in chosen if "Waterbend" in r["choice"]}
    assert "MAIN1" in waterbend and any(p.startswith("COMBAT") for p in waterbend), waterbend
