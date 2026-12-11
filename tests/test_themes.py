"""牌組主題的自動歸類（themes.py）：相似度怎麼算、哪些會合併、代表牌組怎麼選。"""

from __future__ import annotations

from deckanvil.deck import parse_deck_text
from deckanvil.themes import group_themes, main_cards, similarity
from featuremark import feature


def deck(*cards: tuple[int, str], basics: str = "Mountain"):
    spells = sum(n for n, _ in cards)
    text = "Deck\n" + "\n".join(f"{n} {c}" for n, c in cards) + f"\n{60 - spells} {basics}\n"
    return parse_deck_text(text)


BURN = [(4, "Goblin Guide"), (4, "Monastery Swiftspear"), (4, "Lightning Bolt"), (4, "Lava Spike"),
        (4, "Rift Bolt"), (4, "Skewer the Critics"), (4, "Searing Blaze"), (4, "Eidolon of the Great Revel")]


def test_basic_lands_do_not_count():
    a = deck((4, "Goblin Guide"), basics="Mountain")
    b = deck((4, "Opt"), basics="Mountain")
    assert set(main_cards(a)) == {"goblin guide"}
    assert similarity(main_cards(a), main_cards(b)) == 0  # 都是 56 張 Mountain 也不算像
    snow = parse_deck_text("Deck\n20 Snow-Covered Island\n4 Opt\n")
    assert set(main_cards(snow)) == {"opt"}


def test_similarity_uses_the_smaller_deck_and_card_counts():
    a = main_cards(deck((4, "Lightning Bolt"), (4, "Goblin Guide")))
    b = main_cards(deck((2, "Lightning Bolt"), (2, "Opt")))
    assert similarity(a, b) == 0.5  # 重疊 2 張 ÷ 比較少那副的 4 張
    assert similarity(a, b) == similarity(b, a)
    assert similarity(a, main_cards(deck())) == 0


@feature("tournament.themes")
def test_variants_of_one_deck_share_a_theme():
    variant = BURN[:6] + [(4, "Light Up the Stage"), (4, "Fireblast")]
    control = deck((4, "Counterspell"), (4, "Brainstorm"), (4, "Ponder"), (4, "Lightning Bolt"), basics="Island")
    themes = group_themes([deck(*BURN), control, deck(*variant)], [1, 1, 3])
    assert themes == [{"decks": [0, 2], "rep": 2}, {"decks": [1], "rep": 1}]  # 代表牌組是人多的那副


def test_average_linkage_does_not_chain():
    # A 和 B 像、B 和 C 像，但 A 和 C 幾乎沒有一樣的牌：不能三副串成一群
    a = deck((4, "A1"), (4, "A2"), (4, "A3"), (4, "S1"), (4, "S2"), (4, "S3"))
    b = deck((4, "S1"), (4, "S2"), (4, "S3"), (4, "T1"), (4, "T2"), (4, "T3"))
    c = deck((4, "T1"), (4, "T2"), (4, "T3"), (4, "C1"), (4, "C2"), (4, "C3"))
    themes = group_themes([a, b, c])
    assert len(themes) == 2
    assert {0, 2} not in [set(t["decks"]) for t in themes]


def test_unreadable_decks_and_ties_are_stable():
    themes = group_themes([None, deck(*BURN), deck(*BURN)])
    assert themes == [{"decks": [0], "rep": 0}, {"decks": [1, 2], "rep": 1}]  # 人數一樣（沒給）取前面的
    assert group_themes([]) == []
