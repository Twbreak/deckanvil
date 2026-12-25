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
    之後要不要施放、目標也都問駕駛（「最多一個目標」可以不選，照問；複製哪張只有 Shock 一種答案，不問）。"""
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


def _twice(t, name, pay, targets=()):
    """同一題連續兩次交出一樣的錯付款：第一次退回，第二次是最後一次。"""
    action = {"action": t.me.actions(name)[0]["id"], "targets": list(targets), "pay": pay}
    t.answer(action)
    assert t.outcome["status"] == "retry" and "pay_fixed" not in t.outcome
    t.answer({**action, "action": t.me.actions(name)[0]["id"]})
    return t.outcome


@scenario("CR 601.2h")
@feature("pilot.pay_repair")
def test_last_wrong_payment_is_completed(table):
    """重問後還是少付：照駕駛寫的山脈付，不夠的補沒有代價的地；Island 和會痛的 Karplusan Forest 不動。"""
    t = table(me={"battlefield": ["Island", "Karplusan Forest", "Forest", "Mountain"], "hand": ["Grizzly Bears"]}, opp={})
    mountain = t.me.card("Mountain")["id"]
    out = _twice(t, "Grizzly Bears", [f"{mountain}:R"])
    assert out["status"] == "ok" and "不夠付" in out["pay_fixed"]["reason"]
    assert sorted(t.me.tapped) == ["Forest", "Mountain"] and t.me.life == 20
    assert "Grizzly Bears" in t.board.stack


@scenario("CR 601.2h")
@feature("pilot.pay_repair")
def test_unreadable_payment_is_completed(table):
    """付款格式錯（payment_error）、多列、橫置過的都一樣：最後一次補成剛好付清，出的牌還是駕駛選的那張。"""
    t = table(me={"battlefield": ["Forest"] * 3, "hand": ["Grizzly Bears"]}, opp={})
    action = {"action": t.me.actions("Grizzly Bears")[0]["id"], "pay": ["Forest"], "payment_error": "pay 的每一項要寫成「牌的 id:顏色」"}
    t.answer(action)
    assert t.outcome["status"] == "retry"
    t.answer(action)
    assert t.outcome["status"] == "ok" and len(t.outcome["pay_fixed"]["pay"]) == 2 and len(t.me.tapped) == 2


@scenario("CR 107.4f", "CR 601.2h")
@feature("pilot.pay_repair")
def test_repair_never_pays_life_or_sacrifices_unasked(table):
    """只有付生命或犧牲來源（Lotus Petal、寶藏）才付得清：不替駕駛決定，照舊交給 Forge AI；駕駛自己寫了 life 就照用。"""
    t = table(me={"battlefield": ["Lotus Petal"], "hand": ["Shock"]}, opp={})
    assert _twice(t, "Shock", [], [["p1"]])["status"] == "fallback" and "Lotus Petal" in t.me.battlefield
    t = table(me={"battlefield": ["Mountain", "Island"], "hand": ["Gitaxian Probe"]}, opp={})
    mountain = t.me.card("Mountain")["id"]
    out = _twice(t, "Gitaxian Probe", ["life", f"{mountain}:R"], [["p1"]])
    assert out["status"] == "ok" and out["pay_fixed"]["pay"] == ["life"] and t.me.life == 18 and not t.me.tapped


@scenario("CR 702.21a", "CR 118.12")
@feature("pilot.pay_repair")
def test_ward_payment_is_completed(table):
    """守護選了支付但寫錯兩次：付得起就補成付得清的，咒語不會因此被反擊。"""
    t = table(me={"battlefield": ["Mountain"] * 3, "hand": ["Shock"]}, opp={"battlefield": ["Waterfall Aerialist"]})
    t.me.play("Shock", targets=["opp:Waterfall Aerialist"], mana=["Mountain:R"])
    t.resolve()
    t.me.pick("支付", mana=["Mountain:R"], refuses="不夠付")
    t.me.pick("支付", mana=["Mountain:R"])
    assert t.outcome["pay_fixed"] and len(t.me.tapped) == 3


@scenario("Secluded Courtyard 的規則敘述")
@feature("pilot.mana")
def test_restricted_mana_is_marked(table):
    """Secluded Courtyard 的彩色只能用在選的類別：法術力來源標出哪些顏色有限制、限制是什麼、選了哪個類別。"""
    t = table(me={"battlefield": ["Mountain", "Goblin Piker"], "hand": ["Secluded Courtyard", "Shock"]}, opp={})
    t.answer({"action": t.me.actions("Secluded Courtyard")[0]["id"]})
    t.me.pick("Goblin")
    limit = {m["name"]: m.get("limit") for m in t.question["mana_sources"]}
    assert limit["Mountain"] is None
    court = limit["Secluded Courtyard"]
    assert "C" not in court["colors"] and "R" in court["colors"] and court["chosen"] == "Goblin"
    assert court["text"].startswith("Spend this mana only to cast a creature spell")


@scenario("CR 106.4", "CR 601.2g", "Priest of Titania 的規則敘述")
@feature("pilot.mana")
def test_source_whose_amount_depends_on_the_board(table):
    """Priest of Titania 每有一個精靈就多產一點 {G}：題目寫出現在能產幾點，明細只寫一次就付清 {1}{G}，
    剩的兩點留在池裡，再付第二隻。"""
    t = table(me={"battlefield": ["Priest of Titania", "Llanowar Elves", "Elvish Mystic", "Forest"],
                  "hand": ["Grizzly Bears", "Runeclaw Bear"]}, opp={"battlefield": ["Fyndhorn Elves"]})
    sources = {s["name"]: s for s in t.question["mana_sources"]}
    assert sources["Priest of Titania"]["amounts"] == {"G": 4}  # 雙方的精靈都算
    assert "amounts" not in sources["Forest"] and "amounts" not in sources["Llanowar Elves"]
    t.me.play("Grizzly Bears", mana=["Forest:G", "Priest of Titania:G", "Llanowar Elves:G"], refuses="多列")
    assert t.me.tapped == []
    t.me.play("Grizzly Bears", mana=["Priest of Titania:G"])
    assert t.me.tapped == ["Priest of Titania"]
    t.resolve()
    assert "Grizzly Bears" in t.me.battlefield and t.question["state"]["you"]["mana_pool_colors"] == "GG"
    t.me.play("Runeclaw Bear", mana=["pool:G", "pool:G"])
    t.resolve()
    assert "Runeclaw Bear" in t.me.battlefield and t.me.tapped == ["Priest of Titania"]


@scenario("CR 601.2h", "Priest of Titania 的規則敘述")
@feature("pilot.mana")
def test_variable_amount_that_is_too_small_is_refused(table):
    """只有 Priest of Titania 自己一個精靈時只產一點，付不了 {1}{G}；退回時什麼都沒橫置，補一座樹林就付得清。"""
    t = table(me={"battlefield": ["Priest of Titania", "Forest"], "hand": ["Grizzly Bears"]}, opp={})
    assert "amounts" not in next(s for s in t.question["mana_sources"] if s["name"] == "Priest of Titania")
    t.me.play("Grizzly Bears", mana=["Priest of Titania:G"], refuses="不夠付")
    assert t.me.tapped == []
    t.me.play("Grizzly Bears", mana=["Priest of Titania:G", "Forest:G"])
    assert t.me.tapped == ["Forest", "Priest of Titania"]


@scenario("CR 106.4", "Sol Ring 的規則敘述")
@feature("pilot.mana")
def test_fixed_amount_is_listed(table):
    """Sol Ring 固定產兩點，也寫在題目裡；明細寫一次就付清 {2}。"""
    t = table(me={"battlefield": ["Sol Ring"], "hand": ["Mind Stone"]}, opp={})
    assert next(s for s in t.question["mana_sources"] if s["name"] == "Sol Ring")["amounts"] == {"C": 2}
    t.me.play("Mind Stone", mana=["Sol Ring:C"])
    t.resolve()
    assert "Mind Stone" in t.me.battlefield


@scenario("CR 702.178a", "Howlsquad Heavy 的規則敘述")
@feature("pilot.mana")
def test_howlsquad_heavy_pays_at_max_speed(table):
    """速度 4 時 Howlsquad Heavy 每有一個哥布林就產一點 {R}：三個哥布林付得出 {2}{R}；速度不到 4 就不是法術力來源。"""
    side = {"battlefield": ["Howlsquad Heavy", "Raging Goblin", "Raging Goblin", "Mountain"], "hand": ["Gray Ogre", "Shock"]}
    t = table(me=side | {"speed": 4}, opp={})
    assert [(s["name"], s.get("amounts")) for s in t.question["mana_sources"]] == [("Howlsquad Heavy", {"R": 3}), ("Mountain", None)]
    t.me.play("Gray Ogre", mana=["Howlsquad Heavy:R"])
    assert t.me.tapped == ["Howlsquad Heavy"]
    t.resolve()
    assert "Gray Ogre" in t.me.battlefield

    t = table(me=side | {"speed": 3}, opp={})
    assert [s["name"] for s in t.question["mana_sources"]] == ["Mountain"]


def sources(t) -> dict[str, str]:
    """題目列的法術力來源：牌名 → 現在能付的顏色。"""
    return {s["name"]: s["colors"] for s in t.question["mana_sources"]}


@scenario("CR 602.5b", "Gloomlake Verge 的規則敘述")
@feature("pilot.mana")
def test_only_colors_that_can_pay_now_are_listed(table):
    """Gloomlake Verge 要控制海島或沼澤才能產 {B}：沒有時只列 U，寫 B 退回；旁邊有 Island 就兩色都列。"""
    t = table(me={"battlefield": ["Gloomlake Verge", "Forest"], "hand": ["Fatal Push", "Opt"]}, opp={"battlefield": ["Grizzly Bears"]})
    assert sources(t) == {"Gloomlake Verge": "U", "Forest": "G"}
    t.me.play("Opt", mana=["Gloomlake Verge:B"], refuses="現在不能產生 B")
    t = table(me={"battlefield": ["Gloomlake Verge", "Island"], "hand": ["Fatal Push"]}, opp={"battlefield": ["Grizzly Bears"]})
    assert sources(t)["Gloomlake Verge"] == "UB"
    t.me.play("Fatal Push", targets=["Grizzly Bears"], mana=["Gloomlake Verge:B"])


@scenario("CR 302.6", "CR 605.1a")
@feature("pilot.mana")
def test_summoning_sick_creature_is_not_a_source(table):
    """剛進場的 Llanowar Elves 還不能橫置產法術力：不列，寫了也在回答當下退回，說是召喚失調。"""
    t = table(me={"battlefield": ["Forest"] * 3, "hand": ["Llanowar Elves", "Grizzly Bears"]}, opp={})
    t.me.play("Llanowar Elves")
    t.resolve()
    assert "Llanowar Elves" not in sources(t)
    t.me.play("Grizzly Bears", mana=["Forest:G", "Llanowar Elves:G"], refuses="召喚失調")
    assert t.me.hand == ["Grizzly Bears"] and len(t.me.tapped) == 1
    t.me.play("Grizzly Bears", mana=["Forest:G", "Forest:G"])


@scenario("CR 106.1", "Flooded Grove 的規則敘述")
@feature("pilot.cost_choices")
def test_filter_land_is_activated_first(table):
    """Flooded Grove 的 {G}{G} 要先付 {G/U}：來源只列 C，過濾的異能列成動作，產的兩點留在池裡付 Kalonian Tusker。"""
    t = table(me={"battlefield": ["Flooded Grove", "Island"], "hand": ["Kalonian Tusker"]}, opp={})
    assert sources(t)["Flooded Grove"] == "C"
    t.me.make_mana("Flooded Grove", mana=["Island:U"])
    while t.question["kind"] == "effect_options":
        t.me.pick("綠")
    assert t.question["state"]["you"]["mana_pool_colors"] == "GG"
    t.me.play("Kalonian Tusker", mana=["pool:G", "pool:G"])


@scenario("CR 605.1a", "Springleaf Drum 的規則敘述")
@feature("pilot.cost_choices")
def test_drum_is_activated_first(table):
    """Springleaf Drum 要橫置一個生物：不列在來源，列成動作，橫置哪一個由駕駛選。"""
    t = table(me={"battlefield": ["Springleaf Drum", "Memnite", "Ornithopter"], "hand": ["Opt"]}, opp={})
    assert "Springleaf Drum" not in sources(t)
    t.me.make_mana("Springleaf Drum")
    t.me.choose("Ornithopter", kind="effect")
    t.me.pick("藍")
    t.me.play("Opt", mana=["pool:U"])
    assert t.me.tapped == ["Ornithopter", "Springleaf Drum"]


@scenario("CR 106.1", "Simic Growth Chamber 的規則敘述")
@feature("pilot.mana")
def test_bounce_land_makes_both_colors_at_once(table):
    """Simic Growth Chamber 一次產 {G}{U}：寫一次就付清 Coiling Oracle；只付 {U} 時多的 {G} 留在池裡。"""
    t = table(me={"battlefield": ["Simic Growth Chamber"], "hand": ["Coiling Oracle"]}, opp={})
    (s,) = t.question["mana_sources"]
    assert (s["colors"], s["together"]) == ("UG", "GU") and "amounts" not in s
    t.me.play("Coiling Oracle", mana=["Simic Growth Chamber:G"])
    assert t.me.tapped == ["Simic Growth Chamber"]
    t = table(me={"battlefield": ["Simic Growth Chamber", "Grizzly Bears"], "hand": ["Opt", "Giant Growth"]}, opp={})
    t.me.play("Opt", mana=["Simic Growth Chamber:G"])
    assert t.question["state"]["you"]["mana_pool_colors"] == "G"


@scenario("CR 118.3", "Gemstone Mine 的規則敘述")
@feature("pilot.mana")
def test_land_that_removes_its_own_counter(table):
    """Gemstone Mine 拿掉自己的指示物產法術力：不用選別的牌，照樣寫在 pay 裡。"""
    t = table(me={"battlefield": ["Forest"], "hand": ["Gemstone Mine", "Opt"]}, opp={})
    t.me.play("Gemstone Mine")
    assert sources(t)["Gemstone Mine"] == "WUBRG"
    t.me.play("Opt", mana=["Gemstone Mine:U"])
    assert t.me.tapped == ["Gemstone Mine"]


@scenario("CR 715.3a", "Hearth Elemental 的規則敘述", "Thalia, Guardian of Thraben 的規則敘述")
@feature("pilot.mana")
def test_adventure_costs_are_its_own(table):
    """歷險那一半的費用不套用生物那一半的減費；Thalia 對它加 {1}，對生物那一半不加。"""
    t = table(me={"battlefield": ["Mountain"] * 6, "graveyard": ["Opt", "Shock"], "hand": ["Hearth Elemental"]}, opp={})
    cost = {a["cost"] for a in t.me.actions("Hearth Elemental")}
    assert cost == {"{3}{R}", "{1}{R}"}
    (stoke,) = [a for a in t.me.actions("Hearth Elemental") if a["cost"] == "{1}{R}"]
    pay = t.me._mana(["Mountain:R", "Mountain:R"])
    t.me._answer({"action": stoke["id"], "pay": pay[:1]}, "不夠付")
    t.me._answer({"action": stoke["id"], "pay": pay}, None)
    assert t.board.stack == ["Stoke Genius"] and len(t.me.tapped) == 2
    t = table(me={"battlefield": ["Island"] * 3, "hand": ["Picklock Prankster"]},
              opp={"battlefield": ["Thalia, Guardian of Thraben"]})
    assert {a["cost"] for a in t.me.actions("Picklock Prankster")} == {"{1}{U}", "{2}{U}"}


@scenario("CR 702.51a", "Stoke the Flames 的規則敘述")
@feature("pilot.mana")
def test_convoke_is_checked_before_casting(table):
    """召集也在回答當下試付：橫置 Memnite 付一點，少付就退回；不能召集的咒語寫了生物，說它不是法術力來源。"""
    t = table(me={"battlefield": ["Mountain"] * 3 + ["Memnite"], "hand": ["Stoke the Flames", "Shock"]}, opp={})
    t.me.play("Shock", targets=["opp"], mana=["Memnite:R"], refuses="不是法術力來源")
    t.me.play("Shock", targets=["opp"], mana=["Mountain:R"])
    t = table(me={"battlefield": ["Mountain"] * 3 + ["Memnite"], "hand": ["Stoke the Flames"]}, opp={})
    t.me.play("Stoke the Flames", targets=["opp"], mana=["Mountain:R", "Mountain:R", "Memnite:C"], refuses="不夠付")
    assert not t.me.tapped
    t.me.play("Stoke the Flames", targets=["opp"], mana=["Mountain:R", "Mountain:R", "Mountain:R", "Memnite:C"])
    assert len(t.me.tapped) == 4


@scenario("CR 106.6", "Tablet of Discovery 的規則敘述")
@feature("pilot.mana")
def test_source_that_makes_more_for_some_spells(table):
    """Tablet of Discovery 產 {R}，施放瞬間和法術時可以產 {R}{R}：寫一次就付清 {R}{R} 的法術；付生物還是一點。"""
    t = table(me={"battlefield": ["Tablet of Discovery", "Mountain"], "hand": ["Pyroclasm", "Gray Ogre", "Goblin Piker"]}, opp={})
    bonus = next(s for s in t.question["mana_sources"] if s["name"] == "Tablet of Discovery")["bonus"]
    assert (bonus["color"], bonus["amount"]) == ("R", 2) and "instant and sorcery" in bonus["text"]
    t.me.play("Goblin Piker", mana=["Tablet of Discovery:R"], refuses="不夠付")
    t.me.play("Pyroclasm", mana=["Tablet of Discovery:R"])
    assert t.me.tapped == ["Tablet of Discovery"]
    t = table(me={"battlefield": ["Tablet of Discovery", "Mountain"], "hand": ["Pyroclasm"]}, opp={})
    t.me.play("Pyroclasm", mana=["Tablet of Discovery:R", "Mountain:R"])
    assert t.question.get("state", {}).get("you", {}).get("mana_pool_colors") is None and len(t.me.tapped) == 2


@scenario("CR 106.1b", "Gemstone Caverns 的規則敘述")
@feature("pilot.mana")
def test_color_written_in_pay_reaches_the_sub_ability(table):
    """Gemstone Caverns 有幸運指示物時產任意一色：寫 R 就產 {R}；沒有指示物只列 C。"""
    t = table(me={"battlefield": ["Gemstone Caverns|Counters:LUCK=1", "Mountain"], "hand": ["Shock"]}, opp={})
    assert sources(t)["Gemstone Caverns"] == "WUBRG"
    t.me.play("Shock", targets=["opp"], mana=["Gemstone Caverns:R"])
    t = table(me={"battlefield": ["Gemstone Caverns", "Mountain"], "hand": ["Shock"]}, opp={})
    assert sources(t)["Gemstone Caverns"] == "C"


@scenario("CR 601.2h")
@feature("pilot.pay_repair")
@pytest.mark.parametrize("second", ["pay", "target"])
def test_unrepairable_payment_goes_to_forge_ai(table, second):
    """付款錯兩次又補不出來（只剩要犧牲的 Lotus Petal），或第一次付款錯、第二次目標錯：交給 Forge AI 決定這一手，不是讓過。
    Forge AI 手上有地就會下地，讓過的話地會留在手上。"""
    t = table(me={"battlefield": ["Lotus Petal"], "hand": ["Shock", "Mountain"]}, opp={}, forge_may=("chooseSpellAbilityToPlay",))
    wrong = {"action": t.me.actions("Shock")[0]["id"], "targets": [["p1"]], "pay": []}
    t.answer(wrong)
    assert t.outcome["status"] == "retry" and "不夠付" in t.outcome["error"]
    t.answer(wrong if second == "pay" else wrong | {"targets": [["p9"]]})
    assert t.outcome["status"] == "fallback"
    assert "Mountain" in t.me.battlefield


@scenario("CR 605.1a", "Chromatic Star 的規則敘述", "Chromatic Sphere 的規則敘述", "Terrarion 的規則敘述")
@feature("pilot.cost_choices")
@pytest.mark.parametrize("card", ["Chromatic Star", "Chromatic Sphere", "Terrarion"])
def test_mana_ability_that_draws_is_still_offered(table, card):
    """只剩「付法術力、犧牲自己換顏色」的異能時照樣問：犧牲掉會抽牌，不只是換顏色。"""
    t = table(me={"battlefield": [card, "Mountain", "Mountain"]}, opp={})
    if card == "Terrarion":  # 橫置進場，擺盤面時已經重置
        assert t.me.card(card)["tapped"] is False
    (a,) = t.me.actions()
    assert a["name"] == card
    t.answer({"action": a["id"], "pay": t.me._mana(["Mountain:R"] * (2 if card == "Terrarion" else 1))})
    while t.question["kind"] == "effect_options":
        t.me.pick("藍")
    assert card in t.me.graveyard


@scenario("CR 605.1a", "Dimir Signet 的規則敘述", "Flooded Grove 的規則敘述")
@feature("pilot.cost_choices")
def test_plain_filtering_alone_is_not_offered(table):
    """只剩單純換顏色的（過濾地、Signet）：沒有東西可以付，不問。"""
    t = table(me={"battlefield": ["Dimir Signet", "Flooded Grove", "Island"]}, opp={})
    assert t.me.actions() == []


def _harmonize(t, mana, power, creature=None):
    """從墳墓場施放 Winternight Stories，付款照原價寫；之後才問要橫置力量多少的生物。"""
    (a,) = t.me.actions("Winternight Stories")
    assert a["cost"] == "{4}{U}"
    t.answer({"action": a["id"], "pay": t.me._mana(mana)})
    assert t.outcome["status"] == "ok", t.outcome
    for _ in range(4):
        if t.waiting != "pilot" or t.question["kind"] == "priority":
            break
        if t.question["kind"] == "number":  # 先問力量，再問要不要橫置（付 0 或 1 次）
            t.me.number(power if "power" in t.question["prompt"] else int(power > 0))
        else:
            t.me.choose(creature)


@scenario("CR 702.180a", "CR 601.2f", "CR 601.2h", "Winternight Stories 的規則敘述")
@feature("pilot.mana")
def test_harmonize_reduction_after_paying_was_written(table):
    """Harmonize 寫好付款之後才選要橫置的生物：費用變少，用不到的地不橫置，會付生命的來源先省下來。"""
    t = table(me={"battlefield": ["Hill Giant", "Mana Confluence", "Island", "Island", "Island", "Island"],
                  "graveyard": ["Winternight Stories"]}, opp={})
    _harmonize(t, ["Mana Confluence:U"] + ["Island:U"] * 4, 3, "Hill Giant")
    assert t.board.stack == ["Winternight Stories"]
    assert t.me.tapped == ["Hill Giant", "Island", "Island"] and t.me.life == 20
    assert not [x for x in t.question.get("recent", []) if "沒有成功執行" in x]


@scenario("CR 702.180a", "CR 601.2h", "Winternight Stories 的規則敘述")
@feature("pilot.mana")
def test_harmonize_tapping_a_creature_written_in_pay(table):
    """要橫置減費的生物自己也寫在 pay 裡（Llanowar Elves）：它只能用一次，其他來源付得清就照樣施放。"""
    t = table(me={"battlefield": ["Llanowar Elves", "Island", "Island", "Island", "Island"],
                  "graveyard": ["Winternight Stories"]}, opp={})
    _harmonize(t, ["Llanowar Elves:G"] + ["Island:U"] * 4, 1, "Llanowar Elves")
    assert t.board.stack == ["Winternight Stories"]
    assert t.me.tapped == ["Island"] * 4 + ["Llanowar Elves"]


@scenario("CR 702.180a", "CR 601.2h", "Winternight Stories 的規則敘述")
@feature("pilot.cost_choices")
def test_harmonize_creature_is_the_pilots_choice(table):
    """好幾隻力量一樣的生物，橫置哪一隻減費由駕駛選。"""
    t = table(me={"battlefield": ["Hill Giant", "Centaur Courser"] + ["Island"] * 5,
                  "graveyard": ["Winternight Stories"]}, opp={})
    _harmonize(t, ["Island:U"] * 5, 3, "Centaur Courser")
    assert t.board.stack == ["Winternight Stories"] and t.me.tapped == ["Centaur Courser", "Island", "Island"]


@scenario("CR 702.180a", "CR 601.2h", "Winternight Stories 的規則敘述")
@feature("pilot.mana")
def test_harmonize_without_reduction_is_strict(table):
    """沒有減費時照原價付；一開始就多列的照樣退回，什麼都不橫置。"""
    t = table(me={"battlefield": ["Hill Giant"] + ["Island"] * 6, "graveyard": ["Winternight Stories"]}, opp={})
    t.me.play("Winternight Stories", mana=["Island:U"] * 6, refuses="多列")
    assert not t.me.tapped
    _harmonize(t, ["Island:U"] * 5, 0)
    assert t.board.stack == ["Winternight Stories"] and t.me.tapped == ["Island"] * 5
