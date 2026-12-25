"""python -m deckanvil，也是 Release 上 DeckAnvil.exe 的進入點（DeckAnvil.spec）。

雙擊 exe 沒有參數，直接開獨立視窗，終端機會藏起來；加參數時跟 deckanvil 指令一樣。"""

from __future__ import annotations

import contextlib
import sys
import traceback
from pathlib import Path

from deckanvil.cli import main

ERROR_LOG = Path.home() / "DeckAnvil" / "startup-error.log"


class Tee:
    """照樣寫到原本的地方，另外留下最後一段，給錯誤視窗用。"""

    KEEP = 20_000

    def __init__(self, stream) -> None:
        self.stream, self.text = stream, ""

    def write(self, text: str) -> int:
        self.text = (self.text + text)[-self.KEEP:]
        return self.stream.write(text)

    def __getattr__(self, name: str):
        return getattr(self.stream, name)


def show_error(text: str) -> None:
    """終端機藏起來了，錯誤要用訊息視窗才看得到；完整內容另外存一份。"""
    where = ""
    try:
        ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)
        ERROR_LOG.write_text(text, encoding="utf-8")
        where = f"\n\n完整內容：{ERROR_LOG}"
    except OSError:
        pass
    message = f"DeckAnvil 沒辦法繼續執行。\n\n{text.strip()[-800:]}{where}"
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "DeckAnvil", 0x10 | 0x10000)  # 錯誤圖示、放到最前面
    except (ImportError, AttributeError):  # 不是 Windows
        print(message, file=sys.stderr)


def run(argv: list[str], frozen: bool) -> int:
    if not frozen or (argv and "--app" not in argv):  # 更新後重新啟動的也有 --app
        return main(argv)
    err = Tee(sys.stderr)
    with contextlib.redirect_stderr(err):
        try:
            code = main(argv or ["viewer", "--app"])
        except Exception:  # noqa: BLE001 — 沒有終端機可以看，任何錯誤都要說
            traceback.print_exc()
            code = 1
    if code:
        show_error(err.text)
    return code


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], getattr(sys, "frozen", False)))
