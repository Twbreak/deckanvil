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
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..fileio import write_atomic
from ..forge import (ForgeEnv, Matchup, _ENCODING_ARGS, _install_deck, forge_card_index, forge_fingerprint,
                     prepare_card_loading, unsupported_cards, write_summary)
from ..replaylog import GameText, read_game_text, write_text_log
from ..scryfall import CardDB

JAVA_SOURCE = Path(__file__).resolve().parents[3] / "tools" / "forge-events" / "src" / "ReplayRecorder.java"
# LLM 駕駛的控制器（deckanvil.pilot.AgentSeats 等），跟錄製器一起編譯，--agent 時才會用到
PILOT_SOURCES = Path(__file__).resolve().parents[3] / "tools" / "agent-pilot" / "src"
DEFAULT_CACHE = Path("data/cache")
MAIN_CLASS = "ReplayRecorder"
EXIT_DISCONNECTED = 3  # 跟 AgentSeats.EXIT_DISCONNECTED 一樣：LLM bridge 斷線，提早結束
# 每個 Forge 行程至少分到幾局：光是載入卡牌資料就要 10 秒左右，局數太少時多開不划算
MIN_GAMES_PER_PROCESS = 10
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


def parse_progress(line: str) -> RecordedGame | None:
    """解析錄製器在 stdout 印的 REPLAY 進度行。"""
    parts = line.rstrip("\r\n").split("\t")
    if len(parts) != 7 or parts[0] != "REPLAY":
        return None
    _, index, file, winner, turns, ms, steps = parts
    return RecordedGame(int(index), file, None if winner == "-" else int(winner), int(turns), int(ms), int(steps))


def _javac(env: ForgeEnv) -> str:
    """找 javac：先找 java 旁邊的，再找 PATH。"""
    java = shutil.which(env.java)
    if java:
        for name in ("javac", "javac.exe"):
            cand = Path(java).with_name(name)
            if cand.exists():
                return str(cand)
    found = shutil.which("javac")
    if not found:
        raise FileNotFoundError("找不到 javac：錄製器需要 JDK 17 以上（只有 JRE 不夠）")
    return found


