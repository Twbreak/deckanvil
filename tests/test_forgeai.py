"""Forge AI 的難度和風格（viewer/forgeai.py）：選單、駕駛名稱、合併成 Forge 的設定檔。"""

from __future__ import annotations

from pathlib import Path

import pytest

from deckanvil.forge import ForgeEnv
from deckanvil.viewer import forgeai
from deckanvil.viewer.forgeai import LEVELS, ForgeAi, java_args, profile_dir, read_props, replay_job, run_meta
from deckanvil.viewer.runs import is_forge_pilot

from featuremark import feature

DEFAULT = """# 註解=不算
PLAY_AGGRO=false
AI_IN_DANGER_THRESHOLD=4

FLAT_MC_RISK_WEIGHT=100
FLAT_MC_MAX_CANDIDATES=5
FLAT_MC_TURN_BUDGET_MS=2000
"""  # 跟真的一樣，Default 沒有寫 FLAT_MC_ATTACK
RECKLESS = DEFAULT.replace("AGGRO=false", "AGGRO=true").replace("RISK_WEIGHT=100", "RISK_WEIGHT=40").replace("=2000", "=1500") + "FLAT_MC_ATTACK=false\n"


@pytest.fixture
def env(tmp_path: Path) -> ForgeEnv:
    ai = tmp_path / "forge" / "res" / "ai"
    ai.mkdir(parents=True)
    for name, text in {"Default": DEFAULT, "Reckless": RECKLESS, "Hard": DEFAULT, "Hardest": DEFAULT, "Zany": DEFAULT}.items():
        (ai / f"{name}.ai").write_text(text, encoding="utf-8")
    return ForgeEnv(tmp_path / "forge", tmp_path / "user")


@feature("battle.forge_level", "battle.forge_style")
def test_levels_and_styles_are_separate_lists(env: ForgeEnv, tmp_path: Path):
    options = forgeai.options(env)
    assert [x["label"] for x in options["levels"]] == ["快速", "普通", "困難", "最難"]
    # Forge 的 Hard、Hardest 只差試算的量，是難度；不認得的檔照檔名列在後面
    assert options["styles"] == [{"id": "Default", "label": "預設"}, {"id": "Reckless", "label": "莽撞"},
                                 {"id": "Zany", "label": "Zany"}]
    assert forgeai.styles(ForgeEnv(tmp_path / "none", tmp_path / "user")) == ["Default"]
    assert forgeai.problem(env, ForgeAi("Hardest", "Reckless")) is None
    assert forgeai.problem(env, ForgeAi("Hardest", "Hard")) == "Forge 沒有「Hard」這個風格"
    assert forgeai.problem(env, ForgeAi("Impossible")) == "沒有「Impossible」這個難度"


@feature("battle.forge_level", "battle.forge_style")
def test_profile_combines_the_amount_of_the_level_with_the_style(env: ForgeEnv, tmp_path: Path):
    out = profile_dir(env, tmp_path / "cache")
    props = lambda name: read_props((out / f"{name}.ai").read_text(encoding="utf-8"))  # noqa: E731
    mixed = props("Reckless@Hardest")
    level = LEVELS["Hardest"].props
    assert mixed["PLAY_AGGRO"] == "true" and mixed["FLAT_MC_RISK_WEIGHT"] == "40"  # 莽撞自己有主張的照莽撞
    assert mixed["FLAT_MC_MAX_CANDIDATES"] == str(level["FLAT_MC_MAX_CANDIDATES"])
    assert mixed["FLAT_MC_TURN_BUDGET_MS"] == "6000"  # 試算的量一定照難度，不管風格寫多少
    assert mixed["AI_IN_DANGER_THRESHOLD"] == "6"  # 莽撞跟預設一樣，就是沒有主張
    assert props("Default@Hardest")["FLAT_MC_RISK_WEIGHT"] == "140"
    # 會試算的難度連攻擊也試算，不管風格寫什麼：沒打開時試算比不試算還弱
    assert all(props(f"{s}@{v}")["FLAT_MC_ATTACK"] == "true" for s in ("Default", "Reckless") for v in ("Normal", "Hard", "Hardest"))
    # 這一版 Forge 沒有的鍵不能寫進去，不然 Forge 開不起來
    assert set(mixed) == set(read_props(RECKLESS))
    # --ai-dir 會取代整個 res/ai，所以原本的也要在；Forge 自己的檔案不動
    assert (out / "Zany.ai").read_text(encoding="utf-8") == DEFAULT
    assert (env.forge_dir / "res" / "ai" / "Reckless.ai").read_text(encoding="utf-8") == RECKLESS
    assert not list(env.forge_dir.glob("res/ai/*@*"))

    assert profile_dir(env, tmp_path / "cache") == out  # 沒變就用同一份
    (env.forge_dir / "res" / "ai" / "Default.ai").write_text(DEFAULT + "NEW_KEY=1\n", encoding="utf-8")
    fresh = profile_dir(env, tmp_path / "cache")  # 換了 Forge 版本：重做，舊的清掉
    assert [p.name for p in (tmp_path / "cache" / "forge-ai").iterdir()] == [fresh.name] != [out.name]


