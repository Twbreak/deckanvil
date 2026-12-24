"""對局分析：彙總 Forge 對局 log，產出每張牌、法術力、輸局模式等統計。

每副牌各一份分析，「我方」是分析的那副牌：坐 Ai(1) 的局照原樣算，坐 Ai(2) 的局先換邊（Game.swapped）。
所以一般的 A vs B 會有兩份：A 的視角和 B 的視角。
"""

from __future__ import annotations

import json
import os
import re
import statistics
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .deck import Deck, ascii_hash, parse_deck
from .fileio import write_atomic
from .forgelog import Game, LogFile, condensed_game, find_dck, parse_log
from .replaylog import ensure_text_log, is_replay_run
from .stats import wilson

ME, OPP = 1, 2
# analysis.json 的格式；欄位或算法有變動時改版號，舊快取就會重算
# /2：衍生物歸屬改成每局分開、同名牌組依 .dck 分開、優先讀結果資料夾裡的 .dck
# /3：雙方各一份視角（坐 Ai(2) 的牌組也有自己的分析），deck 多了 slug、seats、log_name
FORMAT = "deckanvil-analysis/3"
MAX_TURN = 8  # 法術力與節奏表格看到自己的第幾回合
SCREW_TURN = 3  # 自己第 3 回合結束時地少於 3 張算卡地
FLOOD_FROM = 4  # 自己第 4 回合起「有上地卻整輪沒施放咒語」算一次空轉
FAST_LOSS = 5  # 第 5 輪以前結束的輸局
LONG_GAME = 12  # 第 12 輪以後才結束的長局
LIFE_ROUNDS = 12


# ---------------------------------------------------------------- 小工具


def rate(games: list[Game]) -> dict:
    wins = sum(g.winner == ME for g in games)
    decided = sum(g.winner in (ME, OPP) for g in games)
    lo, hi = wilson(wins, decided)
    return {
        "games": len(games),
        "wins": wins,
        "decided": decided,
        "winrate": round(wins / decided, 4) if decided else None,
        "ci": [round(lo, 4), round(hi, 4)],
    }


def _mean(xs: Iterable[float]) -> float | None:
    xs = list(xs)
    return round(statistics.fmean(xs), 2) if xs else None


def cum_lands(g: Game, player: int, turn: int) -> int | None:
    """自己第 turn 回合結束時，累計打出幾張地；這局沒有進行到那個回合則回傳 None。"""
    lands = g.lands[player - 1]
    return sum(lands[:turn]) if len(lands) >= turn else None


def is_screw(g: Game, player: int = ME) -> bool:
    c = cum_lands(g, player, SCREW_TURN)
    return c is not None and c < SCREW_TURN


def idle_turns(g: Game, player: int = ME) -> int:
    """自己第 4 回合起，有上地、但這一輪（自己回合＋接著的對手回合）沒有施放任何咒語的次數。"""
    cast_turns = {c.turn for c in g.casts if c.player == player and c.kind == "cast"}
    return sum(1 for k, n in enumerate(g.lands[player - 1], start=1)
               if k >= FLOOD_FROM and n > 0 and k not in cast_turns)


def cleanup_discards(g: Game, player: int = ME) -> list[dict]:
    return [d for d in g.discards if d["player"] == player and d["cleanup"]]


def is_flood(g: Game, player: int = ME) -> bool:
    return idle_turns(g, player) >= 2 or any(d["land"] for d in cleanup_discards(g, player))


def life_by_round(g: Game, player: int) -> list[int]:
    """每一輪結束時的生命（索引 0 是第 1 輪），只算到這局結束的那一輪。"""
    out, life, events = [], 20, [(r, lf) for r, p, lf in g.life if p == player]
    i = 0
    for r in range(1, g.rounds + 1):
        while i < len(events) and events[i][0] <= r:
            life = events[i][1]
            i += 1
        out.append(life)
    return out


def loss_tags(g: Game) -> list[str]:
    tags = []
    if g.hands[ME - 1] <= 6:
        tags.append("調度到 6 張以下")
    if g.on_play == OPP:
        tags.append("後手")
    if is_screw(g):
        tags.append("卡地")
    if is_flood(g):
        tags.append("爆地跡象")
    if g.rounds <= FAST_LOSS:
        tags.append(f"第 {FAST_LOSS} 輪以前結束")
    if g.rounds >= LONG_GAME:
        tags.append(f"第 {LONG_GAME} 輪以後才結束")
    return tags


def _is_token(name: str) -> bool:
    return name.endswith("Token") or " Token " in name


def _seat_name(name: str, seat: int, mirror: bool) -> str:
    # 鏡像對局（雙方同名）用座位分開，不然兩個視角會併成一份，同一局被算成一勝一敗
    return f"{name}（座位 {seat}）" if mirror else name


def deck_label(g: Game) -> str:
    """這一局分析的是哪副牌（g.players[0]，鏡像時加上座位）。"""
    return _seat_name(g.players[0], g.seat, g.players[0] == g.players[1])


def opponent_label(g: Game) -> str:
    return _seat_name(g.players[1], 3 - g.seat, g.players[0] == g.players[1])


# ---------------------------------------------------------------- 卡名對應


