"""法術力怎麼付由駕駛寫在 pay 裡，Forge 只照著付（docs/agent-pilot.md 3.3 節）。

每個情境都由 StrictAgent 把關：橫置哪張地、產什麼顏色、用池裡哪一點、付不付生命，只要是 Forge AI 挑的就失敗。
"""

import pytest
from featuremark import feature
from rulestable import ScenarioError, scenario


@scenario("CR 601.2g", "CR 601.2h")
@feature("pilot.mana")
def test_pay_keeps_the_island_untapped(table):
    """Lightning Bolt 用山脈付，Island 留著；Island 產不出紅色要退回。"""
    t = table(me={"battlefield": ["Island", "Mountain", "Mountain"], "hand": ["Lightning Bolt"]}, opp={})
    t.me.play("Lightning Bolt", targets=["opp"], mana=["Island:R"], refuses="不能產生 R")
    t.me.play("Lightning Bolt", targets=["opp"], mana=["Mountain:R"])
    assert t.me.tapped == ["Mountain"]
    t.resolve()
    assert t.opp.life == 17


@scenario("CR 605.1a", "Karplusan Forest 的規則敘述")
@feature("pilot.mana")
def test_pain_land_ability_follows_the_color(table):
    """Karplusan Forest 產 {C} 不痛、產 {G} 受 1 點傷害：駕駛寫 G 就是選了會痛的那個異能。"""
    t = table(me={"battlefield": ["Karplusan Forest", "Karplusan Forest"], "hand": ["Llanowar Elves", "Ornithopter", "Memnite"]}, opp={})
    t.me.play("Llanowar Elves", mana=["Karplusan Forest:G"])
    t.resolve()
    assert t.me.life == 19


@scenario("CR 106.4", "Dark Ritual 的規則敘述")
@feature("pilot.mana")
def test_pool_mana_is_spent_as_written(table):
    """Dark Ritual 產的 {B}{B}{B} 留在池裡；Hypnotic Specter 用池裡的三點付，地都不動。"""
    t = table(me={"battlefield": ["Swamp", "Swamp"], "hand": ["Dark Ritual", "Hypnotic Specter"]}, opp={})
    t.me.play("Dark Ritual", mana=["Swamp:B"])
    t.resolve()
    assert t.question["state"]["you"]["mana_pool_colors"] == "BBB"
    with pytest.raises(ScenarioError, match="不夠付"):
        t.me.play("Hypnotic Specter", mana=["pool:B", "pool:B"])
    assert t.question["state"]["you"]["mana_pool_colors"] == "BBB"
    t.me.play("Hypnotic Specter", mana=["pool:B", "pool:B", "pool:B"])
    assert t.me.tapped == ["Swamp"]
    t.resolve()
    assert "Hypnotic Specter" in t.me.battlefield


@scenario("CR 107.4f", "Gitaxian Probe 的規則敘述")
@feature("pilot.mana")
def test_phyrexian_mana_paid_with_life(table):
    """Gitaxian Probe 的 {U/P} 用 2 點生命付，手上的 Island 不用上。"""
    t = table(me={"battlefield": ["Island"], "hand": ["Gitaxian Probe"]}, opp={})
    t.me.play("Gitaxian Probe", targets=["opp"], mana=["life"])
    assert t.me.life == 18 and not t.me.tapped


@scenario("CR 601.2h")
@feature("pilot.mana")
def test_wrong_payment_is_rolled_back(table):
    """多列一張地或少付：回答當下就退回重問，地不會被橫置；改對了再打一次。"""
    t = table(me={"battlefield": ["Forest", "Forest", "Forest"], "hand": ["Grizzly Bears"]}, opp={})
    t.me.play("Grizzly Bears", mana=["Forest:G", "Forest:G", "Forest:G"], refuses="多列")
    assert not t.me.tapped and t.me.hand == ["Grizzly Bears"]
    t.me.play("Grizzly Bears", mana=["Forest:G", "Forest:G"])
    assert len(t.me.tapped) == 2


