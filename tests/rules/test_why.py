"""網頁「自己打」：一張牌為什麼現在不能用、不能選（WhyNot.java）。原因只是說明，點下去還是照樣交給 Forge。"""

from __future__ import annotations

from rulestable import scenario


def lack(need: int, **more) -> list[dict]:
    return [{"code": "mana", "need": need, **more}]


@scenario("CR 601.2h", "CR 107.4")
def test_not_enough_mana(table):
    """法術力不夠：說還差多少、缺哪個顏色。點下去照樣進到付費，由玩家自己取消。"""
    t = table(me={"hand": ["Shivan Dragon", "Lightning Helix", "Air Elemental", "Shock"], "battlefield": ["Mountain", "Island", "Island"]},
              opp={}, human=True)
    assert t.me.why("Shivan Dragon") == lack(3, colors={"R": 1})  # {4}{R}{R}
    assert t.me.why("Lightning Helix") == lack(1, enough=True, colors={"W": 1})  # 三個地夠付兩點，但沒有白色
    assert t.me.why("Air Elemental") == lack(2)  # {3}{U}{U}：藍色夠
    assert t.me.why("Shock") is None  # 能用的不附原因
    t.me.click("Shivan Dragon", "hand")
    t.me.cancel("Pay Mana Cost")
    t.me.click("Shock", "hand")
    t.me.click_player(t.opp)
    t.me.ok("Pay Mana Cost")  # 自動付費：用掉唯一的 Mountain
    t.me.ok("Priority")
    t.opp.pass_()
    assert t.opp.life == 18 and t.me.why("Shivan Dragon") == lack(4, colors={"R": 2})


@scenario("CR 605.1a", "CR 106.4")
def test_mana_from_odd_sources(table):
    """法術力池、寶物、手牌裡的法術力異能也算進去；算不準的（召集、挖掘）就不說。"""
    t = table(me={"hand": ["Shivan Dragon", "Simian Spirit Guide", "Conclave Tribunal", "Treasure Cruise"],
                  "battlefield": ["Mountain", "Lotus Petal"]}, opp={"battlefield": ["Grizzly Bears"]}, human=True)
    assert t.me.why("Shivan Dragon") == lack(3)  # Mountain、Lotus Petal、放逐手上的 Simian Spirit Guide
    assert t.me.why("Conclave Tribunal") is None and t.me.why("Treasure Cruise") is None
    t.me.click("Mountain")
    assert t.me.why("Shivan Dragon") == lack(3)


@scenario("CR 305.2", "CR 305.3")
def test_second_land(table):
    """這回合已經使用過地。"""
    t = table(me={"hand": ["Mountain", "Forest"]}, opp={}, human=True)
    assert t.me.why("Forest") is None
    t.me.click("Mountain", "hand")
    assert t.me.battlefield == ["Mountain"]
    assert t.me.why("Forest") == [{"code": "land_used", "n": 1, "land": True}]


@scenario("CR 307.1", "CR 302.1", "CR 305.3")
def test_wrong_time(table):
    """巫術時機：堆疊有東西、不在主階段、不是自己的回合，各說各的。瞬間和有閃現的照樣能用。"""
    hand = ["Divination", "Grizzly Bears", "Forest", "Ambush Viper"]
    t = table(me={"hand": ["Shock", *hand], "battlefield": ["Mountain", "Island", "Island", "Forest", "Forest", "Hill Giant"]}, opp={}, human=True)

    def reasons() -> list:
        return [t.me.why(c) for c in hand]

    assert reasons() == [None] * 4
    t.me.click("Shock", "hand")
    t.me.click_player(t.opp)
    t.me.click("Mountain")
    assert t.board.stack == ["Shock"]
    assert reasons() == [[{"code": "stack"}], [{"code": "stack"}], [{"code": "stack", "land": True}], None]
    t.me.ok("Priority")
    t.opp.pass_()
    t.me.ok("Priority")  # 主階段結束 → 宣告攻擊
    t.pass_until("input")
    t.me.click("Hill Giant")
    t.me.ok("Select creatures to attack")
    t.pass_until("input")
    assert t.board.phase == "COMBAT_DECLARE_BLOCKERS"
    assert reasons() == [[{"code": "phase"}], [{"code": "phase"}], [{"code": "phase", "land": True}], None]
    t.me.cancel("Priority")  # 結束回合
    t.pass_until("input")
    assert t.board.active == 1
    assert reasons() == [[{"code": "turn"}], [{"code": "turn"}], [{"code": "turn", "land": True}], None]


@scenario("CR 601.2c")
def test_no_target(table):
    """沒有可以選的目標。"""
    t = table(me={"hand": ["Murder", "Negate"], "battlefield": ["Swamp"] * 3 + ["Island"] * 2}, opp={"battlefield": ["Mountain"]}, human=True)
    assert t.me.why("Murder") == t.me.why("Negate") == [{"code": "target"}]


