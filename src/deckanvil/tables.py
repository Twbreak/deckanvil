"""終端機表格：中文字算兩格寬，欄位才對得齊。"""

from __future__ import annotations

import unicodedata


def text_width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def _pad(s: str, width: int, align: str) -> str:
    gap = width - text_width(s)
    if gap <= 0:
        return s
    return " " * gap + s if align == "r" else s + " " * gap


def render(headers: list[str], rows: list[list[object]], align: str | None = None) -> str:
    cols = len(headers)
    align = align or "l" + "r" * (cols - 1)
    cells = [[str(v) for v in r] for r in rows]
    widths = [max(text_width(r[i]) for r in [headers, *cells]) for i in range(cols)]

    def line(r: list[str]) -> str:
        return "  ".join(_pad(v, widths[i], align[i]) for i, v in enumerate(r)).rstrip()

    return "\n".join([line(headers), "  ".join("-" * w for w in widths), *map(line, cells)])


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"
