"""DeckAnvil.exe 的更新：查版本、核對、換檔、失敗時原本的 exe 不動；有對局或更新在跑時的限制。不連網。"""

from __future__ import annotations

import hashlib
import io
import json
import urllib.error
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil import selfupdate
from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB
from deckanvil.viewer import forgesetup
from deckanvil.viewer.server import create_app
from featuremark import feature

NEW = b"new exe"


def release_json(tag="v9.0.0", data=NEW, **asset) -> bytes:
    return json.dumps({"tag_name": tag, "assets": [{
        "name": "DeckAnvil.exe", "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
        "browser_download_url": f"{selfupdate.DOWNLOADS}{tag}/DeckAnvil.exe", **asset}]}).encode()


def opener(info: bytes = release_json(), data: bytes = NEW):
    return lambda req, timeout=0: io.BytesIO(info if req.full_url == selfupdate.LATEST else data)


@pytest.fixture
def exe(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(selfupdate, "probe", lambda p: None)
    path = tmp_path / "app" / "DeckAnvil.exe"
    path.parent.mkdir()
    path.write_bytes(b"old exe")
    return path


@feature("settings.update.app")
def test_versions():
    assert selfupdate.is_newer("v0.10.0", "0.9.9") and selfupdate.is_newer("0.2.1.1", "0.2.1")
    assert not selfupdate.is_newer("v0.2.1", "0.2.1") and not selfupdate.is_newer("0.2.0", "0.2.1")


@feature("settings.update.app")
def test_update_replaces_the_exe_and_cleans_up(exe: Path, tmp_path: Path):
    latest = selfupdate.fetch_latest(opener())
    fresh = selfupdate.prepare(latest, exe, tmp_path / "cache", opener=opener(), log=lambda s: None)
    assert exe.read_bytes() == b"old exe"  # 準備好了還沒換
    selfupdate.swap(fresh, exe)
    assert exe.read_bytes() == NEW and selfupdate.old_path(exe).read_bytes() == b"old exe"
    selfupdate.clean_old(exe)
    assert [p.name for p in exe.parent.iterdir()] == ["DeckAnvil.exe"]


@feature("settings.update.app")
@pytest.mark.parametrize("info, data, why", [
    (release_json(), b"bad exe", "雜湊值不符"),
    (release_json(digest=None), NEW, "沒有可以核對"),
    (release_json(browser_download_url="https://evil.example/DeckAnvil.exe"), NEW, "沒有可以核對"),
])
def test_bad_downloads_are_refused(exe: Path, tmp_path: Path, info, data, why):
    latest = selfupdate.fetch_latest(opener(info))
    with pytest.raises(RuntimeError, match=why):
        selfupdate.prepare(latest, exe, tmp_path / "cache", opener=opener(info, data), log=lambda s: None)
    assert exe.read_bytes() == b"old exe" and len(list(exe.parent.iterdir())) == 1


@feature("settings.update.app")
def test_a_new_version_that_does_not_run_is_not_installed(exe: Path, tmp_path: Path, monkeypatch):
    def broken(path):
        raise RuntimeError("跑不起來")

    monkeypatch.setattr(selfupdate, "probe", broken)
    with pytest.raises(RuntimeError, match="跑不起來"):
        selfupdate.prepare(selfupdate.fetch_latest(opener()), exe, tmp_path / "cache", opener=opener(), log=lambda s: None)
    assert exe.read_bytes() == b"old exe" and len(list(exe.parent.iterdir())) == 1


@feature("settings.update.app")
def test_failed_swap_puts_the_old_exe_back(exe: Path, tmp_path: Path):
    with pytest.raises(RuntimeError, match="沒辦法換掉"):
        selfupdate.swap(tmp_path / "missing.exe", exe)
    assert exe.read_bytes() == b"old exe"


@feature("settings.update.app")
def test_private_or_missing_release_is_explained():
    def not_found(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    with pytest.raises(RuntimeError, match="還沒公開"):
        selfupdate.fetch_latest(not_found)


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    (tmp_path / "forge").mkdir()
    (tmp_path / "forge" / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"jar")
    monkeypatch.setattr(forgesetup, "java_status", lambda env: {"ok": True, "version": "17", "problem": None})
    return create_app(tmp_path, ForgeEnv(tmp_path / "forge", tmp_path / "forge-user"), CardDB(tmp_path / "cards.json"))


@feature("settings.update.app", "settings.update.forge")
def test_other_sites_cannot_start_an_update(app):
    client = TestClient(app)
    for path in ("/api/app/update", "/api/app/update/check", "/api/forge/update", "/api/forge/check"):
        assert client.post(path, content="{}", headers={"Content-Type": "text/plain"}).status_code == 422, path


@feature("settings.update.forge")
def test_games_cannot_start_while_forge_is_updating(app):
    client = TestClient(app)
    app.state.forge_busy = lambda: True
    for path, body in (("/api/battles", {"mine": "decks/a.txt", "opponent": "decks/a.txt", "games": 1}),
                       ("/api/tournaments", {"players": [], "swiss_rounds": 1, "top_cut": 0})):
        r = client.post(path, json=body)
        assert r.status_code == 409 and "Forge 正在安裝或更新" in r.json()["detail"], r.text
