"""Scryfall 卡牌資料，存一份本機快取，同一張牌只下載一次。"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from pathlib import Path

API = "https://api.scryfall.com"
# Scryfall 要求帶 User-Agent 和 Accept；這裡只放工具名稱，不放個人資訊
HEADERS = {"User-Agent": "deckanvil/0.1", "Accept": "application/json"}
DEFAULT_CACHE = Path("data/cache/cards.json")

_CARD_FIELDS = (
    "name",
    "layout",
    "type_line",
    "mana_cost",
    "cmc",
    "colors",
    "color_identity",
    "produced_mana",
    "oracle_text",
)
_FACE_FIELDS = ("name", "type_line", "mana_cost", "oracle_text")


def norm(name: str) -> str:
    return " ".join(name.lower().split())


class CardNotFound(Exception):
    pass


def _slim(card: dict) -> dict:
    out = {k: card[k] for k in _CARD_FIELDS if k in card}
    if "card_faces" in card:
        out["card_faces"] = [
            {k: f[k] for k in _FACE_FIELDS if k in f} for f in card["card_faces"]
        ]
    return out


class CardDB:
    def __init__(self, cache_path: Path = DEFAULT_CACHE):
        self.cache_path = cache_path
        self.cards: dict[str, dict] = {}
        self._lock = threading.RLock()  # viewer 的請求執行緒共用同一個 CardDB
        if cache_path.exists():
            try:
                self.cards = json.loads(cache_path.read_text(encoding="utf-8"))
            except (ValueError, UnicodeDecodeError):
                # 以前的版本寫到一半被中斷會留下壞掉的快取，之後每個指令都會失敗；改名保留，重新下載
                bad = cache_path.with_name(cache_path.name + ".bad")
                cache_path.replace(bad)
                print(f"注意：卡牌快取壞掉了，已改名為 {bad.name}，會重新從 Scryfall 下載", flush=True)

    def __contains__(self, name: str) -> bool:
        return norm(name) in self.cards

    def get(self, name: str) -> dict:
        try:
            return self.cards[norm(name)]
        except KeyError:
            raise CardNotFound(name) from None

    def ensure(self, names: Iterable[str]) -> None:
        """確保這些牌都有資料；缺的向 Scryfall 批次下載（每次最多 75 張）。"""
        missing = [n for n in dict.fromkeys(names) if norm(n) not in self.cards]
        if not missing:
            return
        with self._lock:
            before = len(self.cards)
            try:
                self._download([n for n in missing if norm(n) not in self.cards])
            finally:
                if len(self.cards) != before:  # 中途出錯或被中斷，已經下載的也先存起來
                    self.save()

    def _download(self, missing: list[str]) -> None:
        if not missing:
            return
        print(f"從 Scryfall 下載 {len(missing)} 張牌的資料…", flush=True)
        for i in range(0, len(missing), 75):
            batch = missing[i : i + 75]
            data = self._request(
                f"{API}/cards/collection",
                {"identifiers": [{"name": n} for n in batch]},
            )
            for card in data.get("data", []):
                self._store(card)
            time.sleep(0.1)
        not_found = []
        for n in [n for n in missing if norm(n) not in self.cards]:
            try:
                url = f"{API}/cards/named?" + urllib.parse.urlencode({"fuzzy": n})
                self._store(self._request(url), n)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                not_found.append(n)
            time.sleep(0.1)
        if not_found:
            raise CardNotFound("Scryfall 找不到這些牌：" + "、".join(not_found))

    def save(self) -> None:
        """寫到暫存檔再換掉，寫到一半被中斷也不會留下壞掉的快取。"""
        with self._lock:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_name(f"{self.cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(self.cards, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.cache_path)

    def _store(self, card: dict, *aliases: str) -> None:
        slim = _slim(card)
        keys = {card["name"], *aliases}
        keys.update(f["name"] for f in card.get("card_faces", []))
        for k in keys:
            self.cards[norm(k)] = slim

    @staticmethod
    def _request(url: str, body: dict | None = None) -> dict:
        headers = dict(HEADERS)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