def recorder_key(env: ForgeEnv) -> str:
    """錄製器這一版的編譯資料夾名稱：原始碼（含 LLM 駕駛）和這份 Forge 安裝（forge_fingerprint）的雜湊。

    不能只看 jar 檔名：每日快照每一版的 jar 都同名，換了快照要重新編譯，不然會用到舊版 API 編出來的類別。"""
    if not JAVA_SOURCE.exists():
        raise FileNotFoundError(f"找不到錄製器原始碼：{JAVA_SOURCE}")
    h = hashlib.sha1(JAVA_SOURCE.read_bytes() + forge_fingerprint(env).encode())
    for f in sorted(PILOT_SOURCES.rglob("*.java")) if PILOT_SOURCES.exists() else []:
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def build_recorder(env: ForgeEnv, build_root: Path = DEFAULT_CACHE / "forge-events", javac: str | None = None) -> Path:
    """編譯 ReplayRecorder.java（原始碼或 Forge jar 有變才重新編譯），回傳 class 資料夾。

    javac 沒指定時先找 java 旁邊的，再找 PATH。"""
    key = recorder_key(env)
    jar = env.jar.resolve()
    pilot = sorted(PILOT_SOURCES.rglob("*.java")) if PILOT_SOURCES.exists() else []
    out = build_root / key
    if (out / f"{MAIN_CLASS}.class").exists():
        return out
    out.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [javac or _javac(env), "--release", "17", "-encoding", "UTF-8", "-nowarn", "-cp", str(jar), "-d", str(out),
         str(JAVA_SOURCE), *map(str, pilot)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        shutil.rmtree(out, ignore_errors=True)
        raise RuntimeError("編譯錄製器失敗（Forge 版本可能改了內部 API）：\n" + proc.stderr[-3000:])
    return out


def split_games(games: int, parallel: int) -> list[tuple[int, int]]:
    """把 games 局分給幾個 Forge 行程，回傳每個行程的 (第一局的局號, 局數)；局號的間隔是行程數。

    交錯分配（3 個行程：0,3,6…／1,4,7…／2,5,8…），中途停止時留下來的大多是前面的局。"""
    procs = max(1, min(parallel, games // MIN_GAMES_PER_PROCESS))
    return [(k, len(range(k, games, procs))) for k in range(procs)]


def recorder_command(env: ForgeEnv, classes: Path, deck_files: tuple[str, str], out_dir: Path, games: int,
                     seed: int | None, timeout: int, extra: list[str] | None = None,
                     first: int = 0, step: int = 1) -> list[str]:
    deck_dir = env.deck_dir("Constructed").resolve()
    cp = [str(env.jar.resolve()), str(classes.resolve())]
    cmd = [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(), "-cp", os.pathsep.join(cp), MAIN_CLASS,
           "--out", str(out_dir.resolve()), "--games", str(games), "--timeout", str(timeout)]
    if first or step != 1:
        cmd += ["--first", str(first), "--step", str(step)]
    if seed is not None:
        cmd += ["--seed", str(seed)]
    return cmd + list(extra or []) + [str(deck_dir / f) for f in deck_files]


def record_games(env: ForgeEnv, mine: Path, opponent: Path, *, games: int, db: CardDB,
                 out_dir: Path | None = None, seed: int | None = None, timeout: int = 120,
                 cache_dir: Path = DEFAULT_CACHE,
                 on_game: Callable[[RecordedGame], None] | None = None,
                 on_output: Callable[[str], None] | None = None,
                 agents: dict | None = None, pilots: dict[int, str] | None = None,
                 on_decision: Callable | None = None, on_outcome: Callable | None = None,
                 on_pilot_game: Callable | None = None, javac: str | None = None,
                 cancel: threading.Event | None = None, parallel: int = 1) -> RecordRun:
    """跑 games 局並錄製回放，寫到 out_dir/games/，另外寫 summary.csv／summary.json／run.json。

    agents＝{座位: deckanvil.pilot 的 Backend}：那些座位改由 LLM 駕駛（決策寫到 out_dir/decisions.jsonl，
    每筆的 log_index 對應回放的 steps[].i；每局另有訓練檔 games/game-XXX.pilot.jsonl.gz，見 pilot.records）。
    pilots 是給 run.json 和網頁看的駕駛名稱。on_decision、on_outcome、on_pilot_game 是 PilotBridge 的回呼
    （on_pilot_game 收到 bridge.GameResult，有每個座位的決策統計）。
    cancel 被 set 時會結束 Forge 行程（已經錄完的局會保留）。
    parallel：最多同時開幾個 Forge 行程（見 split_games）；有 LLM 駕駛時固定一個。
    on_game、on_output 可能從不同的執行緒呼叫，但不會同時呼叫。
    """
    if not (env.forge_dir / "forge.profile.properties").exists():
        env.write_profile()
    env.deck_dir("Constructed").mkdir(parents=True, exist_ok=True)
    out_dir = out_dir or Path("results") / f"replay-{dt.datetime.now():%Y%m%d-%H%M%S}"
    games_dir = out_dir / "games"
    games_dir.mkdir(parents=True, exist_ok=True)

    classes = (build_recorder(env, cache_dir / "forge-events", javac) if javac
               else build_recorder(env, cache_dir / "forge-events"))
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
    run = RecordRun(out_dir, name_a, name_b, seed=seed)

    bridge = None
    extra: list[str] = []
    if agents:
        from ..pilot.bridge import PilotBridge

        bridge = PilotBridge(agents, out_dir, on_decision=on_decision, on_outcome=on_outcome, on_game=on_pilot_game)
        extra = bridge.java_args()
    plan = split_games(games, 1 if agents else parallel)
    cmds = [recorder_command(env, classes, (file_a, file_b), games_dir, n, seed, timeout, extra,
                             first=first, step=len(plan)) for first, n in plan]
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
        mu.tally.missing = max(0, games - len(done))
        if done:
            write_summary([mu], out_dir)
        write_atomic(out_dir / "run.json", json.dumps({
            "kind": "replay",
            "created": dt.datetime.now().isoformat(timespec="seconds"),
            "deck": name_a,
            "opponent": name_b,
            "deck_files": [str(mine), str(opponent)],
            "deck_snapshots": snapshots,  # 相對於結果資料夾；讀的時候用 runs.run_deck_paths
            "seed": seed,
            "pilots": {str(i): (pilots or {}).get(i, "Forge AI") for i in range(2)},
            "decisions": "decisions.jsonl" if agents else None,
            "pilot_stats": {str(k): v for k, v in bridge.stats_total().items()} if bridge and final else None,
            "processes": len(plan),
            "finished": final,  # false：還在錄，或錄到一半 viewer 被關掉
            "cancelled": cancelled.is_set(),
            "games": [g.__dict__ for g in done],
        }, ensure_ascii=False, indent=2))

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
                procs.append(subprocess.Popen(cmd, cwd=env.forge_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                              text=True, encoding="utf-8", errors="replace"))
        except BaseException:
            for p in procs:
                p.kill()
            raise
        if bridge:
            bridge.start()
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
        if bridge:
            bridge.join(2 if cancelled.is_set() else 10)
            bridge.close()
            if bridge.error and not cancelled.is_set():
                log.write(f"[bridge] {bridge.error}\n")
        log.write("\n(exit code " + ", ".join(map(str, codes)) + ")\n")

    run.games.sort(key=lambda g: g.index)
    code = next((c for c in codes if c != 0), 0)
    if bridge and code == EXIT_DISCONNECTED and not cancelled.is_set():
        # Java 端發現 bridge 斷線就不再開新的一局（見 AgentSeats.readyForGame）
        run.warning = (f"LLM 連線中斷，只完成 {len(run.games)}／{games} 局"
                       + (f"：{bridge.error}" if bridge.error else "，詳情見 recorder.log"))
    elif code != 0 and run.games and not cancelled.is_set():
        run.warning = f"Forge 異常結束（exit code {code}），只完成 {len(run.games)}／{games} 局，詳情見 recorder.log"
    if missing_cards:
        run.missing_cards = sorted(missing_cards)
        note = f"Forge 找不到 {'、'.join(run.missing_cards)}，這些局是少了這些牌打的，結果不能信"
        run.warning = f"{run.warning}；{note}" if run.warning else note
    write_meta(final=True)
    if run.games:
        try:  # 寫不出來也沒關係：分析時會從回放重新轉
            write_text_log(out_dir, [texts[g.index] for g in run.games if texts[g.index][1] is not None])
        except OSError:
            pass
    if cancelled.is_set():
        return run
    if code != 0 and not run.games:
        raise RuntimeError(f"錄製器失敗（exit code {code}），請看 {out_dir / 'recorder.log'}")
    return run
