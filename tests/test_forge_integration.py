"""接真的 Forge 跑 forge-check 的整套檢查（每個 Forge 行程要啟動 10 秒以上，全部約一兩分鐘）。

平常 uv run pytest 會跳過；換了 Forge 版本、改了錄製器或 LLM 駕駛之後，指定 Forge 位置再跑：

    $env:DECKANVIL_FORGE_DIR = "D:\\code\\mtg-test\\forge"; uv run pytest tests/test_forge_integration.py -s

forge-user 預設是 Forge 資料夾旁邊的 forge-user/（可以用 DECKANVIL_FORGE_USER_DIR 指定）。
分成好幾份同時跑時，每一份要用自己的 Forge 複本（約 400 MB）和自己的 forge-user：牌組照檔名寫進 forge-user，共用會互相蓋掉；
forge-user 的位置寫在 Forge 資料夾的 forge.profile.properties，只換 DECKANVIL_FORGE_USER_DIR 的話幾份會搶著改同一個檔。
卡牌索引、錄製器編譯檔、Scryfall 快取用 data/cache/（DECKANVIL_CACHE_DIR 可以換）。
失敗時報告寫在 data/forge-check/，跟 deckanvil forge-check 一樣。
"""

import json
import os
import re
import threading
import time
from pathlib import Path

import pytest

from deckanvil.forge import ForgeEnv
from deckanvil.forgecheck import run_checks
from deckanvil.viewer.play import PlayError, PlaySession
from featuremark import feature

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


def _autopay(agent) -> None:
    """測試駕駛的 priority 答案沒寫 pay 時，用 deckanvil.pilot.manapay 補上（真的駕駛要自己寫）。"""
    decide = agent.decide
    if getattr(decide, "autopay", False):
        return

    def wrapped(req):
        from deckanvil.pilot.manapay import with_pay
        d = decide(req)
        if isinstance(getattr(d, "answer", None), dict):
            d.answer = with_pay(req, d.answer)
        return d
    wrapped.autopay = True
    agent.decide = wrapped


def _record(tmp_path: Path, name: str, decks: tuple[Path, Path] | None = None, **kw):
    from deckanvil.forgecheck import SMOKE_DECKS
    from deckanvil.scryfall import CardDB
    from deckanvil.viewer.recorder import record_games

    forge_dir = Path(FORGE_DIR)
    user_dir = Path(os.environ.get("DECKANVIL_FORGE_USER_DIR") or forge_dir.parent / "forge-user")
    cache = Path(os.environ.get("DECKANVIL_CACHE_DIR", "data/cache"))
    mine, opp = decks or SMOKE_DECKS
    for agent in (kw.get("agents") or {}).values():
        _autopay(agent)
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
                "recorded", {"name": "same", **{k: d["answer"][k] for k in ("action", "pay") if k in d["answer"]}},
                {"name": "wait", "action": "pass"}]})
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


@pytest.fixture
def forge_card_names(monkeypatch):
    # 牌名都是 Forge 的正面名稱，不需要連 Scryfall。
    from deckanvil.scryfall import CardDB, norm

    def local_names(db, names):
        for name in names:
            db.cards[norm(name)] = {"name": name}

    monkeypatch.setattr(CardDB, "ensure", local_names)


@pytest.mark.parametrize("opponent", ["Plains", "Ornithopter"])
def test_last_loyalty_and_distinct_cards(tmp_path, forge_card_names, opponent):
    """Gideon 進場就能用完 4 點忠誠度，不能因對面空場或 AI 擲硬幣而藏掉。"""
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points

    walker = "Gideon, Ally of Zendikar"
    mine, opp = tmp_path / "loyalty.txt", tmp_path / "other.txt"
    mine.write_text(f"Deck\n40 Plains\n20 {walker}\n")
    opp.write_text(f"Deck\n60 {opponent}\n")

    class Picker(PassBackend):
        cast = False
        activated = False
        lands = 0
        checked = 0
        saw_creature = False
        activation = None

        def decide(self, req):
            if req["kind"] == "priority":
                actions = req["actions"]
                lands = [a for a in actions if a.get("kind") == "land"]
                self.lands = max(self.lands, len({a["card"] for a in lands}))
                abilities = [a for a in actions if a.get("kind") == "ability" and a["name"] == walker]
                if abilities and not self.activated:
                    self.checked += 1
                    self.saw_creature = any(c["name"] == "Ornithopter" for c in req["state"]["battlefield"]["opponent"])
                    ult = next((a for a in abilities if "emblem" in a["text"].lower()), None)
                    if ult:
                        self.activated = True
                        self.activation = req["id"]
                        return Decision({"action": ult["id"]})
                if not self.cast:
                    if lands:
                        return Decision({"action": lands[0]["id"]})
                    spell = next((a for a in actions if a.get("name") == walker and a["kind"] == "spell"), None)
                    if spell:
                        self.cast = True
                        return Decision({"action": spell["id"]})
            return super().decide(req)

    picker = Picker()
    picker.stops = stop_points("standard")
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents={0: picker})
    assert picker.cast and picker.checked == 1 and picker.activated, (picker.cast, picker.checked, picker.activated)
    assert picker.lands > 1
    assert picker.saw_creature == (opponent == "Ornithopter")
    assert_played(tmp_path, picker.activation)


