"""選的模式、目標、分配，施放和結算時照著執行。除了最後一個，都是駕駛座位。"""

from featuremark import feature
from rulestable import scenario

COUNTER, BOUNCE, TAP_ALL, DRAW = range(4)  # Cryptic Command 的模式，照牌上印的順序


@scenario("CR 700.2a", "CR 608.2c")
def test_chosen_modes_and_targets_are_the_ones_that_happen(table):
    """Cryptic Command 選「抽牌、回手」：只有這兩個發生，對手的生物沒有被橫置。堆疊是空的，不能選「反擊」。"""
    t = table(me={"hand": ["Cryptic Command"], "battlefield": ["Island"] * 4, "library": ["Plains"] * 3},
              opp={"battlefield": ["Grizzly Bears", "Craw Wurm"]})
    assert [m["mode"] for m in t.me.actions("Cryptic Command")[0]["modes"]["options"]] == [BOUNCE, TAP_ALL, DRAW]
    t.me.play("Cryptic Command", modes=[DRAW, BOUNCE], targets=["Craw Wurm"])
    t.resolve()
    assert t.opp.hand == ["Craw Wurm"] and t.opp.battlefield == ["Grizzly Bears"] and t.opp.tapped == []
    assert t.me.hand == ["Plains"] and t.me.graveyard == ["Cryptic Command"]


@scenario("CR 608.2b")
def test_spell_whose_only_target_left_does_nothing(table):
    """Cryptic Command 選「回手、抽牌」，對手回應把唯一的目標收回手上：整個咒語不結算，也不抽牌。"""
    t = table(me={"hand": ["Cryptic Command"], "battlefield": ["Island"] * 4, "library": ["Plains"] * 3},
              opp={"hand": ["Unsummon"], "battlefield": ["Island", "Grizzly Bears"]})
    t.me.play("Cryptic Command", modes=[BOUNCE, DRAW], targets=["Grizzly Bears"])
    t.me.pass_()
    t.opp.play("Unsummon", targets=["Grizzly Bears"])
    t.resolve()
    assert t.opp.hand == ["Grizzly Bears"] and len(t.board.stack) == 1
    t.resolve()
    assert t.me.hand == [] and t.me.graveyard == ["Cryptic Command"]


@scenario("CR 608.2b", "CR 601.2d")
def test_divided_damage_with_one_target_gone(table):
    """Arc Lightning 分 2 點給熊、1 點給玩家；熊離場後，玩家照樣受 1 點，熊的 2 點不會轉給別人。"""
    t = table(me={"hand": ["Arc Lightning"], "battlefield": ["Mountain"] * 3},
              opp={"hand": ["Unsummon"], "battlefield": ["Island", "Grizzly Bears"]})
    t.me.play("Arc Lightning", targets=[{"Grizzly Bears": 2, "opp": 1}])
    t.me.pass_()
    t.opp.play("Unsummon", targets=["Grizzly Bears"])
    t.resolve()
    assert t.opp.hand == ["Grizzly Bears"] and len(t.board.stack) == 1
    t.resolve()
    assert t.opp.life == 19 and t.me.life == 20


@scenario("CR 601.2d")
def test_divided_damage_must_add_up(table):
    """Arc Lightning 的 3 點要剛好分完：分 2 點或 4 點都不行，而且退回之後什麼都沒付。"""
    for wrong in ({"Craw Wurm": 1, "opp": 1}, {"Craw Wurm": 3, "opp": 1}):
        t = table(me={"hand": ["Arc Lightning"], "battlefield": ["Mountain"] * 3}, opp={"battlefield": ["Craw Wurm"]})
        t.me.play("Arc Lightning", targets=[wrong], refuses="3 點分配給選的目標")
        assert t.me.hand == ["Arc Lightning"] and t.me.tapped == []
        t.me.play("Arc Lightning", targets=[{"Craw Wurm": 2, "opp": 1}])
        t.resolve()
        assert t.opp.card("Craw Wurm")["damage"] == 2 and t.opp.life == 19


@scenario("CR 601.2d")
def test_web_player_divides_damage_with_at_least_one_each(table):
    """自己打（WebGui）：指定了兩個目標，每個至少 1 點、總共剛好 3 點，不能 3／0 或 2／2。"""
    t = table(me={"hand": ["Arc Lightning"], "battlefield": ["Mountain"] * 3}, opp={"battlefield": ["Craw Wurm"]}, human=True)
    t.me.click("Arc Lightning", "hand")
    t.me.click("Craw Wurm", seat=t.opp)
    t.me.click_player(t.opp)
    t.me.ok("distribute damage")
    t.me.divide("分配 3 damage", {"Craw Wurm": 3, "opp": 0}, refuses=True)
    t.me.divide("分配 3 damage", {"Craw Wurm": 2, "opp": 2}, refuses=True)
    t.me.divide("分配 3 damage", {"Craw Wurm": 1, "opp": 2})
    t.me.ok("Pay Mana Cost")
    assert t.board.stack == ["Arc Lightning"] and len(t.me.tapped) == 3
    t.me.ok("Priority: me")
    t.pass_until("input")
    assert t.opp.card("Craw Wurm")["damage"] == 1 and t.opp.life == 18


THIRST = "Bloodchief's Thirst"


@scenario("CR 702.33d", "CR 601.2c", "Bloodchief's Thirst 的規則敘述")
@feature("pilot.choices")
def test_target_count_follows_whether_the_spell_is_kicked(table):
    """Bloodchief's Thirst 不付增幅只選「法術力值 2 以下」的那一組，付增幅只選另一組。兩種同時列出來時，
    各自的數量不能互相影響，不付增幅的版本要打得出來。"""
    board = {"me": {"hand": [THIRST], "battlefield": ["Swamp"] * 4}, "opp": {"battlefield": ["Grizzly Bears", "Craw Wurm"]}}
    t = table(**board)
    counts = {a["cost"]: [(s["min"], s["max"]) for s in a["targets"]] for a in t.me.actions(THIRST)}
    assert counts == {"{B}": [(1, 1), (0, 0)], "{2}{B}{B}": [(0, 0), (1, 1)]}
    t.me.play(THIRST, text=r" \{B\}$", targets=["Grizzly Bears", []], mana=["Swamp:B"])
    t.resolve()
    assert t.opp.graveyard == ["Grizzly Bears"] and t.me.tapped == ["Swamp"]

    t = table(**board)
    t.me.play(THIRST, text=r" \{2\}\{B\}\{B\}$", targets=[[], "Craw Wurm"], mana=["Swamp:B"] * 4)
    t.resolve()
    assert t.opp.graveyard == ["Craw Wurm"]
