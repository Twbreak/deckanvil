"""人機對打：網頁 ⇄ 這裡 ⇄ Java 的 PlayGame（java/human-play）。

Java 那邊用 Forge 的真人控制器打一局，畫面上的東西（盤面、提示、問題）一行一個 JSON 送過來；
網頁用長輪詢拿。盤面每變一次就是一格（frame），依序留著：對手一口氣做好幾件事時，網頁才能一步一步播；
重新整理時只給最後一格，直接接回來。玩家的動作原樣轉給 Java。
只有玩家看得到的資訊會送過來（Java 的 StateBuilder 過濾），這裡不用再擋。訊息格式見 WebGui.java。

開局、錄回放、寫 run.json 都跟 AI 對打共用 recorder.record_games（human=PlaySession）。
"""

from __future__ import annotations

import json
import socket
import threading

ACTIONS = {"answer", "ok", "cancel", "undo", "card", "player", "stack", "concede", "block", "unblock"}
MAX_NOTES = 20
MAX_FRAMES = 400  # 留著幾格盤面；網頁落後更多時中間的就不播了（log 不會少）


class PlayError(Exception):
    """動作送不出去（Forge 還沒好，或這一局已經結束）。"""


class PlaySession:
    """一局人機對打。"""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._version = 0
        self._view: dict = {"hello": None, "texts": {}, "input": None, "ask": None, "result": None}
        self._states: dict[int, dict] = {}  # 第幾格 → 盤面
        self._log: list[dict] = []  # 整局的 [{kind, text}]
        self._log_ends: list[int] = []  # 每一格播完時 log 到第幾行
        self._notes: list[dict] = []
        self._note_seq = 0
        self._conn: socket.socket | None = None
        self._server: socket.socket | None = None
        self._closed = False

    # ---------------------------------------------------------------- Forge 那一邊

    def java_args(self, flag: str = "--link") -> list[str]:
        """開始聽連線（只聽本機），回傳要給 PlayGame 的參數。flag 是 --friend 時是第二位真人。"""
        self._server = socket.create_server(("127.0.0.1", 0))
        return [flag, f"127.0.0.1:{self._server.getsockname()[1]}"]

    def start(self) -> None:
        threading.Thread(target=self._read, daemon=True, name="play-link").start()

    def _read(self) -> None:
        try:
            conn, _ = self._server.accept()
        except OSError:
            return  # Forge 還沒連上就結束了
        with self._cond:
            if self._closed:
                conn.close()
                return
            self._conn = conn
        try:
            with conn.makefile("r", encoding="utf-8") as f:
                for line in f:
                    self._handle(json.loads(line))
        except (OSError, ValueError):
            pass  # Forge 行程結束；結果由 record_games 回報

    def _handle(self, m: dict) -> None:
        v, kind = self._view, m.get("type")
        with self._cond:
            if kind == "state":
                n = len(self._log_ends)
                state = m["state"] or self._states.get(n - 1)  # null：對手已經輸掉、離場，留著最後的盤面
                if state:
                    self._states[n] = state
                    self._states.pop(n - MAX_FRAMES, None)
                    self._log += m["log"]
                    self._log_ends.append(len(self._log))
                v["texts"] = {**v["texts"], **m["card_texts"]}
            elif kind in ("input", "ask", "hello"):
                v[kind] = m
            elif kind == "ask_done":
                if v["ask"] and v["ask"]["id"] == m["id"]:
                    v["ask"] = None
            elif kind == "note":
                self._note_seq += 1
                self._notes = (self._notes + [{**m, "seq": self._note_seq}])[-MAX_NOTES:]
            elif kind == "game_over":
                v["result"], v["ask"] = m, None
            else:
                return
            self._version += 1
            self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            conn, self._conn = self._conn, None
            self._version += 1
            self._cond.notify_all()
        for s in (conn, self._server):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass

    # ---------------------------------------------------------------- 網頁那一邊

    def _frames(self, after: int) -> list[dict]:
        """第 after 格之後的每一格，各自帶著那一格新增的 log；after 是 -1 時只給最後一格，帶整局的 log。"""
        last = len(self._log_ends) - 1
        if last < 0:
            return []
        first = last if after < 0 else max(after + 1, min(self._states))
        out, shown = [], self._log_ends[after] if 0 <= after <= last else 0
        for n in range(first, last + 1):
            out.append({"n": n, "state": self._states[n], "log": self._log[shown:self._log_ends[n]]})
            shown = self._log_ends[n]
        return out

    def view(self, since: int = -1, frame: int = -1, timeout: float = 20) -> dict:
        """比 since 新的畫面；沒有新的就等到有，或等到逾時。frame 是網頁已經拿到第幾格盤面。"""
        with self._cond:
            self._cond.wait_for(lambda: self._version > since or self._closed, timeout)
            return {"version": self._version, **self._view, "frames": self._frames(frame), "notes": self._notes,
                    "closed": self._closed}

    def act(self, m: dict) -> None:
        with self._cond:
            conn = self._conn
            if conn is None or self._view["result"]:
                raise PlayError("這一局已經結束" if self._closed or self._view["result"] else "Forge 還沒準備好")
            try:
                conn.sendall((json.dumps(m) + "\n").encode("utf-8"))
            except OSError:
                raise PlayError("這一局已經結束") from None
