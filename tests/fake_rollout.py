"""批次指令（deckanvil rollout）測試用的假 Forge 錄製器行程，代替 subprocess.Popen。

- 照 --only（或 --first／--step／--games）一局一局寫回放檔，在 stdout 印 REPLAY 進度行。
- 有 --bridge 時像 Java 端一樣連上 bridge：每局每個 LLM 座位 hello、問一個決策、回報 outcome，最後 game_over。
- stop_after：所有假行程合計打完這麼多局後就「當機」（後面的局不打，exit code 1），模擬中途中斷；
  有 bridge 時是打到一半當機（下一局的決策已經送出，但沒有 game_over、沒有回放）。
- 勝負固定：局號除以 3 餘 2 是平手，否則局號是偶數座位 0 勝、奇數座位 1 勝。
- statuses：(局號, 座位) → 那一局那個座位的決策每次嘗試的結果，例如 ["retry", "ok"]（Forge 判定不合法、
  帶著錯誤再問一次）、["retry", "fallback"]（再問還是不合法，交給 Forge AI）。預設每次都 ok；
  駕駛自己交給 Forge AI 時一律是 delegated，跟 Java 端一樣。
- questions：(那個座位的牌組檔名, 局號) → 那一局要問的每一題 (每次嘗試的結果, 請求要蓋掉的欄位)。每副牌的題目不一樣、
  一局要問好幾題時用，有給就不看 statuses。
"""

from __future__ import annotations

import gzip
import json
import queue
import socket
import threading
import time
from pathlib import Path

from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST

from test_viewer_server import _replay


def winner_of(g: int) -> int | None:
    return None if g % 3 == 2 else g % 2


def games_of(cmd: list[str]) -> list[int]:
    if "--only" in cmd:
        return [int(x) for x in cmd[cmd.index("--only") + 1].split(",")]
    arg = lambda name, default: int(cmd[cmd.index(name) + 1]) if name in cmd else default  # noqa: E731
    first, step, games = arg("--first", 0), arg("--step", 1), arg("--games", 1)
    return [first + j * step for j in range(games)]


class FakeRecorder:
    started: list[list[str]] = []
    stop_after: int | None = None
    delay = 0.0  # 每局花幾秒（測中途停止時用）
    statuses = None  # (局號, 座位) → 每次嘗試的結果
    questions = None  # (牌組檔名, 局號) → [(每次嘗試的結果, 請求要蓋掉的欄位), …]
    played = 0
    _lock = threading.Lock()

    @classmethod
    def reset(cls) -> None:
        cls.started, cls.stop_after, cls.played, cls.delay, cls.statuses = [], None, 0, 0.0, None
        cls.questions = None

    def _questions(self, g: int, seat: int) -> list[tuple[list[str], dict]]:
        if FakeRecorder.questions:
            return FakeRecorder.questions(Path(self.cmd[seat - 2]).stem, g)  # 指令最後兩個參數是雙方的牌組檔
        return [(FakeRecorder.statuses(g, seat) if FakeRecorder.statuses else ["ok"], {})]

    def __init__(self, cmd, **kwargs):
        with FakeRecorder._lock:
            FakeRecorder.started.append(cmd)
        self.cmd = cmd
        self.killed = False
        self.returncode = None
        self.lines: queue.Queue = queue.Queue()
        self.stdout = self._read()
        self._thread = threading.Thread(target=self._play, daemon=True)
        self._thread.start()

    def _read(self):
        while (line := self.lines.get()) is not None:
            yield line

    def _take(self) -> bool:
        """這一局能不能打（還沒被 kill、還沒到 stop_after）。"""
        with FakeRecorder._lock:
            if self.killed or (FakeRecorder.stop_after is not None and FakeRecorder.played >= FakeRecorder.stop_after):
                return False
            FakeRecorder.played += 1
            return True

    def _write(self, out: Path, g: int) -> None:
        if FakeRecorder.delay:
            time.sleep(FakeRecorder.delay)
        w = winner_of(g)
        data = _replay(seat_winner=w)
        data["game"] = g
        data["steps"][0]["text"] = f"Turn {g + 1} (Ai(1)-A)"
        name = f"game-{g:03d}.json.gz"
        with gzip.open(out / name, "wt", encoding="utf-8") as f:
            json.dump(data, f)
        self.lines.put(f"REPLAY\t{g}\t{name}\t{'-' if w is None else w}\t{g + 3}\t{100 + g}\t1\n")

    def _play(self):
        cmd = self.cmd
        out = Path(cmd[cmd.index("--out") + 1])
        crashed = False
        try:
            if "--bridge" not in cmd:
                for g in games_of(cmd):
                    if not self._take():
                        crashed = True
                        break
                    self._write(out, g)
                return
            host, port = cmd[cmd.index("--bridge") + 1].rsplit(":", 1)
            seats = [int(cmd[i + 1]) for i, x in enumerate(cmd) if x == "--agent"]
            with socket.create_connection((host, int(port))) as s:
                f = s.makefile("rw", encoding="utf-8", newline="\n")

                def send(msg):
                    f.write(json.dumps(msg, ensure_ascii=False) + "\n")
                    f.flush()

                n = 1
                for g in games_of(cmd):
                    if not self._take():
                        crashed = True
                        if not self.killed:  # 打到一半當機：這一局的決策寫進 decisions.jsonl 了，但沒有回放
                            send(dict(SAMPLE_HELLO, game=g, seat=seats[0]))
                            send(dict(SAMPLE_REQUEST, id=n, seat=seats[0], log_index=0))
                            f.readline()
                            send({"type": "outcome", "id": n, "status": "delegated"})
                        break
                    for seat in seats:
                        send(dict(SAMPLE_HELLO, game=g, seat=seat))
                    for seat, (plan, fields) in [(s, q) for s in seats for q in self._questions(g, s)]:
                        for attempt, planned in enumerate(plan, 1):
                            req = {**SAMPLE_REQUEST, "log_index": 0, **fields, "id": n, "seat": seat, "attempt": attempt}
                            if attempt > 1:
                                req["error"] = "Forge 判定不合法"
                            send(req)
                            ans = json.loads(f.readline())
                            status = "delegated" if ans.get("delegate") else planned
                            send({"type": "outcome", "id": n, "status": status,
                                  **({"error": "Forge 判定不合法"} if status in ("retry", "fallback") else {})})
                            if status != "retry":
                                break
                        n += 1
                    w = winner_of(g)
                    send({"type": "game_over", "game": g, "winner": w, "draw": w is None, "turns": g + 3, "ms": 100})
                    self._write(out, g)
                if not crashed:
                    send({"type": "bye"})
        finally:
            self.returncode = 1 if crashed or self.killed else 0
            self.lines.put(None)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self._thread.join(timeout or 10)
        return self.returncode

    def kill(self):
        self.killed = True
