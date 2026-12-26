"""賽後才比較三組結果。只讀取 run、用量與推演紀錄，另可選擇賽後資訊隔離稽核。"""
import argparse
import gzip
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from ..stats import wilson
from .errors import classify
from .prompt import TACTICAL_RESULT, continuation
from .study import ARMS


def payment_attempt(row):
    """只統計含法術力費用的施放、啟動、觸發及選付。重問是新的嘗試。"""
    req = row.get("obs") or {}
    ans = row.get("answer") or {}
    kind = req.get("kind")
    err = row.get("engine_error") or ""
    detail = err.partition("Forge 已退回費用：")[2] or err
    failed = detail.startswith(("pay", "付不起", "無法在指定支付來源", "已經付清", "法術力池裡",
                                "付款途中", "不用付法術力", "不支付時 pay", "x 是 0"))
    if failed or ans.get("payment_error"):
        return "execution" if row.get("status") == "ok" else "rejected"
    if kind == "priority":
        action = next((a for a in req.get("actions", []) if a["id"] == ans.get("action")), {})
        cost = action.get("cost") or ""
        if action.get("kind") in ("land", "pass") or not re.search(r"\{(?!0\})[^}]+\}", cost):
            return None
    elif kind == "trigger_choices" and req.get("pay_cost"):
        if req.get("x") is not None and not ans.get("x"):
            return None
    elif not (kind == "effect_options" and req.get("pay_cost") and ans.get("modes") == [0]):
        return None
    return "paid" if row.get("status") == "ok" and not err else None


