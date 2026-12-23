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
# 每個 Forge 估多少記憶體。-Xmx 只是上限：錄製器的 Forge 實測峰值約 0.5 GB（2026-12，Forge 2.0.16、構築賽制、
# 連打 50 局，1～10 個同時跑都一樣），抓兩倍。照 -Xmx 的 3 GB 算，16 GB 的電腦只會建議 2 個。
FORGE_TYPICAL_BYTES = 1 * GiB


def parse_size(text: str) -> int | None:
    """Java 的 -Xmx 寫法（3g、3072m、512k、純數字）→ 位元組數。"""
    m = re.fullmatch(r"\s*(\d+)\s*([kKmMgGtT]?)\s*", text or "")
    if not m:
        return None
    return int(m.group(1)) * {"": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30, "t": 1 << 40}[m.group(2).lower()]


def cpu_count() -> int:
    count = getattr(os, "process_cpu_count", os.cpu_count)()  # 3.13 起有 process_cpu_count，會算進 CPU 親和性
    return count or 1


def performance_cores() -> int | None:
    """Apple 晶片的效能核心數量；其他電腦或讀不到是 None。"""
    if sys.platform != "darwin":
        return None
    try:
        import ctypes
        import ctypes.util

        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        n = ctypes.c_int(0)
        size = ctypes.c_size_t(ctypes.sizeof(n))
        if libc.sysctlbyname(b"hw.perflevel0.physicalcpu", ctypes.byref(n), ctypes.byref(size), None, 0) != 0:
            return None  # Intel 的 Mac 沒有這一項
        return n.value if n.value > 0 else None
    except (OSError, AttributeError, TypeError):
        return None


def physical_cores() -> int | None:
    """實體核心的數量（不算超執行緒）；讀不到是 None。"""
    try:
        if sys.platform == "win32":
            return _windows_cores()
        if sys.platform == "darwin":
            import ctypes
            import ctypes.util

            libc = ctypes.CDLL(ctypes.util.find_library("c"))
            n = ctypes.c_int(0)
            size = ctypes.c_size_t(ctypes.sizeof(n))
            if libc.sysctlbyname(b"hw.physicalcpu", ctypes.byref(n), ctypes.byref(size), None, 0) != 0:
                return None
            return n.value if n.value > 0 else None
        with open("/proc/cpuinfo", encoding="ascii", errors="replace") as f:  # Linux
            return count_cpuinfo_cores(f.read())
    except (OSError, AttributeError, TypeError, ValueError):
        return None


def count_cpuinfo_cores(text: str) -> int | None:
    """/proc/cpuinfo 裡不同的（physical id, core id）有幾組；沒有這兩欄（例如 ARM）是 None。"""
    cores = set()
    for block in text.split("\n\n"):
        fields = dict((k.strip(), v.strip()) for k, _, v in (line.partition(":") for line in block.splitlines()))
        if "core id" in fields:
            cores.add((fields.get("physical id", "0"), fields["core id"]))
    return len(cores) or None


def _windows_cores() -> int | None:
    import ctypes

    relation_core = 0  # RelationProcessorCore：每個實體核心一筆
    size = ctypes.c_ulong(0)
    info = ctypes.windll.kernel32.GetLogicalProcessorInformationEx
    info(relation_core, None, ctypes.byref(size))  # 第一次只問要多大
    if not size.value:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if not info(relation_core, buf, ctypes.byref(size)):
        return None
    count, offset = 0, 0
    while offset + 8 <= size.value:  # 每筆開頭是 Relationship、Size 兩個 DWORD，長度不固定
        record = int.from_bytes(buf.raw[offset + 4:offset + 8], "little")
        if record <= 0:
            break
        count += 1
        offset += record
    return count or None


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


