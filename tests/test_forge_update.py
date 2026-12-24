"""Forge 更新相關的測試：三個會妨礙更新的問題，加上 forge-update 的流程和 forge-check 的報修報告。

1. 快取 key 只看 jar 檔名：每日快照的 jar 同名，換了快照卻沿用舊的卡牌索引和錄製器。
2. 卡牌索引沒讀 forge-user/custom/cards/：自己寫的腳本會被當成「Forge 沒有」擋下來。
3. 升級是先刪舊版再裝新版：新版改了內部 API 時，舊版已經沒了。

這裡全部不連網、不跑真的 Forge（用假的 jar 和卡片腳本 zip）；真的 Forge 見 test_forge_integration.py。
"""

import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from featuremark import feature
from fastapi.testclient import TestClient

from deckanvil import forge, forgecheck, forgeupdate
from deckanvil.forge import (ForgeEnv, builtin_card_index, check_deck, custom_card_index, forge_card_index,
                             forge_fingerprint, index_cache_path)
from deckanvil.forgecheck import CheckReport, Step
from deckanvil.forgeupdate import Installed, Release
from deckanvil.scryfall import CardDB, CardNotFound
from deckanvil.viewer import recorder
from deckanvil.viewer.server import create_app

T0 = 1_760_000_000  # 固定的修改時間，測試才不會因為檔案系統的時間精度不同而不穩


def make_forge(folder: Path, version: str = "2.0.16", cards: dict[str, str] | None = None,
               mtime: int = T0, jar: bytes = b"jar") -> ForgeEnv:
    """假的 Forge：jar 和 res/cardsfolder/cardsfolder.zip（卡名 → 卡片腳本的其他行）。"""
    cards = {"Lightning Bolt": "", "Mountain": ""} if cards is None else cards
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("forge-gui-desktop-*.jar"):
        old.unlink()
    jar_path = folder / f"forge-gui-desktop-{version}-jar-with-dependencies.jar"
    jar_path.write_bytes(jar)
    zp = folder / "res" / "cardsfolder" / "cardsfolder.zip"
    zp.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zp, "w") as z:
        for name, extra in cards.items():
            z.writestr(f"{name[0].lower()}/{name.lower().replace(' ', '_')}.txt", f"Name:{name}\n{extra}")
    os.utime(jar_path, (mtime, mtime))
    os.utime(zp, (mtime, mtime))
    return ForgeEnv(folder, folder.parent / "forge-user")


def write_custom(env: ForgeEnv, name: str, extra: str = "") -> Path:
    p = env.user_dir / "custom" / "cards" / name[0].lower() / f"{name.lower().replace(' ', '_')}.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"Name:{name}\nManaCost:1 G\nTypes:Creature Bear\nPT:2/2\n{extra}", encoding="utf-8")
    return p


# ================================================================ 1. 快取 key：每日快照的 jar 同名


def test_same_named_snapshot_gets_new_fingerprint_and_index(tmp_path: Path):
    """換了一版每日快照（jar 同名、卡片腳本多了新牌）：指紋、索引快取檔都要換，新牌要查得到。"""
    cache = tmp_path / "cache"
    env = make_forge(tmp_path / "forge", "2.0.17-SNAPSHOT", {"Old Card": ""}, mtime=T0)
    fp1, path1 = forge_fingerprint(env), index_cache_path(env, cache)
    assert "new card" not in forge_card_index(env, cache)

    make_forge(tmp_path / "forge", "2.0.17-SNAPSHOT", {"Old Card": "", "New Card": ""}, mtime=T0 + 86400)
    assert forge_fingerprint(env) != fp1
    assert index_cache_path(env, cache) != path1
    assert check_deck(["New Card"], forge_card_index(env, cache)) == ([], [])
    assert sorted(p.name for p in cache.glob("forge_cards_*.json")) == sorted([path1.name, index_cache_path(env, cache).name])


def test_fingerprint_changes_when_only_jar_changes(tmp_path: Path):
    env = make_forge(tmp_path / "forge", "2.0.17-SNAPSHOT", jar=b"build 1")
    fp = forge_fingerprint(env)
    make_forge(tmp_path / "forge", "2.0.17-SNAPSHOT", jar=b"build 2, a bit longer")
    assert forge_fingerprint(env) != fp


def test_fingerprint_survives_folder_rename(tmp_path: Path):
    """forge-update 在 forge.staging/ 建好索引、編譯好錄製器，改名成 forge/ 之後要繼續用，不能重建。"""
    env = make_forge(tmp_path / "forge.staging")
    before = (forge_fingerprint(env), index_cache_path(env, tmp_path).name, recorder.recorder_key(env))
    (tmp_path / "forge.staging").rename(tmp_path / "forge")
    moved = ForgeEnv(tmp_path / "forge", env.user_dir)
    assert (forge_fingerprint(moved), index_cache_path(moved, tmp_path).name, recorder.recorder_key(moved)) == before


def test_legacy_index_named_by_jar_only_is_ignored(tmp_path: Path):
    """以前的快取檔只用 jar 檔名命名，可能是別的快照建的：不能再拿來用。"""
    cache = tmp_path / "cache"
    env = make_forge(tmp_path / "forge", "2.0.17-SNAPSHOT", {"New Card": ""})
    cache.mkdir()
    (cache / f"forge_cards_{env.jar.stem}.json").write_text(json.dumps({"stale card": []}), encoding="utf-8")
    index = forge_card_index(env, cache)
    assert "new card" in index and "stale card" not in index


def test_recorder_recompiles_for_new_snapshot(tmp_path: Path):
    env = make_forge(tmp_path / "forge", "2.0.17-SNAPSHOT", mtime=T0)
    key = recorder.recorder_key(env)
    make_forge(tmp_path / "forge", "2.0.17-SNAPSHOT", {"Another": ""}, mtime=T0 + 60)
    assert recorder.recorder_key(env) != key


# ================================================================ 2. 自己寫的卡片腳本（forge-user/custom/cards/）


def test_custom_cards_are_not_reported_missing(tmp_path: Path):
    env = make_forge(tmp_path / "forge", cards={"Mountain": ""})
    assert check_deck(["Brand New Bear"], forge_card_index(env, tmp_path / "cache"))[0] == ["Brand New Bear"]
    write_custom(env, "Brand New Bear")
    assert check_deck(["Brand New Bear", "Mountain"], forge_card_index(env, tmp_path / "cache")) == ([], [])


