"""設定 → 顯示的「下載牌組卡圖」：把 decks/ 裡所有牌的卡圖先抓到本機，之後看牌不用等下載。

步驟：
1. 讀所有牌組的卡名（主牌、備牌、指揮官），缺卡牌資料的先向 Scryfall 下載。
2. 以前的卡片快取沒存卡圖網址、畫家：用 /cards/collection 一次補 75 張（scryfall.CardDB.refresh_images）。
3. 卡片語言是繁中時，先查好官方繁中印刷（PrintedDB 一次查 15 張）。
4. 每張牌下載完整卡圖和牌桌插畫，雙面牌兩面都抓。卡圖在 cards.scryfall.io，不限速；
   跟網頁要卡圖（/api/card-image）用同一套規則選圖，已經有的不重抓。

api.scryfall.com 的請求都經過 scryfall.GATE 排隊，不會超過速率上限。
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ..deck import parse_deck
from ..printed import PrintedDB
from ..scryfall import CardDB, CardNotFound, is_dfc

VERSIONS = ("normal", "art_crop")  # 完整卡圖（預覽、詳細資料）、牌桌插畫
RESULTS = ("existing", "downloaded", "missing", "failed")


@dataclass
class PrefetchJob:
    lang: str
    status: str = "running"  # running／done／cancelled／error
    stage: str = "cards"  # cards（卡牌資料）／printed（官方繁中資料）／images（卡圖）
    total: int = 0  # 要準備的卡圖張數
    done: int = 0
    existing: int = 0  # 原本就有
    downloaded: int = 0  # 這次新下載
    missing: int = 0  # Scryfall 沒有這張卡圖
    failed: int = 0  # 暫時下載不到（網路問題），下次再試
    unknown: list[str] = field(default_factory=list)  # Scryfall 找不到的牌名（通常是牌表打錯字）
    error: str | None = None
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_json(self) -> dict:
        return {k: getattr(self, k) for k in ("lang", "status", "stage", "total", "done", *RESULTS, "unknown", "error")}


def deck_card_names(paths: Iterable[Path]) -> list[str]:
    """這些牌表用到的所有卡名（不重複）；讀不了的牌表略過。"""
    names: dict[str, None] = {}
    for p in paths:
        try:
            deck = parse_deck(p)
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        for e in (*deck.main, *deck.sideboard, *deck.commander):
            names[e.name] = None
    return list(names)


def run(job: PrefetchJob, names: list[str], db: CardDB, pdb: PrintedDB | None,
        fetch_one: Callable[[str, str, str, str], str]) -> None:
    """在背景執行緒跑。fetch_one(正式牌名, 版本, 面, 語言) 下載一張，回傳 RESULTS 其中之一。"""
    try:
        try:
            db.ensure(names)
        except CardNotFound:
            pass  # 找得到的已經存起來了；找不到的列在 unknown
        known = [n for n in names if n in db]
        job.unknown = [n for n in names if n not in db]
        db.refresh_images(known)
        cards = {db.get(n)["name"]: db.get(n) for n in known}  # 同一張牌可能用不同名字出現（例如雙面牌的正面名）
        if pdb is not None:
            job.stage = "printed"
            pdb.ensure(cards)
            pdb.refresh_artists(cards)
        tasks = [(name, version, face) for name, card in cards.items()
                 for face in (("front", "back") if is_dfc(card) else ("front",)) for version in VERSIONS]
        job.total, job.stage = len(tasks), "images"
        for name, version, face in tasks:
            if job.cancel.is_set():
                job.status = "cancelled"
                return
            result = fetch_one(name, version, face, job.lang)
            setattr(job, result, getattr(job, result) + 1)
            job.done += 1
        job.status = "done"
    except Exception as e:  # 連不上 Scryfall 等：停下來，把原因給網頁看
        job.error = str(e) or type(e).__name__
        job.status = "error"
