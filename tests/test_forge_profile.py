"""Forge 的設定檔跟著專案走：專案改名或搬家後，啟動 Forge 前自動改對路徑。"""

from __future__ import annotations

from pathlib import Path

import pytest

from deckanvil import cli
from deckanvil.forge import ForgeEnv
from deckanvil.viewer import recorder, tourneyrun
from featuremark import feature
from test_bulk_battle import _fake_env

OLD = "userDir=/old/mtg-test/forge-user/\ncacheDir=/old/mtg-test/forge-user/cache/\n"


def profile(env: ForgeEnv) -> Path:
    return env.forge_dir / "forge.profile.properties"


def settings(env: ForgeEnv) -> dict[str, str]:
    return dict(x.split("=", 1) for x in profile(env).read_text(encoding="utf-8").splitlines() if "=" in x)


@pytest.fixture
def env(tmp_path: Path) -> ForgeEnv:
    (tmp_path / "forge").mkdir()
    return ForgeEnv(tmp_path / "forge", tmp_path / "forge-user")


@feature("cli.forge_path")
def test_renamed_project_is_picked_up(env: ForgeEnv):
    user = env.user_dir.resolve().as_posix() + "/"
    assert env.ensure_profile()  # 還沒有設定檔：寫一份
    assert settings(env) == {"userDir": user, "cacheDir": user + "cache/"}
    before = profile(env).stat().st_mtime_ns
    assert not env.ensure_profile()  # 本來就對：不動檔案
    assert profile(env).stat().st_mtime_ns == before

    profile(env).write_text(OLD, encoding="utf-8")
    assert env.ensure_profile()
    assert settings(env) == {"userDir": user, "cacheDir": user + "cache/"}


@feature("cli.forge_path")
def test_own_settings_are_kept(env: ForgeEnv):
    profile(env).write_text("# 我的設定\ncardPicsDir=/pics/\nuserDir=/old/forge-user/\ncacheDir=/big-disk/cache/\n", encoding="utf-8")
    assert env.ensure_profile()
    assert settings(env) == {"cardPicsDir": "/pics/", "cacheDir": "/big-disk/cache/", "userDir": env.user_dir.resolve().as_posix() + "/"}
    assert "# 我的設定" in profile(env).read_text(encoding="utf-8")
    assert not env.ensure_profile()


@feature("cli.forge_path")
def test_every_way_to_play_fixes_the_path_first(tmp_path: Path, monkeypatch):
    env, deck = _fake_env(tmp_path, monkeypatch)
    right = env.user_dir.resolve().as_posix() + "/"

    class Reached(Exception):
        pass

    def stop(*a, **kw):
        raise Reached

    def stale_then(run) -> None:
        profile(env).write_text(OLD, encoding="utf-8")
        with pytest.raises(Reached):
            run()
        assert settings(env)["userDir"] == right

    monkeypatch.setattr(recorder, "build_recorder", stop)
    stale_then(lambda: recorder.record_games(env, deck, deck, games=1, db=None, out_dir=tmp_path / "r", cache_dir=tmp_path / "cache"))
    stale_then(lambda: tourneyrun.prepare(env, [deck], None, tmp_path / "cache"))
    monkeypatch.setattr(cli, "_deck_files", stop)
    stale_then(lambda: cli.main(["forge-sim", str(deck), "--forge-dir", str(env.forge_dir), "--user-dir", str(env.user_dir)]))
