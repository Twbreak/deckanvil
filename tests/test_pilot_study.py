import copy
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
    report = compare.benchmark(tmp_path, tmp_path)
    assert report["baseline"]["pooled"] == report["common_games"]
    assert report["paired"]["risk-off"]["delta_pp"] == 100
    assert report["arms"]["risk"]["lines_returned"] == 2
    assert report["arms"]["mcp"]["input_tokens"] == 200
    run["seed"] = 2
    (root / "run.json").write_text(json.dumps(run))
    with pytest.raises(ValueError):
        compare.compare(tmp_path)


@feature("pilot.study")
def test_payment_count_uses_current_error_instead_of_previous_rejection():
    req = dict(kind="priority", actions=[dict(id="a1", kind="spell", cost="{1}{R}")])
    records = [
        dict(obs=req, answer=dict(action="a1"), status=status, engine_error=reason)
        for status, reason in [("retry", "pay：已橫置"), ("ok", "Forge 已退回費用：pay 不夠付"),
                               ("ok", None), ("fallback", "沒有這個動作 id")]
    ]
    counts = compare.measure(records)
    compare.rates(counts)
    assert counts["payment_attempts"] == 3 and counts["payment_failure_rate"] == 2/3
    assert counts["payment_fallbacks"] == 0
    assert counts["payment_execution"] == counts["payment_rejected"] == 1
    assert counts["mcp_usage_rate"] is None
    assert compare.measure([records[0], records[0]])["consecutive_same_failure"] == 1


@feature("pilot.study")
def test_tool_calls_and_retries_are_not_separate_opportunities():
    rows = [dict(id=i, response=dict(tactical_prompt="simulate", simulation_calls=calls))
            for i, calls in [(1, [2, 1]), (1, []), (2, [])]]
    counts = compare.measure(rows)
    compare.rates(counts)
    assert counts["rpc_calls"] == 2 and counts["requested_lines"] == 3
    assert counts["tool_opportunities"] == 2 and counts["mcp_usage_rate"] == .5


@feature("pilot.study")
def test_audit_counts_strict_abort_as_forfeit(tmp_path):
    """嚴格模式重問到上限中止的局算棄權（沒贏），報表照樣產出；其他執行錯誤仍然擋下。"""
    for arm in study.ARMS:
        for seat in (0, 1):
            root = tmp_path / f"{arm}-{seat}"
            (root / "games").mkdir(parents=True)
            aborted = arm == "mcp" and seat == 1
            game = dict(index=0, file="game-000.json.gz", winner=None if aborted else 0)
            (root / "run.json").write_text(json.dumps(dict(seed=4, games=[game])))
            data = replay()
            if aborted:
                data["result"] = dict(turns=1, winner=None, error="java.lang.IllegalStateException: 評測決策重問上限：block")
            with gzip.open(root / "games/game-000.json.gz", "wt", encoding="utf8") as f:
                json.dump(data, f)
    assert compare.audit(tmp_path) == dict(games=6, detected_leaks=0, forfeits=dict(off=0, mcp=1, risk=0))
    report = {"arms": {arm: {"draws": int(arm == "mcp")} for arm in study.ARMS}}
    compare.attach_audit(report, tmp_path)
    assert report["arms"]["mcp"] == {"draws": 0, "forfeits": 1}
    data["result"]["error"] = "java.lang.NullPointerException"
    with gzip.open(tmp_path / "mcp-1/games/game-000.json.gz", "wt", encoding="utf8") as f:
        json.dump(data, f)
    with pytest.raises(ValueError):
        compare.audit(tmp_path)


