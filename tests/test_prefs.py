"""網頁的設定存在 data/viewer-settings.json（viewer/prefs.py），以及 DeckAnvil 自己的圖示。"""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB
from deckanvil.viewer import prefs
from deckanvil.viewer.server import create_app
from featuremark import feature

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/deckanvil/viewer/static"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path, ForgeEnv(tmp_path / "forge", tmp_path / "forge-user"), CardDB(tmp_path / "cards.json")))


def on_page(client: TestClient) -> dict | None:
    html = client.get("/").text
    return json.loads(re.search(r'<script type="application/json" id="saved-settings">(.*?)</script>', html, re.DOTALL).group(1))


def put(client: TestClient, **values) -> int:
    return client.put("/api/viewer-settings", json={"values": {f"deckanvil.{k}": v for k, v in values.items()}}).status_code


@feature("settings.saved")
def test_only_the_changed_settings_are_replaced(client: TestClient, tmp_path: Path):
    assert on_page(client) is None  # 還沒存過：網頁會帶入瀏覽器裡的舊設定
    assert put(client, bulk="1", mine="decks/紅.txt") == 200
    assert put(client, mine=None, opp="</script><script>alert(1)</script>") == 200
    assert on_page(client) == {"deckanvil.bulk": "1", "deckanvil.opp": "</script><script>alert(1)</script>"}
    (tmp_path / "data/viewer-settings.json").write_text("壞掉", encoding="utf-8")
    assert on_page(client) is None


@feature("settings.saved")
def test_a_late_older_request_does_not_undo_a_newer_one(client: TestClient):
    def send(page: str, n: int, value: str) -> None:
        assert client.put("/api/viewer-settings", json={"page": page, "n": n, "values": {"deckanvil.mine": value}}).status_code == 200

    send("a", 2, "新的")
    send("a", 1, "舊的")
    assert on_page(client) == {"deckanvil.mine": "新的"}
    send("b", 1, "另一個視窗")
    assert on_page(client) == {"deckanvil.mine": "另一個視窗"}


@feature("settings.saved")
def test_bad_settings_are_refused(client: TestClient, monkeypatch):
    assert put(client, bulk="1") == 200
    assert client.put("/api/viewer-settings", json={"values": {"other": "x"}}).status_code == 400
    assert client.put("/api/viewer-settings", json={"values": {"deckanvil.x": 1}}).status_code == 422
    assert put(client, x="a" * (prefs.MAX_VALUE + 1)) == 400
    monkeypatch.setattr(prefs, "MAX_KEYS", 1)
    assert put(client, x="1") == 400
    other = client.put("/api/viewer-settings", json={"values": {"deckanvil.bulk": "0"}}, headers={"Origin": "https://evil.example"})
    assert other.status_code == 403
    assert on_page(client) == {"deckanvil.bulk": "1"}


@feature("app.icon")
def test_page_and_exe_have_our_icon(client: TestClient):
    links = re.findall(r'<link rel="icon" href="([^"]+)"', client.get("/").text)
    assert links == ["/static/icon.ico", "/static/icon.svg"]
    ico, svg = (client.get(x) for x in links)
    assert svg.headers["content-type"].startswith("image/svg+xml") and b"<svg" in svg.content
    kind, count = struct.unpack("<HH", ico.content[2:6])
    sizes = {ico.content[6 + 16 * i] or 256 for i in range(count)}
    assert kind == 1 and {16, 32, 48, 256} <= sizes
    for i in range(count):
        length, offset = struct.unpack("<II", ico.content[6 + 16 * i + 8:6 + 16 * i + 16])
        assert ico.content[offset:offset + length].startswith(b"\x89PNG")
    assert "icon='src/deckanvil/viewer/static/icon.ico'" in (ROOT / "DeckAnvil.spec").read_text(encoding="utf-8")
    assert (STATIC / "icon.ico").is_file()
