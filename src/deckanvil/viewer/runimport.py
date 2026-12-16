"""匯入別人匯出的結果 zip：解開放進 results/，回放頁就看得到。

zip 是別人給的，裡面什麼都可能有，所以：
- 只解開看起來像結果的資料夾（有 games/game-XXX.json.gz 或 logs/*.log），其他檔案不碰
- 每個檔名都檢查：不能跑出結果資料夾、不能是 Windows 的裝置名稱（CON、NUL…）或含不合法字元
- 檔案數和解開後的總大小有上限（擋 zip 炸彈）；zipfile 最多只會讀出標頭寫的大小，先加總標頭就夠
- 先解到 results/ 裡的暫存資料夾，整批解完才改名成正式的結果資料夾，解到一半失敗不會留下殘缺的結果
- 已經有同名的結果就跳過，不覆蓋（多半是同一份匯入了兩次）
"""

from __future__ import annotations

import ntpath
import os
import re
import shutil
import time
import uuid
import zipfile
import zlib
from pathlib import Path, PurePosixPath

from .runs import valid_run_id

MAX_FILES = 50_000
MAX_UNPACKED = 4 << 30  # 解開後最多 4 GiB；一局回放 10–30 KB，forge-sim 上千局的 log 也才幾十 MB
_GAME_FILE = re.compile(r"^game-\d+\.json\.gz$", re.I)
_JUNK = {".ds_store", "thumbs.db", "desktop.ini"}  # 別的系統壓縮時順手放進去的檔案


class ImportProblem(ValueError):
    """整個 zip 都不能匯入（不是 zip、太大、裡面沒有結果）。訊息直接顯示在網頁上。"""


def _bad_part(part: str) -> bool:
    """路徑的一段不能用：空的、. 或 ..、Windows 不允許的字元或結尾、裝置名稱（NUL、COM1、CON.txt…）。
    在 Windows 上寫進 NUL 這種名稱會開到裝置而不是檔案，所以不管在哪個系統都擋。
    冒號和反斜線要另外擋：isreserved 把「C:x」開頭的「C:」當成磁碟代號，不算不合法字元，
    但接在結果資料夾後面會跳到 C 槽，寫到 results/ 外面。"""
    return (part in ("", ".", "..") or ":" in part or "\\" in part or ntpath.isreserved(part)
            or len(part) > 200)


def _run_root(parts: tuple[str, ...]) -> tuple[str, ...] | None:
    """這個檔案能證明哪個資料夾是結果：.../games/game-000.json.gz 或 .../logs/xxx.log 的上上層。"""
    if len(parts) < 2:
        return None
    sub, name = parts[-2].lower(), parts[-1]
    if sub == "games" and _GAME_FILE.match(name) or sub == "logs" and name.lower().endswith(".log"):
        return parts[:-2]
    return None


def fallback_run_id(filename: str) -> str:
    """zip 直接就是一個結果的內容（沒有外層資料夾）時，用 zip 的檔名當結果名稱。
    瀏覽器重複下載會加「 (1)」，去掉；其他不能用在結果名稱的字元換成 -。"""
    stem = re.sub(r"\.zip$", "", PurePosixPath(filename.replace("\\", "/")).name, flags=re.I)
    stem = re.sub(r"\s*\(\d+\)$", "", stem)
    stem = re.sub(r"[^A-Za-z0-9_.$-]+", "-", stem).strip("-.")
    return stem or f"imported-{time.strftime('%Y%m%d-%H%M%S')}"


def _mtime(info: zipfile.ZipInfo) -> float | None:
    try:
        return time.mktime((*info.date_time, 0, 0, -1))
    except (OverflowError, ValueError):
        return None