def assert_played(tmp_path, decision_id):
    import json

    rows = [json.loads(x) for x in (tmp_path / "game/decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    activation = [r for r in rows if r["id"] == decision_id]
    assert len(activation) == 1 and activation[0]["status"] == "ok" and not activation[0].get("engine_error")


@pytest.mark.parametrize("card, source, base, total, options", [
    ("Goblin Bushwhacker", "Mountain", 1, 2, {"", "Kicker1"}),
    ("Degavolver", "City of Brass", 2, 5, {"", "Kicker1", "Kicker2", "Kicker1、Kicker2"}),
])
def test_optional_kicker_is_a_separate_action(tmp_path, forge_card_names, card, source, base, total, options):
    """只夠原費用時只能正常施放，費用充足時每種增幅組合都能選。"""
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points

    mine, opp = tmp_path / "kicker.txt", tmp_path / "other.txt"
    mine.write_text(f"Deck\n40 {source}\n20 {card}\n")
    opp.write_text("Deck\n60 Plains\n")

    class Picker(PassBackend):
        def __init__(self):
            self.costs = {}
            self.kicked = None
            self.power = None

        def decide(self, req):
            if req["kind"] != "priority":
                return super().decide(req)
            actions = req["actions"]
            board = req["state"]["battlefield"]["you"]
            mana = sum(c["name"] == source for c in board)
            for c in board:
                if c["name"] == card:
                    self.power = c["power"]
            spells = [a for a in actions if a.get("name") == card and a["kind"] == "spell"]
            if spells and mana in (base, total) and mana not in self.costs:
                variants = [a for a in spells if a["card"] == spells[0]["card"]]
                self.costs[mana] = {a["text"].partition("選付：")[2].rstrip("）"): a["cost"] for a in variants}
                if mana == total:
                    both = max(variants, key=lambda a: a["text"].count("Kicker"))
                    self.kicked = req["id"]
                    return Decision({"action": both["id"]})
            land = next((a for a in actions if a.get("kind") == "land"), None)
            if land and mana < total:
                return Decision({"action": land["id"]})
            return super().decide(req)

    picker = Picker()
    picker.stops = stop_points("standard")
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents={0: picker})
    assert set(picker.costs[base]) == {""}
    assert set(picker.costs[total]) == options
    assert len(set(picker.costs[total].values())) == len(options)
    assert_played(tmp_path, picker.kicked)
    if card == "Degavolver":
        assert picker.power == 4  # 1/1，兩種增幅分別加兩顆、一顆指示物


@pytest.mark.parametrize("mode", ["explicit", "refused"])
def test_pay_keeps_blue_for_next_spell(tmp_path, forge_card_names, mode):
    """駕駛用 pay 指定山脈付 Bonesplitter，Island 留著，同一回合再用 Island 付 Merfolk of the Pearl Trident。
    refused：第一次寫 Island 產紅色，要被退回重問。"""
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points

    mine, opp = tmp_path / "mana.txt", tmp_path / "other.txt"
    mine.write_text("Deck\n15 Island\n15 Mountain\n15 Bonesplitter\n15 Merfolk of the Pearl Trident\n")
    opp.write_text("Deck\n60 Plains\n")

    class Picker(PassBackend):
        stage = 0
        retry = None
        after = None
        second = None

        def decide(self, req):
            if req["kind"] != "priority" or self.stage == 2:
                return super().decide(req)
            actions = req["actions"]
            sources = {s["name"]: s for s in req["mana_sources"] if not s["tapped"]}
            spells = {a["name"]: a for a in actions if a.get("kind") == "spell"}
            if self.stage == 1:
                if "Merfolk of the Pearl Trident" in spells and "Island" in sources:
                    self.after = req["mana_sources"]
                    self.second = req["id"]
                    self.stage = 2
                    return Decision({"action": spells["Merfolk of the Pearl Trident"]["id"],
                                     "pay": [f"{sources['Island']['id']}:U"]})
                return super().decide(req)
            for a in actions:
                if a.get("kind") == "land" and a["name"] not in sources:
                    return Decision({"action": a["id"]})
            if len(sources) == 2 and len(spells) == 2:
                artifact = spells["Bonesplitter"]["id"]
                if mode == "refused" and not req.get("error"):
                    return Decision({"action": artifact, "pay": [f"{sources['Island']['id']}:R"]})
                self.retry = req.get("error")
                self.stage = 1
                return Decision({"action": artifact, "pay": [f"{sources['Mountain']['id']}:R"]})
            return super().decide(req)

    picker = Picker()
    picker.stops = stop_points("standard")
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents={0: picker})
    assert picker.stage == 2, (picker.stage, picker.retry)
    assert [s["name"] for s in picker.after if s["tapped"]] == ["Mountain"], picker.after
    if mode == "refused":
        assert "不能產生 R" in picker.retry
    assert_played(tmp_path, picker.second)


