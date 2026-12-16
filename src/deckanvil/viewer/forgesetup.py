"""網頁上第一次安裝 Forge：檢查 Java、下載安裝、回報進度。

只管「還沒有 Forge」的情況，跟 deckanvil forge-update 走同一套流程（下載、檢查，全部通過才放進 forge/）。
升級、換回舊版仍然用命令列：升級會換掉正在用的 Forge，要先確定沒有對局在跑。
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .. import forgeupdate
from ..forge import ForgeEnv
from ..forgecheck import _java_major, _version_line
from ..scryfall import CardDB
from . import recorder

MIN_JAVA = 17
MAX_LINES = 200
_PERCENT = re.compile(r"^\s*(\d+)%$")


class InstallRequest(BaseModel):
    """一定要送 JSON：別的網站的表單送不出這種請求，不能偷偷叫這台電腦下載。"""
    channel: Literal["release"]


def java_status(env: ForgeEnv) -> dict:
    """Java 能不能用。javac 要實際執行看看：macOS 沒裝 JDK 時 /usr/bin/javac 也存在，只是跑不起來。"""
    java = _version_line([env.java, "-version"])
    major = _java_major(java)
    if major is None:
        return {"ok": False, "version": None, "problem": f"找不到 Java。Forge 需要 JDK {MIN_JAVA} 以上。"}
    if major < MIN_JAVA:
        return {"ok": False, "version": java, "problem": f"Java 版本太舊（{java}），需要 JDK {MIN_JAVA} 以上。"}
    try:
        compiler = re.match(r"javac (\d+)", _version_line([recorder._javac(env), "-version"]))
    except FileNotFoundError:
        compiler = None
    if compiler is None or int(compiler.group(1)) < MIN_JAVA:
        return {"ok": False, "version": java,
                "problem": f"有 Java，但沒有 JDK {MIN_JAVA} 以上的編譯器（javac）。只裝 JRE 不夠，請安裝 JDK。"}
    return {"ok": True, "version": java, "problem": None}


class ForgeSetup:
    def __init__(self, root: Path, env: ForgeEnv, db: CardDB) -> None:
        self.root, self.env, self.db = root, env, db
        self.lock = threading.Lock()
        self.status = "idle"  # idle／running／error／done
        self.percent: int | None = None  # 下載進度；不在下載時是 None
        self.lines: list[str] = []
        self.error: str | None = None

    def view(self) -> dict:
        inst = forgeupdate.installed(self.env.forge_dir)
        with self.lock:
            job = {"status": self.status, "percent": self.percent, "lines": list(self.lines), "error": self.error}
        return {"installed": inst is not None, "version": inst.version if inst else None,
                "folder": str(self.root), "job": job}

    def log(self, line: str) -> None:
        with self.lock:
            m = _PERCENT.match(line)
            self.percent = int(m.group(1)) if m else None
            if not m:
                self.lines = [*self.lines, line][-MAX_LINES:]

    def start(self) -> None:
        with self.lock:
            if self.status == "running":
                raise HTTPException(409, "已經在安裝了")
            if forgeupdate.installed(self.env.forge_dir) is not None:
                raise HTTPException(409, "Forge 已經裝好了；要升級請用 deckanvil forge-update")
            java = java_status(self.env)
            if not java["ok"]:
                raise HTTPException(409, java["problem"])
            self.status, self.percent, self.lines, self.error = "running", None, [], None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        error = None
        try:
            forgeupdate.update(self.env, cache_dir=self.root / "data" / "cache", deck_dir=self.root / "decks",
                               report_dir=self.root / "data" / "forge-check", db=self.db, log=self.log)
        except Exception as e:  # noqa: BLE001 — 在背景執行緒裡，任何錯誤都要讓網頁看得到
            error = str(e) or type(e).__name__
        with self.lock:
            self.status, self.percent, self.error = "error" if error else "done", None, error


def register(app: FastAPI, *, root: Path, env: ForgeEnv, db: CardDB) -> None:
    setup = ForgeSetup(root, env, db)

    @app.get("/api/forge/setup")
    def forge_setup() -> dict:
        view = setup.view()
        # 裝好了、正在裝的時候不用查 Java（每次要開兩個行程）
        skip = view["installed"] or view["job"]["status"] == "running"
        return {**view, "java": None if skip else java_status(env)}

    @app.post("/api/forge/install")
    def forge_install(body: InstallRequest) -> dict:
        setup.start()
        return setup.view()
