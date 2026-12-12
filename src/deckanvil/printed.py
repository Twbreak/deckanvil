"""官方非英文印刷（目前只用繁體中文 zht）的卡名、類別行、敘述和卡圖網址，存一份本機快取。

Scryfall 的 /cards/named 只給英文版，其他語言要用搜尋：一次查好幾張牌，
`lang:zht prefer:newest (!"A" or !"B")`，unique=cards 讓每張牌只回傳最新的一個繁中印刷。
繁中印刷只到 2022 年 6 月（CLB），之後的新牌查不到，會記成 None，之後不再查。
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.parse
from collections.abc import Iterable
from pathlib import Path

from .scryfall import API, IMAGE_KEYS, CardDB, norm, printing_id

BATCH = 15  # 一個搜尋查幾張牌（query 太長 Scryfall 會拒絕）；請求間隔由 scryfall.GATE 控制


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
        "artist": card.get("artist"),
        "faces": [{"name": _printed_name(f), "type_line": f.get("printed_type_line"), "text": f.get("printed_text"),
                   "image": _images(f), "artist": f.get("artist")} for f in faces],
    }


def _entry_id(entry: dict) -> str | None:
    """這筆資料是哪一個印刷（從卡圖網址看）；沒有卡圖的是 None。"""
    for part in (entry, *(entry.get("faces") or [])):
        if pid := printing_id((part.get("image") or {}).get("normal") or (part.get("image") or {}).get("art_crop")):
            return pid
    return None


def printed_artist(entry: dict, face: str = "front") -> str | None:
    """這個印刷的畫家：雙面牌看那一面，一張圖的牌看整張牌。"""
    faces = entry.get("faces") or []
    if not entry.get("image") and faces:
        i = 1 if face == "back" and len(faces) > 1 else 0
        return faces[i].get("artist") or entry.get("artist")
    return entry.get("artist")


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

    def refresh_artists(self, names: Iterable[str]) -> int:
        """以前的快取沒存畫家：用卡圖網址裡的 ID 查同一個印刷（每次 75 張），補上畫家。回傳補了幾個印刷。"""
        with self._lock:
            todo = list(dict.fromkeys(pid for n in names if (e := self.get(n)) and "artist" not in e and (pid := _entry_id(e))))
            if not todo:
                return 0
            entries: dict[str, list[dict]] = {}  # 雙面牌、分割牌的同一個印刷會用好幾個名字各存一份
            for e in self.cards.values():
                if e and (pid := _entry_id(e)):
                    entries.setdefault(pid, []).append(e)
            done = 0
            try:
                for i in range(0, len(todo), 75):
                    data = CardDB._request(f"{API}/cards/collection", {"identifiers": [{"id": p} for p in todo[i:i + 75]]})
                    for card in data.get("data", []):
                        for e in entries.get(card["id"], []):
                            e["artist"] = card.get("artist")
                            for face, src in zip(e.get("faces") or [], card.get("card_faces") or []):
                                face["artist"] = src.get("artist")
                        done += 1
            finally:
                if done:
                    self.save()
            return done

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
        except urllib.error.HTTPError as e:
            if e.code != 404:  # 404＝這一批都沒有這個語言的印刷
                raise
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
