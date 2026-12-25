"""用已結束的 Forge 回放做離線校準。只輸出匯總值，不儲存手牌或牌表。"""
import argparse
import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path

from .opponent import COSTS, estimate


def public(zones):
    return [{k: c[k] for k in ("id", "name", "power", "tapped", "token") if k in c}
            for c in zones or [] if c.get("name") and "id" in c
            and not c.get("faceDown") and not c.get("face_down")]


def observations(game):
    seen = [set(), set()]
    turns = set()
    for step in game["steps"]:
        if step["kind"] != "PHASE":
            continue
        state = step["state"]
        seat = state.get("active")
        if seat not in (0, 1) or len(state["players"]) != 2:
            continue
        players = {p["seat"]: p for p in state["players"]}
        for i, player in players.items():
            for zone in ("battlefield", "graveyard"):
                seen[i].update(c["name"] for c in public(player["zones"].get(zone)) if not c.get("token"))
        if state["phase"] != "MAIN1" or state["turn"] in turns:
            continue
        turns.add(state["turn"])
        opp = players[1 - seat]
        hand = opp["zones"].get("hand")
        if hand is None or opp.get("library") is None:
            continue
        # 先建立白名單視角，計算完成才讀手牌名稱評分。回放未標示的放逐牌和手牌一律當成未知。
        req = {"state": {"opponent": {"hand_count": len(hand), "library": opp["library"],
                                      "graveyard": public(opp["zones"].get("graveyard"))},
                         "battlefield": {"opponent": public(opp["zones"].get("battlefield"))}}}
        _, predicted = estimate(req, sorted(seen[1 - seat]))
        if any(not c.get("name") for c in hand):
            continue
        labels = {c["name"] for c in hand}
        yield [(r.name, r.probability, int(r.name in labels)) for r in predicted]


def collect(root):
    sets = {"fit": [], "test": []}
    used = set()
    counts = Counter()
    for path in sorted(root.rglob("game-*.json.gz")):
        counts["files"] += 1
        try:
            with gzip.open(path, "rt", encoding="utf8") as f:
                game = json.load(f)
        except (ValueError, OSError, EOFError):
            counts["bad"] += 1
            continue
        if not isinstance(game, dict) or not isinstance(game.get("steps"), list) or "game" not in game:
            counts["bad"] += 1
            continue
        end = game.get("result") or {}
        if (game.get("source") != "forge-events" or game.get("approximate") or end.get("timedOut")
                or "winner" not in end or end.get("error") or not end.get("turns") or game.get("seed") is None):
            counts["skipped"] += 1
            continue
        key = f"{game['seed']}/{game['game']}"
        if key in used:
            counts["duplicate"] += 1
            continue
        try:
            rows = list(observations(game))
        except (KeyError, TypeError, AttributeError, IndexError):
            counts["bad"] += 1
            continue
        if not rows:
            counts["empty"] += 1
            continue
        used.add(key)
        part = "test" if int(hashlib.sha256(key.encode()).hexdigest(), 16) % 5 == 0 else "fit"
        counts[part] += 1
        sets[part].extend(rows)
    return sets, counts


def fit(rows):
    # 每張牌加 20 個預期正例的先驗，避免資料稀少時把機率直接歸零。
    actual, expected = Counter(), Counter()
    for row in rows:
        for name, p, y in row:
            if 0 < p < 1:
                actual[name] += y
                expected[name] += p
    if not sum(actual.values()):
        raise ValueError("缺少持牌正例，拒絕套用全負例校準")
    return {n: (actual[n] + 20) / (expected[n] + 20) if actual[n] else 1.0 for n in COSTS}


def score(rows, factors):
    from .opponent import adjust
    n = raw = calibrated = 0
    hits = Counter()
    bins = Counter()
    for row in rows:
        for name, p, y in row:
            q = adjust(p, factors[name])
            n += 1
            hits[name] += y
            raw += (p-y)**2
            calibrated += (q-y)**2
            b = min(int(q * 10), 9)
            bins[b, "n"] += 1
            bins[b, "hits"] += y
            bins[b, "sum"] += q
    if not n:
        raise ValueError("沒有可用的離線評分資料")
    return dict(positions=len(rows), predictions=n, hits=dict(hits), brier=raw/n, adjusted=calibrated/n,
                bins=[dict(low=b/10, n=bins[b,"n"], mean=bins[b,"sum"]/bins[b,"n"],
                           rate=bins[b,"hits"]/bins[b,"n"]) for b in range(10) if bins[b,"n"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replays", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    sets, games = collect(args.replays)
    factors = fit(sets["fit"])
    report = dict(games=dict(games), factors=factors, fit=score(sets["fit"], factors),
                  test=score(sets["test"], factors))
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(games, report["test"])


if __name__ == "__main__":
    main()
