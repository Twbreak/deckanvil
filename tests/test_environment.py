"""A3：每批結果記下的執行環境（DeckAnvil 版本和 git commit、Forge 版本）。只讀 git，不改任何東西。"""

from __future__ import annotations

import subprocess
from pathlib import Path

from deckanvil import environment as envinfo
from deckanvil.forge import ForgeEnv
from featuremark import feature


@feature("results.environment")
def test_deckanvil_commit_matches_git():
    envinfo.deckanvil_info.cache_clear()
    info = envinfo.deckanvil_info()
    assert info["version"]
    if (envinfo.REPO / ".git").exists():
        head = subprocess.run(["git", "-C", str(envinfo.REPO), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()
        assert info["commit"] == head and isinstance(info["dirty"], bool)


@feature("results.environment")
def test_no_git_folder_means_no_commit(tmp_path: Path, monkeypatch):
    """裝成套件（沒有 .git）時不去猜 commit。"""
    monkeypatch.setattr(envinfo, "REPO", tmp_path)
    envinfo.deckanvil_info.cache_clear()
    try:
        assert envinfo.deckanvil_info()["commit"] is None and envinfo.deckanvil_info()["dirty"] is None
    finally:
        envinfo.deckanvil_info.cache_clear()


@feature("results.environment")
def test_forge_version_and_fingerprint(tmp_path: Path):
    forge = tmp_path / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.17-SNAPSHOT-jar-with-dependencies.jar").write_bytes(b"x")
    info = envinfo.forge_info(ForgeEnv(forge, tmp_path / "user"))
    assert info["version"] == "2.0.17-SNAPSHOT" and info["channel"] == "snapshot" and info["fingerprint"]
    assert envinfo.forge_info(ForgeEnv(tmp_path / "none", tmp_path / "user"))["version"] is None
    assert set(envinfo.environment(ForgeEnv(forge, tmp_path / "user"))) == {"deckanvil", "forge", "python", "os"}
