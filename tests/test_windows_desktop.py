"""在真的 Windows 桌面上雙擊 DeckAnvil.exe：終端機要藏起來、獨立視窗要打開、關掉視窗後要自己結束。

會打開真的瀏覽器視窗、用真的 8765 埠，所以平常跳過，由發佈流程在 GitHub 的主機上執行：
DECKANVIL_DESKTOP_TEST=1 DECKANVIL_EXE=dist/DeckAnvil.exe uv run pytest tests/test_windows_desktop.py
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
URL = "http://127.0.0.1:8765/"
CONSOLES = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"}  # 舊的終端機、Windows Terminal
WM_CLOSE = 0x10
pytestmark = pytest.mark.skipif(os.name != "nt" or not os.environ.get("DECKANVIL_DESKTOP_TEST"),
                                reason="要 Windows 桌面，並設定 DECKANVIL_DESKTOP_TEST")


def windows() -> dict[int, tuple[str, str, bool]]:
    """桌面上看得到的視窗：代號 → (種類, 標題, 是不是縮到工作列)。"""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    out: dict[int, tuple[str, str, bool]] = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if user32.IsWindowVisible(wintypes.HWND(hwnd)):
            cls, title = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(wintypes.HWND(hwnd), cls, 256)
            user32.GetWindowTextW(wintypes.HWND(hwnd), title, 256)
            if not title.value.endswith("wsl.exe"):  # GitHub 的 Windows 11 主機自己會跳出來
                out[hwnd] = (cls.value, title.value, bool(user32.IsIconic(wintypes.HWND(hwnd))))
        return True

    user32.EnumWindows(each, 0)
    return out


def close(hwnd: int) -> None:
    import ctypes
    from ctypes import wintypes

    ctypes.WinDLL("user32").PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)


def until(check, seconds: float, what: str):
    end = time.monotonic() + seconds
    while True:
        if value := check():
            return value
        assert time.monotonic() < end, f"等不到：{what}。桌面上的視窗：{windows()}"
        time.sleep(0.2)


def answers() -> bool:
    try:
        return json.load(urllib.request.urlopen(URL + "api/app", timeout=3))["app"] == "DeckAnvil"
    except OSError:
        return False


@pytest.fixture
def double_click(tmp_path: Path):
    """跟檔案總管雙擊一樣：沒有參數、自己一個新的終端機。"""
    exe = (ROOT / os.environ["DECKANVIL_EXE"]).resolve()
    env = {**os.environ, "DECKANVIL_HOME": str(tmp_path / "home")}

    def start(*args: str) -> subprocess.Popen:
        return subprocess.Popen([str(exe), *args], env=env, cwd=exe.parent, creationflags=subprocess.CREATE_NEW_CONSOLE)

    yield start
    subprocess.run(["taskkill", "/F", "/T", "/IM", exe.name], capture_output=True)


def ended() -> bool:
    """DeckAnvil 的行程都不在了（雙擊的那一個會把自己重開一次，所以看名稱）。"""
    name = Path(os.environ["DECKANVIL_EXE"]).name
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}"], capture_output=True, text=True, errors="replace").stdout
    return name.lower() not in out.lower()


def test_double_click_hides_the_console_and_ends_with_the_window(double_click):
    before = set(windows())

    def new(kind=None) -> dict:
        return {h: w for h, w in windows().items() if h not in before and (kind is None or w[0] in kind)}

    def ours() -> dict:
        return {h: w for h, w in new().items() if w[0].startswith("Chrome_WidgetWin") and "DeckAnvil" in w[1]}

    double_click()
    until(answers, 90, "伺服器啟動")
    until(ours, 60, "DeckAnvil 的獨立視窗")
    until(lambda: not new(CONSOLES), 10, "終端機不見")

    # 執行 java、javac 時也不能跳出黑色視窗
    flashed: list = []
    done = threading.Event()

    def watch() -> None:
        while not done.is_set():
            flashed.extend(new(CONSOLES).values())
            time.sleep(0.01)

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        urllib.request.urlopen(URL + "api/forge/setup", timeout=70).read()
    finally:
        done.set()
        watcher.join()
    assert not flashed

    # 再雙擊一次：不會多一個 DeckAnvil，只多一個視窗
    double_click()
    until(lambda: len(ours()) == 2, 60, "第二個視窗")
    until(lambda: not new(CONSOLES), 10, "第二個終端機不見")

    first, second = ours()
    close(first)
    until(lambda: len(ours()) == 1, 20, "關掉一個視窗")
    time.sleep(85)  # 比 CLOSED_GRACE 久：還有一個視窗開著，不能結束
    assert answers()
    close(second)
    until(ended, 120, "最後一個視窗關掉後自己結束")
    assert not answers()


def test_started_the_way_an_old_version_does_after_updating(double_click, tmp_path: Path):
    """0.2.6 更新後用這樣的參數啟動新版：不能留下終端機，也要能結束。"""
    before = set(windows())
    double_click("--home", str(tmp_path / "home"), "viewer", "--host", "127.0.0.1", "--port", "8765", "--no-browser")
    until(answers, 90, "伺服器啟動")
    until(lambda: not [w for h, w in windows().items() if h not in before and w[0] in CONSOLES], 10, "終端機不見")
    urllib.request.urlopen(urllib.request.Request(URL + "api/app/quit", data=b"{}", headers={"Content-Type": "application/json"}))
    until(ended, 30, "按結束後真的關掉")


def test_failure_is_shown_in_a_message_box(double_click):
    import socket

    before = set(windows())
    with socket.create_server(("127.0.0.1", 8765)):  # 別的程式佔著連接埠
        double_click()
        box = until(lambda: [h for h, w in windows().items() if h not in before and w[0] == "#32770" and w[1] == "DeckAnvil"],
                    90, "錯誤訊息視窗")
        assert not [w for h, w in windows().items() if h not in before and w[0] in CONSOLES]
        close(box[0])
        until(ended, 30, "關掉訊息後結束")
