"""店家賽的執行：每場 BO3 交給 Forge（ReplayRecorder --serve），配對和計分交給 deckanvil.tournament。

存檔在 results/tournament-<時間>-<工作>/：
  tournament.json        設定、參賽者、每一屆的配對和結果、很多屆的彙整
  decks/                 這次用的牌表副本
  matches/e01-r1-m01/    每場比賽一個資料夾，格式跟對打頁錄的回放一樣（run.json、games/、decks/），
                         結果 id 是「tournament-…~e01-r1-m01」，回放頁可以直接開（見 runs.nested_parts）
  tournament.log         Forge 的輸出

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

from .. import schemas
from ..environment import environment
from ..fileio import write_atomic
from ..deck import parse_deck
from ..forge import (ForgeEnv, Matchup, _ENCODING_ARGS, _install_deck, forge_card_index, prepare_card_loading,
                     unsupported_cards, write_summary)
from ..scryfall import CardDB
from ..themes import group_themes
from ..tournament import Pairing, Result, Tournament, event_rows, expected_matches, stage_label, summarize
from . import recorder
from .runs import NESTED_SEP

PREFIX = "DECKANVIL "  # ReplayRecorder --serve 在 stdout 印的訊息
KIND = "tournament"
GAME_TIMEOUT = 120  # 每局的上限（秒），跟對打頁一樣；超過算平手
SWISS_GAMES = 3  # 瑞士輪：三戰兩勝，最多三局（逾時的局算平手）
PLAYOFF_GAMES = 5  # 決賽圈不能平手：逾時的局重打，最多五局；還是分不出來就高種子晉級
SAVE_SECONDS = 2.0  # tournament.json 最多每幾秒寫一次（每一屆打完一定寫）
MAX_OUTPUT_LINES = 300

# Forge 的人格（res/ai/*.ai）：顯示用的中文名稱，也是選單的順序；不在這裡的照檔名排在後面
AI_LABELS = {"Default": "預設", "Cautious": "謹慎", "Reckless": "莽撞", "Experimental": "實驗", "Hard": "困難",
             "Hardest": "最難"}
DEFAULT_AI = "Default"


def ai_profiles(env: ForgeEnv) -> list[str]:
    """Forge 有哪些人格（res/ai 裡的 .ai 檔名）。找不到 Forge 時只有 Default。"""
    try:
        names = {p.stem for p in (env.forge_dir / "res" / "ai").glob("*.ai") if p.is_file()}
    except OSError:
        names = set()
    if not names:
        return [DEFAULT_AI]
    known = [n for n in AI_LABELS if n in names]
    return known + sorted(names - set(known))


@dataclass
class TourneyConfig:
    decks: list[tuple[str, Path]]  # 用到的牌組 (路徑 decks/x.txt, 實際檔案)，不重複，依第一次出現的順序
    lineup: list[tuple[int, str]]  # 每個參賽者 (decks 的索引, 人格)；第一個是「我」
    swiss_rounds: int
    top_cut: int
    events: int
    sideboard: bool
    seed: int
    parallel: int = 3
    timeout: int = GAME_TIMEOUT

    @classmethod
    def build(cls, players: list[tuple[str, Path, str]], *args, **kw) -> TourneyConfig:
        """players：每個參賽者 (牌組路徑, 實際檔案, 人格)，第一個是「我」。"""
        decks: list[tuple[str, Path]] = []
        index: dict[str, int] = {}
        lineup = []
        for rel, path, ai in players:
            if rel not in index:
                index[rel] = len(decks)
                decks.append((rel, path))
            lineup.append((index[rel], ai))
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
        for d, _ in self.lineup:
            out[d] += 1
        return out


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
    ai: tuple[str, str] = (DEFAULT_AI, DEFAULT_AI)  # 雙方的人格
    attempts: int = 0
    # 主執行緒處理完這場（新解鎖的比賽都送進佇列）才 set；Forge 等它才拿下一場，免得先拿到後面的屆
    handled: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)

    def payload(self, timeout: int) -> dict:
        return {"id": self.folder, "decks": [str(d) for d in self.decks], "out": str((self.out_dir / "games").resolve()),
                "seed": self.seed, "maxGames": self.max_games, "winsNeeded": 2, "sideboard": self.sideboard,
                "first": self.first, "timeout": timeout, "ai": list(self.ai)}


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
    if not (env.forge_dir / "forge.profile.properties").exists():
        env.write_profile()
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
    ("fatal", 第幾個, 原因)。Forge 打到一半結束時，那場重打一次；還是不行就回報錯誤（算平手）。"""

    def __init__(self, env: ForgeEnv, classes: Path, workers: int, inbox: queue.Queue, timeout: int) -> None:
        self.env = env
        self.classes = classes
        self.inbox = inbox
        self.timeout = timeout
        self.jobs: queue.PriorityQueue = queue.PriorityQueue()
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.procs: list[subprocess.Popen | None] = [None] * workers
        self.counter = itertools.count()
        self.threads = [threading.Thread(target=self._work, args=(i,), daemon=True) for i in range(workers)]
        for t in self.threads:
            t.start()

    def command(self) -> list[str]:
        cp = os.pathsep.join([str(self.env.jar.resolve()), str(self.classes.resolve())])
        return [self.env.java, f"-Xmx{self.env.xmx}", *_ENCODING_ARGS, *self.env.jvm_args(), "-cp", cp,
                recorder.MAIN_CLASS, "--serve"]

    def submit(self, job: MatchJob, priority: tuple) -> None:
        self.jobs.put((priority, next(self.counter), job))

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
        proc = subprocess.Popen(self.command(), cwd=self.env.forge_dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
        try:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(job.payload(self.timeout), ensure_ascii=False) + "\n")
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

    def _work(self, i: int) -> None:
        proc = None
        try:
            while not self.closed.is_set():
                try:
                    _, _, job = self.jobs.get(timeout=0.3)
                except queue.Empty:
                    continue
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
                if msg is not None:
                    self.inbox.put(("match", job, msg))
                    self.wait_handled(job)
                    continue
                proc = None
                if self.closed.is_set():
                    break
                job.attempts += 1
                if job.attempts < 2:  # 打到一半 Forge 結束：清掉這場打過的局，重打一次
                    shutil.rmtree(job.out_dir / "games", ignore_errors=True)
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
                 prepare_fn: Callable | None = None, pool_factory: Callable | None = None) -> None:
        self.env, self.db, self.out_dir, self.cfg, self.job = env, db, out_dir, cfg, job
        self.cache_dir, self.cancel = cache_dir, cancel
        self.prepare_fn, self.pool_factory = prepare_fn, pool_factory
        self.created = dt.datetime.now().isoformat(timespec="seconds")
        self.environment = environment(env)
        self.decks: list[dict] = []
        self.entrants: list[dict] = []
        self.themes: list[dict] = []
        self.events: list[Tournament] = []
        self.dck: list[Path] = []
        self.games: dict[str, list[dict]] = {}  # 比賽資料夾 → 打完的局
        self.warnings: list[str] = []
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
        for k, (d, ai) in enumerate(cfg.lineup):  # 第一個是「我」，其他人照順序叫玩家 2、玩家 3…
            self.entrants.append({"name": "我" if k == 0 else f"玩家 {k + 1}", "deck": d, "me": k == 0, "ai": ai})
        self.themes = deck_themes([self.out_dir / x["snapshot"] for x in self.decks], counts)
        self.events = [Tournament(k + 1, cfg.players, cfg.swiss_rounds, cfg.top_cut, event_seed(cfg.seed, k))
                       for k in range(cfg.events)]
        return prepared

    # ---------------------------------------------------------------- 存檔

    def state(self, final: bool) -> dict:
        cfg = self.cfg
        return {
            "schema": schemas.TOURNAMENT, "kind": KIND, "version": 1, "created": self.created,
            "environment": self.environment, "finished": final and not self.cancel.is_set()
            and self.error is None, "cancelled": self.cancel.is_set(), "running": not final, "error": self.error,
            "config": {"players": cfg.players, "swiss_rounds": cfg.swiss_rounds, "top_cut": cfg.top_cut,
                       "events": cfg.events, "sideboard": cfg.sideboard, "seed": cfg.seed, "parallel": cfg.parallel,
                       "me": cfg.me, "entries": [{"deck": rel, "count": n} for (rel, _), n in zip(cfg.decks, cfg.counts())],
                       "lineup": [{"deck": cfg.decks[d][0], "ai": ai} for d, ai in cfg.lineup]},
            "decks": self.decks, "entrants": self.entrants, "themes": self.themes,
            "events": [dict(t.to_json(), rows=event_rows(t, self.entrants) if t.swiss or t.playoff else [])
                       for t in self.events],
            "summary": summarize(self.entrants, self.decks, self.events),
            "matches_done": self.job.done, "matches_total": self.job.total, "games": self.job.games,
            "warnings": self.warnings + ([f"Forge 找不到 {'、'.join(sorted(self.missing))}，"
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
        write_atomic(job.out_dir / "run.json", json.dumps({
            "schema": schemas.RUN, "kind": "replay", "created": dt.datetime.now().isoformat(timespec="seconds"),
            "deck": names[0], "opponent": names[1],
            "deck_files": [d["file"] for d in decks], "deck_snapshots": [f"decks/{s}-{Path(d['file']).name}"
                                                                         for s, d in enumerate(decks)],
            "seed": job.seed, "pilots": {"0": "Forge AI", "1": "Forge AI"}, "decisions": None,
            "environment": self.environment,
            "finished": True, "cancelled": False, "error": error,
            "tournament": {"id": self.out_dir.name, "event": job.event + 1, "match": p.id, "stage": p.stage,
                           "round": p.round, "players": [self.entrants[a]["name"], self.entrants[b]["name"]],
                           "ai": list(job.ai), "seeds": p.seeds, "sideboard": job.sideboard},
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
                           (self.entrants[p.players[0]]["ai"], self.entrants[p.players[1]]["ai"]))
            stage_round = t.swiss_rounds + p.round if playoff else p.round
            pool.submit(job, (k, stage_round, order))
        return len(pairings)

    def _where(self, job: MatchJob) -> str:
        t = self.events[job.event]
        return f"第 {job.event + 1} 屆{stage_label(t, t.pairing(job.pairing))}"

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
        with (self.out_dir / "tournament.log").open("w", encoding="utf-8") as log:
            pool = (self.pool_factory or ForgePool)(self.env, prepared.classes, job.processes, inbox, cfg.timeout)
            try:
                outstanding = sum(self._submit(pool, t, t.advance()) for t in self.events)
                while outstanding and not self.cancel.is_set():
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
        self.save(final=True)

    def _finish(self, pool, mj: MatchJob, msg: dict, log) -> int:
        """一場打完：記結果、寫比賽資料夾；這一屆這一輪都打完了就排下一輪。回傳新排進去幾場。"""
        t = self.events[mj.event]
        p = t.pairing(mj.pairing)
        games = self.games.get(mj.folder, [])
        wins = (sum(g["winner"] == 0 for g in games), sum(g["winner"] == 1 for g in games))
        draws = sum(g["winner"] not in (0, 1) for g in games)
        error = msg.get("error")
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


def deck_themes(paths: list[Path], counts: list[int]) -> list[dict]:
    """把參賽牌組依主牌相似度分成主題（見 themes.py）。讀不到的牌表自己一個主題。"""
    decks = []
    for p in paths:
        try:
            decks.append(parse_deck(p))
        except (OSError, ValueError):
            decks.append(None)
    return group_themes(decks, counts)


def new_job(cfg: TourneyConfig, job_id: str, stamp: str) -> TourneyJob:
    folder = f"{KIND}-{stamp}-{job_id}"
    total = expected_matches(cfg.players, cfg.swiss_rounds, cfg.top_cut) * cfg.events
    procs = max(1, min(cfg.parallel, total))
    return TourneyJob(job_id, folder, cfg.events, total, cfg.seed, procs)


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
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("kind") != KIND:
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
