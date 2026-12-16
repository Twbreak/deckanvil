"""存檔的共用小工具。"""

from __future__ import annotations

import gzip
import os
import tempfile
import time
import zlib
from pathlib import Path

MAX_GZIP_BYTES = 200 << 20  # 一局回放解開約 800 KB；別人給的壓縮檔可能幾百 KB 解開成好幾 GB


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


def read_gzip(path: Path) -> bytes:
    """解開 .gz。太大或壞掉丟 ValueError：結果可能是別人給的，不能把記憶體吃光。"""
    try:
        with gzip.open(path, "rb") as f:
            data = f.read(MAX_GZIP_BYTES + 1)
    except FileNotFoundError:
        raise
    except (OSError, EOFError, zlib.error) as e:
        raise ValueError(f"{path.name} 讀不出來：{e}") from None
    if len(data) > MAX_GZIP_BYTES:
        raise ValueError(f"{path.name} 解開後超過 {MAX_GZIP_BYTES >> 20} MB，不像是對局紀錄")
    return data
