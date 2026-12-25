"""題目寫的盤面：牌面上看不出來、但會影響怎麼打的現況都要寫出來（docs/features.md 的 pilot.board）。"""

from deckanvil.pilot.prompt import render_state
from featuremark import feature
from rulestable import scenario


def card(t, name: str, side: str = "you") -> dict:
    return next(c for c in t.question["state"]["battlefield"][side] if c["name"] == name)


def text(t) -> str:
    return "\n".join(render_state(t.question["state"]))


@scenario("CR 702.1", "Dragon's Rage Channeler 的規則敘述")
@feature("pilot.board")
def test_gained_keywords_are_written(table):
    """躁狂時 Dragon's Rage Channeler 有飛行：寫在牌旁邊；沒有躁狂就不寫，牌面本來就有的關鍵字也不重複寫。"""
    t = table(me={"battlefield": ["Dragon's Rage Channeler", "Serra Angel", "Mountain"], "hand": ["Shock"],
                  "graveyard": ["Shock", "Forest", "Divination", "Ornithopter"]}, opp={})
    assert card(t, "Dragon's Rage Channeler")["gained"] == ["Flying"]
    assert "gained" not in card(t, "Serra Angel") and "lost" not in card(t, "Serra Angel")
    assert "現在還有 Flying" in text(t)
    t = table(me={"battlefield": ["Dragon's Rage Channeler", "Mountain"], "hand": ["Shock"]}, opp={})
    assert "gained" not in card(t, "Dragon's Rage Channeler")


@scenario("CR 607.2d", "Pithing Needle 的規則敘述", "Adaptive Automaton 的規則敘述")
@feature("pilot.board")
def test_choices_made_on_entering_are_written(table):
    """進場時說的牌名、選的類別要寫出來，不然駕駛不知道哪張牌被針住。"""
    t = table(me={"battlefield": ["Mountain"] * 5, "hand": ["Pithing Needle", "Adaptive Automaton", "Shock"]}, opp={})
    t.me.play("Pithing Needle")
    t.resolve()
    t.me.name("Grim Lavamancer")
    t.me.play("Adaptive Automaton")
    t.resolve()
    t.me.pick("Elf")
    assert card(t, "Pithing Needle")["chosen"] == ["Grim Lavamancer"]
    assert card(t, "Adaptive Automaton")["chosen"] == ["Elf"]
    assert "選了 Grim Lavamancer" in text(t)


@scenario("CR 107.14", "Attune with Aether 的規則敘述")
@feature("pilot.board")
def test_energy_and_spell_count_are_written(table):
    """能量是玩家身上的指示物：寫幾個；這回合施放過幾個咒語也寫（風暴要看）。"""
    t = table(me={"battlefield": ["Forest", "Mountain"], "hand": ["Attune with Aether", "Shock"], "library": ["Forest", "Island"]}, opp={})
    assert "counters" not in t.question["state"]["you"] and "spells_cast_this_turn" not in t.question["state"]
    t.me.play("Attune with Aether")
    t.resolve()
    t.me.choose("Island", kind="search")
    assert t.question["state"]["you"]["counters"] == {"Energy": 2}
    assert t.question["state"]["spells_cast_this_turn"] == 1
    assert "Energy 指示物 2 個" in text(t) and "施放了 1 個咒語" in text(t)


@scenario("CR 702.131", "Wayward Swordtooth 的規則敘述")
@feature("pilot.board")
def test_citys_blessing_and_extra_land_are_written(table):
    """十個永久物就有城市祝福；Wayward Swordtooth 讓每回合可以多上一個地。"""
    t = table(me={"battlefield": ["Mountain"] * 9 + ["Wayward Swordtooth"], "hand": ["Shock", "Forest"]}, opp={})
    you = t.question["state"]["you"]
    assert (you["marks"], you["land_plays"]) == (["citys_blessing"], 2)
    assert "有城市祝福" in text(t) and "（最多 2 次）" in text(t)


@scenario("CR 716.2", "Artist's Talent 的規則敘述")
@feature("pilot.board")
def test_class_level_is_written(table):
    """Artist's Talent 升到 2 級之後，題目寫職業等級 2。"""
    t = table(me={"battlefield": ["Artist's Talent"] + ["Mountain"] * 4, "hand": ["Shock"]}, opp={})
    assert card(t, "Artist's Talent")["class_level"] == 1
    t.me.play("Artist's Talent")
    t.resolve()
    assert card(t, "Artist's Talent")["class_level"] == 2


@scenario("CR 707.2", "Superior Spider-Man 的規則敘述")
@feature("pilot.board")
def test_same_name_copy_has_its_own_text(table):
    """Superior Spider-Man 變成 Serra Angel 的複製品但名字不變：敘述另外寫一份，不能照印在牌上的。"""
    t = table(me={"battlefield": ["Underground River"] * 4 + ["Swamp"] * 2, "hand": ["Superior Spider-Man", "Fatal Push"],
                  "graveyard": ["Serra Angel", "Superior Spider-Man"]}, opp={"battlefield": ["Grizzly Bears"]})
    t.me.play("Superior Spider-Man", mana=["Underground River:U", "Swamp:B", "Swamp:B", "Underground River:C"])
    t.resolve()
    while t.question["kind"] != "priority":
        if "candidates" in t.question:
            t.me.choose("Serra Angel", kind=t.question["kind"])
        elif t.question["kind"] == "trigger":
            t.me.accept(True)
        else:
            t.me.pick(t.me.options()[0])
    c, texts = card(t, "Superior Spider-Man"), t.question["card_texts"]
    assert c["text_as"] == f"Superior Spider-Man [{c['id']}]"
    assert "Flying" in texts[c["text_as"]]["text"] and "Mind Swap" in texts["Superior Spider-Man"]["text"]
    assert "\r" not in str(t.question)