@pytest.mark.parametrize("deck,expected", [
    ("20 Island\n20 Evolving Wilds\n20 Preordain", {"search", "scry", "discard"}),
    ("40 Mountain\n20 Thrill of Possibility", {"discard"}),
    ("20 Swamp\n20 Memnite\n20 Smallpox", {"discard", "sacrifice"}),
    ("20 Plains\n20 Soul's Attendant\n20 Memnite", {"trigger"}),
    ("20 Plains\n20 Soul's Attendant\n20 Ornithopter", {"trigger"}),
    ("20 Swamp\n20 Putrid Imp\n20 Carrion Feeder", {"discard", "sacrifice"}),
])
def test_agent_effect_choices(tmp_path, forge_card_names, deck, expected):
    from deckanvil.pilot import records
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points

    mine, opp = tmp_path / "effects.txt", tmp_path / "other.txt"
    mine.write_text("Deck\n" + deck + "\n")
    opp.write_text("Deck\n60 Plains\n")

    class Picker(PassBackend):
        def __init__(self):
            self.seen = {}
            self.played = set()

        def decide(self, req):
            kind = req["kind"]
            if kind in ("search", "discard", "sacrifice", "scry", "trigger"):
                self.seen.setdefault(kind, req)
                if kind == "trigger":
                    return Decision({"accept": "Ornithopter" in deck})
                options = req["candidates"]
                ids = [o["id"] for o in options]
                if kind == "scry":
                    if req["attempt"] == 1:
                        return Decision({"cards": ids, "bottom": ids[:1]})  # 同一張不能放兩處
                    return Decision({"cards": ids[1:], "bottom": ids[:1]})
                if kind == "sacrifice":
                    ids.sort(key=lambda i: next(c["name"] for c in options if c["id"] == i) != "Putrid Imp")
                return Decision({"cards": ids[:req["max"]]})
            if kind != "priority" or expected <= self.seen.keys():
                return super().decide(req)
            actions = req["actions"]
            names = [c["name"] for c in req["state"]["battlefield"]["you"]]
            board = set(names)
            if "Thrill of Possibility" in deck:
                for a in actions:
                    if a.get("name") == "Thrill of Possibility" or (a.get("kind") == "land" and len(names) < 2):
                        return Decision({"action": a["id"]})
                return super().decide(req)
            if "Smallpox" in deck:
                for name in ("Swamp", "Memnite", "Smallpox"):
                    if names.count(name) >= 2 or (name == "Smallpox" and names.count("Memnite") < 2):
                        continue
                    for action in actions:
                        if action.get("name") == name:
                            return Decision({"action": action["id"]})
                return super().decide(req)
            for name in ("Evolving Wilds", "Island", "Swamp", "Plains", "Soul's Attendant", "Memnite", "Ornithopter",
                         "Preordain", "Carrion Feeder", "Putrid Imp"):
                for a in actions:
                    if a.get("name") != name or (name, a["kind"]) in self.played:
                        continue
                    if name in ("Memnite", "Ornithopter") and "Soul's Attendant" not in board:
                        continue
                    if name in ("Putrid Imp", "Carrion Feeder") and a["kind"] == "ability":
                        if not {"Putrid Imp", "Carrion Feeder"} <= board:
                            continue
                        if name == "Carrion Feeder" and ("Putrid Imp", "ability") not in self.played:
                            continue
                    self.played.add((name, a["kind"]))
                    return Decision({"action": a["id"]})
            return super().decide(req)

    picker = Picker()
    picker.stops = stop_points("standard")
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents={0: picker})
    assert expected <= picker.seen.keys(), (picker.played, list(picker.seen))
    rows = records.read_game(tmp_path / "game/games/game-000.pilot.jsonl.gz")["decisions"]
    for kind in expected:
        attempts = [r for r in rows if r["id"] == picker.seen[kind]["id"]]
        if kind == "scry":
            assert [r["status"] for r in attempts] == ["retry", "ok"]
        row = attempts[-1]
        assert row["status"] == "ok" and not row.get("engine_error")
        after = rows[rows.index(row) + 1]["obs"]["state"]
        if kind == "trigger":
            assert row["obs"]["prompt"] and after["you"]["life"] == (21 if "Ornithopter" in deck else 20)
            continue
        chosen = set(row["answer"]["cards"])
        assert chosen
        if kind == "search":
            assert chosen <= {c["id"] for c in after["battlefield"]["you"]}
        elif kind == "scry":
            assert chosen <= {c["id"] for c in after["you"]["hand"]}
        else:
            if "Smallpox" in deck:
                assert row["obs"]["source"] == "Smallpox"
            if "Putrid Imp" in deck or "Thrill of Possibility" in deck:
                assert "支付費用" in row["obs"]["prompt"]
            assert chosen <= {c["id"] for c in after["you"]["graveyard"]}