def followup_counts(results, calls):
    """比較兩輪完整的 MCP 回傳。每個待補前綴只算一次，不猜模型的意圖。"""
    counts = Counter()
    if not calls or sum(calls) != len(results) or not all(r.get("line") for r in results):
        return counts
    seen = set()
    for first in results[:calls[0]]:
        prefix = first["line"]
        key = json.dumps(prefix, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        if first.get("status") == "needs_choice":
            kind = "choice"
            matches = [r for r in results[calls[0]:] if len(r["line"]) > len(prefix)
                       and r["line"][:len(prefix)] == prefix
                       and r["line"][len(prefix)].get("kind") == first.get("kind")]
        elif continuation(first)[0] == "repair":  # 第 22 版以前看 payment 字串，之後看 error.field
            kind = "payment"
            matches = [r for r in results[calls[0]:] if r["line"][0] != prefix[0]
                       and dict(r["line"][0], pay=None) == dict(prefix[0], pay=None)]
        else:
            continue
        counts[kind + "_pending"] += 1
        counts[kind + "_continued"] += bool(matches)
        counts[kind + "_continued_settled"] += any(
            r.get("status") in ("resolved", "game_over") for r in matches)
    return counts


def measure(rows):
    stats = Counter()
    opportunities, used = set(), set()
    compared, alternatives, contrasts = set(), set(), set()
    last_failure = None
    for i, row in enumerate(rows):
        if row.get("type", "decision") != "decision":
            continue
        payment = payment_attempt(row)
        obs = row.get("obs") or {}
        if (not payment and obs.get("kind") == "trigger_choices" and obs.get("pay_cost")
                and row.get("status") in ("retry", "fallback") and row.get("engine_error")):
            # 題型或次數錯誤還沒進入明細驗證，另列以保留跨版本可比性。
            stats["trigger_payment_invalid"] += 1
            stats["trigger_payment_exhausted"] += row["status"] == "fallback"
        if payment in ("execution", "rejected"):
            failure = ((row.get("obs") or {}).get("state"), row.get("answer"), row.get("engine_error"))
            stats["consecutive_same_failure"] += failure == last_failure
            last_failure = failure
        else:
            last_failure = None
        if row.get("engine_error"):
            # 引擎退回或施放失敗的原因分類（errors.py），舊紀錄也能重算
            stats["live_errors_" + classify(row["engine_error"], obs.get("kind"))["code"]] += 1
        if obs.get("previous") is not None:
            # 引擎退回之後的重問：答案有沒有改。原封不動重送表示模型沒有看懂錯誤
            before = {k: v for k, v in obs["previous"].items() if k not in ("type", "id")}
            stats["reasks"] += 1
            stats["reasks_unchanged"] += before == row.get("answer")
        if payment:
            stats["payment_attempts"] += 1
            detail = (row.get("engine_error") or "").split("Forge 已退回費用：")[-1]
            stats["missing_one_generic"] += detail.split("（", 1)[0] == "pay 不夠付：還欠 {1}"
            stats["payment_" + payment] += 1
            stats["payment_fallbacks"] += payment != "paid" and row.get("status") == "fallback"
        response = row.get("response") or {}
        suffix = response.get("tactical_prompt", "")
        if not suffix:
            continue
        key = row.get("id", i)
        opportunities.add(key)
        stats["tool_prompts"] += 1
        stats["risk_prompts"] += "牌型線索：" in suffix
        calls = response.get("simulation_calls")
        budget = response.get("budget")
        if budget:  # 第 23 版起：推演和格式修正分開計次，沒有執行的請求記在 plan_errors
            stats["budget_simulations"] += budget["simulations"]
            stats["format_fixes"] += budget["format_fixes"]
            stats["continuations"] += budget.get("continuations", 0)
            for problem in response.get("plan_errors", []):
                stats["tool_errors"] += 1
                stats["plan_errors_" + problem.get("code", "TOOL_FAILURE")] += 1
        if calls:
            stats["rpc_calls"] += len(calls)
            stats["requested_lines"] += sum(calls)
        if calls or (calls is None and TACTICAL_RESULT in suffix):
            used.add(key)
            stats["simulation_decisions"] += 1
        if TACTICAL_RESULT in suffix:
            # 同一次回答所見的結算，不能跨退件累加成一次比較。
            lines, moves, endings, attempts = set(), set(), set(), set()
            results = json.loads(suffix.split(TACTICAL_RESULT, 1)[1])
            stats.update(followup_counts(results, calls))
            for result in results:
                stats["lines_returned"] += "line" in result
                stats["resolved_lines"] += result.get("status") in ("resolved", "game_over")
                stats["tool_errors"] += "error" in result and "line" not in result  # 第 22 版以前的格式錯誤
                error = result.get("error")
                if isinstance(error, dict):
                    stats["preview_errors_" + error["code"]] += 1
                line = result.get("line")
                if line:
                    plan = json.dumps(line, sort_keys=True)
                    if plan not in attempts:
                        stats["unique_preview_lines"] += 1
                        stats["unique_settled_lines"] += result.get("status") in ("resolved", "game_over")
                        attempts.add(plan)
                    else:
                        stats["repeated_preview_lines"] += 1
                status = result.get("status")
                if status in ("illegal", "needs_choice", "diverged", "resolved", "game_over"):
                    stats["preview_" + status] += 1
                if result.get("isolated_retry"):
                    stats["isolated_retries"] += 1
                    stats["isolated_settled"] += status in ("resolved", "game_over")
                if continuation(result)[0] == "repair":
                    stats["preview_payment_errors"] += 1
                if line and status in ("resolved", "game_over"):
                    if result.get("view") or status == "game_over":
                        endings.add(json.dumps([status, result.get("view"), result.get("winner"),
                                                result.get("life")], sort_keys=True))
                    lines.add(json.dumps(line, sort_keys=True))
                    first = line[0]
                    moves.add(json.dumps([first.get("action"), first.get("pay", []),
                                          first.get("targets", []), first.get("modes", []),
                                          first.get("x", 0)], sort_keys=True))
            if len(lines) >= 2:
                compared.add(key)
            if len(moves) >= 2:
                alternatives.add(key)
                if len(endings) >= 2:
                    contrasts.add(key)
    stats["distinct_result_decisions"] = len(contrasts)
    stats["compared_lines_decisions"] = len(compared)
    stats["distinct_openers_decisions"] = len(alternatives)
    stats["tool_opportunities"] = len(opportunities)
    stats["tool_uses"] = len(used)
    return stats


def rates(stats):
    stats["all_payment_attempts"] = stats["payment_attempts"] + stats["trigger_payment_invalid"]
    stats["all_payment_failures"] = stats["payment_rejected"] + stats["payment_execution"] + stats["trigger_payment_invalid"]
    n = stats["all_payment_attempts"]
    stats["all_payment_failure_rate"] = stats["all_payment_failures"] / n if n else None
    for key in ("payment_attempts", "payment_rejected", "payment_execution", "payment_paid",
                "payment_fallbacks", "simulation_decisions", "lines_returned", "tool_errors",
                "rpc_calls", "requested_lines", "resolved_lines", "tool_opportunities", "tool_uses"):
        stats.setdefault(key, 0)
    stats["payment_failures"] = stats["payment_rejected"] + stats["payment_execution"]
    for key, num, den in (("payment_failure_rate", "payment_failures", "payment_attempts"),
                          ("mcp_usage_rate", "tool_uses", "tool_opportunities")):
        stats[key] = stats[num] / stats[den] if stats[den] else None
    # 第 15 階段的流程指標：推演結算、補選接續、付款修正後結算
    for key, num, den in (("settle_rate", "resolved_lines", "lines_returned"),
                          ("choice_continue_rate", "choice_continued", "choice_pending"),
                          ("payment_repair_settle_rate", "payment_continued_settled", "payment_pending")):
        stats[key] = stats.get(num, 0) / stats[den] if stats.get(den) else None


def summarize(root, arm, pairs):
    stats = Counter()
    outcomes = {}
    trials = []
    for seat in (0, 1):
        folder = root / f"{arm}-{seat}"
        run = json.loads((folder / "run.json").read_text(encoding="utf8"))
        cfg = run["pilot_config"][str(seat)]
        if not run["finished"] or run["cancelled"] or not cfg["hide_opponent"] or not run["games"]:
            raise ValueError(f"未完成或未遮蔽 {folder}")
        if bool(cfg.get("tactics")) != (arm != "off") or cfg.get("risk", False) != (arm == "risk"):
            raise ValueError(f"評測組別設定錯誤 {folder}")
        decks = tuple(hashlib.sha256((folder / path).read_bytes()).digest() for path in run["deck_snapshots"])
        signature = (run["seed"], cfg["model"], cfg["stops"], decks, cfg.get("num_ctx"),
                     cfg.get("think"), cfg.get("sample_seed", run["seed"]), cfg.get("temperature", 0))
        if pairs.setdefault("common", signature[:3] + signature[4:]) != signature[:3] + signature[4:]:
            raise ValueError("兩個座位的評測條件不同")
        if arm == "risk" and pairs.setdefault("factors", cfg.get("calibration")) != cfg.get("calibration"):
            raise ValueError("校準係數不同")
        if pairs.setdefault(seat, signature) != signature:
            raise ValueError("種子、模型、停點或牌組不同")
        pilot = run["pilot_stats"][str(seat)]
        if cfg.get("strict_pilot") and pilot.get("delegated"):
            raise ValueError("評測有委派")
        settings = {k: cfg.get(k) for k in ("backend", "strict_pilot", "instructions", "repetition_penalty",
                                           "max_tokens", "chat_template_kwargs")}
        if pairs.setdefault("settings", settings) != settings:
            raise ValueError("推論設定不同")
        stats.update(pilot)
        for line in (folder / "decisions.jsonl").read_text(encoding="utf8").splitlines():
            decision = json.loads(line)
            stats.update(decision.get("usage") or {})
            if decision.get("kind") == "mulligan" and decision["attempt"] == 1:
                key = ("opening", seat, decision["game"])
                if pairs.setdefault(key, decision["options"]) != decision["options"]:
                    raise ValueError("配對起手不同")
        for game in run["games"]:
            key = seat, game["index"]
            if key in outcomes or game.get("error") or game.get("timedOut") or not game["turns"]:
                raise ValueError(f"無效對局 {folder}")
            outcomes[key] = int(game["winner"] == seat)
            stats["draws"] += game["winner"] not in (0, 1)
            stats["game_ms"] += game["ms"]
            with gzip.open(folder / "games" / f"game-{key[1]:03}.pilot.jsonl.gz", "rt", encoding="utf8") as f:
                counts = measure(map(json.loads, f))
                stats.update(counts)
                trials.append(dict(seat=seat, index=game["index"], win=outcomes[key], **counts))
    if arm != "risk" and stats["risk_prompts"]:
        raise ValueError("基準組混入風險提示")
    n, wins = len(outcomes), sum(outcomes.values())
    rates(stats)
    stats["seconds"] = round(stats["seconds"], 2)
    return outcomes, dict(stats, trials=trials, games=n, wins=wins, win_rate=wins/n, wilson95=wilson(wins, n))


def compare(root):
    pairs, outcomes, arms, differences = {}, {}, {}, {}
    for arm in ARMS:
        outcomes[arm], arms[arm] = summarize(root, arm, pairs)
    for a, b in (("mcp", "off"), ("risk", "off"), ("risk", "mcp")):
        if outcomes[a].keys() != outcomes[b].keys():
            raise ValueError("對局無法配對")
        changes = [v - outcomes[b][k] for k, v in outcomes[a].items()]
        differences[f"{a}-{b}"] = dict(delta_pp=100*sum(changes)/len(changes),
                                      gained=changes.count(1), lost=changes.count(-1))
    return dict(seed=pairs[0][0], model=pairs[0][1], settings=pairs["settings"],
                openings_checked=sum(k[0] == "opening" for k in pairs if isinstance(k, tuple)),
                arms=arms, paired=differences)


def pool_trials(trials):
    totals = Counter()
    for trial in trials:
        totals.update({k: v for k, v in trial.items() if k not in ("index", "seat")})
        totals["games"] += 1
    rates(totals)
    totals["win_rate"] = totals["win"] / totals["games"]
    return dict(totals)


def audit(root):
    """僅限賽後。用全知回放核對結果和可見性，僅輸出計數。"""
    from .records import find_leaks

    games = leaks = 0
    forfeits = Counter()
    for arm in ARMS:
        for seat in (0, 1):
            folder = root / f"{arm}-{seat}"
            run = json.loads((folder / "run.json").read_text(encoding="utf8"))
            for game in run["games"]:
                path = folder / "games" / game["file"]
                with gzip.open(path, "rt", encoding="utf8") as f:
                    replay = json.load(f)
                result = replay["result"]
                if is_forfeit(result) and game["winner"] is None:
                    # 嚴格模式：駕駛重問到上限仍不合法就中止，算這個座位沒贏（不替它換成合法動作）
                    result = {k: v for k, v in result.items() if k != "error"}
                    forfeits[arm] += 1
                if (result.get("timedOut") or result.get("error") or replay["game"] != game["index"]
                        or result["winner"] != game["winner"] or run["seed"] != replay["seed"]):
                    raise ValueError(f"對局結果不符或有執行錯誤 {path}")
                games += 1
            leaks += len(find_leaks(folder))
    return dict(games=games, detected_leaks=leaks, forfeits={arm: forfeits[arm] for arm in ARMS})


STRICT_ABORT = "評測決策重問上限"


def is_forfeit(result) -> bool:
    """嚴格評測中，駕駛同一題重問到上限仍答不合法，Forge 中止這局。"""
    return STRICT_ABORT in str(result.get("error") or "")


def attach_audit(report, root):
    checks = audit(root)
    for arm, count in checks["forfeits"].items():
        summary = report["arms"][arm]
        # 未稽核時 winner=None 一律算和局。稽核後只保留真正的和局。
        summary["draws"] += summary.get("forfeits", 0) - count
        summary["forfeits"] = count
    report["audit"] = checks


def benchmark(root, baseline=None):
    report = compare(root)
    trials = [t for arm in report["arms"].values() for t in arm["trials"]]
    report["pooled"] = pool_trials(trials)
    if baseline is not None:
        old = compare(baseline)
        if old["seed"] != report["seed"]:
            raise ValueError("基準種子不符")
        for seat in (0, 1):
            def fingerprints(folder):
                folder = folder / f"off-{seat}"
                paths = json.loads((folder / "run.json").read_text(encoding="utf8"))["deck_snapshots"]
                return [hashlib.sha256((folder / p).read_bytes()).digest() for p in paths]
            if fingerprints(root) != fingerprints(baseline):
                raise ValueError("基準牌組不符")
        old_trials = [t for arm in old["arms"].values() for t in arm["trials"]]
        keys = {(t["seat"], t["index"]) for t in old_trials}
        matched = [t for t in trials if (t["seat"], t["index"]) in keys]
        if len(matched) != len(old_trials):
            raise ValueError("缺少對應基準局")
        report["baseline"] = dict(model=old["model"], pooled=pool_trials(old_trials),
                                  arms={k: pool_trials(v["trials"]) for k, v in old["arms"].items()})
        report["common_games"] = pool_trials(matched)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--audit", action="store_true", help="賽後另讀取完整回放核對資訊隔離")
    args = parser.parse_args()
    report = benchmark(args.root, args.baseline)
    if args.audit:
        attach_audit(report, args.root)
    result = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(result + "\n", encoding="utf8")
    else:
        print(result)