def test_custom_cards_picked_up_without_restart(tmp_path: Path):
    """內建卡牌的索引記在記憶體裡，但自己寫的腳本每次重讀：viewer 不用重開就看得到新加的。"""
    env = make_forge(tmp_path / "forge")
    cache = tmp_path / "cache"
    first = forge_card_index(env, cache)
    write_custom(env, "Brand New Bear")
    assert "brand new bear" not in first and "brand new bear" in forge_card_index(env, cache)


def test_builtin_script_wins_over_custom(tmp_path: Path):
    """同名時以 Forge 內建的為準（包括 AI:RemoveDeck 標記）；自己寫的 AI 標記也讀得到。"""
    env = make_forge(tmp_path / "forge", cards={"Weird Card": "AI:RemoveDeck:All\n"})
    write_custom(env, "Weird Card")
    write_custom(env, "Hard Combo", "AI:RemoveDeck:All\n")
    index = forge_card_index(env, tmp_path / "cache")
    assert index["weird card"] == ["All"]
    assert check_deck(["Hard Combo"], index) == ([], ["Hard Combo"])
    assert set(custom_card_index(env)) == {"weird card", "hard combo"}


def test_index_result_is_a_copy(tmp_path: Path):
    """呼叫端改回傳的 dict 不能弄髒記憶體裡的索引。"""
    env = make_forge(tmp_path / "forge")
    forge_card_index(env, tmp_path / "cache")["junk"] = []
    assert "junk" not in forge_card_index(env, tmp_path / "cache")


def test_viewer_deck_check_accepts_custom_card_without_restart(tmp_path: Path, monkeypatch):
    env = make_forge(tmp_path / "forge", cards={"Mountain": ""})
    db = CardDB(tmp_path / "cards.json")
    db.cards = {"mountain": {"name": "Mountain", "type_line": "Basic Land — Mountain", "mana_cost": ""},
                "brand new bear": {"name": "Brand New Bear", "type_line": "Creature — Bear", "mana_cost": "{1}{G}"}}

    def ensure(names):
        missing = [n for n in names if n not in db]
        if missing:
            raise CardNotFound("、".join(missing))

    monkeypatch.setattr(db, "ensure", ensure)
    client = TestClient(create_app(tmp_path, env, db))
    text = "Deck\n36 Mountain\n4 Brand New Bear\n"
    assert client.post("/api/decks/check", json={"text": text}).json()["forge_missing"] == ["Brand New Bear"]
    write_custom(env, "Brand New Bear")
    r = client.post("/api/decks/check", json={"text": text}).json()
    assert r["forge_checked"] is True and r["forge_missing"] == []


def test_custom_scripts_that_became_official(tmp_path: Path):
    env = make_forge(tmp_path / "forge", cards={"Brand New Bear": "", "Mountain": ""})
    official = write_custom(env, "Brand New Bear")
    write_custom(env, "Still Missing")
    assert forgeupdate.custom_now_official(env, builtin_card_index(env, tmp_path / "cache")) == [official]


# ================================================================ 3. 升級：先檢查、通過才換，舊版留著可以換回來


def _release(channel="release", version="2.0.17", data=b"", digest=True) -> Release:
    asset = f"forge-installer-{version}.tar.bz2"
    return Release(channel=channel, tag="forge-" + version if channel == "release" else "daily-snapshots",
                   asset=asset, url=f"https://example.invalid/{asset}", size=len(data), published="2026-12-10T00:00:00Z",
                   digest="sha256:" + hashlib.sha256(data).hexdigest() if digest and data else None)


