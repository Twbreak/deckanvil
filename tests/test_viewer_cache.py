"""設定頁「快取」的 API：列出 data/cache 各種快取的大小，並清除可以重建的部分。"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil.forge import ForgeEnv, index_cache_path
from deckanvil.scryfall import CardDB
from deckanvil.viewer import recorder
from deckanvil.viewer.server import create_app

JAR = "forge-gui-desktop-2.0.16-jar-with-dependencies.jar"


def _write(path: Path, data: bytes = b"x" * 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    cache = tmp_path / "data" / "cache"
    _write(cache / "images" / "normal" / "a.jpg")
    _write(cache / "images" / "normal" / "b-back.jpg")
    _write(cache / "images" / "art_crop" / "a.jpg")
    _write(cache / "images" / "zht" / "normal" / "c.jpg")
    _write(cache / "images" / "normal" / "d.missing", b"")
    zht = {"serra angel": {"name": "瑟拉天使", "faces": []}, "brand new card": None}
    _write(cache / "cards-zht.json", json.dumps(zht, ensure_ascii=False).encode("utf-8"))
    _write(cache / "cards.json", json.dumps({"serra angel": {"name": "Serra Angel"}}).encode("utf-8"))
    _write(cache / "forge_cards_forge-gui-desktop-2.0.15-jar-with-dependencies.json")
    _write(cache / f"forge_cards_{Path(JAR).stem}.json")
    _write(cache / "forge-events" / "000000000000" / "ReplayRecorder.class")
    return tmp_path


def make_client(root: Path, forge: bool = False) -> TestClient:
    forge_dir = root / "forge"
    if forge:
        _write(forge_dir / JAR)
    env = ForgeEnv(forge_dir, root / "forge-user")
    return TestClient(create_app(root, env, CardDB(root / "data" / "cache" / "cards.json")))


def test_cache_report(root: Path):
    r = make_client(root).get("/api/cache").json()
    items = r["items"]
    assert r["root"] == "data/cache"
    assert items["images"] | {"bytes": 0} == {"path": "data/cache/images", "files": 4, "normal": 3, "art_crop": 1,
                                              "printed": 1, "missing": 1, "bytes": 0}
    assert items["images"]["bytes"] == 40
    assert items["printed-zht"]["entries"] == 2 and items["printed-zht"]["found"] == 1 and items["printed-zht"]["none"] == 1
    assert items["scryfall"]["entries"] == 1 and items["scryfall"]["path"] == "data/cache/cards.json"
    # 沒裝 Forge：沒有「目前版本」，全部算舊版本
    assert items["forge-index"]["files"] == 2 and items["forge-index"]["old"] == 2 and items["forge-index"]["current"] is None
    assert items["recorder"]["old"] == 1 and items["recorder"]["busy"] is False
    assert r["total"] == sum(v["bytes"] for v in items.values())


def test_clear_images(root: Path):
    client = make_client(root)
    images = root / "data" / "cache" / "images"
    r = client.delete("/api/cache/images", params={"scope": "missing"}).json()
    assert r["removed"] == 1 and r["items"]["images"]["missing"] == 0 and r["items"]["images"]["files"] == 4
    assert not list(images.rglob("*.missing"))
    r = client.delete("/api/cache/images").json()
    assert r["removed"] == 4 and r["items"]["images"]["files"] == 0
    assert images.is_dir() and not any(images.iterdir())


def test_clear_printed(root: Path):
    client = make_client(root)
    path = root / "data" / "cache" / "cards-zht.json"
    r = client.delete("/api/cache/printed-zht", params={"scope": "missing"}).json()
    assert r["removed"] == 1 and r["items"]["printed-zht"]["entries"] == 1
    assert list(json.loads(path.read_text(encoding="utf-8"))) == ["serra angel"]
    r = client.delete("/api/cache/printed-zht").json()
    assert r["removed"] == 1 and r["items"]["printed-zht"]["entries"] == 0 and not path.exists()


def test_clear_old_forge_versions_keeps_current(root: Path):
    client = make_client(root, forge=True)
    cache = root / "data" / "cache"
    env = ForgeEnv(root / "forge", root / "forge-user")
    current_build = _write(cache / "forge-events" / recorder.recorder_key(env) / "ReplayRecorder.class").parent
    current_index = _write(index_cache_path(env, cache))
    assert current_index.name.startswith(f"forge_cards_{Path(JAR).stem}-")  # 檔名多了指紋
    before = client.get("/api/cache").json()["items"]
    # 舊格式（只有 jar 檔名、沒有指紋）的索引也算舊版本：每日快照同名，分不出是哪一版
    assert before["forge-index"]["current"] == current_index.name and before["forge-index"]["old"] == 2
    assert before["recorder"]["current"] == current_build.name and before["recorder"]["old"] == 1

    r = client.delete("/api/cache/forge-index", params={"scope": "old"}).json()
    assert r["removed"] == 2 and [p.name for p in cache.glob("forge_cards_*.json")] == [current_index.name]
    r = client.delete("/api/cache/recorder", params={"scope": "old"}).json()
    assert r["removed"] == 1 and [p.name for p in (cache / "forge-events").iterdir()] == [current_build.name]


@pytest.mark.parametrize("kind, scope", [("scryfall", "all"), ("images", "old"), ("forge-index", "all"),
                                         ("printed-xx", "all"), ("nope", "all")])
def test_clear_refuses_unsupported(root: Path, kind: str, scope: str):
    r = make_client(root).delete(f"/api/cache/{kind}", params={"scope": scope})
    assert r.status_code == 400
    assert (root / "data" / "cache" / "cards.json").exists()


def test_settings_page_has_cache_tab(root: Path):
    html = make_client(root).get("/").text
    assert 'data-sub="cache"' in html and 'id="cache-list"' in html
    assert 'id="tr-clear"' not in html  # 清除翻譯快取搬到快取分頁
