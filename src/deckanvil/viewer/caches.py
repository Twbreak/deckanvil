"""設定頁的「快取」：算 data/cache 底下各種快取用了多少空間，並清掉可以重建的部分。

這裡的東西都能重新下載或重建，清掉不會遺失牌組、回放或設定：
- 卡圖（images/）：看到哪張牌才重新下載；*.missing 是「Scryfall 沒有這張圖」的紀錄，清掉就會重試。
- Forge 卡牌索引（forge_cards_<jar>-<指紋>.json）、對打錄製器編譯檔（forge-events/<雜湊>/）：
  依 Forge 版本（含每日快照，見 forge.forge_fingerprint）或原始碼各存一份，換版本後舊的會一直留著，所以只提供「清除舊版本」。
"""

from __future__ import annotations

import shutil
from pathlib import Path


def _bytes(path: Path) -> int:
    """檔案或資料夾的大小（讀不到的檔案略過）。"""
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def file_stats(path: Path) -> dict:
    return {"bytes": _bytes(path) if path.exists() else 0}


def image_stats(folder: Path) -> dict:
    """卡圖快取：images/<版本>/ 是英文版，images/<語言>/<版本>/ 是其他語言的印刷。"""
    out = {"files": 0, "normal": 0, "art_crop": 0, "printed": 0, "missing": 0, "bytes": 0}
    if not folder.is_dir():
        return out
    for p in folder.rglob("*"):
        try:
            if not p.is_file():
                continue
            out["bytes"] += p.stat().st_size
        except OSError:
            continue
        if p.suffix == ".missing":
            out["missing"] += 1
        elif p.suffix == ".jpg":
            parts = p.relative_to(folder).parts
            out["files"] += 1
            out["normal" if parts[-2] == "normal" else "art_crop"] += 1
            if len(parts) > 2:
                out["printed"] += 1
    return out


def clear_images(folder: Path, missing_only: bool = False) -> int:
    """清掉卡圖（missing_only：只清「找不到卡圖」的紀錄），回傳清掉幾個檔案。"""
    if not folder.is_dir():
        return 0
    if missing_only:
        targets = list(folder.rglob("*.missing"))
        for p in targets:
            p.unlink(missing_ok=True)
        return len(targets)
    count = sum(1 for p in folder.rglob("*") if p.is_file())
    for child in folder.iterdir():
        _remove(child)
    return count


def versioned_stats(items: list[Path], current: Path | None) -> dict:
    """依版本各存一份的快取：目前這一版以外的都算舊版本。"""
    sizes = {p: _bytes(p) for p in items}
    old = [p for p in items if p != current]
    return {
        "files": len(items),
        "bytes": sum(sizes.values()),
        "current": current.name if current in sizes else None,
        "old": len(old),
        "old_bytes": sum(sizes[p] for p in old),
    }


def remove_old(items: list[Path], current: Path | None) -> int:
    old = [p for p in items if p != current]
    for p in old:
        _remove(p)
    return len(old)


def forge_index_files(cache_dir: Path) -> list[Path]:
    return sorted(cache_dir.glob("forge_cards_*.json"))


def recorder_builds(cache_dir: Path) -> list[Path]:
    folder = cache_dir / "forge-events"
    return sorted(p for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []
