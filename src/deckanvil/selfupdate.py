"""DeckAnvil 自己的更新：查 GitHub 上最新的 Release；DeckAnvil.exe 可以直接換成新版再重新啟動。

換檔的順序：下載 → 核對 SHA-256 → 放到 exe 旁邊試跑 → 執行中的 exe 改名成 <名稱>.old.exe → 新版改成原本的名稱。
Windows 上執行中的 exe 不能覆蓋，但可以改名。任何一步失敗，原本的 exe 都還在。舊檔在新版啟動後刪掉。

用 uv 或 git 安裝的不自動換：執行中的 Python 環境在 Windows 上換不掉，只告訴使用者要執行什麼指令。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .environment import REPO as SOURCE, deckanvil_info
from .forgeupdate import HEADERS, Opener, Release, _expected_sha256, download
from .programs import command

REPO = "Twbreak/deckanvil"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
ASSET = "DeckAnvil.exe"
COMMANDS = {"uv": "uv tool upgrade deckanvil", "source": "git pull"}


def current_version() -> str:
    return deckanvil_info()["version"] or "0"


def install_kind() -> str:
    """怎麼裝的：exe（可以自動更新）、uv（uv tool install）、source（git 資料夾）、other。"""
    if getattr(sys, "frozen", False):
        return "exe" if os.name == "nt" else "other"
    if (Path(sys.prefix) / "uv-receipt.toml").exists():
        return "uv"
    return "source" if (SOURCE / ".git").exists() else "other"


def parse_version(text: str) -> tuple[int, ...]:
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", text.strip())
    if not m:
        raise RuntimeError(f"看不懂的版本號：{text}")
    return tuple(int(x) for x in m.group(1).split("."))


def is_newer(latest: str, current: str) -> bool:
    return parse_version(latest) > parse_version(current)


def fetch_latest(opener: Opener = urllib.request.urlopen) -> Release:
    try:
        with opener(urllib.request.Request(LATEST, headers=HEADERS), timeout=30) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise RuntimeError("GitHub 上找不到公開的 DeckAnvil 版本。專案還沒公開時查不到更新") from None
        raise RuntimeError(f"查不到 DeckAnvil 的版本（GitHub 回應 {e.code}），請晚一點再試") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RuntimeError(f"連不上 GitHub，查不到 DeckAnvil 的版本：{e}") from None
    tag = data.get("tag_name") or ""
    parse_version(tag)
    a = next((a for a in data.get("assets", []) if a.get("name") == ASSET), {})
    return Release(channel="release", tag=tag, asset=ASSET, url=a.get("browser_download_url") or "",
                   size=int(a.get("size") or 0), published=data.get("published_at") or "", digest=a.get("digest"))


def child_env() -> dict[str, str]:
    """從打包好的 exe 開另一個 exe：要它自己解壓縮，不沿用這個行程的暫存資料夾（結束時會刪掉）。"""
    return {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def old_path(exe: Path) -> Path:
    return exe.with_name(f"{exe.stem}.old.exe")


def probe(exe: Path) -> None:
    """新版能不能在這台電腦上跑起來；不能就不換。"""
    try:
        ok = subprocess.run(command([str(exe), "--help"]), env=child_env(), stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=120).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if not ok:
        raise RuntimeError("下載的新版在這台電腦上跑不起來（可能被防毒軟體擋下），沒有更新")


def prepare(release: Release, exe: Path, cache_dir: Path, *, opener: Opener = urllib.request.urlopen,
            progress=None, log=print) -> Path:
    """下載、核對、試跑新版，放在 exe 旁邊等著換；回傳那個檔案。失敗丟 RuntimeError，原本的 exe 不動。"""
    if not release.url.startswith(DOWNLOADS) or not _expected_sha256(release):
        raise RuntimeError("這個版本沒有可以核對的 DeckAnvil.exe，請到 GitHub 手動下載")
    log("下載中…")
    archive = download(release, cache_dir, opener=opener, progress=progress)
    fresh = exe.with_name(f"{exe.stem}.new.exe")
    try:
        shutil.copyfile(archive, fresh)
        log("確認新版能啟動…")
        probe(fresh)
    except BaseException as e:
        discard(fresh)
        if isinstance(e, OSError):
            raise RuntimeError(f"不能寫入 {exe.parent}：{e.strerror or e}。請把 DeckAnvil.exe 移到可以寫入的資料夾") from None
        raise
    archive.unlink(missing_ok=True)
    return fresh


def discard(fresh: Path) -> None:
    try:
        fresh.unlink(missing_ok=True)
    except OSError:
        pass  # 防毒還在掃描：留著沒關係，下次更新會蓋掉


def swap(fresh: Path, exe: Path) -> None:
    """換成新版。換完要馬上重新啟動：執行中的 exe 之後才載入的模組會從這個路徑讀，讀到新版的檔案就會壞掉。"""
    old = old_path(exe)
    try:
        old.unlink(missing_ok=True)
        os.replace(exe, old)
        try:
            os.replace(fresh, exe)
        except OSError:
            os.replace(old, exe)
            raise
    except OSError as e:
        discard(fresh)
        raise RuntimeError(f"沒辦法換掉 {exe}：{e.strerror or e}") from None


def clean_old(exe: Path, tries: int = 60) -> None:
    """更新後第一次啟動：刪掉舊的 exe。舊的行程可能還沒完全結束，多試幾次。"""
    for _ in range(tries):
        try:
            old_path(exe).unlink(missing_ok=True)
            return
        except OSError:
            time.sleep(1)


def relaunch(args: list[str], hidden: bool = False, env: dict[str, str] | None = None) -> None:
    """開新版，用自己的終端機：這個行程的等一下會關掉。hidden：終端機不要出現（新版開的 Java 也共用那一個）。"""
    flag = "CREATE_NO_WINDOW" if hidden else "CREATE_NEW_CONSOLE"
    subprocess.Popen(command([sys.executable, *args]), env={**child_env(), **(env or {})},
                     creationflags=getattr(subprocess, flag, 0))