@scenario("CR 101.2")
def test_forbidden_by_an_effect(table):
    """有效果禁止施放：說是哪張牌。Forge 不會把這種牌標成不能用，點下去也只是沒反應，所以更要說。"""
    t = table(me={"hand": ["Ornithopter", "Shock", "Shivan Dragon"], "battlefield": ["Mountain"]},
              opp={"battlefield": ["Rule of Law"]}, human=True)
    assert t.me.why("Shock") is None
    t.me.click("Ornithopter", "hand")
    t.me.ok("Priority")
    t.opp.pass_()
    assert t.me.battlefield == ["Mountain", "Ornithopter"]
    assert t.me.why("Shock") == t.me.why("Shivan Dragon") == [{"code": "forbidden", "by": "Rule of Law"}]
    before = t.board.raw
    t.me.click("Shock", "hand")
    t.me.prompt("^Priority")
    assert t.board.raw == before


@scenario("CR 101.2")
def test_forbidden_by_a_resolved_spell(table):
    """咒語留下的效果（Silence）：說的是那個咒語。"""
    t = table(me={"hand": ["Ornithopter", "Shock"], "battlefield": ["Mountain"]},
              opp={"battlefield": ["Plains"], "hand": ["Silence"]}, human=True)
    t.me.click("Ornithopter", "hand")
    t.me.ok("Priority")
    t.opp.play("Silence")
    t.opp.pass_()
    t.me.ok("Priority")
    assert t.opp.graveyard == ["Silence"]
    assert t.me.why("Shock") == [{"code": "forbidden", "by": "Silence"}]


@scenario("CR 101.2", "Serra Avenger 牌面：自己的第一、二、三回合不能施放")
def test_card_limits_itself(table):
    """牌上自己寫了施放條件：Forge 一樣標成能用，點了沒反應。"""
    t = table(me={"hand": ["Serra Avenger"], "battlefield": ["Plains", "Plains"]}, opp={}, human=True)
    assert t.me.why("Serra Avenger") == [{"code": "condition"}]
    t.me.click("Serra Avenger", "hand")
    assert t.me.hand == ["Serra Avenger"] and not t.board.stack


@scenario("CR 601.2h", "CR 118.6")
def test_other_costs(table):
    """付不起額外費用、沒有法術力費用；兩面都不能用的牌，一面一個原因。"""
    t = table(me={"hand": ["Village Rites", "Ancestral Vision", "Bonecrusher Giant"], "battlefield": ["Swamp"]}, opp={}, human=True)
    assert t.me.why("Village Rites") == [{"code": "cost", "part": "sacrifice"}]
    assert t.me.why("Ancestral Vision") == [{"code": "no_cost"}]
    assert t.me.why("Bonecrusher Giant") == lack(2, colors={"R": 1}, face="Bonecrusher Giant") + lack(1, colors={"R": 1}, face="Stomp")


@scenario("CR 702.11b", "CR 702.18a", "CR 702.16b", "CR 115.1")
def test_why_not_this_target(table):
    """選目標時點了不能選的牌：說原因，提示留在原本的選目標，還可以繼續選。"""
    t = table(me={"hand": ["Doom Blade", "Swamp"], "battlefield": ["Swamp", "Swamp"]},
              opp={"battlefield": ["Slippery Bogle", "Simic Sky Swallower", "White Knight", "Black Knight", "Forest", "Grizzly Bears"]}, human=True)
    t.me.click("Doom Blade", "hand")
    t.me.prompt("Select target")
    for name, why in {"Slippery Bogle": {"code": "hexproof"}, "Simic Sky Swallower": {"code": "shroud"}, "White Knight": {"code": "protection"},
                      "Black Knight": {"code": "prop", "props": ["nonBlack"]}, "Forest": {"code": "type", "types": ["Creature"]}}.items():
        assert t.me.refused(name, seat=t.opp) == why
    assert t.me.refused("Swamp", "hand") == {"code": "zone", "zones": ["Battlefield"]}
    t.me.click("Grizzly Bears", seat=t.opp)
    t.me.ok("Pay Mana Cost")
    assert t.board.stack == ["Doom Blade"]


@scenario("CR 115.1", "CR 601.2c")
def test_targets_that_depend_on_each_other(table):
    """操控者不對；單看可以、但不能跟已經選的一起。再點一次已經選的目標是收回，不能說成不能選。"""
    t = table(me={"hand": ["Rabid Bite", "Incriminate", "Dual Shot"], "battlefield": ["Forest", "Swamp", "Mountain", "Grizzly Bears", "Elvish Visionary"]},
              opp={"battlefield": ["Craw Wurm", "Hill Giant"]}, human=True)
    t.me.click("Rabid Bite", "hand")
    assert t.me.refused("Craw Wurm", seat=t.opp) == {"code": "prop", "props": ["YouCtrl"]}
    t.me.cancel("target")
    t.me.click("Incriminate", "hand")
    t.me.click("Craw Wurm", seat=t.opp)
    assert t.me.refused("Grizzly Bears") == {"code": "not_together"}
    t.me.cancel("target")
    t.me.click("Dual Shot", "hand")
    t.me.click("Craw Wurm", seat=t.opp)
    t.me.click("Craw Wurm", seat=t.opp)  # 收回
    t.me.click("Hill Giant", seat=t.opp)
    t.me.ok("target")
    t.me.ok("Pay Mana Cost")
    assert t.board.stack == ["Dual Shot"]
