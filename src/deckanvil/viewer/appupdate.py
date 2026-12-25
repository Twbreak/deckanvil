"""「設定 → 更新」的 DeckAnvil 部分：查新版、下載換上去、重新啟動（見 selfupdate.py）。Forge 的在 forgesetup.py。"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .. import selfupdate
from ..forgeupdate import Release


class CheckRequest(BaseModel):
    """一定要送 JSON（跟 forgesetup.InstallRequest 一樣的理由）。"""


class UpdateRequest(BaseModel):
    version: str  # 使用者看到、同意更新的那一版


class AppUpdate:
    def __init__(self, root: Path, busy: Callable[[], str | None], restart: Callable[[], None]) -> None:
        self.root, self.busy, self.restart = root, busy, restart
        self.lock = threading.Lock()
        self.latest: Release | None = None
        self.status = "idle"  # idle／running／restarting／error
        self.percent: int | None = None
        self.line = ""
        self.error: str | None = None

    def view(self) -> dict:
        kind, current = selfupdate.install_kind(), selfupdate.current_version()
        with self.lock:
            latest = self.latest.tag.removeprefix("v") if self.latest else None
            return {"current": current, "kind": kind, "latest": latest, "command": selfupdate.COMMANDS.get(kind),
                    "page": f"https://github.com/{selfupdate.REPO}/releases/latest",
                    "newer": bool(latest) and selfupdate.is_newer(latest, current),
                    "job": {"status": self.status, "percent": self.percent, "line": self.line, "error": self.error}}

    def check(self) -> None:
        try:
            latest = selfupdate.fetch_latest()
        except RuntimeError as e:
            raise HTTPException(502, str(e)) from None
        with self.lock:
            self.latest = latest

    def start(self, version: str) -> None:
        if selfupdate.install_kind() != "exe":
            raise HTTPException(409, "只有 DeckAnvil.exe 可以自動更新")
        if why := self.busy():
            raise HTTPException(409, f"{why}，等它結束再更新")
        with self.lock:
            if self.status in ("running", "restarting"):
                raise HTTPException(409, "已經在更新了")
            release = self.latest
            if release is None or release.tag.removeprefix("v") != version:
                raise HTTPException(409, "請先按「檢查更新」")
            if not selfupdate.is_newer(version, selfupdate.current_version()):
                raise HTTPException(409, "已經是最新版")
            self.status, self.percent, self.line, self.error = "running", None, "準備中…", None
        threading.Thread(target=self._run, args=(release,), daemon=True).start()

    def _progress(self, done: int, total: int) -> None:
        with self.lock:
            self.percent = done * 100 // total if total else None

    def _log(self, line: str) -> None:
        with self.lock:
            self.line, self.percent = line, None

    def _run(self, release: Release) -> None:
        try:
            exe = Path(sys.executable)
            fresh = selfupdate.prepare(release, exe, self.root / "data" / "cache" / "app-update",
                                       progress=self._progress, log=self._log)
            if self.busy():  # 下載途中又開了對局：不要打斷它
                self._log("新版準備好了，等對局結束就更新…")
                while self.busy():
                    time.sleep(1)
            with self.lock:
                self.status, self.line, self.percent = "restarting", "重新啟動中…", None
            time.sleep(1.5)  # 讓網頁先看到「重新啟動中」
            selfupdate.swap(fresh, exe)
        except Exception as e:  # noqa: BLE001 — 在背景執行緒裡，任何錯誤都要讓網頁看得到
            with self.lock:
                self.status, self.percent, self.error = "error", None, str(e) or type(e).__name__
            return
        self.restart()


def register(app: FastAPI, *, root: Path, busy: Callable[[], str | None]) -> Callable[[], bool]:
    """回傳「是不是正在更新」的函式。"""
    updater = AppUpdate(root, busy, lambda: app.state.restart())

    @app.get("/api/app/update")
    def app_update() -> dict:
        return updater.view()

    @app.post("/api/app/update/check")
    def app_update_check(body: CheckRequest) -> dict:
        updater.check()
        return updater.view()

    @app.post("/api/app/update")
    def app_update_start(body: UpdateRequest) -> dict:
        updater.start(body.version)
        return updater.view()

    return lambda: updater.status in ("running", "restarting")
