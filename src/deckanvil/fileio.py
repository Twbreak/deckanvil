"""存檔的共用小工具。"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path


def write_atomic(path: Path, data: str | bytes, encoding: str = "utf-8") -> None:
    """先寫到同資料夾的暫存檔再換上去：讀的人不會讀到寫一半的檔案，程式中途當掉也不會留下壞檔。

    暫存檔名每次都不同。以前固定用 <檔名>.tmp，兩個請求同時存同一個檔案時會搶同一個暫存檔，
    Windows 上會出現 WinError 32（檔案被另一個程序使用中）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        if isinstance(data, bytes):
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        else:
            with os.fdopen(fd, "w", encoding=encoding) as f:  # 文字模式：換行跟 Path.write_text 一樣
                f.write(data)
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows：別的執行緒正在讀或換同一個檔案，等一下再試
                if attempt == 19:
                    raise
                time.sleep(0.05)
    finally:
        Path(tmp).unlink(missing_ok=True)
