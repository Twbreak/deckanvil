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


@scenario("CR 702.122a", "Smuggler's Copter 的規則敘述")
@feature("pilot.cost_choices")
def test_crew_creatures_are_chosen(table):
    """搭載要橫置哪些生物由駕駛選，力量合計不夠就退回；Forge 以前會自己挑。"""
    t = table(me={"battlefield": ["Smuggler's Copter", "Ornithopter", "Grizzly Bears", "Serra Angel"], "hand": ["Shock"]}, opp={})
    t.me._answer({"action": t.me.actions("Smuggler's Copter")[0]["id"], "pay": []}, None)
    assert "CARDNAME" not in t.question["prompt"] and "力量合計至少 1" in t.question["prompt"]
    t.me.choose("Ornithopter", kind="effect", refuses="力量合計只有 0，至少要 1")
    t.me.choose("Grizzly Bears", kind="effect")
    assert t.me.tapped == ["Grizzly Bears"]


@scenario("CR 702.138a", "Nethergoyf 的規則敘述")
@feature("pilot.cost_choices")
def test_escape_x_only_lists_what_works(table):
    """Nethergoyf 逃脫要放逐 X 張、四種類別：X 從湊得出的最少張數開始列，放逐哪些由駕駛選，種類不夠退回。"""
    grave = ["Nethergoyf", "Ornithopter", "Shock", "Divination", "Forest", "Opt"]
    t = table(me={"battlefield": ["Swamp"] * 3, "graveyard": grave}, opp={})
    (a,) = t.me.actions("Nethergoyf")
    assert a["x"] == [3, 4, 5]
    t.me._answer({"action": a["id"], "x": 3, "pay": t.me._mana(["Swamp:B"] * 3)}, None)
    t.me.choose("Ornithopter", "Shock", "Opt", kind="effect", refuses="種數只有 3，至少要 4")
    t.me.choose("Ornithopter", "Shock", "Forest", kind="effect")
    assert t.board.stack == ["Nethergoyf"]


@scenario("CR 701.59a", "Detective's Phoenix 的規則敘述")
@feature("pilot.cost_choices")
def test_collect_evidence_cards_are_chosen(table):
    """蒐集證據 6：放逐哪些由駕駛選，法術力值合計不夠就退回；怎麼選都不夠時不列這個動作。"""
    t = table(me={"battlefield": ["Mountain", "Grizzly Bears"],
                  "graveyard": ["Detective's Phoenix", "Serra Angel", "Opt", "Divination", "Shock"]}, opp={})
    (a,) = t.me.actions("Detective's Phoenix")
    bears = a["targets"][0]["candidates"][0]["ref"]
    t.me._answer({"action": a["id"], "targets": [[bears]], "pay": t.me._mana(["Mountain:R"])}, None)
    t.me.choose("Serra Angel", kind="effect", refuses="法術力值合計只有 5，至少要 6")
    t.me.choose("Serra Angel", "Opt", kind="effect")
    assert t.board.stack == ["Detective's Phoenix"]
    # 其他牌合計只有 5：它自己的 3 點不能算（施放時已經不在墳墓場），所以不能列出來
    t = table(me={"battlefield": ["Mountain", "Grizzly Bears"], "hand": ["Shock"],
                  "graveyard": ["Detective's Phoenix", "Serra Angel"]}, opp={})
    assert not t.me.actions("Detective's Phoenix") and t.me.actions("Shock")


@scenario("CR 116.2a", "Icetill Explorer 的規則敘述")
@feature("pilot.choices")
def test_same_action_is_listed_once(table):
    """Icetill Explorer 讓你從墳墓場上地：同一張地只列一次。"""
    t = table(me={"battlefield": ["Icetill Explorer"], "graveyard": ["Forest", "Island"]}, opp={})
    assert sorted(a["name"] for a in t.me.actions()) == ["Forest", "Island"]


@scenario("CR 106.1", "Manamorphose 的規則敘述", "Steamcore Scholar 的規則敘述")
@feature("pilot.player_choices")
def test_choices_without_a_message_are_explained(table):
    """Forge 沒給說明的選擇：題目寫出是哪個效果要選的，不能是空的。"""
    t = table(me={"battlefield": ["Mountain"] * 2, "hand": ["Manamorphose"]}, opp={})
    t.me.play("Manamorphose")
    t.resolve()
    assert t.question["kind"] == "effect_options" and "two mana" in t.question["prompt"]
    t = table(me={"battlefield": ["Island"] * 3, "hand": ["Steamcore Scholar", "Forest", "Forest", "Swamp"]}, opp={})
    t.me.play("Steamcore Scholar")
    t.resolve()
    assert t.question["kind"] == "discard" and "discard two cards" in t.question["prompt"]


@scenario("CR 614.12", "Steam Vents 的規則敘述")
@feature("pilot.player_choices")
def test_prompts_have_no_script_marks(table):
    """題目的說明不能留著腳本的 \\n。"""
    t = table(me={"hand": ["Steam Vents"]}, opp={})
    t.me._answer({"action": t.me.actions("Steam Vents")[0]["id"]}, None)
    assert "enters" in t.question["prompt"] and "\\n" not in t.question["prompt"]
