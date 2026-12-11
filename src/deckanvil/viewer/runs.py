"""列出 results/ 裡的對局，讀出回放。

兩種來源：
- results/replay-*/games/game-XXX.json.gz：錄製器輸出的完整回放
- results/forge-*/logs/*.log：forge-sim 的文字 log，讀的時候近似重建
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import re
from functools import lru_cache
from pathlib import Path, PureWindowsPath

from ..replaylog import game_files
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


_STAMP = re.compile(r"-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})")


def _created(d: Path, *metas: dict) -> str:
    """結果建立的時間（ISO 格式）：run.json／summary.json 有記就用，沒有就看資料夾名稱的時間戳記。"""
    for m in metas:
        if isinstance(m.get("created"), str):
            return m["created"]
    if m := _STAMP.search(d.name):
        y, mo, da, h, mi, s = m.groups()
        return f"{y}-{mo}-{da}T{h}:{mi}:{s}"
    try:
        return dt.datetime.fromtimestamp(d.stat().st_mtime).isoformat(timespec="seconds")
    except OSError:
        return ""


def run_deck_paths(run_dir: Path, meta: dict) -> list[Path | None]:
    """錄製的回放雙方用的牌表檔案：優先用結果資料夾裡的副本（deck_snapshots），
    舊的結果只記了原始路徑（deck_files），那個檔案之後可能被改過。

    原始路徑找不到時（例如牌組從舊的 gauntlet/ 搬進 decks/），改找專案 decks/ 裡同檔名的牌表。
    找不到的那一方是 None。"""
    root = run_dir.resolve()
    project = root.parent.parent  # <專案>/results/<結果>/ → <專案>/
    project_decks = project / "decks"
    snaps = meta.get("deck_snapshots") or []
    files = meta.get("deck_files") or []
    out: list[Path | None] = []
    for seat in (0, 1):
        found = None
        if seat < len(snaps) and isinstance(snaps[seat], str):
            p = Path(os.path.normpath(root / snaps[seat]))  # 先用字串擋掉跑出結果資料夾的（理由同下）
            if p.is_relative_to(root) and (p := p.resolve()).is_relative_to(root) and p.is_file():
                found = p
        if found is None and seat < len(files) and isinstance(files[seat], str):
            # 只信專案資料夾裡的檔案，而且先用字串判斷、不碰檔案系統：匯入別人給的結果時，run.json
            # 可能指到任何地方，\\主機\分享 這種路徑光是檢查存不存在，Windows 就會連過去（可能送出 NTLM 雜湊）
            p = Path(os.path.normpath(files[seat]))
            if p.is_absolute() and p.is_relative_to(project) and p.is_file():
                found = p
            else:  # 路徑是錄製時的絕對路徑，Windows 錄的是反斜線分隔
                moved = project_decks / PureWindowsPath(files[seat]).name
                if moved.is_file():
                    found = moved
        out.append(found)
    return out


def _log_deck_paths(log: Path, search: list[Path]) -> list[Path | None]:
    """forge-sim 的 log 開頭記著雙方的 .dck 檔名；先找結果資料夾裡的副本，再找 forge-user。"""
    from ..forgelog import _CMD_DECKS, find_dck

    try:
        with log.open(encoding="utf-8", errors="replace") as f:
            head = [next(f, "") for _ in range(5)]
    except OSError:
        return [None, None]
    for line in head:
        if m := _CMD_DECKS.search(line):
            return [find_dck(m.group(1), search), find_dck(m.group(2), search)]
    return [None, None]


def _pairing(players: list, games: list[dict], deck_paths: list[Path | None]) -> dict:
    """一組對戰（同一對牌組）：勝負從每局的勝方算，不靠 summary.json（中斷的結果沒有）。"""
    return {"players": players, "games": len(games), "first": games[0]["id"] if games else None,
            "wins": sum(g["winner"] == 0 for g in games), "losses": sum(g["winner"] == 1 for g in games),
            "draws": sum(g["winner"] not in (0, 1) for g in games), "deck_paths": deck_paths}


def list_runs(results: Path, user_dir: Path | None = None) -> list[dict]:
    """每個結果資料夾一筆，新的在前。

    pairings：結果裡的每一組對戰（forge-sim 一批可以有好幾組），deck_paths 是雙方牌表檔案（可能是 None），
    網頁用來挑代表牌。user_dir 是 forge-user，舊的 forge-sim 結果沒有留 .dck 副本時去那裡找。
    """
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
                         for f in game_files(d)]
            pilots = meta.get("pilots") or {}
            players = [meta.get("deck"), meta.get("opponent")]
            runs.append({"id": d.name, "kind": "replay", "approximate": False, "created": _created(d, meta, summary),
                         "players": players,
                         "pilots": [pilots.get("0", "Forge AI"), pilots.get("1", "Forge AI")],
                         "cancelled": bool(meta.get("cancelled")),
                         "matchups": summary.get("matchups", []), "games": games,
                         "pairings": [_pairing(players, games, run_deck_paths(d, meta))]})
        elif (d / "logs").is_dir():
            games = []
            players: list[str] = []
            groups: dict[tuple, dict] = {}  # (我方, 對手) → 這組對戰的局和牌表
            search = [p for p in (d / "decks", user_dir) if p]
            for log in sorted((d / "logs").glob("*.log")):
                for g in log_games(log):
                    names = [_strip_ai(p) for p in g.players]
                    players = players or names
                    game = {"id": f"{log.stem}.{g.index}", "winner": g.winner, "turns": None,
                            "steps": len(g.lines), "players": names}
                    games.append(game)
                    group = groups.get(tuple(names))
                    if group is None:
                        group = groups[tuple(names)] = {"games": [], "decks": _log_deck_paths(log, search)}
                    group["games"].append(game)
            runs.append({"id": d.name, "kind": "forge-log", "approximate": True, "created": _created(d, summary),
                         "players": players, "matchups": summary.get("matchups", []), "games": games,
                         "pairings": [_pairing(list(k), v["games"], v["decks"]) for k, v in groups.items()]})
    return runs


def valid_run_id(run: str) -> bool:
    """結果 id 的格式對不對（只看字串，不管資料夾在不在）。"""
    return bool(_GAME_ID.match(run)) and not run.startswith(".")


def _safe(results: Path, run: str) -> Path:
    if not valid_run_id(run):
        raise FileNotFoundError(run)
    d = (results / run).resolve()
    # 名稱要跟資料夾完全一樣：Windows 會吃掉結尾的點、不分大小寫，「replay-x.」「REPLAY-X」都會開到 replay-x，
    # 用網址的 id 當 key 的檢查（同一份 AI 報告只跑一次、產生中不能刪）就會被繞過
    if d.parent != results.resolve() or d.name != run or not d.is_dir():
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
