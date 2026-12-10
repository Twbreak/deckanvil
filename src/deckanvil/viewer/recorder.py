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
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..forge import ForgeEnv, Matchup, _ENCODING_ARGS, _install_deck, forge_card_index, write_summary
from ..scryfall import CardDB

JAVA_SOURCE = Path(__file__).resolve().parents[3] / "tools" / "forge-events" / "src" / "ReplayRecorder.java"
# LLM 駕駛的控制器（deckanvil.pilot.AgentSeats 等），跟錄製器一起編譯，--agent 時才會用到
PILOT_SOURCES = Path(__file__).resolve().parents[3] / "tools" / "agent-pilot" / "src"
DEFAULT_CACHE = Path("data/cache")
MAIN_CLASS = "ReplayRecorder"
EXIT_DISCONNECTED = 3  # 跟 AgentSeats.EXIT_DISCONNECTED 一樣：LLM bridge 斷線，提早結束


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
    """錄製器這一版的編譯資料夾名稱：原始碼（含 LLM 駕駛）和 Forge jar 的雜湊。"""
    if not JAVA_SOURCE.exists():
        raise FileNotFoundError(f"找不到錄製器原始碼：{JAVA_SOURCE}")
    h = hashlib.sha1(JAVA_SOURCE.read_bytes() + env.jar.resolve().name.encode())
    for f in sorted(PILOT_SOURCES.rglob("*.java")) if PILOT_SOURCES.exists() else []:
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def build_recorder(env: ForgeEnv, build_root: Path = DEFAULT_CACHE / "forge-events") -> Path:
    """編譯 ReplayRecorder.java（原始碼或 Forge jar 有變才重新編譯），回傳 class 資料夾。"""
    key = recorder_key(env)
    jar = env.jar.resolve()
    pilot = sorted(PILOT_SOURCES.rglob("*.java")) if PILOT_SOURCES.exists() else []
    out = build_root / key
    if (out / f"{MAIN_CLASS}.class").exists():
        return out
    out.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [_javac(env), "--release", "17", "-encoding", "UTF-8", "-nowarn", "-cp", str(jar), "-d", str(out),
         str(JAVA_SOURCE), *map(str, pilot)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        shutil.rmtree(out, ignore_errors=True)
        raise RuntimeError("編譯錄製器失敗（Forge 版本可能改了內部 API）：\n" + proc.stderr[-3000:])
    return out


def recorder_command(env: ForgeEnv, classes: Path, deck_files: tuple[str, str], out_dir: Path, games: int,
                     seed: int | None, timeout: int, extra: list[str] | None = None) -> list[str]:
    deck_dir = env.deck_dir("Constructed").resolve()
    cp = [str(env.jar.resolve()), str(classes.resolve())]
    cmd = [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(), "-cp", os.pathsep.join(cp), MAIN_CLASS,
           "--out", str(out_dir.resolve()), "--games", str(games), "--timeout", str(timeout)]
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
                 cancel: threading.Event | None = None) -> RecordRun:
    """跑 games 局並錄製回放，寫到 out_dir/games/，另外寫 summary.csv／summary.json／run.json。

    agents＝{座位: deckanvil.pilot 的 Backend}：那些座位改由 LLM 駕駛（決策寫到 out_dir/decisions.jsonl，
    每筆的 log_index 對應回放的 steps[].i）。pilots 是給 run.json 和網頁看的駕駛名稱。
    cancel 被 set 時會結束 Forge 行程（已經錄完的局會保留）。
    """
    if not (env.forge_dir / "forge.profile.properties").exists():
        env.write_profile()
    env.deck_dir("Constructed").mkdir(parents=True, exist_ok=True)
    out_dir = out_dir or Path("results") / f"replay-{dt.datetime.now():%Y%m%d-%H%M%S}"
    games_dir = out_dir / "games"
    games_dir.mkdir(parents=True, exist_ok=True)

    classes = build_recorder(env, cache_dir / "forge-events")
    index = forge_card_index(env, cache_dir)
    used: set[str] = set()
    name_a, file_a = _install_deck(mine, env, "Constructed", db, used, index)
    name_b, file_b = _install_deck(opponent, env, "Constructed", db, used, index)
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

        bridge = PilotBridge(agents, out_dir, on_decision=on_decision, on_outcome=on_outcome)
        extra = bridge.java_args()
    cmd = recorder_command(env, classes, (file_a, file_b), games_dir, games, seed, timeout, extra)
    log_lines: list[str] = ["$ " + " ".join(cmd), ""]
    proc = subprocess.Popen(cmd, cwd=env.forge_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    assert proc.stdout is not None
    if bridge:
        bridge.start()
    cancelled = threading.Event()
    if cancel is not None:
        def watch() -> None:
            while proc.poll() is None:
                if cancel.wait(0.5):
                    cancelled.set()
                    proc.kill()
                    return
        threading.Thread(target=watch, daemon=True).start()
    for line in proc.stdout:
        log_lines.append(line.rstrip("\n"))
        game = parse_progress(line)
        if game:
            run.games.append(game)
            if on_game:
                on_game(game)
        elif on_output:
            on_output(line.rstrip("\n"))
    code = proc.wait()
    if bridge:
        bridge.join(2 if cancelled.is_set() else 10)
        bridge.close()
        if bridge.error and not cancelled.is_set():
            log_lines.append(f"[bridge] {bridge.error}")
        if code == EXIT_DISCONNECTED and not cancelled.is_set():
            # Java 端發現 bridge 斷線就不再開新的一局（見 AgentSeats.readyForGame）
            run.warning = (f"LLM 連線中斷，只完成 {len(run.games)}／{games} 局"
                           + (f"：{bridge.error}" if bridge.error else "，詳情見 recorder.log"))
    (out_dir / "recorder.log").write_text("\n".join(log_lines) + f"\n\n(exit code {code})\n", encoding="utf-8")

    mu = Matchup(name_a, name_b)
    for g in run.games:
        if g.winner == 0:
            mu.tally.wins += 1
        elif g.winner == 1:
            mu.tally.losses += 1
        else:
            mu.tally.draws += 1
        mu.tally.ms += g.ms
    mu.tally.missing = max(0, games - len(run.games))
    if run.games:
        write_summary([mu], out_dir)
    (out_dir / "run.json").write_text(json.dumps({
        "kind": "replay",
        "created": dt.datetime.now().isoformat(timespec="seconds"),
        "deck": name_a,
        "opponent": name_b,
        "deck_files": [str(mine), str(opponent)],
        "deck_snapshots": snapshots,  # 相對於結果資料夾；讀的時候用 runs.run_deck_paths
        "seed": seed,
        "pilots": {str(i): (pilots or {}).get(i, "Forge AI") for i in range(2)},
        "decisions": "decisions.jsonl" if agents else None,
        "pilot_stats": {str(k): v for k, v in bridge.stats_total().items()} if bridge else None,
        "cancelled": cancelled.is_set(),
        "games": [g.__dict__ for g in run.games],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    if cancelled.is_set():
        return run
    if code != 0 and not run.games:
        raise RuntimeError(f"錄製器失敗（exit code {code}），請看 {out_dir / 'recorder.log'}")
    return run