def make_canon(deck_names: Iterable[str], cards_cache: Path | None) -> Callable[[str], str]:
    """把 log 裡的牌名對回牌表名稱（雙面牌背面、冒險等）。有 Scryfall 快取才做，不連網。"""
    known = set(deck_names)
    db: dict = {}
    if cards_cache and cards_cache.exists():
        try:
            db = json.loads(cards_cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            db = {}

    def canon(name: str) -> str:
        if name in known or not db:
            return name
        data = db.get(" ".join(name.lower().split()))
        if not data:
            return name
        if data.get("layout") in ("split", "aftermath"):
            full = data["name"]
        else:
            faces = data.get("card_faces")
            full = faces[0]["name"] if faces else data["name"]
        return full if full in known else name

    return canon


# ---------------------------------------------------------------- 彙總


def card_stats(games: list[Game], deck: Deck | None, canon: Callable[[str], str]) -> tuple[list[dict], list[str]]:
    copies = {e.name: e.count for e in (deck.main + deck.commander)} if deck else {}
    order = list(copies)
    info: dict[str, dict] = defaultdict(lambda: {"games": set(), "total": 0, "first": {}, "activations": 0,
                                                 "land": False})
    for g in games:
        for c in g.casts:
            if c.player != ME or _is_token(c.card):
                continue
            name = canon(c.card)
            if c.kind == "activated":
                info[name]["activations"] += 1
                continue
            d = info[name]
            d["games"].add(g.id)
            d["total"] += 1
            d["first"][g.id] = min(d["first"].get(g.id, 99), c.turn)
        for lp in g.land_plays:
            if lp["player"] != ME:
                continue
            d = info[canon(lp["card"])]
            d["land"] = True
            d["games"].add(g.id)
            d["total"] += 1
            d["first"][g.id] = min(d["first"].get(g.id, 99), lp["turn"])

    rows = []
    for name in dict.fromkeys([*order, *sorted(info)]):
        if name not in info and name not in copies:
            continue
        d = info[name]
        used = [g for g in games if g.id in d["games"]]
        unused = [g for g in games if g.id not in d["games"]]
        r_used, r_unused = rate(used), rate(unused)
        delta = (round(r_used["winrate"] - r_unused["winrate"], 4)
                 if r_used["winrate"] is not None and r_unused["winrate"] is not None else None)
        firsts = list(d["first"].values())
        rows.append({
            "card": name,
            "copies": copies.get(name),
            "in_deck": name in copies,
            "land": d["land"],
            "games_used": len(used),
            "used_rate": round(len(used) / len(games), 4) if games else 0,
            "total": d["total"],
            "avg_first_turn": _mean(firsts),
            "earliest_turn": min(firsts) if firsts else None,
            "activations": d["activations"],
            "wr_used": r_used,
            "wr_unused": r_unused,
            "wr_delta": delta,
        })
    rows.sort(key=lambda r: (-r["games_used"], r["card"]))
    never = [r["card"] for r in rows if r["in_deck"] and r["games_used"] == 0]
    return rows, never


def mana_stats(games: list[Game]) -> dict:
    by_turn = []
    for k in range(1, MAX_TURN + 1):
        reached = [g for g in games if g.turns(ME) >= k]
        cums = [cum_lands(g, ME, k) for g in reached]
        usage = [g.mana[ME - 1][k - 1] / c for g, c in zip(reached, cums) if c]
        by_turn.append({
            "turn": k,
            "games": len(reached),
            "avg_lands": _mean(cums),
            "missed_drop": round(sum(c < k for c in cums) / len(cums), 4) if cums else None,
            "avg_mana_tapped": _mean(g.mana[ME - 1][k - 1] for g in reached),
            "mana_usage": _mean(usage),
        })
    screw = [g for g in games if is_screw(g)]
    flood = [g for g in games if is_flood(g)]
    discards = [d for g in games for d in cleanup_discards(g)]
    return {
        "by_turn": by_turn,
        "screw": {"definition": f"自己第 {SCREW_TURN} 回合結束時打出的地少於 {SCREW_TURN} 張",
                  "rate": round(len(screw) / len(games), 4) if games else 0,
                  "with": rate(screw), "without": rate([g for g in games if not is_screw(g)])},
        "flood": {"definition": f"自己第 {FLOOD_FROM} 回合起，有 2 個以上回合「有上地但整輪沒施放咒語」，"
                                "或在清除步驟因手牌超過上限棄掉地",
                  "rate": round(len(flood) / len(games), 4) if games else 0,
                  "with": rate(flood), "without": rate([g for g in games if not is_flood(g)])},
        "cleanup_discards": {
            "games": sum(1 for g in games if cleanup_discards(g)),
            "lands": sum(d["land"] for d in discards),
            "spells": sum(not d["land"] for d in discards),
            "cards": Counter(d["card"] for d in discards).most_common(),
        },
    }


def tempo_stats(games: list[Game]) -> dict:
    play = [g for g in games if g.on_play == ME]
    draw = [g for g in games if g.on_play == OPP]
    pairs = chosen = 0
    by_source: dict[str, list[Game]] = defaultdict(list)
    for g in games:
        by_source[g.source].append(g)
    for gs in by_source.values():
        gs.sort(key=lambda g: g.number)
        for prev, cur in zip(gs, gs[1:]):
            if prev.winner in (ME, OPP) and cur.on_play:
                pairs += 1
                chosen += cur.on_play == 3 - prev.winner
    hands = {"7": rate([g for g in games if g.hands[ME - 1] >= 7]),
             "6": rate([g for g in games if g.hands[ME - 1] == 6]),
             "5-": rate([g for g in games if g.hands[ME - 1] <= 5])}
    wins = [g.rounds for g in games if g.winner == ME]
    losses = [g.rounds for g in games if g.winner == OPP]
    return {
        "play": rate(play),
        "draw": rate(draw),
        "loser_on_play": round(chosen / pairs, 4) if pairs else None,
        "hands": hands,
        "rounds": {
            "all": Counter(g.rounds for g in games),
            "wins": Counter(wins),
            "losses": Counter(losses),
            "avg_win": _mean(wins),
            "avg_loss": _mean(losses),
            "median_win": statistics.median(wins) if wins else None,
            "median_loss": statistics.median(losses) if losses else None,
        },
    }


def _life_curve(games: list[Game]) -> list[dict]:
    out = []
    curves = [(life_by_round(g, ME), life_by_round(g, OPP)) for g in games]
    for r in range(1, LIFE_ROUNDS + 1):
        alive = [(m[r - 1], o[r - 1]) for m, o in curves if len(m) >= r]
        if not alive:
            break
        out.append({"round": r, "games": len(alive), "me": _mean(a for a, _ in alive),
                    "opp": _mean(b for _, b in alive)})
    return out


def loss_stats(games: list[Game], canon: Callable[[str], str], top: int) -> dict:
    losses = [g for g in games if g.winner == OPP]
    wins = [g for g in games if g.winner == ME]

    dmg = defaultdict(lambda: {"amount": 0, "games": set(), "owner": None})
    total_dmg = 0
    for g in losses:
        for e in g.damage:
            if e.target == "P1":
                d = dmg[e.source]
                d["amount"] += e.amount
                d["games"].add(g.id)
                d["owner"] = e.source_owner
                total_dmg += e.amount
    damage_sources = sorted(
        ({"source": k, "owner": {ME: "我方", OPP: "對手"}.get(v["owner"], "不明"), "amount": v["amount"],
          "share": round(v["amount"] / total_dmg, 4) if total_dmg else 0, "games": len(v["games"])}
         for k, v in dmg.items()),
        key=lambda r: -r["amount"])[:top]

    countered = Counter(canon(c["card"]) for g in games for c in g.counters if c["card_owner"] == ME)
    counter_by = Counter(c["by"] for g in games for c in g.counters if c["card_owner"] == ME)
    targeted_by = Counter(t["card"] for g in games for t in g.targeted if t["player"] == OPP)
    targeted_mine = Counter(canon(t["target"]) for g in games for t in g.targeted if t["player"] == OPP)
    left = Counter(canon(x["card"]) for g in games for x in g.left_battlefield if x["owner"] == ME)

    tags_l = Counter(t for g in losses for t in loss_tags(g))
    tags_w = Counter(t for g in wins for t in loss_tags(g))
    tag_names = ["調度到 6 張以下", "後手", "卡地", "爆地跡象", f"第 {FAST_LOSS} 輪以前結束", f"第 {LONG_GAME} 輪以後才結束"]
    tags = [{"tag": t, "losses": tags_l[t], "loss_rate": round(tags_l[t] / len(losses), 4) if losses else None,
             "wins": tags_w[t], "win_rate": round(tags_w[t] / len(wins), 4) if wins else None} for t in tag_names]

    behind = []
    for g in losses:
        m, o = life_by_round(g, ME), life_by_round(g, OPP)
        first = next((r for r, (a, b) in enumerate(zip(m, o), start=1)
                      if a < b and all(x < y for x, y in zip(m[r - 1:], o[r - 1:]))), None)
        if first:
            behind.append(first)

    return {
        "losses": len(losses),
        "reasons_lost": Counter(g.loser_reason or "不明" for g in losses).most_common(),
        "reasons_won": Counter(g.loser_reason or "不明" for g in wins).most_common(),
        "tags": tags,
        "damage_sources": damage_sources,
        "countered": countered.most_common(top),
        "counter_spells": counter_by.most_common(top),
        "opp_targeting_spells": targeted_by.most_common(top),
        "my_cards_targeted": targeted_mine.most_common(top),
        "my_cards_left_battlefield": left.most_common(top),
        "opp_life_left_in_losses": _mean(g.final_life(OPP) for g in losses),
        "my_life_left_in_wins": _mean(g.final_life(ME) for g in wins),
        "fell_behind_for_good_round": {"avg": _mean(behind),
                                       "median": statistics.median(behind) if behind else None,
                                       "games": len(behind)},
        "life_curve_wins": _life_curve(wins),
        "life_curve_losses": _life_curve(losses),
    }


def damage_dealt(games: list[Game], canon: Callable[[str], str], top: int) -> list[dict]:
    """我方對對手造成傷害的來源（所有局）。"""
    agg = defaultdict(lambda: {"amount": 0, "combat": 0, "games": set()})
    total = 0
    for g in games:
        for e in g.damage:
            if e.target == "P2" and e.source_owner == ME:
                d = agg[canon(e.source)]
                d["amount"] += e.amount
                d["combat"] += e.amount if e.combat else 0
                d["games"].add(g.id)
                total += e.amount
    rows = [{"source": k, "amount": v["amount"], "share": round(v["amount"] / total, 4) if total else 0,
             "combat_share": round(v["combat"] / v["amount"], 4) if v["amount"] else 0,
             "per_game": round(v["amount"] / len(games), 2), "games": len(v["games"])}
            for k, v in agg.items()]
    rows.sort(key=lambda r: -r["amount"])
    return rows[:top]


def opponent_cards(games: list[Game], top: int) -> list[dict]:
    """對手施放的牌：在我方輸局和贏局各有多少比例出現。差距大的就是對手的關鍵牌。"""
    losses = [g for g in games if g.winner == OPP]
    wins = [g for g in games if g.winner == ME]
    seen: dict[str, dict[str, set]] = defaultdict(lambda: {"L": set(), "W": set()})
    firsts: dict[str, list[int]] = defaultdict(list)
    for g in games:
        first: dict[str, int] = {}
        for c in g.casts:
            if c.player == OPP and c.kind == "cast" and not _is_token(c.card):
                first.setdefault(c.card, c.turn)
                if g.winner == OPP:
                    seen[c.card]["L"].add(g.id)
                elif g.winner == ME:
                    seen[c.card]["W"].add(g.id)
        for k, v in first.items():
            firsts[k].append(v)
    rows = []
    for name, s in seen.items():
        lr = len(s["L"]) / len(losses) if losses else 0
        wr = len(s["W"]) / len(wins) if wins else 0
        rows.append({"card": name, "in_losses": round(lr, 4), "in_wins": round(wr, 4),
                     "gap": round(lr - wr, 4), "avg_first_turn": _mean(firsts[name])})
    rows.sort(key=lambda r: (-r["gap"], -r["in_losses"]))
    return rows[:top]


def pick_key_games(games: list[Game]) -> list[tuple[str, str, Game]]:
    """挑幾局代表性的對局（給人或 LLM 細看）：回傳（英文代號, 說明, 局）。"""
    losses = [g for g in games if g.winner == OPP]
    wins = [g for g in games if g.winner == ME]
    picks: list[tuple[str, str, Game]] = []

    def add(key: str, tag: str, pool: list[Game], sort=None) -> None:
        pool = [g for g in pool if all(g is not p for *_, p in picks)]
        if pool:
            picks.append((key, tag, min(pool, key=sort) if sort else pool[0]))

    add("fastest-loss", "最快的輸局", losses, sort=lambda g: g.rounds)
    add("longest-loss", "最長的輸局", losses, sort=lambda g: -g.rounds)
    add("close-loss", "差一點贏的輸局（對手剩餘生命最少）", losses, sort=lambda g: g.final_life(OPP))
    add("screw-loss", "卡地的輸局", [g for g in losses if is_screw(g)])
    add("flood-loss", "有爆地跡象的輸局", [g for g in losses if is_flood(g)])
    add("fastest-win", "最快的贏局", wins, sort=lambda g: g.rounds)
    return picks


def summarize(games: list[Game], deck: Deck | None, canon: Callable[[str], str], top: int) -> dict:
    cards, never = card_stats(games, deck, canon)
    return {
        "overall": rate(games),
        "tempo": tempo_stats(games),
        "mana": mana_stats(games),
        "cards": cards,
        "never_used": never,
        "losses": loss_stats(games, canon, top),
        "damage_dealt": damage_dealt(games, canon, top),
        "opponent_cards": opponent_cards(games, top),
    }


# ---------------------------------------------------------------- 整個 results 資料夾


@dataclass
class DeckReport:
    name: str
    deck: Deck | None
    games: list[Game]
    stats: dict
    matchups: list[dict]
    ai_weak: list[str] = field(default_factory=list)
    key_games: list[dict] = field(default_factory=list)
    slug: str = ""  # 檔名用的代號（key-games/、report--*.md、ai-report--*.md），同一批裡不重複
    seats: list[int] = field(default_factory=list)  # 這副牌坐過的座位（1＝Ai(1)、2＝Ai(2)）
    log_name: str = ""  # log 裡的牌組名稱（鏡像時不含「（座位 N）」），網頁用來找封面


def _forge_ai_weak(forge_dir: Path | None, user_dir: Path | None, deck: Deck | None,
                   cache_dir: Path = Path("data/cache")) -> list[str]:
    if not (forge_dir and deck and forge_dir.exists()):
        return []
    from .forge import ForgeEnv, check_deck, forge_card_index
    try:
        index = forge_card_index(ForgeEnv(forge_dir, user_dir or Path("forge-user")), cache_dir=cache_dir)
    except (FileNotFoundError, OSError):
        return []
    return check_deck([e.name for e in deck.main + deck.commander], index)[1]


def _disambiguate_names(files: list[LogFile]) -> None:
    """名稱相同、但來自不同 .dck 的牌組（例如同一副牌的兩個版本都叫 Azorius Control）在名稱後面
    加上檔名，不然分組時會被當成同一副牌合併。直接改 LogFile 和每局的 players。"""
    for side in (0, 1):
        files_by_name: dict[str, set[str]] = defaultdict(set)
        for f in files:
            if f.games and len(f.dck_files) == 2:
                files_by_name[f.players[side]].add(f.dck_files[side])
        for f in files:
            name = f.players[side]
            if f.games and len(f.dck_files) == 2 and len(files_by_name.get(name, ())) > 1:
                label = f"{name}（{Path(f.dck_files[side]).stem}）"
                f.players[side] = label
                for g in f.games:
                    g.players[side] = label


def log_dir(results: Path) -> Path:
    """這批結果的文字 log 在哪：forge-sim 的 logs/；對打頁錄的回放先轉成 analysis/source/games.log。"""
    if (results / "logs").is_dir():
        return results / "logs"
    if is_replay_run(results):
        return ensure_text_log(results)
    return results


def analyze_results(results: Path, *, user_dir: Path | None = None, forge_dir: Path | None = None,
                    cards_cache: Path | None = None, top: int = 10) -> tuple[list[DeckReport], list[LogFile]]:
    logs_dir = log_dir(results)
    log_paths = sorted(logs_dir.glob("*.log"))
    if not log_paths:
        raise FileNotFoundError(f"{logs_dir} 裡沒有 Forge 對局紀錄（*.log）")
    # forge-sim 會把這次用的 .dck 複製到 <結果>/decks/，優先讀它；forge-user 裡的同名檔可能已經被
    # 之後的對打改寫成新版牌表。舊的結果資料夾沒有 decks/，才退回 forge-user。
    search = [p for p in (results / "decks", user_dir, results, logs_dir) if p]
    files = [parse_log(p, search) for p in log_paths]
    if not any(f.games for f in files):
        if any(f.quiet for f in files):
            raise ValueError("這批 log 是用 --quiet 跑的，只有勝負，沒有逐局紀錄可以分析；請不加 --quiet 重跑")
        raise ValueError(f"{logs_dir} 的 log 裡解析不到任何一局")
    _disambiguate_names(files)

    # 每副牌各一份：坐 Ai(1) 的局照原樣，坐 Ai(2) 的局換邊，「我方」永遠是分析的那副牌。
    # 先排坐 Ai(1) 的牌組，decks[0] 跟以前一樣是 forge-sim 的第一副牌組
    grouped: dict[str, list[tuple[LogFile, Game]]] = defaultdict(list)
    for side in (0, 1):
        for f in files:
            for g in f.games:
                view = g if side == 0 else g.swapped()
                grouped[deck_label(view)].append((f, view))

    reports = []
    slugs: set[str] = set()
    for name, items in grouped.items():
        f0, g0 = items[0]
        deck = None
        if len(f0.dck_files) == 2:
            p = find_dck(f0.dck_files[g0.seat - 1], search)
            deck = parse_deck(p) if p else None
        games = [g for _, g in items]
        canon = make_canon([e.name for e in deck.main + deck.commander] if deck else [], cards_cache)
        stats = summarize(games, deck, canon, top)
        matchups = []
        for opp in dict.fromkeys(opponent_label(g) for g in games):
            sub = [g for g in games if opponent_label(g) == opp]
            r = rate(sub)
            r.update({"opponent": opp,
                      "avg_rounds": _mean(g.rounds for g in sub),
                      "on_play_rate": round(sum(g.on_play == ME for g in sub) / len(sub), 4)})
            matchups.append(r)
        slug = base = _slug(name)
        n = 2
        while slug in slugs:  # 例如「Mono-Red」和「Mono Red」都會變成 mono-red
            slug, n = f"{base}-{n}", n + 1
        slugs.add(slug)
        rep = DeckReport(name, deck, games, stats, matchups,
                         _forge_ai_weak(forge_dir, user_dir, deck, cards_cache.parent if cards_cache else Path("data/cache")),
                         slug=slug, seats=sorted({g.seat for g in games}), log_name=g0.players[0])
        reports.append(rep)
    return reports, files


# ---------------------------------------------------------------- 輸出


def _slug(s: str) -> str:
    """檔名用的英數字代號。名稱有非 ASCII 字（例如中文）時加上雜湊，不然「單藍城鎮」和「紅單快攻」都會變成 deck。"""
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", s).strip("-").lower() or "deck"
    return f"{slug}-{ascii_hash(s)}" if not s.isascii() else slug


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.0f}%"


