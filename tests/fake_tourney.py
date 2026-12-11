"""店家賽測試用的假 Forge：不開 Java，比賽結果固定，回放檔是假的。

- fake_prepare：代替 tourneyrun.prepare（不編譯錄製器、不轉 .dck，.dck 路徑用牌表檔名代替）。
- FakePool：代替 tourneyrun.ForgePool，在一個背景執行緒「打」比賽，照協定把 game／match 訊息放進 inbox，
  跟 ForgePool 一樣等主執行緒處理完這場（job.handled）才拿下一場。
  勝負：牌組強弱照 POWER（檔名）決定，一樣強就看比賽的亂數種子。gate 設了才開始打（測接回、停止）。
"""

from __future__ import annotations

import gzip
import json
import queue
import threading
import time
from pathlib import Path

from deckanvil.deck import parse_deck
from deckanvil.viewer.tourneyrun import Prepared

POWER = {"red": 3, "blue": 2}  # 檔名（不含副檔名）→ 強弱；沒列的是 1


def fake_prepare(env, deck_paths, db, cache_dir) -> Prepared:
    return Prepared(None, [(parse_deck(p).name, Path(f"{p.stem}.dck")) for p in deck_paths])


def _state(turn: int, life: tuple[int, int]) -> dict:
    zones = {"hand": [], "battlefield": [{"id": 1, "name": "Mountain"}], "graveyard": [], "exile": [], "command": []}
    return {"turn": turn, "active": 0, "phase": "MAIN1", "stack": [],
            "players": [{"seat": s, "life": life[s], "poison": 0, "library": 50, "zones": zones} for s in (0, 1)]}


def replay(index: int, winner: int | None) -> dict:
    """一局很短的假回放（回放頁打得開）。"""
    steps = [("TURN", "Turn 1 (Ai(1)-Test Red)", _state(1, (20, 20))),
             ("LAND", "Ai(1)-Test Red played Mountain (1)", _state(1, (20, 20))),
             ("GAME_OUTCOME", "Ai(1)-Test Red has won!" if winner == 0 else "Ai(2)-Test Blue has won!",
              _state(1, (20, 0) if winner == 0 else (0, 20)))]
    return {"schema": "deckanvil-replay/1", "source": "forge-events", "approximate": False, "game": index, "seed": 7,
            "players": [{"seat": 0, "name": "Ai(1)-Test Red", "deck": "Test Red"},
                        {"seat": 1, "name": "Ai(2)-Test Blue", "deck": "Test Blue"}],
            "result": {"winner": winner, "turns": 1, "ms": 1200, "timedOut": winner is None, "error": None},
            "steps": [{"i": i, "kind": k, "text": t, "state": st} for i, (k, t, st) in enumerate(steps)]}


def write_game(path: Path, index: int, winner: int | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(replay(index, winner), f)


def winners(job) -> list[int]:
    """這場每一局的勝方：強的牌組一定贏；一樣強時照種子輪流。"""
    a, b = (POWER.get(d.stem, 1) for d in job.decks)
    if a != b:
        w = 0 if a > b else 1
        return [w, w]
    first = job.seed % 2
    return [first, 1 - first, first] if job.seed % 3 == 0 else [first, first]


class FakePool:
    gate: threading.Event | None = None  # 設了：每場比賽都等它
    delay = 0.0  # 每場比賽之間等幾秒
    instances: list[FakePool] = []

    def __init__(self, env, classes, workers, inbox: queue.Queue, timeout) -> None:
        self.inbox = inbox
        self.workers = workers
        self.jobs: queue.PriorityQueue = queue.PriorityQueue()
        self.closed = threading.Event()
        self.count = 0
        self.submitted: list = []
        self.played: list = []  # 依打的順序
        FakePool.instances.append(self)
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()

    def submit(self, job, priority) -> None:
        self.count += 1
        self.submitted.append((priority, job))
        self.jobs.put((priority, self.count, job))

    def close(self) -> None:
        self.closed.set()
        self.thread.join(5)

    def _work(self) -> None:
        self.inbox.put(("output", 0, "Read cards: 864 files"))
        while not self.closed.is_set():
            try:
                _, _, job = self.jobs.get(timeout=0.05)
            except queue.Empty:
                continue
            if FakePool.gate is not None:
                while not FakePool.gate.wait(0.05):
                    if self.closed.is_set():
                        return
            self.played.append(job)
            for g, w in enumerate(winners(job)):
                name = f"game-{g:03d}.json.gz"
                write_game(job.out_dir / "games" / name, g, w)
                self.inbox.put(("game", job, {"type": "game", "id": job.folder, "index": g, "file": name, "winner": w,
                                              "turns": 1, "ms": 1200, "steps": 3,
                                              "sideboard": [[], []] if g == 0 or not job.sideboard
                                              else [["-1 Opt", "+1 Counterspell"], []]}))
            self.inbox.put(("match", job, {"type": "match", "id": job.folder, "error": None}))
            while not job.handled.wait(0.05):  # 跟 ForgePool 一樣：等這場處理完才拿下一場
                if self.closed.is_set():
                    return
            if FakePool.delay:
                time.sleep(FakePool.delay)


def install(monkeypatch) -> type[FakePool]:
    """把店家賽的 Forge 換成假的。"""
    from deckanvil.viewer import tourneyrun

    FakePool.gate = None
    FakePool.delay = 0.0
    FakePool.instances = []
    monkeypatch.setattr(tourneyrun, "prepare", fake_prepare)
    monkeypatch.setattr(tourneyrun, "ForgePool", FakePool)
    return FakePool
