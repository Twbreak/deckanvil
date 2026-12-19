"""駕駛座位宣告攻擊、阻擋：不合規則的要退回，而且退回之後什麼都沒留下。"""

from rulestable import scenario


@scenario("CR 702.111b", "CR 509.1b")
def test_menace_needs_two_blockers(table):
    """威懾：只用一隻擋要退回；退回之後改用兩隻擋就可以。"""
    t = table(me={"battlefield": ["Boggart Brute"]}, opp={"battlefield": ["Grizzly Bears", "Elite Vanguard"]})
    t.pass_until("attack")
    t.me.attack("Boggart Brute")
    t.pass_until("block")
    t.opp.block(("Grizzly Bears", "Boggart Brute"), refuses="阻擋不合法")
    t.opp.block(("Grizzly Bears", "Boggart Brute"), ("Elite Vanguard", "Boggart Brute"))
    t.pass_until("combat_damage")
    t.me.damage(3, 0)  # 3 點全給 Grizzly Bears
    assert t.opp.life == 20 and "Boggart Brute" in t.me.graveyard and t.opp.graveyard == ["Grizzly Bears"]


@scenario("CR 508.1d")
def test_creature_that_must_attack_cannot_stay_home(table):
    """Juggernaut 每次戰鬥都要攻擊：不攻擊、或只派別的生物，都要退回。"""
    t = table(me={"battlefield": ["Juggernaut", "Grizzly Bears"]}, opp={})
    t.pass_until("attack")
    t.me.attack("Grizzly Bears", refuses="攻擊宣告不符合規則")
    t.me.attack("Juggernaut")
    t.pass_until("COMBAT_DAMAGE")
    assert t.opp.life == 15 and t.me.tapped == ["Juggernaut"]  # 被退回的 Grizzly Bears 沒有跟著攻擊


@scenario("CR 509.1a")
def test_one_blocker_on_two_attackers_says_why(table):
    """同一隻生物擋兩個攻擊者：退回訊息要講明是重複指派，改成只擋一個就可以。"""
    t = table(me={"battlefield": ["Grizzly Bears", "Elite Vanguard"]}, opp={"battlefield": ["Wall of Omens"]})
    t.pass_until("attack")
    t.me.attack("Grizzly Bears", "Elite Vanguard")
    t.pass_until("block")
    t.opp.block(("Wall of Omens", "Grizzly Bears"), ("Wall of Omens", "Elite Vanguard"), refuses="只能擋一個攻擊者")
    t.opp.block(("Wall of Omens", "Grizzly Bears"))
    t.pass_until("COMBAT_DAMAGE")
    assert t.opp.life == 18  # 只有 Elite Vanguard 沒被擋
