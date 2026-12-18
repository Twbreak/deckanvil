"""玩家在牌桌上要自己做的其他決定：選顏色、類別、數字、牌名、猜硬幣、「除非支付」、竭力。

這些以前都由 Forge AI 代選。原則是真人要開口決定的，一律問駕駛；StrictAgent 把關，Forge AI 代選就失敗。
"""

from featuremark import feature
from rulestable import scenario


@scenario("CR 105.4", "Painter's Servant 的規則敘述")
@feature("pilot.player_choices")
def test_color_choice_is_asked(table):
    """Painter's Servant 進場時選一個顏色：五色都列出來，選藍。"""
    t = table(me={"battlefield": ["Mountain"] * 2, "hand": ["Painter's Servant"]}, opp={})
    t.me.play("Painter's Servant")
    t.resolve()
    assert len(t.me.options()) == 5
    t.me.pick("藍")
    assert "Painter's Servant" in t.me.battlefield


@scenario("CR 205.3m", "Adaptive Automaton 的規則敘述")
@feature("pilot.player_choices")
def test_creature_type_is_asked(table):
    """Adaptive Automaton 進場時選一個生物類別：選 Elf，場上的 Llanowar Elves 變成 2/2。"""
    t = table(me={"battlefield": ["Plains"] * 3 + ["Llanowar Elves"], "hand": ["Adaptive Automaton"]}, opp={})
    t.me.play("Adaptive Automaton")
    t.resolve()
    t.me.pick("Elf")
    assert t.me.card("Llanowar Elves")["power"] == 2


@scenario("Shapeshifter 的規則敘述")
@feature("pilot.player_choices")
def test_number_is_asked(table):
    """Shapeshifter 進場時選 0～7 的數字：超出範圍要退回，選 5 就是 5/2。"""
    t = table(me={"battlefield": ["Plains"] * 6, "hand": ["Shapeshifter"]}, opp={})
    t.me.play("Shapeshifter")
    t.resolve()
    t.me.number(8, refuses="之間")
    t.me.number(5)
    card = t.me.card("Shapeshifter")
    assert (card["power"], card["toughness"]) == (5, 2)


@scenario("CR 201.3", "Pithing Needle 的規則敘述")
@feature("pilot.player_choices")
def test_any_card_name_can_be_named(table):
    """Pithing Needle 說一個牌名：不存在的牌名退回；可以說這局沒出現過的牌。"""
    t = table(me={"battlefield": ["Mountain"], "hand": ["Pithing Needle"]}, opp={"battlefield": ["Prodigal Sorcerer"]})
    t.me.play("Pithing Needle")
    t.resolve()
    assert "Prodigal Sorcerer" in t.question["seen"]
    t.me.name("Not A Real Card Name", refuses="找不到")
    t.me.name("Grim Lavamancer")
    assert "Pithing Needle" in t.me.battlefield


@scenario("CR 118.12", "Mana Leak 的規則敘述")
@feature("pilot.player_choices")
def test_unless_cost_is_asked(table):
    """對手用 Mana Leak 反擊：問要不要付 {3}，付款明細也由駕駛寫；少付會退回，付了 Grizzly Bears 照樣結算。"""
    t = table(me={"battlefield": ["Forest"] * 5, "hand": ["Grizzly Bears"]},
              opp={"battlefield": ["Island"] * 2, "hand": ["Mana Leak"]})
    t.me.play("Grizzly Bears")
    t.me.pass_()
    t.opp.play("Mana Leak", targets=["stack:Grizzly Bears"])
    t.resolve()
    assert t.question["pay_cost"] == "{3}"
    t.me.pick("支付", mana=["Forest:G", "Forest:G"], refuses="不夠付")
    t.me.pick("支付", mana=["Forest:G", "Forest:G", "Forest:G"])
    t.resolve()
    assert "Grizzly Bears" in t.me.battlefield and len(t.me.tapped) == 5


