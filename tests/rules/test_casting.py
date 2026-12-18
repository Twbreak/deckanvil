"""駕駛座位（PlayerControllerAgent、ActionDetails）打牌：召集和水馭的費用、X。"""

import pytest
from rulestable import scenario


# ---------------------------------------------------------------- 召集、水馭

@pytest.mark.parametrize("phase", ["MAIN1", "MAIN2"])
@scenario("CR 702.51a", "CR 601.2h")
def test_convoke_can_tap_creatures_wanted_for_blocking(table, phase):
    """Siege Wurm {5}{G}{G}：一座樹林加 6 隻生物剛好 7 點，{G}{G} 由樹林和綠色生物付，所以列得出來也付得起。
    對手有大生物、我方生命只剩 3，Forge AI 在第二主階段會想留生物阻擋，不能因此說付不起。"""
    t = table(me={"hand": ["Siege Wurm"], "life": 3,
                  "battlefield": ["Forest", "Grizzly Bears", "Grizzly Bears", "Elite Vanguard", "Elite Vanguard", "Memnite", "Memnite"]},
              opp={"battlefield": ["Craw Wurm", "Craw Wurm", "Colossal Dreadmaw"]})
    if phase == "MAIN2":
        t.pass_until("attack")
        t.me.attack()
        t.pass_until("MAIN2")
    t.me.play("Siege Wurm", mana=["Forest:G", "Grizzly Bears:G", "Grizzly Bears:C", "Elite Vanguard:C", "Elite Vanguard:C", "Memnite:C", "Memnite:C"])  # 生物不用留著阻擋：駕駛自己決定
    assert t.board.stack == ["Siege Wurm"] and len(t.me.tapped) == 7
    t.resolve()
    assert "Siege Wurm" in t.me.battlefield


@scenario("CR 702.51a", "CR 302.6")
def test_convoke_one_short_is_not_offered(table):
    """少一隻生物就付不起，不能列出來。"""
    t = table(me={"hand": ["Siege Wurm", "Memnite"],
                  "battlefield": ["Forest", "Grizzly Bears", "Grizzly Bears", "Elite Vanguard", "Elite Vanguard", "Memnite"]},
              opp={})
    assert [a["name"] for a in t.me.actions()] == ["Memnite"]
    t.me.play("Memnite")
    t.resolve()  # 補上第 6 隻；召喚失調只限制攻擊和 {T} 費用，不限制召集
    t.me.play("Siege Wurm", mana=["Forest:G", "Grizzly Bears:G", "Grizzly Bears:C", "Elite Vanguard:C", "Elite Vanguard:C", "Memnite:C", "Memnite:C"])
    assert len(t.me.tapped) == 7


@scenario("CR 701.67a")
def test_waterbend_before_attacking_taps_creatures(table):
    """Waterbender Ascension「水馭 {4}」：沒有地，四隻還能攻擊的生物在戰鬥前也可以全部橫置來付。"""
    t = table(me={"battlefield": ["Waterbender Ascension", "Grizzly Bears", "Elite Vanguard", "Memnite", "Ornithopter", "Craw Wurm"]},
              opp={"battlefield": ["Colossal Dreadmaw"]})
    t.me.play("Waterbender Ascension", kind="ability", targets=["Craw Wurm"],
              mana=["Grizzly Bears:C", "Elite Vanguard:C", "Memnite:C", "Ornithopter:C"])  # 要攻擊的 Craw Wurm 留著
    assert t.me.tapped == ["Elite Vanguard", "Grizzly Bears", "Memnite", "Ornithopter"]
    t.resolve()
    t.pass_until("attack")
    t.me.attack("Craw Wurm")
    t.pass_until("COMBAT_DECLARE_BLOCKERS")  # 沒有問對手要不要擋：它唯一的生物擋不了
    t.pass_until("COMBAT_DAMAGE")
    assert t.opp.life == 14


# ---------------------------------------------------------------- X

@pytest.mark.parametrize("x", [0, 1, 3])
@scenario("CR 107.3a", "CR 601.2b")
def test_x_is_what_was_chosen_and_paid(table, x):
    """Blaze {X}{R}，四座山：X 可以是 0 到 3；造成 X 點，橫置 X+1 座山。"""
    t = table(me={"hand": ["Blaze"], "battlefield": ["Mountain"] * 4}, opp={})
    assert t.me.actions("Blaze")[0]["x"] == [0, 1, 2, 3]
    t.me.play("Blaze", x=x, targets=["opp"])
    assert len(t.me.tapped) == x + 1
    t.resolve()
    assert t.opp.life == 20 - x and t.me.graveyard == ["Blaze"]


@scenario("CR 107.3b")
def test_x_is_zero_when_cast_without_paying_mana_cost(table):
    """Omniscience：不付法術力費用施放時 X 只能是 0，就算有四座山也一樣；要付費施放的另一個動作照常選 X。"""
    t = table(me={"hand": ["Blaze"], "battlefield": ["Omniscience"] + ["Mountain"] * 4}, opp={})
    paid = [a for a in t.me.actions("Blaze") if a.get("cost") == "{X}{R}"]
    free = [a for a in t.me.actions("Blaze") if a not in paid]
    assert len(paid) == len(free) == 1, t.me.actions()
    assert paid[0]["x"] == [0, 1, 2, 3]
    assert free[0].get("x") in (None, [0])
    t.me.play("Blaze", text="without paying", targets=["opp"])
    assert t.me.tapped == []
    t.resolve()
    assert t.opp.life == 20 and t.me.graveyard == ["Blaze"]
