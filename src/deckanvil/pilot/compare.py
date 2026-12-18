"""賽後才比較三組結果。只讀取 run、用量與推演紀錄，不載入全知回放。"""
import argparse
import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path

from ..stats import wilson
from .prompt import TACTICAL_RESULT
from .study import ARMS


def summarize(root, arm, pairs):
    stats = Counter()
    outcomes = {}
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
        stats.update(run["pilot_stats"][str(seat)])
        for line in (folder / "decisions.jsonl").read_text(encoding="utf8").splitlines():
            decision = json.loads(line)
            stats.update(decision.get("usage") or {})
            if decision.get("status") == "fallback":
                reason = decision.get("rejected") or ""
                stats["payment_fallbacks"] += reason.startswith(("pay", "pay_from", "付不起", "無法在指定支付來源"))
        for game in run["games"]:
            key = seat, game["index"]
            if key in outcomes or game.get("error") or game.get("timedOut") or not game["turns"]:
                raise ValueError(f"無效對局 {folder}")
            outcomes[key] = int(game["winner"] == seat)
            stats["draws"] += game["winner"] not in (0, 1)
            stats["game_ms"] += game["ms"]
            with gzip.open(folder / "games" / f"game-{key[1]:03}.pilot.jsonl.gz", "rt", encoding="utf8") as f:
                for line in f:
                    suffix = (json.loads(line).get("response") or {}).get("tactical_prompt", "")
                    stats["tool_prompts"] += bool(suffix)
                    stats["risk_prompts"] += "牌型線索：" in suffix
                    if TACTICAL_RESULT in suffix:
                        stats["simulation_decisions"] += 1
                        for row in json.loads(suffix.split(TACTICAL_RESULT, 1)[1]):
                            stats["lines_returned"] += "line" in row
                            stats["tool_errors"] += "error" in row
    if arm != "risk" and stats["risk_prompts"]:
        raise ValueError("基準組混入風險提示")
    n, wins = len(outcomes), sum(outcomes.values())
    for k in ("simulation_decisions", "lines_returned", "tool_errors"):
        stats.setdefault(k, 0)
    stats["seconds"] = round(stats["seconds"], 2)
    return outcomes, dict(stats, games=n, wins=wins, win_rate=wins/n, wilson95=wilson(wins, n))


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
    return dict(seed=pairs[0][0], model=pairs[0][1], arms=arms, paired=differences)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(json.dumps(compare(parser.parse_args().root), indent=2))
