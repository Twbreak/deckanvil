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
from pydantic import BaseModel, Field

from .. import forgeupdate, home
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
    folder: str | None = Field(None, max_length=400)  # 裝在哪裡；沒給就用目前的位置


def check_folder(text: str) -> Path:
    """使用者填的安裝位置能不能用；不能用時丟 HTTPException(400)，說明要怎麼改。"""
    text = text.strip().strip('"').strip()  # Windows 的「複製路徑」會帶引號
    if text.startswith(("\\\\", "//")):
        raise HTTPException(400, "不能裝在網路資料夾，請選這台電腦上的位置")
    folder = Path(text).expanduser()
    if not text or not folder.is_absolute():
        raise HTTPException(400, "請填完整的路徑，例如 " + str(Path.home() / "Forge"))
    try:
        if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
            raise HTTPException(400, f"{folder} 已經有東西了，請選新的或空的資料夾，例如 {folder / 'Forge'}")
        if folder.parent == folder:
            raise HTTPException(400, f"不能直接裝在磁碟最上層，請改成 {folder / 'Forge'}")
        folder.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise HTTPException(400, f"不能用這個位置：{e.strerror or e}") from None
    return folder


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
                "forge_dir": str(self.env.forge_dir.absolute()), "job": job}

    def log(self, line: str) -> None:
        with self.lock:
            m = _PERCENT.match(line)
            self.percent = int(m.group(1)) if m else None
            if not m:
                self.lines = [*self.lines, line][-MAX_LINES:]

    def start(self, folder: str | None = None) -> None:
        with self.lock:
            if self.status == "running":
                raise HTTPException(409, "已經在安裝了")
            if forgeupdate.installed(self.env.forge_dir) is not None:
                raise HTTPException(409, "Forge 已經裝好了；要升級請用 deckanvil forge-update")
            java = java_status(self.env)
            if not java["ok"]:
                raise HTTPException(409, java["problem"])
            if folder is not None:
                self.env.forge_dir = check_folder(folder)  # 全部的功能共用這個 env，馬上生效
            self.status, self.percent, self.lines, self.error = "running", None, [], None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        error = None
        try:
            target = self.env.forge_dir
            if target.is_dir() and not any(target.iterdir()):
                target.rmdir()  # 使用者先建好的空資料夾：update 看到已經存在、裡面又沒有 Forge 會拒絕
            forgeupdate.update(self.env, cache_dir=self.root / "data" / "cache", deck_dir=self.root / "decks",
                               report_dir=self.root / "data" / "forge-check", db=self.db, log=self.log)
            home.save_forge_dir(self.root, target.absolute())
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
        setup.start(body.folder)
        return setup.view()
