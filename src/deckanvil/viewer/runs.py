"""列出 results/ 裡的對局，讀出回放。

兩種來源：
- results/replay-*/games/game-XXX.json.gz：錄製器輸出的完整回放
- results/forge-*/logs/*.log：forge-sim 的文字 log，讀的時候近似重建
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
from functools import lru_cache
from pathlib import Path, PureWindowsPath

from ..fileio import read_gzip
from ..replaylog import game_files
from .textlog import TextGame, replay_from_text, split_games

_GAME_ID = re.compile(r"^[A-Za-z0-9_.$-]+$")
FORGE_AI = "Forge AI"  # run.json 的 pilots：原本的 Forge AI；選了程度的是「Forge AI・最難」（forge_pilot_label）
NESTED_SEP = "~"  # 店家賽的比賽、批次指令的每一組：<店家賽或批次的資料夾>~<matches 底下的資料夾>


def forge_pilot_label(level: str) -> str:
    """選了程度的 Forge AI 的駕駛名稱，level 是程度的顯示名稱。"""
    return f"{FORGE_AI}・{level}"


def is_forge_pilot(label: str) -> bool:
    """駕駛名稱是不是 Forge AI（不管哪個程度）。LLM 的名稱一定以「（模型）」結尾，取名 Forge AI 也分得出來。"""
    return re.fullmatch(f"{FORGE_AI}(・[^（）]+)?", label) is not None


def _read_json(path: Path) -> dict | None:
    """讀不出來，或內容不是 {…} 時是 None。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _matchups(summary: dict) -> list:
    m = summary.get("matchups")
    return m if isinstance(m, list) else []


def _is(value: object, *types: type) -> bool:
    return value is None or isinstance(value, types)


def _usable_meta(meta: dict) -> bool:
    """run.json 的內容是不是清單用得上的樣子。別人給的結果可能缺欄位或型別不對，一個壞掉不能讓整頁打不開。"""
    games = meta.get("games") or []
    pilots = meta.get("pilots") or {}
    return (isinstance(games, list) and isinstance(pilots, dict)
            and all(isinstance(g, dict) and isinstance(g.get("file"), str)
                    and all(k in g and _is(g[k], int) for k in ("winner", "turns", "steps")) for g in games)
            and all(_is(meta.get(k), str) for k in ("deck", "opponent"))
            and all(isinstance(p, str) for p in pilots.values())
            and all(_is(meta.get(k), list) for k in ("deck_files", "deck_snapshots")))


def inside(folder: Path, rel: object) -> Path | None:
    """rel 在 folder 裡面的話，回傳完整路徑。先只用字串判斷、不碰檔案系統（理由見 run_deck_paths）。"""
    if not isinstance(rel, str) or "\\" in rel or ":" in rel:
        return None
    root = folder.resolve()
    p = Path(os.path.normpath(root / rel))
    return p if p.is_relative_to(root) and p.resolve().is_relative_to(root) else None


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
        if seat < len(snaps) and (p := inside(root, snaps[seat])) and p.is_file():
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


def _game_id(file: str) -> str:
    """run.json 的 file（game-XXX.json.gz）→ 局 id。不用 Path：1000 局的結果一次要算 1000 個，Path 太慢。"""
    return file.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".json.gz")


def _read_replay_run(d: Path) -> dict:
    summary = _read_json(d / "summary.json") or {}
    meta = _read_json(d / "run.json") or {}
    if not _usable_meta(meta):  # 當成沒有 run.json：清單照樣列出來，才能刪掉
        meta = {}
    games = [{"id": _game_id(g["file"]), "winner": g["winner"], "turns": g["turns"], "steps": g["steps"]}
             for g in meta.get("games", [])]
    if not games:  # 沒有 run.json（例如被中斷）就直接看檔案
        games = [{"id": f.name.removesuffix(".json.gz"), "winner": None, "turns": None, "steps": None}
                 for f in game_files(d)]
    pilots = meta.get("pilots") or {}
    players = [meta.get("deck"), meta.get("opponent")]
    return {"id": d.name, "kind": "replay", "approximate": False, "created": _created(d, meta, summary),
            "players": players,
            "pilots": [pilots.get("0", "Forge AI"), pilots.get("1", "Forge AI")],
            "cancelled": bool(meta.get("cancelled")),
            "matchups": _matchups(summary), "games": games,
            "pairings": [_pairing(players, games, run_deck_paths(d, meta))]}


def _read_log_run(d: Path, user_dir: Path | None) -> dict:
    summary = _read_json(d / "summary.json") or {}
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
    return {"id": d.name, "kind": "forge-log", "approximate": True, "created": _created(d, summary),
            "players": players, "matchups": _matchups(summary), "games": games,
            "pairings": [_pairing(list(k), v["games"], v["decks"]) for k, v in groups.items()]}


def _stat(p: Path) -> tuple[int, int] | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _entries(d: Path) -> dict[str, os.DirEntry]:
    """資料夾裡的項目。用 scandir：Windows 列目錄時就帶回修改時間和大小，之後 entry.stat() 不用再問檔案系統，
    比每個檔案各 stat 一次快很多（結果一多，清單的時間幾乎都花在 stat 上）。"""
    try:
        with os.scandir(d) as it:
            return {e.name: e for e in it}
    except OSError:
        return {}


