"""用 tools/forge-events 的 Java 錄製器跑 Forge 對局，每局輸出一份完整回放。

錄製器直接呼叫 Forge 的內部 API（GameLog 觀察者 + 盤面快照），第一次執行時用 javac
編譯，編譯結果放在 data/cache/forge-events/。Forge 換版本時內部 API 可能會變，
編譯失敗就要調整 ReplayRecorder.java。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..programs import command, which
from .. import schemas
from ..environment import environment
from ..fileio import write_atomic
from ..forge import (ForgeEnv, Matchup, _ENCODING_ARGS, _install_deck, forge_card_index, forge_fingerprint,
                     prepare_card_loading, unsupported_cards, write_summary)
from ..replaylog import GameText, read_game_text, write_text_log
from ..scryfall import CardDB
from . import forgeai
from .forgeai import ForgeAi

# Java 原始碼放在套件裡，用 uv tool install 安裝的人也能編譯
JAVA_ROOT = Path(__file__).resolve().parents[1] / "java"
JAVA_SOURCE = JAVA_ROOT / "forge-events" / "ReplayRecorder.java"
# 分支重跑（deckanvil branch，見 branch.py），跟錄製器一起編譯
BRANCH_SOURCE = JAVA_SOURCE.with_name("BranchRunner.java")
# LLM 駕駛的控制器（deckanvil.pilot.AgentSeats 等），跟錄製器一起編譯，--agent 時才會用到
PILOT_SOURCES = JAVA_ROOT / "agent-pilot"
# 人機對打（PlayGame）：另外編譯到 forge-play/，改它不會讓錄製器的版本（recorder_key）跟著變
PLAY_SOURCES = JAVA_ROOT / "human-play"
PLAY_CLASS = "PlayGame"
DEFAULT_CACHE = Path("data/cache")
MAIN_CLASS = "ReplayRecorder"
# Forge AI 決定攻擊時，用「處理器數量」條執行緒同時檢查必須攻擊的生物，誰先檢查完誰先加進攻擊者名單，
# 所以同一個種子的攻擊順序每次可能不同。讓 JVM 以為只有一個處理器，就會照固定順序檢查。
# 錄製器（含 --serve）一局本來就只用到一條執行緒，要平行是多開幾個行程，所以不會變慢。
REPEATABLE_JVM_ARGS = ["-XX:ActiveProcessorCount=1"]
EXIT_DISCONNECTED = 3  # 跟 AgentSeats.EXIT_DISCONNECTED 一樣：LLM bridge 斷線，提早結束
# 每個 Forge 行程至少分到幾局：光是載入卡牌資料就要 10 秒左右，局數太少時多開不划算
MIN_GAMES_PER_PROCESS = 10
LEVEL_TIMEOUT = 600  # Forge AI 會先試算時每局的上限（秒）：試算一回合最多約 6 秒，雙方都試算的長局會超過平常的 120 秒
CHECKPOINT_SECONDS = 2.0  # run.json、summary 最多每幾秒更新一次（中途中斷時，已經打完的局不會遺失）


@dataclass
class RecordedGame:
    index: int
    file: str
    winner: int | None
    turns: int
    ms: int
    steps: int


@dataclass
class RecordRun:
    out_dir: Path
    deck: str
    opponent: str
    games: list[RecordedGame] = field(default_factory=list)
    seed: int | None = None
    warning: str | None = None  # 例如 LLM 連線中斷、提早結束；網頁會附在完成訊息後面
    missing_cards: list[str] = field(default_factory=list)  # Forge 說找不到、從牌組拿掉的牌（結果不能信）


def new_seed() -> int:
    """沒指定亂數種子時隨機挑一個並記下來：結果每次不同，但任何一次都能用同一個種子重現。"""
    return random.randrange(1, 2**31 - 1)


_GAME_FILE = re.compile(r"^game-(\d+)\.(?:json|pilot\.jsonl)\.gz$")


def finished_games(out_dir: Path) -> list[RecordedGame]:
    """結果資料夾裡已經打完的局：run.json 的 games 裡、回放檔也還在的。批次指令續跑時跳過這些局。"""
    try:
        meta = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    done: dict[int, RecordedGame] = {}
    for g in meta.get("games") or []:
        try:
            rg = RecordedGame(int(g["index"]), str(g["file"]), g["winner"], int(g["turns"]), int(g["ms"]),
                              int(g["steps"]))
        except (KeyError, TypeError, ValueError):
            continue
        if (out_dir / "games" / rg.file).is_file():
            done[rg.index] = rg
    return [done[i] for i in sorted(done)]


def prune_unfinished(out_dir: Path, keep: set[int]) -> None:
    """續跑前清掉沒打完的局留下的東西，那些局會重打：decisions.jsonl 裡那幾局的決策、
    games/ 裡那幾局的回放和訓練檔（Forge 被中途關掉時可能只寫了一半）。"""
    path = out_dir / "decisions.jsonl"
    if path.exists():
        kept = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                if json.loads(line).get("game") in keep:
                    kept.append(line)
            except ValueError:
                continue
        write_atomic(path, "".join(x + "\n" for x in kept))
    games_dir = out_dir / "games"
    for f in games_dir.iterdir() if games_dir.is_dir() else []:
        m = _GAME_FILE.match(f.name)
        if m and int(m.group(1)) not in keep:
            f.unlink(missing_ok=True)


def parse_progress(line: str) -> RecordedGame | None:
    """解析錄製器在 stdout 印的 REPLAY 進度行。"""
    parts = line.rstrip("\r\n").split("\t")
    if len(parts) != 7 or parts[0] != "REPLAY":
        return None
    _, index, file, winner, turns, ms, steps = parts
    return RecordedGame(int(index), file, None if winner == "-" else int(winner), int(turns), int(ms), int(steps))


def _javac(env: ForgeEnv) -> str:
    """找 javac：先找 java 旁邊的，再找 PATH。"""
    java = which(env.java)
    if java:
        for name in ("javac", "javac.exe"):
            cand = Path(java).with_name(name)
            if cand.exists():
                return str(cand)
    found = which("javac")
    if not found:
        raise FileNotFoundError("找不到 javac：錄製器需要 JDK 17 以上（只有 JRE 不夠）")
    return found


def recorder_key(env: ForgeEnv) -> str:
    """錄製器這一版的編譯資料夾名稱：原始碼（含 LLM 駕駛）和這份 Forge 安裝（forge_fingerprint）的雜湊。

    不能只看 jar 檔名：每日快照每一版的 jar 都同名，換了快照要重新編譯，不然會用到舊版 API 編出來的類別。"""
    if not JAVA_SOURCE.exists():
        raise FileNotFoundError(f"找不到錄製器原始碼：{JAVA_SOURCE}")
    h = hashlib.sha1(JAVA_SOURCE.read_bytes() + forge_fingerprint(env).encode())
    h.update(BRANCH_SOURCE.read_bytes())
    for f in sorted(PILOT_SOURCES.rglob("*.java")) if PILOT_SOURCES.exists() else []:
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def build_recorder(env: ForgeEnv, build_root: Path = DEFAULT_CACHE / "forge-events", javac: str | None = None) -> Path:
    """編譯 ReplayRecorder.java（原始碼或 Forge jar 有變才重新編譯），回傳 class 資料夾。

    javac 沒指定時先找 java 旁邊的，再找 PATH。"""
    return _compile(env, build_root / recorder_key(env), MAIN_CLASS, [], javac, "錄製器")


def build_play(env: ForgeEnv, build_root: Path = DEFAULT_CACHE / "forge-play", javac: str | None = None) -> Path:
    """編譯人機對打的 PlayGame（連同它用到的錄製器和 StateBuilder），回傳 class 資料夾。"""
    sources = sorted(PLAY_SOURCES.rglob("*.java"))
    if not sources:
        raise FileNotFoundError(f"找不到人機對打的原始碼：{PLAY_SOURCES}")
    h = hashlib.sha1(recorder_key(env).encode())
    for f in sources:
        h.update(f.read_bytes())
    return _compile(env, build_root / h.hexdigest()[:12], PLAY_CLASS, sources, javac, "人機對打（java/human-play）")


def _compile(env: ForgeEnv, out: Path, main: str, extra: list[Path], javac: str | None, what: str) -> Path:
    """錄製器、LLM 駕駛加上 extra 一起編譯到 out；已經編譯過就直接用。"""
    jar = env.jar.resolve()
    pilot = sorted(PILOT_SOURCES.rglob("*.java")) if PILOT_SOURCES.exists() else []
    if (out / f"{main}.class").exists():
        return out
    out.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [javac or _javac(env), "--release", "17", "-encoding", "UTF-8", "-nowarn", "-cp", str(jar), "-d", str(out),
         str(JAVA_SOURCE), str(BRANCH_SOURCE), *map(str, pilot), *map(str, extra)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        shutil.rmtree(out, ignore_errors=True)
        raise RuntimeError(f"編譯{what}失敗（Forge 版本可能改了內部 API）：\n" + proc.stderr[-3000:])
    return out


def split_games(games: int, parallel: int) -> list[tuple[int, int]]:
    """把 games 局分給幾個 Forge 行程，回傳每個行程的 (第一局的局號, 局數)；局號的間隔是行程數。

    交錯分配（3 個行程：0,3,6…／1,4,7…／2,5,8…），中途停止時留下來的大多是前面的局。"""
    procs = max(1, min(parallel, games // MIN_GAMES_PER_PROCESS))
    return [(k, len(range(k, games, procs))) for k in range(procs)]


def recorder_command(env: ForgeEnv, classes: Path, deck_files: tuple[str, str], out_dir: Path, games: int,
                     seed: int | None, timeout: int, extra: list[str] | None = None,
                     first: int = 0, step: int = 1, only: list[int] | None = None) -> list[str]:
    """only：只跑這幾局（Java 的 --only），取代 games／first／step。"""
    deck_dir = env.deck_dir("Constructed").resolve()
    cp = [str(env.jar.resolve()), str(classes.resolve())]
    cmd = [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(), *REPEATABLE_JVM_ARGS,
           "-cp", os.pathsep.join(cp), MAIN_CLASS,
           "--out", str(out_dir.resolve()), "--games", str(len(only) if only is not None else games),
           "--timeout", str(timeout)]
    if only is not None:
        cmd += ["--only", ",".join(map(str, only))]
    elif first or step != 1:
        cmd += ["--first", str(first), "--step", str(step)]
    if seed is not None:
        cmd += ["--seed", str(seed)]
    return cmd + list(extra or []) + [str(deck_dir / f) for f in deck_files]


def play_command(env: ForgeEnv, classes: Path, deck_files: tuple[str, str], out_dir: Path, seed: int,
                 extra: list[str]) -> list[str]:
    """人機對打的 Forge 指令：一個行程打一局，沒有時間限制。"""
    deck_dir = env.deck_dir("Constructed").resolve()
    cp = os.pathsep.join([str(env.jar.resolve()), str(classes.resolve())])
    return [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(), *REPEATABLE_JVM_ARGS, "-cp", cp, PLAY_CLASS,
            "--out", str(out_dir.resolve()), "--seed", str(seed), *extra, *(str(deck_dir / f) for f in deck_files)]


def record_games(env: ForgeEnv, mine: Path, opponent: Path, *, games: int, db: CardDB,
                 out_dir: Path | None = None, seed: int | None = None, timeout: int = 120,
                 cache_dir: Path = DEFAULT_CACHE,
                 on_game: Callable[[RecordedGame], None] | None = None,
                 on_output: Callable[[str], None] | None = None,
                 agents: dict | None = None, pilots: dict[int, str] | None = None,
                 on_decision: Callable | None = None, on_outcome: Callable | None = None,
                 on_pilot_game: Callable | None = None, javac: str | None = None,
                 cancel: threading.Event | None = None, parallel: int = 1, first_game: int = 0,
                 only: list[int] | None = None, previous: list[RecordedGame] | None = None,
                 agent_factory: Callable[[], dict] | None = None,
                 on_saved: Callable[[list[RecordedGame]], None] | None = None,
                 forge_decks: tuple[tuple[str, str], tuple[str, str]] | None = None,
                 human=None, friend=None, forge_ai: dict[int, ForgeAi] | None = None) -> RecordRun:
    """跑 games 局並錄製回放，寫到 out_dir/games/，另外寫 summary.csv／summary.json／run.json。

    agents＝{座位: deckanvil.pilot 的 Backend}：那些座位改由 LLM 駕駛（決策寫到 out_dir/decisions.jsonl，
    每筆的 log_index 對應回放的 steps[].i；每局另有訓練檔 games/game-XXX.pilot.jsonl.gz，見 pilot.records）。
    pilots 是給 run.json 和網頁看的駕駛名稱。on_decision、on_outcome、on_pilot_game 是 PilotBridge 的回呼
    （on_pilot_game 收到 bridge.GameResult，有每個座位的決策統計）。
    cancel 被 set 時會結束 Forge 行程（已經錄完的局會保留）。
    parallel：最多同時開幾個 Forge 行程（見 split_games）；有 LLM 駕駛時固定一個。
    first_game：從第幾局開始（局號決定檔名和亂數種子 gameSeed(seed, 局號)，所以同一個種子的第 N 局
    單獨跑或放在整批裡跑都一樣）；跑的是 first_game 到 first_game + games - 1。
    on_game、on_output 可能從不同的執行緒呼叫，但不會同時呼叫。

    批次指令（deckanvil rollout）用的參數：
    only：只跑這幾局（取代 games／first_game）。
    previous：之前已經打完、留在 out_dir 的局（續跑），會跟這次的局一起寫進 run.json 和 summary。
    agent_factory：每次呼叫回傳一組新的 {座位: Backend}。有給時 LLM 駕駛也能平行：每個 Forge 行程
    各自一個 bridge 和一組駕駛（筆記是每局各自的，駕駛不能兩局共用）。
    on_saved：每次寫完 run.json 就呼叫，收到裡面已經打完的局。on_game 比較早：那一局這時還沒寫進 run.json，
    程式被強制關掉的話，續跑會重打。
    forge_decks：雙方牌組已經裝進 forge-user（(名稱, .dck 檔名)），卡片載入方式也由呼叫端設好了
    （prepare_card_loading）；好幾組同時錄的時候，每組各自安裝會互相蓋掉。

    human：play.PlaySession。我方由真人在網頁上打，只打一局，不能跟 agents 一起用；其他（牌表副本、
    run.json、文字 log）都跟 AI 對打一樣。
    friend：第二個 PlaySession。對手也是真人（朋友從房間代碼連進來），畫面和動作走這一個。

    forge_ai＝{座位: ForgeAi}：那些座位的 Forge AI 用這個難度和風格；沒列到的是原本的 Forge AI。會試算的難度有
    時間上限，所以同一個種子重跑不保證一樣，一局也久得多（timeout 要給長一點）。
    """
    if human is not None and (agents or agent_factory or games != 1):
        raise ValueError("人機對打一次打一局，對手是 Forge AI")
    if friend is not None and (human is None or 1 in (forge_ai or {})):
        raise ValueError("跟朋友打的時候，雙方都是真人")
    env.ensure_profile()
    env.deck_dir("Constructed").mkdir(parents=True, exist_ok=True)
    out_dir = out_dir or Path("results") / f"replay-{dt.datetime.now():%Y%m%d-%H%M%S}"
    games_dir = out_dir / "games"
    games_dir.mkdir(parents=True, exist_ok=True)

    if human is not None:
        classes = build_play(env, cache_dir / "forge-play", javac)
        for old in classes.parent.iterdir():  # 一次只會有一局人機對打，舊版本的編譯檔用不到了
            if old != classes:
                shutil.rmtree(old, ignore_errors=True)
    else:
        classes = (build_recorder(env, cache_dir / "forge-events", javac) if javac
                   else build_recorder(env, cache_dir / "forge-events"))
    if forge_decks:
        (name_a, file_a), (name_b, file_b) = forge_decks
    else:
        index = forge_card_index(env, cache_dir)
        used: set[str] = set()
        name_a, file_a = _install_deck(mine, env, "Constructed", db, used, index)
        name_b, file_b = _install_deck(opponent, env, "Constructed", db, used, index)
        prepare_card_loading(env, [env.deck_dir("Constructed") / f for f in (file_a, file_b)])
    # 留一份這次用的牌表在結果資料夾（跟 forge-sim 一樣）：decks/ 裡的原檔之後可能被改，
    # 匯出、分析、回放頁的代表牌都要用當時的牌表
    (out_dir / "decks").mkdir(parents=True, exist_ok=True)
    snapshots = [f"decks/{seat}-{src.name}" for seat, src in enumerate((mine, opponent))]
    for src, rel in zip((mine, opponent), snapshots):
        shutil.copyfile(src, out_dir / rel)
    if seed is None:
        seed = new_seed()
    previous = sorted(previous or [], key=lambda g: g.index)
    run = RecordRun(out_dir, name_a, name_b, seed=seed, games=list(previous))
    todo = sorted(only) if only is not None else list(range(first_game, first_game + games))
    total = len(previous) + len(todo)  # 這一批總共幾局（續跑時含之前打完的）
    env_info = environment(env)
    if agent_factory and not agents:
        agents = agent_factory()
    # 每個 LLM 座位的駕駛設定（後端、模型、思考強度、停點…），整批的紀錄；訓練檔每局也有一份
    pilot_config = {str(s): b.config() for s, b in sorted(agents.items())} if agents else None

    # 每個 Forge 行程跑哪幾局：None 是用 --first／--step 交錯分（split_games），否則是明確的局號清單
    if only is None and not agent_factory:
        plan = split_games(games, 1 if agents else parallel)
        ranges: list[list[int] | None] = [None] * len(plan)
    else:
        n = max(1, min(parallel if (agent_factory or not agents) else 1, len(todo)))
        if not agents:  # Forge AI 對打一局只要幾秒，每個行程至少分 MIN_GAMES_PER_PROCESS 局才划算
            n = max(1, min(n, len(todo) // MIN_GAMES_PER_PROCESS))
        ranges = [todo[k::n] for k in range(n)]
        plan = [(0, len(r)) for r in ranges]

    bridges: list = []
    shared_decisions = None
    if agents:
        from ..pilot.bridge import LineWriter, PilotBridge

        if len(plan) > 1:
            shared_decisions = LineWriter(out_dir / "decisions.jsonl")
        for k in range(len(plan)):
            bridges.append(PilotBridge(agents if k == 0 else agent_factory(), out_dir, on_decision=on_decision,
                                       on_outcome=on_outcome, on_game=on_pilot_game, decisions=shared_decisions))
            if any(b.tactics for b in bridges[-1].backends.values()):
                files = [str((env.deck_dir("Constructed") / f).resolve()) for f in (file_a, file_b)]
                bridges[-1].preview = (env, classes, files, seed, forgeai.replay_job(env, cache_dir, forge_ai))
    bridge = bridges[0] if bridges else None
    ai_args = forgeai.java_args(env, cache_dir, forge_ai)
    cmds = [recorder_command(env, classes, (file_a, file_b), games_dir, n, seed, timeout,
                             (bridges[k].java_args() if bridges else []) + ai_args,
                             first=first_game + first, step=len(plan), only=ranges[k])
            for k, (first, n) in enumerate(plan)]
    if human is not None:
        link_args = human.java_args() + (friend.java_args("--friend") if friend is not None else [])
        cmds = [play_command(env, classes, (file_a, file_b), games_dir, seed, link_args + ai_args)]
    tags = [f"[Forge {i + 1}] " if len(plan) > 1 else "" for i in range(len(plan))]
    cancelled = threading.Event()
    lock = threading.Lock()  # 保護 run.games、texts、log 和回呼：每個行程各有一條讀輸出的執行緒
    texts: dict[int, tuple[str, GameText | None]] = {}  # 局號 → (回放 id, 轉好的文字)
    missing_cards: set[str] = set()  # Forge 說找不到的牌（見 forge.unsupported_cards），在 lock 裡改
    last_checkpoint = 0.0

    def write_meta(final: bool, codes: list[int | None] | None = None) -> None:
        done = sorted(run.games, key=lambda g: g.index)
        mu = Matchup(name_a, name_b)
        for g in done:
            if g.winner == 0:
                mu.tally.wins += 1
            elif g.winner == 1:
                mu.tally.losses += 1
            else:
                mu.tally.draws += 1
            mu.tally.ms += g.ms
        mu.tally.missing = max(0, total - len(done))
        if done:
            write_summary([mu], out_dir)
        write_atomic(out_dir / "run.json", json.dumps({
            "schema": schemas.RUN,
            "kind": "replay",
            "created": dt.datetime.now().isoformat(timespec="seconds"),
            "deck": name_a,
            "opponent": name_b,
            "deck_files": [str(mine), str(opponent)],
            "deck_snapshots": snapshots,  # 相對於結果資料夾；讀的時候用 runs.run_deck_paths
            "seed": seed,
            "pilots": {str(i): (pilots or {}).get(i, "Forge AI") for i in range(2)},
            "pilot_config": pilot_config,
            **forgeai.run_meta(forge_ai),
            "environment": env_info,
            "decisions": "decisions.jsonl" if agents else None,
            "pilot_stats": pilot_stats() if bridge and final else None,
            "processes": len(plan),
            "finished": final,  # false：還在錄，或錄到一半 viewer 被關掉
            "cancelled": cancelled.is_set(),
            "games": [g.__dict__ for g in done],
        }, ensure_ascii=False, indent=2))
        if on_saved:
            on_saved(done)

    def pilot_stats() -> dict:
        if len(bridges) == 1 and not previous:
            stats = bridge.stats_total()
        else:  # 好幾個 bridge，或前面的局是上一次跑的：從 decisions.jsonl 重算
            from ..pilot.bridge import stats_from_decisions

            stats = stats_from_decisions(out_dir / "decisions.jsonl", agents)
        return {str(k): v for k, v in stats.items()}

    # 一開始就寫一份：第一局打完前（LLM 駕駛要十幾分鐘），結果列表也看得到雙方牌組和駕駛
    write_meta(final=False)
    with (out_dir / "recorder.log").open("w", encoding="utf-8") as log:
        for tag, cmd in zip(tags, cmds):
            log.write(tag + "$ " + " ".join(cmd) + "\n")
        log.write("\n")
        log.flush()
        procs = []
        try:
            for cmd in cmds:
                procs.append(subprocess.Popen(command(cmd), cwd=env.forge_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                              text=True, encoding="utf-8", errors="replace"))
        except BaseException:
            for p in procs:
                p.kill()
            raise
        for b in bridges:
            b.start()
        if human is not None:
            human.start()
            if friend is not None:
                friend.start()
        if cancel is not None:
            def watch() -> None:
                while any(p.poll() is None for p in procs):
                    if cancel.wait(0.5):
                        cancelled.set()
                        for p in procs:
                            p.kill()
                        return
            threading.Thread(target=watch, daemon=True).start()

        def read(tag: str, proc: subprocess.Popen) -> None:
            nonlocal last_checkpoint
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.rstrip("\n")
                game = parse_progress(line)
                dropped = unsupported_cards(line) if not game and "unsupported card" in line else []
                # 邊錄邊轉成文字 log（不用鎖，十幾毫秒）：打完就不用再把每局整份讀一次
                text = read_game_text(games_dir / game.file) if game else None
                with lock:
                    log.write(tag + line + "\n")
                    missing_cards.update(dropped)
                    try:
                        if game:
                            run.games.append(game)
                            texts[game.index] = (game.file.removesuffix(".json.gz"), text)
                            if on_game:
                                on_game(game)
                            if time.monotonic() - last_checkpoint >= CHECKPOINT_SECONDS:
                                last_checkpoint = time.monotonic()
                                log.flush()
                                write_meta(final=False)
                        elif on_output:
                            on_output(tag + line)
                    except Exception as e:  # noqa: BLE001 — 回呼出錯不能停止讀輸出，不然 Forge 會卡在寫滿的管線
                        log.write(f"[deckanvil] {type(e).__name__}: {e}\n")

        readers = [threading.Thread(target=read, args=(tag, p), daemon=True) for tag, p in zip(tags, procs)]
        for t in readers:
            t.start()
        try:
            while any(t.is_alive() for t in readers):
                for t in readers:
                    t.join(0.2)  # 有逾時，Windows 上按 Ctrl+C 才收得到
        except BaseException:
            for p in procs:
                p.kill()
            raise
        codes = [p.wait() for p in procs]
        for b in bridges:
            b.join(2 if cancelled.is_set() else 10)
            b.close()
            if b.error and not cancelled.is_set():
                log.write(f"[bridge] {b.error}\n")
        if shared_decisions:
            shared_decisions.close()
        log.write("\n(exit code " + ", ".join(map(str, codes)) + ")\n")

    run.games.sort(key=lambda g: g.index)
    code = next((c for c in codes if c != 0), 0)
    if bridge and code == EXIT_DISCONNECTED and not cancelled.is_set():
        # Java 端發現 bridge 斷線就不再開新的一局（見 AgentSeats.readyForGame）
        error = next((b.error for b in bridges if b.error), None)
        run.warning = (f"LLM 連線中斷，只完成 {len(run.games)}／{total} 局"
                       + (f"：{error}" if error else "，詳情見 recorder.log"))
    elif code != 0 and run.games and not cancelled.is_set():
        run.warning = f"Forge 異常結束（exit code {code}），只完成 {len(run.games)}／{total} 局，詳情見 recorder.log"
    if missing_cards:
        run.missing_cards = sorted(missing_cards)
        note = f"Forge 找不到 {'、'.join(run.missing_cards)}，這些局是少了這些牌打的，結果不能信"
        run.warning = f"{run.warning}；{note}" if run.warning else note
    for note in dict.fromkeys(n for b in bridges for n in b.notices):
        run.warning = f"{run.warning}；{note}" if run.warning else note
    write_meta(final=True)
    if run.games:
        for g in previous:  # 續跑：之前打完的局也要在文字 log 裡，不然分析只看到這次的局
            if g.index not in texts:
                texts[g.index] = (g.file.removesuffix(".json.gz"), read_game_text(games_dir / g.file))
        try:  # 寫不出來也沒關係：分析時會從回放重新轉
            write_text_log(out_dir, [texts[g.index] for g in run.games if texts[g.index][1] is not None])
        except OSError:
            pass
    if cancelled.is_set():
        return run
    if code != 0 and len(run.games) == len(previous):
        raise RuntimeError(f"錄製器失敗（exit code {code}），請看 {out_dir / 'recorder.log'}")
    return run
