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