@pytest.mark.parametrize("card,kind,mode", [
    ("Sparkmage Apprentice", "trigger_choices", None),
    ("Aether Channeler", "trigger_choices", 1),
    ("Aether Channeler", "trigger_choices", 0),
    ("Curate", "surveil", None),
    ("Impulse", "effect", None),
    ("Fortune's Favor", "effect_options", None),
])
def test_resolution_control(tmp_path, forge_card_names, card, kind, mode):
    from deckanvil.pilot import records
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points

    land = "Mountain" if card == "Sparkmage Apprentice" else "Island"
    mine, opp = tmp_path / "resolve.txt", tmp_path / "other.txt"
    mine.write_text(f"Deck\n30 {land}\n15 Memnite\n15 {card}\n")
    opp.write_text("Deck\n60 Plains\n")

    class Picker(PassBackend):
        cast = False
        memnite = None

        def decide(self, req):
            if req["kind"] == "priority" and not self.cast:
                for a in req["actions"]:
                    if a.get("name") == "Memnite" and self.memnite is None:
                        self.memnite = a["card"]
                        return Decision({"action": a["id"]})
                    if a.get("kind") == "land":
                        return Decision({"action": a["id"]})
                    if a.get("name") == card and (card != "Aether Channeler" or self.memnite is not None):
                        self.cast = True
                        if kind == "effect_options":
                            return Decision({"action": a["id"], "targets": [["p1"]]})
                        return Decision({"action": a["id"]})
            if req["kind"] == "effect_options":
                return Decision({"modes": [99 if req["attempt"] == 1 else 1]})
            if req["kind"] == kind and req["attempt"] == 1:
                if kind == "trigger_choices":
                    return Decision({"targets": [["p999"]]} if card == "Sparkmage Apprentice" else {"modes": [99]})
                if kind == "surveil":
                    first = req["candidates"][0]["id"]
                    return Decision({"cards": [first], "graveyard": [first]})
                return Decision({"cards": [99999]})
            if req["kind"] == "trigger_choices":
                if card == "Sparkmage Apprentice":
                    return Decision({"targets": [["p0"]]})
                return Decision({"modes": [mode], "targets": [[str(self.memnite)]] if mode else []})
            if req["kind"] in ("effect", "surveil", "order"):
                ids = [c["id"] for c in req["candidates"]]
                if req["kind"] == "surveil":
                    return Decision({"cards": ids[1:], "graveyard": ids[:1]})
                if req["kind"] == "order":
                    return Decision({"cards": ids[::-1]})
                return Decision({"cards": ids[-1:]})
            return super().decide(req)

    picker = Picker()
    picker.stops = stop_points("standard")
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents={0: picker})
    rows = records.read_game(tmp_path / "game/games/game-000.pilot.jsonl.gz")["decisions"]
    # 開局問誰先手也是 effect_options，這裡只看 Fortune's Favor 的分牌堆
    choices = [r for r in rows if r["obs"]["kind"] == kind
               and (kind != "effect_options" or r["obs"].get("prompt") == "選一堆牌")]
    assert [r["status"] for r in choices] == ["retry", "ok"], (
        picker.cast, picker.memnite, len(rows), choices[:2], [r["answer"] for r in rows[:6]])
    if kind == "trigger_choices":
        assert choices[-1]["obs"]["prompt"]
    answer = choices[-1]["answer"]
    state = next(r["obs"]["state"] for r in rows[rows.index(choices[-1]) + 1:]
                 if r["obs"]["kind"] == "priority" and not r["obs"]["state"]["stack"])
    after = state["you"]
    hand = {c["id"] for c in after["hand"]}
    if card == "Sparkmage Apprentice":
        assert after["life"] == 19
    elif card == "Aether Channeler":
        if mode == 1:
            assert picker.memnite in hand
        else:
            board = state["battlefield"]["you"]
            assert any(c["name"] == "Bird Token" and c["token"] for c in board)
            assert any(c["id"] == picker.memnite for c in board)
    elif kind == "effect_options":
        hidden, visible = choices[-1]["obs"]["modes"]["options"]
        assert re.fullmatch(r"牌面朝下，共 [0-4] 張", hidden["text"])
        ids = {int(i) for i in re.findall(r"\[(\d+)\]", visible["text"])}
        assert ids and ids <= hand
    else:
        assert set(answer["cards"]) <= hand
        if kind == "effect":
            order = next(r for r in rows if r["obs"]["kind"] == "order")
            assert order["status"] == "ok"
            assert order["answer"]["cards"] == [c["id"] for c in reversed(order["obs"]["candidates"])]
        if kind == "surveil":
            assert set(answer["graveyard"]) <= {c["id"] for c in after["graveyard"]}


@pytest.mark.parametrize("creature,blocker,invalid,valid", [
    ("Soul Warden", None, [0, 0], [1, 0]),
    ("Colossal Dreadmaw", "Memnite", [0, 0, 6], [4, 1, 1]),
    ("Memnite", "Palace Guard", [-1, 2], [0, 1]),
    ("Craw Wurm", "Memnite", [0, 7], [0, 6]),
    ("Thornweald Archer", "Ornithopter", [1, 0], [1, 1]),
])
def test_stack_and_damage(tmp_path, forge_card_names, creature, blocker, invalid, valid):
    from deckanvil.pilot import records
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points

    ordering = blocker is None
    defending = blocker == "Palace Guard"
    kind = "trigger_order" if ordering else "combat_damage"
    mine, opp = tmp_path / f"attack-{creature}.txt", tmp_path / f"defend-{blocker}.txt"
    if defending:
        mine.write_text("Deck\n60 Memnite\n")
        opp.write_text("Deck\n40 Plains\n20 Palace Guard\n")
    else:
        mine.write_text("Deck\n30 Plains\n20 Soul Warden\n10 Healing Salve\n" if ordering else
                        f"Deck\n40 Forest\n20 {creature}\n")
        opp.write_text("Deck\n60 Plains\n" if ordering else f"Deck\n60 {blocker}\n")

    class Picker(PassBackend):
        done = False
        played = 0

        def decide(self, req):
            k = req["kind"]
            if self.done:
                return super().decide(req)
            if k == "priority":
                for a in req["actions"]:
                    if a.get("kind") == "land":
                        return Decision({"action": a["id"]})
                    name = blocker if req["seat"] else creature
                    limit = (3, 0) if ordering else (2, 1) if defending else (1, 2)
                    if name and a.get("name") == name and self.played < limit[req["seat"]]:
                        self.played += 1
                        return Decision({"action": a["id"]})
            if k == "trigger_order":
                self.done = req["attempt"] == 2
                return Decision({"modes": valid if self.done else invalid})
            if k == "attack" and req["seat"] == 0 and not ordering:
                if defending and not any(c["name"] == blocker for c in req["state"]["battlefield"]["opponent"]):
                    return Decision({"attacks": []})
                return Decision({"attacks": [{"attacker": c["id"], "defender": "p1"} for c in req["attackers"]]})
            if k == "block":
                return Decision({"blocks": [{"blocker": b["id"], "attacker": a["id"]}
                                            for b in req["blockers"] for a in req["attackers"]]})
            if k == "combat_damage":
                self.done = req["attempt"] == 2
                return Decision({"damage": valid if self.done else invalid})
            return super().decide(req)

    agents = {0: Picker(), 1: Picker()}
    for agent in agents.values():
        agent.stops = stop_points("standard") + ["stack:own"]
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents=agents)
    rows = records.read_game(tmp_path / "game/games/game-000.pilot.jsonl.gz")["decisions"]
    attempts = [r for r in rows if r["obs"]["kind"] == kind]
    assert [r["status"] for r in attempts] == ["retry", "ok"]
    row = attempts[-1]
    states = [r["obs"]["state"] for r in rows[rows.index(row) + 1:] if r["obs"]["seat"] == 0]
    if ordering:
        ids = [int(re.match(r"\[(\d+)\]", o["text"])[1]) for o in row["obs"]["modes"]["options"]]
        stack = next(s["stack"] for s in states if len(s["stack"]) == 2)
        assert [item["source"] for item in stack] == ids
    else:
        recipients = row["obs"]["recipients"]
        assert [c.get("lethal") for c in recipients[:2]] == [1, 1]
        assert len(recipients) == len(valid)
        assert states[0]["opponent"]["life"] == (19 if len(valid) == 3 else 20)
        assert row["obs"]["seat"] == int(defending)
        side = "you" if defending else "opponent"
        survivors = {c["id"] for c in states[0]["battlefield"][side]}
        for c, damage in zip(recipients[:2], valid[:2]):
            assert (c["ref"] in survivors) == (damage == 0)


