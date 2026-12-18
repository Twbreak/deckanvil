import gzip
import json

import pytest

from deckanvil.pilot import calibrate, compare, opponent, prompt, study
from deckanvil.pilot.sample import SAMPLE_REQUEST
from featuremark import feature


def replay(hidden="Shock"):
    players = [{"seat": 0, "zones": {}},
               {"seat": 1, "library": 50, "deck": ["private"],
                "zones": {"hand": [{"name": hidden}],
                          "battlefield": [{"id": 1, "name": "private", "faceDown": True}]}}]
    state = dict(active=0, turn=1, phase="MAIN1", players=players)
    return dict(source="forge-events", seed=4, game=0, result=dict(turns=1, winner=0),
                steps=[dict(kind="PHASE", state=state)] * 2)


@feature("pilot.calibration")
def test_public_projection_and_labels(monkeypatch):
    calls = []

    def spy(req, seen):
        calls.append((req, seen))
        return opponent.estimate(req, seen)

    monkeypatch.setattr(calibrate, "estimate", spy)
    a, = calibrate.observations(replay())
    b, = calibrate.observations(replay("private"))
    assert calls[0] == calls[1]
    assert "private" not in str(calls) and "Shock" not in str(calls)
    assert [x[:2] for x in a] == [x[:2] for x in b]
    assert sum(y for _, _, y in a) == 1 and not any(y for _, _, y in b)


@feature("pilot.calibration")
def test_holdout_and_duplicates(tmp_path):
    for i in range(31):
        game = replay()
        game["game"] = i % 29
        if i == 30:
            game["result"]["timedOut"] = True
        with gzip.open(tmp_path / f"game-{i}.json.gz", "wt") as f:
            json.dump(game, f)
    sets, counts = calibrate.collect(tmp_path)
    assert counts["fit"] + counts["test"] == 29
    assert counts["duplicate"] == counts["skipped"] == 1
    assert all(sets.values())
    assert calibrate.collect(tmp_path) == (sets, counts)


@feature("pilot.calibration")
def test_shrink_and_score():
    with pytest.raises(ValueError):
        calibrate.fit([[("Shock", .5, 0)]])
    rows = [[("Shock", .5, 1), ("Murder", 0, 0)]]
    factors = calibrate.fit(rows)
    assert factors["Shock"] == 21 / 20.5
    assert opponent.adjust(1, .01) == 1
    assert opponent.adjust(0, 20) == 0
    report = calibrate.score(rows, factors)
    assert report["brier"] == .125
    assert report["adjusted"] < .125
    assert report["bins"][1]["rate"] == 1


@feature("pilot.study")
def test_only_numeric_factors_reach_advice(tmp_path):
    p = tmp_path / "model.json"
    data = dict(factors=dict.fromkeys(opponent.COSTS, 2), test="private")
    p.write_text(json.dumps(data))
    factors = study.load_factors(p)
    for risk in (False, True):
        text = prompt.response_context(SAMPLE_REQUEST, [], risk=risk, factors=factors)
        assert "Shock" in text and "private" not in text
        assert ("歷史對局校準" in text) == risk
        assert ("優先比較" in text) == risk
    data["factors"]["Shock"] = "private"
    p.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        study.load_factors(p)


@feature("pilot.study")
def test_paired_report(tmp_path):
    for arm in study.ARMS:
        for seat in (0, 1):
            root = tmp_path / f"{arm}-{seat}"
            (root / "games").mkdir(parents=True)
            cfg = dict(model="test", stops=[], hide_opponent=True, tactics=arm != "off", risk=arm == "risk")
            game = dict(index=0, turns=5, ms=2, winner=seat if arm == "risk" else 1-seat)
            run = dict(seed=1, finished=True, cancelled=False, games=[game], pilot_config={seat: cfg},
                       deck_snapshots=[], pilot_stats={seat: dict(decisions=1)})
            (root / "run.json").write_text(json.dumps(run))
            (root / "decisions.jsonl").write_text('{"usage":{"input_tokens":100}}')
            suffix = prompt.TACTICAL_RESULT + '[{"line":[]}]' if arm == "risk" else ""
            with gzip.open(root / "games/game-000.pilot.jsonl.gz", "wt") as f:
                json.dump({"response": {"tactical_prompt": suffix}}, f)
    report = compare.compare(tmp_path)
    assert report["paired"]["risk-off"]["delta_pp"] == 100
    assert report["arms"]["risk"]["lines_returned"] == 2
    assert report["arms"]["mcp"]["input_tokens"] == 200
    run["seed"] = 2
    (root / "run.json").write_text(json.dumps(run))
    with pytest.raises(ValueError):
        compare.compare(tmp_path)