@feature("pilot.study")
def test_payment_diagnostics_distinguish_quantity_and_trigger_errors():
    rows = [dict(status="retry", engine_error="pay 不夠付：還欠 {1}（這個動作要付 {1}{R}）"),
            dict(status="ok", engine_error="Forge 已退回費用：pay 不夠付：還欠 {1}"),
            dict(status="fallback", obs=dict(kind="trigger_choices", pay_cost="{2}{R}"),
                 engine_error="x 不能是 1，可以是 [0]")]
    stats = compare.measure(rows)
    compare.rates(stats)
    assert stats["missing_one_generic"] == stats["payment_attempts"] == 2
    assert stats["trigger_payment_exhausted"] == 1
    assert stats["all_payment_attempts"] == stats["all_payment_failures"] == 3


@feature("pilot.study")
def test_comparisons_require_distinct_settled_lines_in_one_answer():
    a = dict(status="resolved", line=[dict(kind="priority", action="a1")])
    b = dict(status="game_over", line=[dict(kind="priority", action="pass")])
    counter = dict(a, line=[*a["line"], dict(kind="response", action="Counterspell")])

    def row(key, *results):
        return dict(id=key, response=dict(tactical_prompt=prompt.TACTICAL_RESULT + json.dumps(results)))

    counts = compare.measure([row(1, a, a, dict(b, status="needs_choice")), row(1, b),
                              row(2, a, counter), row(3, a, b), row(3, a, b)])
    assert counts["compared_lines_decisions"] == 2
    assert counts["distinct_openers_decisions"] == 1


@feature("pilot.tactics")
def test_flat_preview_sources_are_local_to_this_decision():
    req = dict(mana_sources=[dict(id=37, colors="RU"), dict(id=51, colors="R")],
               state={"you": {"mana_pool_colors": "WW"}})
    schema = prompt.tactical_schema(req)
    short, advanced = schema["properties"]["simulate"]["anyOf"]
    assert short["items"]["properties"]["pay"]["items"]["enum"] == [
        "37:R", "37:U", "51:R", "pool:W", "life"]
    steps = {v["properties"]["kind"]["enum"][0]: v for v in advanced["items"]["items"]["anyOf"]}
    assert "pattern" in steps["priority"]["properties"]["pay"]["items"]
    assert prompt.tactical_schema({}) is prompt.TACTICAL_SCHEMA
    assert prompt.tactical_schema({"mana_sources": [{"id": 7, "colors": ""}]}) is prompt.TACTICAL_SCHEMA
    assert "37:R" not in json.dumps(prompt.TACTICAL_SCHEMA)


@feature("pilot.study")
def test_preview_contrast_and_isolation_counts():
    a = dict(status="resolved", view="A", line=[dict(action="a1")])
    b = dict(status="resolved", view="A", line=[dict(action="a2")])
    c = dict(b, view="B", isolated_retry=True)
    rows = [dict(response=dict(tactical_prompt=prompt.TACTICAL_RESULT + json.dumps(pair)))
            for pair in [[a, b], [a, c], [b, c]]]
    stats = compare.measure(rows)
    assert stats["distinct_openers_decisions"] == 2
    assert stats["distinct_result_decisions"] == 1
    assert stats["unique_preview_lines"] == stats["unique_settled_lines"] == 5
    assert stats["repeated_preview_lines"] == 1
    assert stats["isolated_retries"] == stats["isolated_settled"] == 2


@feature("pilot.study")
def test_followups_require_same_prefix_and_a_later_call():
    move = dict(kind="priority", action="a2", pay=["37:R"])
    other = dict(move, action="a3")
    pending = dict(line=[move], status="needs_choice", kind="scry")
    rejected = dict(line=[other], status="illegal", payment="還欠 {1}")
    resumed = dict(line=[move, dict(kind="scry", cards=[], bottom=[11])], status="resolved")
    repaired = dict(line=[dict(other, pay=["37:R", "5:R"])], status="needs_choice")
    same = [pending, rejected, resumed, repaired]
    assert compare.followup_counts(same, [4])["choice_continued"] == 0
    stats = compare.followup_counts(same, [2, 2])
    assert stats["choice_continued"] == stats["choice_continued_settled"] == 1
    assert stats["payment_continued"] == 1 and not stats["payment_continued_settled"]
    assert not compare.followup_counts(same, [2, 1])