@pytest.mark.parametrize("spell,land", [("Sparkmage Apprentice", "Mountain"), ("Curate", "Island")])
def test_live_tactics(tmp_path, forge_card_names, spell, land):
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points
    from deckanvil.pilot import records

    mine, opp = tmp_path / f"tactics-{spell}.txt", tmp_path / "tactics-opp.txt"
    mine.write_text(f"Deck\n30 {land}\n30 {spell}\n")
    opp.write_text("Deck\n60 Plains\n")

    class Planner(PassBackend):
        tactics = True
        report = None

        def decide(self, req):
            if req["kind"] == "priority" and self.report is None:
                for a in req["actions"]:
                    if a.get("kind") == "land":
                        return Decision({"action": a["id"]})
                    if a.get("name") == spell:
                        from deckanvil.pilot.manapay import with_pay
                        start = with_pay(req, {"kind": "priority", "action": a["id"]})
                        if spell == "Curate":
                            self.report = self.mcp("tools/call", {"name": "forge_simulate",
                                                                 "arguments": {"lines": [[start], [start]]}})
                            obs = self.report["structuredContent"]["results"][0]["decision"]
                            ids = [c["id"] for c in obs["candidates"]]
                            plans = [[start, {"kind": "surveil", "cards": order, "graveyard": []}]
                                     for order in (ids, ids[::-1])]
                            self.second = self.mcp("tools/call", {"name": "forge_simulate",
                                                                  "arguments": {"lines": plans}})
                            return Decision({"action": "pass"})
                        lines = [[start], [start, {"kind": "trigger_choices", "targets": [["p0"]]}],
                                 [start, {"kind": "trigger_choices", "targets": [["p1"]]}],
                                 [{"kind": "priority", "action": "a9999"}]]
                        self.report = self.mcp("tools/call", {"name": "forge_simulate", "arguments": {"lines": lines}})
                        return Decision({"action": a["id"]})
            if req["kind"] == "trigger_choices":
                return Decision({"targets": [["p1"]]})
            return super().decide(req)

    planner = Planner()
    planner.stops = stop_points("standard")
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents={0: planner})
    rows = records.read_game(tmp_path / "game/games/game-000.pilot.jsonl.gz")["decisions"]
    assert planner.report and not planner.report["isError"], planner.report
    results = planner.report["structuredContent"]["results"]
    if spell == "Curate":
        assert results[0] == results[1]
        assert results[0]["status"] == "needs_choice"
        assert results[0]["decision"]["kind"] == "surveil"
        next_results = planner.second["structuredContent"]["results"]
        for card, row in zip(results[0]["decision"]["candidates"], next_results, strict=True):
            assert row["status"] == "resolved"
            assert card["id"] in {c["id"] for c in row["decision"]["state"]["you"]["hand"]}
        assert not any(r["obs"]["kind"] == "surveil" for r in rows)
        return
    assert [r["status"] for r in results] == ["needs_choice", "resolved", "resolved", "illegal"]
    assert results[0]["decision"]["kind"] == "trigger_choices"
    for r, life in zip(results[1:3], [(19, 20), (20, 19)]):
        state = r["decision"]["state"]
        assert (state["you"]["life"], state["opponent"]["life"]) == life
        assert not state["stack"]
    assert sum(r["obs"]["kind"] == "trigger_choices" for r in rows) == 1
    assert any(r["obs"]["state"]["opponent"]["life"] == 19 for r in rows)
    assert all(r["obs"]["state"]["you"]["life"] == 20 for r in rows)


