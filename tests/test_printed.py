import json
import urllib.error
import urllib.parse

import pytest

from deckanvil.printed import PrintedDB
from deckanvil.scryfall import CardDB

SERRA = {"name": "Serra Angel", "set": "dom", "released_at": "2018-04-27", "lang": "zht",
         "printed_name": "撒拉天使", "printed_type_line": "生物 ～天使", "printed_text": "飛行，警戒",
         "image_uris": {"normal": "https://img/serra-n.jpg", "art_crop": "https://img/serra-a.jpg", "png": "x"}}
# 雙面牌：Scryfall 有些繁中印刷的 printed_name 其實是英文，要當成沒有譯名
DELVER = {"name": "Delver of Secrets // Insectile Aberration", "set": "mid", "released_at": "2021-09-24", "lang": "zht",
          "card_faces": [
              {"name": "Delver of Secrets", "printed_name": "Delver of Secrets", "printed_type_line": "生物 — 人類／魔法師",
               "printed_text": "在你的維持開始時…", "image_uris": {"normal": "https://img/d1.jpg", "art_crop": "https://img/d1a.jpg"}},
              {"name": "Insectile Aberration", "printed_name": "昆蟲異形", "printed_type_line": "生物 — 人類／昆蟲",
               "printed_text": "飛行", "image_uris": {"normal": "https://img/d2.jpg", "art_crop": "https://img/d2a.jpg"}}]}


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("deckanvil.printed.time.sleep", lambda s: None)


def _query(url: str) -> str:
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["q"][0]


def test_lookup_parses_cards_and_remembers_missing_ones(tmp_path, monkeypatch):
    calls = []

    def request(url, body=None):
        calls.append(_query(url))
        return {"data": [SERRA, DELVER], "has_more": False}

    monkeypatch.setattr(CardDB, "_request", staticmethod(request))
    path = tmp_path / "cards-zht.json"
    db = PrintedDB(path)
    db.ensure(["Serra Angel", "Delver of Secrets // Insectile Aberration", "Brand New Card"])

    assert calls == ['lang:zht prefer:newest (!"Serra Angel" or !"Delver of Secrets // Insectile Aberration" or !"Brand New Card")']
    serra = db.get("serra angel")
    assert serra["name"] == "撒拉天使" and serra["set"] == "DOM" and serra["text"] == "飛行，警戒"
    assert serra["image"] == {"normal": "https://img/serra-n.jpg", "art_crop": "https://img/serra-a.jpg"}
    delver = db.get("Delver of Secrets // Insectile Aberration")
    assert delver["name"] is None  # 正面沒有真正的譯名，整張牌的譯名就不組
    assert [f["name"] for f in delver["faces"]] == [None, "昆蟲異形"]
    assert delver["faces"][1]["image"]["normal"] == "https://img/d2.jpg"
    assert db.get("Insectile Aberration") == delver  # 另一面的名字也查得到
    assert db.known("Brand New Card") and db.get("Brand New Card") is None  # 沒有繁中版：記住，不再查

    # 存檔後重新讀，查過的都不會再連網
    calls.clear()
    again = PrintedDB(path)
    again.ensure(["Serra Angel", "Brand New Card"])
    assert calls == [] and again.get("Serra Angel")["name"] == "撒拉天使"


def test_batches_and_404(tmp_path, monkeypatch):
    calls = []

    def request(url, body=None):
        calls.append(_query(url))
        raise urllib.error.HTTPError(url, 404, "not found", {}, None)  # 這一批都沒有繁中版

    monkeypatch.setattr(CardDB, "_request", staticmethod(request))
    db = PrintedDB(tmp_path / "c.json")
    names = [f"Card {i}" for i in range(20)] + ['Kongming, "Sleeping Dragon"']
    db.ensure(names)
    assert len(calls) == 2  # 每 15 張一個搜尋；牌名有引號的不查
    assert all(db.known(n) and db.get(n) is None for n in names)


def test_network_error_is_not_cached(tmp_path, monkeypatch):
    def request(url, body=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(CardDB, "_request", staticmethod(request))
    path = tmp_path / "c.json"
    db = PrintedDB(path)
    db.ensure(["Serra Angel"])  # 不丟例外
    assert not db.known("Serra Angel") and not path.exists()


def test_broken_cache_starts_over(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{oops", encoding="utf-8")
    assert PrintedDB(path).cards == {}
    path.write_text(json.dumps({"x": None}), encoding="utf-8")
    assert PrintedDB(path).known("X")
