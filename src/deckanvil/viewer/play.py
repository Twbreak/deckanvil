"""人機對打：網頁 ⇄ 這裡 ⇄ Java 的 PlayGame（tools/human-play）。

Java 那邊用 Forge 的真人控制器打一局，畫面上的東西（盤面、提示、問題）一行一個 JSON 送過來；
這裡記著最新的一份，網頁用長輪詢拿，所以重新整理也接得回來。玩家的動作原樣轉給 Java。
只有玩家看得到的資訊會送過來（Java 的 StateBuilder 過濾），這裡不用再擋。訊息格式見 WebGui.java。

開局、錄回放、寫 run.json 都跟 AI 對打共用 recorder.record_games（human=PlaySession）。
"""

from __future__ import annotations

import json
import socket
import threading

ACTIONS = {"answer", "ok", "cancel", "undo", "card", "player", "stack", "concede"}
MAX_NOTES = 20


class PlayError(Exception):
    """動作送不出去（Forge 還沒好，或這一局已經結束）。"""


class PlaySession:
    """一局人機對打。"""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._version = 0
        self._view: dict = {"hello": None, "state": None, "texts": {}, "input": None, "ask": None, "result": None}
        self._log: list[dict] = []  # [{kind, text}]，只送網頁還沒有的部分
        self._notes: list[dict] = []
        self._note_seq = 0
        self._conn: socket.socket | None = None
        self._server: socket.socket | None = None
        self._closed = False

    # ---------------------------------------------------------------- Forge 那一邊

    def java_args(self) -> list[str]:
        """開始聽連線（只聽本機），回傳要給 PlayGame 的參數。"""
        self._server = socket.create_server(("127.0.0.1", 0))
        return ["--link", f"127.0.0.1:{self._server.getsockname()[1]}"]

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
                v["state"] = m["state"] or v["state"]  # null：對手已經輸掉、離場，留著最後的盤面
                self._log += m["log"]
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

    def view(self, since: int = -1, log_from: int = 0, timeout: float = 20) -> dict:
        """比 since 新的畫面；沒有新的就等到有，或等到逾時。log 只給第 log_from 行以後的。"""
        with self._cond:
            self._cond.wait_for(lambda: self._version > since or self._closed, timeout)
            return {"version": self._version, **self._view, "notes": self._notes, "log_from": log_from,
                    "log": self._log[log_from:], "closed": self._closed}

    def act(self, m: dict) -> None:
        with self._cond:
            conn = self._conn
            if conn is None or self._view["result"]:
                raise PlayError("這一局已經結束" if self._closed or self._view["result"] else "Forge 還沒準備好")
            try:
                conn.sendall((json.dumps(m) + "\n").encode("utf-8"))
            except OSError:
                raise PlayError("這一局已經結束") from None
