"""把對打頁錄的回放（results/replay-*/games/*.json.gz）轉成 forge-sim 格式的文字 log，讓對局分析共用。

回放的每一步就是 Forge GameLog 的一筆紀錄（kind／text），forge-sim 印到 stdout 的是同一筆紀錄，
只是寫成「類別名稱: 內容」。所以只要把 kind 換回類別名稱、補上每局結尾的 Game Result 行，
forgelog.parse_log 和 analyze 就能直接用。

轉出的檔案放在 <結果>/analysis/source/：
- games.log：所有局，依局號排序（game-999 之後是 game-1000，不是照字串排）
- games.json：games.log 第 n 局對應的回放 id（例如 game-003），給網頁的「回放」連結用
- deck0.dck、deck1.dck：雙方牌表（從 run.json 記的牌表檔轉出；檔案不在了就沒有，分析會改用 log 內的線索）
回放檔比 games.log 新時才重新轉換。對打頁錄製時會邊錄邊轉（每局解壓、讀整份盤面要十幾毫秒，
1000 局就是二十幾秒），打完直接用 write_text_log 寫出，分析時就不用再轉一次。
"""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path
from typing import NamedTuple

from .deck import parse_deck, to_dck_text
from .fileio import read_gzip, write_atomic

# GameLogEntryType 列舉名稱 → forge-sim log 的類別名稱
CAPTIONS = {
    "GAME_OUTCOME": "Game Outcome",
    "MATCH_RESULTS": "Match Result",
    "SIDEBOARD": "Sideboard",
    "TURN": "Turn",
    "MULLIGAN": "Mulligan",
    "ANTE": "Ante",
    "DRAFT": "Draft",
    "ZONE_CHANGE": "Zone Change",
    "PLAYER_CONTROL": "Player Control",
    "DAMAGE": "Damage",
    "LIFE": "Life",
    "LAND": "Land",
    "DISCARD": "Discard",
    "COMBAT": "Combat",
    "INFORMATION": "Information",
    "STACK_RESOLVE": "Resolve Stack",
    "STACK_ADD": "Add To Stack",
    "EFFECT_REPLACED": "Replacement Effect",
    "MANA": "Mana",
    "PHASE": "Phase",
}

# LLM 駕駛的座位叫 Pilot(1)-牌組名；分析用 forge-sim 的 Ai(1)-牌組名
_PILOT = re.compile(r"\bPilot\(([12])\)-")


def _ai_names(text: str) -> str:
    return _PILOT.sub(r"Ai(\1)-", text)


def is_replay_run(results: Path) -> bool:
    return any((results / "games").glob("game-*.json.gz"))


def game_number(path: Path) -> int:
    """game-012.json.gz → 12。錄製器的檔名補零到 3 位數，第 1000 局起是 game-1000，照字串排會亂掉。"""
    try:
        return int(path.name.removeprefix("game-").removesuffix(".json.gz"))
    except ValueError:
        return -1


def game_files(results: Path) -> list[Path]:
    """依局號排序的回放檔。"""
    return sorted((results / "games").glob("game-*.json.gz"), key=lambda p: (game_number(p), p.name))


def source_dir(results: Path) -> Path:
    return results / "analysis" / "source"


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(read_gzip(path))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, RecursionError):
        return None  # 錄到一半被中斷的檔案


def _write_decks(results: Path, out: Path) -> list[str]:
    """把 run.json 記的雙方牌表轉成 .dck，回傳檔名（找不到的那一方用空字串）。"""
    try:
        meta = json.loads((results / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    from .viewer.runs import run_deck_paths  # 優先用結果資料夾裡的牌表副本

    names = []
    for i, src in enumerate(run_deck_paths(results, meta)):
        name = f"deck{i}.dck"
        try:
            if src is None:
                raise OSError("找不到牌表")
            (out / name).write_text(to_dck_text(parse_deck(src)), encoding="utf-8")
            names.append(name)
        except (OSError, ValueError):
            names.append("")
    return names


class GameText(NamedTuple):
    """一局回放轉成的文字：每一步的行，加上寫 Game Result 行需要的資料（局號要等排好順序才知道）。"""
    lines: list[str]
    winner: str | None  # 勝方的名稱（Ai(n)-牌組名）；平手或不知道是 None
    ms: int


def game_text(data: dict) -> GameText:
    lines = []
    for step in data.get("steps", []):
        caption = CAPTIONS.get(step.get("kind"))
        if caption:
            lines.append(f"{caption}: {_ai_names(step.get('text', ''))}")
    result = data.get("result") or {}
    players = {p.get("seat"): _ai_names(p.get("name", "")) for p in data.get("players", [])}
    return GameText(lines, players.get(result.get("winner")), result.get("ms") or 0)


def read_game_text(path: Path) -> GameText | None:
    """讀一局回放並轉成文字；錄到一半被中斷的檔案回傳 None。"""
    data = _read(path)
    return None if data is None else game_text(data)


def result_line(t: GameText, number: int) -> str:
    if t.winner:
        return f"Game Result: Game {number} ended in {t.ms} ms. {t.winner} has won!"
    return f"Game Result: Game {number} ended in a Draw"


def game_lines(data: dict, number: int) -> list[str]:
    """一局回放 → forge-sim 格式的行。number 是寫在 Game Result 行的局號（從 1 起算）。"""
    t = game_text(data)
    return [*t.lines, result_line(t, number)]


def write_text_log(results: Path, games: list[tuple[str, GameText]]) -> Path:
    """把 (回放 id, 文字) 依序寫成 <結果>/analysis/source/games.log，回傳 source 資料夾。"""
    out = source_dir(results)
    out.mkdir(parents=True, exist_ok=True)
    decks = _write_decks(results, out)
    # parse_log 從開頭幾行找「sim -d A.dck B.dck」來讀牌表；沒有牌表時填個不存在的檔名
    text = [f"$ (deckanvil 從 {results.name} 的回放轉出) sim -d {decks[0] or 'missing0.dck'} {decks[1] or 'missing1.dck'}", ""]
    for n, (_, t) in enumerate(games, 1):
        text += t.lines
        text.append(result_line(t, n))
    # games.json：第 n 局對應的回放 id（壞掉的檔案會被略過，所以不能直接用檔案順序）
    (out / "games.json").write_text(json.dumps([gid for gid, _ in games]), encoding="utf-8")
    write_atomic(out / "games.log", "\n".join(text) + "\n")
    return out


def ensure_text_log(results: Path) -> Path:
    """必要時把回放轉成 <結果>/analysis/source/games.log，回傳 source 資料夾。"""
    out = source_dir(results)
    log = out / "games.log"
    files = game_files(results)
    newest = max((p.stat().st_mtime for p in files), default=0)
    if log.exists() and log.stat().st_mtime >= newest:
        return out
    games = []
    for path in files:
        t = read_game_text(path)
        if t is not None:
            games.append((path.name.removesuffix(".json.gz"), t))
    return write_text_log(results, games)


def replay_ids(results: Path) -> list[str]:
    """games.log 第 n 局（從 1 起算）對應的回放 id 是 replay_ids(results)[n - 1]。"""
    try:
        return json.loads((source_dir(results) / "games.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
