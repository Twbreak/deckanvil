"""組合技試打用真的 Forge 驗收：已知成立和已知不成立的組合技，判定都要正確。

沒有設定 DECKANVIL_FORGE_DIR 就略過。跟規則情境測試一樣，什麼都不寫進 Forge 資料夾、forge-user/ 或 data/cache/。

    $env:DECKANVIL_FORGE_DIR = "D:\\code\\mtg-test\\forge"; uv run pytest tests/test_combo_forge.py
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from deckanvil import combo, schemas
from deckanvil.pilot import records
from featuremark import feature

BOLT = {"hand": ["Lightning Bolt"], "battlefield": ["Mountain"]}
COMBOS = [
    # 成立
    {"name": "bolt", "me": BOLT, "claims": [{"type": "opp_life_lost", "at_least": 3}],
     "steps": [{"play": "Lightning Bolt", "targets": ["opp"]}]},
    {"name": "growth-attack", "me": {"hand": ["Giant Growth"], "battlefield": ["Forest", "Grizzly Bears"]},
     "claims": [{"type": "opp_life_lost", "at_least": 5}, {"type": "power", "name": "Grizzly Bears", "at_least": 5}],
     "steps": [{"play": "Giant Growth", "targets": ["Grizzly Bears"]}, {"attack": ["Grizzly Bears"]}]},
    {"name": "lethal", "me": {"hand": ["Lightning Bolt"], "battlefield": ["Mountain"]}, "opp": {"life": 3},
     "claims": [{"type": "win"}], "steps": [{"play": "Lightning Bolt", "targets": ["opp"]}]},
    # 以前駕駛沒得選、由 Forge AI 決定的（2026-12-24 開放）
    {"name": "sacrifice-for-mana",  # 沒有地：犧牲哥布林換 {B}{R}，用 {R} 打 Bolt
     "me": {"hand": ["Lightning Bolt"], "battlefield": ["Bolg's Company", "Raging Goblin", "Goblin Piker"]},
     "claims": [{"type": "opp_life_lost", "at_least": 3}, {"type": "left_battlefield", "name": "Goblin Piker"}],
     "steps": [{"play": "Bolg's Company", "choose": ["Goblin Piker"]}, {"play": "Lightning Bolt", "targets": ["opp"]}]},
    {"name": "treasure-on-board",
     "me": {"hand": ["Lightning Bolt"], "battlefield": ["T:c_a_treasure_sac"]},
     "claims": [{"type": "opp_life_lost", "at_least": 3}],
     "steps": [{"play": "Lightning Bolt", "targets": ["opp"]}]},
    {"name": "bargain",
     "me": {"hand": ["Candy Grapple"], "battlefield": ["Swamp", "Swamp", "Swamp", "T:c_a_treasure_sac", "Ornithopter"]},
     "opp": {"battlefield": ["Craw Wurm"]},
     "claims": [{"type": "left_battlefield", "name": "Craw Wurm", "side": "opp"},
                {"type": "left_battlefield", "name": "Ornithopter"}],
     "steps": [{"play": "Candy Grapple", "optional": "Bargain", "choose": ["Ornithopter"], "targets": ["opp:Craw Wurm"]}]},
    {"name": "optional-blight-cost",
     "me": {"hand": ["Requiting Hex"], "battlefield": ["Swamp", "Grizzly Bears", "Hill Giant"]},
     "opp": {"battlefield": ["Goblin Piker"]},
     "claims": [{"type": "life_gained", "at_least": 2}, {"type": "counters", "name": "Hill Giant", "counter": "-1/-1"}],
     "steps": [{"play": "Requiting Hex", "optional": "(?i)blight", "choose": ["Hill Giant"], "targets": ["opp:Goblin Piker"]}]},
    {"name": "optional-trigger",
     "me": {"hand": ["Boggart Mischief"], "battlefield": ["Swamp"] * 3 + ["Grizzly Bears", "Hill Giant"]},
     "claims": [{"type": "on_battlefield", "name": "Goblin Token", "at_least": 2},
                {"type": "counters", "name": "Hill Giant", "counter": "-1/-1"}],
     "steps": [{"play": "Boggart Mischief", "choose": ["yes", "Hill Giant"]}]},
    {"name": "optional-trigger-paid-twice",
     "me": {"hand": ["Bloodthirsty Adversary"], "battlefield": ["Mountain"] * 8},
     "claims": [{"type": "power", "name": "Bloodthirsty Adversary", "at_least": 4}],
     "steps": [{"play": "Bloodthirsty Adversary", "choose": ["yes", "2", {"targets": [[]]}]}]},
    {"name": "trigger-target-chosen",
     "me": {"hand": ["Flametongue Kavu"], "battlefield": ["Mountain"] * 4},
     "opp": {"battlefield": ["Grizzly Bears", "Hill Giant"]},
     "claims": [{"type": "left_battlefield", "name": "Hill Giant", "side": "opp"}],
     "steps": [{"play": "Flametongue Kavu", "choose": ["opp:Hill Giant"]}]},
    # 進場時會問問題的地（要不要付 2 點生命）：以前盤面只擺到一半（2026-12-25 修正）
    {"name": "shock-lands-on-board",
     "me": {"hand": ["Lightning Bolt"], "battlefield": ["Forest", "Blood Crypt", "Stomping Ground|Tapped", "Grizzly Bears"]},
     "claims": [{"type": "opp_life_lost", "at_least": 5}],
     "steps": [{"play": "Lightning Bolt", "targets": ["opp"]}, {"attack": ["Grizzly Bears"]}]},
    # 題目寫的費用要是減費後的：以前寫原價 {2}{R}，照著付會被 Forge 退回（2026-12-25 修正）
    {"name": "reduced-cost",
     "me": {"hand": ["Skewer the Critics"], "battlefield": ["Goblin Electromancer", "Mountain", "Mountain", "Mountain"]},
     "claims": [{"type": "opp_life_lost", "at_least": 3}],
     "steps": [{"play": "Skewer the Critics", "targets": ["opp"]}]},
    # 腳本拿只能付生物咒語的顏色去付，被退回重問：照同一步再答，由引擎補成付得清的（2026-12-25 修正）
    {"name": "payment-repaired",
     "me": {"hand": ["Lightning Strike"], "battlefield": ["Mountain", "Secluded Courtyard"]},
     "claims": [{"type": "opp_life_lost", "at_least": 3}],
     "steps": [{"play": "Lightning Strike", "targets": ["opp"]}]},
    # 不成立
    {"name": "optional-trigger-declined",
     "me": {"hand": ["Boggart Mischief"], "battlefield": ["Swamp"] * 3 + ["Grizzly Bears"]},
     "claims": [{"type": "on_battlefield", "name": "Goblin Token"}],
     "steps": [{"play": "Boggart Mischief", "choose": ["no"]}]},
    {"name": "bargain-not-paid",  # 沒付協商只有 -3/-3
     "me": {"hand": ["Candy Grapple"], "battlefield": ["Swamp", "Swamp", "Swamp", "Ornithopter"]},
     "opp": {"battlefield": ["Craw Wurm"]},
     "claims": [{"type": "left_battlefield", "name": "Craw Wurm", "side": "opp"}],
     "steps": [{"play": "Candy Grapple", "targets": ["opp:Craw Wurm"]}]},
    {"name": "bolt-claims-too-much", "me": BOLT, "claims": [{"type": "opp_life_lost", "at_least": 4}],
     "steps": [{"play": "Lightning Bolt", "targets": ["opp"]}]},
    {"name": "not-enough-mana", "me": {"hand": ["Lightning Bolt", "Lightning Bolt"], "battlefield": ["Mountain"]},
     "claims": [{"type": "opp_life_lost", "at_least": 6}],
     "steps": [{"play": "Lightning Bolt", "targets": ["opp"]}, {"play": "Lightning Bolt", "targets": ["opp"]}]},
    {"name": "trigger-target-not-chosen",
     "me": {"hand": ["Flametongue Kavu"], "battlefield": ["Mountain"] * 4},
     "opp": {"battlefield": ["Grizzly Bears", "Craw Wurm"]},
     "claims": [{"type": "left_battlefield", "name": "Grizzly Bears", "side": "opp"}],
     "steps": [{"play": "Flametongue Kavu"}]},
    {"name": "no-such-card", "me": {"hand": ["Lightning Bolt of Doom"], "battlefield": ["Mountain"]},
     "claims": [{"type": "opp_life_lost", "at_least": 3}], "steps": []},
]
EXPECTED = {"bolt": None, "growth-attack": None, "lethal": None, "sacrifice-for-mana": None, "treasure-on-board": None,
            "shock-lands-on-board": None, "reduced-cost": None, "payment-repaired": None,
            "bargain": None, "optional-blight-cost": None, "optional-trigger": None, "optional-trigger-paid-twice": None,
            "optional-trigger-declined": "claims", "bargain-not-paid": "claims", "bolt-claims-too-much": "claims",
            "not-enough-mana": "script", "trigger-target-not-chosen": "delegated", "trigger-target-chosen": None, "no-such-card": "setup"}


@pytest.fixture(scope="module")
def forge_env(tmp_path_factory):
    real = os.environ.get("DECKANVIL_FORGE_DIR")
    if not real:
        pytest.skip("沒有設定 DECKANVIL_FORGE_DIR（真的 Forge 才跑）")
    from deckanvil.forge import ForgeEnv

    tmp = tmp_path_factory.mktemp("combo")
    home = tmp / "forge"
    home.mkdir()
    for f in Path(real).resolve().iterdir():
        if f.name != "forge.profile.properties":
            _link(f, home / f.name)
    env = ForgeEnv(home, tmp / "forge-user")
    env.write_profile()
    return env, tmp


def _link(src: Path, dst: Path) -> None:
    try:
        dst.symlink_to(src, target_is_directory=src.is_dir())
    except OSError:
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, dst)


@pytest.fixture(scope="module")
def state(forge_env):
    env, tmp = forge_env
    job = combo.parse_job({"schema": schemas.COMBO_JOB, "combos": COMBOS}, tmp, out="out")
    return combo.check_combos(job, env, lambda c: combo.ScriptBackend(c.steps), cache_dir=tmp / "cache",
                              log=lambda s: None), tmp / "out"


@feature("pilot.cost_choices")
def test_known_combos_are_judged_correctly(state):
    data, _ = state
    got = {c["name"]: c["reason"] for c in data["combos"]}
    assert got == EXPECTED, json.dumps([{k: c[k] for k in ("name", "status", "reason", "detail")}
                                        for c in data["combos"]], ensure_ascii=False, indent=1)
    assert data["passed"] == 13 and data["total"] == 19


def test_pilot_makes_the_choices_itself(state):
    """觸發的目標、付費時的選牌都問駕駛，沒有一項記成 Forge AI 代選。放行代選（strict 是 false）用假的 Forge 測，見 test_combo.py。"""
    data, _ = state
    assert {c["name"]: c["forge_chose"] for c in data["combos"] if c["forge_chose"]} == {}


def test_result_uses_what_forge_observed(state):
    data, out = state
    by = {c["name"]: c for c in data["combos"]}
    assert [c["observed"] for c in by["bolt-claims-too-much"]["claims"]] == [3]
    assert [c["observed"] for c in by["growth-attack"]["claims"]] == [5, 5]  # 力量只在這個回合是 5，回合中的盤面也算
    assert "trigger_choices" in by["trigger-target-not-chosen"]["detail"]
    assert "Lightning Bolt of Doom" in by["no-such-card"]["detail"]
    # 每次試打的紀錄跟訓練檔同一個格式，讀得回來
    run = records.read_game(out / "trials" / by["bolt"]["record"])
    assert [d["answer"]["action"] for d in run["decisions"]][0].startswith("a")


def test_payment_the_script_got_wrong_is_repaired(state):
    by = {c["name"]: c for c in state[0]["combos"]}
    mine = [s for s in by["payment-repaired"]["steps"] if not s["auto"]]
    assert [s["status"] for s in mine[:2]] == ["retry", "ok"] and mine[1]["pay_fixed"]["pay"], mine


@feature("cli.combo_check")
def test_forge_is_reopened_after_it_dies(forge_env, monkeypatch):
    """打到一半 Forge 行程死掉：那一個記成失敗，重開之後下一個照樣打得完。"""
    env, tmp = forge_env
    opened, real = [], combo.open_runner
    monkeypatch.setattr(combo, "open_runner", lambda *a, **kw: opened.append(real(*a, **kw)) or opened[-1])

    class Killer(combo.ScriptBackend):
        def decide(self, req):
            opened[-1].proc.kill()
            return super().decide(req)

    bolt = COMBOS[0]
    job = combo.parse_job({"schema": schemas.COMBO_JOB, "combos": [{**bolt, "name": n} for n in ("before", "dies", "after")]}, tmp, out="again")
    data = combo.check_combos(job, env, lambda c: (Killer if c.name == "dies" else combo.ScriptBackend)(c.steps),
                              cache_dir=tmp / "cache", log=lambda s: None)
    assert [c["reason"] for c in data["combos"]] == [None, "error", None] and len(opened) == 2
