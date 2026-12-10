"""牌表讀寫：支援 Forge .dck、MTG Arena 匯出、MTGO／純文字牌表。"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Entry:
    count: int
    name: str
    set_code: str | None = None


@dataclass
class Deck:
    name: str
    main: list[Entry] = field(default_factory=list)
    sideboard: list[Entry] = field(default_factory=list)
    commander: list[Entry] = field(default_factory=list)

    @property
    def main_count(self) -> int:
        return sum(e.count for e in self.main)


_SECTIONS = {
    "main": "main",
    "mainboard": "main",
    "maindeck": "main",
    "deck": "main",
    "sideboard": "sideboard",
    "side": "sideboard",
    "companion": "sideboard",  # 夥伴在牌庫外，模擬時當作備牌
    "commander": "commander",
    "commanders": "commander",
    "about": "about",
    "metadata": "about",
}
_LINE_RE = re.compile(r"^(\d+)\s*[xX]?\s+(.+?)\s*$")
_ARENA_RE = re.compile(r"^(.*?)\s+\(([A-Za-z0-9_]+)\)(?:\s+\S+)?$")


def parse_deck(path: Path) -> Deck:
    return parse_deck_text(path.read_text(encoding="utf-8-sig"), default_name=path.stem)


def parse_deck_text(text: str, default_name: str = "deck") -> Deck:
    deck = Deck(name=default_name)
    section = "main"
    saw_header = False
    saw_main = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            # MTGO／純文字牌表沒有段落標題時，空行之後是備牌
            if not saw_header and saw_main and section == "main":
                section = "sideboard"
            continue
        if line.startswith(("#", "//")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = _SECTIONS.get(line[1:-1].strip().lower(), "ignore")
            saw_header = True
            continue
        bare = line.rstrip(":").strip().lower()
        if bare in _SECTIONS:
            section = _SECTIONS[bare]
            saw_header = True
            continue
        if section == "about":
            # Forge：Name=xxx；Arena：Name xxx
            key, _, value = line.replace("=", " ", 1).partition(" ")
            if key.lower() == "name" and value.strip():
                deck.name = value.strip()
            continue
        m = _LINE_RE.match(line)
        if not m or section == "ignore":
            continue
        count, rest = int(m.group(1)), m.group(2)
        set_code = None
        if "|" in rest:  # Forge：Card Name|SET|版畫編號
            parts = [p.strip() for p in rest.split("|")]
            rest, set_code = parts[0], (parts[1] or None)
        else:
            am = _ARENA_RE.match(rest)
            if am:
                rest, set_code = am.group(1).strip(), am.group(2)
        getattr(deck, section).append(Entry(count, rest, set_code))
        if section == "main":
            saw_main = True
    return deck


def to_dck_text(deck: Deck, rename: Callable[[str], str] | None = None) -> str:
    """輸出 Forge .dck。不寫系列代碼，讓 Forge 自己挑版本（Arena 專用代碼 Forge 常常不認得）。"""
    r = rename or (lambda n: n)
    lines = ["[metadata]", f"Name={deck.name}"]
    if deck.commander:
        lines.append("[Commander]")
        lines += [f"{e.count} {r(e.name)}" for e in deck.commander]
    lines.append("[Main]")
    lines += [f"{e.count} {r(e.name)}" for e in deck.main]
    if deck.sideboard:
        lines.append("[Sideboard]")
        lines += [f"{e.count} {r(e.name)}" for e in deck.sideboard]
    return "\n".join(lines) + "\n"


def ascii_hash(text: str) -> str:
    """把名稱轉成英數字檔名時附加的短雜湊：非 ASCII 的字（例如中文）會整段被換掉，
    不加雜湊的話「單藍城鎮」和「紅單快攻」會變成同一個檔名。"""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:6]
