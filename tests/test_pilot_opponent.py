"""只向對手模型提供決策當下可用的資訊。"""
from copy import deepcopy
from math import comb

import pytest

from deckanvil.pilot import opponent, prompt
from deckanvil.pilot.sample import SAMPLE_REQUEST
from deckanvil.pilot.tactics import RESPONSE_NAMES
from featuremark import feature


def risks(req, seen=()):
    return {r.name: r for r in opponent.estimate(req, list(seen))[1]}


@feature("pilot.opponent")
def test_private_data_and_hypotheses_do_not_change_estimate():
    req = deepcopy(SAMPLE_REQUEST)
    seen = ["Island", "Negate"]
    original = prompt.response_context(req, seen)
    req["state"]["opponent"].update(hand=[{"name": "Counterspell"}], deck=["Murder"], name="secret")
    req["card_texts"]["Private"] = {"text": "Counter target spell."}
    req.update(decklist=["Murder"], simulate=[{"kind": "response", "action": "Murder"}],
               previous={"targets": [["s1"]]}, seed=1)
    assert prompt.response_context(req, seen) == original
    assert "secret" not in original and "控制" in original
    assert set(risks(req)) == RESPONSE_NAMES == set(opponent.COSTS)


def test_hypergeometric_mixture_and_copy_cap():
    f = opponent.holding
    expected = sum(1 - comb(46, k) / comb(50, k) for k in range(1, 5)) / 4
    assert f(50, 4, 0, .4, False) == pytest.approx(.4 * expected)
    assert f(50, 4, 0, .4, True) == pytest.approx(expected)
    assert f(50, 4, 3, .4, True) == pytest.approx(4 / 5 * 4 / 50)
    assert f(50, 4, 4, .4, True) == f(50, 0, 0, .4, True) == 0
    assert f(50, 1, 0, .4, False) < f(50, 6, 0, .4, False)
    assert f(5, 5, 0, .4, True) == pytest.approx(1)


def test_public_cards_and_duplicates():
    req = deepcopy(SAMPLE_REQUEST)
    opp = req["state"]["opponent"]
    name = "Counterspell"
    prior = risks(req)[name].probability
    known = risks(req, [name] * 3)[name]
    assert prior < known.probability < 1
    assert known == risks(req, [name])[name]
    opp["graveyard"] = [{"id": 71, "name": name}] * 2
    opp["exile"] = [{"id": 80, "name": name, "token": True}, {"id": 81, "face_down": True}]
    assert risks(req)[name].spent == 1
    opp["graveyard"] = [{"id": i, "name": name} for i in range(4)]
    assert risks(req)[name].probability == 0
    opp.update(graveyard=[], hand_count=1, revealed_hand=[{"id": 20, "name": name}])
    assert risks(req)[name].revealed and risks(req)[name].probability == 1
    assert risks(req)["Negate"].probability == 0
    opp.update(hand_count=0, revealed_hand=[])
    assert not any(r.probability for r in risks(req).values())


def test_color_sources_do_not_change_holding_when_tapped():
    req = deepcopy(SAMPLE_REQUEST)
    base = risks(req)["Counterspell"]
    assert base.mana
    for c in req["state"]["battlefield"]["opponent"]:
        c["tapped"] = True
    tapped = risks(req)["Counterspell"]
    assert not tapped.mana and tapped.probability == base.probability
    req["state"]["battlefield"]["opponent"] = [{"id": 6, "name": "Dual"}]
    req["card_texts"]["Dual"] = {"text": "{T}: Add {U} or {W}."}
    assert not risks(req)["Negate"].mana
    req["state"]["battlefield"]["opponent"].append({"id": 7, "name": "Plains"})
    assert risks(req)["Negate"].mana and not risks(req)["Counterspell"].mana


def test_style_and_risk_are_advisory():
    req = deepcopy(SAMPLE_REQUEST)
    assert len(set(opponent.estimate(req, [])[0].values())) == 1
    assert risks(req, ["Wrath of God"])["Negate"].probability > risks(req, ["Goblin Guide"])["Negate"].probability
    req["actions"] = req["actions"][:1]
    req["card_texts"]["Lightning Strike"] = {"type": "Instant"}
    assert risks(req)["Negate"].relevant and not risks(req)["Essence Scatter"].relevant
    before = deepcopy(req)
    suggestion = opponent.advice(req, ["Island", "Negate"])
    assert "優先比較：Negate" in suggestion and "未經校準" in suggestion
    assert req == before
