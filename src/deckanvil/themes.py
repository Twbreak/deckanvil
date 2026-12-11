"""牌組的主題：同一個主軸、構築有些差異的牌組歸成同一類（店家賽的圓餅圖用）。

依主牌的相似度自動歸類，不用手動設定：
- 只看主牌，不算基本地（同色的牌組光基本地就會很像）。
- 兩副牌的相似度＝同名牌重疊的張數（每張牌取兩副裡比較少的張數）÷ 非基本地比較少的那副的張數。
- 平均連結聚合：每次把平均相似度最高的兩群合併，到不了 THRESHOLD 就停。用平均而不用「最像的那一對」，
  A 像 B、B 像 C 但 A 跟 C 不像時，三副才不會被串成一群。
"""

from __future__ import annotations

from collections import Counter

from .deck import Deck

THRESHOLD = 0.5  # 平均相似度到這個值才算同一個主題
BASIC_LANDS = frozenset(
    n.lower() for n in ("Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes",
                        "Snow-Covered Plains", "Snow-Covered Island", "Snow-Covered Swamp",
                        "Snow-Covered Mountain", "Snow-Covered Forest", "Snow-Covered Wastes"))


def main_cards(deck: Deck | None) -> Counter:
    """主牌裡每張非基本地的張數（卡名不分大小寫）。"""
    out: Counter = Counter()
    for e in deck.main if deck else []:
        name = e.name.strip().lower()
        if name not in BASIC_LANDS:
            out[name] += e.count
    return out


def similarity(a: Counter, b: Counter) -> float:
    """0～1：重疊的張數 ÷ 比較少那副的張數。有一副沒有非基本地就是 0。"""
    smaller = min(sum(a.values()), sum(b.values()))
    if not smaller:
        return 0.0
    return sum(min(n, b[c]) for c, n in a.items() if c in b) / smaller


def group_themes(decks: list[Deck | None], counts: list[int] | None = None,
                 threshold: float = THRESHOLD) -> list[dict]:
    """把牌組分成主題：[{"decks": [索引…], "rep": 代表的那副}]。

    counts 是每副牌的人數：代表牌組是同一主題裡人數最多的那副（一樣多取前面的）。
    主題依第一副牌的索引排；結果只跟輸入有關，同樣的牌組永遠分得一樣。"""
    cards = [main_cards(d) for d in decks]
    sim = [[similarity(a, b) for b in cards] for a in cards]
    groups = [[i] for i in range(len(decks))]

    def linkage(g: list[int], h: list[int]) -> float:
        return sum(sim[i][j] for i in g for j in h) / (len(g) * len(h))

    while len(groups) > 1:
        best = None
        for x in range(len(groups)):
            for y in range(x + 1, len(groups)):
                score = linkage(groups[x], groups[y])
                if best is None or score > best[0] + 1e-12:
                    best = (score, x, y)
        if best is None or best[0] < threshold:
            break
        _, x, y = best
        groups[x] = sorted(groups[x] + groups[y])
        del groups[y]
    weight = counts or [0] * len(decks)
    groups.sort(key=lambda g: g[0])
    return [{"decks": g, "rep": min(g, key=lambda i: (-weight[i], i))} for g in groups]
