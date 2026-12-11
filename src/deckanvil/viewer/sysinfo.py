"""讀這台電腦的 CPU 和記憶體，算出大量對局時建議同時開幾個 Forge。

只在使用者於「設定 → 對打」按下偵測、並同意之後才讀；結果不存檔，也不會送到網路上。
讀的是執行 viewer 的這台電腦（Forge 也在這裡跑），不是瀏覽器那台。
"""

from __future__ import annotations

import os
import re
import sys

MAX_PARALLEL = 8  # 設定頁最多讓人選幾個
RESERVE_BYTES = 2 << 30  # 留給系統、瀏覽器和 viewer 自己的記憶體
GiB = 1 << 30


def parse_size(text: str) -> int | None:
    """Java 的 -Xmx 寫法（3g、3072m、512k、純數字）→ 位元組數。"""
    m = re.fullmatch(r"\s*(\d+)\s*([kKmMgGtT]?)\s*", text or "")
    if not m:
        return None
    return int(m.group(1)) * {"": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30, "t": 1 << 40}[m.group(2).lower()]


def cpu_count() -> int:
    count = getattr(os, "process_cpu_count", os.cpu_count)()  # 3.13 起有 process_cpu_count，會算進 CPU 親和性
    return count or 1


def memory() -> tuple[int | None, int | None]:
    """(實體記憶體總量, 目前可用量)，位元組；讀不到的是 None。"""
    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = MemoryStatus()
        st.dwLength = ctypes.sizeof(st)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return st.ullTotalPhys, st.ullAvailPhys
        return None, None
    try:  # Linux
        info = {}
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                key, _, rest = line.partition(":")
                info[key] = int(rest.split()[0]) * 1024
        return info.get("MemTotal"), info.get("MemAvailable")
    except (OSError, ValueError, IndexError):
        pass
    try:  # macOS 等：只知道總量
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"), None
    except (AttributeError, ValueError, OSError):
        return None, None


def recommend(cpus: int, total: int | None, available: int | None, xmx: int | None) -> tuple[int, list[str]]:
    """建議的平行數量和理由（給網頁顯示）。

    - CPU：Forge AI 一局主要吃一個核心，Java 還有垃圾回收等背景執行緒，邏輯處理器數量的一半就好，
      電腦也還能做別的事。
    - 記憶體：每個 Forge 最多用到 -Xmx 設定的量；可用記憶體扣掉保留給系統的 2 GB 再除。
      讀不到可用量時，用總量的一半當作可用量。
    """
    reasons = []
    by_cpu = max(1, cpus // 2)
    reasons.append(f"{cpus} 個邏輯處理器，留一半給系統 → 最多 {by_cpu} 個")
    by_mem, why = memory_cap(total, available, xmx)
    reasons.append(why if by_mem is not None else "讀不到記憶體大小，只依 CPU 判斷")
    by_mem = MAX_PARALLEL if by_mem is None else by_mem
    best = max(1, min(by_cpu, by_mem, MAX_PARALLEL))
    if best == MAX_PARALLEL and min(by_cpu, by_mem) > MAX_PARALLEL:
        reasons.append(f"上限 {MAX_PARALLEL} 個")
    return best, reasons


def memory_cap(total: int | None, available: int | None, xmx: int | None) -> tuple[int | None, str]:
    """只看記憶體，最多能同時開幾個 Forge（讀不到記憶體時是 None）和理由。

    每個 Forge 最多用到 -Xmx 設定的量；可用記憶體扣掉保留給系統的 2 GB 再除。讀不到可用量時，用總量的一半。
    LLM 對局的 Forge 大多在等回答、CPU 用不多，算 LLM 同時跑幾局時只看這一項（見 pilot.capacity）。"""
    per = xmx or 3 * GiB
    free = available if available is not None else (total // 2 if total else None)
    if free is None:
        return None, "讀不到記憶體大小"
    n = max(1, (free - RESERVE_BYTES) // per)
    what = "可用記憶體" if available is not None else "記憶體總量的一半"
    return n, f"{what} {free / GiB:.1f} GB，保留 2 GB、每個 Forge 最多用 {per / GiB:g} GB → 最多 {n} 個"


def forge_memory_cap(xmx_setting: str) -> tuple[int | None, str]:
    total, available = memory()
    return memory_cap(total, available, parse_size(xmx_setting))


def resources(xmx_setting: str) -> dict:
    cpus = cpu_count()
    total, available = memory()
    xmx = parse_size(xmx_setting)
    best, reasons = recommend(cpus, total, available, xmx)
    return {"cpus": cpus, "memory_total": total, "memory_available": available, "forge_xmx": xmx,
            "recommended": best, "reasons": reasons, "max": MAX_PARALLEL}
