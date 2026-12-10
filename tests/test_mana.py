from deckanvil.mana import parse_cost, pay

W, U, R = (frozenset(c) for c in "WUR")
WU = frozenset("WU")
COLORLESS = frozenset("C")


def test_parse_basic():
    c = parse_cost("{2}{W}{U}")
    assert c.generic == 2
    assert c.total == 4
    assert c.colors == {"W", "U"}


def test_parse_hybrid_phyrexian_and_x():
    c = parse_cost("{X}{R/G}{G/P}")
    assert c.generic == 0
    assert c.pips == (frozenset("RG"),)


def test_pay_uses_matching_not_greedy():
    # {W}{U} 用 [WU, W] 付：WU 一定要拿去付 U
    assert pay(parse_cost("{W}{U}"), [WU, W]) == []


def test_pay_fails_when_colors_missing():
    assert pay(parse_cost("{U}{U}"), [U, W, W]) is None


def test_pay_keeps_flexible_sources():
    assert pay(parse_cost("{1}{W}"), [WU, W, R]) == [WU]


def test_colorless_pip_needs_colorless_source():
    assert pay(parse_cost("{C}"), [W]) is None
    assert pay(parse_cost("{C}"), [COLORLESS]) == []


def test_filter_land_only_counts_free_colors():
    from deckanvil.cards import build_card

    capital = {
        "name": "Capital City",
        "type_line": "Land — Town",
        "produced_mana": ["B", "C", "G", "R", "U", "W"],
        "oracle_text": "{T}: Add {C}.\n{1}, {T}: Add one mana of any color.",
    }
    shock = {
        "name": "Hallowed Fountain",
        "type_line": "Land — Plains Island",
        "produced_mana": ["U", "W"],
        "oracle_text": "({T}: Add {W} or {U}.)\nAs this land enters, you may pay 2 life.",
    }
    assert build_card(capital, frozenset("U")).land_colors == {"C"}
    assert build_card(shock, frozenset("WU")).land_colors == {"W", "U"}