def cpu_cap(cpus: int, physical: int | None = None, perf_cores: int | None = None) -> tuple[int, str]:
    """只看 CPU，最多同時開幾個 Forge 和理由。

    一個 Forge 用一個多核心（對局那條執行緒加上 Java 的背景執行緒）。實測（2026-12，Forge 2.0.16）：
    - Ryzen 5 5600X（6 核 12 緒）：同時 4 個是 1 個的 2.5 倍，5 個 2.7 倍，6 個 2.6 倍，8 個以後變慢；
      6 個時 CPU 用到 86%，4 個是 60%。所以抓實體核心的三分之二，電腦也還能做別的事。
    - M4（4 個效能核心、6 個節能核心）：4 個之後每秒打完的局數不再增加。Apple 晶片（perf_cores 是效能核心的
      數量）照原本的算法：邏輯處理器的一半，而且不超過效能核心的數量。
    讀不到實體核心數量時，用邏輯處理器的一半。Intel 大小核混合的 CPU 沒有量過，也照實體核心的三分之二。
    cpus 是這個程式能用的邏輯處理器（算進 CPU 親和性）；比實體核心還少時（容器、被限制只能用幾個核心），
    實體核心的數量是整台電腦的、不能用，也照邏輯處理器的一半。
    """
    if perf_cores:
        n = max(1, cpus // 2)
        if perf_cores < n:
            return perf_cores, (f"{cpus} 個邏輯處理器，其中 {perf_cores} 個效能核心；實測超過效能核心的數量不會更快"
                                f" → 最多 {perf_cores} 個")
        return n, f"{cpus} 個邏輯處理器，留一半給系統 → 最多 {n} 個"
    if physical and physical <= cpus:
        n = max(1, physical * 2 // 3)
        return n, (f"{physical} 個實體核心（{cpus} 個邏輯處理器）；實測開到實體核心的三分之二左右就不再變快"
                   f" → 最多 {n} 個")
    n = max(1, cpus // 2)
    return n, f"{cpus} 個邏輯處理器，留一半給系統 → 最多 {n} 個"


def recommend(cpus: int, total: int | None, available: int | None, xmx: int | None,
              perf_cores: int | None = None, physical: int | None = None) -> tuple[int, list[str]]:
    """建議的平行數量和理由（給網頁顯示）：CPU（見 cpu_cap）和記憶體（見 memory_cap）取比較小的。"""
    by_cpu, why_cpu = cpu_cap(cpus, physical, perf_cores)
    reasons = [why_cpu]
    by_mem, why = memory_cap(total, available, xmx)
    reasons.append(why if by_mem is not None else "讀不到記憶體大小，只依 CPU 判斷")
    by_mem = MAX_PARALLEL if by_mem is None else by_mem
    best = max(1, min(by_cpu, by_mem, MAX_PARALLEL))
    if best == MAX_PARALLEL and min(by_cpu, by_mem) > MAX_PARALLEL:
        reasons.append(f"上限 {MAX_PARALLEL} 個")
    return best, reasons


def memory_cap(total: int | None, available: int | None, xmx: int | None) -> tuple[int | None, str]:
    """只看記憶體，最多能同時開幾個 Forge（讀不到記憶體時是 None）和理由。

    每個 Forge 估 1 GB（FORGE_TYPICAL_BYTES；-Xmx 設得比這個小就照 -Xmx）；可用記憶體扣掉保留給系統的 2 GB 再除。
    讀不到可用量時，用總量的一半。
    LLM 對局的 Forge 大多在等回答、CPU 用不多，算 LLM 同時跑幾局時只看這一項（見 pilot.capacity）。"""
    capped = xmx is not None and xmx < FORGE_TYPICAL_BYTES
    per = xmx if capped else FORGE_TYPICAL_BYTES
    free = available if available is not None else (total // 2 if total else None)
    if free is None:
        return None, "讀不到記憶體大小"
    n = max(1, (free - RESERVE_BYTES) // per)
    what = "可用記憶體" if available is not None else "記憶體總量的一半"
    each = f"每個 Forge 最多用 {per / GiB:g} GB" if capped else f"每個 Forge 估 {per / GiB:g} GB（實測約 0.5 GB）"
    return n, f"{what} {free / GiB:.1f} GB，保留 2 GB、{each} → 最多 {n} 個"


def forge_memory_cap(xmx_setting: str) -> tuple[int | None, str]:
    total, available = memory()
    return memory_cap(total, available, parse_size(xmx_setting))


def resources(xmx_setting: str) -> dict:
    cpus = cpu_count()
    total, available = memory()
    xmx = parse_size(xmx_setting)
    perf = performance_cores()
    physical = physical_cores()
    best, reasons = recommend(cpus, total, available, xmx, perf, physical)
    return {"cpus": cpus, "physical_cores": physical, "performance_cores": perf, "memory_total": total, "memory_available": available, "forge_xmx": xmx,
            "recommended": best, "reasons": reasons, "max": MAX_PARALLEL}
