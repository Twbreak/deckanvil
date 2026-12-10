"""法術力費用解析與支付（用二分圖匹配判斷顏色夠不夠）。"""

from __future__ import annotations

import re
from dataclasses import dataclass

COLORS = "WUBRG"
_SYM_RE = re.compile(r"\{([^}]+)\}")


@dataclass(frozen=True)
class Cost:
    """一個咒語面的費用：generic 是一般法術力，pips 是每個有色符號可以用哪些顏色付。"""

    generic: int = 0
    pips: tuple[frozenset[str], ...] = ()

    @property
    def total(self) -> int:
        return self.generic + len(self.pips)

    @property
    def colors(self) -> frozenset[str]:
        out: set[str] = set()
        for pip in self.pips:
            out |= pip
        return frozenset(c for c in out if c in COLORS)


def parse_cost(text: str | None) -> Cost:
    """把 Scryfall 的 mana_cost（例如 "{2}{W}{U}"）轉成 Cost。

    簡化：X 當作 0；非瑞克西亞符號當作付生命（不需要法術力）；
    {2/W} 當作白色符號；雪境 {S} 當作一般法術力。
    """
    generic = 0
    pips: list[frozenset[str]] = []
    for raw in _SYM_RE.findall(text or ""):
        sym = raw.upper()
        if sym.isdigit():
            generic += int(sym)
        elif sym in ("X", "Y", "Z"):
            continue
        elif sym in COLORS or sym == "C":
            pips.append(frozenset(sym))
        elif sym == "S":
            generic += 1
        elif "/" in sym:
            parts = sym.split("/")
            if "P" in parts:
                continue
            colored = frozenset(p for p in parts if p in COLORS or p == "C")
            if colored:
                pips.append(colored)
    return Cost(generic, tuple(pips))


def pay(cost: Cost, sources: list[frozenset[str]]) -> list[frozenset[str]] | None:
    """用 sources（每個來源能產的顏色）支付 cost。

    成功時回傳剩下沒用到的來源，付不出來回傳 None。
    有色符號用二分圖匹配（Kuhn），彈性小的來源優先使用，保留萬用來源給後面的咒語。
    """
    if cost.total > len(sources):
        return None
    order = sorted(range(len(sources)), key=lambda i: len(sources[i]))
    owner: dict[int, int] = {}  # 來源編號 -> 付哪個有色符號

    def assign(pip: int, seen: set[int]) -> bool:
        for i in order:
            if i in seen or not (sources[i] & cost.pips[pip]):
                continue
            seen.add(i)
            if i not in owner or assign(owner[i], seen):
                owner[i] = pip
                return True
        return False

    for pip in range(len(cost.pips)):
        if not assign(pip, set()):
            return None
    rest = [i for i in order if i not in owner]
    if len(rest) < cost.generic:
        return None
    used = set(owner) | set(rest[: cost.generic])
    return [s for i, s in enumerate(sources) if i not in used]
