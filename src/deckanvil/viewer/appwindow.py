"""像一般程式一樣使用 viewer（deckanvil viewer --app，點兩下 DeckAnvil.exe 就是這個）：
用 Edge 或 Chrome 開沒有網址列的獨立視窗、網頁上的「結束」按鈕、關掉視窗後自動結束。

終端機藏起來之後，使用者看不到伺服器還開著，所以一定要有辦法從網頁結束，忘了按也不能一直留在背景。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .. import selfupdate
from ..programs import WINDOWS, command, which

NAME = "DeckAnvil"
CLOSED_GRACE = 75  # 網頁都關了，等這麼久才結束：要比背景網頁回報的間隔（最慢一分鐘一次）長
START_GRACE = 300  # 剛啟動，網頁還沒打開過
HUMAN_GRACE = 600  # 自己打到一半關掉視窗：留這麼久讓他回來接
MAX_PAGES = 200


# ---------------------------------------------------------------- 獨立視窗


def _windows_default() -> str | None:
    """Windows 的預設瀏覽器是 Edge 或 Chrome 時回傳哪一個：用同一個，原本存在瀏覽器裡的設定才會在。"""
    try:
        import winreg

        key = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            prog = str(winreg.QueryValueEx(k, "ProgId")[0])
    except (ImportError, OSError):
        return None
    return "chrome" if prog.startswith("ChromeHTML") else "edge" if prog.startswith("MSEdgeHTM") else None


def browsers() -> list[Path]:
    """這台電腦上能開獨立視窗的瀏覽器，先用的在前面。只看固定的安裝位置，不找目前資料夾（見 programs.py）。"""
    if WINDOWS:
        folders = [Path(v) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if (v := os.environ.get(k))]
        parts = {"edge": "Microsoft/Edge/Application/msedge.exe", "chrome": "Google/Chrome/Application/chrome.exe"}
        order = ["chrome", "edge"] if _windows_default() == "chrome" else ["edge", "chrome"]
        found = [f / parts[name] for name in order for f in folders]
    elif sys.platform == "darwin":
        found = [folder / f"{name}.app/Contents/MacOS/{name}" for name in ("Google Chrome", "Microsoft Edge")
                 for folder in (Path("/Applications"), Path.home() / "Applications")]
    else:
        found = [Path(p) for n in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge") if (p := which(n))]
    return [p for p in found if p.is_absolute() and p.is_file()]


def open_window(url: str) -> None:
    """開獨立視窗。瀏覽器已經開著時會共用它；沒有 Edge 和 Chrome、或開不起來，就用預設瀏覽器開分頁。"""
    for exe in browsers():
        try:
            if sys.platform == "darwin":
                # 直接執行的話，macOS 把瀏覽器算成終端機（或 Claude 之類的程式）開的，不讓它讀自己的設定檔，一啟動就當掉。
                # 交給 open 開就跟點 Dock 一樣。-n：已經開著時也要把網址交過去，不然 --args 會被忽略
                app = exe.parents[2]
                subprocess.run(command(["/usr/bin/open", "-n", "-a", str(app), "--args", f"--app={url}"]), check=True,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
                return
            # 另外一個工作階段：在終端機按 Ctrl+C 結束 DeckAnvil 時，不要連瀏覽器一起關掉
            subprocess.Popen(command([str(exe), f"--app={url}"]), cwd=exe.parent, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
        except (OSError, subprocess.SubprocessError):
            continue
    webbrowser.open(url)


def running(url: str) -> dict | None:
    """這個網址上的 DeckAnvil 的狀態（/api/app）；是別的程式佔著連接埠就回傳 None。"""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"{url}api/app", timeout=3) as r:
            info = json.load(r)
        return info if info.get("app") == NAME else None
    except (OSError, ValueError, AttributeError):
        return None


# ---------------------------------------------------------------- 還有沒有人在用


class Presence:
    """哪些網頁開著。網頁打開和關掉時各說一聲。

    瀏覽器會讓最小化的視窗睡著，回報停了不代表關了。只有網頁說過「關掉了」才算，漏掉的話頂多是多留在背景，
    不會在使用者還開著網頁時結束。網頁平常也會再說「開著」：更新後重新啟動的程式不知道原本開了哪些。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.lock = threading.Lock()
        self.pages: set[str] = set()
        self.seen = False  # 有網頁打開過
        self.last = clock()

    def touch(self) -> None:
        self.last = self.clock()

    def set(self, page: str, is_open: bool) -> None:
        with self.lock:
            self.touch()
            if not is_open:
                self.pages.discard(page)
            elif len(self.pages) < MAX_PAGES:
                self.pages.add(page)
                self.seen = True

    def gone(self, grace: float = CLOSED_GRACE) -> bool:
        """網頁都關掉、也沒有任何請求，已經超過 grace 秒。"""
        with self.lock:
            return not self.pages and self.clock() - self.last >= (grace if self.seen else max(grace, START_GRACE))


class PageState(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    open: bool


class QuitRequest(BaseModel):
    """一定要送 JSON（跟 forgesetup.InstallRequest 一樣的理由）。"""


def register(app: FastAPI, *, why: Callable[[], str | None], stop: Callable[[], None]) -> Presence:
    """why：現在結束會中斷什麼（給使用者看的一句話）；stop：停掉所有對局，等 Forge 都關了才回來。"""
    presence = Presence()
    app.state.quit = None  # serve() 換成真的結束；測試和開放給區域網路時沒有，網頁就不顯示按鈕
    lock = threading.Lock()
    quitting = False

    def finish() -> None:
        try:
            stop()
        finally:
            app.state.quit()

    def quit_app() -> None:
        nonlocal quitting
        with lock:
            if quitting:
                return
            quitting = True
        threading.Thread(target=finish, daemon=True, name="quit").start()

    app.state.quit_app = quit_app

    @app.get("/api/app")
    def app_info() -> dict:
        return {"app": NAME, "version": selfupdate.current_version(), "can_quit": app.state.quit is not None, "busy": why(),
                "quitting": quitting}

    @app.post("/api/app/page")
    def app_page(body: PageState) -> dict:
        presence.set(body.id, body.open)
        return {}

    @app.post("/api/app/quit")
    def app_quit(body: QuitRequest) -> dict:
        if app.state.quit is None:
            raise HTTPException(409, "這個 DeckAnvil 不能從網頁結束，請到執行它的電腦上關掉")
        quit_app()
        return {}

    return presence


def quit_when_unused(presence: Presence, working: Callable[[], bool], playing: Callable[[], bool], quit_app: Callable[[], None],
                     every: float = 2) -> None:
    """網頁都關了就結束。還有對局、安裝、報告在跑（working）就等它做完；自己打到一半（playing）多留一陣子。"""
    while True:
        time.sleep(every)
        if working():
            presence.touch()  # 做完之後再從頭等，讓使用者有時間回來看
        elif presence.gone(HUMAN_GRACE if playing() else CLOSED_GRACE):
            quit_app()
            return