@scenario("CR 705.2", "Stitch in Time 的規則敘述")
@feature("pilot.player_choices")
def test_coin_flip_call_is_asked(table):
    """Stitch in Time 擲硬幣：猜正面還是反面由駕駛喊，不是 Forge AI。"""
    t = table(me={"battlefield": ["Island", "Mountain", "Mountain"], "hand": ["Stitch in Time"]}, opp={})
    t.me.play("Stitch in Time")
    t.resolve()
    assert any("正面" in o for o in t.me.options())
    t.me.pick("反面")
    assert t.me.graveyard == ["Stitch in Time"]


@scenario("CR 701.43a", "Glorybringer 的規則敘述")
@feature("pilot.player_choices")
def test_exert_is_asked(table):
    """Glorybringer 攻擊時可以竭力：選竭力，對 Grizzly Bears 造成 4 點傷害。"""
    t = table(me={"battlefield": ["Glorybringer"]}, opp={"battlefield": ["Grizzly Bears"]})
    t.pass_until("attack")
    t.me.attack("Glorybringer")
    t.me.choose("Glorybringer", kind="effect")  # 要竭力哪些
    assert "CARDNAME" not in t.question["prompt"]
    t.me.pick("支付")  # 攻擊的額外費用：竭力
    t.me.trigger("Glorybringer", targets=["Grizzly Bears"])
    t.resolve()
    assert t.opp.graveyard == ["Grizzly Bears"]


@scenario("CR 702.85a", "Bloodbraid Elf 的規則敘述")
@feature("pilot.player_choices")
def test_cast_from_cascade_targets_are_asked(table):
    """Bloodbraid Elf 瀑布翻到 Lightning Bolt：要不要施放、目標指誰都由駕駛決定，打對手的 Grizzly Bears。"""
    t = table(me={"battlefield": ["Mountain"] * 2 + ["Forest"] * 2, "hand": ["Bloodbraid Elf"],
                  "library": ["Lightning Bolt", "Mountain", "Mountain"]}, opp={"battlefield": ["Grizzly Bears"]})
    t.me.play("Bloodbraid Elf")
    t.resolve()
    t.me.choose("Lightning Bolt", kind="effect")
    t.me.accept(True)
    t.me.trigger("Lightning Bolt", targets=["Grizzly Bears"])
    t.resolve()
    assert t.opp.graveyard == ["Grizzly Bears"]


@scenario("CR 115.7", "Misdirection 的規則敘述")
@feature("pilot.player_choices")
def test_new_target_is_asked(table):
    """對手用 Misdirection 改變我的 Lightning Bolt 的目標：新目標由對手座位的駕駛選，改成打我的 Grizzly Bears。"""
    t = table(me={"battlefield": ["Mountain", "Grizzly Bears"], "hand": ["Lightning Bolt"]},
              opp={"battlefield": ["Island"] * 5, "hand": ["Misdirection"]})
    t.me.play("Lightning Bolt", targets=["opp"])
    t.me.pass_()
    t.opp.play("Misdirection", targets=["stack:Lightning Bolt"])
    t.resolve()
    t.opp.pick("Grizzly Bears")
    t.resolve()
    assert "Grizzly Bears" in t.me.graveyard
    assert t.opp.life == 20


@scenario("Evangelize 的規則敘述")
@feature("pilot.player_choices")
def test_opponent_picks_target_for_my_spell(table):
    """Evangelize 的目標由對手選：駕駛決定施放、Forge AI 不能否決；對手座位的駕駛被問，選 Memnite 給我。"""
    t = table(me={"battlefield": ["Plains"] * 5, "hand": ["Evangelize"]},
              opp={"battlefield": ["Grizzly Bears", "Memnite"]})
    t.me.cast_for_opponent_targets("Evangelize")
    assert "Evangelize" in t.question["prompt"]
    t.opp.trigger("Evangelize", targets=["Memnite"])
    t.resolve()
    assert "Memnite" in t.me.battlefield and t.opp.battlefield == ["Grizzly Bears"]
