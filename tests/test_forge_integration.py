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


def _record(tmp_path: Path, name: str, decks: tuple[Path, Path] | None = None, **kw):
    from deckanvil.forgecheck import SMOKE_DECKS
    from deckanvil.scryfall import CardDB
    from deckanvil.viewer.recorder import record_games

    forge_dir = Path(FORGE_DIR)
    user_dir = Path(os.environ.get("DECKANVIL_FORGE_USER_DIR") or forge_dir.parent / "forge-user")
    cache = Path(os.environ.get("DECKANVIL_CACHE_DIR", "data/cache"))
    root = Path(__file__).resolve().parents[1]
    mine, opp = decks or (root / p for p in SMOKE_DECKS)
    return record_games(ForgeEnv(forge_dir, user_dir), mine, opp, db=CardDB(cache / "cards.json"),
                        out_dir=tmp_path / name, timeout=300, cache_dir=cache, **{"seed": 20261211, **kw})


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


# 兩張 Flashback 都在墳場、其中一張可以打時，Forge 2.0.16 的 AI 會無窮遞迴
FLASHBACK = """Deck
4 Flashback
4 Abrade
4 Sear
4 Howlsquad Heavy
4 Burnout Bashtronaut
4 Stock Up
4 Steam Vents
4 Stormcarved Coast
4 Riverpyre Verge
24 Mountain
"""
# Howlsquad Heavy 讓好幾隻鬼怪同時必須攻擊，AI 用好幾條執行緒決定攻擊順序
GOBLINS = """Deck
1 Bitter Triumph
4 Boggart Cursecrafter
4 Boggart Mischief
4 Bolg's Company
4 Burnout Bashtronaut
3 Champion of the Weird
2 Dark Fortress
4 Eclipsed Realms
1 Grub, Storied Matriarch
4 Grub's Command
4 Howlsquad Heavy
6 Mountain
4 Mudbutton Cursetosser
2 Requiting Hex
4 Secluded Courtyard
7 Swamp
2 The Great Goblin
"""


@pytest.mark.parametrize("text, mirror, game, seed, trigger", [
    (FLASHBACK, True, 4, 20261211, "StackOverflowError: AI 遞迴超過"),
    (GOBLINS, False, 2, 20261212, None),
], ids=["recursion", "attackers"])
def test_same_seed_same_game_despite_forge_ai_bugs(tmp_path: Path, text, mirror, game, seed, trigger):
    """A3：這兩局在 2026-12-12 修正之前，每次重打都可能不一樣（見 docs/training-interface.md A3）。"""
    deck = tmp_path / "deck.txt"
    deck.write_text(text, encoding="utf-8")
    opponent = deck if mirror else Path(__file__).resolve().parents[1] / "decks" / "example-azorius-control.txt"
    runs = []
    for n in range(3):
        run = _record(tmp_path, f"run{n}", decks=(deck, opponent), games=1, only=[game], seed=seed)
        # 只有結束時的「Match Duration 0m : 01s」是實際耗時，每次都不同
        runs.append([(s["kind"], re.sub(r"Match Duration .*", "", s["text"]), s["state"])
                     for s in _replay(run.out_dir, game)["steps"]])
    if trigger:
        log = (tmp_path / "run0" / "recorder.log").read_text(encoding="utf-8")
        assert trigger in log, "這一局沒有碰到 AI 的無窮遞迴，測不到東西（Forge 修好了？）"
    assert len(runs[0]) > 50 and runs[0] == runs[1] == runs[2]


def test_same_seed_same_opening_with_llm_seat(tmp_path: Path):
    """A3：有 LLM 駕駛時，至少起手和牌庫順序一樣（洗牌發生在任何決策之前）。用 forge 後端，不呼叫 LLM。"""
    from deckanvil.pilot.backends import ForgeBackend

    _record(tmp_path, "batch", games=2, agents={0: ForgeBackend()})
    _record(tmp_path, "alone", games=1, first_game=1, agents={0: ForgeBackend()})
    hands = lambda r: [[c["name"] for c in p["zones"]["hand"]] for p in r["steps"][0]["state"]["players"]]  # noqa: E731
    batch, alone = _replay(tmp_path / "batch", 1), _replay(tmp_path / "alone", 1)
    assert hands(batch) == hands(alone) and all(hands(batch))
