"""網頁的設定（顯示選項、上次選的牌組、對打和店家賽的設定…），存在 data/viewer-settings.json。

以前存在瀏覽器裡，瀏覽器設成擋住網站資料時就記不住，換一個瀏覽器也要重設。存在這裡就跟用哪個瀏覽器無關。
內容是「名稱 → 文字」，意義由網頁決定（static/prefs.js），這裡只檢查格式和大小。網頁打開時跟 index.html 一起送出去。
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from ..fileio import write_atomic

MAX_KEYS = 5000  # 抽牌模擬的條件是每副牌一筆
MAX_VALUE = 200_000
MAX_TOTAL = 4_000_000
MAX_PAGES = 200
_KEY = re.compile(r"deckanvil\.[^\x00-\x1f]{1,400}")
SLOT = '<script type="application/json" id="saved-settings">null</script>'


class PrefsProblem(ValueError):
    """存不進去的設定，訊息直接給使用者看。"""


class Prefs:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._seen: dict[str, int] = {}  # 網頁 → 收過第幾次送來的

    def all(self) -> dict[str, str] | None:
        """存過的設定；還沒存過（或檔案壞掉）是 None，網頁會把以前存在瀏覽器裡的帶過來。"""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        return {k: v for k, v in raw.items() if _KEY.fullmatch(k) and isinstance(v, str)}

    def update(self, changes: dict[str, str | None], page: str = "", n: int = 0) -> None:
        """只改送來的這幾個（None 是刪掉）：同時開兩個視窗時，不會把對方改的蓋回舊的。

        page、n：哪一頁第幾次送的。每次都包含前面還沒存好的，所以比較晚到的舊請求直接不理。"""
        for key, value in changes.items():
            if not _KEY.fullmatch(key):
                raise PrefsProblem("設定的名稱不對")
            if value is not None and len(value) > MAX_VALUE:
                raise PrefsProblem("設定的內容太長")
        with self._lock:
            if page and n <= self._seen.get(page, 0):
                return
            old = self.all()
            new = {k: v for k, v in {**(old or {}), **changes}.items() if v is not None}
            if len(new) > MAX_KEYS or sum(len(k) + len(v) for k, v in new.items()) > MAX_TOTAL:
                raise PrefsProblem("設定太多了，存不下")
            if new != old:
                write_atomic(self.path, json.dumps(new, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
            if page:  # 存好了才算收過
                self._seen.pop(page, None)
                self._seen[page] = n
                if len(self._seen) > MAX_PAGES:
                    del self._seen[next(iter(self._seen))]

    def into(self, html: str) -> str:
        """把設定放進 index.html：網頁的程式一開始就要用，等另外的請求回來會先閃一下預設值。"""
        with self._lock:  # 改完馬上重新整理：等正在存的那一次存完
            values = self.all()
        text = json.dumps(values).replace("<", "\\u003c")  # 內容裡有 </script> 也不能提早結束
        return html.replace(SLOT, SLOT.replace("null", text), 1)
