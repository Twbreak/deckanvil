"""LLM 名額：每台 LLM 伺服器同時最多幾局用到它（見 docs/agent-pilot.md 的「同時跑幾局」）。

一局在任何時刻最多只有一個請求在等 LLM（Forge 等回答才繼續，雙方輪流），所以同時 N 局就是對那台伺服器
最多 N 個同時請求；雙方用同一台伺服器也只算一個名額。viewer 裡對打和店家賽共用同一個 LlmSlots，
上限每次拿名額時才讀（settings.server_parallel），改設定對下一個工作就生效；調低時已經在跑的不受影響。

命令列的 rollout／eval 不經過 viewer，不算在這裡。
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable


class LlmSlots:
    def __init__(self, limit: Callable[[str], int]):
        """limit：伺服器 key → 同時幾局（設定頁的「同時跑幾局」）。"""
        self._limit = limit
        self._used: dict[str, dict[str, int]] = {}  # 伺服器 key → {誰在用: 幾個}
        self._cond = threading.Condition()
        self._version = 0  # 每次還名額就加一，給 wait_release 用

    def limit(self, key: str) -> int:
        try:
            return max(1, int(self._limit(key)))
        except Exception:  # noqa: BLE001 — 設定檔讀不到時當作 1，跟沒設定一樣
            return 1

    def used(self, key: str) -> int:
        with self._cond:
            return sum(self._used.get(key, {}).values())

    def free(self, key: str) -> int:
        return max(0, self.limit(key) - self.used(key))

    def acquire(self, keys: Iterable[str], want: int, holder: str) -> int:
        """每個 key 各拿 n 個名額，n = min(want, 每個 key 的空名額)，不等待；拿不到回傳 0。"""
        keys = sorted(set(keys))
        if not keys or want <= 0:
            return 0
        limits = {k: self.limit(k) for k in keys}  # 先讀設定，不在鎖裡讀檔
        with self._cond:
            n = min([want] + [limits[k] - sum(self._used.get(k, {}).values()) for k in keys])
            if n <= 0:
                return 0
            for k in keys:
                held = self._used.setdefault(k, {})
                held[holder] = held.get(holder, 0) + n
            return n

    def release(self, keys: Iterable[str], n: int, holder: str) -> None:
        if n <= 0:
            return
        with self._cond:
            for k in set(keys):
                held = self._used.get(k, {})
                left = held.get(holder, 0) - n
                if left > 0:
                    held[holder] = left
                else:
                    held.pop(holder, None)
                if not held:
                    self._used.pop(k, None)
            self._version += 1
            self._cond.notify_all()

    def wait_release(self, timeout: float) -> bool:
        """等到有人還名額或逾時；有人還了回傳 True。店家賽等名額時用，不必一直輪詢。"""
        with self._cond:
            start = self._version
            self._cond.wait_for(lambda: self._version != start, timeout)
            return self._version != start

    def holders(self, key: str) -> dict[str, int]:
        with self._cond:
            return dict(self._used.get(key, {}))

    def usage(self) -> dict[str, dict]:
        """每台有人在用的伺服器：上限、用了幾個、誰在用。"""
        with self._cond:
            keys = list(self._used)
        return {k: {"limit": self.limit(k), "used": self.used(k), "holders": self.holders(k)} for k in keys}

    def busy_text(self, key: str) -> str:
        """「店家賽用了 2 個、對打用了 1 個」，名額不夠時寫進訊息。"""
        held = self.holders(key)
        return "、".join(f"{who}用了 {n} 個" for who, n in held.items()) or "沒有人在用"

    def release_and_unload(self, keys: Iterable[str], n: int, holder: str, profiles: Iterable[dict]) -> None:
        """還名額；用到的 Ollama 已經沒有人在用時才卸載模型（駕駛用 make_backend(unload=False) 建的）。"""
        from .backends import unload_ollama
        from .settings import server_key

        self.release(keys, n, holder)
        done: set[tuple[str, str]] = set()
        for p in profiles:
            if p["backend"] == "ollama" and self.used(server_key(p)) == 0 and (p["ollama_host"], p["model"]) not in done:
                done.add((p["ollama_host"], p["model"]))
                unload_ollama(p["ollama_host"], p["model"])
