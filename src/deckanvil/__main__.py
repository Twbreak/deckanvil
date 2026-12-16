"""python -m deckanvil，也是 Release 上 DeckAnvil.exe 的進入點（DeckAnvil.spec）。

雙擊 exe 沒有參數，直接開網頁；加參數時跟 deckanvil 指令一樣。"""

from __future__ import annotations

import sys

from deckanvil.cli import main


def run(argv: list[str], frozen: bool) -> int:
    if not frozen or argv:
        return main(argv)
    print("DeckAnvil 啟動中，瀏覽器會自動打開。使用時不要關掉這個視窗，關掉就會結束。")
    code = main(["viewer"])
    if code:  # 雙擊開的視窗會馬上關掉，停一下才看得到錯誤
        input("按 Enter 關閉…")
    return code


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], getattr(sys, "frozen", False)))