def _estat(e: os.DirEntry | None) -> tuple[int, int] | None:
    if e is None:
        return None
    try:
        st = e.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _is_dir(e: os.DirEntry | None) -> bool:
    try:
        return e is not None and e.is_dir()
    except OSError:
        return False


def _kind(entries: dict[str, os.DirEntry]) -> str | None:
    if _is_dir(entries.get("games")):
        return "replay"
    if _is_dir(entries.get("logs")):
        return "forge-log"
    return None


def _signature(d: Path, kind: str, entries: dict[str, os.DirEntry], shared: tuple) -> tuple:
    """結果資料夾「有沒有變」的指紋：裡面讀到的檔案只要有一個變了，指紋就不一樣。

    錄製中 run.json 每 2 秒更新一次，指紋跟著變，清單就會讀到最新的局數。
    shared 是每個結果都一樣的部分：專案 decks/（舊結果的牌表可能是從那裡找到的）、
    forge-user 的牌組資料夾（forge-sim 找 .dck）和 user_dir 本身。"""
    if kind == "replay":
        return (kind, _estat(entries.get("run.json")), _estat(entries.get("summary.json")),
                _estat(entries.get("games")), shared[0])
    logs = tuple(sorted((name, _estat(e)) for name, e in _entries(d / "logs").items() if name.endswith(".log")))
    return (kind, logs, _estat(entries.get("summary.json")), _estat(entries.get("decks")), *shared)


def _shared(results: Path, user_dir: Path | None) -> tuple:
    user_decks = _stat(user_dir / "decks" / "constructed") if user_dir else None
    return (_stat(results.parent / "decks"), user_decks, str(user_dir))


# 結果資料夾 → (指紋, 讀好的完整資料)。清單每次只比對指紋，沒變就不重讀 run.json／log：
# 大量對局累積多了以後（例如 200 個 1000 局的結果），每次打開結果頁都重讀全部要好幾秒
_cache: dict[str, tuple[tuple, dict]] = {}
_cache_lock = threading.Lock()


def _key(d: Path) -> str:
    return os.path.normcase(os.path.abspath(d))  # 不用 resolve()：每個結果都要算，resolve 在 Windows 要開檔


def _run_record(d: Path, user_dir: Path | None = None, shared: tuple | None = None) -> dict | None:
    """一個結果資料夾的完整資料（含每一局），沒變就用快取。不是結果資料夾回傳 None。

    回傳的是快取裡的那一份，呼叫的人不能改它（要改請用 _summary／_detail 複製出來的）。"""
    entries = _entries(d)
    kind = _kind(entries)
    if kind is None:
        return None
    key = _key(d)
    sig = _signature(d, kind, entries, shared if shared is not None else _shared(d.parent, user_dir))
    with _cache_lock:
        hit = _cache.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    record = _read_replay_run(d) if kind == "replay" else _read_log_run(d, user_dir)
    with _cache_lock:
        _cache[key] = (sig, record)
    return record


def _copy_pairings(record: dict) -> list[dict]:
    return [dict(p, deck_paths=list(p["deck_paths"])) for p in record["pairings"]]


def _summary(record: dict) -> dict:
    """清單用的摘要：不含每一局（games）和 summary.json 的對局表，多一個 game_count。"""
    out = {k: v for k, v in record.items() if k not in ("games", "matchups", "pairings")}
    out["game_count"] = len(record["games"])
    out["pairings"] = _copy_pairings(record)
    return out


def _detail(record: dict) -> dict:
    return dict(record, game_count=len(record["games"]), pairings=_copy_pairings(record),
                games=list(record["games"]))


def list_runs(results: Path, user_dir: Path | None = None) -> list[dict]:
    """每個結果資料夾一筆摘要，新的在前；每一局的清單用 read_run 拿。

    pairings：結果裡的每一組對戰（forge-sim 一批可以有好幾組），deck_paths 是雙方牌表檔案（可能是 None），
    網頁用來挑代表牌。user_dir 是 forge-user，舊的 forge-sim 結果沒有留 .dck 副本時去那裡找。

    批次指令（deckanvil rollout）的資料夾有 rollout.json，每一組（matches/ 底下）各列一筆，
    id 是「rollout-…~m01」，batch 是批次資料夾的名稱。店家賽的比賽不列（在店家賽分頁看）。
    """
    runs = []
    if not results.is_dir():
        return runs
    seen = set()
    shared = _shared(results, user_dir)
    dirs = sorted((e.name for e in _entries(results).values() if _is_dir(e)), reverse=True)
    for name in dirs:
        d = results / name
        record = _run_record(d, user_dir, shared)
        if record is not None:
            seen.add(_key(d))
            runs.append(_summary(record))
        elif (d / "rollout.json").is_file():
            for sub in sorted(e.name for e in _entries(d / "matches").values() if _is_dir(e)):
                if not valid_run_id(sub):
                    continue
                rec = _run_record(d / "matches" / sub, user_dir, shared)
                if rec is not None:
                    runs.append(dict(_summary(rec), id=f"{name}{NESTED_SEP}{sub}", batch=name))
    parent = _key(results)
    with _cache_lock:  # 刪掉的結果不要一直留在快取裡
        for key in [k for k in _cache if os.path.dirname(k) == parent and k not in seen]:
            del _cache[key]
    return runs