@feature("battle.forge_level", "battle.forge_style")
def test_command_and_run_json_only_mention_what_was_chosen(env: ForgeEnv, tmp_path: Path):
    cache = tmp_path / "cache"
    assert java_args(env, cache, None) == [] and run_meta(None) == {"forge_levels": None, "forge_styles": None}
    # 只選風格：用 Forge 原本的設定檔，不試算
    assert java_args(env, cache, {1: ForgeAi(style="Reckless")}) == ["--ai", "1=Reckless"]
    assert run_meta({1: ForgeAi(style="Reckless")}) == {"forge_levels": None, "forge_styles": {"1": "Reckless"}}
    seats = {1: ForgeAi("Hard", "Reckless"), 0: ForgeAi("Hardest")}
    args = java_args(env, cache, seats)
    assert args == ["--ai-dir", str(profile_dir(env, cache).resolve()), "--ai", "0=Default@Hardest", "--search", "0=max",
                    "--ai", "1=Reckless@Hard", "--search", "1=on"]
    assert run_meta(seats) == {"forge_levels": {"0": "Hardest", "1": "Hard"}, "forge_styles": {"0": "Default", "1": "Reckless"}}


@feature("pilot.tactics")
def test_replaying_a_game_uses_the_same_ai(env: ForgeEnv, tmp_path: Path):
    """推演重打時的 AI 設定跟錄的時候一樣；再試一次用的那份只有試算時間不同。"""
    cache = tmp_path / "cache"
    assert replay_job(env, cache, None) is None
    assert replay_job(env, cache, {1: ForgeAi(style="Reckless")}) == {
        "profiles": {"1": "Reckless"}, "search": {}, "retry_profiles": {"1": "Reckless"}}
    out = profile_dir(env, cache)
    assert replay_job(env, cache, {1: ForgeAi("Hardest")}) == {
        "dir": str(out.resolve()), "profiles": {"1": "Default@Hardest"}, "search": {"1": "max"},
        "retry_profiles": {"1": "Default@Hardest+"}}
    a, b = (read_props((out / f"Default@Hardest{x}.ai").read_text(encoding="utf-8")) for x in ("", "+"))
    assert {k: (a[k], b[k]) for k in a if a[k] != b[k]} == {"FLAT_MC_TURN_BUDGET_MS": ("6000", "60000")}


@pytest.mark.parametrize("ai, label", [
    (ForgeAi(), "Forge AI"), (ForgeAi("Hardest"), "Forge AI・最難"), (ForgeAi("Normal", "Zany"), "Forge AI・普通・Zany"),
    (ForgeAi(style="Reckless"), "Forge AI・快速・莽撞"),  # 以前的「Forge AI・莽撞」有試算，不能寫成一樣
])
def test_pilot_label(ai: ForgeAi, label: str):
    assert ai.label == label and is_forge_pilot(label)
