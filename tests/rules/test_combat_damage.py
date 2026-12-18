"""自己打（WebGui）的戰鬥傷害分配。"""

from rulestable import scenario

DIVIDE = "分配戰鬥傷害"


def fight(table, attackers, blocks, me=(), may=()):
    """我方用 attackers 攻擊，對手照 blocks（阻擋者, 攻擊者）擋，停在分配傷害。"""
    t = table(me={"battlefield": [*attackers, *me]}, opp={"battlefield": list(dict.fromkeys(b for b, _ in blocks))}, human=True,
              forge_may=may)
    t.me.ok("Main phase, precombat")
    t.pass_until("input")
    for a in attackers:
        t.me.click(a.partition("|")[0])
    t.me.ok("Select creatures to attack")
    t.pass_until("block")
    t.opp.block(*[(b.partition("|")[0], a) for b, a in blocks])
    t.me.ok("Declare Blockers Step")
    t.opp.pass_()
    return t


@scenario("CR 510.1c", "CR 509.1h")
def test_blocked_without_trample_cannot_hit_the_player(table):
    """沒有踐踏，被兩隻擋住：傷害只能分給阻擋者，怎麼分都可以，玩家不在清單上。"""
    t = fight(table, ["Craw Wurm"], [("Grizzly Bears", "Craw Wurm"), ("Elite Vanguard", "Craw Wurm")])
    assert sorted(t.me.options(DIVIDE, "amounts")) == ["Elite Vanguard", "Grizzly Bears"]
    t.me.divide(DIVIDE, {"Grizzly Bears": 5, "Elite Vanguard": 0}, refuses=True)  # 6 點要全部分完
    t.me.divide(DIVIDE, {"Grizzly Bears": 6, "Elite Vanguard": 0})  # 現行規則不用先給第一隻致命傷害
    assert t.opp.life == 20
    assert t.opp.graveyard == ["Grizzly Bears"] and t.opp.battlefield == ["Elite Vanguard"]
    assert t.me.graveyard == ["Craw Wurm"]  # 受到 2 + 2，防禦力 4


@scenario("CR 702.19b")
def test_trample_needs_lethal_on_every_blocker_first(table):
    """踐踏 6/6 被 2/2 和 2/1 擋住：兩隻都分到致命傷害（2 和 1）之後，剩下的 3 點才能給玩家。"""
    t = fight(table, ["Colossal Dreadmaw"], [("Grizzly Bears", "Colossal Dreadmaw"), ("Elite Vanguard", "Colossal Dreadmaw")])
    t.me.divide(DIVIDE, {"Grizzly Bears": 2, "Elite Vanguard": 0, "opp": 4}, refuses=True)
    t.me.divide(DIVIDE, {"Grizzly Bears": 1, "Elite Vanguard": 1, "opp": 4}, refuses=True)
    t.me.divide(DIVIDE, {"Grizzly Bears": 2, "Elite Vanguard": 1, "opp": 3})
    t.opp.choose("Grizzly Bears", "Elite Vanguard", kind="order")  # 同時進墳墓場的順序由擁有者決定
    assert t.opp.life == 17 and t.opp.battlefield == []
    assert t.me.card("Colossal Dreadmaw")["damage"] == 4


@scenario("CR 702.19b")
def test_trample_may_keep_all_damage_on_blockers(table):
    """踐踏不是一定要打到玩家：可以全部分給阻擋者，這時也不用每隻都給到致命傷害。"""
    t = fight(table, ["Colossal Dreadmaw"], [("Grizzly Bears", "Colossal Dreadmaw"), ("Elite Vanguard", "Colossal Dreadmaw")])
    t.me.divide(DIVIDE, {"Grizzly Bears": 6, "Elite Vanguard": 0, "opp": 0})
    assert t.opp.life == 20 and t.opp.battlefield == ["Elite Vanguard"]


@scenario("CR 702.19b")
def test_trample_counts_damage_already_marked(table):
    """致命傷害要扣掉已經受到的傷害：3/3 已經受 2 點，再給 1 點就夠，其餘 5 點可以給玩家。"""
    t = fight(table, ["Colossal Dreadmaw"], [("Centaur Courser|Damage:2", "Colossal Dreadmaw")])
    t.me.divide(DIVIDE, {"Centaur Courser": 0, "opp": 6}, refuses=True)
    t.me.divide(DIVIDE, {"Centaur Courser": 1, "opp": 5})
    assert t.opp.life == 15 and t.opp.graveyard == ["Centaur Courser"]


