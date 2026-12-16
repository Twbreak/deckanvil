"""資料放哪裡：牌組、對局結果、快取、Forge 都放在同一個資料夾（下面叫「資料夾」）。

- 在 DeckAnvil 的專案資料夾裡執行（有 decks/、forge-user/ 或 data/cache/）：就用那裡，跟以前一樣。
- 其他地方（用 uv tool install 安裝的人）：用 ~/DeckAnvil，不管在哪個資料夾執行都是同一份。
- 自己指定：deckanvil --home 資料夾 …，或環境變數 DECKANVIL_HOME。

程式裡的路徑都是相對於目前資料夾，所以換資料夾就是 chdir；使用者打的路徑要先換成絕對路徑（anchor_paths）。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

from .fileio import write_atomic

ENV_VAR = "DECKANVIL_HOME"
DEFAULT_HOME = Path.home() / "DeckAnvil"
EXAMPLES = Path(__file__).parent / "examples"  # 範例牌組，跟 repo 的 decks/example-* 一樣（tests/test_home.py 會比對）
MARKERS = ("decks", "forge-user", "data/cache")
FORGE_LOCATION = Path("data/forge-location.json")  # 在網頁上選的 Forge 安裝位置；沒有這個檔就是 forge/
OUTPUT_ARGS = ("output", "out", "json")  # 輸出檔：還不存在，一律放在使用者執行指令的地方


def is_project(folder: Path) -> bool:
    return any((folder / m).is_dir() for m in MARKERS)


def find_home(explicit: Path | None, cwd: Path) -> Path:
    """要用哪個資料夾（絕對路徑）。"""
    chosen = explicit or (Path(os.environ[ENV_VAR]) if os.environ.get(ENV_VAR) else None)
    if chosen is not None:
        return (cwd / chosen.expanduser()).resolve()
    return cwd if is_project(cwd) else DEFAULT_HOME


def anchor_paths(args: argparse.Namespace, cwd: Path, defaults: dict[str, Path]) -> None:
    """換資料夾之前，把使用者打的相對路徑改成絕對路徑。

    輸入的檔案在目前資料夾找得到才改；找不到就留著，換過去之後再找，所以在哪裡都能打 decks/xxx.txt。
    跟預設值一樣的（forge、forge-user…）不改，要用新資料夾裡的。"""
    def fix(key: str, p: Path) -> Path:
        if p == defaults.get(key):
            return p
        p = p.expanduser()
        return cwd / p if key in OUTPUT_ARGS or (cwd / p).exists() else p

    for key, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, key, fix(key, value))
        elif isinstance(value, list) and value and all(isinstance(v, Path) for v in value):
            setattr(args, key, [fix(key, v) for v in value])


def saved_forge_dir(home: Path) -> Path | None:
    """使用者在網頁上選的 Forge 安裝位置；沒選過是 None。"""
    try:
        return Path(json.loads((home / FORGE_LOCATION).read_text(encoding="utf-8"))["forge_dir"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_forge_dir(home: Path, forge_dir: Path) -> None:
    path = home / FORGE_LOCATION
    if forge_dir == (home / "forge").absolute():  # 預設位置不用記：記了絕對路徑，整個資料夾搬家後反而找不到
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps({"forge_dir": str(forge_dir)}, ensure_ascii=False).encode("utf-8"))


def prepare(home: Path) -> None:
    """建立資料夾。還沒有 decks/ 時放兩副範例牌組；之後使用者刪掉範例，不會又跑出來。"""
    decks = home / "decks"
    if decks.exists():
        return
    decks.mkdir(parents=True)
    for f in sorted(EXAMPLES.glob("*.txt")):
        shutil.copyfile(f, decks / f.name)