def import_zip(zip_path: Path, results: Path, filename: str = "") -> dict:
    """把 zip 裡的結果資料夾解開放進 results/。

    回傳 {"imported": [結果 id], "skipped": [{"id", "reason"}], "ignored": 沒有用到的檔案數}。
    整個 zip 都不能用時丟 ImportProblem。"""
    try:
        z = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise ImportProblem("這不是 zip 檔，或檔案已經損壞") from None
    with z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise ImportProblem(f"zip 裡的檔案太多（{len(infos)} 個，上限 {MAX_FILES} 個）")
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise ImportProblem(f"zip 解開後超過 {MAX_UNPACKED >> 30} GB，不像是對局結果")
        entries: list[tuple[zipfile.ZipInfo, tuple[str, ...]]] = []
        for info in infos:
            parts = tuple(info.filename.split("/"))
            if parts[0] == "__MACOSX" or parts[-1].lower() in _JUNK:
                continue
            entries.append((info, parts))
        roots = {r for _, parts in entries if (r := _run_root(parts)) is not None}
        # 結果資料夾裡面又有像結果的子資料夾（理論上不會）：算在外層那個裡
        roots = {r for r in roots if not any(len(o) < len(r) and r[:len(o)] == o for o in roots)}
        if not roots:
            raise ImportProblem("zip 裡沒有 DeckAnvil 的對局結果（要有 games/ 或 logs/ 資料夾）")

        groups: dict[tuple[str, ...], list[tuple[zipfile.ZipInfo, tuple[str, ...]]]] = {r: [] for r in roots}
        ignored = 0
        for info, parts in entries:
            root = next((r for r in roots if len(parts) > len(r) and parts[:len(r)] == r), None)
            if root is None:
                ignored += 1
            else:
                groups[root].append((info, parts[len(root):]))

        imported: list[str] = []
        skipped: list[dict] = []
        results.mkdir(parents=True, exist_ok=True)
        for root in sorted(roots):
            run = root[-1] if root else fallback_run_id(filename)
            if any(_bad_part(p) for p in root):  # 例如 ../replay-x：雖然只會解到 results/replay-x，還是不收
                skipped.append({"id": "/".join(root), "reason": "資料夾路徑不能用"})
                continue
            reason = _check(run, groups[root], results)
            if reason is None:
                reason = _extract(z, run, groups[root], results)
            if reason is None:
                imported.append(run)
            else:
                skipped.append({"id": run, "reason": reason})
        return {"imported": imported, "skipped": skipped, "ignored": ignored}


def _check(run: str, files: list[tuple[zipfile.ZipInfo, tuple[str, ...]]], results: Path) -> str | None:
    if not valid_run_id(run) or _bad_part(run):
        return "資料夾名稱不能當結果名稱"
    if bad := next(("/".join(rel) for _, rel in files if any(_bad_part(p) for p in rel)), None):
        return f"裡面有不能用的檔名：{bad}"
    if (results / run).exists():
        return "已經有同名的結果，沒有覆蓋"
    return None


def _extract(z: zipfile.ZipFile, run: str, files: list[tuple[zipfile.ZipInfo, tuple[str, ...]]],
             results: Path) -> str | None:
    """解到暫存資料夾再改名，失敗時回傳原因（暫存資料夾刪掉）。"""
    # 暫存資料夾放在 results/ 裡才能直接改名（暫存目錄可能在別的磁碟）；它底下沒有 games/、logs/，結果列表不會列出來
    staging = results / f".import-{uuid.uuid4().hex[:12]}"
    target = staging / run
    try:
        for info, rel in files:
            dest = target.joinpath(*rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            if (t := _mtime(info)) is not None:  # 保留原本的時間：分析快取靠 log 和 analysis.json 的先後判斷要不要重算
                os.utime(dest, (t, t))
        if (results / run).exists():  # 解的時候別的分頁也匯入了同一份
            return "已經有同名的結果，沒有覆蓋"
        os.rename(target, results / run)
        return None
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as e:
        return f"zip 裡的檔案讀不出來（{e}）"
    except OSError as e:
        return f"寫入失敗：{e}"
    finally:
        shutil.rmtree(staging, ignore_errors=True)
