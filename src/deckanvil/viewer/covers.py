"""牌組封面（回放頁的結果列表、牌組頁）：每副牌一張代表牌，自動挑或手動指定，加上牌組顏色。

只查本機的卡牌快取，不連 Scryfall；快取裡沒有的牌就跳過。
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from ..deck import Deck, parse_deck_text
from ..fileio import write_atomic
from ..scryfall import CardDB, norm

WUBRG = "WUBRG"
# 對打錄的結果在資料夾的 decks/ 留一份牌表，檔名是「座位-原檔名」（recorder.py）
_SEAT_PREFIX = re.compile(r"^[01]-")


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


def cover_key(deck: Deck, stem: str = "", snapshot: bool = False) -> str:
    """手動代表牌記錄用的鍵：牌表的 Name；沒有 Name 時用檔名（不含副檔名）。

    Arena 匯出的牌表只有 Deck 段落、沒有 Name，也要能指定。deck 要用 default_name="" 讀，才分得出有沒有 Name。
    snapshot：檔案是結果資料夾裡的牌表副本，檔名前面的座位編號要去掉，才會跟 decks/ 裡的原檔對得上。
    新牌組還沒存檔又沒有 Name 時回傳空字串（不能指定）。
    """
    if deck.name.strip():
        return deck.name.strip()
    return _SEAT_PREFIX.sub("", stem, count=1) if snapshot else stem


class CoverOverrides:
    """手動指定的代表牌，存在 data/deck-covers.json：{牌組名稱: 卡名}。

    依牌組名稱記錄：結果資料夾裡的牌表副本、forge-sim 留下的 .dck 都帶著同一個名稱，
    舊結果的封面也會跟著換。牌表沒有 Name 時用檔名（cover_key）。檔案被別的程式改了也會重新讀。
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[str, str] = {}
        self._stamp: tuple | None = None
        self._lock = threading.Lock()

    def _stat(self) -> tuple:
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return (0, 0)

    def all(self) -> dict[str, str]:
        stamp = self._stat()
        if stamp != self._stamp:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
            self._data = {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)} \
                if isinstance(raw, dict) else {}
            self._stamp = stamp
        return self._data

    def version(self) -> tuple:
        return self._stat()

    def get(self, deck_name: str) -> str | None:
        return self.all().get(deck_name.strip()) if deck_name else None

    def set(self, deck_name: str, card: str | None) -> None:
        """card 是 None 就改回自動挑選。"""
        with self._lock:
            data = dict(self.all())
            if card:
                data[deck_name.strip()] = card.strip()
            else:
                data.pop(deck_name.strip(), None)
            write_atomic(self.path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
            self._stamp = None


def _in_deck(deck: Deck, card: str) -> bool:
    """手動指定的牌還在主牌（或指揮官）裡；牌表改掉那張牌時就改回自動挑選。"""
    front = lambda name: norm(name.split(" // ")[0])  # 雙面牌寫正面或全名都算
    return any(front(e.name) == front(card) for e in deck.main + deck.commander)


def describe_cover(deck: Deck, db: CardDB, overrides: CoverOverrides | None = None, key: str | None = None) -> dict:
    """{"cover": 封面用的牌, "auto": 自動挑的牌, "manual": 手動指定的牌（沒有或已經不在牌表裡時是 None）,
    "stale": 手動指定了但那張牌不在牌表裡, "colors": 顏色}

    key：手動指定記錄用的鍵（cover_key），沒給就用 deck.name。"""
    auto = pick_cover(deck, db)
    wanted = overrides.get(deck.name if key is None else key) if overrides else None
    manual = wanted if wanted and _in_deck(deck, wanted) else None
    return {"cover": manual or auto, "auto": auto, "manual": manual, "stale": bool(wanted and not manual),
            "colors": deck_colors(deck, db)}


class DeckCovers:
    """牌表檔案 → describe_cover 的結果；檔案、卡牌快取、手動指定都沒變就直接用上次的結果。"""

    EMPTY = {"cover": None, "auto": None, "manual": None, "stale": False, "colors": ""}

    def __init__(self, db: CardDB, overrides: CoverOverrides | None = None) -> None:
        self.db = db
        self.overrides = overrides
        self._cache: dict[tuple, dict] = {}

    def get(self, path: Path | None, snapshot: bool = False) -> dict:
        """snapshot：path 是結果資料夾裡的牌表副本（見 cover_key）。"""
        if path is None:
            return dict(self.EMPTY)
        try:
            key = (str(path), snapshot, path.stat().st_mtime, len(self.db.cards),
                   self.overrides.version() if self.overrides else None)
        except OSError:
            return dict(self.EMPTY)
        if key not in self._cache:
            try:
                deck = parse_deck_text(path.read_text(encoding="utf-8-sig"), default_name="")
            except (OSError, ValueError, UnicodeDecodeError):
                return dict(self.EMPTY)
            if len(self._cache) > 500:  # 檔案一直改的話舊的 key 會累積
                self._cache.clear()
            self._cache[key] = describe_cover(deck, self.db, self.overrides,
                                              key=cover_key(deck, path.stem, snapshot))
        return dict(self._cache[key])