@feature("pilot.study")
def test_measure_reads_error_objects_and_budgets():
    """第 23 版的推演紀錄：error 物件取代 payment 字串，沒有執行的請求在 plan_errors，額度在 budget。"""
    move = dict(kind="priority", action="a2", pay=["37:R"])
    rejected = dict(line_id=1, line=[move], status="illegal",
                    error=dict(code="INSUFFICIENT_MANA", field="pay", retryable=True, missing="{1}"))
    target = dict(line_id=2, line=[dict(move, action="a3")], status="illegal",
                  error=dict(code="INVALID_TARGET", field="targets", retryable=True))
    repaired = dict(line_id=3, line=[dict(move, pay=["37:R", "5:R"])], status="resolved")
    response = dict(tactical_prompt=prompt.TACTICAL_RESULT + json.dumps([rejected, target, repaired]),
                    simulation_calls=[2, 1], budget=dict(simulations=2, format_fixes=1),
                    plan_errors=[dict(code="INVALID_PLAN_FORMAT", field="simulate", retryable=True, message="最多四條路線")])
    stats = compare.measure([dict(response=response, engine_error="pay 不夠付：還欠 {R}", obs=dict(kind="priority"))])
    assert stats["format_fixes"] == 1 and stats["budget_simulations"] == 2
    assert stats["tool_errors"] == 1 and stats["plan_errors_INVALID_PLAN_FORMAT"] == 1
    assert stats["preview_errors_INSUFFICIENT_MANA"] == stats["preview_errors_INVALID_TARGET"] == 1
    assert stats["preview_payment_errors"] == 1  # 只有付款錯誤可以 repair
    assert stats["payment_pending"] == stats["payment_continued_settled"] == 1
    assert stats["live_errors_INSUFFICIENT_MANA"] == 1
    compare.rates(stats)
    assert stats["settle_rate"] == 1 / 3 and stats["payment_repair_settle_rate"] == 1
    assert stats["choice_continue_rate"] is None


@feature("pilot.study")
def test_unchanged_retries_are_counted():
    """重問時原封不動重送的次數：比對時不看橋接訊息的 type、id。第一次問的不算。"""
    obs = dict(copy.deepcopy(SAMPLE_REQUEST), kind="order")
    again = dict(obs, attempt=2, error="要選 2～2 張", previous={"cards": [], "type": "answer", "id": 4})
    rows = [dict(id=4, obs=obs, answer={"cards": []}, status="retry", engine_error="要選 2～2 張"),
            dict(id=4, obs=again, answer={"cards": []}, status="retry", engine_error="要選 2～2 張"),
            dict(id=4, obs=again, answer={"cards": [1, 2]}, status="ok")]
    stats = compare.measure(rows)
    assert (stats["reasks"], stats["reasks_unchanged"]) == (2, 1)


@feature("pilot.study")
def test_study_can_use_another_openai_server(monkeypatch, tmp_path):
    """第二個模型用自己的伺服器：--base-url 原樣傳給駕駛，不給時是本機 vLLM。"""
    import sys

    seen = []
    monkeypatch.setenv("DECKANVIL_STRICT_PILOT", "")  # main 會設成 1，測完要還原
    monkeypatch.setattr(study, "run_local", lambda args, env, db: seen.append(args.base_url))
    monkeypatch.setattr(study, "CardDB", lambda path: type("DB", (), {"cards": {}})())
    base = ["study", "--forge", str(tmp_path), "--user", str(tmp_path), "--out", str(tmp_path / "o"), "--arms", "off", "--vllm"]
    for extra in ([], ["--base-url", "http://127.0.0.1:8081/v1"]):
        monkeypatch.setattr(sys, "argv", base + extra)
        study.main()
    assert seen == ["http://127.0.0.1:8000/v1", "http://127.0.0.1:8081/v1"]