@scenario("CR 601.2f", "Cunning Nightbonder 的規則敘述", "Thalia, Guardian of Thraben 的規則敘述")
@feature("pilot.mana")
def test_listed_cost_is_what_forge_charges(table):
    """減費、加費都反映在題目的費用上：照寫的付就過，照牌面多付會被退回，原因寫的是實際費用。"""
    t = table(me={"battlefield": ["Cunning Nightbonder", "Island", "Island"], "hand": ["Omen of the Sea"]}, opp={})
    (a,) = t.me.actions("Omen of the Sea")
    assert (a["cost"], a["printed_cost"]) == ("{U}", "{1}{U}")
    t.me.play("Omen of the Sea", mana=["Island:U", "Island:U"], refuses=r"只要付 \{U\}")
    t.me.play("Omen of the Sea", mana=["Island:U"])
    assert t.me.tapped == ["Island"]

    t = table(me={"battlefield": ["Thalia, Guardian of Thraben", "Mountain", "Mountain"], "hand": ["Lightning Bolt"]}, opp={})
    (a,) = t.me.actions("Lightning Bolt")
    assert (a["cost"], a["printed_cost"]) == ("{1}{R}", "{R}")
    t.me.play("Lightning Bolt", targets=["opp"], mana=["Mountain:R", "Mountain:R"])

    # 召集要不要橫置是駕駛的選擇，不先扣；沒有變動時不多寫牌面費用
    t = table(me={"battlefield": ["Grizzly Bears"] * 3 + ["Forest"] * 4, "hand": ["Siege Wurm"]}, opp={})
    (a,) = t.me.actions("Siege Wurm")
    assert a["cost"] == "{5}{G}{G}" and "printed_cost" not in a


@scenario("CR 601.2h", "Light Up the Stage 的規則敘述")
@feature("pilot.mana")
def test_card_cast_from_exile_is_paid_once(table):
    """Light Up the Stage 放逐的 Play with Fire 用一座山脈付：付完後 Forge 另外結算的 {0} 不能再拿明細去付，
    也不能誤報「沒有成功執行」。"""
    t = table(me={"battlefield": ["Mountain"] * 4, "hand": ["Light Up the Stage"],
                  "library": ["Play with Fire"] + ["Plains"] * 6}, opp={})
    t.me.play("Light Up the Stage", text=r"\{2\}\{R\}", mana=["Mountain:R"] * 3)
    t.resolve()
    t.me.play("Play with Fire", text=r"scry 1\. by Light Up the Stage \(\d+\) \{R\}", targets=["opp"], mana=["Mountain:R"])
    assert t.me.tapped == ["Mountain"] * 4
    t.resolve()
    assert t.opp.life == 18
    assert not [x for x in t.question.get("recent", []) if "沒有成功執行" in x]


@scenario("CR 603.3c", "CR 118.3", "Bloodthirsty Adversary 的規則敘述")
@feature("pilot.mana")
def test_pay_any_number_of_times(table):
    """「付 {2}{R} 任意次」結算時才問：駕駛寫付一次、用哪三座山，Forge AI 不會改成付得起的最多次。
    之後複製哪張、要不要施放、目標也都問駕駛。"""
    t = table(me={"battlefield": ["Mountain"] * 8, "hand": ["Bloodthirsty Adversary"], "graveyard": ["Shock"]}, opp={})
    t.me.play("Bloodthirsty Adversary", mana=["Mountain:R"] * 2)
    t.resolve()
    t.me.accept(True)
    assert t.question["x"] == [0, 1, 2] and t.question["pay_cost"] == "{2}{R}"
    t.me.trigger("Bloodthirsty Adversary", x=2, mana=["Mountain:R"] * 3, refuses="不夠付")
    t.me.trigger("Bloodthirsty Adversary", x=1, mana=["Mountain:R"] * 3)
    assert t.me.tapped == ["Mountain"] * 5
    t.me.trigger("Bloodthirsty Adversary", targets=[["graveyard:Shock"]])
    t.resolve()
    t.me.choose("Shock")
    t.me.accept(True)
    t.me.trigger("Shock", targets=["opp"])
    t.resolve()
    assert t.opp.life == 18
    assert t.me.card("Bloodthirsty Adversary")["power"] == 3


@scenario("CR 603.3c", "Bloodthirsty Adversary 的規則敘述")
@feature("pilot.mana")
def test_pay_zero_times(table):
    """付 0 次：pay 要給 []，地都不動，沒有 +1/+1 指示物。"""
    t = table(me={"battlefield": ["Mountain"] * 5, "hand": ["Bloodthirsty Adversary"], "graveyard": ["Shock"]}, opp={})
    t.me.play("Bloodthirsty Adversary", mana=["Mountain:R"] * 2)
    t.resolve()
    t.me.accept(True)
    t.me.trigger("Bloodthirsty Adversary", x=0, mana=["Mountain:R"], refuses="pay 要給")
    t.me.trigger("Bloodthirsty Adversary", x=0, mana=[])
    assert t.me.tapped == ["Mountain"] * 2
    assert t.me.card("Bloodthirsty Adversary")["power"] == 2


@scenario("CR 702.21a")
@feature("pilot.mana")
def test_ward_is_paid_as_written(table):
    """對手的守護 {2}：要不要付、用哪兩座山付都由駕駛決定。"""
    t = table(me={"battlefield": ["Mountain"] * 3, "hand": ["Shock"]}, opp={"battlefield": ["Waterfall Aerialist"]})
    t.me.play("Shock", targets=["opp:Waterfall Aerialist"], mana=["Mountain:R"])
    t.resolve()
    assert t.question["pay_cost"] == "{2}" and "Ward" in t.question["prompt"]
    t.me.pick("支付", mana=["Mountain:R"], refuses="不夠付")
    assert len(t.me.tapped) == 1
    t.me.pick("支付", mana=["Mountain:R"] * 2)
    assert t.me.tapped == ["Mountain"] * 3
    t.resolve()
    assert "Waterfall Aerialist" not in t.board.names(1)