def read_run(results: Path, run: str, user_dir: Path | None = None) -> dict:
    """一個結果的完整資料（摘要＋每一局 games＋summary.json 的 matchups）。找不到丟 FileNotFoundError。"""
    record = _run_record(_safe(results, run, nested=True), user_dir)
    if record is None:
        raise FileNotFoundError(run)
    return dict(_detail(record), id=run)


def valid_run_id(run: str) -> bool:
    """結果 id 的格式對不對（只看字串，不管資料夾在不在）。結尾是點的不行：Windows 會吃掉，開到別的資料夾。"""
    return bool(_GAME_ID.match(run)) and not run.startswith(".") and not run.endswith(".")


def has_dir(parent: Path, name: str) -> bool:
    """parent 底下有沒有名稱「完全一樣」的資料夾。

    Windows 和 macOS 的檔案系統不分大小寫，「REPLAY-X」也會開到 replay-x。resolve() 在 Windows 會換成
    真正的名稱，在 macOS 不會，所以直接跟資料夾的清單比。"""
    return _is_dir(_entries(parent).get(name))


def nested_parts(run: str) -> tuple[str, str] | None:
    """店家賽裡一場比賽的結果 id「tournament-…~e01-r1-m01」→ (店家賽資料夾, 比賽資料夾)；不是就 None。"""
    top, sep, sub = run.partition(NESTED_SEP)
    return (top, sub) if sep and valid_run_id(top) and valid_run_id(sub) else None


def _safe(results: Path, run: str, nested: bool = False) -> Path:
    """結果 id → 結果資料夾。nested：也接受店家賽裡的比賽（results/<店家賽>/matches/<比賽>/），
    只有讀回放、讀每一局的清單用；刪除、匯出只能整個店家賽一起（在店家賽分頁）。"""
    if nested and (parts := nested_parts(run)):
        base = (_safe(results, parts[0]) / "matches").resolve()
        d = (base / parts[1]).resolve()
        if d.parent != base or d.name != parts[1] or not has_dir(base, parts[1]):
            raise FileNotFoundError(run)
        return d
    if not valid_run_id(run):
        raise FileNotFoundError(run)
    d = (results / run).resolve()
    # 名稱要跟資料夾完全一樣：Windows 會吃掉結尾的點、Windows 和 macOS 不分大小寫，「replay-x.」「REPLAY-X」
    # 都會開到 replay-x，用網址的 id 當 key 的檢查（同一份 AI 報告只跑一次、產生中不能刪）就會被繞過
    if d.parent != results.resolve() or d.name != run or not has_dir(results, run):
        raise FileNotFoundError(run)
    return d


def load_replay(results: Path, run: str, game: str, type_of=lambda name: None) -> dict:
    """讀一局回放；文字 log 的局會即時轉換。找不到就丟 FileNotFoundError。"""
    d = _safe(results, run, nested=True)
    if not _GAME_ID.match(game):
        raise FileNotFoundError(game)
    gz = d / "games" / f"{game}.json.gz"
    if gz.exists():
        data = json.loads(read_gzip(gz))
        if not isinstance(data, dict):
            raise ValueError(f"{gz.name} 不是回放")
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


def replay_gzip(results: Path, run: str, game: str) -> Path | None:
    """錄製器的回放檔（game-XXX.json.gz），沒有 LLM 決策要合併進去時回傳路徑，否則 None。

    gz 裡就是網頁要的 JSON，可以原封不動送出去（Content-Encoding: gzip）：一局解開約 800 KB，
    在伺服器解壓、解析、再編碼一次要幾十毫秒，原封不動送只要讀檔。"""
    d = _safe(results, run, nested=True)
    if not _GAME_ID.match(game):
        raise FileNotFoundError(game)
    gz = d / "games" / f"{game}.json.gz"
    if gz.is_file() and not (d / "decisions.jsonl").exists():
        read_gzip(gz)  # 只檢查：解開後太大的不能交給瀏覽器（約 2 毫秒）
        return gz
    return None


def load_decisions(run_dir: Path, game: int) -> list[dict]:
    """LLM 駕駛的決策（decisions.jsonl）。log_index＝做決定時已經有幾筆 log，也就是對應回放的 steps[].i。"""
    path = run_dir / "decisions.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(r, dict):
            continue
        if r.get("game") != game or r.get("status") == "delegated" and not r.get("reason"):
            continue
        out.append({k: r.get(k) for k in ("seat", "log_index", "kind", "turn", "phase", "choice", "reason",
                                          "status", "engine_error", "seconds", "cost", "model")})
    return out
