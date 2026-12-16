"""規則情境測試的共用設定：整批情境共用一個真的 Forge 行程。沒有設定 DECKANVIL_FORGE_DIR 就全部略過。

什麼都不會寫進 Forge 資料夾、forge-user/ 或 data/cache/：在臨時資料夾放一份指向 Forge 的連結，有自己的
forge.profile.properties、使用者資料和編譯結果。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rulestable import Forge, Table, jvm_command  # noqa: E402

RUNNER = Path(__file__).resolve().parents[2] / "tools" / "rules-scenarios" / "src" / "ScenarioRunner.java"


def pytest_collection_modifyitems(items):
    """每個情境都要寫依據。沒有 Forge 也會檢查。"""
    here = Path(__file__).resolve().parent
    if missing := [i.name for i in items if i.path.parent == here and not getattr(i.function, "basis", None)]:
        raise pytest.UsageError(f"規則情境要用 @scenario(...) 寫依據，見 docs/rules-scenarios.md：{missing}")


def _link(src: Path, dst: Path) -> None:
    """連結過去；Windows 沒開開發人員模式時不能建立符號連結，改成複製。"""
    try:
        dst.symlink_to(src, target_is_directory=src.is_dir())
    except OSError:
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, dst)


@pytest.fixture(scope="session")
def forge(tmp_path_factory):
    real = os.environ.get("DECKANVIL_FORGE_DIR")
    if not real:
        pytest.skip("沒有設定 DECKANVIL_FORGE_DIR（真的 Forge 才跑）")
    from deckanvil.forge import ForgeEnv, write_card_loading
    from deckanvil.viewer import recorder

    tmp = tmp_path_factory.mktemp("rules")
    home = tmp / "forge"
    home.mkdir()
    for f in Path(real).resolve().iterdir():
        if f.name != "forge.profile.properties":
            _link(f, home / f.name)
    env = ForgeEnv(home, tmp / "forge-user")
    env.write_profile()
    write_card_loading(env, True)
    classes = recorder._compile(env, tmp / "classes", "ScenarioRunner",
                                [*sorted(recorder.PLAY_SOURCES.rglob("*.java")), RUNNER], None, "規則情境（tools/rules-scenarios）")
    f = Forge(jvm_command(env, classes), home, tmp / "forge.log")
    yield f
    f.close()


@pytest.fixture
def table(forge):
    """擺一個盤面：table(me={...}, opp={...}, human=False)。一個測試可以擺好幾次。"""
    opened: list[Table] = []

    def deal(me: dict, opp: dict, **kw) -> Table:
        if opened:
            opened.pop().close()
        opened.append(Table(forge, me, opp, **kw))
        return opened[0]

    yield deal
    for t in opened:
        t.close()
