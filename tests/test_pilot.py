from featuremark import feature
from deckanvil.pilot.backends import ForgeBackend, price
from deckanvil.pilot.prompt import ANSWER_FIELDS, deck_block, render_request

HELLO = {
    "type": "hello", "game": 0, "seat": 0,
    "players": [
        {"ref": "p0", "name": "Pilot(1)-Red", "deck": "Red", "pilot": "agent"},
        {"ref": "p1", "name": "Ai(2)-Blue", "deck": "Blue", "pilot": "forge"},
    ],
    "deck": [
        {"name": "Mountain", "count": 20, "cost": "no cost", "type": "Basic Land - Mountain", "text": "({T}: Add {R}.)"},
        {"name": "Play with Fire", "count": 4, "cost": "{R}", "type": "Instant", "text": "Play with Fire deals 2 damage to any target."},
    ],
}

REQ = {
    "type": "decide", "id": 3, "kind": "priority", "attempt": 1,
    "state": {
        "turn": 3, "active": "you", "phase": "MAIN1",
        "you": {"ref": "p0", "life": 20, "library": 50, "hand": [{"id": 11, "name": "Play with Fire"}],
                "lands_played_this_turn": 0, "graveyard": []},
        "opponent": {"ref": "p1", "life": 18, "library": 50, "hand_count": 6, "graveyard": []},
        "battlefield": {"you": [{"id": 31, "name": "Mountain", "tapped": True}],
                        "opponent": [{"id": 45, "name": "Lyra Dawnbringer", "power": 5, "toughness": 5, "sick": True}]},
        "stack": [],
    },
    "recent": ["Ai(2)-Blue cast Lyra Dawnbringer"],
    "card_texts": {"Lyra Dawnbringer": {"cost": "{3}{W}{W}", "type": "Creature - Angel", "text": "Flying, first strike, lifelink", "pt": "5/5"},
                   "Play with Fire": {"cost": "{R}", "type": "Instant", "text": "..."}},
    "actions": [
        {"id": "pass", "kind": "pass", "text": "讓過（進入下一個步驟）"},
        {"id": "a1", "kind": "spell", "card": 11, "name": "Play with Fire", "from": "Hand", "cost": "{R}",
         "text": "Play with Fire deals 2 damage to any target.",
         "targets": [{"slot": 0, "min": 1, "max": 1, "candidates": [
             {"ref": "p1", "text": "對手"}, {"ref": 45, "text": "Lyra Dawnbringer 5/5（對手的，Battlefield）"}]}]},
    ],
}


def test_deck_block_lists_cards():
    text = deck_block(HELLO)
    assert "p0" in text and "Play with Fire" in text and "Blue" in text


def test_render_priority_request():
    text = render_request(REQ, "對手可能有反制", {"Mountain", "Play with Fire"})
    assert "a1：施放 [11] Play with Fire" in text
    assert "p1 = 對手" in text and "45 = Lyra" in text
    assert "Lyra Dawnbringer {3}{W}{W}" in text          # 不在牌組裡的牌附上規則敘述
    assert "Play with Fire {R} — Instant — ..." not in text  # 牌組裡的牌不重複
    assert "對手可能有反制" in text
    assert "召喚失調" in text and "橫置" in text


def test_render_retry_shows_error():
    req = dict(REQ, attempt=2, error="這組目標不合法", previous={"action": "a1", "targets": [["31"]]})
    text = render_request(req, "", set())
    assert "被引擎拒絕" in text and "這組目標不合法" in text


def test_mulligan_at_turn_zero():
    req = {"kind": "mulligan", "state": {"turn": 0}, "hand": [{"id": 1, "name": "Mountain"}],
           "on_play": True, "cards_to_bottom_if_keep": 0}
    text = render_request(req, "", set())
    assert "開局" in text and "先手" in text


def test_answer_fields_cover_kinds():
    assert set(ANSWER_FIELDS) == {"mulligan", "tuck", "priority", "attack", "block", "choose"}


def test_forge_backend_delegates():
    b = ForgeBackend(keep_prompts=True)
    b.start_game(HELLO)
    d = b.decide(REQ)
    assert d.answer["delegate"] is True and d.prompt


def test_price():
    usage = {"input_tokens": 1_000_000, "output_tokens": 0, "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0}
    assert price("claude-sonnet-5-5", usage) == 2.0
    assert price("unknown-model", usage) == 0.0


@feature("pilot.optional_choices")
def test_choose_is_asked_answered_and_described():
    from deckanvil.pilot.backends import Decision, PassBackend
    from deckanvil.pilot.bridge import describe_choice
    from deckanvil.pilot.prompt import answer_problem, render_actions

    req = {"kind": "choose", "purpose": "trigger", "card": 5, "name": "Boggart Mischief", "text": "you may blight 1", "min": 1,
           "max": 1, "options": [{"ref": "yes", "text": "要"}, {"ref": "no", "text": "不要"}]}
    text = "\n".join(render_actions(req))
    assert "Boggart Mischief" in text and "yes = 要" in text and "選 1 個" in text
    assert answer_problem("choose", {"choices": ["yes"]}) is None and answer_problem("choose", {"choices": "yes"})
    assert describe_choice(req, Decision({"choices": ["yes"]})) == "Boggart Mischief：要"
    assert PassBackend().decide(req).answer == {"choices": ["no"]}

    paid = {"kind": "priority", "actions": [{"id": "a1", "kind": "spell", "card": 6, "name": "Torch", "text": "2 damage",
                                             "cost": "{R}", "optional_costs": ["Bargain"]}]}
    assert "加付：Bargain" in render_actions(paid)[0]
    assert "加付 Bargain" in describe_choice(paid, Decision({"action": "a1"}))
