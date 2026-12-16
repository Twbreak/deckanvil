"""找外部程式（java、javac、git、ant）。

Windows 執行只有名字的程式（例如 java）時，會先找執行檔旁邊和目前資料夾，才找 PATH。DeckAnvil.exe 常常放在
「下載」資料夾，別的網站丟一個 java.exe 進去就會被執行。所以在 Windows 上自己從 PATH 找，換成完整路徑再執行。
其他系統本來就只找 PATH，不用改。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

WINDOWS = os.name == "nt"


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def which(name: str) -> str | None:
    """name 的完整路徑。使用者自己指定了路徑就照用。"""
    if not WINDOWS or os.path.dirname(name):
        return shutil.which(name)
    unsafe = [Path(sys.executable).parent, Path.cwd()]
    names = [name] if Path(name).suffix else [name + ext for ext in (".exe", ".cmd", ".bat")]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = Path(entry.strip('"'))
        if not folder.is_absolute() or any(_same(folder, u) for u in unsafe):
            continue
        for n in names:
            if (folder / n).is_file():
                return str(folder / n)
    return None


def command(cmd: list[str]) -> list[str]:
    """要交給 subprocess 的指令：Windows 上把程式名稱換成完整路徑，找不到丟 FileNotFoundError。"""
    if not WINDOWS or os.path.dirname(cmd[0]):
        return cmd
    found = which(cmd[0])
    if found is None:
        raise FileNotFoundError(f"找不到 {cmd[0]}")
    return [found, *cmd[1:]]
