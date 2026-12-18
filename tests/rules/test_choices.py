"""優先權以外、駕駛座位自己要做的選擇：觸發的模式和目標、「你可以」、搜尋、占卜、棄牌、犧牲、觸發順序、戰鬥傷害。

每個情境都由 StrictAgent 把關：Forge AI 替駕駛做了任何一個選擇，情境就失敗。
"""

from featuremark import feature
from rulestable import scenario

PIXIE, SHEPHERD = "Nurturing Pixie", "Starfield Shepherd"


@scenario("CR 603.3d")
@feature("pilot.resolution")
def test_trigger_targets_are_asked(table):
    """Nurturing Pixie 進場：把 Shepherd 收回手上，自己拿一個 +1/+1 指示物。"""
    t = table(me={"battlefield": ["Plains", SHEPHERD, "Grizzly Bears"], "hand": [PIXIE]},
              opp={"battlefield": ["Craw Wurm"]})
    t.me.play(PIXIE)
    t.resolve()
    t.me.trigger(PIXIE, targets=[SHEPHERD])
    t.resolve()
    assert t.me.hand == [SHEPHERD] and t.me.card(PIXIE)["power"] == 2


@scenario("CR 603.3d")
@feature("pilot.resolution")
def test_trigger_may_choose_no_target(table):
    """「最多一個目標」可以一個都不選。"""
    t = table(me={"battlefield": ["Plains", SHEPHERD], "hand": [PIXIE]}, opp={})
    t.me.play(PIXIE)
    t.resolve()
    t.me.trigger(PIXIE, targets=[[]])
    t.resolve()
    assert t.me.hand == [] and t.me.card(PIXIE)["power"] == 1


@scenario("CR 603.3d", "CR 115.1")
@feature("pilot.resolution")
def test_trigger_refuses_an_unlisted_target(table):
    """不在候選裡的目標退回重問，觸發不會帶著它進堆疊。"""
    t = table(me={"battlefield": ["Mountain"] * 4, "hand": ["Flametongue Kavu"]},
              opp={"battlefield": ["Craw Wurm", "Grizzly Bears"]})
    t.me.play("Flametongue Kavu")
    t.resolve()
    t.answer({"targets": [["9999"]]})
    assert t.outcome["status"] == "retry"
    t.me.trigger("Flametongue Kavu", targets=["Grizzly Bears"])
    t.resolve()
    assert t.opp.battlefield == ["Craw Wurm"]


@scenario("CR 603.3c", "CR 700.2b")
@feature("pilot.resolution")
def test_trigger_modes_are_asked(table):
    """Charming Prince 進場選一個：選「獲得 3 點生命」。"""
    t = table(me={"battlefield": ["Plains"] * 2, "hand": ["Charming Prince"]}, opp={})
    t.me.play("Charming Prince")
    t.resolve()
    t.me.trigger("Charming Prince", modes=[1])
    t.resolve()
    assert t.me.life == 23


@scenario("CR 603.5")
@feature("pilot.effects")
def test_optional_trigger_is_asked(table):
    """Farhaven Elf「你可以搜尋基本地」：回答不要就不搜尋。"""
    t = table(me={"battlefield": ["Forest"] * 3, "hand": ["Farhaven Elf"], "library": ["Plains"] * 5}, opp={})
    t.me.play("Farhaven Elf")
    t.resolve()
    t.me.accept(False)
    assert "Plains" not in t.me.battlefield and len(t.board.names(0, "library")) == 5


@scenario("CR 701.23a")
@feature("pilot.effects")
def test_library_search_is_asked(table):
    """Starfield Shepherd 找 Pixie 而不是地。"""
    t = table(me={"battlefield": ["Plains"] * 5, "hand": [SHEPHERD],
                  "library": ["Plains"] * 5 + [PIXIE, "Craw Wurm", "Savannah Lions"]}, opp={})
    t.me.play(SHEPHERD, text=r"\{3\}\{W\}\{W\}")
    t.resolve()
    assert PIXIE in t.me.candidates() and "Craw Wurm" not in t.me.candidates()
    t.me.choose(PIXIE, kind="search")
    assert t.me.hand == [PIXIE]


@scenario("CR 701.22a")
@feature("pilot.effects")
def test_scry_is_asked(table):
    """Preordain 占卜 2：一張留在牌庫頂、一張放牌庫底，然後抽到留下的那張。"""
    t = table(me={"battlefield": ["Island"], "hand": ["Preordain"], "library": ["Plains", "Opt", "Craw Wurm", "Shock"]},
              opp={})
    t.me.play("Preordain")
    t.resolve()
    first, second = t.me.candidates()
    t.me.arrange(top=(second,), other=(first,))
    assert t.me.hand == [second]
    assert t.board.raw["players"][0]["library"][-1]["name"] == first