def test_preview_plays_out_combat_and_stops_at_surprises(tmp_path, forge_card_names):
    """路線寫到攻擊就打到戰鬥傷害結算，中間沒寫的時機自動讓過；下一步猜錯時停在那裡，不整條作廢。"""
    from deckanvil.pilot.backends import Decision, PassBackend
    from deckanvil.pilot.manapay import with_pay
    from deckanvil.pilot.settings import stop_points

    mine, opp = tmp_path / "haste.txt", tmp_path / "plains.txt"
    mine.write_text("Deck\n30 Mountain\n30 Raging Goblin\n")
    opp.write_text("Deck\n60 Plains\n")

    class Planner(PassBackend):
        tactics = True
        rows = None

        def decide(self, req):
            if req["kind"] == "priority" and self.rows is None:
                for a in req["actions"]:
                    if a.get("kind") == "land":
                        return Decision({"action": a["id"]})
                    if a.get("name") == "Raging Goblin":
                        cast = with_pay(req, {"kind": "priority", "action": a["id"]})
                        attack = {"kind": "attack", "attacks": [{"attacker": a["card"], "defender": "p1"}]}
                        done = {"kind": "priority", "action": "pass", "pay": []}
                        out = self.mcp("tools/call", {"name": "forge_simulate", "arguments": {"lines": [
                            [cast, attack], [cast, done, attack, done], [cast, {"kind": "sacrifice", "cards": []}, attack]]}})
                        self.rows = out["structuredContent"]["results"]
            return super().decide(req)

    planner = Planner()
    planner.stops = stop_points("full")
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents={0: planner})
    fought, padded, surprised = planner.rows
    for row in (fought, padded):
        state = row["decision"]["state"]
        assert row["status"] == "resolved" and state["phase"] == "COMBAT_DAMAGE" and state["opponent"]["life"] == 19, row
    assert surprised["status"] == "needs_choice" and surprised["used"] == 1
    assert surprised["mismatch"] == {"step": 2, "planned": "sacrifice", "asked": "priority"}
    assert surprised["decision"]["state"]["battlefield"]["you"][-1]["name"] == "Raging Goblin"


def test_preview_follows_a_searching_opponent(tmp_path):
    """對手選「最難」時，推演重打的對手也要一樣出手：每個回合推演一次「讓過」，都不能分歧。"""
    from deckanvil.pilot.backends import Decision, PassBackend
    from deckanvil.viewer.forgeai import ForgeAi

    class Planner(PassBackend):
        tactics = True

        def __init__(self):
            super().__init__()
            self.turns, self.status = set(), []

        def decide(self, req):
            turn = (req.get("state") or {}).get("turn")
            if req["kind"] == "priority" and turn not in self.turns and len(self.turns) < 5:
                self.turns.add(turn)
                out = self.mcp("tools/call", {"name": "forge_simulate", "arguments": {
                    "lines": [[{"kind": "priority", "action": "pass", "pay": []}]]}})
                self.status.append(out["structuredContent"]["results"][0]["status"])
                if land := next((a for a in req["actions"] if a.get("kind") == "land"), None):
                    return Decision({"action": land["id"]})
            return super().decide(req)

    planner = Planner()
    _record(tmp_path, "game", games=1, agents={0: planner}, forge_ai={1: ForgeAi("Hardest")})
    assert len(planner.status) >= 3 and set(planner.status) <= {"resolved", "needs_choice", "game_over"}, planner.status


@pytest.mark.parametrize("land,spell", [("Island", "Counterspell"), ("Mountain", "Lightning Bolt"),
                                        ("Forest", "Giant Growth"), ("Memnite", "Shock")])
def test_response_preview(tmp_path, forge_card_names, land, spell):
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points
    from deckanvil.pilot import records

    trick = spell == "Giant Growth"
    mine, opp = tmp_path / f"risk-{land}.txt", tmp_path / f"basic-{land}.txt"
    mine.write_text("Deck\n30 Mountain\n30 Lightning Bolt\n" if trick else "Deck\n60 Memnite\n")
    opp.write_text("Deck\n30 Forest\n30 Memnite\n" if trick else f"Deck\n60 {land}\n")

    class Picker(PassBackend):
        report = None
        played = False

        def decide(self, req):
            if req["kind"] == "attack" and req["seat"]:
                return Decision({"attacks": [{"attacker": req["attackers"][0]["id"], "defender": "p0"}]})
            if req["kind"] != "priority" or self.report:
                return super().decide(req)
            state = req["state"]
            board = state["battlefield"]
            for a in req["actions"]:
                if a.get("kind") == "land":
                    return Decision({"action": a["id"]})
                if a.get("name") == "Memnite" and (not self.played or (req["seat"] and land == "Memnite")):
                    self.played = True
                    return Decision({"action": a["id"]})
                if req["seat"]:
                    continue
                if trick and a.get("name") == "Lightning Bolt" and state.get("combat"):
                    ref = str(state["combat"][0]["attacker"])
                    move = {"kind": "priority", "action": a["id"], "targets": [[ref]]}
                elif not trick and a.get("name") == "Memnite" and len(board["opponent"]) >= 2 and board["you"]:
                    ref = "s1" if land == "Island" else str(board["you"][0]["id"])
                    move = {"kind": "priority", "action": a["id"]}
                else:
                    continue
                from deckanvil.pilot.manapay import with_pay
                move = with_pay(req, move)
                color = {"Island": "U", "Mountain": "R", "Forest": "G", "Memnite": "R"}[land]
                sources = [f"{c['id']}:{color}" for c in board["opponent"]
                           if c["name"] == land and not c.get("tapped")]
                response = {"kind": "response", "action": spell, "targets": [[ref]],
                            "pay": sources[:2 if land == "Island" else 1]}
                self.cast_id = a["card"]
                wrong = dict(response, action="Lightning Bolt" if land == "Island" else "Counterspell",
                             targets=[["p0" if land == "Island" else "s1"]])
                self.report = self.mcp("tools/call", {"name": "forge_simulate",
                    "arguments": {"lines": [[move], [move, response], [move, wrong]]}})
                return Decision({"action": "pass"})
            return super().decide(req)

    planner = Picker()
    planner.tactics = True
    planner.stops = stop_points("full")
    # 也覆蓋平常對手由 Forge AI 駕駛，分岔後才換成假設回應的路徑。
    agents = {0: planner} if land == "Island" else {0: planner, 1: Picker()}
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents=agents)
    assert planner.report and not planner.report["isError"], planner.report
    results = planner.report["structuredContent"]["results"]
    if land == "Memnite":
        assert results[0]["decision"]["state"]["opponent"]["hand_count"] == 0
        assert [r["status"] for r in results] == ["resolved", "no_slot", "no_slot"]
        return
    assert [r["status"] for r in results] == ["resolved", "resolved", "response_unavailable"]
    baseline, risk = [r["decision"]["state"] for r in results[:2]]
    assert not risk["stack"] and "hand" not in risk["opponent"]
    assert risk["opponent"]["hand_count"] == baseline["opponent"]["hand_count"] - 1
    assert spell in [c["name"] for c in risk["opponent"]["graveyard"]]
    if trick:
        assert not any(c["name"] == "Memnite" for c in baseline["battlefield"]["opponent"])
        assert any(c["power"] == 4 for c in risk["battlefield"]["opponent"] if c["name"] == "Memnite")
    else:
        assert len(baseline["battlefield"]["you"]) == 2
        assert len(risk["battlefield"]["you"]) == 1
        # 反擊打掉新施放的生物，移除則打掉原本在場上的那一隻。
        assert (risk["battlefield"]["you"][0]["id"] == planner.cast_id) == (spell == "Lightning Bolt")
    rows = records.read_game(tmp_path / "game/games/game-000.pilot.jsonl.gz")["decisions"]
    assert all(spell not in records.opponent_cards(r["obs"]) for r in rows if r["obs"]["seat"] == 0)


