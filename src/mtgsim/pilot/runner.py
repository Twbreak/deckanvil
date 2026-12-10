"""啟動 Java 端（tools/agent-pilot）並透過本機 TCP 回答它的決策請求。"""

from __future__ import annotations

import datetime as dt
import json
import os
import socket
import subprocess
from pathlib import Path

from ..forge import _ENCODING_ARGS, ForgeEnv, _install_deck, forge_card_index
from ..scryfall import CardDB
from .backends import Backend, Decision

TOOL_DIR = Path(__file__).resolve().parents[3] / "tools" / "agent-pilot"


def compile_java(env: ForgeEnv, javac: str = "javac") -> Path:
    """必要時重新編譯 tools/agent-pilot（javac --release 17，classpath 帶 Forge jar）。"""
    src = TOOL_DIR / "src"
    build = TOOL_DIR / "build"
    sources = sorted(src.rglob("*.java"))
    if not sources:
        raise FileNotFoundError(f"找不到 {src} 裡的 Java 原始碼")
    stamp = build / ".stamp"
    newest = max(p.stat().st_mtime for p in sources)
    if stamp.exists() and stamp.stat().st_mtime >= newest:
        return build
    build.mkdir(parents=True, exist_ok=True)
    cmd = [javac, "--release", "17", "-encoding", "UTF-8", "-cp", str(env.jar.resolve()),
           "-d", str(build), *map(str, sources)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError("編譯 tools/agent-pilot 失敗：\n" + proc.stdout + proc.stderr)
    stamp.write_text("ok", encoding="utf-8")
    return build


class Logger:
    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        self.decisions = (out_dir / "decisions.jsonl").open("a", encoding="utf-8")
        self.games: list[dict] = []
        self.pending: dict[int, dict] = {}

    def decision(self, game: int, req: dict, d: Decision, backend: Backend) -> dict:
        state = req.get("state", {})
        rec = {
            "game": game, "id": req["id"], "attempt": req.get("attempt", 1), "kind": req["kind"],
            "turn": state.get("turn"), "phase": state.get("phase"), "active": state.get("active"),
            "log_index": req.get("log_index"),
            "options": _options(req), "answer": d.answer, "reason": d.reason, "notes": d.notes,
            "backend": backend.name, "model": backend.model, "usage": d.usage, "cost": round(d.cost, 6),
            "seconds": round(d.seconds, 2), "error": d.error, "rejected": req.get("error"),
        }
        if d.prompt:
            rec["prompt"] = d.prompt
        self.pending[req["id"]] = rec
        return rec

    def outcome(self, msg: dict) -> None:
        rec = self.pending.pop(msg["id"], None)
        if rec is None:
            rec = {"id": msg["id"]}
        rec["status"] = msg["status"]
        if msg.get("error"):
            rec["engine_error"] = msg["error"]
        self.decisions.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.decisions.flush()

    def close(self) -> None:
        self.decisions.close()


def _options(req: dict) -> list:
    k = req["kind"]
    if k == "priority":
        return [f"{a['id']}:{a.get('name', a.get('text'))}" for a in req.get("actions", [])]
    if k in ("mulligan", "tuck"):
        return [f"{c['id']}:{c['name']}" for c in req.get("hand", [])]
    if k == "attack":
        return [f"{c['id']}:{c['name']}" for c in req.get("attackers", [])]
    if k == "block":
        return [f"{c['id']}:{c['name']}" for c in req.get("blockers", [])]
    return []


def _summary_line(req: dict, d: Decision) -> str:
    st = req.get("state", {})
    head = f"T{st.get('turn')} {st.get('phase') or '-'} {req['kind']}"
    if req.get("attempt", 1) > 1:
        head += "（重問）"
    a = d.answer
    if a.get("delegate"):
        choice = "→ 交給 Forge AI"
    elif req["kind"] == "priority":
        act = next((x for x in req.get("actions", []) if x["id"] == a.get("action")), None)
        choice = "→ " + (act.get("name") or act["text"] if act else str(a.get("action")))
        if act and act["id"] != "pass" and a.get("targets"):
            choice += f" 目標 {a['targets']}"
    else:
        choice = "→ " + json.dumps(a, ensure_ascii=False)
    extra = f"  ${d.cost:.4f} {d.seconds:.1f}s" if d.cost or d.seconds > 0.5 else ""
    reason = f"｜{d.reason}" if d.reason and not a.get("delegate") else ""
    err = f"｜錯誤：{d.error}" if d.error else ""
    return f"  {head} {choice}{extra}{reason}{err}"


def run_pilot(env: ForgeEnv, deck: Path, opponent: Path, backend: Backend, *, games: int = 1,
              seed: int | None = None, seat: int = 0, timeout: int = 7200, out_dir: Path | None = None,
              javac: str = "javac", verbose: bool = True) -> dict:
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

    log = Logger(out_dir)
    srv = socket.create_server(("127.0.0.1", 0))
    srv.settimeout(300)
    port = srv.getsockname()[1]
    cmd = [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(),
           "-cp", f"{env.jar.resolve()}{os.pathsep}{build.resolve()}", "mtgsim.pilot.AgentPilotMain",
           "--bridge", f"127.0.0.1:{port}", "--games", str(games), "--seat", str(seat),
           "--timeout", str(timeout)]
    if seed is not None:
        cmd += ["--seed", str(seed)]
    cmd += files
    forge_log = (out_dir / "forge-stdout.log").open("w", encoding="utf-8", errors="replace")
    forge_log.write("$ " + " ".join(cmd) + "\n\n")
    forge_log.flush()
    proc = subprocess.Popen(cmd, cwd=env.forge_dir, stdout=forge_log, stderr=subprocess.STDOUT)
    if verbose:
        print(f"{names[seat]}（{backend.name}{'：' + backend.model if backend.model else ''}）"
              f" vs {names[1 - seat]}（Forge AI），{games} 局")
    results: list[dict] = []
    totals = {"decisions": 0, "cost": 0.0, "fallbacks": 0, "retries": 0, "delegated": 0}
    game = 0
    try:
        try:
            conn, _ = srv.accept()
        except TimeoutError:
            raise RuntimeError(f"Java 端沒有連上 bridge，請看 {out_dir / 'forge-stdout.log'}")
        conn.settimeout(None)
        rf = conn.makefile("r", encoding="utf-8", newline="\n")
        wf = conn.makefile("w", encoding="utf-8", newline="\n")
        game_stats: dict = {}
        for line in rf:
            if not line.strip():
                continue
            msg = json.loads(line)
            t = msg.get("type")
            if t == "hello":
                game = msg["game"]
                backend.start_game(msg)
                game_stats = {"decisions": 0, "cost": 0.0, "fallbacks": 0, "retries": 0, "delegated": 0}
                if verbose:
                    print(f"\n第 {game + 1} 局開始")
            elif t == "decide":
                d = backend.decide(msg)
                ans = dict(d.answer)
                ans.update({"type": "answer", "id": msg["id"]})
                wf.write(json.dumps(ans, ensure_ascii=False) + "\n")
                wf.flush()
                log.decision(game, msg, d, backend)
                if not d.answer.get("delegate"):
                    game_stats["decisions"] += 1
                game_stats["cost"] += d.cost
                if verbose and (backend.name != "forge" or msg["kind"] != "priority"):
                    print(_summary_line(msg, d))
            elif t == "outcome":
                log.outcome(msg)
                st = msg["status"]
                if st == "retry":
                    game_stats["retries"] += 1
                elif st == "fallback":
                    game_stats["fallbacks"] += 1
                elif st == "delegated":
                    game_stats["delegated"] += 1
                if verbose and st in ("retry", "fallback"):
                    print(f"    引擎拒絕（{st}）：{msg.get('error')}")
            elif t == "game_over":
                (out_dir / f"game-{game:03d}.log").write_text("\n".join(msg.pop("log", [])), encoding="utf-8")
                winner = msg.get("winner")
                res = {**msg, **game_stats, "cost": round(game_stats["cost"], 4),
                       "agent_won": (winner == seat) if winner is not None else None}
                results.append(res)
                for k in totals:
                    totals[k] += game_stats[k]
                backend.end_game(msg)
                if verbose:
                    who = "和局" if msg.get("draw") else ("LLM 駕駛獲勝" if winner == seat else "Forge AI 獲勝")
                    print(f"第 {game + 1} 局結束：{who}，{msg.get('turns')} 回合，"
                          f"{msg.get('ms', 0) / 60000:.1f} 分鐘，LLM 決策 {game_stats['decisions']} 次，"
                          f"重問 {game_stats['retries']}，退回 Forge AI {game_stats['fallbacks'] + game_stats['delegated']}，"
                          f"費用 ${game_stats['cost']:.3f}"
                          + (f"，錯誤：{msg['error']}" if msg.get("error") else ""))
            elif t == "bye":
                break
    finally:
        log.close()
        backend.close()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        forge_log.close()
        srv.close()

    summary = {
        "deck": names[seat], "opponent": names[1 - seat], "seat": seat, "backend": backend.name,
        "model": backend.model, "effort": getattr(backend, "effort", None), "seed": seed,
        "games": results, "totals": {**totals, "cost": round(totals["cost"], 4)},
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if verbose:
        print(f"\n結果：{out_dir}（decisions.jsonl、game-*.log、summary.json）")
    return summary

