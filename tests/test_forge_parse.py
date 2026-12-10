from mtgsim.forge import parse_output

SAMPLE = """
Game 1 ended in 5123 ms. Ai(1)-Mono Red has won!

Game 2 ended in 8000 ms. Ai(2)-UW Control has won!

Game 3 ended in a Draw! Took 3000 ms.
"""


def test_parse_by_ai_index():
    t = parse_output(SAMPLE, "Mono Red", "UW Control")
    assert (t.wins, t.losses, t.draws) == (1, 1, 1)
    assert t.ms == 13123


def test_parse_falls_back_to_deck_name():
    t = parse_output("Game 1 ended in 10 ms. UW Control has won!", "Mono Red", "UW Control")
    assert (t.wins, t.losses) == (0, 1)


def test_card_script_and_deck_check():
    from mtgsim.forge import _parse_card_script, check_deck

    name, flags = _parse_card_script("Name:Some Combo Piece\nManaCost:2 U\nAI:RemoveDeck:All\nAI:RemoveDeck:Random\n")
    assert name == "Some Combo Piece" and flags == ["All", "Random"]
    index = {"some combo piece": ["All"], "fire": [], "island": []}
    missing, weak = check_deck(["Island", "Fire // Ice", "Some Combo Piece", "Brand New Card"], index)
    assert missing == ["Brand New Card"]
    assert weak == ["Some Combo Piece"]


def test_deck_size_problem_and_install_rejects_empty(tmp_path):
    import pytest

    from mtgsim.deck import parse_deck_text
    from mtgsim.forge import ForgeEnv, _install_deck, deck_size_problem

    assert "沒有任何主牌" in deck_size_problem(parse_deck_text(""))
    assert "沒有任何主牌" in deck_size_problem(parse_deck_text("About\nName X\n\nSideboard\n2 Island\n"))
    assert deck_size_problem(parse_deck_text("Deck\n30 Island\n")) == "主牌只有 30 張（至少要 40 張）"
    assert deck_size_problem(parse_deck_text("Deck\n40 Island\n")) is None
    assert deck_size_problem(parse_deck_text("Commander\n1 Atraxa\nDeck\n99 Island\n")) is None

    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")
    env = ForgeEnv(tmp_path / "forge", tmp_path / "user")
    with pytest.raises(ValueError, match="empty.txt：沒有任何主牌"):
        _install_deck(empty, env, "Constructed", db=None, used=set(), index={})