def _wr(r: dict) -> str:
    if not r["decided"]:
        return "—"
    return f"{_pct(r['winrate'])}（{_pct(r['ci'][0])}–{_pct(r['ci'][1])}，{r['wins']}/{r['decided']}）"


def _table(headers: list[str], rows: list[list[object]]) -> str:
    def cell(v: object) -> str:
        return "—" if v is None else str(v).replace("|", "\\|")
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(cell(v) for v in r) + " |" for r in rows]
    return "\n".join(lines)


def _owner_mode_note(files: list[LogFile]) -> str | None:
    if any(f.owner_mode != "deck-size" for f in files if f.games):
        return ("有些 log 找不到對應的 .dck（預設在 forge-user/decks/constructed/），牌的歸屬改用 log 內的線索推斷，"
                "鏡像對局時可能把雙方的牌混在一起。")
    return None


def render_report(results: Path, reports: list[DeckReport], files: list[LogFile], min_games: int) -> str:
    total = len({g.id for r in reports for g in r.games})
    out = [f"# 對局分析報告", "",
           f"- 來源：`{results.name}`（{len([f for f in files if f.games])} 個 log 檔，共 {total} 局）",
           "- 視角：每副牌各一節，「我方」是該節的牌組、「對手」是它的對手" if len(reports) > 1
           else f"- 視角：{reports[0].name}＝我方" if reports else "", ""]

    out += ["## 先看限制", "",
            "- **結果受 Forge AI 駕駛能力影響。** 這些數字是「牌組＋Forge AI」的表現；AI 打控制、組合技明顯偏弱。",
            "- **樣本小時信賴區間很寬。** 括號裡是 Wilson 95% 信賴區間；區間重疊很多的差異不要當真。",
            "- **看不到手牌。** log 沒有抽牌紀錄，所以「每張牌的勝率」只能用「這局有施放／打出」來算，"
            "不是 17lands 的「在手上」。長局會施放更多牌，所以便宜、常被打出的牌勝率容易偏高或偏低，要搭配施放回合一起看。",
            "- **卡地、爆地是從打出的地和施放紀錄推估的。** 用效果放進場的地不算；控制牌組留法術力不施放也會被算成空轉；"
            "長局回合多，本來就比較容易出現「爆地跡象」，所以它和長局高度相關，不一定是地太多。",
            "- **先後手不是隨機的。** Forge 讓上一局的輸家選先手，所以常輸的牌組先手局數會偏多，先後手勝率有選擇偏誤。",
            ]
    note = _owner_mode_note(files)
    if note:
        out.append(f"- {note}")
    for rep in reports:
        if rep.ai_weak:
            out.append(f"- **{rep.name}** 有 Forge AI 不會用的牌（Forge 標記 `AI:RemoveDeck:All`，或效果沒有 AI 邏輯、AI 不會施放）："
                       + "、".join(rep.ai_weak) + "。這些牌的數據和整體勝率都會偏低。")
    out.append("")

    for rep in reports:
        s = rep.stats
        out += [f"## {rep.name}", ""]
        out += ["### 總覽", "",
                _table(["對手", "局數", "勝率（95% 區間）", "平均輪數", "先手比例"],
                       [[m["opponent"], m["games"], _wr(m), m["avg_rounds"], _pct(m["on_play_rate"])]
                        for m in rep.matchups]), ""]
        if len(rep.matchups) > 1:
            out += [f"合計：{_wr(s['overall'])}", ""]

        t = s["tempo"]
        out += ["### 先後手、調度、對局長度", "",
                _table(["", "局數", "勝率（95% 區間）"],
                       [["先手", t["play"]["games"], _wr(t["play"])],
                        ["後手", t["draw"]["games"], _wr(t["draw"])],
                        ["留 7 張", t["hands"]["7"]["games"], _wr(t["hands"]["7"])],
                        ["留 6 張", t["hands"]["6"]["games"], _wr(t["hands"]["6"])],
                        ["留 5 張以下", t["hands"]["5-"]["games"], _wr(t["hands"]["5-"])]]), ""]
        if t["loser_on_play"] is not None:
            out += [f"上一局輸家拿到先手的比例：{_pct(t['loser_on_play'])}。", ""]
        rd = t["rounds"]
        hist = sorted(rd["all"])
        out += [f"對局長度（輪＝雙方各一個回合，Forge 的 `Game Outcome: Turn N`）："
                f"贏局平均 {rd['avg_win']} 輪（中位數 {rd['median_win']}），"
                f"輸局平均 {rd['avg_loss']} 輪（中位數 {rd['median_loss']}）。", "",
                _table(["結束輪數", *map(str, hist)],
                       [["贏", *[rd["wins"].get(k, 0) for k in hist]],
                        ["輸", *[rd["losses"].get(k, 0) for k in hist]]]), ""]

        m = s["mana"]
        bt = [r for r in m["by_turn"] if r["games"]]
        out += ["### 法術力與節奏", "",
                _table(["自己的回合", *[f"T{r['turn']}" for r in bt]],
                       [["還在進行的局數", *[r["games"] for r in bt]],
                        ["平均累計地數", *[r["avg_lands"] for r in bt]],
                        ["漏地比例（地少於回合數）", *[_pct(r["missed_drop"]) for r in bt]],
                        ["平均橫置法術力來源次數", *[r["avg_mana_tapped"] for r in bt]]]), "",
                f"- **卡地**（{m['screw']['definition']}）：{_pct(m['screw']['rate'])} 的局。"
                f"卡地時勝率 {_wr(m['screw']['with'])}，沒卡地 {_wr(m['screw']['without'])}。",
                f"- **爆地跡象**（{m['flood']['definition']}）：{_pct(m['flood']['rate'])} 的局。"
                f"有跡象時勝率 {_wr(m['flood']['with'])}，沒有 {_wr(m['flood']['without'])}。"]
        cd = m["cleanup_discards"]
        if cd["games"]:
            out.append(f"- 因手牌超過上限而棄牌：{cd['games']} 局，棄掉地 {cd['lands']} 張、咒語 {cd['spells']} 張"
                       f"（{'、'.join(f'{k} ×{v}' for k, v in cd['cards'][:5])}）。")
        out.append("")

        out += ["### 每張牌", "",
                f"「使用」＝施放（地則是打出）。勝率差＝使用局勝率減未使用局勝率；使用局數少於 {min_games} 局的勝率不列。", ""]
        rows = []
        for c in s["cards"]:
            enough = c["games_used"] >= min_games and c["wr_unused"]["decided"] >= min_games
            rows.append([
                c["card"] + ("" if c["in_deck"] else "（牌表外）"),
                c["copies"], f"{c['games_used']}（{_pct(c['used_rate'])}）", c["total"],
                c["avg_first_turn"], c["earliest_turn"], c["activations"] or "",
                _wr(c["wr_used"]) if enough else "—",
                (f"{c['wr_delta'] * 100:+.0f}%" if c["wr_delta"] is not None else "—") if enough else "—",
            ])
        out += [_table(["牌", "張數", "使用局數", "總次數", "平均首次回合", "最早", "起動", "使用局勝率", "勝率差"], rows), ""]
        if s["never_used"]:
            out += ["**整批對局從沒施放／打出過的牌：** " + "、".join(s["never_used"])
                    + "。可能是 AI 不會用、條件太難達成，或總是被留在手上。", ""]

        ls = s["losses"]
        out += ["### 輸局模式", ""]
        if ls["losses"]:
            out += [f"共 {ls['losses']} 場輸局。輸的原因："
                    + "、".join(f"{k}（{v}）" for k, v in ls["reasons_lost"]) + "。", "",
                    "下表比較每種情況在輸局和贏局的出現比例；輸局比例明顯較高的，才是輸的常見模式。", "",
                    _table(["情況", "輸局", "贏局"],
                           [[x["tag"], f"{x['losses']}（{_pct(x['loss_rate'])}）",
                             f"{x['wins']}（{_pct(x['win_rate'])}）"] for x in ls["tags"]]), ""]
            fb = ls["fell_behind_for_good_round"]
            out += [f"- 輸局時對手平均還剩 {ls['opp_life_left_in_losses']} 點生命；"
                    f"贏局時我方平均還剩 {ls['my_life_left_in_wins']} 點。",
                    f"- 輸局中，生命從第 {fb['avg']} 輪（中位數 {fb['median']}）起落後對手並且再也沒追上"
                    f"（{fb['games']} 局有明確的落後點）。", ""]
            lw, ll = ls["life_curve_wins"], ls["life_curve_losses"]
            n = max(len(lw), len(ll))
            if n:
                def life_row(curve: list[dict], who: str) -> list[object]:
                    return [*(curve[i][who] if i < len(curve) else None for i in range(n))]
                out += ["每輪結束時的平均生命（只算還沒結束的局）：", "",
                        _table(["輪", *map(str, range(1, n + 1))],
                               [["贏局：我方", *life_row(lw, "me")], ["贏局：對手", *life_row(lw, "opp")],
                                ["輸局：我方", *life_row(ll, "me")], ["輸局：對手", *life_row(ll, "opp")]]), ""]
            if ls["damage_sources"]:
                out += ["輸局中對我方造成傷害的來源：", "",
                        _table(["來源", "屬於", "總傷害", "占比", "出現局數"],
                               [[d["source"], d["owner"], d["amount"], _pct(d["share"]), d["games"]]
                                for d in ls["damage_sources"]]), ""]
        else:
            out += ["沒有輸局。", ""]

        if s["damage_dealt"]:
            out += ["### 我方的傷害來源", "", "所有局中我方對對手造成的傷害：", "",
                    _table(["來源", "總傷害", "占比", "其中戰鬥傷害", "每局平均", "出現局數"],
                           [[d["source"], d["amount"], _pct(d["share"]), _pct(d["combat_share"]),
                             d["per_game"], d["games"]] for d in s["damage_dealt"]]), ""]

        out += ["### 對手的互動與威脅", ""]

        def kv(pairs: list) -> str:
            return "、".join(f"{k} ×{v}" for k, v in pairs) if pairs else "無"
        out += [f"- 我方被反擊的牌：{kv(ls['countered'])}",
                f"- 對手用來反擊的牌：{kv(ls['counter_spells'])}",
                f"- 對手指定我方目標的咒語：{kv(ls['opp_targeting_spells'])}",
                f"- 最常被對手指定的我方牌：{kv(ls['my_cards_targeted'])}",
                f"- 我方離開戰場最多的牌（被移除、陣亡、被彈回都算）：{kv(ls['my_cards_left_battlefield'])}", ""]
        if s["opponent_cards"]:
            out += ["對手施放的牌在我方輸局和贏局的出現比例（差距大的是對手的關鍵牌）：", "",
                    _table(["對手的牌", "輸局出現", "贏局出現", "差距", "平均首次回合"],
                           [[c["card"], _pct(c["in_losses"]), _pct(c["in_wins"]),
                             f"{c['gap'] * 100:+.0f}%", c["avg_first_turn"]] for c in s["opponent_cards"]]), ""]

        if rep.key_games:
            out += ["### 關鍵局", "", "精簡版對局紀錄（去掉階段、法術力等雜訊行）：", ""]
            out += [f"- {k['tag']}：[`{k['file']}`](key-games/{k['file']})（{k['game']}，{k['rounds']} 輪）"
                    for k in rep.key_games]
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def game_summary(g: Game) -> dict:
    """每局的精簡摘要（給網頁列表用）。"""
    return {"id": g.id, "opponent": opponent_label(g), "winner": g.winner, "rounds": g.rounds,
            "on_play": g.on_play, "hand": g.hands[ME - 1], "my_life": g.final_life(ME),
            "opp_life": g.final_life(OPP), "tags": loss_tags(g)}


