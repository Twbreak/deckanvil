"""接真的 Forge 跑 forge-check 的整套檢查（每個 Forge 行程要啟動 10 秒以上，全部約一兩分鐘）。

平常 uv run pytest 會跳過；換了 Forge 版本、改了錄製器或 LLM 駕駛之後，指定 Forge 位置再跑：

    $env:DECKANVIL_FORGE_DIR = "D:\\code\\mtg-test\\forge"; uv run pytest tests/test_forge_integration.py -s

forge-user 預設是 Forge 資料夾旁邊的 forge-user/（可以用 DECKANVIL_FORGE_USER_DIR 指定）。
卡牌索引、錄製器編譯檔、Scryfall 快取用 data/cache/（DECKANVIL_CACHE_DIR 可以換）。
失敗時報告寫在 data/forge-check/，跟 deckanvil forge-check 一樣。
"""

import os
import re
from pathlib import Path

import pytest

from deckanvil.forge import ForgeEnv
from deckanvil.forgecheck import run_checks

FORGE_DIR = os.environ.get("DECKANVIL_FORGE_DIR")
pytestmark = pytest.mark.skipif(not FORGE_DIR, reason="沒有設定 DECKANVIL_FORGE_DIR（真的 Forge 才跑）")


def test_real_forge_passes_all_checks():
    forge_dir = Path(FORGE_DIR)
    user_dir = Path(os.environ.get("DECKANVIL_FORGE_USER_DIR") or forge_dir.parent / "forge-user")
    report = run_checks(ForgeEnv(forge_dir, user_dir), cache_dir=Path(os.environ.get("DECKANVIL_CACHE_DIR", "data/cache")))
    assert report.ok, report.markdown()
    assert {s.key for s in report.steps if s.status == "ok"} >= {"install", "index", "compile", "sim", "record", "pilot"}


def _replay(run_dir: Path, game: int) -> dict:
    import gzip
    import json

    with gzip.open(run_dir / "games" / f"game-{game:03d}.json.gz", "rt", encoding="utf-8") as f:
        return json.load(f)


def _record(tmp_path: Path, name: str, **kw):
    from deckanvil.forgecheck import SMOKE_DECKS
    from deckanvil.scryfall import CardDB
    from deckanvil.viewer.recorder import record_games

    forge_dir = Path(FORGE_DIR)
    user_dir = Path(os.environ.get("DECKANVIL_FORGE_USER_DIR") or forge_dir.parent / "forge-user")
    cache = Path(os.environ.get("DECKANVIL_CACHE_DIR", "data/cache"))
    root = Path(__file__).resolve().parents[1]
    mine, opp = (root / p for p in SMOKE_DECKS)
    return record_games(ForgeEnv(forge_dir, user_dir), mine, opp, db=CardDB(cache / "cards.json"),
                        out_dir=tmp_path / name, seed=20261211, timeout=300, cache_dir=cache, **kw)


def test_same_seed_same_game_alone_or_in_batch(tmp_path: Path):
    """A3：同一個種子的第 N 局，單獨跑和放在整批裡跑都打得一模一樣（雙方 Forge AI）。"""
    _record(tmp_path, "batch", games=3)
    _record(tmp_path, "alone", games=1, first_game=2)
    batch, alone = _replay(tmp_path / "batch", 2), _replay(tmp_path / "alone", 2)
    # 只有結束時的「Match Duration 0m : 01s」是實際耗時，每次都不同
    events = lambda r: [(s["kind"], re.sub(r"Match Duration .*", "Match Duration", s["text"]))  # noqa: E731
                        for s in r["steps"]]
    assert events(batch) == events(alone) and len(batch["steps"]) > 50
    assert [s["state"] for s in batch["steps"]] == [s["state"] for s in alone["steps"]]
    assert {k: batch["result"][k] for k in ("winner", "turns")} == {k: alone["result"][k] for k in ("winner", "turns")}


def test_same_seed_same_opening_with_llm_seat(tmp_path: Path):
    """A3：有 LLM 駕駛時，至少起手和牌庫順序一樣（洗牌發生在任何決策之前）。用 forge 後端，不呼叫 LLM。"""
    from deckanvil.pilot.backends import ForgeBackend

    _record(tmp_path, "batch", games=2, agents={0: ForgeBackend()})
    _record(tmp_path, "alone", games=1, first_game=1, agents={0: ForgeBackend()})
    hands = lambda r: [[c["name"] for c in p["zones"]["hand"]] for p in r["steps"][0]["state"]["players"]]  # noqa: E731
    batch, alone = _replay(tmp_path / "batch", 1), _replay(tmp_path / "alone", 1)
    assert hands(batch) == hands(alone) and all(hands(batch))
