"""列出 results/ 裡的對局，讀出回放。

兩種來源：
- results/replay-*/games/game-XXX.json.gz：錄製器輸出的完整回放
- results/forge-*/logs/*.log：forge-sim 的文字 log，讀的時候近似重建
"""

from __future__ import annotations

import gzip
import json
import re
from functools import lru_cache
from pathlib import Path

from .textlog import TextGame, replay_from_text, split_games

_GAME_ID = re.compile(r"^[A-Za-z0-9_.$-]+$")


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=64)
def _log_games(path: Path, mtime: float) -> list[TextGame]:
    return split_games(path.read_text(encoding="utf-8", errors="replace"))


def log_games(path: Path) -> list[TextGame]:
    return _log_games(path, path.stat().st_mtime)


def _strip_ai(name: str) -> str:
    return re.sub(r"^Ai\(\d+\)-", "", name)


def list_runs(results: Path) -> list[dict]:
    """每個結果資料夾一筆，新的在前。"""
    runs = []
    if not results.is_dir():
        return runs
    for d in sorted((p for p in results.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
        summary = _read_json(d / "summary.json") or {}
        if (d / "games").is_dir():
            meta = _read_json(d / "run.json") or {}
            games = []
            for g in meta.get("games", []):
                games.append({"id": Path(g["file"]).name.removesuffix(".json.gz"), "winner": g["winner"],
                              "turns": g["turns"], "steps": g["steps"]})
            if not games:  # 沒有 run.json（例如被中斷）就直接看檔案
                games = [{"id": f.name.removesuffix(".json.gz"), "winner": None, "turns": None, "steps": None}
                         for f in sorted((d / "games").glob("game-*.json.gz"))]
            pilots = meta.get("pilots") or {}
            runs.append({"id": d.name, "kind": "replay", "approximate": False,
                         "players": [meta.get("deck"), meta.get("opponent")],
                         "pilots": [pilots.get("0", "Forge AI"), pilots.get("1", "Forge AI")],
                         "matchups": summary.get("matchups", []), "games": games})
        elif (d / "logs").is_dir():
            games = []
            players: list[str] = []
            for log in sorted((d / "logs").glob("*.log")):
                for g in log_games(log):
                    players = players or [_strip_ai(p) for p in g.players]
                    games.append({"id": f"{log.stem}.{g.index}", "winner": g.winner, "turns": None,
                                  "steps": len(g.lines), "players": [_strip_ai(p) for p in g.players]})
            runs.append({"id": d.name, "kind": "forge-log", "approximate": True, "players": players,
                         "matchups": summary.get("matchups", []), "games": games})
    return runs


def _safe(results: Path, run: str) -> Path:
    if not _GAME_ID.match(run) or run.startswith("."):
        raise FileNotFoundError(run)
    d = (results / run).resolve()
    if d.parent != results.resolve() or not d.is_dir():
        raise FileNotFoundError(run)
    return d


def load_replay(results: Path, run: str, game: str, type_of=lambda name: None) -> dict:
    """讀一局回放；文字 log 的局會即時轉換。找不到就丟 FileNotFoundError。"""
    d = _safe(results, run)
    if not _GAME_ID.match(game):
        raise FileNotFoundError(game)
    gz = d / "games" / f"{game}.json.gz"
    if gz.exists():
        with gzip.open(gz, "rt", encoding="utf-8") as f:
            data = json.load(f)
        if game.startswith("game-") and game[5:].isdigit():
            decisions = load_decisions(d, int(game[5:]))
            if decisions:
                data["decisions"] = decisions
        return data
    stem, _, idx = game.rpartition(".")
    log = d / "logs" / f"{stem}.log"
    if log.exists() and idx.isdigit():
        games = log_games(log)
        i = int(idx)
        if i < len(games):
            return replay_from_text(games[i], type_of=type_of)
    raise FileNotFoundError(game)


def load_decisions(run_dir: Path, game: int) -> list[dict]:
    """LLM 駕駛的決策（decisions.jsonl）。log_index＝做決定時已經有幾筆 log，也就是對應回放的 steps[].i。"""
    path = run_dir / "decisions.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("game") != game or r.get("status") == "delegated" and not r.get("reason"):
            continue
        out.append({k: r.get(k) for k in ("seat", "log_index", "kind", "turn", "phase", "choice", "reason",
                                          "status", "engine_error", "seconds", "cost", "model")})
    return out
