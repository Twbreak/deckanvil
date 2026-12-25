"""組合技試打 deckanvil combo-check：任務檔、照步驟打、每一種沒通過的原因、輸出格式。

不開 Forge：Java 端用 tests/fake_scenario.py 這個真的子行程代替。真的 Forge 在 test_combo_forge.py。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from deckanvil import cli, combo, schemas
from deckanvil.combo import Combo, JobError, ScriptBackend, parse_job, run_trial
from deckanvil.forge import ForgeEnv
from deckanvil.pilot import manapay, records
from deckanvil.pilot.backends import Backend, Decision
from featuremark import feature

FAKE = [sys.executable, str(Path(__file__).with_name("fake_scenario.py"))]
BOLT = {"hand": ["Lightning Bolt"], "battlefield": ["Mountain"]}
HIT = [{"play": "Lightning Bolt", "targets": ["opp"]}]
LOST3 = [{"type": "opp_life_lost", "at_least": 3}]


def job(*combos: dict, **kw) -> dict:
    return {"schema": schemas.COMBO_JOB, "combos": list(combos), **kw}


@pytest.fixture
def runner(tmp_path: Path):
    r = combo.Runner(FAKE, tmp_path, tmp_path / "forge.log")
    yield r
    r.close()


class Fixed(Backend):
    """每一題都給同一個答案。"""

    name = "fixed"

    def __init__(self, answer: dict, stops: list[str] | None = None):
        self.answer, self.stops, self.seen = answer, stops, []

    def start_game(self, hello: dict) -> None:
        self.hello = hello
        self._open_game(hello)

    def decide(self, req: dict) -> Decision:
        self.seen.append(self.notes)
        return Decision(dict(self.answer), reason="固定", response={"content": "想了一下"})


def trial(runner, me: dict, steps: list[dict] | None, claims: list[dict], backend: Backend | None = None, **kw) -> dict:
    opp = kw.pop("opp", {})
    return run_trial(runner, Combo("x", me, opp, claims, steps, kw.pop("goal", None)), backend or ScriptBackend(steps), **kw)


@feature("cli.combo_check")
def test_script_plays_the_combo_and_forge_checks_the_claim(runner, tmp_path):
    r = trial(runner, BOLT, HIT, LOST3, record=tmp_path / "t.pilot.jsonl.gz")
    assert (r["status"], r["reason"], r["decisions"]) == ("pass", None, 1)
    assert r["claims"] == [{"type": "opp_life_lost", "at_least": 3, "observed": 3, "ok": True}]
    step = r["steps"][0]
    assert step["choice"].startswith("Lightning Bolt") and step["status"] == "ok" and not step["auto"]
    assert step["board"]["players"][1]["life"] == 17 and step["board"]["players"][0]["graveyard"] == ["Lightning Bolt"]
    # 只能讓過的時點不問駕駛
    assert [s["auto"] for s in r["steps"]] == [False, True]
    # 紀錄跟訓練檔同一個格式
    run = records.read_game(tmp_path / "t.pilot.jsonl.gz")
    assert run["decisions"][0]["answer"] == {"action": "a1", "targets": [["p1"]]}
    assert run["starts"][0]["hello"]["deck"][0]["name"] == "Lightning Bolt"


@feature("cli.combo_check")
def test_claim_that_did_not_happen_fails_with_what_forge_saw(runner):
    r = trial(runner, BOLT, HIT, [{"type": "opp_life_lost", "at_least": 4}, {"type": "life_gained"}])
    assert (r["status"], r["reason"]) == ("fail", "claims")
    assert [(c["observed"], c["ok"]) for c in r["claims"]] == [(3, False), (0, False)]
    assert "要至少 4，實際 3" in r["detail"]


@feature("cli.combo_check")
def test_reasons_a_trial_does_not_pass(runner):
    two = {"hand": ["Lightning Bolt", "Lightning Bolt"], "battlefield": ["Mountain"]}
    r = trial(runner, two, HIT * 2, LOST3)
    assert r["reason"] == "script" and "1 個步驟" in r["detail"]  # 法術力不夠打第二張

    r = trial(runner, {"hand": ["Trigger Bolt"], "battlefield": ["Mountain"]}, [{"play": "Trigger Bolt", "targets": ["opp"]}], LOST3)
    assert r["reason"] == "incomplete" and "chooseTargetsFor" in r["detail"]  # Forge AI 代選了
    # strict 關掉時放行，選了什麼記在結果裡
    r = trial(runner, {"hand": ["Trigger Bolt"], "battlefield": ["Mountain"]}, [{"play": "Trigger Bolt", "targets": ["opp"]}],
              LOST3, strict=False)
    assert r["status"] == "pass" and r["forge_chose"] == [{"method": "chooseTargetsFor", "result": "Grizzly Bears"}]

    r = trial(runner, {"hand": ["Missing Bolt"], "battlefield": ["Mountain"]}, [], LOST3)
    assert r["reason"] == "setup" and "Missing Bolt" in r["detail"]

    r = trial(runner, BOLT, None, LOST3, Fixed({"action": "a9"}))
    assert r["reason"] == "rejected" and [s["status"] for s in r["steps"]] == ["retry", "fallback"]

    r = trial(runner, BOLT, None, LOST3, Fixed({"delegate": True, "reason": "不知道"}))
    assert r["reason"] == "delegated" and "不知道" in r["detail"]

    free = {"hand": ["Free Bolt"]}
    r = trial(runner, free, None, LOST3, Fixed({"action": "a1", "targets": [["p0"]]}), max_decisions=5)
    assert r["reason"] == "too_long" and r["decisions"] == 5


@feature("cli.combo_check")
def test_script_answers_the_same_step_when_asked_again(runner):
    """答案被退回重問時照同一個步驟再答一次：不能當成那一步已經做完，不然引擎沒有機會補付款，後面的步驟也會錯位。"""
    me = {"hand": ["Fussy Bolt", "Lightning Bolt"], "battlefield": ["Mountain", "Mountain"]}
    r = trial(runner, me, [{"play": "Fussy Bolt", "targets": ["opp"]}, *HIT], [{"type": "opp_life_lost", "at_least": 6}])
    assert (r["status"], r["reason"]) == ("pass", None), r["detail"]
    mine = [s for s in r["steps"] if not s["auto"]]
    assert [s["status"] for s in mine] == ["retry", "ok", "ok"] and [s["choice"].split()[0] for s in mine] == ["Fussy", "Fussy", "Lightning"]
    assert mine[1]["pay_fixed"]["reason"].startswith("pay 不夠付")


@feature("cli.combo_check")
def test_asking_again_does_not_skip_or_repeat_choices():
    """宣告攻擊、出牌之後的選擇（choose）重問時也一樣：同一項再答一次，排隊中的選擇不會多一份。"""
    torch = _priority({"id": "a1", "kind": "spell", "name": "Torch", "text": "2 damage", "cost": ""})
    bears = [{"id": 7, "name": "Bear"}, {"id": 8, "name": "Cub"}]
    pick = {"kind": "sacrifice", "seat": 0, "candidates": bears}
    attack = {"kind": "attack", "seat": 0, "state": {"battlefield": {"you": bears, "opponent": []}}}
    b = combo.ScriptBackend([{"play": "Torch", "choose": ["Cub", "Bear"]}, {"attack": ["Bear"]}, {"attack": ["Cub"]}])
    again = {"error": "不行", "attempt": 2}
    assert b.decide(torch).answer == b.decide({**torch, **again}).answer == {"action": "a1", "targets": [], "pay": []}
    assert b.decide(pick).answer == b.decide({**pick, **again}).answer == {"cards": [8]}
    assert b.decide(pick).answer == {"cards": [7]} and b.decide(pick).answer["delegate"]  # 寫了兩個就只有兩個
    first = {"attacks": [{"attacker": 7, "defender": "p1"}]}
    assert b.decide(attack).answer == b.decide({**attack, **again}).answer == first
    assert b.decide(attack).answer == {"attacks": [{"attacker": 8, "defender": "p1"}]} and b.remaining() == []


def _batch(tmp_path, monkeypatch, *names, fail_after: int | None = None):
    """一個組合技打一張 names 裡的牌，跑完整批。回傳（結果, 開了幾次 Forge, 每次開 Forge 時 combo.json 的內容）。
    fail_after：開了幾次之後 Forge 就再也開不起來。"""
    opened, out = [], tmp_path / "out"

    def open_runner(env, cards, where, **kw):
        path = where / "combo.json"
        opened.append(json.loads(path.read_text(encoding="utf-8")) if path.exists() else None)
        if fail_after is not None and len(opened) > fail_after:
            raise combo.TrialError("Forge 沒有連回來")
        return combo.Runner(FAKE, tmp_path, where / "forge.log")

    monkeypatch.setattr(combo, "open_runner", open_runner)
    monkeypatch.setattr(combo, "_environment", lambda env: None)
    raw = job(*({"name": f"{i}-{n}", "me": {"hand": [n], "battlefield": ["Mountain"]}, "claims": LOST3,
                 "steps": [{"play": n, "targets": ["opp"]}]} for i, n in enumerate(names)))
    state = combo.check_combos(parse_job(raw, tmp_path, out=out), ForgeEnv(tmp_path / "forge", tmp_path / "user"),
                               lambda c: ScriptBackend(c.steps), log=lambda s: None)
    assert state == json.loads((out / "combo.json").read_text(encoding="utf-8"))
    return state, len(opened), opened


@feature("cli.combo_check")
@pytest.mark.parametrize("bad, why", [("Crash Bolt", "行程結束"), ("Hang Bolt", "沒有回應")])
def test_forge_trouble_fails_that_trial_and_the_rest_go_on(tmp_path, monkeypatch, bad, why):
    monkeypatch.setattr(combo, "WAIT", 2)
    state, opened, seen = _batch(tmp_path, monkeypatch, "Lightning Bolt", bad, "Lightning Bolt")
    assert [(c["status"], c["reason"]) for c in state["combos"]] == [("pass", None), ("fail", "error"), ("pass", None)]
    assert why in state["combos"][1]["detail"] and (state["passed"], state["total"], opened) == (2, 3, 2)
    # 每打完一個就寫檔：重開 Forge 的時候，前兩個的結果已經在檔案裡了
    assert [c["status"] for c in seen[1]["combos"]] == ["pass", "fail"] and seen[1]["total"] == 3


@feature("cli.combo_check")
def test_forge_that_cannot_be_reopened_is_not_tried_forever(tmp_path, monkeypatch):
    state, opened, _ = _batch(tmp_path, monkeypatch, "Lightning Bolt", "Crash Bolt", "Lightning Bolt", "Lightning Bolt", fail_after=1)
    assert [c["reason"] for c in state["combos"]] == [None, "error", "error", "error"] and opened == 2  # 重開失敗一次就不再試
    assert all("重開失敗" in c["detail"] for c in state["combos"][2:])
    with pytest.raises(combo.TrialError, match="沒有連回來"):  # 一開始就開不起來：直接說明
        _batch(tmp_path / "b", monkeypatch, "Lightning Bolt", fail_after=0)


@feature("cli.combo_check")
def test_win_and_driver_sees_the_goal_and_its_own_stops(runner):
    b = Fixed({"action": "a1", "targets": [["p1"]]}, stops=["own:MAIN1"])
    r = trial(runner, {"hand": ["Free Bolt"]}, None, [{"type": "win"}], b, opp={"life": 6}, goal="示範：Free Bolt 打兩次")
    assert r["status"] == "pass" and r["decisions"] == 2 and r["steps"][-1]["board"]["winner"] == 0
    assert b.seen[0] == "示範：Free Bolt 打兩次" and b.hello["stops"] == "own:MAIN1"


def test_observe():
    def board(mine=(), theirs=(), life=(20, 20), library=10):
        return {"over": False, "players": [{"life": life[0], "battlefield": list(mine), "library": [0] * 10},
                                           {"life": life[1], "battlefield": list(theirs), "library": [0] * library}]}
    bear = {"name": "Bear", "power": 2, "counters": {"P1P1": 2}}
    start, now = board(theirs=[bear, bear]), board(mine=[{**bear, "power": 5}, bear], theirs=[bear], library=7)
    seen = {t: combo.observe({"type": t, "name": "Bear", "counter": "P1P1", **kw}, start, now) for t, kw in (
        ("opp_library_lost", {}), ("on_battlefield", {}), ("left_battlefield", {"side": "opp"}), ("power", {}),
        ("counters", {}), ("win", {}))}
    assert seen == {"opp_library_lost": 3, "on_battlefield": 2, "left_battlefield": 1, "power": 5, "counters": 2, "win": 0}


@pytest.mark.parametrize("raw, message", [
    ({}, "schema"),
    (job(), "至少一個"),
    (job({"name": "a", "me": BOLT}), "claims"),
    (job({"name": "a", "me": BOLT, "claims": [{"type": "wins"}]}), "type"),
    (job({"name": "a", "me": BOLT, "claims": [{"type": "power"}]}), "name"),
    (job({"name": "a", "me": {"deck": []}, "claims": LOST3}), "不認得 deck"),
    (job({"name": "a", "me": BOLT, "claims": LOST3, "steps": [{"cast": "x"}]}), "play"),
    (job({"name": "a", "me": BOLT, "claims": LOST3}, {"name": "a", "me": BOLT, "claims": LOST3}), "重複"),
    (job({"name": "a", "me": BOLT, "claims": LOST3}, deck="nope.txt"), "找不到牌表"),
])
def test_job_errors_say_what_is_wrong(tmp_path, raw, message):
    with pytest.raises(JobError, match=message):
        parse_job(raw, tmp_path)


@feature("cli.combo_check")
def test_cli(tmp_path, monkeypatch, capsys):
    forge = tmp_path / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(combo, "open_runner", lambda env, cards, out, **kw: combo.Runner(FAKE, tmp_path, out / "forge.log"))
    monkeypatch.setattr(combo, "_environment", lambda env: {"forge": "fake"})
    (tmp_path / "deck.txt").write_text("Deck\n4 Lightning Bolt\n20 Mountain\n", encoding="utf-8")
    (tmp_path / "try.json").write_text(json.dumps(job(
        {"name": "bolt", "me": BOLT, "claims": LOST3, "steps": HIT},
        {"name": "too-much", "me": BOLT, "claims": [{"type": "opp_life_lost", "at_least": 9}], "steps": HIT},
        deck="deck.txt")), encoding="utf-8")
    args = ["combo-check", "try.json", "--forge-dir", "forge", "--user-dir", "user"]
    assert cli.main(args) == 1  # 有沒通過的
    text = capsys.readouterr().out
    assert "bolt：通過" in text and "too-much：沒通過（claims）" in text and "通過 1／2" in text
    state = json.loads((tmp_path / "results" / "combo-try" / "combo.json").read_text(encoding="utf-8"))
    assert state["schema"] == schemas.COMBO and (state["passed"], state["total"]) == (1, 2)
    assert state["pilot"]["backend"] == "script" and state["job"]["deck"] == "deck.txt"
    assert [c["record"] for c in state["combos"]] == ["trial-000.pilot.jsonl.gz", "trial-001.pilot.jsonl.gz"]
    run = records.read_game(tmp_path / "results" / "combo-try" / "trials" / "trial-000.pilot.jsonl.gz")
    assert {c["name"]: c["count"] for c in run["starts"][0]["hello"]["deck"]} == {"Lightning Bolt": 4, "Mountain": 20}

    (tmp_path / "nosteps.json").write_text(json.dumps(job({"name": "bolt", "me": BOLT, "claims": LOST3})), encoding="utf-8")
    assert cli.main(["combo-check", "nosteps.json", "--forge-dir", "forge"]) == 2 and "steps" in capsys.readouterr().err
    (tmp_path / "try.json").write_text("{}", encoding="utf-8")
    assert cli.main(args) == 2 and "schema" in capsys.readouterr().err


def _priority(*actions):
    return {"kind": "priority", "seat": 0, "actions": [{"id": "pass", "text": "讓過"}, *actions]}


@feature("cli.combo_check")
def test_script_writes_a_source_that_makes_several_mana_once():
    """一次產好幾點的來源（amounts）只寫一次，多的拿去付後面的費用；現在產 0 點的不用。"""
    heavy = {"id": 5, "name": "Howlsquad Heavy", "colors": "R", "tapped": False, "amounts": {"R": 3}}
    cradle = {"id": 6, "name": "Gaea's Cradle", "colors": "G", "tapped": False, "amounts": {"G": 0}}
    forest = {"id": 7, "name": "Forest", "colors": "G", "tapped": False}
    pay = lambda cost, *sources: manapay.autopay({"mana_sources": list(sources)}, {"cost": cost})  # noqa: E731
    assert pay("{2}{R}", heavy) == ["5:R"]
    assert pay("{2}{R}{G}", heavy, cradle, forest) == ["5:R", "7:G"]
    assert pay("{3}{R}", heavy) is None


@feature("cli.combo_check")
def test_script_pays_optional_costs_and_answers_choices_in_order():
    plain = {"id": "a1", "kind": "spell", "name": "Torch", "text": "2 damage", "cost": "{R}"}
    paid = {**plain, "id": "a2", "text": "2 damage（選付：Bargain）", "cost": "{R}, Sacrifice an artifact"}
    mana = {"mana_sources": [{"id": 4, "name": "Mountain", "colors": "R", "tapped": False}]}
    bears = [{"id": 7, "name": "Bear"}, {"id": 8, "name": "Bear Cub"}, {"id": 9, "name": "Bear"}]
    ask = lambda kind, **q: {"kind": kind, "seat": 0, "source": "Torch", **q}  # noqa: E731

    b = combo.ScriptBackend([{"play": "Torch"}])
    assert b.decide({**_priority(plain, paid), **mana}).answer == {"action": "a1", "targets": [], "pay": ["4:R"]}
    b = combo.ScriptBackend([{"play": "Torch", "optional": "Bargain",
                              "choose": ["Bear Cub", ["Bear", "Bear"], "yes", "2", "不支付", {"targets": ["opp"]}]}])
    assert b.decide(_priority(plain)).answer == {"action": "pass"}  # 還不能付
    assert b.decide({**_priority(plain, paid), **mana}).answer["action"] == "a2"
    assert b.decide(ask("sacrifice", candidates=bears)).answer == {"cards": [8]}
    assert b.decide(ask("effect", candidates=bears)).answer == {"cards": [7, 9]}
    assert b.decide(ask("trigger")).answer == {"accept": True}
    two = [{"id": i, "name": "Mountain", "colors": "R", "tapped": False} for i in (4, 5)]
    assert b.decide(ask("trigger_choices", pay_cost="{R}", x=[0, 1, 2], mana_sources=two)).answer == {
        "x": 2, "pay": ["4:R", "5:R"]}
    options = {"options": [{"mode": 0, "text": "支付"}, {"mode": 1, "text": "不支付"}]}
    assert b.decide(ask("effect_options", modes=options, pay_cost="{1}")).answer == {"modes": [1], "pay": []}
    slot = {"min": 1, "max": 1, "candidates": [{"ref": "p1", "text": "對手"}]}
    assert b.decide(ask("trigger_choices", targets=[slot])).answer == {"targets": [["p1"]]}
    assert b.decide(ask("sacrifice", candidates=bears)).answer["delegate"]  # 沒寫的不猜


@pytest.mark.parametrize("step, message", [({"optional": 1}, "optional"), ({"choose": "yes"}, "choose"), ({"choose": [1]}, "choose")])
def test_step_errors(tmp_path, step, message):
    with pytest.raises(JobError, match=message):
        parse_job(job({"name": "a", "me": BOLT, "claims": LOST3, "steps": [{"play": "x", **step}]}), tmp_path)
