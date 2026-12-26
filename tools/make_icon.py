"""從 icon.svg 產生 icon.ico（exe 和舊瀏覽器用）。改了 icon.svg 之後執行：uv run python tools/make_icon.py

用電腦上的 Edge 或 Chrome 把 SVG 畫成各種大小，再包成一個 .ico，不需要另外裝繪圖套件。
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from playwright.sync_api import Error, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "src/deckanvil/viewer/static"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def render(svg: str) -> list[bytes]:
    with sync_playwright() as p:
        for channel in ("msedge", "chrome", None):
            try:
                browser = p.chromium.launch(channel=channel)
                break
            except Error:
                continue
        else:
            sys.exit("找不到 Edge 或 Chrome")
        page = browser.new_page()
        out = []
        for size in SIZES:
            page.set_viewport_size({"width": size, "height": size})
            page.set_content(f"<style>body{{margin:0}}svg{{display:block;width:{size}px;height:{size}px}}</style>{svg}")
            out.append(page.screenshot(omit_background=True))
        browser.close()
    return out


def ico(images: list[bytes]) -> bytes:
    offset = 6 + 16 * len(images)
    head = struct.pack("<HHH", 0, 1, len(images))
    for size, png in zip(SIZES, images, strict=True):
        head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset)  # 256 寫成 0
        offset += len(png)
    return head + b"".join(images)


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else STATIC
    (folder / "icon.ico").write_bytes(ico(render((folder / "icon.svg").read_text(encoding="utf-8"))))
