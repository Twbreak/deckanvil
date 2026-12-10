"""結果列表的牌組封面：每副牌挑一張代表牌，加上牌組顏色。

只查本機的卡牌快取，不連 Scryfall；快取裡沒有的牌就跳過。
"""

from __future__ import annotations

import re
from pathlib import Path

from ..deck import Deck, parse_deck
from ..scryfall import CardDB

WUBRG = "WUBRG"


def _faces(card: dict) -> list[dict]:
    return card.get("card_faces") or [card]


def cover_score(count: int, card: dict) -> tuple[float, int] | None:
    """代表牌的分數（越大越有代表性）；地回傳 None，不列入。

    分數＝張數 × 2 ＋ 鵬洛客 4（生物 2）＋ 傳奇 2 ＋ 總費用 × 0.5（最多算到 6）。
    第二個值是規則敘述的長度，同分時用：快取裡沒有稀有度，敘述長的牌通常比較稀有、比較有特色。
    雙面牌、冒險牌看正面的類別。
    """
    front = _faces(card)[0].get("type_line") or card.get("type_line", "")
    front = front.split(" // ")[0]
    if "Land" in front and "Creature" not in front:
        return None
    score = count * 2.0
    if "Planeswalker" in front:
        score += 4
    elif "Creature" in front:
        score += 2
    if "Legendary" in front:
        score += 2
    score += min(card.get("cmc") or 0, 6) * 0.5
    text = sum(len(f.get("oracle_text") or "") for f in _faces(card))
    return score, text


def pick_cover(deck: Deck, db: CardDB) -> str | None:
    """挑一張代表牌（牌表上的名稱）。有指揮官就用指揮官；全部是地或都不在快取裡時回傳 None。"""
    for e in deck.commander:
        if e.name in db:
            return e.name
    best = None
    for i, e in enumerate(deck.main):
        if e.name not in db:
            continue
        s = cover_score(e.count, db.get(e.name))
        if s is None:
            continue
        key = (s[0], s[1], -i)  # 再同分就取牌表上比較前面的
        if best is None or key > best[0]:
            best = (key, e.name)
    return best[1] if best else None


def deck_colors(deck: Deck, db: CardDB) -> str:
    """牌組顏色（依 WUBRG 排序），看法術力費用；無色牌組回傳空字串。

    混血符號（例如 {R/G}）兩種顏色都沒在其他費用出現時才算進去，單紅牌組放 Burning-Tree Emissary
    還是單紅。
    """
    solid: set[str] = set()
    hybrid: list[set[str]] = []
    for e in deck.main + deck.commander:
        if e.name not in db:
            continue
        card = db.get(e.name)
        costs = [card.get("mana_cost") or ""] + [f.get("mana_cost") or "" for f in _faces(card)]
        for sym in re.findall(r"\{([^}]+)\}", "".join(costs)):
            colors = {p for p in sym.split("/") if p in WUBRG}
            if len(colors) == 1:
                solid |= colors
            elif colors:
                hybrid.append(colors)
    for colors in hybrid:
        if not colors & solid:
            solid |= colors
    return "".join(c for c in WUBRG if c in solid)


class DeckCovers:
    """牌表檔案 → {"cover": 代表牌, "colors": 顏色}；檔案和卡牌快取都沒變就直接用上次的結果。"""

    def __init__(self, db: CardDB) -> None:
        self.db = db
        self._cache: dict[tuple, dict] = {}

    def get(self, path: Path | None) -> dict:
        empty = {"cover": None, "colors": ""}
        if path is None:
            return empty
        try:
            key = (str(path), path.stat().st_mtime, len(self.db.cards))
        except OSError:
            return empty
        if key not in self._cache:
            try:
                deck = parse_deck(path)
            except (OSError, ValueError, UnicodeDecodeError):
                return empty
            self._cache[key] = {"cover": pick_cover(deck, self.db), "colors": deck_colors(deck, self.db)}
        return self._cache[key]
