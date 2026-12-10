"""官方非英文印刷（目前只用繁體中文 zht）的卡名、類別行、敘述和卡圖網址，存一份本機快取。

Scryfall 的 /cards/named 只給英文版，其他語言要用搜尋：一次查好幾張牌，
`lang:zht prefer:newest (!"A" or !"B")`，unique=cards 讓每張牌只回傳最新的一個繁中印刷。
繁中印刷只到 2022 年 6 月（CLB），之後的新牌查不到，會記成 None，之後不再查。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
from collections.abc import Iterable
from pathlib import Path

from .scryfall import API, CardDB, norm

BATCH = 15  # 一個搜尋查幾張牌（query 太長 Scryfall 會拒絕）
SEARCH_GAP = 0.5  # 搜尋 API 的請求間隔（秒）
IMAGE_KEYS = ("normal", "art_crop")


def _images(obj: dict) -> dict | None:
    uris = obj.get("image_uris") or {}
    out = {k: uris[k] for k in IMAGE_KEYS if uris.get(k)}
    return out or None


def _printed_name(obj: dict) -> str | None:
    """官方譯名；Scryfall 有些非英文印刷的 printed_name 其實是英文，當成沒有譯名。"""
    name = obj.get("printed_name")
    return name if name and norm(name) != norm(obj.get("name", "")) else None


def _slim(card: dict) -> dict:
    faces = card.get("card_faces") or []
    name = _printed_name(card)
    if not name and faces:  # 雙面牌、分割牌的譯名在各面裡；每一面都有譯名才組起來
        face_names = [_printed_name(f) for f in faces]
        name = " // ".join(face_names) if all(face_names) else None
    return {
        "set": (card.get("set") or "").upper(),
        "released": card.get("released_at"),
        "name": name,
        "type_line": card.get("printed_type_line"),
        "text": card.get("printed_text"),
        "image": _images(card),
        "faces": [{"name": _printed_name(f), "type_line": f.get("printed_type_line"), "text": f.get("printed_text"),
                   "image": _images(f)} for f in faces],
    }


class PrintedDB:
    def __init__(self, cache_path: Path, lang: str = "zht"):
        self.cache_path = cache_path
        self.lang = lang
        self.cards: dict[str, dict | None] = {}
        self._lock = threading.RLock()
        if cache_path.exists():
            try:
                data = json.loads(cache_path.read_text(encoding="utf-8"))
                self.cards = data if isinstance(data, dict) else {}
            except (ValueError, UnicodeDecodeError):
                self.cards = {}  # 快取壞了就重新查，不影響其他功能

    def known(self, name: str) -> bool:
        return norm(name) in self.cards

    def get(self, name: str) -> dict | None:
        return self.cards.get(norm(name))

    def ensure(self, names: Iterable[str]) -> None:
        """查還沒查過的牌；連不上 Scryfall 時保留已經查到的，沒查到的下次再查。"""
        missing = [n for n in dict.fromkeys(names) if n and norm(n) not in self.cards]
        if not missing:
            return
        with self._lock:
            missing = [n for n in missing if norm(n) not in self.cards]
            before = dict(self.cards)
            try:
                for i in range(0, len(missing), BATCH):
                    self._lookup(missing[i:i + BATCH])
            except (OSError, ValueError):
                pass  # 網路錯誤：這一批不記錄，下次再查
            finally:
                if self.cards != before:
                    self.save()

    def _lookup(self, batch: list[str]) -> None:
        quoted = [n for n in batch if '"' not in n]
        for n in batch:
            if '"' in n:
                self.cards[norm(n)] = None  # 牌名有引號沒辦法放進搜尋式，當成沒有繁中版
        if not quoted:
            return
        q = f"lang:{self.lang} prefer:newest (" + " or ".join(f'!"{n}"' for n in quoted) + ")"
        url = f"{API}/cards/search?" + urllib.parse.urlencode({"q": q, "unique": "cards"})
        found: dict[str, dict] = {}
        try:
            while url:
                data = CardDB._request(url)
                for card in data.get("data", []):
                    slim = _slim(card)
                    for key in {card["name"], *(f.get("name", "") for f in card.get("card_faces", []))}:
                        if key:
                            found[norm(key)] = slim
                url = data.get("next_page") if data.get("has_more") else None
                if url:
                    time.sleep(SEARCH_GAP)
        except urllib.error.HTTPError as e:
            if e.code != 404:  # 404＝這一批都沒有這個語言的印刷
                raise
        finally:
            time.sleep(SEARCH_GAP)
        for n in quoted:
            self.cards[norm(n)] = found.get(norm(n))
        for key, slim in found.items():  # 雙面牌的另一面名字也記起來
            self.cards.setdefault(key, slim)

    def stats(self) -> dict:
        """查過幾張牌、其中幾張有這個語言的印刷。"""
        with self._lock:
            found = sum(1 for v in self.cards.values() if v)
            return {"entries": len(self.cards), "found": found, "none": len(self.cards) - found}

    def clear(self, missing_only: bool = False) -> int:
        """清掉快取（missing_only：只清「沒有這個語言印刷」的紀錄，下次用到時重查），回傳清掉幾筆。"""
        with self._lock:
            drop = [k for k, v in self.cards.items() if not missing_only or v is None]
            for k in drop:
                del self.cards[k]
            if self.cards:
                self.save()
            else:
                self.cache_path.unlink(missing_ok=True)
            return len(drop)

    def save(self) -> None:
        with self._lock:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_name(f"{self.cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(self.cards, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.cache_path)
