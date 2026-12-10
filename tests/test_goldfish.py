from deckanvil.cards import SimCard, SimDeck
from deckanvil.goldfish import Config, Need, run
from deckanvil.mana import parse_cost

R = frozenset("R")
MOUNTAIN = SimCard("Mountain", is_land=True, land_colors=R)


def spell(name: str, cost: str, mv: int) -> SimCard:
    return SimCard(name, cost_text=cost, spell_costs=(parse_cost(cost),), mv=mv)


def test_all_lands_mulligan_to_five_and_hit_every_drop():
    deck = SimDeck("lands", [MOUNTAIN], [60], [], frozenset())
    res = run(deck, Config(games=200, turns=5, seed=1))
    assert res.hand_sizes[5] == 200  # 7 地、6 地都超過留牌上限，調度到 5 張
    assert res.land_drop[1:] == [200] * 5


def test_off_color_spell_never_castable():
    blue = spell("Counterspell", "{U}{U}", 2)
    deck = SimDeck("bad", [MOUNTAIN, blue], [24, 36], [], frozenset("U"))
    res = run(deck, Config(games=500, turns=4, seed=2))
    ok, tries = res.color_ok["Counterspell"]
    assert tries > 0 and ok == 0
    assert sum(res.cast_any) == 0


def test_need_is_cumulative():
    a, b = spell("Piece A", "{R}", 1), spell("Piece B", "{R}", 1)
    filler = spell("Shock", "{R}", 1)
    deck = SimDeck("combo", [MOUNTAIN, a, b, filler], [24, 4, 4, 28], [], R)
    need = Need.parse("Piece A+Piece B")
    res = run(deck, Config(games=2000, turns=6, needs=(need,), seed=3))
    seen = res.need_seen[need.label]
    assert all(x <= y for x, y in zip(seen[1:], seen[2:]))
    assert 0 < seen[6] < 2000


def test_mana_rock_adds_mana_next_turn():
    rock = SimCard("Mind Stone", cost_text="{2}", spell_costs=(parse_cost("{2}"),), mv=2, mana_source=frozenset("C"))
    big = spell("Big Spell", "{3}{R}", 4)
    with_rock = SimDeck("rock", [MOUNTAIN, rock, big], [24, 8, 28], [], R)
    no_rock = SimDeck("none", [MOUNTAIN, spell("Bear", "{1}{R}", 2), big], [24, 8, 28], [], R)
    cfg = Config(games=3000, turns=3, seed=4)
    assert run(with_rock, cfg).mana_spent[3] > run(no_rock, cfg).mana_spent[3]


def test_color_check_counts_lands_still_in_hand():
    # 20 Island、20 Plains、20 張沒有費用的填充牌、1 張 Counterspell。手上沒有藍色咒語時，
    # 挑地不會偏好 Island，場上常常是一 Island 一 Plains，但手上還有第二張 Island。
    # Karsten 的算法看「抽到的地」：地夠的局裡大約 75% 有兩張以上 Island；只看場上的地只有 31% 左右。
    island, plains = SimCard("Island", is_land=True, land_colors=frozenset("U")), \
        SimCard("Plains", is_land=True, land_colors=frozenset("W"))
    filler = SimCard("Filler")
    counter = spell("Counterspell", "{U}{U}", 2)
    deck = SimDeck("uw", [island, plains, filler, counter], [20, 20, 19, 1], [], frozenset("UW"))
    ok, tries = run(deck, Config(games=4000, turns=2, seed=5)).color_ok["Counterspell"]
    assert tries > 3000
    assert 0.65 < ok / tries < 0.85