@scenario("CR 601.2")
@feature("pilot.mana")
@pytest.mark.parametrize("spell,lands,targets,payment", [
    ("Gitaxian Probe", ["Island"], ["opp"], ["life", "Island:U"]),
    ("Llanowar Elves", ["Karplusan Forest", "Forest"], [], ["Karplusan Forest:G", "Forest:G"]),
])
def test_failed_payment_never_spends_life(table, spell, lands, targets, payment):
    t = table(me={"battlefield": lands, "hand": [spell]}, opp={})
    with pytest.raises(ScenarioError, match="多列"):
        t.me.play(spell, targets=targets, mana=payment)
    assert t.me.life == 20 and not t.me.tapped and t.me.hand == [spell]
    t.me.play(spell, targets=targets, mana=payment[:1])
    assert t.me.life == (18 if spell == "Gitaxian Probe" else 19)


@scenario("CR 118", "Bloodthirsty Adversary 的規則敘述")
@feature("pilot.mana")
def test_trigger_overpayment_is_retried_before_commit(table):
    t = table(me={"battlefield": ["Mountain"] * 8, "hand": ["Bloodthirsty Adversary"],
                  "graveyard": ["Shock"]}, opp={})
    t.me.play("Bloodthirsty Adversary", mana=["Mountain:R"] * 2)
    t.resolve()
    t.me.accept(True)
    t.me.trigger("Bloodthirsty Adversary", x=1, mana=["Mountain:R"] * 4, refuses="多列")
    assert len(t.me.tapped) == 2
    t.me.trigger("Bloodthirsty Adversary", x=1, mana=["Mountain:R"] * 3)
    assert len(t.me.tapped) == 5


@scenario("CR 601.2")
@feature("pilot.mana")
def test_malformed_model_payment_is_retried_not_delegated(table):
    t = table(me={"battlefield": ["Mountain"], "hand": ["Shock"]}, opp={})
    t.answer({"payment_error": "pay 格式錯誤"})
    assert t.outcome["status"] == "retry" and not t.me.tapped
    t.me.play("Shock", targets=["opp"], mana=["Mountain:R"])
    t.resolve()
    assert t.opp.life == 18


@scenario("CR 118", "Bloodthirsty Adversary 的規則敘述")
@feature("pilot.mana")
def test_more_than_twenty_payments(table):
    t = table(me={"battlefield": ["Mountain"] * 65, "hand": ["Bloodthirsty Adversary"], "graveyard": ["Shock"]}, opp={})
    t.me.play("Bloodthirsty Adversary", mana=["Mountain:R"] * 2)
    t.resolve()
    t.me.accept(True)
    if t.question["kind"] == "priority" and t.board.stack:
        t.resolve()
    assert t.question.get("x") == list(range(22)), (t.question["kind"], t.board.stack, t.question.get("recent"), t.question.get("x"))
    t.me.trigger("Bloodthirsty Adversary", x=21, mana=["Mountain:R"] * 63)
    assert len(t.me.tapped) == 65


@scenario("CR 702.21a", "Graveyard Trespasser 的規則敘述")
@feature("pilot.mana")
def test_ward_discard_uses_pilot_choice(table):
    t = table(me={"battlefield": ["Mountain"], "hand": ["Shock", "Forest", "Lightning Bolt"]},
              opp={"battlefield": ["Graveyard Trespasser"]})
    t.me.play("Shock", targets=["opp:Graveyard Trespasser"], mana=["Mountain:R"])
    t.resolve()
    t.me.pick("支付")
    t.me.choose("Lightning Bolt", kind="discard")
    assert t.me.hand == ["Forest"]


@scenario("CR 601.2h", "CR 107.4b")
@feature("pilot.mana")
def test_underpaying_generic_is_refused_when_answering(table):
    """{1}{R} 只寫一座山：回答當下就退回並提醒通用 {1} 也要一個來源，不會先說 ok 再到施放時失敗。"""
    t = table(me={"battlefield": ["Mountain", "Mountain"], "hand": ["Lightning Strike"]}, opp={})
    t.me.play("Lightning Strike", targets=["opp"], mana=["Mountain:R"], refuses="每一點通用")
    assert not t.me.tapped
    t.me.play("Lightning Strike", targets=["opp"], mana=["Mountain:R", "Mountain:R"])
    t.resolve()
    assert t.opp.life == 17
