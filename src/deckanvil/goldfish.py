"""抽牌模擬（goldfish）：沒有對手，只看調度、上地、顏色和法術力曲線。

簡化假設（看結果時要記得）：
- 地都不橫置進場；擷取地等不直接產法術力的地，當作能產牌組裡任何顏色。
- 不模擬抽牌咒語、尋找、儀式；X 當作 0；非瑞克西亞法術力當作付生命。
- 非地的法術力來源（法術力生物、法術力神器）施放後，下一回合才算進可用法術力。
- 每回合用「法術力值由高到低」的貪婪法施放，不保證是最佳組合。
- 瞬間也在自己的回合施放，只是用來量法術力有沒有用掉。
- 調度用倫敦調度；指揮官（牌組有 [Commander]）第一次調度免費。
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field

from .cards import SimCard, SimDeck
from .mana import COLORS, pay
from .scryfall import norm

SCREW_TURN = 4  # 這回合時場上地 <= 2 張，算卡地
FLOOD_TURN = 6  # 這回合時摸到的地比回合數多 2 張以上（手上卡著用不到的地），算爆地


@dataclass(frozen=True)
class Need:
    """「到第幾回合湊齊」的條件：用 + 分隔每一組，組內用 | 表示任一張都可以。"""

    label: str
    groups: tuple[frozenset[str], ...]

    @classmethod
    def parse(cls, expr: str) -> Need:
        groups = tuple(
            frozenset(norm(a) for a in part.split("|") if a.strip())
            for part in expr.split("+")
            if part.strip()
        )
        return cls(expr.strip(), groups)


@dataclass
class Config:
    games: int = 20000
    turns: int = 7
    on_play: bool = True
    keep7: tuple[int, int] = (2, 5)  # 7 張起手留下的地數範圍
    needs: tuple[Need, ...] = ()
    seed: int | None = None


@dataclass
class Result:
    games: int
    turns: int
    hand_sizes: Counter = field(default_factory=Counter)  # 最後留下的手牌張數
    opening_lands: Counter = field(default_factory=Counter)  # 第一次起手 7 張的地數
    land_drop: list[int] = field(default_factory=list)  # [t] 第 t 回合場上地 >= t 的局數
    cast_any: list[int] = field(default_factory=list)  # [t] 有施放至少一個咒語
    mana_spent: list[int] = field(default_factory=list)  # [t] 用掉的法術力加總
    used_all: list[int] = field(default_factory=list)  # [t] 可用法術力全部用光
    screw: int = 0
    flood: int = 0
    color_ok: dict[str, list[int]] = field(default_factory=dict)  # 卡名 -> [到位, 檢查次數]
    need_seen: dict[str, list[int]] = field(default_factory=dict)  # 條件 -> [t] 累計湊齊局數

    def rate(self, n: int) -> float:
        return n / self.games if self.games else 0.0


def _landish(cards: list[SimCard]) -> int:
    return sum(1 for c in cards if c.is_land or c.mdfc_land)


def _keep(hand: list[SimCard], keep7: tuple[int, int]) -> bool:
    size = len(hand)
    if size <= 5:
        return True
    lo, hi = keep7
    if size == 6:
        hi = max(lo, hi - 1)
    return lo <= _landish(hand) <= hi


def _bottom(hand7: list[SimCard], k: int) -> tuple[list[SimCard], list[SimCard]]:
    """倫敦調度放牌庫底：地太多就放地，否則放法術力值最高的咒語。"""
    hand, bottom = list(hand7), []
    for _ in range(k):
        target = max(1, round((len(hand) - 1) * 3 / 7))
        lands = [c for c in hand if c.is_land]
        if _landish(hand) > target and lands:
            pick = min(lands, key=lambda c: len(c.land_colors))
        else:
            pick = max((c for c in hand if not c.is_land), key=lambda c: c.mv)
        hand.remove(pick)
        bottom.append(pick)
    return hand, bottom


def _choose_land(hand, lands_in_play, rocks) -> SimCard | None:
    lands = [c for c in hand if c.is_land]
    if not lands:
        mdfc = [c for c in hand if c.mdfc_land]
        if mdfc and len(lands_in_play) < 4:
            return mdfc[0]
        return None
    have: set[str] = set().union(*lands_in_play, *rocks)
    needed: set[str] = set()
    for c in hand:
        if not c.is_land:
            for cost in c.spell_costs:
                for pip in cost.pips:
                    needed |= pip
    missing = needed - have
    return max(
        lands,
        key=lambda c: (len(c.land_colors & missing), len(c.land_colors & needed), len(c.land_colors)),
    )


def run(deck: SimDeck, cfg: Config) -> Result:
    rng = random.Random(cfg.seed)
    library0 = [c for c, n in zip(deck.cards, deck.counts) for _ in range(n)]
    T = cfg.turns
    res = Result(
        games=cfg.games,
        turns=T,
        land_drop=[0] * (T + 1),
        cast_any=[0] * (T + 1),
        mana_spent=[0] * (T + 1),
        used_all=[0] * (T + 1),
    )
    by_mv: dict[int, list[SimCard]] = {}
    for c in [*deck.cards, *deck.commander]:
        if c.spell_costs and 1 <= c.mv <= T and c.name not in res.color_ok:
            by_mv.setdefault(c.mv, []).append(c)
            res.color_ok[c.name] = [0, 0]
    for need in cfg.needs:
        res.need_seen[need.label] = [0] * (T + 1)
    for _ in range(cfg.games):
        _play_one(rng, library0, deck, cfg, by_mv, res)
    return res


def _play_one(rng, library0, deck: SimDeck, cfg: Config, by_mv, res: Result) -> None:
    free_mull = bool(deck.commander)
    lib = list(library0)
    mulls = 0
    while True:
        rng.shuffle(lib)
        hand7 = lib[:7]
        if mulls == 0:
            res.opening_lands[_landish(hand7)] += 1
        to_bottom = max(0, mulls - (1 if free_mull else 0))
        hand, bottom = _bottom(hand7, to_bottom)
        if _keep(hand, cfg.keep7):
            break
        mulls += 1
    library = lib[7:] + bottom
    res.hand_sizes[len(hand)] += 1

    seen = {c.key for c in hand} | {c.key for c in deck.commander}
    command_zone = list(deck.commander)
    lands_in_play: list[frozenset[str]] = []
    rocks: list[frozenset[str]] = []
    pending: list[frozenset[str]] = []
    lands_seen = sum(1 for c in hand if c.is_land)
    need_done = [False] * len(cfg.needs)
    pos = 0

    for t in range(1, cfg.turns + 1):
        if not (t == 1 and cfg.on_play) and pos < len(library):
            card = library[pos]
            pos += 1
            hand.append(card)
            seen.add(card.key)
            lands_seen += card.is_land
        rocks.extend(pending)
        pending.clear()

        land = _choose_land(hand, lands_in_play, rocks)
        if land is not None:
            hand.remove(land)
            lands_in_play.append(land.land_colors)
        n_lands = len(lands_in_play)
        if n_lands >= t:
            res.land_drop[t] += 1
        if t == SCREW_TURN and n_lands <= 2:
            res.screw += 1
        if t == FLOOD_TURN and lands_seen >= t + 2:
            res.flood += 1

        # 顏色到位（Frank Karsten 的算法）：地數夠的前提下，到第 MV 回合為止抽到的地（場上加手上）
        # 能不能付出這張牌的顏色。不能只看場上的地：_choose_land 依「手上其他牌」挑地，
        # 能付這張牌的地可能還留在手上，那樣會低估很多（例如 UU 第 2 回合從 58% 掉到 26%）。
        # pay 只會用到 MV 張來源，而場上已經有 t ≥ MV 張地，所以「從抽到的地挑 MV 張」一定打得出來。
        if n_lands >= t and t in by_mv:
            drawn = lands_in_play + [c.land_colors for c in hand if c.is_land]
            for c in by_mv[t]:
                rec = res.color_ok[c.name]
                rec[1] += 1
                if any(pay(cost, drawn) is not None for cost in c.spell_costs):
                    rec[0] += 1

        sources = lands_in_play + rocks
        available = len(sources)
        spent = 0
        casted = False
        while True:
            options = [c for c in hand if c.spell_costs] + command_zone
            options.sort(key=lambda c: c.mv, reverse=True)
            cast = None
            for c in options:
                for cost in sorted(c.spell_costs, key=lambda x: -x.total):
                    rem = pay(cost, sources)
                    if rem is not None:
                        cast, sources = c, rem
                        spent += cost.total
                        break
                if cast:
                    break
            if cast is None:
                break
            casted = True
            if any(x is cast for x in command_zone):
                command_zone.remove(cast)
            else:
                hand.remove(cast)
            if cast.mana_source:
                pending.append(cast.mana_source)
        res.mana_spent[t] += spent
        res.cast_any[t] += casted
        if available and not sources:
            res.used_all[t] += 1

        for i, need in enumerate(cfg.needs):
            if need_done[i] or all(group & seen for group in need.groups):
                need_done[i] = True
                res.need_seen[need.label][t] += 1


# ---------------------------------------------------------------- 給 CLI 和網頁共用的統計


def deck_stats(deck: SimDeck) -> dict:
    """牌組的靜態數字：地數、法術力曲線（非地，7 以上併成一格）、各色來源、非地法術力來源。"""
    pairs = list(zip(deck.cards, deck.counts))
    curve = [0] * 8
    for c, n in pairs:
        if not c.is_land:
            curve[min(c.mv, 7)] += n
    needs_c = any("C" in pip for c in deck.cards for cost in c.spell_costs for pip in cost.pips)
    shown = [col for col in COLORS if col in deck.colors] + (["C"] if needs_c else [])
    return {
        "name": deck.name,
        "size": deck.size,
        "commander": len(deck.commander),
        "size_warning": deck.size not in (40, 60, 99, 100),
        "lands": sum(n for c, n in pairs if c.is_land),
        "mdfc_lands": sum(n for c, n in pairs if c.mdfc_land),
        "curve": curve,
        "sources": [{"color": col, "count": sum(n for c, n in pairs if (c.is_land or c.mdfc_land) and col in c.land_colors)}
                    for col in shown],
        "rocks": [{"name": c.name, "count": n} for c, n in pairs if c.mana_source],
    }


def resolve_needs(exprs: list[str], name_of, deck: SimDeck) -> tuple[tuple[Need, ...], list[str]]:
    """把條件裡的卡名對到牌組裡的正式名稱（name_of：卡名 → 正式名稱，查不到回傳 None；雙面牌只打正面也認得）。
    回傳（條件, 注意事項），條件裡的牌不在主牌時那組條件不會成立。"""
    known = {c.key for c in [*deck.cards, *deck.commander]}
    needs, notes = [], []
    for expr in exprs:
        if not expr.strip():
            continue
        need = Need.parse(expr)
        groups = []
        for group in need.groups:
            resolved = set()
            for name in group:
                official = name_of(name)
                key = norm(official) if official else name
                if key not in known:
                    notes.append(f"條件裡的「{name}」不在主牌裡，這組條件不會成立")
                resolved.add(key)
            groups.append(frozenset(resolved))
        needs.append(Need(need.label, tuple(groups)))
    return tuple(needs), notes


def report(results: list[Result], labels: list[str], deck: SimDeck) -> dict:
    """把模擬結果整理成比例（0～1）。results 和 labels 一一對應（例如先手、後手）。"""
    T = results[0].turns
    turns = range(1, T + 1)
    opening: Counter[int] = Counter()
    for r in results:
        opening.update(r.opening_lands)
    total = sum(opening.values()) or 1
    cards = {c.name: c for c in [*deck.cards, *deck.commander]}
    colors, perfect = [], 0
    for name in sorted(results[0].color_ok, key=lambda n: (cards[n].mv, n)):
        rates = [ok / tries if tries else None for ok, tries in (r.color_ok[name] for r in results)]
        known = [x for x in rates if x is not None]
        if known and min(known) >= 0.9995:
            perfect += 1
            continue
        c = cards[name]
        colors.append({"name": name, "mv": c.mv, "cost": c.cost_text, "rates": rates,
                       "low": bool(known) and min(known) < 0.9})
    upto = min(4, T)
    return {
        "labels": labels,
        "games": results[0].games,
        "turns": T,
        "mulligan": [
            *({"label": f"留 {size} 張", "rates": [r.rate(r.hand_sizes[size]) for r in results]} for size in (7, 6, 5)),
            {"label": "4 張以下", "rates": [r.rate(sum(v for k, v in r.hand_sizes.items() if k <= 4)) for r in results]},
        ],
        "opening_lands": [opening[k] / total for k in range(8)],
        "land_drop": [[r.rate(r.land_drop[t]) for t in turns] for r in results],
        "screw": {"turn": SCREW_TURN, "rates": [r.rate(r.screw) for r in results]} if T >= SCREW_TURN else None,
        "flood": {"turn": FLOOD_TURN, "rates": [r.rate(r.flood) for r in results]} if T >= FLOOD_TURN else None,
        "mana": [{"spent": [r.mana_spent[t] / r.games for t in turns],
                  "cast_any": [r.rate(r.cast_any[t]) for t in turns],
                  "used_all": [r.rate(r.used_all[t]) for t in turns]} for r in results],
        "spent_upto": {"turns": upto, "values": [sum(r.mana_spent[1:upto + 1]) / r.games for r in results]},
        "colors": {"rows": colors, "perfect": perfect},
        "needs": [{"label": need, "rates": [[r.rate(r.need_seen[need][t]) for t in turns] for r in results]}
                  for need in results[0].need_seen],
    }