def write_outputs(results: Path, out_dir: Path, reports: list[DeckReport], files: list[LogFile],
                  min_games: int) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    kg_dir = out_dir / "key-games"
    kg_dir.mkdir(exist_ok=True)
    for old in kg_dir.glob("*.txt"):
        old.unlink(missing_ok=True)
    paths = {f.path.name: f.path for f in files}
    for rep in reports:
        rep.key_games = []
        for key, tag, g in pick_key_games(rep.games):
            fname = f"{rep.slug or _slug(rep.name)}--{key}.txt"
            text = (f"# {rep.name} vs {opponent_label(g)}｜{tag}\n# 來源：{g.id}，"
                    f"{'我方勝' if g.winner == ME else '對手勝' if g.winner == OPP else '平手'}，{g.rounds} 輪，"
                    f"{'我方先手' if g.on_play == ME else '對手先手'}，我方留 {g.hands[0]} 張、對手留 {g.hands[1]} 張\n\n"
                    + condensed_game(paths[g.source], g))
            (kg_dir / fname).write_text(text, encoding="utf-8")
            rep.key_games.append({"tag": tag, "file": fname, "game": g.id, "rounds": g.rounds})

    with (out_dir / "games.jsonl").open("w", encoding="utf-8") as f:
        for lf in files:  # 每局只寫一次，照 log 的座位（換邊的複本不寫）
            for g in lf.games:
                f.write(json.dumps(g.to_dict(), ensure_ascii=False) + "\n")

    data = {
        "format": FORMAT,
        "source": results.name,  # 不記絕對路徑（含 Windows 使用者名稱），結果會打包給別人
        "perspective": "each-deck",  # 每副牌各一份，「我方」是 decks[i].deck
        "parameters": {"screw_turn": SCREW_TURN, "flood_from": FLOOD_FROM, "fast_loss": FAST_LOSS,
                       "long_game": LONG_GAME, "min_games": min_games},
        "owner_mode": sorted({f.owner_mode for f in files if f.games}),
        "decks": [{
            "deck": rep.name,
            "slug": rep.slug,
            "seats": rep.seats,
            "log_name": rep.log_name,
            "deck_list": ([{"count": e.count, "name": e.name} for e in rep.deck.main] if rep.deck else None),
            "ai_weak_cards": rep.ai_weak,
            "matchups": rep.matchups,
            "key_games": rep.key_games,
            "games": [game_summary(g) for g in rep.games],
            **rep.stats,
        } for rep in reports],
    }
    # 網頁會一邊讀 analysis.json，原子寫入才不會讀到寫一半的檔案
    write_atomic(out_dir / "analysis.json", json.dumps(data, ensure_ascii=False, indent=2))
    report = out_dir / "report.md"
    write_atomic(report, render_report(results, reports, files, min_games))
    # 每副牌自己的一份，AI 分析報告只送那副牌的統計
    for old in out_dir.glob("report--*.md"):
        old.unlink(missing_ok=True)
    for rep in reports:
        write_atomic(out_dir / f"report--{rep.slug}.md", render_report(results, [rep], files, min_games))
    return report