def test_preview_trigger_payments(tmp_path, forge_card_names):
    """同一盤面測省略、零次、一次付款，推演完實戰仍保有五座未橫置的山。"""
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points

    mine, opp = tmp_path / "pay-trigger.txt", tmp_path / "pay-other.txt"
    mine.write_text("Deck\n40 Mountain\n20 Bloodthirsty Adversary\n")
    opp.write_text("Deck\n60 Plains\n")

    class Planner(PassBackend):
        tactics = True
        report = None
        live = None

        def decide(self, req):
            if req["kind"] == "priority" and not self.report:
                for action in req["actions"]:
                    if action.get("kind") == "land":
                        return Decision({"action": action["id"]})
                    sources = [f"{m['id']}:R" for m in req["mana_sources"] if not m["tapped"]]
                    if action.get("name") != "Bloodthirsty Adversary" or len(sources) < 5:
                        continue
                    cast = {"kind": "priority", "action": action["id"]}
                    start = [dict(cast, pay=sources[:2]), {"kind": "trigger", "accept": True}]
                    lines = [[cast], start,
                             [*start, {"kind": "trigger_choices", "x": 0, "pay": []}],
                             [*start, {"kind": "trigger_choices", "x": 1, "pay": sources[2:5]},
                              {"kind": "trigger_choices", "targets": [[]]}]]
                    self.report = self.mcp("tools/call", {"name": "forge_simulate", "arguments": {"lines": lines}})
                    return Decision({"action": "pass"})
            elif req["kind"] == "priority" and self.live is None:
                self.live = req["state"]
            return super().decide(req)

    agent = Planner()
    agent.stops = stop_points("standard")
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents={0: agent})
    assert agent.report and not agent.report["isError"], agent.report
    rows = agent.report["structuredContent"]["results"]
    assert [r["status"] for r in rows] == ["illegal", "needs_choice", "resolved", "resolved"], rows
    assert rows[1]["decision"]["pay_cost"] == "{2}{R}"
    for row, taps in zip(rows[2:], (2, 5), strict=True):
        board = row["decision"]["state"]["battlefield"]["you"]
        assert sum(bool(c.get("tapped")) for c in board if c["name"] == "Mountain") == taps
    assert all(c["name"] == "Mountain" and not c.get("tapped") for c in agent.live["battlefield"]["you"])


@feature("pilot.player_choices")
def test_unpayable_repeat_cost_is_not_asked(tmp_path, forge_card_names):
    """兩座山剛好施放 Bloodthirsty Adversary，進場觸發的 {2}{R} 一次都付不起：只剩付 0 次，不再問次數。"""
    from deckanvil.pilot import records
    from deckanvil.pilot.backends import PassBackend, Decision
    from deckanvil.pilot.settings import stop_points

    mine, opp = tmp_path / "no-pay.txt", tmp_path / "no-pay-other.txt"
    mine.write_text("Deck\n40 Mountain\n20 Bloodthirsty Adversary\n")
    opp.write_text("Deck\n60 Plains\n")

    class Caster(PassBackend):
        cast = False

        def decide(self, req):
            if req["kind"] == "trigger":
                return Decision({"accept": True})
            if req["kind"] == "priority" and not self.cast:
                for action in req["actions"]:
                    if action.get("kind") == "land":
                        return Decision({"action": action["id"]})
                    sources = [f"{m['id']}:R" for m in req["mana_sources"] if not m["tapped"]]
                    if action.get("name") == "Bloodthirsty Adversary" and len(sources) == 2:
                        self.cast = True
                        return Decision({"action": action["id"], "pay": sources})
            return super().decide(req)

    agent = Caster()
    agent.stops = stop_points("standard")
    _record(tmp_path, "game", decks=(mine, opp), games=1, agents={0: agent})
    rows = records.read_game(tmp_path / "game/games/game-000.pilot.jsonl.gz")["decisions"]
    at = next(i for i, r in enumerate(rows) if r["obs"]["kind"] == "trigger")
    assert rows[at]["status"] == "ok" and rows[at + 1]["obs"]["state"]["turn"] == rows[at]["obs"]["state"]["turn"]
    assert not any(r["obs"]["kind"] == "trigger_choices" for r in rows)
    board = rows[at + 1]["obs"]["state"]["battlefield"]["you"]
    creature = next(c for c in board if c["name"] == "Bloodthirsty Adversary")
    assert not creature.get("counters") and sum(bool(c.get("tapped")) for c in board) == 2