@scenario("CR 701.9b")
@feature("pilot.effects")
def test_discard_from_opponents_hand_is_asked(table):
    """Duress：施放者看對手的手牌，選一張非生物、非地的牌棄掉。"""
    t = table(me={"battlefield": ["Swamp"], "hand": ["Duress"]}, opp={"hand": ["Shock", "Divination", "Grizzly Bears"]})
    t.me.play("Duress", targets=["opp"])
    t.resolve()
    assert sorted(t.me.candidates()) == ["Divination", "Shock"]
    t.me.choose("Shock", kind="discard")
    assert t.opp.graveyard == ["Shock"]


@scenario("CR 701.9a")
@feature("pilot.effects")
def test_discard_two_unless(table):
    """Steamcore Scholar：棄兩張，或只棄一張瞬間、法術、飛行生物。只棄一張不符合的要退回。"""
    t = table(me={"battlefield": ["Island"] * 3, "hand": ["Steamcore Scholar", "Plains", "Opt"],
                  "library": ["Plains"] * 3}, opp={})
    t.me.play("Steamcore Scholar")
    t.resolve()
    t.me.choose("Plains", kind="discard", refuses="要選")
    t.me.choose("Opt", kind="discard")
    assert t.me.graveyard == ["Opt"]


@scenario("CR 601.2h", "CR 701.21a")
@feature("pilot.effects")
def test_sacrifice_cost_is_asked(table):
    """Viscera Seer 犧牲一個生物當費用：犧牲選的那個。"""
    t = table(me={"battlefield": ["Viscera Seer", "Grizzly Bears", "Craw Wurm"], "library": ["Plains"] * 3}, opp={})
    t.me.play("Viscera Seer", pay=["Craw Wurm"])
    assert t.me.graveyard == ["Craw Wurm"] and "Grizzly Bears" in t.me.battlefield


@scenario("CR 601.2h", "CR 701.9a")
@feature("pilot.effects")
def test_discard_cost_is_asked(table):
    """Tormenting Voice 棄一張牌當額外費用：棄選的那張。"""
    t = table(me={"battlefield": ["Mountain"] * 2, "hand": ["Tormenting Voice", "Shock", "Craw Wurm"],
                  "library": ["Plains"] * 3}, opp={})
    t.me.play("Tormenting Voice", pay=["Shock"])
    assert t.me.graveyard == ["Shock"] and t.me.hand == ["Craw Wurm"]


@scenario("CR 603.3b")
@feature("pilot.stack_damage")
def test_trigger_order_is_asked(table):
    """Elvish Visionary 進場，Soul Warden 也觸發：Visionary 先放、Warden 後放，所以 Warden 先結算。"""
    t = table(me={"battlefield": ["Forest"] * 2 + ["Soul Warden"], "hand": ["Elvish Visionary"],
                  "library": ["Plains"] * 3}, opp={})
    t.me.play("Elvish Visionary")
    t.resolve()
    assert not any("Zone Changer" in o for o in t.me.options())  # Forge 除錯用的字不給駕駛看
    t.me.pick("Elvish Visionary", "Soul Warden")
    t.resolve()
    assert t.me.life == 21 and t.me.hand == []


@scenario("CR 702.19c")
@feature("pilot.stack_damage")
def test_trample_damage_is_asked(table):
    """Colossal Dreadmaw 被 Grizzly Bears 擋住：先給阻擋者致命傷害，其餘踐踏給對手；少給阻擋者要退回。"""
    t = table(me={"battlefield": ["Colossal Dreadmaw"]}, opp={"battlefield": ["Grizzly Bears"]})
    t.pass_until("attack")
    t.me.attack("Colossal Dreadmaw")
    t.pass_until("block")
    t.opp.block(("Grizzly Bears", "Colossal Dreadmaw"))
    t.pass_until("combat_damage")
    t.me.damage(1, 5, refuses="致命")
    t.me.damage(2, 4)
    assert t.opp.life == 16 and t.opp.graveyard == ["Grizzly Bears"]


@scenario("CR 510.1c")
@feature("pilot.stack_damage")
def test_damage_among_blockers_is_asked(table):
    """Craw Wurm 被兩隻擋住：6 點全給 Savannah Lions，Grizzly Bears 活下來（現行規則阻擋者之間可以任意分配）。"""
    t = table(me={"battlefield": ["Craw Wurm"]}, opp={"battlefield": ["Grizzly Bears", "Savannah Lions"]})
    t.pass_until("attack")
    t.me.attack("Craw Wurm")
    t.pass_until("block")
    t.opp.block(("Grizzly Bears", "Craw Wurm"), ("Savannah Lions", "Craw Wurm"))
    t.pass_until("combat_damage")
    who = [r["text"] for r in t.question["recipients"]]
    t.me.damage(*[6 if "Savannah Lions" in w else 0 for w in who])
    assert t.opp.graveyard == ["Savannah Lions"] and "Grizzly Bears" in t.opp.battlefield
