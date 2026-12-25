"""deckanvil branch：從錄好的對局中途分支，每種打法各打完很多次，回報每一次的勝負（docs/branch.md，需求 C1）。

給訓練專案用對局結果當老師：同一個局面，把幾種打法各往下打很多次，贏得多的拿來教模型。DeckAnvil 只負責重打、
重新發牌、打完、回報；選局面、產生候選、算勝率都在訓練專案。

每一次：從開局用同一個種子、錄下的答案重打到那一題（Java 端逐題核對請求跟紀錄的 obs 一樣），重新發那個座位看不到的牌，
套用候選打法，之後雙方都交給 Forge AI 打完。同一題第 k 次發牌的種子只跟（種子、那一題的 obs、k）有關，
所以每個候選用的是同一批發牌，結果也跟平行數、執行順序無關。

Python 用法：
    job = branch.parse_job({"schema": "deckanvil-branch-job/1", "seed": 1, "deals": 60, "questions": [...]})
    state = branch.run_branch(job, env, db=CardDB())
    for row in branch.read_playouts(job.out): ...
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import queue
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .programs import command
from . import schemas
from .deck import parse_deck
from .environment import environment
from .fileio import write_atomic
from .forge import (ForgeEnv, _ENCODING_ARGS, check_deck, forge_card_index, forge_name, prepare_card_loading,
                    to_dck_text)
from .pilot import records
from .pilot.bridge import run_id
from .rollout import JobError, _int, _safe_name, read_json
from .scryfall import CardDB
from .viewer import recorder

TIMEOUT = 120  # 每一次（含重打前半局）的上限秒數
MAX_CRASHES = 2  # 同一次打到一半 Forge 當掉這麼多次，就記成失敗、不再試
SAVE_SECONDS = 10.0  # branch.json 最多每幾秒更新一次（playouts.jsonl 是每打完一次就寫）
SPECIAL = ("recorded", "forge")
FORGE_ANSWER = {"delegate": True}
ANSWER_KEYS = {"action", "pay", "targets", "modes", "x"}
_JOB_KEYS = {"schema", "seed", "deals", "parallel", "timeout", "out", "questions"}
_QUESTION_KEYS = {"key", "run", "game", "seat", "id", "candidates"}


@dataclass
class Question:
    key: str
    run: Path
    game: int
    seat: int
    id: int
    candidates: dict[str, dict | None]  # 名稱 → 答案；None 是 recorded，讀到紀錄才知道
    # 下面的讀紀錄之後才有
    reason: str | None = None  # 不能用的原因代號
    detail: str | None = None
    target: int = -1  # 這一題在那一局的紀錄裡是第幾筆
    fingerprint: str = ""  # obs 的雜湊，發牌種子用
    info: dict[str, Any] = field(default_factory=dict)

    def unusable(self, reason: str, detail: str) -> None:
        if self.reason is None:
            self.reason, self.detail = reason, detail


@dataclass
class BranchJob:
    seed: int
    deals: int
    parallel: int
    timeout: int
    out: Path
    questions: list[Question]


def _candidates(raw: Any, where: str) -> dict[str, dict | None]:
    if not isinstance(raw, list) or not raw:
        raise JobError(f"{where}的 candidates 要是清單，至少一個候選打法")
    out: dict[str, dict | None] = {}
    n = 0
    for c in raw:
        if isinstance(c, str):
            if c not in SPECIAL:
                raise JobError(f"{where}：不認得的候選 {c!r}（字串只能是 recorded 或 forge）")
            name, answer = c, None if c == "recorded" else dict(FORGE_ANSWER)
        elif isinstance(c, dict):
            n += 1
            name = c.get("name") or f"c{n}"
            answer = {k: v for k, v in c.items() if k != "name" and v is not None}
            if not isinstance(name, str) or name in SPECIAL:
                raise JobError(f"{where}：候選的名稱不能是 {name!r}")
            unknown = sorted(set(answer) - ANSWER_KEYS)
            if unknown:
                raise JobError(f"{where}的候選 {name} 有不認得的欄位：{'、'.join(unknown)}")
            if not isinstance(answer.get("action"), str):
                raise JobError(f"{where}的候選 {name} 缺少 action")
        else:
            raise JobError(f"{where}的候選要是 recorded、forge 或答案物件（現在是 {c!r}）")
        if name in out:
            raise JobError(f"{where}：候選名稱 {name} 重複")
        out[name] = answer
    out.setdefault("forge", dict(FORGE_ANSWER))  # 「贏過代打的一方」這個保證要有它才成立
    return out


def find_run(run: str, root: Path = Path(".")) -> Path:
    """結果資料夾的路徑，或結果 id（例如 eval-trained-base~m01，跟網頁的結果列表一樣）。"""
    path = root / run
    if path.is_dir():
        return path
    parent, sep, child = run.partition("~")
    nested = root / "results" / parent / "matches" / child if sep else root / "results" / run
    if nested.is_dir():
        return nested
    raise JobError(f"找不到結果資料夾 {run}")


def load_job(path: Path, root: Path = Path("."), **overrides: Any) -> BranchJob:
    """讀任務檔；overrides（seed、deals、parallel、out）蓋過檔案裡的。"""
    raw = read_json(path, "任務檔") | {k: v for k, v in overrides.items() if v is not None}
    return parse_job(raw, root, path.stem)


def parse_job(raw: dict, root: Path = Path("."), name: str = "job") -> BranchJob:
    """檢查任務內容。name 只用來決定預設的 out（results/branch-<name>-s<種子>）。"""
    if not isinstance(raw, dict) or raw.get("schema") != schemas.BRANCH_JOB:
        raise JobError(f"任務檔的 schema 要是 {schemas.BRANCH_JOB}")
    unknown = sorted(set(raw) - _JOB_KEYS)
    if unknown:
        raise JobError(f"任務檔有不認得的欄位：{'、'.join(unknown)}")
    for key in ("seed", "deals"):
        if raw.get(key) is None:
            raise JobError(f"任務檔缺少 {key}")
    qs = raw.get("questions")
    if not isinstance(qs, list) or not qs:
        raise JobError("任務檔至少要有一題（questions）")
    questions: list[Question] = []
    for i, q in enumerate(qs, 1):
        where = f"第 {i} 題"
        if not isinstance(q, dict) or set(q) - _QUESTION_KEYS:
            raise JobError(f"{where}要是物件，欄位只能有 {'、'.join(sorted(_QUESTION_KEYS))}")
        if not isinstance(q.get("run"), str):
            raise JobError(f"{where}缺少 run（結果資料夾）")
        for k in ("game", "seat", "id"):
            if isinstance(q.get(k), bool) or not isinstance(q.get(k), int):
                raise JobError(f"{where}的 {k} 要是整數")
        run = find_run(q["run"], root)
        key = q.get("key") or f"{run_id(run)}/g{q['game']}/s{q['seat']}/d{q['id']}"
        if not isinstance(key, str):
            raise JobError(f"{where}的 key 要是字串")
        questions.append(Question(key, run, q["game"], q["seat"], q["id"], _candidates(q.get("candidates"), where)))
    twice = [k for k, n in Counter(q.key for q in questions).items() if n > 1]
    if twice:
        raise JobError(f"題目重複：{'、'.join(twice[:5])}（同一題請把候選寫在一起，或用 key 取不同的名稱）")
    seed = _int(raw, "seed", None, 0) or 0
    # 預設的資料夾帶種子：換種子重測時自然寫到另一個資料夾，不會跟上一次的混在一起
    out = root / raw["out"] if raw.get("out") else root / "results" / f"branch-{_safe_name(name)}-s{seed}"
    return BranchJob(seed, _int(raw, "deals", None, 1) or 1, _int(raw, "parallel", 1, 1) or 1,
                     _int(raw, "timeout", TIMEOUT, 10) or TIMEOUT, out, questions)


# ---------------------------------------------------------------------- 讀紀錄


@dataclass
class SourceGame:
    """一局錄好的對局：重打要用的東西，和原本的結果。"""

    run: Path
    game: int
    meta: dict
    decisions: list[dict]
    stops: dict[int, str]
    result: dict  # 原本的勝負（run.json 那一局）
    decks: list[str] = field(default_factory=list)  # 這次寫好的 .dck

    @property
    def key(self) -> str:
        return f"{run_id(self.run)}/g{self.game}"

    def payload(self, upto: int | None = None) -> dict:
        """送給 Java 的部分；upto 是只要送到第幾筆紀錄（含）。"""
        ds = self.decisions if upto is None else self.decisions[: upto + 1]
        return {"decks": self.decks, "seed": self.meta["seed"], "game": self.game,
                "agents": [{"seat": s, "stops": x} for s, x in sorted(self.stops.items())],
                "records": [{"obs": d["obs"], "answer": d["answer"], "status": d.get("status")} for d in ds]}


def _obs_hash(obs: dict) -> str:
    clean = {k: v for k, v in obs.items() if k != "id"}
    return hashlib.sha256(json.dumps(clean, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def deal_seed(seed: int, fingerprint: str, deal: int) -> int:
    """第 deal 次發牌的種子：只跟整批的種子、那一題的 obs、第幾次有關。53 位元，任何 JSON 工具讀了都不會失真。"""
    return int.from_bytes(hashlib.sha256(f"{seed}|{fingerprint}|{deal}".encode()).digest()[:8], "big") >> 11


def read_source(run: Path, game: int) -> SourceGame:
    """讀一局的紀錄；缺東西就丟 JobError，訊息是原因。"""
    try:
        meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
        rec = records.read_game(records.record_path(run, game))
    except (OSError, ValueError) as e:
        raise JobError(f"讀不到第 {game} 局的紀錄：{e}") from None
    if meta.get("seed") is None:
        raise JobError("run.json 沒有亂數種子，不能重打")
    result = next((g for g in meta.get("games") or [] if g.get("index") == game), None)
    if result is None:
        raise JobError(f"run.json 沒有第 {game} 局的結果")
    stops = {s: ",".join(x["pilot"].get("stops") or []) for s, x in rec["starts"].items()}
    return SourceGame(run, game, meta, rec["decisions"], stops, result)


def locate(q: Question, src: SourceGame) -> None:
    """在紀錄裡找到那一題；不支援的記下原因。"""
    mine = [(i, d) for i, d in enumerate(src.decisions) if d["seat"] == q.seat and d["id"] == q.id]
    if not mine:
        q.unusable("not_found", f"這一局的座位 {q.seat} 沒有 id 是 {q.id} 的決策")
        return
    q.target = mine[0][0]
    obs, last = mine[0][1]["obs"], mine[-1][1]
    q.fingerprint = _obs_hash(obs)
    state = obs.get("state") or {}
    # 模型的答案不合法、逾時，最後是 Forge AI 代打的：recorded 就跟 forge 一樣
    by_forge = last.get("status") not in ("ok", None) or bool((last.get("answer") or {}).get("delegate"))
    q.info = {"turn": state.get("turn"), "phase": state.get("phase"), "active": state.get("active"),
              "recorded_by_forge": by_forge}
    if "recorded" in q.candidates:
        # 付款由程式補正過的（pay_fixed），真的打出去的是補過的明細，不是模型寫的
        answer = {**last["answer"], **({"pay": last["pay_fixed"]["pay"]} if last.get("pay_fixed") else {})}
        q.candidates["recorded"] = (dict(FORGE_ANSWER) if by_forge else
                                    {k: v for k, v in answer.items() if k in ANSWER_KEYS and v is not None})
    if obs.get("kind") != "priority":
        q.unusable("unsupported_kind", f"目前只支援出牌的決策（priority），這一題是 {obs.get('kind')}")
    elif state.get("stack"):
        q.unusable("stack_not_empty", "堆疊上有東西的決策目前不支援")


# ---------------------------------------------------------------------- Forge 行程


class _Worker(threading.Thread):
    """一個 Forge 行程，從佇列一份一份拿工作。行程死了就重開，沒做完的部分接著做。"""

    def __init__(self, n: int, cmd: list[str], cwd: Path, log: Path, jobs: queue.Queue, stop: threading.Event,
                 on_message: Callable[[dict], None]):
        super().__init__(name=f"branch-{n}", daemon=True)
        self.cmd, self.cwd, self.log_path = cmd, cwd, log
        self.jobs, self.stop_event, self.on_message = jobs, stop, on_message
        self.proc: subprocess.Popen | None = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            with self.log_path.open("a", encoding="utf-8") as self._log:
                while not self.stop_event.is_set():
                    try:
                        build = self.jobs.get_nowait()
                    except queue.Empty:
                        break
                    self._do(build())
                if self.proc is not None and not self.stop_event.is_set():
                    self.proc.stdin.close()  # Java 讀到結尾就自己結束
                    self.proc.wait(timeout=30)
        except BaseException as e:  # noqa: BLE001 — 交給主執行緒丟出去
            if not self.stop_event.is_set():
                self.error = e
                self.stop_event.set()
        finally:
            self.kill()

    def kill(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()

    def _open(self) -> None:
        self.proc = subprocess.Popen(command(self.cmd), cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self._log, text=True, encoding="utf-8", errors="replace")
        if self._read() is None:
            raise RuntimeError(f"Forge 啟動失敗，請看 {self.log_path}")

    def _read(self) -> dict | None:
        """下一則訊息；行程結束是 None。"""
        for line in self.proc.stdout:
            if line.startswith("DECKANVIL "):
                return json.loads(line[len("DECKANVIL "):])
            self._log.write(line)
        self.proc.wait()
        return None

    def _do(self, job: dict) -> None:
        """做完一份工作：檢查（沒有 tasks）或好幾次往下打（tasks）。"""
        check = "tasks" not in job
        left = [None] if check else list(job["tasks"])  # 還沒收到結果的
        crashes = 0
        while left and not self.stop_event.is_set():
            if self.proc is None:
                self._open()
            try:
                self.proc.stdin.write(json.dumps(job if check else dict(job, tasks=left), ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except OSError:
                pass  # 行程已經死了，下面讀不到東西就會重開
            timed_out = False
            while (m := self._read()) is not None and m["type"] != "done":
                left.pop(0)
                crashes = 0
                timed_out = m["status"] == "timeout"
                self.on_message(m)
            if m is not None:
                return
            self.proc = None
            if timed_out or self.stop_event.is_set():
                continue  # 逾時後 Java 會自己結束，剩下的用新的行程打
            crashes += 1
            if crashes >= MAX_CRASHES and left:
                t, crashes = left.pop(0), 0
                self.on_message({"type": "check" if check else "playout", "id": job["id"], "status": "crashed",
                                 "reason": f"Forge 行程異常結束，請看 {self.log_path.name}",
                                 **({} if check else {"candidate": t["candidate"], "deal": t["deal"]})})


def _run_jobs(jobs: list[Callable[[], dict]], parallel: int, cmd: list[str], cwd: Path, out: Path,
              on_message: Callable[[dict], None]) -> None:
    """jobs 是「呼叫才組出工作內容」的函式：每份都帶著前半局的紀錄，幾萬份先組好會塞滿記憶體。"""
    if not jobs:
        return
    q: queue.Queue = queue.Queue()
    for j in jobs:
        q.put(j)
    stop = threading.Event()
    workers = [_Worker(n, cmd, cwd, out / f"forge-{n}.txt", q, stop, on_message)
               for n in range(1, min(parallel, len(jobs)) + 1)]
    for w in workers:
        w.start()
    try:
        while any(w.is_alive() for w in workers):
            for w in workers:
                w.join(0.2)  # 有逾時，Windows 上按 Ctrl+C 才收得到
            if stop.is_set():  # 有一個出錯，其他的也停
                for w in workers:
                    w.kill()
    except BaseException:
        stop.set()
        for w in workers:
            w.kill()
        for w in workers:
            w.join(5)
        raise
    for w in workers:
        if w.error:
            raise w.error


# ---------------------------------------------------------------------- 主流程


def read_playouts(out: Path) -> Iterator[dict]:
    """playouts.jsonl 的每一行；最後一行寫到一半（程式被強制關掉）就略過。"""
    path = out / "playouts.jsonl"
    if not path.exists():
        return
    with path.open(encoding="utf-8", newline="\n") as f:
        for line in f:
            if line.endswith("\n"):
                yield json.loads(line)


def _drop_partial_line(path: Path) -> None:
    """上次寫到一半的最後一行切掉，不然接著寫會變成壞掉的一行。"""
    if path.exists() and (data := path.read_bytes()) and not data.endswith(b"\n"):
        write_atomic(path, data[: data.rfind(b"\n") + 1])


def _check_resume(prev: dict, job: BranchJob, engine: str) -> None:
    if prev.get("schema") != schemas.BRANCH:
        raise JobError(f"{job.out} 不是分支重跑的結果資料夾，請換一個 out")
    problems = []
    if prev.get("seed") != job.seed:
        problems.append(f"種子不一樣（上次 {prev.get('seed')}，這次 {job.seed}）")
    if prev.get("engine") != engine:
        problems.append("Forge 或 DeckAnvil 的 Java 程式換過版本")
    if prev.get("timeout") != job.timeout:
        problems.append(f"逾時秒數不一樣（上次 {prev.get('timeout')}，這次 {job.timeout}）")
    if (prev.get("deals") or 0) > job.deals:
        problems.append(f"deals 不能減少（上次 {prev.get('deals')}，這次 {job.deals}）")
    new = {q.key: q for q in job.questions}
    for o in prev.get("questions") or []:
        q = new.get(o["key"])
        if q is None:
            problems.append(f"少了上次的題目 {o['key']}")
        elif o.get("fingerprint") != q.fingerprint:
            problems.append(f"{q.key} 的紀錄內容改過了")
        else:
            problems += [f"{q.key} 的候選 {n} 改過或不見了" for n, a in o["candidates"].items()
                         if n not in q.candidates or q.candidates[n] != a]
    if problems:
        raise JobError(f"任務跟 {job.out} 上次跑的不一樣，不能接著跑：" + "；".join(problems[:5])
                       + "。要用新的設定請換一個 out（題目、候選、deals 可以增加）")


def _write_decks(src: SourceGame, folder: Path, db: CardDB, index: dict[str, list[str]]) -> list[str]:
    """用當時的牌表（結果資料夾裡的副本）寫出 .dck。放在自己的資料夾，不會跟同時在跑的對局互相覆蓋。"""
    snapshots = src.meta.get("deck_snapshots")
    if not snapshots or len(snapshots) != 2:
        raise JobError("run.json 沒有當時的牌表副本（deck_snapshots）")
    files = []
    for rel, name in zip(snapshots, (src.meta.get("deck"), src.meta.get("opponent"))):
        try:
            deck = parse_deck(src.run / rel)
        except (OSError, ValueError) as e:
            raise JobError(f"讀不到當時的牌表 {rel}：{e}") from None
        deck.name = name or deck.name  # 玩家名稱用它組成，會出現在 log 裡，要跟當時一樣
        db.ensure(e.name for e in deck.main + deck.sideboard)
        missing, _ = check_deck([forge_name(db.get(e.name)) for e in deck.main], index)
        if missing:
            raise JobError("這個版本的 Forge 沒有這些牌：" + "、".join(missing))
        text = to_dck_text(deck, rename=lambda n: forge_name(db.get(n)))
        file = folder / f"{hashlib.sha1(text.encode()).hexdigest()[:12]}.dck"
        if not file.exists():
            write_atomic(file, text)
        files.append(str(file.resolve()))
    return files


def _command(env: ForgeEnv, classes: Path) -> list[str]:
    return [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(), *recorder.REPEATABLE_JVM_ARGS,
            "-cp", os.pathsep.join([str(env.jar.resolve()), str(classes.resolve())]), "BranchRunner"]


def run_branch(job: BranchJob, env: ForgeEnv, *, db: CardDB, cache_dir: Path = recorder.DEFAULT_CACHE,
               javac: str | None = None, log: Callable[[str], None] = print) -> dict:
    """跑完整個任務，回傳 branch.json 的內容。再執行一次同一個任務會接著跑，打過的不會重打。"""
    env.ensure_profile()
    sources: dict[tuple[Path, int], SourceGame] = {}
    failed: dict[tuple[Path, int], str] = {}
    for q in job.questions:
        g = (q.run, q.game)
        if g not in sources and g not in failed:
            try:
                sources[g] = read_source(*g)
            except JobError as e:
                failed[g] = str(e)
        if g in failed:
            q.unusable("no_record", failed[g])
        else:
            locate(q, sources[g])

    engine = recorder.recorder_key(env)
    path = job.out / "branch.json"
    prev = read_json(path, "上次的結果") if path.exists() else {}
    if prev:
        _check_resume(prev, job, engine)
    elif job.out.exists() and any(job.out.iterdir()):
        raise JobError(f"{job.out} 已經有別的東西，請換一個 out")
    job.out.mkdir(parents=True, exist_ok=True)

    for o in prev.get("questions") or []:
        q = next(q for q in job.questions if q.key == o["key"])
        q.info.update({k: o[k] for k in ("kept", "warnings") if k in o})
    checks: dict[str, dict] = dict(prev.get("games") or {})
    _drop_partial_line(job.out / "playouts.jsonl")
    rows = {(r["question"], r["candidate"], r["deal"]): r for r in read_playouts(job.out)}
    timing: list[dict] = list(prev.get("timing") or [])
    created = prev.get("created") or dt.datetime.now().isoformat(timespec="seconds")
    env_info = environment(env)

    def save(status: str) -> dict:
        state = {
            "schema": schemas.BRANCH, "created": created, "updated": dt.datetime.now().isoformat(timespec="seconds"),
            "status": status, "seed": job.seed, "deals": job.deals, "timeout": job.timeout, "engine": engine,
            "environment": env_info,
            "playouts_total": sum(len(q.candidates) for q in job.questions if q.reason is None) * job.deals,
            "playouts_done": len(rows), "playout_status": dict(Counter(r["status"] for r in rows.values())),
            "timing": timing, "games": checks,
            "questions": [{
                "key": q.key, "run": q.run.as_posix(), "game": q.game, "seat": q.seat, "id": q.id,
                "status": "ok" if q.reason is None else "unusable", "reason": q.reason, "detail": q.detail,
                "fingerprint": q.fingerprint, "candidates": q.candidates, **q.info} for q in job.questions],
        }
        write_atomic(path, json.dumps(state, ensure_ascii=False, indent=1))
        return state

    index = forge_card_index(env, cache_dir)
    for g, src in sources.items():
        mine = [q for q in job.questions if (q.run, q.game) == g and q.reason is None]
        if mine:
            try:
                src.decks = _write_decks(src, job.out / "decks", db, index)
            except JobError as e:
                for q in mine:
                    q.unusable("bad_deck", str(e))
    save("running")

    cmd = _command(env, recorder.build_recorder(env, cache_dir / "forge-events", javac))
    dcks = sorted((job.out / "decks").glob("*.dck"))
    if dcks:
        prepare_card_loading(env, dcks, log=log)
    lock = threading.Lock()  # 保護 checks、rows、題目的 info 和寫檔：每個 Forge 行程各有一條執行緒

    # 第一步：每一局先照紀錄打完整局，看能不能重打、從哪一題開始不同、結果跟原局一不一樣
    need = {(q.run, q.game) for q in job.questions if q.reason is None}
    todo = {src.key: src for g, src in sources.items() if g in need and src.key not in checks}

    def on_check(m: dict) -> None:
        src = todo[m["id"]]
        c = {k: m.get(k) for k in ("status", "reason", "at", "winner", "turns", "ms")}
        c["recorded_winner"], c["recorded_turns"] = src.result.get("winner"), src.result.get("turns")
        c["same_result"] = c["status"] == "ok" and (c["winner"], c["turns"]) == (c["recorded_winner"], c["recorded_turns"])
        with lock:
            checks[m["id"]] = c
            if c["status"] != "ok":
                log(f"{m['id']}：" + (f"第 {c['at']} 題起跟紀錄不同" if c["at"] is not None else "重打失敗")
                    + f"（{c['reason']}）")
            elif not c["same_result"]:
                log(f"{m['id']}：每一題都跟紀錄一樣，但結果不同（紀錄 座位 {c['recorded_winner']} 贏、"
                    f"{c['recorded_turns']} 回合；重打 座位 {c['winner']} 贏、{c['turns']} 回合）")

    if todo:
        log(f"檢查 {len(todo)} 局能不能重打…")
        _run_jobs([lambda s=s: {"id": s.key, "timeout": job.timeout, **s.payload()} for s in todo.values()],
                  job.parallel, cmd, env.forge_dir, job.out, on_check)
    for q in job.questions:
        if q.reason is None:
            c = checks[sources[(q.run, q.game)].key]
            if c["status"] != "ok" and (c["at"] is None or c["at"] <= q.target):
                q.unusable("not_replayable", c["reason"])
    save("running")

    # 第二步：每一題 × 每一次發牌一份工作，裡面是所有候選。照發牌次序排，中途停下來時每一題打過的次數差不多
    by_key = {q.key: q for q in job.questions}

    def build(q: Question, tasks: list[dict]) -> Callable[[], dict]:
        return lambda: {"id": q.key, "timeout": job.timeout, **sources[(q.run, q.game)].payload(q.target),
                        "target": q.target, "tasks": tasks}

    jobs, total = [], 0
    for k in range(job.deals):
        for q in job.questions:
            tasks = [{"candidate": n, "deal": k, "seed": deal_seed(job.seed, q.fingerprint, k), "answer": a}
                     for n, a in q.candidates.items() if q.reason is None and (q.key, n, k) not in rows]
            if tasks:
                jobs.append(build(q, tasks))
                total += len(tasks)
    log(f"{sum(q.reason is None for q in job.questions)}／{len(job.questions)} 題可以用，"
        f"要打 {total} 次（最多同時 {job.parallel} 個 Forge）")
    done, t0 = 0, time.monotonic()
    last_save = t0

    with (job.out / "playouts.jsonl").open("a", encoding="utf-8", newline="\n") as f:
        def on_playout(m: dict) -> None:
            nonlocal done, last_save
            q, winner = by_key[m["id"]], m.get("winner")
            ok = m["status"] == "ok"
            row = {"schema": schemas.PLAYOUT, "question": q.key, "candidate": m["candidate"], "deal": m["deal"],
                   "seed": deal_seed(job.seed, q.fingerprint, m["deal"]), "status": m["status"],
                   "reason": m.get("reason"), "winner": winner if ok else None,
                   "won": winner == q.seat if ok and winner is not None else None,
                   **{k: m.get(k) for k in ("deal_id", "turns", "end", "losses", "life", "ms", "replay_ms")}}
            with lock:
                rows[(q.key, row["candidate"], row["deal"])] = row
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
                if "kept" in m and "kept" not in q.info:  # 同一題每次都一樣，記一次就好
                    q.info["kept"], q.info["warnings"] = m["kept"], m["warnings"]
                done += 1
                now = time.monotonic()
                if now - last_save >= SAVE_SECONDS:
                    last_save = now
                    each = (now - t0) / done
                    log(f"{done}／{total} 次，平均每次 {each:.2f} 秒，還要約 {(total - done) * each / 60:.0f} 分鐘")
                    save("running")

        def note_time() -> None:
            if done:
                wall = time.monotonic() - t0
                timing.append({"playouts": done, "parallel": job.parallel, "wall_seconds": round(wall, 1),
                               "seconds_per_playout": round(wall / done, 3)})

        try:
            _run_jobs(jobs, job.parallel, cmd, env.forge_dir, job.out, on_playout)
        except BaseException:
            with lock:
                note_time()
                save("incomplete")
            raise
        note_time()

    # 照題目、候選、發牌次序排好：檔案內容跟平行數無關（耗時的欄位除外）
    order = {(q.key, n): (i, j) for i, q in enumerate(job.questions) for j, n in enumerate(q.candidates)}
    ordered = sorted(rows.values(), key=lambda r: (*order[(r["question"], r["candidate"])], r["deal"]))
    write_atomic(job.out / "playouts.jsonl",
                 "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in ordered).encode())
    return save("done")
