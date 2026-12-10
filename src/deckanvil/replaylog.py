"""把對打頁錄的回放（results/replay-*/games/*.json.gz）轉成 forge-sim 格式的文字 log，讓對局分析共用。

回放的每一步就是 Forge GameLog 的一筆紀錄（kind／text），forge-sim 印到 stdout 的是同一筆紀錄，
只是寫成「類別名稱: 內容」。所以只要把 kind 換回類別名稱、補上每局結尾的 Game Result 行，
forgelog.parse_log 和 analyze 就能直接用。

轉出的檔案放在 <結果>/analysis/source/：
- games.log：所有局，依 games/ 裡的檔名排序
- games.json：games.log 第 n 局對應的回放 id（例如 game-003），給網頁的「回放」連結用
- deck0.dck、deck1.dck：雙方牌表（從 run.json 記的牌表檔轉出；檔案不在了就沒有，分析會改用 log 內的線索）
回放檔比 games.log 新時才重新轉換。
"""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

from .deck import parse_deck, to_dck_text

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


def game_files(results: Path) -> list[Path]:
    """依局號排序的回放檔；games.log 的第 n 局就是這個清單的第 n 個。"""
    return sorted((results / "games").glob("game-*.json.gz"))


def source_dir(results: Path) -> Path:
    return results / "analysis" / "source"


def _read(path: Path) -> dict | None:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, EOFError):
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


def game_lines(data: dict, number: int) -> list[str]:
    """一局回放 → forge-sim 格式的行。number 是寫在 Game Result 行的局號（從 1 起算）。"""
    lines = []
    for step in data.get("steps", []):
        caption = CAPTIONS.get(step.get("kind"))
        if caption:
            lines.append(f"{caption}: {_ai_names(step.get('text', ''))}")
    result = data.get("result") or {}
    players = {p.get("seat"): _ai_names(p.get("name", "")) for p in data.get("players", [])}
    winner = result.get("winner")
    ms = result.get("ms") or 0
    if winner in players:
        lines.append(f"Game Result: Game {number} ended in {ms} ms. {players[winner]} has won!")
    else:
        lines.append(f"Game Result: Game {number} ended in a Draw")
    return lines


def ensure_text_log(results: Path) -> Path:
    """必要時把回放轉成 <結果>/analysis/source/games.log，回傳 source 資料夾。"""
    out = source_dir(results)
    log = out / "games.log"
    files = game_files(results)
    newest = max((p.stat().st_mtime for p in files), default=0)
    if log.exists() and log.stat().st_mtime >= newest:
        return out
    out.mkdir(parents=True, exist_ok=True)
    decks = _write_decks(results, out)
    # parse_log 從開頭幾行找「sim -d A.dck B.dck」來讀牌表；沒有牌表時填個不存在的檔名
    text = [f"$ (deckanvil 從 {results.name} 的回放轉出) sim -d {decks[0] or 'missing0.dck'} {decks[1] or 'missing1.dck'}", ""]
    ids = []  # 第 n 局對應的回放 id（壞掉的檔案會被略過，所以不能直接用檔案順序）
    for path in files:
        data = _read(path)
        if data is None:
            continue
        ids.append(path.name.removesuffix(".json.gz"))
        text += game_lines(data, len(ids))
    (out / "games.json").write_text(json.dumps(ids), encoding="utf-8")
    tmp = log.with_suffix(".tmp")
    tmp.write_text("\n".join(text) + "\n", encoding="utf-8")
    tmp.replace(log)
    return out


def replay_ids(results: Path) -> list[str]:
    """games.log 第 n 局（從 1 起算）對應的回放 id 是 replay_ids(results)[n - 1]。"""
    try:
        return json.loads((source_dir(results) / "games.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
