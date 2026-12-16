"""Scryfall 卡牌資料，存一份本機快取，同一張牌只下載一次。"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path

API = "https://api.scryfall.com"
# Scryfall 要求帶 User-Agent 和 Accept；這裡只放工具名稱，不放個人資訊
HEADERS = {"User-Agent": "deckanvil/0.1", "Accept": "application/json"}
DEFAULT_CACHE = Path("data/cache/cards.json")

# Scryfall 的速率上限按端點算（https://scryfall.com/docs/api/rate-limits）。
# 只管 api.scryfall.com；卡圖和 bulk 檔案所在的 *.scryfall.io 不限速。
_GAPS = {  # 同一個端點兩次請求之間至少隔幾秒
    "/cards/search": 0.5,  # 每秒 2 次
    "/cards/named": 0.5,
    "/cards/random": 0.5,
    "/cards/collection": 0.5,
    "/cards/manifest": 6.0,  # 每分鐘 10 次
}
OTHER_GAP = 0.1  # 其他端點：每秒 10 次
PAUSE_429 = 30.0  # 收到 429 之後，Scryfall 會限制存取 30 秒
MAX_WAIT = 60.0  # 要等比這更久就不等了，直接當成 429 失敗，不卡住呼叫的人
IMAGE_KEYS = ("normal", "art_crop")  # 卡片快取裡存的卡圖網址（viewer 用得到的版本）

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
_FACE_FIELDS = ("name", "type_line", "mana_cost", "oracle_text", "artist")


def norm(name: str) -> str:
    return " ".join(name.lower().split())


def _read(req: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _retry_after(headers) -> float:
    """429 回應的 Retry-After（秒）；沒給或是日期格式，就照 Scryfall 文件等 30 秒。"""
    try:
        return max(1.0, float((headers or {}).get("Retry-After") or PAUSE_429))
    except (TypeError, ValueError):
        return PAUSE_429


class Gate:
    """向 api.scryfall.com 送請求前排隊；整個程式共用一個（GATE），卡片資料、繁中搜尋、卡圖都經過這裡。

    - 同一個端點：上一次請求結束後，至少隔 _GAPS 的秒數才送下一次。不同端點各算各的。
    - 收到 429：所有端點暫停 Retry-After 秒（沒給就 30 秒），之後再試一次；還是 429 就丟出錯誤。
      Scryfall 規定不能無視 429，繼續打可能被封鎖。
    - 要等超過 MAX_WAIT 秒的話，不送出請求，直接丟 429 錯誤。
    其他網域（cards.scryfall.io 等）不限速，直接送。
    """

    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self.clock, self.sleep = clock, sleep
        self._lock = threading.Lock()
        self._slots: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._paused_until = 0.0

    def fetch(self, req: urllib.request.Request, timeout: float = 30) -> bytes:
        parts = urllib.parse.urlsplit(req.full_url)
        if parts.hostname != "api.scryfall.com":
            return _read(req, timeout)
        key = parts.path if parts.path in _GAPS else "*"
        gap = _GAPS.get(key, OTHER_GAP)
        with self._lock:
            slot = self._slots.setdefault(key, threading.Lock())
        with slot:  # 同一個端點一次只送一個請求
            for attempt in (1, 2):
                last = self._last.get(key)
                ready = max(self._paused_until, last + gap if last is not None else 0.0)
                wait = ready - self.clock()
                if wait > MAX_WAIT:
                    raise urllib.error.HTTPError(req.full_url, 429, f"Scryfall 限制存取中，還要 {wait:.0f} 秒", {}, None)
                if wait > 0:
                    self.sleep(wait)
                try:
                    return _read(req, timeout)
                except urllib.error.HTTPError as e:
                    if e.code != 429:
                        raise
                    pause = _retry_after(e.headers)
                    with self._lock:  # 每次 429 都重新算：Scryfall 會再限制一段時間
                        self._paused_until = max(self._paused_until, self.clock() + pause)
                    print(f"Scryfall 回 429（請求太頻繁）：所有請求暫停 {pause:.0f} 秒", flush=True)
                    if attempt == 2:
                        raise
                finally:
                    self._last[key] = self.clock()
        raise AssertionError("unreachable")


GATE = Gate()


def fetch(req: urllib.request.Request, timeout: float = 30) -> bytes:
    """經過 GATE 送出請求，回傳內容（測試會把 GATE 換成不真的睡的）。"""
    return GATE.fetch(req, timeout)


DFC_LAYOUTS = {"transform", "modal_dfc", "reversible_card", "double_faced_token"}  # 兩面各有一張卡圖


def is_token(card: dict) -> bool:
    """衍生物、徽記：有些網站匯出的牌表會把牌組會產生的衍生物也列進來（例如「2 Hero」），它們不是牌組裡的牌。"""
    return card.get("layout") in ("token", "double_faced_token", "emblem")


def is_dfc(card: dict) -> bool:
    """雙面牌：正反面各有一張卡圖（分割牌、冒險牌雖然也有 card_faces，但只有一張圖）。"""
    return card.get("layout") in DFC_LAYOUTS and len(card.get("card_faces") or []) >= 2


def _image_uris(obj: dict) -> dict:
    uris = obj.get("image_uris") or {}
    return {k: uris[k] for k in IMAGE_KEYS if k in uris}


def has_image_urls(card: dict) -> bool:
    """快取裡有沒有存卡圖網址（以前的版本沒存）。"""
    return bool(card.get("image_uris")) or any(f.get("image_uris") for f in card.get("card_faces") or [])


_PRINTING_ID = re.compile(r"/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.")


def printing_id(url: str | None) -> str | None:
    """卡圖網址裡的 Scryfall 卡片 ID：同一張牌的每個版本、每種語言都不一樣，用它查才會是同一張圖的資料。"""
    m = _PRINTING_ID.search(url or "")
    return m.group(1) if m else None


def has_artist(card: dict) -> bool:
    """快取裡有沒有存畫家（以前的版本沒存；Scryfall 沒寫畫家的牌會存 None，不用再查）。"""
    return "artist" in card


def image_artist(card: dict, face: str = "front") -> str | None:
    """這張牌快取裡那個版本的畫家。雙面牌兩面可能是不同人畫的；只有一張圖的牌用整張牌的。"""
    if is_dfc(card) and (artist := card["card_faces"][1 if face == "back" else 0].get("artist")):
        return artist
    return card.get("artist")


def image_url(card: dict, version: str, face: str = "front") -> str | None:
    """卡片快取裡的卡圖網址（cards.scryfall.io，不限速）。舊的快取沒存網址，回傳 None。

    雙面牌的卡圖在各面裡；單面牌（包括分割牌、冒險牌這種一張圖的）在整張牌上。"""
    faces = card.get("card_faces") or []
    if face == "back":
        src = faces[1] if len(faces) > 1 else {}
    else:
        src = card if card.get("image_uris") else (faces[0] if faces else {})
    return (src.get("image_uris") or {}).get(version)


class CardNotFound(Exception):
    pass


def _slim(card: dict) -> dict:
    out = {k: card[k] for k in _CARD_FIELDS if k in card}
    out["artist"] = card.get("artist")  # 一定要有這個欄位：has_artist 靠它分辨「沒查過」和「Scryfall 沒寫」
    if uris := _image_uris(card):
        out["image_uris"] = uris
    if "card_faces" in card:
        out["card_faces"] = []
        for f in card["card_faces"]:
            face = {k: f[k] for k in _FACE_FIELDS if k in f}
            if uris := _image_uris(f):
                face["image_uris"] = uris
            out["card_faces"].append(face)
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

    def refresh_images(self, names: Iterable[str]) -> int:
        """以前的快取沒存卡圖網址、畫家：這些牌重新向 Scryfall 拿一次資料（每次 75 張）補上。回傳補了幾張。"""
        return self._refresh(names, lambda card: not has_image_urls(card) or not has_artist(card))

    def refresh_artists(self, names: Iterable[str]) -> int:
        """只補畫家（封面旁的標示要用）：跟 refresh_images 一樣，但只缺卡圖網址的不查。"""
        return self._refresh(names, lambda card: not has_artist(card))

    def _refresh(self, names: Iterable[str], is_stale: Callable[[dict], bool]) -> int:
        with self._lock:
            stale: dict[str, list[str]] = {}  # 正式牌名 → 要一起更新的其他名字（牌表上寫的名字）
            ask: dict[str, dict] = {}  # 正式牌名 → 向 Scryfall 查的條件
            for n in dict.fromkeys(names):
                card = self.cards.get(norm(n))
                if card and is_stale(card):
                    stale.setdefault(card["name"], []).append(n)
                    if pid := printing_id(image_url(card, "normal") or image_url(card, "art_crop")):
                        ask[card["name"]] = {"id": pid}  # 同一個版本：畫家才會跟已經下載的卡圖一致
                    else:
                        # /cards/collection 認不得「A // B」這種全名，雙面牌、分割牌、冒險牌要用第一面的名字查
                        ask[card["name"]] = {"name": (card.get("card_faces") or [card])[0].get("name") or card["name"]}
            todo, done = list(ask.values()), 0
            try:
                for i in range(0, len(todo), 75):
                    data = self._request(f"{API}/cards/collection", {"identifiers": todo[i:i + 75]})
                    for card in data.get("data", []):
                        self._store(card, *stale.get(card["name"], []))
                        done += 1
            finally:
                if done:  # 中途出錯，已經補好的也先存起來
                    self.save()
            return done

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
        not_found = []
        for n in [n for n in missing if norm(n) not in self.cards]:
            try:
                url = f"{API}/cards/named?" + urllib.parse.urlencode({"fuzzy": n})
                self._store(self._request(url), n)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                not_found.append(n)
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
        return json.loads(fetch(req).decode("utf-8"))  # 經過 GATE 排隊，不會超過 Scryfall 的速率上限
