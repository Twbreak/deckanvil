"""牌桌上地牌的顏色：看這一面產哪些顏色的法術力。"""

import pytest

from deckanvil.viewer.server import land_colors


def _land(text="", produced=(), type_line="Land"):
    return {"type_line": type_line, "oracle_text": text, "produced_mana": list(produced), "layout": "normal"}


@pytest.mark.parametrize("card, want", [
    (_land("({T}: Add {R}.)", "R", "Basic Land — Mountain"), "R"),
    (_land("{T}: Add {W} or {U}.", "UW"), "WU"),
    (_land("{T}: Add {C}.", "C"), ""),
    (_land("{T}, Sacrifice this land: Search your library for a basic land card."), ""),
    (_land("{T}: Add {G}.", "G", "Creature — Elf Druid"), ""),
])
def test_single_faced(card, want):
    assert land_colors(card, card) == want


def test_double_faced_land_uses_only_its_own_side():
    """Scryfall 給雙面地的 produced_mana 是兩面合在一起的。"""
    red = {"name": "Red Path", "type_line": "Land", "oracle_text": "{T}: Add {R}."}
    white = {"name": "White Path", "type_line": "Land", "oracle_text": "{T}: Add {W}."}
    card = {"name": "Red Path // White Path", "layout": "modal_dfc", "type_line": "Land // Land",
            "produced_mana": ["R", "W"], "card_faces": [red, white]}
    assert land_colors(card, red) == "R"
    assert land_colors(card, white) == "W"