def find_game(results: Path, ref: str, user_dir: Path | None = None) -> str:
    """ref 格式：<log 檔名>#<局號>，例如 xxx__000.log#3。"""
    name, _, num = ref.rpartition("#")
    if not name or not num.isdigit():
        raise ValueError("局的格式是 <log 檔名>#<局號>，例如 deckanvil_a__vs__deckanvil_b__000.log#3")
    logs_dir = log_dir(results)
    path = logs_dir / name
    if not path.exists():
        raise FileNotFoundError(f"找不到 {path}")
    lf = parse_log(path, [p for p in (user_dir, results, logs_dir) if p])
    for g in lf.games:
        if g.number == int(num):
            return condensed_game(path, g)
    raise ValueError(f"{name} 裡沒有第 {num} 局（共 {len(lf.games)} 局）")


def cached_analysis(results: Path, *, user_dir: Path | None = None, forge_dir: Path | None = None,
                    cards_cache: Path | None = None, refresh: bool = False, min_games: int = 5) -> dict:
    """讀 <結果>/analysis/analysis.json；不存在、格式舊了或 log 比它新，就重新分析並寫出所有檔案。

    同一個結果同時只分析一次：對打結束的自動分析和打開分析畫面可能同時發生，兩邊一起刪、寫 key-games/ 會互相弄壞。"""
    with _analysis_lock(results):
        return _cached_analysis(results, user_dir=user_dir, forge_dir=forge_dir, cards_cache=cards_cache,
                                refresh=refresh, min_games=min_games)


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _analysis_lock(results: Path) -> threading.Lock:
    key = os.path.normcase(str(results.resolve()))
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _usable(decks: object) -> bool:
    """存好的分析能不能直接用。結果可能是別人給的，代號不對（會拿來組檔名）就不用它，從 log 重算。"""
    from .report import valid_slug

    return isinstance(decks, list) and all(isinstance(d, dict) and valid_slug(d.get("slug")) for d in decks)


def _cached_analysis(results: Path, *, user_dir: Path | None, forge_dir: Path | None, cards_cache: Path | None,
                     refresh: bool, min_games: int) -> dict:
    out = results / "analysis" / "analysis.json"
    logs_dir = log_dir(results)
    newest = max((p.stat().st_mtime for p in logs_dir.glob("*.log")), default=0)
    if not refresh and out.exists() and out.stat().st_mtime >= newest:
        try:
            data = json.loads(out.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("format") == FORMAT and _usable(data.get("decks")):
                return data
        except (OSError, ValueError, RecursionError):
            pass
    reports, files = analyze_results(results, user_dir=user_dir, forge_dir=forge_dir, cards_cache=cards_cache)
    write_outputs(results, out.parent, reports, files, min_games)
    return json.loads(out.read_text(encoding="utf-8"))
