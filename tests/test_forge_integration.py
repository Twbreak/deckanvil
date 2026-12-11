"""接真的 Forge 跑 forge-check 的整套檢查（每個 Forge 行程要啟動 10 秒以上，全部約一兩分鐘）。

平常 uv run pytest 會跳過；換了 Forge 版本、改了錄製器或 LLM 駕駛之後，指定 Forge 位置再跑：

    $env:DECKANVIL_FORGE_DIR = "D:\\code\\mtg-test\\forge"; uv run pytest tests/test_forge_integration.py -s

forge-user 預設是 Forge 資料夾旁邊的 forge-user/（可以用 DECKANVIL_FORGE_USER_DIR 指定）。
卡牌索引、錄製器編譯檔、Scryfall 快取用 data/cache/（DECKANVIL_CACHE_DIR 可以換）。
失敗時報告寫在 data/forge-check/，跟 deckanvil forge-check 一樣。
"""

import os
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
