"""店家賽的執行：每場 BO3 交給 Forge（ReplayRecorder --serve），配對和計分交給 deckanvil.tournament。

存檔在 results/tournament-<時間>-<工作>/：
  tournament.json        設定、參賽者、每一屆的配對和結果、很多屆的彙整
  decks/                 這次用的牌表副本
  matches/e01-r1-m01/    每場比賽一個資料夾，格式跟對打頁錄的回放一樣（run.json、games/、decks/），
                         結果 id 是「tournament-…~e01-r1-m01」，回放頁可以直接開（見 runs.nested_parts）
  tournament.log         Forge 的輸出

有 LLM 駕駛參賽時，那場比賽的資料夾跟對打頁的 LLM 對打一樣多了 decisions.jsonl 和每局的訓練檔
（games/game-XXX.pilot.jsonl.gz）。每場比賽開一個 PilotBridge，LLM 名額跟對打共用（見 pilot/slots.py）。

店家賽資料夾裡沒有 games/，結果頁的清單不會列出它；歷史在店家賽分頁看。
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import os
import queue
import random
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..programs import command
from .. import schemas
from ..environment import environment
from ..fileio import write_atomic
from ..deck import parse_deck
from ..forge import (ForgeEnv, Matchup, _ENCODING_ARGS, _install_deck, forge_card_index, prepare_card_loading,
                     unsupported_cards, write_summary)
from ..pilot.bridge import AbsentPilots
from ..scryfall import CardDB
from ..themes import group_themes
from ..tournament import Pairing, Result, Tournament, event_rows, expected_matches, stage_label, summarize
from . import forgeai, recorder
from .forgeai import PLAIN, ForgeAi
from .runs import NESTED_SEP

PREFIX = "DECKANVIL "  # ReplayRecorder --serve 在 stdout 印的訊息
KIND = "tournament"
GAME_TIMEOUT = 120  # 每局的上限（秒），跟對打頁一樣；超過算平手
LLM_GAME_TIMEOUT = 7200  # 有 LLM 駕駛的局：每次決策幾秒到一分鐘，一局 10～20 分鐘，跟對打頁一樣給兩小時
LLM_HOLDER = "店家賽"  # LLM 名額表上的使用者名稱
SWISS_GAMES = 3  # 瑞士輪：三戰兩勝，最多三局（逾時的局算平手）
PLAYOFF_GAMES = 5  # 決賽圈不能平手：逾時的局重打，最多五局；還是分不出來就高種子晉級
SAVE_SECONDS = 2.0  # tournament.json 最多每幾秒寫一次（每一屆打完一定寫）
MAX_OUTPUT_LINES = 300


def pilot_summary(profile: dict | None) -> dict | None:
    """存進 tournament.json 的駕駛資訊（不含金鑰之類的設定）。"""
    if not profile:
        return None
    return {"id": profile["id"], "name": profile["name"], "backend": profile["backend"], "model": profile.get("model")}


def pilot_label(profile: dict | None, ai: ForgeAi) -> str:
    """比賽 run.json 的駕駛名稱，跟對打頁一樣：「名稱（模型）」，或 Forge AI 加上難度和風格。"""
    return f"{profile['name']}（{profile.get('model')}）" if profile else ai.label


@dataclass
class TourneyConfig:
    decks: list[tuple[str, Path]]  # 用到的牌組 (路徑 decks/x.txt, 實際檔案)，不重複，依第一次出現的順序
    # 每個參賽者 (decks 的索引, 難度和風格, LLM 駕駛設定或 None)；第一個是「我」。
    # LLM 駕駛沒有難度，風格是它交給 Forge AI 的決策用的
    lineup: list[tuple[int, ForgeAi, dict | None]]
    swiss_rounds: int
    top_cut: int
    events: int
    sideboard: bool
    seed: int
    parallel: int = 3
    timeout: int = GAME_TIMEOUT

    @classmethod
    def build(cls, players: list[tuple], *args, **kw) -> TourneyConfig:
        """players：每個參賽者 (牌組路徑, 實際檔案, ForgeAi[, LLM 駕駛設定])，第一個是「我」。"""
        decks: list[tuple[str, Path]] = []
        index: dict[str, int] = {}
        lineup = []
        for rel, path, ai, *rest in players:
            if rel not in index:
                index[rel] = len(decks)
                decks.append((rel, path))
            pilot = rest[0] if rest else None
            lineup.append((index[rel], ForgeAi(style=ai.style) if pilot else ai, pilot))
        return cls(decks, lineup, *args, **kw)

    @property
    def players(self) -> int:
        return len(self.lineup)

    @property
    def me(self) -> str | None:
        """「我」用的牌組路徑。"""
        return self.decks[self.lineup[0][0]][0] if self.lineup else None

    def counts(self) -> list[int]:
        """每副牌組有幾個人用。"""
        out = [0] * len(self.decks)
        for d, *_ in self.lineup:
            out[d] += 1
        return out

    @property
    def search(self) -> bool:
        """有沒有參賽者會先試算（難度不是快速）。"""
        return any(ai.search for _, ai, _ in self.lineup)

    @property
    def llm(self) -> bool:
        """有沒有 LLM 駕駛參賽。"""
        return any(p for *_, p in self.lineup)


@dataclass
class TourneyJob:
    id: str
    tournament: str  # 店家賽資料夾名稱
    events: int
    total: int  # 預計要打幾場比賽（不含輪空）
    seed: int
    processes: int
    status: str = "running"  # running / done / error
    done: int = 0  # 打完的比賽
    games: int = 0  # 打完的局
    events_done: int = 0
    message: str = ""
    warning: str | None = None
    output: list[str] = field(default_factory=list)
    llm: bool = False  # 有 LLM 駕駛參賽
    decision: str | None = None  # 最新一個 LLM 決策（第幾屆哪一輪、誰、決定了什麼）
    absent: list[str] = field(default_factory=list)  # LLM 現在沒有在打、由 Forge AI 代打（bridge.AbsentPilots）
    waiting: str | None = None  # 有 LLM 的比賽在等名額時，誰在用（「對打用了 4 個」）


@dataclass
class MatchJob:
    """送給 Forge 的一場比賽。"""

    event: int  # 第幾屆（0 起算）
    pairing: str  # 比賽 id（r1-m01）
    folder: str  # 比賽資料夾名稱（e01-r1-m01），也是送給 Java 的 id
    decks: tuple[Path, Path]  # 雙方的 .dck
    out_dir: Path
    seed: int
    max_games: int
    first: int  # 第一局誰先手；-1 是擲硬幣
    sideboard: bool
    ai: tuple[ForgeAi, ForgeAi] = (PLAIN, PLAIN)  # 雙方的難度和風格
    pilots: tuple[dict | None, dict | None] = (None, None)  # 雙方的 LLM 駕駛設定；None 是 Forge AI
    where: str = ""  # 「第 1 屆第 2 輪」，LLM 決策的進度訊息用（排進佇列時在主執行緒算好）
    who: tuple[str, str] = ("", "")  # 雙方的參賽者名稱
    attempts: int = 0
    # 主執行緒處理完這場（新解鎖的比賽都送進佇列）才 set；Forge 等它才拿下一場，免得先拿到後面的屆
    handled: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)
    holding: tuple[str, ...] = ()  # 拿著的 LLM 名額（伺服器 key），打完還
    pilot_config: dict | None = None  # 每個 LLM 座位的駕駛設定（backend.config()），寫進 run.json
    pilot_stats: dict | None = None  # 每個 LLM 座位的決策統計（bridge.stats_total()）
    pilot_error: str | None = None  # bridge 自己出的錯（例如 Java 沒連上）

    @property
    def llm_keys(self) -> tuple[str, ...]:
        """這場用到的 LLM 伺服器（每台要 1 個名額）。"""
        from ..pilot.settings import server_key

        return tuple(sorted({server_key(p) for p in self.pilots if p}))

    @property
    def search(self) -> dict[str, str]:
        """會先試算的座位 → on／max（ReplayRecorder.searchFirst）。"""
        return {str(s): ai.search for s, ai in enumerate(self.ai) if ai.search}

    @property
    def timeout(self) -> int | None:
        """有 LLM，或有人先試算的比賽每局的上限；None 用 ForgePool 的（GAME_TIMEOUT）。"""
        return LLM_GAME_TIMEOUT if any(self.pilots) else recorder.LEVEL_TIMEOUT if self.search else None

    def payload(self, timeout: int, bridge=None) -> dict:
        """送給 Java 的一行。bridge：這場的 PilotBridge，LLM 座位的決策透過它問 Python 端。"""
        out = {"id": self.folder, "decks": [str(d) for d in self.decks], "out": str((self.out_dir / "games").resolve()),
               "seed": self.seed, "maxGames": self.max_games, "winsNeeded": 2, "sideboard": self.sideboard,
               "first": self.first, "timeout": self.timeout or timeout,
               "ai": [ai.profile for ai in self.ai], "search": self.search}
        if bridge is not None:
            out["bridge"] = bridge.address
            out["agents"] = [{"seat": s, **({"stops": ",".join(b.stops)} if b.stops else {})}
                             for s, b in sorted(bridge.backends.items())]
        return out


class MatchQueue:
    """等著開打的比賽，照（屆, 輪, 桌）的優先順序。

    Forge 對 Forge 的比賽隨時可以開打；有 LLM 的比賽要它用到的每台伺服器都拿得到 1 個名額（對打和店家賽共用，
    見 pilot/slots.py）。拿不到就先讓後面 Forge 對 Forge 的比賽打，有人還名額時再回來。
    slots 是 None（forge-check 這種不經過 viewer 的）就不限制。"""

    def __init__(self, slots=None) -> None:
        self.slots = slots
        self._items: list[tuple[tuple, int, MatchJob]] = []
        self._cond = threading.Condition()
        self._count = itertools.count()

    def put(self, job: MatchJob, priority: tuple) -> None:
        with self._cond:
            self._items.append((priority, next(self._count), job))
            self._items.sort(key=lambda x: (x[0], x[1]))
            self._cond.notify_all()

    def __len__(self) -> int:
        with self._cond:
            return len(self._items)

    def _pick(self) -> MatchJob | None:
        full: set[tuple[str, ...]] = set()  # 這一輪已經拿不到的伺服器組合：排很多場時不必每場都去讀設定檔
        for k, (_, _, job) in enumerate(self._items):
            if self.slots is not None and (keys := job.llm_keys):
                if keys in full or self.slots.acquire(keys, 1, LLM_HOLDER) == 0:
                    full.add(keys)
                    continue
                job.holding = keys
            del self._items[k]
            return job
        return None

    def take(self, timeout: float) -> MatchJob | None:
        """拿下一場可以開打的比賽（有 LLM 的已經拿好名額）；沒有就等新的比賽排進來或店家賽還名額，最多 timeout 秒。
        對打還的名額不會叫醒這裡，下一次 take 才看得到（ForgePool 每 0.3 秒拿一次）。"""
        with self._cond:
            job = self._pick()
            if job is None:
                self._cond.wait(timeout)
                job = self._pick()
            return job

    def release(self, job: MatchJob) -> None:
        """還這場拿的名額（只還一次）；Ollama 已經沒有人在用時才卸載模型。"""
        keys, job.holding = job.holding, ()
        if keys and self.slots is not None:
            self.slots.release_and_unload(keys, 1, LLM_HOLDER, [p for p in job.pilots if p])
            with self._cond:
                self._cond.notify_all()

    def waiting(self) -> str | None:
        """有 LLM 的比賽在排隊、名額又滿了：誰在用（「對打用了 4 個」），沒有就是 None。"""
        if self.slots is None:
            return None
        with self._cond:
            keys = sorted({k for _, _, j in self._items for k in j.llm_keys})
        full = [k for k in keys if self.slots.free(k) == 0]
        return "；".join(self.slots.busy_text(k) for k in full) or None


def close_bridge(job: MatchJob, bridge, wait: bool = True) -> None:
    """一場有 LLM 的比賽結束：Java 打完會送 bye，等 bridge 收完（停止時不等），統計和錯誤記在這場比賽上。"""
    if wait:
        bridge.join(10)
    job.pilot_stats = {str(k): v for k, v in bridge.stats_total().items()}
    job.pilot_error = bridge.error
    bridge.close()


@dataclass
class Prepared:
    classes: Path | None  # 編譯好的錄製器
    decks: list[tuple[str, Path]]  # 每副牌的 (顯示名稱, .dck)，順序跟 TourneyConfig.decks 一樣


def event_seed(seed: int, k: int) -> int:
    return random.Random(f"{seed}:event{k}").randrange(1, 2**31 - 1)


def match_folder(event: int, pairing: str) -> str:
    return f"e{event + 1:02d}-{pairing}"


def prepare(env: ForgeEnv, deck_paths: list[Path], db: CardDB, cache_dir: Path) -> Prepared:
    """編譯錄製器、把每副牌轉成 Forge 的 .dck（同一副只轉一次）。"""
    env.ensure_profile()
    env.deck_dir("Constructed").mkdir(parents=True, exist_ok=True)
    classes = recorder.build_recorder(env, cache_dir / "forge-events")
    index = forge_card_index(env, cache_dir)
    used: set[str] = set()
    out = []
    for p in deck_paths:
        name, f = _install_deck(p, env, "Constructed", db, used, index)
        out.append((name, (env.deck_dir("Constructed") / f).resolve()))
    prepare_card_loading(env, [d for _, d in out], log=lambda *a: None)
    return Prepared(classes, out)


class ForgePool:
    """workers 個常駐的 Forge 行程（ReplayRecorder --serve），從同一個佇列拿比賽來打。

    結果放進 inbox：("game", job, 訊息)、("match", job, 訊息)、("retry", job, 原因)、("output", 第幾個, 一行)、
    ("fatal", 第幾個, 原因)。Forge 打到一半結束時，那場重打一次；還是不行就回報錯誤（算平手）。

    matches：等著開打的比賽（MatchQueue，有 LLM 的比賽要拿到名額才會被拿出來）。open_bridge(job)：有 LLM 的比賽
    每次開打（含重打）開一個新的 PilotBridge，打完關掉、還名額。
    ai_args：有人會先試算時，合併好難度和風格的設定檔在哪裡（forgeai.dir_args）。"""

    def __init__(self, env: ForgeEnv, classes: Path, workers: int, inbox: queue.Queue, timeout: int, *,
                 matches: MatchQueue | None = None, open_bridge: Callable | None = None,
                 ai_args: list[str] | None = None) -> None:
        self.env = env
        self.ai_args = ai_args or []
        self.classes = classes
        self.inbox = inbox
        self.timeout = timeout
        self.matches = matches if matches is not None else MatchQueue()  # 空佇列是 falsy，不能用 or
        self.open_bridge = open_bridge
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.procs: list[subprocess.Popen | None] = [None] * workers
        self.threads = [threading.Thread(target=self._work, args=(i,), daemon=True) for i in range(workers)]
        for t in self.threads:
            t.start()

    def command(self) -> list[str]:
        cp = os.pathsep.join([str(self.env.jar.resolve()), str(self.classes.resolve())])
        return [self.env.java, f"-Xmx{self.env.xmx}", *_ENCODING_ARGS, *self.env.jvm_args(),
                *recorder.REPEATABLE_JVM_ARGS, "-cp", cp, recorder.MAIN_CLASS, "--serve", *self.ai_args]

    def submit(self, job: MatchJob, priority: tuple) -> None:
        self.matches.put(job, priority)

    def wait_handled(self, job: MatchJob) -> None:
        """等主執行緒處理完這場（新解鎖的比賽都進了佇列）再拿下一場；關掉時不等。"""
        while not job.handled.wait(0.3):
            if self.closed.is_set():
                return

    def close(self) -> None:
        self.closed.set()
        with self.lock:
            procs = [p for p in self.procs if p is not None]
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass
        for t in self.threads:
            t.join(5)

    def _messages(self, i: int, proc: subprocess.Popen):
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            if line.startswith(PREFIX):
                try:
                    yield json.loads(line[len(PREFIX):])
                    continue
                except ValueError:
                    pass
            self.inbox.put(("output", i, line))

    def _start(self, i: int) -> subprocess.Popen | None:
        proc = subprocess.Popen(command(self.command()), cwd=self.env.forge_dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        with self.lock:
            self.procs[i] = proc
        if self.closed.is_set():
            proc.kill()
        for msg in self._messages(i, proc):
            if msg.get("type") == "ready":
                return proc
        return None

    def _play(self, i: int, proc: subprocess.Popen, job: MatchJob) -> dict | None:
        bridge = None
        if any(job.pilots):
            try:
                if self.open_bridge is None:
                    raise RuntimeError("沒有設定 LLM 駕駛")
                bridge = self.open_bridge(job)
            except Exception as e:  # noqa: BLE001 — 只影響這一場，回報成這場的錯誤
                return {"type": "match", "id": job.folder, "error": f"開不了 LLM 駕駛：{e}"}
        try:
            try:
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(job.payload(self.timeout, bridge), ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except OSError:
                return None
            for msg in self._messages(i, proc):
                if msg.get("id") != job.folder:
                    continue
                if msg.get("type") == "game":
                    self.inbox.put(("game", job, msg))
                elif msg.get("type") == "match":
                    return msg
            return None
        finally:
            if bridge is not None:
                close_bridge(job, bridge, wait=not self.closed.is_set())

    def _work(self, i: int) -> None:
        proc = None
        try:
            while not self.closed.is_set():
                job = self.matches.take(0.3)
                if job is None:
                    continue
                try:
                    if self.closed.is_set():
                        break
                    if proc is None or proc.poll() is not None:
                        try:
                            proc = self._start(i)
                        except OSError as e:
                            self.inbox.put(("fatal", i, f"開不了 Forge：{e}"))
                            return
                        if proc is None:
                            if not self.closed.is_set():
                                self.inbox.put(("fatal", i, "Forge 啟動失敗，詳情見 tournament.log"))
                            return
                    msg = self._play(i, proc, job)
                finally:
                    self.matches.release(job)  # LLM 打完了（或這場不打了），名額先還
                if msg is not None:
                    self.inbox.put(("match", job, msg))
                    self.wait_handled(job)
                    continue
                proc = None
                if self.closed.is_set():
                    break
                job.attempts += 1
                if job.attempts < 2:  # 打到一半 Forge 結束：清掉這場打過的局（和 LLM 的決策紀錄），重打一次
                    shutil.rmtree(job.out_dir / "games", ignore_errors=True)
                    (job.out_dir / "decisions.jsonl").unlink(missing_ok=True)
                    self.inbox.put(("retry", job, "Forge 異常結束，這場重打"))
                    self.submit(job, (-1,))
                else:
                    self.inbox.put(("match", job, {"type": "match", "id": job.folder,
                                                   "error": "Forge 異常結束（重打一次也一樣）"}))
                    self.wait_handled(job)
        finally:
            if proc is not None:
                try:
                    proc.kill()
                except OSError:
                    pass


class TourneyRunner:
    """打一次店家賽（N 屆）。屆和屆之間沒有關係，每一屆的第一輪一開始就全部排進佇列；之後每打完一場，
    那一屆能排的比賽馬上排進去（同一區打完就往下排，見 deckanvil.tournament）。佇列照（屆, 輪, 桌）先打前面的屆，
    Forge 等這場處理完才拿下一場，所以後面的屆只會用到前面的屆沒有比賽可排時空著的 Forge，前面幾屆會先打完。"""

    def __init__(self, env: ForgeEnv, db: CardDB, out_dir: Path, cfg: TourneyConfig, job: TourneyJob, *,
                 cache_dir: Path, cancel: threading.Event,
                 prepare_fn: Callable | None = None, pool_factory: Callable | None = None,
                 slots=None, make_backend: Callable | None = None) -> None:
        """slots：viewer 共用的 LLM 名額表（pilot/slots.py）；make_backend：建 LLM 駕駛（預設 pilot.settings 的）。"""
        self.env, self.db, self.out_dir, self.cfg, self.job = env, db, out_dir, cfg, job
        self.cache_dir, self.cancel = cache_dir, cancel
        self.prepare_fn, self.pool_factory = prepare_fn, pool_factory
        self.slots, self.make_backend = slots, make_backend
        self.created = dt.datetime.now().isoformat(timespec="seconds")
        self.environment = environment(env)
        self.decks: list[dict] = []
        self.entrants: list[dict] = []
        self.themes: list[dict] = []
        self.events: list[Tournament] = []
        self.dck: list[Path] = []
        self.games: dict[str, list[dict]] = {}  # 比賽資料夾 → 打完的局
        self.warnings: list[str] = []
        self.absent = AbsentPilots()
        self.missing: set[str] = set()
        self.last_save = 0.0
        self.error: str | None = None

    # ---------------------------------------------------------------- 準備

    def _setup(self) -> Prepared:
        cfg = self.cfg
        self.job.message = "準備牌組、編譯錄製器…"
        prepared = (self.prepare_fn or prepare)(self.env, [p for _, p in cfg.decks], self.db, self.cache_dir)
        (self.out_dir / "decks").mkdir(parents=True, exist_ok=True)
        counts = cfg.counts()
        for i, ((rel, path), (name, dck)) in enumerate(zip(cfg.decks, prepared.decks)):
            snap = f"decks/{i}-{path.name}"
            shutil.copyfile(path, self.out_dir / snap)
            self.decks.append({"name": name, "file": rel, "snapshot": snap, "count": counts[i]})
            self.dck.append(dck)
        for k, (d, ai, pilot) in enumerate(cfg.lineup):  # 第一個是「我」，其他人照順序叫玩家 2、玩家 3…
            self.entrants.append({"name": "我" if k == 0 else f"玩家 {k + 1}", "deck": d, "me": k == 0,
                                  **self._ai_info(ai, pilot)})
        self.themes = deck_themes([self.out_dir / x["snapshot"] for x in self.decks], counts)
        self.events = [Tournament(k + 1, cfg.players, cfg.swiss_rounds, cfg.top_cut, event_seed(cfg.seed, k))
                       for k in range(cfg.events)]
        return prepared

    @staticmethod
    def _ai_info(ai: ForgeAi, pilot: dict | None) -> dict:
        """tournament.json 裡參賽者的風格、難度或 LLM 駕駛。"""
        return {"ai": ai.style, **({"pilot": pilot_summary(pilot)} if pilot else {"level": ai.level})}

    # ---------------------------------------------------------------- 存檔

    def state(self, final: bool) -> dict:
        cfg = self.cfg
        return {
            "schema": schemas.TOURNAMENT, "kind": KIND, "version": 1, "created": self.created,
            "environment": self.environment, "finished": final and not self.cancel.is_set()
            and self.error is None, "cancelled": self.cancel.is_set(), "running": not final, "error": self.error,
            "config": {"players": cfg.players, "swiss_rounds": cfg.swiss_rounds, "top_cut": cfg.top_cut,
                       "events": cfg.events, "sideboard": cfg.sideboard, "search": cfg.search, "seed": cfg.seed,
                       "parallel": cfg.parallel,
                       "me": cfg.me, "entries": [{"deck": rel, "count": n} for (rel, _), n in zip(cfg.decks, cfg.counts())],
                       "lineup": [{"deck": cfg.decks[d][0], **self._ai_info(ai, p)} for d, ai, p in cfg.lineup]},
            "decks": self.decks, "entrants": self.entrants, "themes": self.themes,
            "events": [dict(t.to_json(), rows=event_rows(t, self.entrants) if t.swiss or t.playoff else [])
                       for t in self.events],
            "summary": summarize(self.entrants, self.decks, self.events),
            "matches_done": self.job.done, "matches_total": self.job.total, "games": self.job.games,
            "warnings": self.absent.summary() + self.warnings + ([f"Forge 找不到 {'、'.join(sorted(self.missing))}，"
                                          "有這些牌的牌組是少了牌在打，結果不能信"] if self.missing else []),
        }

    def save(self, final: bool = False, force: bool = False) -> None:
        if not (final or force) and time.monotonic() - self.last_save < SAVE_SECONDS:
            return
        self.last_save = time.monotonic()
        write_atomic(self.out_dir / "tournament.json", json.dumps(self.state(final), ensure_ascii=False))

    def write_match(self, job: MatchJob, t: Tournament, p: Pairing, error: str | None = None) -> None:
        """比賽資料夾的 run.json、summary：跟對打頁錄的回放一樣，回放頁可以直接開。"""
        a, b = p.players
        names = [self.decks[self.entrants[x]["deck"]]["name"] for x in (a, b)]
        games = sorted(self.games.get(job.folder, []), key=lambda g: g["index"])
        mu = Matchup(names[0], names[1])
        for g in games:
            if g["winner"] == 0:
                mu.tally.wins += 1
            elif g["winner"] == 1:
                mu.tally.losses += 1
            else:
                mu.tally.draws += 1
            mu.tally.ms += g["ms"]
        if games:
            write_summary([mu], job.out_dir)
        decks = [self.decks[self.entrants[x]["deck"]] for x in (a, b)]
        llm = any(job.pilots)
        write_atomic(job.out_dir / "run.json", json.dumps({
            "schema": schemas.RUN, "kind": "replay", "created": dt.datetime.now().isoformat(timespec="seconds"),
            "deck": names[0], "opponent": names[1],
            "deck_files": [d["file"] for d in decks], "deck_snapshots": [f"decks/{s}-{Path(d['file']).name}"
                                                                         for s, d in enumerate(decks)],
            "seed": job.seed, "pilots": {str(s): pilot_label(pp, job.ai[s]) for s, pp in enumerate(job.pilots)},
            **forgeai.run_meta({s: ai for s, ai in enumerate(job.ai) if ai != PLAIN and not job.pilots[s]}),
            "pilot_config": job.pilot_config if llm else None,
            "decisions": "decisions.jsonl" if llm and (job.out_dir / "decisions.jsonl").exists() else None,
            "pilot_stats": job.pilot_stats if llm else None,
            "environment": self.environment,
            "finished": True, "cancelled": False, "error": error,
            "tournament": {"id": self.out_dir.name, "event": job.event + 1, "match": p.id, "stage": p.stage,
                           "round": p.round, "players": [self.entrants[a]["name"], self.entrants[b]["name"]],
                           "ai": [ai.style for ai in job.ai], "seeds": p.seeds, "sideboard": job.sideboard,
                           "llm": [pilot_summary(pp) for pp in job.pilots]},
            "games": games,
        }, ensure_ascii=False, indent=2))

    # ---------------------------------------------------------------- 進行

    def _submit(self, pool, t: Tournament, pairings: list[Pairing]) -> int:
        k = t.number - 1
        for order, p in enumerate(pairings):
            folder = match_folder(k, p.id)
            out = self.out_dir / "matches" / folder
            (out / "decks").mkdir(parents=True, exist_ok=True)
            for seat, x in enumerate(p.players):
                d = self.decks[self.entrants[x]["deck"]]
                shutil.copyfile(self.out_dir / d["snapshot"], out / "decks" / f"{seat}-{Path(d['file']).name}")
            playoff = p.stage == "playoff"
            job = MatchJob(k, p.id, folder, (self.dck[self.entrants[p.players[0]]["deck"]],
                                             self.dck[self.entrants[p.players[1]]["deck"]]),
                           out, t.match_seed(p.id), PLAYOFF_GAMES if playoff else SWISS_GAMES,
                           0 if playoff else -1, self.cfg.sideboard,
                           (self.cfg.lineup[p.players[0]][1], self.cfg.lineup[p.players[1]][1]),
                           (self.cfg.lineup[p.players[0]][2], self.cfg.lineup[p.players[1]][2]),
                           f"第 {k + 1} 屆{stage_label(t, p)}",
                           (self.entrants[p.players[0]]["name"], self.entrants[p.players[1]]["name"]))
            stage_round = t.swiss_rounds + p.round if playoff else p.round
            pool.submit(job, (k, stage_round, order))
        return len(pairings)

    def _where(self, job: MatchJob) -> str:
        t = self.events[job.event]
        return f"第 {job.event + 1} 屆{stage_label(t, t.pairing(job.pairing))}"

    def _open_bridge(self, mj: MatchJob):
        """有 LLM 的比賽開打前（ForgePool 的執行緒）：每個 LLM 座位一個新的駕駛，決策紀錄寫在比賽資料夾。"""
        from ..pilot import settings as pilot_settings
        from ..pilot.bridge import PilotBridge

        make = self.make_backend or pilot_settings.make_backend
        backends = {s: make(p, unload=False) for s, p in enumerate(mj.pilots) if p}  # Ollama 等名額都還了才卸載
        for b in backends.values():
            b.sheets_dir = self.out_dir.parent  # 店家賽的結果資料夾在 results/ 底下
        mj.pilot_config = {str(s): b.config() for s, b in sorted(backends.items())}

        def on_decision(ev) -> None:
            self.job.decision = (f"{mj.where}第 {ev.game + 1} 局第 {ev.turn or 0} 回合：{mj.who[ev.seat]}（LLM）"
                                 f"剛決定「{ev.choice}」（{ev.seconds:.0f} 秒）")
            who = f"{mj.who[ev.seat]}的"
            if self.absent.add(who, f"{mj.folder}/{ev.game}", ev):
                self.add_output(f"[deckanvil] {mj.where}第 {ev.game + 1} 局第 {ev.turn or 0} 回合起，{who} LLM 沒有在打，"
                                f"由 Forge AI 代打：{ev.absent}")
            self.job.absent = self.absent.now()

        bridge = PilotBridge(backends, mj.out_dir, on_decision=on_decision)
        bridge.start()
        return bridge

    def add_output(self, *lines: str) -> None:
        self.job.output = (self.job.output + list(lines))[-MAX_OUTPUT_LINES:]

    def run(self) -> None:
        cfg, job = self.cfg, self.job
        self.out_dir.mkdir(parents=True, exist_ok=True)
        prepared = self._setup()
        self.save(force=True)
        inbox: queue.Queue = queue.Queue()
        starting = f"Forge 啟動中（同時開 {job.processes} 個，載入卡牌資料約需 10～20 秒）…"
        job.message = starting
        matches = MatchQueue(self.slots)
        checked = 0.0
        with (self.out_dir / "tournament.log").open("w", encoding="utf-8") as log:
            ai_args = forgeai.dir_args(self.env, self.cache_dir) if cfg.search else []
            pool = (self.pool_factory or ForgePool)(self.env, prepared.classes, job.processes, inbox, cfg.timeout,
                                                    matches=matches, open_bridge=self._open_bridge,
                                                    ai_args=ai_args)
            try:
                outstanding = sum(self._submit(pool, t, t.advance()) for t in self.events)
                while outstanding and not self.cancel.is_set():
                    if cfg.llm and time.monotonic() - checked > 1:  # 有 LLM 的比賽在等名額嗎（讀設定檔，不必每次都看）
                        checked = time.monotonic()
                        job.waiting = matches.waiting()
                    try:
                        kind, who, data = inbox.get(timeout=0.3)
                    except queue.Empty:
                        continue
                    if kind == "output":  # Forge 自己的輸出只寫進 tournament.log，網頁只列每場比賽的結果
                        log.write(f"[Forge {who + 1}] {data}\n")
                        if "unsupported card" in data:
                            self.missing.update(unsupported_cards(data))
                    elif kind == "fatal":
                        raise RuntimeError(data)
                    elif kind == "retry":  # 打到一半的局作廢
                        job.games -= len(self.games.pop(who.folder, []))
                        log.write(f"[deckanvil] {who.folder}：{data}\n")
                        self.add_output(f"[deckanvil] {self._where(who)}：{data}")
                    elif kind == "game":
                        g = {k: data.get(k) for k in ("index", "file", "winner", "turns", "ms", "steps", "sideboard")}
                        self.games.setdefault(who.folder, []).append(g)
                        job.games += 1
                        job.message = f"{self._where(who)}…（已打完 {job.done}／{job.total} 場）"
                    elif kind == "match":
                        outstanding -= 1
                        outstanding += self._finish(pool, who, data, log)
                        who.handled.set()  # 新解鎖的比賽都進佇列了，那個 Forge 可以拿下一場
                        self.save()
            finally:
                pool.close()
                job.waiting = None
        self.save(final=True)

    def _finish(self, pool, mj: MatchJob, msg: dict, log) -> int:
        """一場打完：記結果、寫比賽資料夾；這一屆這一輪都打完了就排下一輪。回傳新排進去幾場。"""
        t = self.events[mj.event]
        p = t.pairing(mj.pairing)
        games = self.games.get(mj.folder, [])
        wins = (sum(g["winner"] == 0 for g in games), sum(g["winner"] == 1 for g in games))
        draws = sum(g["winner"] not in (0, 1) for g in games)
        error = msg.get("error")
        if mj.pilot_error:  # bridge 自己出的錯：Java 那邊通常會回報「LLM 連線中斷」，原因寫在後面
            error = f"{error}（{mj.pilot_error}）" if error else f"LLM 駕駛出錯：{mj.pilot_error}"
        if error:
            note = f"{self._where(mj)}（{mj.folder}）：{error}，照已經打完的局算"
            self.warnings.append(note)
            log.write(f"[deckanvil] {note}\n")
            self.add_output(f"[deckanvil] {note}")
        self.write_match(mj, t, p, error)
        t.report(p.id, Result(wins, draws, error), run=f"{self.out_dir.name}{NESTED_SEP}{mj.folder}")
        self.job.done += 1
        self.job.message = f"{self._where(mj)}…（已打完 {self.job.done}／{self.job.total} 場）"
        a, b = (self.entrants[x]["name"] for x in p.players)
        score = f"{wins[0]}-{wins[1]}" + (f"-{draws}" if draws else "")
        self.add_output(f"[deckanvil] {self._where(mj)}：{a} vs {b}　{score}")
        new = t.advance()
        if t.finished:
            self.job.events_done += 1
            self.save(force=True)
        return self._submit(pool, t, new)


def deck_themes(paths: list[Path | None], counts: list[int]) -> list[dict]:
    """把參賽牌組依主牌相似度分成主題（見 themes.py）。讀不到的牌表自己一個主題。"""
    decks = []
    for p in paths:
        try:
            decks.append(parse_deck(p) if p else None)
        except (OSError, ValueError):
            decks.append(None)
    return group_themes(decks, counts)


def new_job(cfg: TourneyConfig, job_id: str, stamp: str) -> TourneyJob:
    folder = f"{KIND}-{stamp}-{job_id}"
    total = expected_matches(cfg.players, cfg.swiss_rounds, cfg.top_cut) * cfg.events
    procs = max(1, min(cfg.parallel, total))
    return TourneyJob(job_id, folder, cfg.events, total, cfg.seed, procs, llm=cfg.llm)


def run_job(runner: TourneyRunner) -> None:
    """在背景執行緒跑：結果和錯誤都寫在 job 上給網頁看。"""
    job = runner.job
    try:
        runner.run()
        job.status = "done"
        if runner.cancel.is_set():
            job.message = f"已停止，保留打完的 {job.events_done} 屆"
        else:
            job.message = f"完成 {job.events_done} 屆，共 {job.done} 場比賽、{job.games} 局"
        warnings = runner.state(final=True)["warnings"]
        job.warning = "；".join(warnings[:3]) + (f"…等 {len(warnings)} 則" if len(warnings) > 3 else "") if warnings else None
    except Exception as e:  # noqa: BLE001 — 錯誤要回報給網頁
        import traceback

        runner.error = str(e)
        job.status = "error"
        job.message = str(e)
        runner.add_output(*traceback.format_exc().splitlines())
        try:
            runner.save(final=True)
        except OSError:
            pass


# ---------------------------------------------------------------- 讀存檔

_cache: dict[str, tuple[tuple, dict]] = {}
_cache_lock = threading.Lock()


def _usable(data: dict) -> bool:
    """歷史清單用得到的欄位型別對不對。店家賽可能是別人給的，一個壞掉不能讓整頁打不開。"""
    decks, summary = data.get("decks", []), data.get("summary") or {}
    return (isinstance(decks, list) and isinstance(summary, dict) and isinstance(data.get("config") or {}, dict)
            and all(isinstance(d, dict) and isinstance(d.get("name"), str) and isinstance(d.get("count"), int) for d in decks)
            and isinstance(summary.get("me") or {}, dict)
            and isinstance(data.get("created") or "", str))


def read_tournament(d: Path) -> dict | None:
    """讀 tournament.json（沒變就用快取）。不是店家賽資料夾回傳 None。"""
    f = d / "tournament.json"
    try:
        st = f.stat()
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    key = str(f)
    with _cache_lock:
        hit = _cache.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("kind") != KIND or not _usable(data):
        return None
    data["id"] = d.name
    with _cache_lock:
        _cache[key] = (sig, data)
    return data


def history_item(data: dict) -> dict:
    """歷史清單的一筆：不含每一屆的配對。"""
    s = data.get("summary") or {}
    me = s.get("me")
    cfg = data.get("config") or {}
    return {
        "id": data["id"], "created": data.get("created"), "finished": data.get("finished"),
        "cancelled": data.get("cancelled"), "running": data.get("running"), "error": data.get("error"),
        "players": cfg.get("players"), "swiss_rounds": cfg.get("swiss_rounds"), "top_cut": cfg.get("top_cut"),
        "events": cfg.get("events"), "events_done": s.get("events", 0), "sideboard": cfg.get("sideboard"),
        "search": cfg.get("search"),
        "decks": [{"name": d["name"], "count": d["count"]} for d in data.get("decks", [])],
        "me": {k: me.get(k) for k in ("deck", "deck_name", "avg_place", "top_cut", "champion")} if me else None,
    }


def list_tournaments(results: Path) -> list[dict]:
    if not results.is_dir():
        return []
    out = []
    for d in results.iterdir():
        if d.name.startswith(f"{KIND}-") and d.is_dir() and (data := read_tournament(d)) is not None:
            out.append(history_item(data))
    return sorted(out, key=lambda x: x.get("created") or "", reverse=True)


def job_dict(job: TourneyJob) -> dict:
    return asdict(job)
