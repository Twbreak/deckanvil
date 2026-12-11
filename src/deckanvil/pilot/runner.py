"""啟動 Java 端（tools/agent-pilot）並透過本機 TCP 回答它的決策請求。"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from pathlib import Path

from ..forge import (_ENCODING_ARGS, ForgeEnv, _install_deck, forge_card_index, forge_fingerprint, prepare_card_loading,
                     unsupported_cards)
from ..scryfall import CardDB
from ..viewer.recorder import EXIT_DISCONNECTED
from .backends import Backend
from .bridge import DecisionEvent, GameResult, PilotBridge, stop_args

TOOL_DIR = Path(__file__).resolve().parents[3] / "tools" / "agent-pilot"


def compile_java(env: ForgeEnv, javac: str = "javac") -> Path:
    """必要時重新編譯 tools/agent-pilot（javac --release 17，classpath 帶 Forge jar）。"""
    src = TOOL_DIR / "src"
    build = TOOL_DIR / "build"
    sources = sorted(src.rglob("*.java"))
    if not sources:
        raise FileNotFoundError(f"找不到 {src} 裡的 Java 原始碼")
    stamp = build / ".stamp"  # 內容是編譯時那份 Forge 的指紋：換了 Forge 版本（含每日快照）也要重新編譯
    fingerprint = forge_fingerprint(env)
    newest = max(p.stat().st_mtime for p in sources)
    if (stamp.exists() and stamp.stat().st_mtime >= newest
            and stamp.read_text(encoding="utf-8", errors="replace").strip() == fingerprint):
        return build
    build.mkdir(parents=True, exist_ok=True)
    cmd = [javac, "--release", "17", "-encoding", "UTF-8", "-cp", str(env.jar.resolve()),
           "-d", str(build), *map(str, sources)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError("編譯 tools/agent-pilot 失敗：\n" + proc.stdout + proc.stderr)
    stamp.write_text(fingerprint, encoding="utf-8")
    return build


def _summary_line(ev: DecisionEvent, multi: bool) -> str:
    head = f"T{ev.turn} {ev.phase or '-'} {ev.kind}"
    if multi:
        head = f"[座位 {ev.seat}] " + head
    extra = f"  ${ev.cost:.4f} {ev.seconds:.1f}s" if ev.cost or ev.seconds > 0.5 else ""
    reason = f"｜{ev.reason}" if ev.reason and ev.choice != "交給 Forge AI" else ""
    err = f"｜錯誤：{ev.error}" if ev.error else ""
    return f"  {head} → {ev.choice}{extra}{reason}{err}"


def run_pilot(env: ForgeEnv, deck: Path, opponent: Path, backend: Backend | dict[int, Backend], *,
              games: int = 1, seed: int | None = None, seat: int = 0, timeout: int = 7200,
              out_dir: Path | None = None, javac: str = "javac", verbose: bool = True) -> dict:
    """跑 LLM 駕駛的對局。backend 可以是單一後端（駕駛 seat 那一方）或 {座位: 後端}（例如雙方都是 LLM）。"""
    backends = backend if isinstance(backend, dict) else {seat: backend}
    out_dir = out_dir or Path("results") / f"pilot-{dt.datetime.now():%Y%m%d-%H%M%S}"
    build = compile_java(env, javac)
    db = CardDB()
    index = forge_card_index(env)
    used: set[str] = set()
    files = []
    names = []
    for path in (deck, opponent):
        name, filename = _install_deck(path, env, "Constructed", db, used, index)
        names.append(name)
        files.append(str((env.deck_dir("Constructed") / filename).resolve()))
    prepare_card_loading(env, [Path(f) for f in files])

    multi = len(backends) > 1

    def on_decision(ev: DecisionEvent) -> None:
        if verbose and (backends[ev.seat].name != "forge" or ev.kind != "priority"):
            print(_summary_line(ev, multi), flush=True)

    def on_outcome(ev: DecisionEvent) -> None:
        if verbose and ev.status in ("retry", "fallback"):
            print(f"    引擎拒絕（{ev.status}）：{ev.error}", flush=True)

    def pilot_name(i: int) -> str:
        b = backends.get(i)
        if b is None:
            return "Forge AI"
        return b.name + (f"：{b.model}" if b.model else "")

    def on_game(r: GameResult) -> None:
        (out_dir / f"game-{r.game:03d}.log").write_text("\n".join(r.log), encoding="utf-8")
        if not verbose:
            return
        who = "和局" if r.winner is None else f"{names[r.winner]}（{pilot_name(r.winner)}）獲勝"
        parts = []
        for s, st in r.seats.items():
            parts.append(f"{'座位 ' + str(s) + ' ' if multi else ''}LLM 決策 {st['decisions']} 次，"
                         f"重問 {st['retries']}，退回 Forge AI {st['fallbacks'] + st['delegated']}，費用 ${st['cost']:.3f}")
        print(f"第 {r.game + 1} 局結束：{who}，{r.turns} 回合，{r.ms / 60000:.1f} 分鐘，" + "；".join(parts)
              + (f"，錯誤：{r.error}" if r.error else ""), flush=True)

    bridge = PilotBridge(backends, out_dir, on_decision=on_decision, on_outcome=on_outcome, on_game=on_game)
    cmd = [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(),
           "-cp", f"{env.jar.resolve()}{os.pathsep}{build.resolve()}", "deckanvil.pilot.AgentPilotMain",
           "--bridge", bridge.address, "--games", str(games), "--timeout", str(timeout)]
    for s in sorted(backends):
        cmd += ["--seat", str(s)]
    cmd += stop_args(backends)
    if seed is not None:
        cmd += ["--seed", str(seed)]
    cmd += files
    forge_log = (out_dir / "forge-stdout.log").open("w", encoding="utf-8", errors="replace")
    forge_log.write("$ " + " ".join(cmd) + "\n\n")
    forge_log.flush()
    proc = subprocess.Popen(cmd, cwd=env.forge_dir, stdout=forge_log, stderr=subprocess.STDOUT)
    if verbose:
        print(" vs ".join(f"{names[i]}（{pilot_name(i)}）" for i in range(2)) + f"，{games} 局", flush=True)
    try:
        bridge.run()
    finally:
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        forge_log.close()
    if bridge.error:
        raise RuntimeError(f"{bridge.error}（Java 輸出：{out_dir / 'forge-stdout.log'}）")
    missing_cards = unsupported_cards((out_dir / "forge-stdout.log").read_text(encoding="utf-8", errors="replace"))
    if missing_cards:
        print(f"警告：Forge 找不到 {'、'.join(missing_cards)}，這些局是少了這些牌打的，結果不能信"
              f"（Java 輸出：{out_dir / 'forge-stdout.log'}）", flush=True)
    if proc.returncode == EXIT_DISCONNECTED:  # Java 端發現 bridge 斷線，不再開新的一局
        print(f"注意：LLM 連線中斷，只完成 {len(bridge.results)}／{games} 局（Java 輸出：{out_dir / 'forge-stdout.log'}）",
              flush=True)

    results = []
    for r in bridge.results:
        res = {"game": r.game, "winner": r.winner, "draw": r.draw, "turns": r.turns, "ms": r.ms,
               "timed_out": r.timed_out, "error": r.error, "seats": r.seats}
        if not multi:
            res.update(r.seats.get(seat, {}))
            res["agent_won"] = (r.winner == seat) if r.winner is not None else None
        results.append(res)
    totals = bridge.stats_total()
    summary = {
        "decks": names, "pilots": {i: pilot_name(i) for i in range(2)},
        "seats": {s: {"backend": b.name, "model": b.model, "effort": getattr(b, "effort", None)}
                  for s, b in backends.items()},
        "seed": seed, "games": results, "totals": totals if multi else totals[seat],
    }
    if not multi:
        summary.update({"deck": names[seat], "opponent": names[1 - seat], "seat": seat})
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if verbose:
        if not multi:
            t = totals[seat]
            wins = sum(1 for r in results if r.get("agent_won"))
            print(f"\n結果：{out_dir}（decisions.jsonl、game-*.log、summary.json）")
            print(f"LLM 駕駛 {wins}／{len(results)} 勝，決策 {t['decisions']} 次，"
                  f"退回 Forge AI {t['fallbacks'] + t['delegated']} 次，總費用 ${t['cost']:.3f}")
        else:
            print(f"\n結果：{out_dir}（decisions.jsonl、game-*.log、summary.json）")
    return summary
