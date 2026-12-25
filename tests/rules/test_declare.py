"""駕駛座位宣告攻擊、阻擋：不合規則的要退回，而且退回之後什麼都沒留下。"""

from deckanvil.pilot import prompt
from featuremark import feature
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
    assert [a["name"] for a in t.question["attackers"] if a.get("must_attack")] == ["Juggernaut"]
    t.me.attack("Grizzly Bears", refuses=r"攻擊宣告不符合規則：.*必須攻擊.*Juggernaut$")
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


def combat_text(t) -> str:
    """題目裡「戰鬥：」那一段，模型實際看到的文字。"""
    lines = prompt.render_state(t.question["state"])
    return "\n".join(lines[lines.index("戰鬥："):])


@scenario("CR 509.1h", "CR 510.1c")
@feature("pilot.board")
def test_attacker_stays_blocked_after_its_blocker_is_gone(table):
    """阻擋前寫「還沒宣告」；被擋住之後阻擋者死了，攻擊者還是被阻擋，不能寫成沒有被阻擋。沒踐踏就打不到玩家。"""
    t = table(me={"battlefield": ["Craw Wurm", "Elite Vanguard", "Mountain", "Mountain"], "hand": ["Shock", "Lightning Bolt"]},
              opp={"battlefield": ["Grizzly Bears"]})
    t.pass_until("attack")
    t.me.attack("Craw Wurm", "Elite Vanguard")
    assert combat_text(t).count("還沒宣告") == 2 and "沒有被阻擋" not in combat_text(t)
    t.pass_until("block")
    t.opp.block(("Grizzly Bears", "Craw Wurm"))
    wurm, elite, bears = t.me.card("Craw Wurm")["id"], t.me.card("Elite Vanguard")["id"], t.opp.card("Grizzly Bears")["id"]
    assert f"[{wurm}] 攻擊 p1，阻擋者：[{bears}]" in combat_text(t)
    t.me.play("Shock", targets=["Grizzly Bears"])
    t.resolve()
    assert t.opp.graveyard == ["Grizzly Bears"]
    assert f"[{wurm}] 攻擊 p1，阻擋者：已不在戰鬥中，但仍算被阻擋" in combat_text(t)
    assert f"[{elite}] 攻擊 p1，阻擋者：沒有被阻擋" in combat_text(t)
    t.pass_until("MAIN2")
    assert t.opp.life == 18  # 只有 Elite Vanguard 打到


@scenario("CR 702.179", "Burnout Bashtronaut 的規則敘述")
@feature("pilot.board")
def test_speed_is_on_the_board(table):
    """雙方的速度都寫在盤面上；沒有速度的不寫。"""
    t = table(me={"battlefield": ["Burnout Bashtronaut", "Mountain"], "hand": ["Shock"], "speed": 3}, opp={"speed": 4})
    text = "\n".join(prompt.render_state(t.question["state"]))
    assert "你（p0）：生命 20，速度 3，" in text and "對手（p1）：生命 20，速度 4（最高），" in text
    t = table(me={"battlefield": ["Grizzly Bears", "Mountain"], "hand": ["Shock"]}, opp={})
    assert "速度" not in "\n".join(prompt.render_state(t.question["state"]))
