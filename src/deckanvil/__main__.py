"""python -m deckanvil，也是 Release 上 DeckAnvil.exe 的進入點（DeckAnvil.spec）。

雙擊 exe 沒有參數，直接開獨立視窗，不留終端機；加參數時跟 deckanvil 指令一樣。

Windows 11 預設的 Windows Terminal 不讓程式把它藏起來，只能縮小（PyInstaller 的 hide_console 也一樣）。
所以雙擊時用「沒有視窗的終端機」把自己重開一次，原本那個跟著這個行程結束就關掉了。"""

from __future__ import annotations

import contextlib
import os
import sys
import traceback
from pathlib import Path

from deckanvil import selfupdate
from deckanvil.cli import main

RESTARTED = "DECKANVIL_NO_CONSOLE"  # 已經重開過了，不要再重開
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


def own_console() -> bool:
    """終端機是不是為了這個程式才開的（雙擊、捷徑、更新後重新啟動），而不是使用者在自己的終端機裡輸入指令。"""
    try:
        import ctypes

        pids = (ctypes.c_uint32 * 8)()
        # 單一執行檔有兩個行程：解壓縮的和真正在跑的。從 PowerShell、cmd 執行時還會多一個以上
        return 1 <= ctypes.windll.kernel32.GetConsoleProcessList(pids, 8) <= 2
    except (ImportError, AttributeError):  # 不是 Windows
        return False


def run(argv: list[str], frozen: bool) -> int:
    if not frozen:
        return main(argv)
    restarted = os.environ.pop(RESTARTED, None) is not None
    argv = argv or ["viewer", "--app"]
    alone = not restarted and "viewer" in argv and own_console()
    if alone and "--app" not in argv:  # 0.2.6 以前的版本更新後這樣啟動；沒有終端機可以關，要能自己結束
        argv = [*argv, "--app"]
    if "--app" not in argv:
        return main(argv)
    if alone:
        try:
            selfupdate.relaunch(argv, hidden=True, env={RESTARTED: "1"})
            return 0
        except OSError:
            pass  # 開不起來（例如防毒擋下）就留著終端機照常用
    err = Tee(sys.stderr)
    with contextlib.redirect_stderr(err):
        try:
            code = main(argv)
        except SystemExit as e:  # uvicorn 用不了連接埠時直接 sys.exit(1)
            code = e.code if isinstance(e.code, int) else int(e.code is not None)
        except Exception:  # noqa: BLE001 — 沒有終端機可以看，任何錯誤都要說
            traceback.print_exc()
            code = 1
    if code:
        show_error(err.text)
    return code


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], getattr(sys, "frozen", False)))
