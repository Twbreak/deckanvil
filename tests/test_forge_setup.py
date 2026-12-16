"""網頁安裝 Forge 的伺服器端：Java 檢查、什麼情況不給裝。畫面在 tests/e2e/test_e2e_battle.py。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB
from deckanvil.viewer import forgesetup, recorder
from deckanvil.viewer.server import create_app
from featuremark import feature


@feature("battle.forge_setup")
@pytest.mark.parametrize("java, javac, ok, problem", [
    ('openjdk version "17.0.18" 2026-01-20', "javac 17.0.18", True, None),
    ('openjdk version "25" 2025-09-16', "javac 25", True, None),
    ("", "", False, "找不到 Java"),
    # macOS 沒裝 JDK：/usr/bin/java、/usr/bin/javac 都在，只印一句話
    ("The operation couldn’t be completed. Unable to locate a Java Runtime.", "", False, "找不到 Java"),
    ('java version "1.8.0_401"', "javac 1.8.0_401", False, "太舊"),
    ('openjdk version "21.0.2" 2024-01-16', "", False, "沒有 JDK"),
    ('openjdk version "21.0.2" 2024-01-16', "javac 11.0.2", False, "沒有 JDK"),
])
def test_java_status(tmp_path: Path, monkeypatch, java, javac, ok, problem):
    monkeypatch.setattr(forgesetup, "_version_line", lambda cmd: java if cmd[0] == "java" else javac)
    monkeypatch.setattr(recorder, "_javac", lambda env: "javac")
    got = forgesetup.java_status(ForgeEnv(tmp_path / "forge", tmp_path / "forge-user"))
    assert got["ok"] is ok and (problem is None or problem in got["problem"])


@pytest.fixture
def client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setattr(forgesetup, "java_status", lambda env: {"ok": True, "version": "17", "problem": None})
    monkeypatch.setattr(forgesetup.forgeupdate, "update", lambda env, **kw: pytest.fail("不該開始安裝"))
    return TestClient(create_app(tmp_path, ForgeEnv(tmp_path / "forge", tmp_path / "forge-user"),
                                 CardDB(tmp_path / "cards.json")))


@feature("battle.forge_setup")
def test_install_is_refused_when_forge_exists(client: TestClient, tmp_path: Path):
    (tmp_path / "forge").mkdir()
    (tmp_path / "forge" / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"jar")
    r = client.post("/api/forge/install", json={"channel": "release"})
    assert r.status_code == 409 and "已經裝好" in r.json()["detail"]


@feature("battle.forge_setup")
def test_install_is_refused_without_jdk(client: TestClient, monkeypatch):
    monkeypatch.setattr(forgesetup, "java_status", lambda env: {"ok": False, "version": None, "problem": "找不到 Java"})
    assert client.post("/api/forge/install", json={"channel": "release"}).status_code == 409


@feature("battle.forge_setup")
def test_other_sites_cannot_start_an_install(client: TestClient):
    """別的網站的表單只能送 text/plain 之類的內容，不能讓它觸發下載。"""
    for headers in ({"Content-Type": "text/plain"}, {}):
        assert client.post("/api/forge/install", content='{"channel": "release"}', headers=headers).status_code == 422
