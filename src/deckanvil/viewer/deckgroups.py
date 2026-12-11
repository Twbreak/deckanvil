"""牌組頁的分組，存在 data/deck-groups.json。

只記「哪個分組有哪些牌組」，不搬動 decks/ 裡的檔案：CLI（forge-sim decks/…）、對打頁記住的牌組、
結果裡的牌組名稱都不受影響。格式：

    {"groups": [{"id": "g-xxxx", "name": "標準賽", "decks": ["decks/a.txt", …]}, …]}

分組的順序就是畫面上的順序；一副牌最多在一個分組，不在任何分組的就是「未分組」。
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from ..fileio import write_atomic

MAX_GROUPS = 200
MAX_NAME = 40
_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_DECK = re.compile(r"^decks/[^/\\]+$")


class GroupProblem(ValueError):
    """存不進去的分組資料，訊息直接給使用者看。"""


def normalize(groups: object) -> list[dict]:
    """檢查並整理分組：名稱去頭尾空白、牌組路徑只能是 decks/ 底下的檔案、同一副牌只留在第一個分組。"""
    if not isinstance(groups, list):
        raise GroupProblem("分組資料格式不對")
    if len(groups) > MAX_GROUPS:
        raise GroupProblem(f"分組最多 {MAX_GROUPS} 個")
    out, ids, seen = [], set(), set()
    for g in groups:
        if not isinstance(g, dict):
            raise GroupProblem("分組資料格式不對")
        gid, name, decks = g.get("id"), g.get("name"), g.get("decks", [])
        if not isinstance(gid, str) or not _ID.match(gid):
            raise GroupProblem("分組代號格式不對")
        if gid in ids:
            raise GroupProblem("分組代號重複")
        name = name.strip() if isinstance(name, str) else ""
        if not name:
            raise GroupProblem("分組名稱不能是空的")
        if len(name) > MAX_NAME:
            raise GroupProblem(f"分組名稱最多 {MAX_NAME} 個字")
        if not isinstance(decks, list) or not all(isinstance(d, str) for d in decks):
            raise GroupProblem("分組的牌組清單格式不對")
        bad = next((d for d in decks if not _DECK.match(d) or d.endswith((".", " ")) or "/.." in d), None)
        if bad is not None:
            raise GroupProblem(f"不是 decks/ 裡的牌組：{bad}")
        kept = [d for d in dict.fromkeys(decks) if d not in seen]
        seen.update(kept)
        ids.add(gid)
        out.append({"id": gid, "name": name, "decks": kept})
    return out


class DeckGroups:
    """讀寫 data/deck-groups.json。檔案壞掉或不存在就當作沒有分組；被別的程式改了會重新讀。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return normalize(raw.get("groups", []) if isinstance(raw, dict) else [])
        except (OSError, ValueError):  # GroupProblem 也是 ValueError：手動改壞了就當作沒有分組，不擋住牌組頁
            return []

    def save(self, groups: object) -> list[dict]:
        clean = normalize(groups)
        with self._lock:
            write_atomic(self.path, json.dumps({"groups": clean}, ensure_ascii=False, indent=1) + "\n")
        return clean

    def forget(self, deck: str) -> None:
        """牌組刪掉了：從所在的分組拿掉。"""
        with self._lock:
            groups = self.all()
            if any(deck in g["decks"] for g in groups):
                for g in groups:
                    g["decks"] = [d for d in g["decks"] if d != deck]
                write_atomic(self.path, json.dumps({"groups": groups}, ensure_ascii=False, indent=1) + "\n")
