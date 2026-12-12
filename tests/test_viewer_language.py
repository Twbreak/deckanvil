"""設定頁、卡片語言（繁中卡圖與譯文）、機翻詞彙表的 API。"""

import io
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil.printed import PrintedDB
from deckanvil.scryfall import CardDB

from test_viewer_server import client, project  # noqa: F401 — pytest fixtures

ZHT_STRIKE = {"set": "M19", "released": "2018-07-13", "name": "閃電擊", "type_line": "瞬間",
              "text": "閃電擊對任意一個目標造成3點傷害。",
              "image": {"normal": "https://cards.example/strike-n.jpg", "art_crop": "https://cards.example/strike-a.jpg"},
              "faces": []}


@pytest.fixture
def zht(monkeypatch):
    """不連網：Lightning Strike 有繁中版，其他牌沒有。"""
    def ensure(self, names):
        for n in names:
            self.cards.setdefault(n.lower(), ZHT_STRIKE if n.lower() == "lightning strike" else None)

    monkeypatch.setattr(PrintedDB, "ensure", ensure)


@pytest.fixture
def fake_images(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=0):
        calls.append(req.full_url)
        return io.BytesIO(b"\xff\xd8" + req.full_url.encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return calls


def test_home_page_has_settings_tab(client: TestClient):
    html = client.get("/").text
    assert 'data-tab="settings"' in html and 'data-tab="pilot"' not in html
    assert 'class="settings"' not in html  # 頁首的勾選已經搬到設定頁
    for id_ in ("opt-hands", "opt-images", "opt-table-art", "opt-auto-translate", "gl-text", "sub-pilot"):
        assert f'id="{id_}"' in html
    for js in ("glossary.js", "translate.js"):
        assert client.get(f"/static/{js}").status_code == 200


def test_cards_with_language(client: TestClient, zht):
    plain = client.post("/api/cards", json=["Lightning Strike"]).json()
    assert "zh" not in plain["Lightning Strike"] and plain["Lightning Strike"]["cmc"] == 0
    data = client.post("/api/cards?lang=zht", json=["Lightning Strike", "Mountain", "No Such Card"]).json()
    zh = data["Lightning Strike"]["zh"]
    assert zh["name"] == "閃電擊" and zh["set"] == "M19" and "image" not in zh
    assert data["Mountain"]["zh"] is None and data["No Such Card"] is None


def test_card_image_language_falls_back_to_english(client: TestClient, zht, fake_images):
    r = client.get("/api/card-image", params={"name": "Lightning Strike", "version": "art_crop", "lang": "zht"})
    assert r.status_code == 200 and fake_images == ["https://cards.example/strike-a.jpg"]
    # 沒有繁中版：用英文版（Scryfall named）
    r = client.get("/api/card-image", params={"name": "Mountain", "lang": "zht"})
    assert r.status_code == 200 and "exact=Mountain" in fake_images[-1]
    # 英文和繁中的卡圖分開快取
    client.get("/api/card-image", params={"name": "Lightning Strike", "version": "art_crop"})
    assert "exact=Lightning+Strike" in fake_images[-1] and len(fake_images) == 3
    client.get("/api/card-image", params={"name": "Lightning Strike", "version": "art_crop", "lang": "zht"})
    assert len(fake_images) == 3


def test_card_image_fallback_is_cached_briefly_when_lookup_failed(client: TestClient, fake_images, monkeypatch):
    # 確定沒有繁中版才讓瀏覽器把英文圖快取一週；連不上 Scryfall 時只快取 5 分鐘，恢復後就換成繁中圖
    monkeypatch.setattr(PrintedDB, "ensure", lambda self, names: None)  # 查不到，也沒記下結果
    r = client.get("/api/card-image", params={"name": "Lightning Strike", "lang": "zht"})
    assert r.status_code == 200 and r.headers["cache-control"] == "max-age=300"


def test_card_image_without_printing_is_cached_long(client: TestClient, zht, fake_images):
    r = client.get("/api/card-image", params={"name": "Mountain", "lang": "zht"})
    assert r.headers["cache-control"] == "max-age=604800"
    r = client.get("/api/card-image", params={"name": "Lightning Strike", "lang": "zht"})
    assert r.headers["cache-control"] == "max-age=604800"


def test_card_artists_follow_the_image_that_is_shown(client: TestClient, zht, fake_images, monkeypatch):
    """畫家標示：繁中圖標繁中印刷的畫家，給的是英文圖就標英文版的；連不上 Scryfall 時查不到的是 null。"""
    monkeypatch.setitem(ZHT_STRIKE, "artist", "Zht Painter")

    def offline(url, body=None):
        raise OSError("offline")

    def online(url, body=None):
        return {"data": [{"name": i["name"], "type_line": "Instant", "artist": f"{i['name']} Painter"} for i in body["identifiers"]]}

    def ask(lang="en"):
        return client.post("/api/card-artists", params={"lang": lang}, json=["Lightning Strike", "Mountain", "No Such Card"]).json()

    monkeypatch.setattr(CardDB, "_request", staticmethod(offline))
    assert ask() == {"Lightning Strike": None, "Mountain": None, "No Such Card": None}
    monkeypatch.setattr(CardDB, "_request", staticmethod(online))
    assert ask() == {"Lightning Strike": ["Lightning Strike Painter"], "Mountain": ["Mountain Painter"], "No Such Card": None}
    zh = {"Lightning Strike": ["Zht Painter"], "Mountain": ["Mountain Painter"], "No Such Card": None}
    assert ask("zht") == zh

    # 繁中圖暫時抓不到，/api/card-image 給的是英文圖：標英文版的畫家
    art = {"name": "Lightning Strike", "version": "art_crop", "lang": "zht"}
    urlopen = urllib.request.urlopen

    def zht_down(req, timeout=0):
        if "cards.example" in req.full_url:
            raise OSError("down")
        return urlopen(req, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", zht_down)
    assert client.get("/api/card-image", params=art).headers["cache-control"] == "max-age=300"
    assert ask("zht")["Lightning Strike"] == ["Lightning Strike Painter"]
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)  # 恢復後給繁中圖
    assert client.get("/api/card-image", params=art).headers["cache-control"] == "max-age=604800"
    assert ask("zht") == zh


def test_glossary_save_and_reset(client: TestClient, project: Path):
    g = client.get("/api/glossary").json()
    assert g["custom"] is False and g["text"] == g["default"] and g["path"] == "data/glossary-zht.txt"
    saved = client.put("/api/glossary", json={"text": "Flying = 飛行\r\n抓一張 => 抽一張"}).json()
    assert saved["custom"] is True and saved["text"] == "Flying = 飛行\n抓一張 => 抽一張\n"
    assert (project / "data" / "glossary-zht.txt").read_text(encoding="utf-8") == saved["text"]
    # 存成跟預設一樣的內容：刪掉自訂檔，之後跟著預設更新
    same = client.put("/api/glossary", json={"text": g["default"]}).json()
    assert same["custom"] is False and not (project / "data" / "glossary-zht.txt").exists()
    client.put("/api/glossary", json={"text": "Haste = 敏捷"})
    reset = client.delete("/api/glossary").json()
    assert reset["custom"] is False and reset["text"] == g["default"]
