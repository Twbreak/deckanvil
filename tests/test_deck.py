from deckanvil.deck import parse_deck_text, to_dck_text


def test_arena_export():
    d = parse_deck_text(
        "About\nName Burn\n\nDeck\n4 Lightning Bolt (STA) 42\n20 Mountain\n\n"
        "Sideboard\n2 Smash to Smithereens\n"
    )
    assert d.name == "Burn"
    assert d.main_count == 24
    assert d.main[0].set_code == "STA"
    assert d.sideboard[0].count == 2


def test_forge_dck():
    d = parse_deck_text("[metadata]\nName=UW\n[Main]\n4 Absorb|RNA\n[Sideboard]\n1 Rest in Peace|AKH|1\n")
    assert d.name == "UW"
    assert (d.main[0].name, d.main[0].set_code) == ("Absorb", "RNA")
    assert d.sideboard[0].name == "Rest in Peace"


def test_mtgo_blank_line_starts_sideboard():
    d = parse_deck_text("4 Lightning Bolt\n20 Mountain\n\n2 Abrade\n")
    assert d.main_count == 24
    assert d.sideboard[0].name == "Abrade"


def test_commander_roundtrip():
    d = parse_deck_text("Commander\n1 Krenko, Mob Boss\nDeck\n99 Mountain\n")
    d2 = parse_deck_text(to_dck_text(d))
    assert d2.commander[0].name == "Krenko, Mob Boss"
    assert d2.main_count == 99
