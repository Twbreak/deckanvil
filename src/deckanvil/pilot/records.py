"""LLM 駕駛的訓練檔：每局一個 games/game-XXX.pilot.jsonl.gz，存重組 prompt 需要的原始資料。

decisions.jsonl 是給人看的摘要（選項、答案、理由），網頁回放和匯出用它，格式不動。訓練檔另外存
Java 送來的請求原文和當時的記憶，訓練專案換 prompt 格式時，只靠紀錄就能重組新的訓練輸入。

格式（deckanvil-pilot/1），一行一個 JSON：

- 第一行 ``{"type": "header", "schema": "deckanvil-pilot/1", "game": 局號}``
- 每個 LLM 座位一行 ``{"type": "start", "game", "seat", "hello": Java 送來的 hello 原文,
  "pilot": 駕駛設定（後端、模型、effort、額外指示、停點…）}``
- 每個決策一行 ``{"type": "decision", "game", "seat", "id", "attempt", "obs": Java 送來的請求原文,
  "memory": {"notes": 決策前的筆記}, "response": 模型的原始回應, "answer": 送回 Java 的答案,
  "error": 後端錯誤, "status": 引擎的結果（ok／retry／fallback／delegated）, "engine_error"}``

``obs`` 只有那個座位看得到的東西（Java 組盤面時已經過濾隱藏資訊）。``id`` 跟 decisions.jsonl 的 ``id``
一樣，可以對起來。一局打完才一次寫出，所以檔案只會是整局，或者沒有。
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from pathlib import Path

from ..fileio import write_atomic
from .prompt import deck_block, render_request, system_prompt

SCHEMA = "deckanvil-pilot/1"
SUFFIX = ".pilot.jsonl.gz"


def record_path(run_dir: Path, game: int) -> Path:
    return run_dir / "games" / f"game-{game:03d}{SUFFIX}"


def write_game(path: Path, lines: list[dict]) -> None:
    text = "".join(json.dumps(x, ensure_ascii=False, default=str) + "\n" for x in lines)
    write_atomic(path, gzip.compress(text.encode("utf-8"), compresslevel=6))


def read_game(path: Path) -> dict:
    """讀一局的訓練檔：{"game", "starts": {座位: 開局資料}, "decisions": [決策…]}。"""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        lines = [json.loads(x) for x in f if x.strip()]
    if not lines or lines[0].get("type") != "header":
        raise ValueError(f"{path.name} 不是 LLM 駕駛的訓練檔")
    head = lines[0]
    if head.get("schema") != SCHEMA:
        raise ValueError(f"{path.name} 的格式是 {head.get('schema')}，這版 DeckAnvil 讀的是 {SCHEMA}")
    return {
        "game": head.get("game"),
        "starts": {x["seat"]: x for x in lines if x.get("type") == "start"},
        "decisions": [x for x in lines if x.get("type") == "decision"],
    }


def iter_decisions(run_dir: Path) -> Iterator[dict]:
    """一批結果裡的每個決策，依局號、決策順序；每筆多一個 start（那個座位那一局的開局資料）。"""
    for path in sorted((run_dir / "games").glob(f"game-*{SUFFIX}")):
        game = read_game(path)
        for d in game["decisions"]:
            yield dict(d, start=game["starts"].get(d["seat"]))


def known_cards(start: dict) -> set[str]:
    """這個座位自己牌組裡的牌（prompt 不重複列出這些牌的規則敘述）。"""
    return {c["name"] for c in start["hello"].get("deck", [])}


def rebuild_prompt(decision: dict, start: dict | None = None) -> str:
    """只用紀錄，照 prompt.py 重組當時送給模型的那一則訊息（跟 --keep-prompts 存的一樣）。"""
    start = start or decision["start"]
    return render_request(decision["obs"], (decision.get("memory") or {}).get("notes") or "", known_cards(start))


def rebuild_system(start: dict) -> str:
    """重組系統提示：固定的說明、額外指示、雙方牌表。Claude 後端是同樣的兩段分開送（後一段當快取前綴）。"""
    return system_prompt(start["pilot"].get("instructions") or "") + "\n\n" + deck_block(start["hello"])