class FakeResponse(io.BytesIO):
    headers: dict = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def fake_opener(routes: dict[str, bytes], seen: list | None = None):
    def opener(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        if seen is not None:
            seen.append(url)
        if url not in routes:
            raise AssertionError(f"沒預期會連到 {url}")
        return FakeResponse(routes[url])
    return opener


def forge_tarball(tmp_path: Path, version: str, nested: bool = False, cards=None) -> bytes:
    """假的 forge-installer-*.tar.bz2：裡面是一份假的 Forge（nested：多包一層資料夾）。"""
    src = tmp_path / f"src-{version}"
    make_forge(src, version, cards)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
        for p in sorted(src.rglob("*")):
            arc = p.relative_to(src).as_posix()
            tar.add(p, arcname=f"forge-{version}/{arc}" if nested else arc, recursive=False)
    shutil.rmtree(src)
    return buf.getvalue()


def test_fetch_release_and_snapshot_pick_installer_asset():
    assets = [{"name": "forge-installer-2.0.16.jar", "browser_download_url": "u-jar", "size": 1},
              {"name": "forge-installer-2.0.16.tar.bz2", "browser_download_url": "u-tar", "size": 287,
               "updated_at": "2026-11-11T01:39:36Z", "digest": "sha256:ab"}]
    snap = [{"name": "forge-installer-2.0.17-SNAPSHOT-12.09.tar.bz2", "browser_download_url": "old", "size": 1,
             "updated_at": "2026-12-09T19:00:00Z"},
            {"name": "forge-installer-2.0.17-SNAPSHOT-12.10.tar.bz2", "browser_download_url": "new", "size": 2,
             "updated_at": "2026-12-10T19:00:00Z"}]
    seen = []
    opener = fake_opener({
        f"{forgeupdate.API}/releases/latest": json.dumps({"tag_name": "forge-2.0.16", "assets": assets}).encode(),
        f"{forgeupdate.API}/releases/tags/daily-snapshots": json.dumps({"tag_name": "daily-snapshots",
                                                                         "published_at": "2025-02-20T00:00:00Z",
                                                                         "assets": snap}).encode(),
    }, seen)
    rel = forgeupdate.fetch_release("release", opener)
    assert (rel.asset, rel.url, rel.version, rel.digest) == ("forge-installer-2.0.16.tar.bz2", "u-tar", "2.0.16", "sha256:ab")
    snapshot = forgeupdate.fetch_release("snapshot", opener)
    assert (snapshot.url, snapshot.version, snapshot.published[:10]) == ("new", "2.0.17-SNAPSHOT-12.10", "2026-12-10")
    assert seen == [f"{forgeupdate.API}/releases/latest", f"{forgeupdate.API}/releases/tags/daily-snapshots"]


def test_fetch_release_without_installer_is_an_error():
    opener = fake_opener({f"{forgeupdate.API}/releases/latest": json.dumps({"tag_name": "x", "assets": []}).encode()})
    with pytest.raises(RuntimeError, match="forge-installer"):
        forgeupdate.fetch_release("release", opener)


def test_installed_reads_jar_name_or_info_file(tmp_path: Path):
    assert forgeupdate.installed(tmp_path / "nothing") is None
    make_forge(tmp_path / "forge", "2.0.16")
    assert forgeupdate.installed(tmp_path / "forge") == Installed("2.0.16", "release", None)
    make_forge(tmp_path / "snap", "2.0.17-SNAPSHOT")
    assert forgeupdate.installed(tmp_path / "snap").channel == "snapshot"
    forgeupdate.write_info(tmp_path / "snap", _release("snapshot", "2.0.17-SNAPSHOT-12.10"))
    assert forgeupdate.installed(tmp_path / "snap") == Installed(
        "2.0.17-SNAPSHOT-12.10", "snapshot", "forge-installer-2.0.17-SNAPSHOT-12.10.tar.bz2")


@pytest.mark.parametrize("current, latest, force, go", [
    (None, _release(), False, True),  # 還沒裝：直接裝
    (Installed("2.0.16", "release"), _release(version="2.0.16"), False, False),  # 自己解壓縮的同一版
    (Installed("2.0.16", "release"), _release(version="2.0.16"), True, True),  # --force 重裝
    (Installed("2.0.16", "release"), _release(version="2.0.17"), False, True),
    (Installed("2.0.17-SNAPSHOT", "snapshot"), _release("snapshot", "2.0.17-SNAPSHOT-12.10"), False, True),  # 不知道是哪天的快照
    (Installed("2.0.17-SNAPSHOT-12.10", "snapshot", "forge-installer-2.0.17-SNAPSHOT-12.10.tar.bz2"),
     _release("snapshot", "2.0.17-SNAPSHOT-12.10"), False, False),
    (Installed("2.0.17-SNAPSHOT-12.10", "snapshot", "forge-installer-2.0.17-SNAPSHOT-12.10.tar.bz2"),
     _release(version="2.0.16"), False, False),  # 快照 → 正式版：不會自動降回去
    (Installed("2.0.17-SNAPSHOT-12.10", "snapshot", "forge-installer-2.0.17-SNAPSHOT-12.10.tar.bz2"),
     _release(version="2.0.16"), True, True),
])
def test_decide(current, latest, force, go):
    assert forgeupdate.decide(current, latest, force)[0] is go


def test_download_verifies_size_and_digest(tmp_path: Path):
    data = b"forge" * 1000
    rel = _release(data=data)
    path = forgeupdate.download(rel, tmp_path, opener=fake_opener({rel.url: data}))
    assert path.read_bytes() == data and not list(tmp_path.glob("*.part"))
    # 已經下載過：不再連網
    assert forgeupdate.download(rel, tmp_path, opener=fake_opener({})) == path

    path.unlink()
    with pytest.raises(RuntimeError, match="不完整"):
        forgeupdate.download(rel, tmp_path, opener=fake_opener({rel.url: data[:-1]}))
    with pytest.raises(RuntimeError, match="雜湊"):
        forgeupdate.download(rel, tmp_path, opener=fake_opener({rel.url: b"x" * len(data)}))
    assert not list(tmp_path.iterdir())  # 壞掉的下載不留下來


@pytest.mark.parametrize("nested", [False, True])
def test_extract_finds_forge_root(tmp_path: Path, nested: bool):
    archive = tmp_path / "f.tar.bz2"
    archive.write_bytes(forge_tarball(tmp_path, "2.0.17", nested=nested))
    staging = tmp_path / "forge.staging"
    root = forgeupdate.extract(archive, staging).root
    assert forgeupdate.looks_like_forge(root)
    # Forge 一定在暫存資料夾底下的子資料夾：換上去時標記檔不會跟著進 forge/
    assert root.is_relative_to(staging) and root != staging and (staging / forgeupdate.STAGING_MARK).exists()
    assert not (root / forgeupdate.STAGING_MARK).exists()


def test_extract_blocks_path_traversal(tmp_path: Path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
        info = tarfile.TarInfo("../evil.txt")
        info.size = 4
        tar.addfile(info, io.BytesIO(b"evil"))
    archive = tmp_path / "evil.tar.bz2"
    archive.write_bytes(buf.getvalue())
    with pytest.raises(RuntimeError, match="解壓縮"):
        forgeupdate.extract(archive, tmp_path / "x" / "forge.staging")
    assert not (tmp_path / "x" / "evil.txt").exists()
    assert not (tmp_path / "x" / "forge.staging").exists()  # 解到一半的暫存資料夾要清掉


def test_extract_rejects_archive_without_forge(tmp_path: Path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
        info = tarfile.TarInfo("README.txt")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"hi"))
    archive = tmp_path / "notforge.tar.bz2"
    archive.write_bytes(buf.getvalue())
    with pytest.raises(RuntimeError, match="找不到 forge-gui-desktop"):
        forgeupdate.extract(archive, tmp_path / "forge.staging")
    assert not (tmp_path / "forge.staging").exists()


def test_failed_update_never_deletes_unknown_staging_folder(project, monkeypatch):
    """forge.staging/ 是使用者自己的資料夾（沒有標記檔）：更新失敗也不能刪它。"""
    staging = forgeupdate.staging_dir(project.env.forge_dir)
    staging.mkdir()
    (staging / "mine.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(RuntimeError, match="不是 forge-update 建的"):
        run_update(project)
    assert (staging / "mine.txt").exists()
    assert forgeupdate.installed(project.env.forge_dir).version == "2.0.16"


def test_extract_refuses_unknown_staging_folder(tmp_path: Path):
    (tmp_path / "forge.staging").mkdir()
    (tmp_path / "forge.staging" / "mine.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(RuntimeError, match="不是 forge-update 建的"):
        forgeupdate.extract(tmp_path / "whatever.tar.bz2", tmp_path / "forge.staging")
    assert (tmp_path / "forge.staging" / "mine.txt").exists()


def test_swap_in_keeps_one_backup(tmp_path: Path):
    forge_dir = tmp_path / "forge"
    make_forge(tmp_path / "v1", "2.0.15")
    assert forgeupdate.swap_in(tmp_path / "v1", forge_dir) is None  # 第一次安裝沒有舊版
    make_forge(tmp_path / "v2", "2.0.16")
    backup = forgeupdate.swap_in(tmp_path / "v2", forge_dir)
    assert forgeupdate.installed(forge_dir).version == "2.0.16" and forgeupdate.installed(backup).version == "2.0.15"
    make_forge(tmp_path / "v3", "2.0.17")
    forgeupdate.swap_in(tmp_path / "v3", forge_dir)
    assert forgeupdate.installed(forge_dir).version == "2.0.17" and forgeupdate.installed(backup).version == "2.0.16"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["forge", "forge.previous"]


def test_swap_in_restores_old_version_when_new_cannot_move(tmp_path: Path, monkeypatch):
    forge_dir = tmp_path / "forge"
    make_forge(forge_dir, "2.0.16")
    make_forge(tmp_path / "new", "2.0.17")
    real = forgeupdate._rename

    def flaky(src, dst):
        if src == tmp_path / "new":
            raise RuntimeError("被鎖住了")
        real(src, dst)

    monkeypatch.setattr(forgeupdate, "_rename", flaky)
    with pytest.raises(RuntimeError, match="鎖住"):
        forgeupdate.swap_in(tmp_path / "new", forge_dir)
    assert forgeupdate.installed(forge_dir).version == "2.0.16"
    assert not (tmp_path / "forge.replacing").exists() and not (tmp_path / "forge.previous").exists()


def test_swap_in_refuses_to_delete_unknown_backup(tmp_path: Path):
    forge_dir = tmp_path / "forge"
    make_forge(forge_dir, "2.0.16")
    (tmp_path / "forge.previous").mkdir()
    (tmp_path / "forge.previous" / "mine.txt").write_text("keep", encoding="utf-8")
    make_forge(tmp_path / "new", "2.0.17")
    assert forgeupdate.swap_in(tmp_path / "new", forge_dir) == tmp_path / "forge.replacing"
    assert forgeupdate.installed(forge_dir).version == "2.0.17"  # 新版已經換上去
    assert (tmp_path / "forge.previous" / "mine.txt").exists()
    assert forgeupdate.installed(tmp_path / "forge.replacing").version == "2.0.16"  # 舊版沒丟


def test_rollback_round_trip(tmp_path: Path):
    forge_dir = tmp_path / "forge"
    with pytest.raises(FileNotFoundError):
        forgeupdate.rollback(forge_dir)
    make_forge(forge_dir, "2.0.17")
    make_forge(tmp_path / "forge.previous", "2.0.16")
    before, after = forgeupdate.rollback(forge_dir)
    assert (before.version, after.version) == ("2.0.17", "2.0.16")
    assert forgeupdate.installed(forge_dir).version == "2.0.16"
    forgeupdate.rollback(forge_dir)
    assert forgeupdate.installed(forge_dir).version == "2.0.17"
    assert forgeupdate.installed(tmp_path / "forge.previous").version == "2.0.16"


def _ok_report(env, **kw):
    return CheckReport(forge_dir=str(env.forge_dir), started="now", steps=[Step("install", "安裝", "ok")])


@pytest.fixture
def project(tmp_path: Path, monkeypatch):
    """假的專案：forge/ 裝著 2.0.16，GitHub 上有 2.0.17。"""
    monkeypatch.setattr(forgeupdate.shutil, "which", lambda cmd: cmd)  # 測試機不一定有 java
    env = make_forge(tmp_path / "forge", "2.0.16", {"Mountain": "", "Old Card": ""})
    data = forge_tarball(tmp_path, "2.0.17", cards={"Mountain": "", "Old Card": "", "New Card": ""})
    rel = _release(version="2.0.17", data=data)
    decks = tmp_path / "decks"
    decks.mkdir()
    (decks / "mine.txt").write_text("Deck\n36 Mountain\n4 New Card\n", encoding="utf-8")
    db = CardDB(tmp_path / "cards.json")
    return SimpleNamespace(root=tmp_path, env=env, rel=rel, data=data, opener=fake_opener({rel.url: data}),
                           cache=tmp_path / "cache", decks=decks, db=db)


def run_update(p, **kw):
    lines = []
    kw = {"cache_dir": p.cache, "deck_dir": p.decks, "db": p.db, "release": p.rel, "opener": p.opener,
          "log": lines.append, "report_dir": p.root / "reports", **kw}
    return forgeupdate.update(p.env, **kw), lines


@feature("cli.forge_update")
def test_update_swaps_in_new_version_after_checks(project, monkeypatch):
    checked = []
    monkeypatch.setattr(forgeupdate, "run_checks",
                        lambda env, **kw: checked.append((env.forge_dir.parent.name, kw["staging"])) or _ok_report(env))
    official = write_custom(project.env, "New Card")  # 2.0.17 內建了
    write_custom(project.env, "Still Missing")
    changed, lines = run_update(project)
    assert changed is True
    assert checked == [("forge.staging", True)]  # 檢查的是還沒換上去的新版
    inst = forgeupdate.installed(project.env.forge_dir)
    assert (inst.version, inst.channel, inst.asset) == ("2.0.17", "release", project.rel.asset)
    assert forgeupdate.installed(project.root / "forge.previous").version == "2.0.16"
    assert not (project.root / "forge.staging").exists()
    assert not list((project.cache / "forge-download").glob("*.tar.bz2"))  # 裝好就刪掉壓縮檔
    text = "\n".join(lines)
    assert "--rollback" in text
    # 自己寫的 New Card 在舊版就算「有」，所以不算新支援；但要提醒可以刪掉自己寫的腳本，Still Missing 不提
    assert "mine.txt：" not in text
    assert f"建議刪掉（以官方版本為準）：\n  {official}" in text and "still_missing" not in text

    # 再跑一次：已經是最新，不會下載
    project.opener = fake_opener({})
    assert run_update(project)[0] is False


def test_update_lists_newly_supported_deck_cards(project, monkeypatch):
    monkeypatch.setattr(forgeupdate, "run_checks", lambda env, **kw: _ok_report(env))
    _, lines = run_update(project)
    assert "  mine.txt：原本 Forge 沒有、現在可以用了：New Card" in lines
    assert any("新增 1 張" in line for line in lines)


def test_update_keeps_old_forge_when_checks_fail(project, monkeypatch):
    def failing(env, **kw):
        r = CheckReport(forge_dir=str(env.forge_dir), started="now", staging=True,
                        steps=[Step("compile", "編譯錄製器與 LLM 駕駛", "fail", detail="編譯不過", blame="deckanvil")])
        r.path = project.root / "reports" / "forge-check-FAILED.md"
        return r

    monkeypatch.setattr(forgeupdate, "run_checks", failing)
    with pytest.raises(RuntimeError) as e:
        run_update(project)
    assert "編譯錄製器與 LLM 駕駛（DeckAnvil" in str(e.value) and "forge-check-FAILED.md" in str(e.value)
    assert forgeupdate.installed(project.env.forge_dir).version == "2.0.16"
    assert not (project.root / "forge.previous").exists() and not (project.root / "forge.staging").exists()
    assert list((project.cache / "forge-download").glob("*.tar.bz2"))  # 留著，下次不用重新下載


def test_update_with_real_checks_blocks_api_break(project, monkeypatch):
    """問題 3 的核心：新版 Forge 改了內部 API、錄製器編譯不過 → 不換上去，報告指向 DeckAnvil 要改的檔案。"""
    monkeypatch.setattr(forgecheck, "_version_line", lambda cmd: 'openjdk version "17.0.18" 2026-01-20')
    monkeypatch.setattr(recorder, "_javac", lambda env: "javac")

    def broken(env, root):
        raise RuntimeError("編譯錄製器失敗（Forge 版本可能改了內部 API）：\nReplayRecorder.java:139: error: cannot find symbol")

    monkeypatch.setattr(recorder, "build_recorder", broken)
    monkeypatch.setattr(forgecheck, "MIN_CARDS", 1)
    with pytest.raises(RuntimeError, match="沒通過檢查"):
        run_update(project, test=False)
    assert forgeupdate.installed(project.env.forge_dir).version == "2.0.16"
    [report] = (project.root / "reports").glob("*-FAILED.md")
    text = report.read_text(encoding="utf-8")
    assert "（release，精簡版）" in text  # 少了檔案的問題，報告上看得出來
    assert "還沒換上去" in text and "新版沒有換上去，目前的 Forge 照常可以用" in text
    assert "ReplayRecorder.java:139: error: cannot find symbol" in text and "java/forge-events" in text
    data = json.loads(report.with_suffix(".json").read_text(encoding="utf-8"))
    assert data["ok"] is False and [s["key"] for s in data["steps"] if s["status"] == "fail"] == ["compile"]


def test_update_check_only_does_not_download(project):
    changed, lines = run_update(project, check_only=True, opener=fake_opener({}))
    assert changed is False and forgeupdate.installed(project.env.forge_dir).version == "2.0.16"
    assert any("只檢查" in line for line in lines)


def test_update_fresh_install(project, monkeypatch):
    monkeypatch.setattr(forgeupdate, "run_checks", lambda env, **kw: _ok_report(env))
    shutil.rmtree(project.env.forge_dir)
    assert run_update(project)[0] is True
    assert forgeupdate.installed(project.env.forge_dir).version == "2.0.17"
    assert not (project.root / "forge.previous").exists()


def test_update_refuses_non_forge_folder(project):
    shutil.rmtree(project.env.forge_dir)
    project.env.forge_dir.mkdir()
    (project.env.forge_dir / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(RuntimeError, match="不敢覆蓋"):
        run_update(project)


@feature("cli.forge_update")
def test_cli_rollback_and_errors(project, capsys):
    from deckanvil.cli import main

    args = ["--forge-dir", str(project.env.forge_dir), "--user-dir", str(project.env.user_dir)]
    assert main(["forge-update", "--rollback", *args]) == 1  # 沒有舊版：FileNotFoundError → 錯誤訊息
    make_forge(project.root / "forge.previous", "2.0.15")
    assert main(["forge-update", "--rollback", *args]) == 0
    assert "2.0.15" in capsys.readouterr().out
    assert forgeupdate.installed(project.env.forge_dir).version == "2.0.15"


# ================================================================ 精簡安裝：不解壓縮用不到的檔案


SLIM_GONE = [  # SLIM_SKIP 的每一項至少一個
    "forge-gui-mobile-dev-2.0.17-jar-with-dependencies.jar", "forge-adventure.exe", "forge-adventure.sh",
    "res/adventure/common/maps/town.tmx", "adventure-editor-jar-with-dependencies.jar", "adventure-editor.cmd",
    "gdx-particle-editor.jar", "res/languages/cardnames-zh-CN.txt", "docs/Home.md", "docs/Adventure/Intro.md",
]
SLIM_KEPT = [
    "forge.sh", "forge.exe", "CHANGES.txt", "LICENSE.txt", "forge-gui-desktop-2.0.17-jar-with-dependencies.jar",
    "res/cardsfolder/cardsfolder.zip", "res/editions/Alpha.txt", "res/languages/zh-CN.properties",
    "res/skins/default/bg_splash.png", "res/music/match/a.mp3",  # Forge 桌面視窗要用
    # 新版 Forge 多出來或改名的：不認得就留著
    "forge-gui-web-2.0.17.jar", "forge-adventure-guide.txt", "res/adventure2/map.tmx", "res/docs/cards.md",
    "res/languages/cardrules-zh-CN.txt", "tools/gdx-particle-editor.jar",
]


def slim_archive(path: Path, top: str = "", links: tuple[tuple[str, bytes, str], ...] = ()) -> Path:
    """有 SLIM_GONE、SLIM_KEPT 的假安裝檔（內容就是自己的路徑）。links：（名稱, 種類, 指到哪裡），放在最前面。"""
    with tarfile.open(path, "w:bz2") as tar:
        for name, kind, target in links:
            info = tarfile.TarInfo(top + name)
            info.type, info.linkname = kind, target
            tar.addfile(info)
        for name in sorted(SLIM_GONE + SLIM_KEPT):
            info = tarfile.TarInfo(top + name)
            info.size = len(name)
            tar.addfile(info, io.BytesIO(name.encode()))
    return path


def files_in(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


@feature("cli.forge_slim")
@pytest.mark.parametrize("top", ["", "./", "forge-2.0.17/"])
def test_slim_extract_skips_only_known_files(tmp_path: Path, top: str):
    got = forgeupdate.extract(slim_archive(tmp_path / "f.tar.bz2", top), tmp_path / "forge.staging")
    assert files_in(got.root) == set(SLIM_KEPT)
    assert not (got.root / "res" / "adventure").exists() and not (got.root / "docs").exists()  # 空資料夾也不留
    assert (got.slim, got.skipped_files) == (True, len(SLIM_GONE))
    assert (got.size, got.skipped_bytes) == (4096 * len(SLIM_KEPT), 4096 * len(SLIM_GONE))
    hit = {forgeupdate.skipped_by(name.split("/")) for name in SLIM_GONE}
    assert hit == {pattern for pattern, _ in forgeupdate.SLIM_SKIP}  # 加了新的一項，SLIM_GONE 也要加


@feature("cli.forge_slim")
@pytest.mark.parametrize("top", ["", "forge-2.0.17/"])
def test_full_extract_keeps_everything(tmp_path: Path, top: str):
    got = forgeupdate.extract(slim_archive(tmp_path / "f.tar.bz2", top), tmp_path / "forge.staging", slim=False)
    assert files_in(got.root) == set(SLIM_GONE + SLIM_KEPT)
    assert (got.slim, got.skipped_files, got.skipped_bytes) == (False, 0, 0)


@feature("cli.forge_slim")
@pytest.mark.parametrize("top", ["", "forge-2.0.17/"])
def test_slim_extract_keeps_what_links_point_to(tmp_path: Path, top: str):
    """留下來的連結指到略過的檔案：那個檔案要補解出來。沒有連結指到的照樣略過，要略過的連結也不留。"""
    archive = slim_archive(tmp_path / "f.tar.bz2", top, links=(
        ("README.md", tarfile.SYMTYPE, "docs/Home.md"),
        ("res/town.tmx", tarfile.LNKTYPE, top + "res/adventure/common/maps/town.tmx"),
        ("res/names.txt", tarfile.SYMTYPE, "languages/cardnames-fr-FR.txt"),  # 連到連結
        ("res/languages/cardnames-fr-FR.txt", tarfile.SYMTYPE, "cardnames-zh-CN.txt"),
        ("adventure-editor.sh", tarfile.SYMTYPE, "forge.sh"),
    ))
    got = forgeupdate.extract(archive, tmp_path / "forge.staging")
    read = {name: (got.root / name).read_text() for name in ("README.md", "res/town.tmx", "res/names.txt")}
    assert read == {"README.md": "docs/Home.md", "res/town.tmx": "res/adventure/common/maps/town.tmx",
                    "res/names.txt": "res/languages/cardnames-zh-CN.txt"}
    back = {"docs/Home.md", "res/adventure/common/maps/town.tmx", "res/languages/cardnames-zh-CN.txt"}
    assert files_in(got.root) == {*SLIM_KEPT, *read, *back, "res/languages/cardnames-fr-FR.txt"}
    assert got.skipped_files == len(SLIM_GONE) - len(back)


@feature("cli.forge_slim")
@pytest.mark.skipif(sys.platform == "win32", reason="Windows 沒有開發人員模式時建不了指到資料夾的連結")
def test_slim_extract_keeps_linked_folder(tmp_path: Path):
    archive = slim_archive(tmp_path / "f.tar.bz2", links=(("res/help", tarfile.SYMTYPE, "../docs"),))
    root = forgeupdate.extract(archive, tmp_path / "forge.staging").root
    assert (root / "res" / "help" / "Adventure" / "Intro.md").read_text() == "docs/Adventure/Intro.md"
    assert not (root / "res" / "adventure").exists()


def with_extras(p, names: list[str]) -> None:
    """把 names 加進 project 要下載的假安裝檔。"""
    src = p.root / "extras"
    with tarfile.open(fileobj=io.BytesIO(p.data)) as tar:
        tar.extractall(src, filter="data")
    buf = io.BytesIO()
    for name in names:
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(name, encoding="utf-8")
    with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
        tar.add(src, arcname=".")
    shutil.rmtree(src)
    p.data = buf.getvalue()
    p.rel = _release(version="2.0.17", data=p.data)
    p.opener = fake_opener({p.rel.url: p.data})


@feature("cli.forge_slim")
def test_update_installs_slim_forge_and_records_it(project, monkeypatch):
    seen = []
    monkeypatch.setattr(forgeupdate, "run_checks",
                        lambda env, **kw: seen.append(files_in(env.forge_dir)) or _ok_report(env))
    with_extras(project, SLIM_GONE)
    forge_dir = project.env.forge_dir
    (forge_dir / "res" / "adventure").mkdir()
    (forge_dir / "res" / "adventure" / "old.txt").write_text("舊版的", encoding="utf-8")
    assert run_update(project, check_only=True)[0] is False
    assert (forge_dir / "res" / "adventure" / "old.txt").exists()  # 已經裝好的不去刪它的檔案

    _, lines = run_update(project)
    assert not files_in(forge_dir) & set(SLIM_GONE)
    assert not seen[0] & set(SLIM_GONE)  # 檢查的就是精簡後的樣子
    info = json.loads((forge_dir / forgeupdate.INFO_FILE).read_text(encoding="utf-8"))
    assert (info["slim"], info["skipped_files"], info["skipped_bytes"]) == (True, len(SLIM_GONE), 4096 * len(SLIM_GONE))
    assert info["size"] == 4096 * 2  # jar 和 cardsfolder.zip
    text = "\n".join(lines)
    assert f"略過 {len(SLIM_GONE)} 個用不到的檔案" in text and "正式版，精簡" in text
    assert "略過了 0 MB DeckAnvil 用不到的檔案（冒險模式" in text and "--full --force" in text
    # 舊版整份留著，換回來什麼都沒少
    forgeupdate.rollback(forge_dir)
    assert (forge_dir / "res" / "adventure" / "old.txt").exists()
    assert forgeupdate.installed(forge_dir).slim is None and forgeupdate.size_note(forgeupdate.installed(forge_dir)) is None


@feature("cli.forge_slim")
def test_full_choice_is_kept_until_changed(project, monkeypatch):
    """用 --full 裝的人，之後的更新（包括網頁，它不帶這個參數）不會悄悄少掉檔案。"""
    monkeypatch.setattr(forgeupdate, "run_checks", lambda env, **kw: _ok_report(env))
    with_extras(project, SLIM_GONE)
    forge_dir = project.env.forge_dir
    _, lines = run_update(project, full=True)
    assert files_in(forge_dir) >= set(SLIM_GONE) and forgeupdate.installed(forge_dir).slim is False
    assert not any("略過" in line for line in lines)

    _, lines = run_update(project, force=True)
    assert files_in(forge_dir) >= set(SLIM_GONE) and any("--no-full" in line for line in lines)

    changed, lines = run_update(project, full=False)  # 同一版：要加 --force 才會重裝
    assert changed is False and "要重新裝成精簡版請加 --force" in lines
    assert run_update(project, full=False, force=True)[0] is True
    assert not files_in(forge_dir) & set(SLIM_GONE)
    changed, lines = run_update(project, full=True)
    assert changed is False and "要重新裝成完整版請加 --force" in lines


@feature("cli.forge_slim")
@pytest.mark.parametrize("args, full", [([], None), (["--full"], True), (["--no-full"], False)])
def test_cli_full_option(project, monkeypatch, args, full):
    from deckanvil.cli import main

    seen = []
    monkeypatch.setattr(forgeupdate, "update", lambda env, **kw: seen.append(kw["full"]))
    assert main(["forge-update", *args, "--forge-dir", str(project.env.forge_dir),
                 "--user-dir", str(project.env.user_dir)]) == 0
    assert seen == [full]


# ================================================================ forge-check：壞了該找誰修


@pytest.fixture
def fake_forge_runs(tmp_path: Path, monkeypatch):
    """不跑真的 Forge：sim 一定成功；錄製器的行為由測試決定。"""
    monkeypatch.setattr(forgecheck, "_version_line", lambda cmd: 'openjdk version "17.0.18"')
    monkeypatch.setattr(recorder, "_javac", lambda env: "javac")
    monkeypatch.setattr(recorder, "build_recorder", lambda env, root: tmp_path / "classes")
    monkeypatch.setattr(recorder, "build_play", lambda env, root: tmp_path / "classes")
    monkeypatch.setattr(forgecheck, "MIN_CARDS", 1)
    monkeypatch.setattr(forgecheck, "_install_deck", lambda p, env, fmt, db, used, index: (p.stem, p.stem + ".dck"))
    # 店家賽的 --serve 換成 fake_serve.py（會連 bridge 的假 Java）
    from deckanvil.viewer.tourneyrun import ForgePool
    script = str(Path(__file__).with_name("fake_serve.py"))
    monkeypatch.setattr(ForgePool, "command", lambda self: [sys.executable, script])

    def sim(env, a, b, names, games, fmt, quiet, log_path, timeout):
        log_path.write_text("Game Result: Game 1 ended in 1000 ms. Ai(1)-A has won!\n", encoding="utf-8")
        return forge.Tally(wins=1)

    monkeypatch.setattr(forgecheck, "run_chunk", sim)
    import deckanvil.forgelog as forgelog
    monkeypatch.setattr(forgelog, "parse_log", lambda path, search=None: SimpleNamespace(
        players=["A", "B"], games=[SimpleNamespace(rounds=6, winner=1)]))
    decks = []
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text("Deck\n40 Mountain\n", encoding="utf-8")
        decks.append(tmp_path / name)
    return SimpleNamespace(env=make_forge(tmp_path / "forge"), decks=tuple(decks), cache=tmp_path / "cache",
                           reports=tmp_path / "reports")


def _check(f, **kw):
    lines = []
    report = forgecheck.run_checks(f.env, cache_dir=f.cache, db=CardDB(f.cache / "cards.json"), decks=f.decks,
                                   log=lines.append, report_dir=f.reports, **kw)
    return report, lines


def test_check_blames_deckanvil_when_only_recorder_breaks(fake_forge_runs, monkeypatch):
    """Forge sim 正常、錄製器和 LLM 駕駛失敗 → 是 DeckAnvil 要跟著改，不是 Forge 壞了。"""
    def record(env, mine, opponent, **kw):
        out = kw["out_dir"]
        out.mkdir(parents=True)
        (out / "recorder.log").write_text("java.lang.NoSuchMethodError: forge.game.Game.getGameLog()", encoding="utf-8")
        raise RuntimeError("錄製器失敗（exit code 1）")

    monkeypatch.setattr(recorder, "record_games", record)
    report, lines = _check(fake_forge_runs)
    status = {s.key: s.status for s in report.steps}
    assert status == {"install": "ok", "java": "ok", "index": "ok", "compile": "ok", "decks": "ok", "sim": "ok",
                      "record": "fail", "pilot": "fail", "tourney_pilot": "ok"}
    assert {s.blame for s in report.failed} == {"deckanvil"}
    text = report.path.read_text(encoding="utf-8")
    assert report.path.name.endswith("-FAILED.md")
    assert "DeckAnvil（要跟著新版 Forge 修改）" in text and "NoSuchMethodError" in text
    assert "forge-update --rollback" in text  # 已經裝上去的版本：建議換回上一版


@feature("cli.forge_check")
def test_check_works_when_forge_user_is_gone(fake_forge_runs, monkeypatch):
    """設定檔還在、forge-user 被刪掉：重新建立資料夾，不能誤報成連不上 Scryfall。"""
    env = fake_forge_runs.env
    env.write_profile()
    shutil.rmtree(env.user_dir)

    def install(p, env, fmt, db, used, index):
        (env.deck_dir(fmt) / f"{p.stem}.dck").write_text("", encoding="utf-8")
        return p.stem, p.stem + ".dck"

    monkeypatch.setattr(forgecheck, "_install_deck", install)
    monkeypatch.setattr(recorder, "record_games", lambda *a, **kw: Path("沒有這個檔案").read_text())  # 試打不是這裡要測的
    report, _ = _check(fake_forge_runs)
    assert next(s for s in report.steps if s.key == "decks").status == "ok", report.markdown()


def _fake_pilot_game(out: Path, obs_extra: dict | None = None) -> None:
    """forge-check 的 LLM 駕駛試打：一個決策的訓練檔，加上對手手上有 Counterspell（id 77）的回放。"""
    import gzip

    from deckanvil.pilot import records

    (out / "decisions.jsonl").write_text('{"kind": "priority"}\n', encoding="utf-8")
    hello = {"type": "hello", "game": 0, "seat": 0, "players": [], "deck": [{"name": "Mountain", "count": 40}]}
    obs = {"type": "decide", "id": 1, "seat": 0, "kind": "priority", "log_index": 1,
           "state": {"you": {"hand": [{"id": 5, "name": "Mountain"}]}, "opponent": {"hand_count": 1},
                     "battlefield": {"you": [], "opponent": [{"id": 9, "name": "Island"}]}},
           "actions": [{"id": "pass", "text": "讓過"}], **(obs_extra or {})}
    records.write_game(records.record_path(out, 0), [
        {"type": "header", "schema": records.SCHEMA, "game": 0},
        {"type": "start", "game": 0, "seat": 0, "hello": hello, "pilot": {"backend": "forge"}},
        {"type": "decision", "game": 0, "seat": 0, "id": 1, "attempt": 1, "obs": obs, "memory": {"notes": ""},
         "response": None, "answer": {"delegate": True}, "status": "delegated"}])
    state = {"players": [{"seat": 0, "zones": {"hand": [{"id": 5, "name": "Mountain"}]}},
                         {"seat": 1, "zones": {"hand": [{"id": 77, "name": "Counterspell"}],
                                               "battlefield": [{"id": 9, "name": "Island"}]}}], "stack": []}
    with gzip.open(out / "games" / "game-000.json.gz", "wt", encoding="utf-8") as f:
        json.dump({"schema": "deckanvil-replay/1", "steps": [{"i": 0, "kind": "TURN", "text": "", "state": state}]}, f)


def test_check_all_ok(fake_forge_runs, monkeypatch):
    def record(env, mine, opponent, **kw):
        out = kw["out_dir"]
        (out / "games").mkdir(parents=True)
        if kw.get("agents"):
            _fake_pilot_game(out)
        return recorder.RecordRun(out, "A", "B", games=[recorder.RecordedGame(0, "game-000.json.gz", 0, 7, 900, 120)])

    monkeypatch.setattr(recorder, "record_games", record)
    import deckanvil.replaylog as replaylog
    monkeypatch.setattr(replaylog, "read_game_text", lambda path: "text")
    report, _ = _check(fake_forge_runs)
    assert report.ok, report.markdown()
    assert not report.path.name.endswith("-FAILED.md") and "全部通過" in report.path.read_text(encoding="utf-8")
    tourney = next(s for s in report.steps if s.key == "tourney_pilot")
    assert tourney.detail.startswith("三戰兩勝打了 2 局、2 個決策都經過 bridge")


@feature("cli.forge_check")
def test_check_fails_when_tourney_pilot_skips_later_games(fake_forge_runs, monkeypatch):
    """店家賽一場連打好幾局：第二局起沒經過 bridge（例如座位清單沒跟著換局）→ forge-check 失敗，該 DeckAnvil 修。"""
    def record(env, mine, opponent, **kw):
        out = kw["out_dir"]
        (out / "games").mkdir(parents=True)
        if kw.get("agents"):
            _fake_pilot_game(out)
        return recorder.RecordRun(out, "A", "B", games=[recorder.RecordedGame(0, "game-000.json.gz", 0, 7, 900, 120)])

    monkeypatch.setattr(recorder, "record_games", record)
    import deckanvil.replaylog as replaylog
    monkeypatch.setattr(replaylog, "read_game_text", lambda path: "text")
    monkeypatch.setenv("FAKE_SERVE_AGENT_GAMES", "1")
    report, _ = _check(fake_forge_runs)
    [failed] = report.failed
    assert failed.key == "tourney_pilot" and failed.blame == "deckanvil"
    assert "打了 2 局，有決策的是第 [0] 局（每一局都要經過 bridge）" in failed.detail


def test_check_fails_when_pilot_sees_opponent_hand(fake_forge_runs, monkeypatch):
    """LLM 駕駛的盤面漏出對手沒公開的手牌（Java 端 StateBuilder 的問題）→ forge-check 失敗，該 DeckAnvil 修。"""
    def record(env, mine, opponent, **kw):
        out = kw["out_dir"]
        (out / "games").mkdir(parents=True)
        if kw.get("agents"):
            _fake_pilot_game(out, {"card_texts": {"Counterspell": {"text": "Counter target spell."}}})
        return recorder.RecordRun(out, "A", "B", games=[recorder.RecordedGame(0, "game-000.json.gz", 0, 7, 900, 120)])

    monkeypatch.setattr(recorder, "record_games", record)
    import deckanvil.replaylog as replaylog
    monkeypatch.setattr(replaylog, "read_game_text", lambda path: "text")
    report, _ = _check(fake_forge_runs)
    [failed] = report.failed
    assert failed.key == "pilot" and failed.blame == "deckanvil"
    assert "對手沒公開的手牌" in failed.detail and "Counterspell" in failed.detail


def test_check_without_forge_skips_the_rest(tmp_path: Path):
    env = ForgeEnv(tmp_path / "no-forge", tmp_path / "forge-user")
    report = forgecheck.run_checks(env, cache_dir=tmp_path, log=lambda s: None, report_dir=None, games=True)
    status = {s.key: s.status for s in report.steps}
    assert status["install"] == "fail" and report.steps[0].blame == "env"
    assert all(status[k] == "skip" for k in ("index", "decks", "sim", "record", "pilot", "tourney_pilot"))


def test_check_flags_incomplete_card_scripts(fake_forge_runs, monkeypatch):
    monkeypatch.setattr(forgecheck, "MIN_CARDS", 10_000)
    report, _ = _check(fake_forge_runs, games=False)
    [failed] = report.failed
    assert failed.key == "index" and failed.blame == "forge"


def test_check_reports_unexpected_exception_with_traceback(fake_forge_runs, monkeypatch):
    monkeypatch.setattr(recorder, "build_recorder", lambda env, root: 1 / 0)
    report, _ = _check(fake_forge_runs, games=False)
    [failed] = report.failed
    assert failed.key == "compile" and "ZeroDivisionError" in failed.detail and "Traceback" in failed.log


@pytest.mark.parametrize("line, major", [('openjdk version "17.0.18" 2026-01-20', 17), ('java version "1.8.0_401"', 8),
                                         ('openjdk version "21" 2023-09-19', 21), ("javac 17.0.2", 17), ("", None)])
def test_java_major(line, major):
    assert forgecheck._java_major(line) == major