class TableBot:
    """在 PlaySession 上打牌的簡單玩家：能用的牌就用、能攻擊就攻擊，問題都選最少的。記下收到的每一份畫面。"""

    def __init__(self, session, concede_turn: int | None = None):
        self.session, self.concede_turn, self.views, self.problem = session, concede_turn, [], None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            self._play()
        except Exception as e:  # noqa: BLE001 — 在測試的執行緒回報
            self.problem = repr(e)

    def _play(self) -> None:
        since = frame = -1
        tried: set = set()  # 這個階段點過的牌：點了沒反應的不要一直點
        while True:
            v = self.session.view(since, frame, timeout=5)
            since = v["version"]
            if v["frames"]:
                frame = v["frames"][-1]["n"]
            self.views.append(v)
            if v["result"] or v["closed"]:
                return
            state = v["frames"][-1]["state"] if v["frames"] else None
            if self.concede_turn and state and state["turn"] >= self.concede_turn:
                self.concede_turn = None
                self.session.act({"type": "concede"})
                continue
            action = self._answer(v["ask"]) if v["ask"] else self._input(v["input"], tried) if v["input"] else None
            if action:
                try:
                    self.session.act(action)
                except PlayError:
                    pass  # 對手剛好結束了這一局
                time.sleep(0.02)

    @staticmethod
    def _answer(ask: dict) -> dict:
        if ask["kind"] == "text":
            return {"type": "answer", "id": ask["id"], "text": "0"}
        if ask["kind"] == "amounts":
            amounts, left = [], ask["total"]
            for i, o in enumerate(ask["options"]):
                n = left if i == len(ask["options"]) - 1 else min(left, o.get("lethal", left))
                amounts.append(n)
                left -= n
            return {"type": "answer", "id": ask["id"], "amounts": amounts}
        return {"type": "answer", "id": ask["id"], "picks": list(range(max(ask["min"], min(1, ask["max"]))))}

    @staticmethod
    def _input(i: dict, tried: set) -> dict | None:
        if i["prompt"].startswith("Priority:"):
            key = i["prompt"]
            for c in i["actionable"]:
                if "card" in c and c["zone"] == "Hand" and (key, c["card"]) not in tried:
                    tried.add((key, c["card"]))
                    return {"type": "card", "id": c["card"]}
            return {"type": "ok"}
        if i["cancel"] == "Alpha Strike" and i["cancel_on"] and i["prompt"] not in tried:
            tried.add(i["prompt"])
            return {"type": "cancel"}
        if i["ok_on"]:
            return {"type": "ok"}
        for o in [*i["targets"], *i["cards"]]:
            if o not in i["chosen"]:
                return {"type": "player", "ref": o["player"]} if "player" in o else {"type": "card", "id": o["card"]} if "card" in o else {"type": "stack", "id": o["stack"]}
        return {"type": "cancel"} if i["cancel_on"] else None


def _hidden_from(views: list[dict], replay: dict, seat: int) -> list[str]:
    """對手從頭到尾沒公開過的牌，出現在這一位收到的盤面或可以點的東西裡（只比 id；堆疊項目自己的 id 是另一套編號）。"""
    shown, hidden = set(), {}
    for step in replay["steps"]:
        for p in step["state"]["players"]:
            for zone, cards in p["zones"].items():
                for c in cards or []:
                    if p["seat"] == seat or zone in ("battlefield", "graveyard", "exile", "command"):
                        shown.add(c["id"])
                    else:
                        hidden[c["id"]] = c["name"]
    boards = [f["state"] for v in views for f in v["frames"]]
    for st in boards:
        st["stack"] = [{k: x for k, x in s.items() if k != "id"} for s in st["stack"]]
    wire = json.dumps([boards, [v["input"] for v in views]])
    sent = {int(x) for x in re.findall(r'"(?:id|card|source|attacker|attached_to)": (\d+)', wire)}
    return [f"{i} {hidden[i]}" for i in sorted(set(hidden) - shown) if i in sent]


@pytest.mark.parametrize("concede", [None, 0, 1], ids=["full", "host-concedes", "friend-concedes"])
def test_two_humans_play_a_whole_game(tmp_path: Path, concede: int | None):
    """跟朋友打：兩位真人各接一條線，打得完、投降也收得掉，兩邊都只看得到自己該看的。"""
    sessions = [PlaySession(), PlaySession()]
    bots = [TableBot(s, 4 if concede == n else None) for n, s in enumerate(sessions)]
    cancel = threading.Event()
    timer = threading.Timer(240, cancel.set)
    timer.start()
    run = _record(tmp_path, "friends", games=1, human=sessions[0], friend=sessions[1], cancel=cancel)
    timer.cancel()
    for b in bots:
        b.thread.join(10)
    assert not cancel.is_set() and [b.problem for b in bots] == [None, None]
    assert len(run.games) == 1
    replay, winner = _replay(run.out_dir, 0), run.games[0].winner
    mine, theirs = (b.views[-1] for b in bots)
    assert mine["result"]["winner"] == winner and theirs["result"]["winner"] == 1 - winner  # 各自看都是「0＝我贏」
    if concede is not None:
        assert winner == 1 - concede
    assert mine["hello"]["players"] == theirs["hello"]["players"][::-1]
    for seat, bot in enumerate(bots):
        states = [f["state"] for v in bot.views for f in v["frames"]]
        assert len(states) > 20
        assert all(s["you"]["ref"] == "p0" and s["opponent"]["ref"] == "p1" for s in states)
        assert not any("hand" in s["opponent"] for s in states)
        assert _hidden_from(bot.views, replay, seat) == []
