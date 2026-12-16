"""每一批結果的執行環境：哪一版 DeckAnvil（git commit）、哪一版 Forge、作業系統和 Python。

寫進 run.json、tournament.json 和 forge-sim 的 summary.json 的 "environment" 欄位，之後看到一批結果，
就知道它是哪一版程式打出來的，能不能跟另一批比、能不能重現。
"""

from __future__ import annotations

import functools
import platform
import subprocess
from importlib import metadata
from pathlib import Path

from .programs import command
from .forge import ForgeEnv, forge_fingerprint

REPO = Path(__file__).resolve().parents[2]
# 錄製器的測試會把 subprocess.Popen 換成假的 Forge 行程；查 git 一律用載入時的這一個
_POPEN = subprocess.Popen


def _git(*args: str) -> str | None:
    """執行 git，拿不到就是 None：只是紀錄，不能讓對打因此失敗。"""
    try:
        proc = _POPEN(command(["git", "-C", str(REPO), *args]), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                      text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return None
    return out.strip() if proc.returncode == 0 else None


@functools.lru_cache(maxsize=1)
def deckanvil_info() -> dict:
    """DeckAnvil 的版本、git commit、有沒有還沒提交的修改（dirty）。不是從 git 資料夾執行時 commit 是 None。

    同一個行程只查一次：店家賽每一場都會寫 run.json。"""
    try:
        version = metadata.version("deckanvil")
    except metadata.PackageNotFoundError:
        version = None
    commit = _git("rev-parse", "HEAD") if (REPO / ".git").exists() else None
    dirty = None
    if commit:
        status = _git("status", "--porcelain", "--untracked-files=no")
        dirty = None if status is None else bool(status)
    return {"version": version, "commit": commit, "dirty": dirty}


def forge_info(env: ForgeEnv) -> dict:
    """Forge 的版本、通道（正式版／每日快照）、jar 檔名，和區分同名快照用的指紋（forge.forge_fingerprint）。"""
    from .forgeupdate import installed  # forgeupdate 會間接 import 錄製器，放這裡避免循環 import

    try:
        jar = env.jar.name
    except FileNotFoundError:
        return {"version": None, "channel": None, "jar": None, "fingerprint": None}
    inst = installed(env.forge_dir)
    return {"version": inst.version if inst else None, "channel": inst.channel if inst else None, "jar": jar,
            "fingerprint": forge_fingerprint(env)}


def environment(env: ForgeEnv) -> dict:
    return {
        "deckanvil": deckanvil_info(),
        "forge": forge_info(env),
        "python": platform.python_version(),
        "os": platform.platform(terse=True),
    }