@scenario("CR 702.19b", "CR 702.2c")
def test_trample_with_deathtouch_needs_one_per_blocker(table):
    """踐踏加死觸：每個阻擋者 1 點就算致命傷害，但不能是 0。"""
    t = fight(table, ["Colossal Dreadmaw|Id:1"], [("Centaur Courser", "Colossal Dreadmaw"), ("Grizzly Bears", "Colossal Dreadmaw")],
              me=["Gorgon's Head|AttachedTo:1"])
    t.me.divide(DIVIDE, {"Centaur Courser": 0, "Grizzly Bears": 1, "opp": 5}, refuses=True)
    t.me.divide(DIVIDE, {"Centaur Courser": 1, "Grizzly Bears": 1, "opp": 4})
    t.opp.choose("Centaur Courser", "Grizzly Bears", kind="order")
    assert t.opp.life == 16 and t.opp.battlefield == []


@scenario("CR 702.19b")
def test_second_trampler_counts_damage_from_the_first(table):
    """兩個踐踏 6/6 被同一隻 1/4 擋住：第一個已經分了 4 點致命傷害，第二個的 6 點可以全部給玩家。"""
    t = fight(table, ["Colossal Dreadmaw", "Colossal Dreadmaw#2"],
              [("Palace Guard", "Colossal Dreadmaw"), ("Palace Guard", "Colossal Dreadmaw#2")])
    t.me.divide(DIVIDE, {"Palace Guard": 3, "opp": 3}, refuses=True)
    t.me.divide(DIVIDE, {"Palace Guard": 4, "opp": 2})
    t.me.divide(DIVIDE, {"Palace Guard": 0, "opp": 6})
    t.opp.damage(1, 0)  # Palace Guard 自己的 1 點打哪一隻，由對手座位的駕駛決定
    assert t.opp.life == 12 and t.opp.battlefield == []


def attack_jace(table, blockers=(), me=()):
    """Thrasta（7/7 踐踏、踐踏鵬洛客）攻擊忠誠度 3 的 Jace，停在分配傷害。"""
    t = table(me={"battlefield": ["Thrasta, Tempest's Roar|Id:1", *me]},
              opp={"battlefield": ["Jace Beleren|Counters:LOYALTY=3", *blockers]}, human=True)
    t.me.ok("Main phase, precombat")
    t.pass_until("input")
    t.me.click("Jace Beleren", seat=t.opp)
    t.me.click("Thrasta, Tempest's Roar")
    t.me.ok("Select creatures to attack Jace Beleren")
    if blockers:
        t.pass_until("block")
        t.opp.block(*[(b, "Thrasta, Tempest's Roar") for b in blockers])
    else:
        t.pass_until("input")
    t.me.ok("Declare Blockers Step")
    t.opp.pass_()
    return t


@scenario("CR 702.19c")
def test_trample_over_planeswalkers_needs_loyalty_first(table):
    """踐踏鵬洛客，沒有被擋住：鵬洛客分到等於忠誠度的 3 點之後，剩下的 4 點才能給玩家。"""
    t = attack_jace(table)
    t.me.divide(DIVIDE, {"Jace Beleren": 0, "opp": 7}, refuses=True)
    t.me.divide(DIVIDE, {"Jace Beleren": 2, "opp": 5}, refuses=True)
    t.me.divide(DIVIDE, {"Jace Beleren": 3, "opp": 4})
    assert t.opp.life == 16 and t.opp.graveyard == ["Jace Beleren"]


@scenario("CR 702.19c", "CR 702.19b")
def test_trample_over_planeswalkers_goes_blockers_then_planeswalker_then_player(table):
    """踐踏鵬洛客，被 6/4 擋住：先給阻擋者 4 點，再來才是鵬洛客 3 點，7 點剛好用完。鵬洛客可以只給一部分，但阻擋者不能。"""
    t = attack_jace(table, blockers=["Craw Wurm"])
    t.me.divide(DIVIDE, {"Craw Wurm": 3, "Jace Beleren": 4, "opp": 0}, refuses=True)
    t.me.divide(DIVIDE, {"Craw Wurm": 4, "Jace Beleren": 2, "opp": 1}, refuses=True)
    t.me.divide(DIVIDE, {"Craw Wurm": 5, "Jace Beleren": 2, "opp": 0})
    assert t.opp.life == 20 and t.opp.card("Jace Beleren")["counters"] == {"Loyalty": 1}
    assert t.opp.graveyard == ["Craw Wurm"]


@scenario("CR 702.19c", "CR 702.2c")
def test_deathtouch_does_not_lower_a_planeswalkers_share(table):
    """死觸的「1 點就算致命」只適用於生物：鵬洛客還是要分到等於忠誠度的 3 點。"""
    t = attack_jace(table, me=["Gorgon's Head|AttachedTo:1"])
    t.me.divide(DIVIDE, {"Jace Beleren": 1, "opp": 6}, refuses=True)
    t.me.divide(DIVIDE, {"Jace Beleren": 3, "opp": 4})
    assert t.opp.life == 16
