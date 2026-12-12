import io
import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

from deckanvil.scryfall import API, CardDB, CardNotFound, Gate, image_url


def _card(name):
    return {"name": name, "type_line": "Instant", "mana_cost": "{R}", "cmc": 1.0}


def test_download_error_still_saves_cards_already_fetched(tmp_path, monkeypatch):
    path = tmp_path / "cards.json"
    db = CardDB(path)
    calls = []

    def request(url, body=None):
        calls.append(url)
        if body is not None:  # 批次下載成功一張
            return {"data": [_card("Shock")]}
        raise urllib.error.HTTPError(url, 503, "busy", {}, None)  # 模糊搜尋那一步失敗

    monkeypatch.setattr(CardDB, "_request", staticmethod(request))
    with pytest.raises(urllib.error.HTTPError):
        db.ensure(["Shock", "Misspeled Card"])
    assert "shock" in json.loads(path.read_text(encoding="utf-8"))
    assert not list(tmp_path.glob("*.tmp"))


def test_not_found_cards_raise_after_saving_the_rest(tmp_path, monkeypatch):
    path = tmp_path / "cards.json"

    def request(url, body=None):
        if body is not None:
            return {"data": [_card("Shock")]}
        raise urllib.error.HTTPError(url, 404, "not found", {}, None)

    monkeypatch.setattr(CardDB, "_request", staticmethod(request))
    with pytest.raises(CardNotFound, match="Nope"):
        CardDB(path).ensure(["Shock", "Nope"])
    assert "shock" in CardDB(path)


def test_broken_cache_is_set_aside_instead_of_crashing(tmp_path, capsys):
    path = tmp_path / "cards.json"
    path.write_text('{"shock": {"name": "Sho', encoding="utf-8")  # 以前寫到一半被中斷
    db = CardDB(path)
    assert db.cards == {}
    assert (tmp_path / "cards.json.bad").exists() and not path.exists()
    assert "壞掉" in capsys.readouterr().out


# ---------------------------------------------------------------- 速率限制（https://scryfall.com/docs/api/rate-limits）


class FakeClock:
    """假的時鐘：sleep 只把時間往前撥，不真的等。"""

    def __init__(self):
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def _fake_net(monkeypatch, clock: FakeClock, replies=()) -> list:
    """假的網路：記下每個請求送出的時間和路徑，每個請求花 0.05 秒。
    replies 依序是每個請求的結果：200，或 (狀態碼, 標頭)；用完之後都回 200。"""
    sent = []
    queue = list(replies)

    def urlopen(req, timeout=0):
        sent.append((round(clock.now(), 3), urllib.parse.urlsplit(req.full_url).path))
        clock.t += 0.05
        reply = queue.pop(0) if queue else 200
        if reply != 200:
            code, headers = reply
            raise urllib.error.HTTPError(req.full_url, code, "error", headers, None)
        return io.BytesIO(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


def _get(gate: Gate, url: str) -> bytes:
    return gate.fetch(urllib.request.Request(url))


def test_gate_spaces_requests_per_endpoint(monkeypatch):
    clock = FakeClock()
    sent = _fake_net(monkeypatch, clock)
    gate = Gate(clock=clock.now, sleep=clock.sleep)
    _get(gate, f"{API}/cards/named?exact=A")
    _get(gate, f"{API}/cards/named?exact=B")  # 同一個端點：上一個結束後隔 0.5 秒（每秒 2 次）
    _get(gate, f"{API}/cards/search?q=x")  # 不同端點各算各的，不用等
    _get(gate, f"{API}/cards/search?q=x&page=2")  # 搜尋的下一頁也是同一個端點
    _get(gate, f"{API}/sets")  # 其他端點：每秒 10 次
    _get(gate, f"{API}/sets/dom")
    _get(gate, "https://cards.scryfall.io/normal/front/a.jpg")  # *.scryfall.io 不限速
    _get(gate, "https://cards.scryfall.io/normal/front/b.jpg")
    assert sent == [(0.0, "/cards/named"), (0.55, "/cards/named"), (0.6, "/cards/search"), (1.15, "/cards/search"),
                    (1.2, "/sets"), (1.35, "/sets/dom"), (1.4, "/normal/front/a.jpg"), (1.45, "/normal/front/b.jpg")]


def test_gate_pauses_every_endpoint_after_429_and_retries_once(monkeypatch, capsys):
    clock = FakeClock()
    sent = _fake_net(monkeypatch, clock, [(429, {}), (429, {})])
    gate = Gate(clock=clock.now, sleep=clock.sleep)
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(gate, f"{API}/cards/collection")  # 429 → 等 30 秒再試一次，還是 429 就放棄
    assert e.value.code == 429
    _get(gate, f"{API}/cards/search?q=x")  # 第二次 429 又限制 30 秒：別的端點也要等
    assert sent == [(0.0, "/cards/collection"), (30.05, "/cards/collection"), (60.1, "/cards/search")]
    assert "429" in capsys.readouterr().out


def test_gate_follows_retry_after_and_gives_up_on_long_pauses(monkeypatch):
    clock = FakeClock()
    sent = _fake_net(monkeypatch, clock, [(429, {"Retry-After": "5"}), 200, (429, {"Retry-After": "3600"})])
    gate = Gate(clock=clock.now, sleep=clock.sleep)
    assert _get(gate, f"{API}/cards/named?exact=A") == b"{}"  # 照 Retry-After 等 5 秒後重試成功
    for url in (f"{API}/cards/search?q=x", f"{API}/cards/named?exact=B"):
        with pytest.raises(urllib.error.HTTPError) as e:  # 要等一小時：不等，也不再送出請求
            _get(gate, url)
        assert e.value.code == 429
    assert sent == [(0.0, "/cards/named"), (5.05, "/cards/named"), (5.1, "/cards/search")]


def test_card_cache_keeps_image_urls(tmp_path, monkeypatch):
    uris = {"small": "s", "normal": "n", "large": "l", "art_crop": "a", "png": "p"}
    dfc = {"name": "Front // Back", "layout": "transform", "card_faces": [
        {"name": "Front", "image_uris": {"normal": "fn", "art_crop": "fa"}},
        {"name": "Back", "image_uris": {"normal": "bn", "art_crop": "ba"}}]}
    split = {"name": "Fire // Ice", "layout": "split", "image_uris": {"normal": "fi"},
             "card_faces": [{"name": "Fire"}, {"name": "Ice"}]}

    def request(url, body=None):
        return {"data": [{**_card("Shock"), "image_uris": uris}, dfc, split]}

    monkeypatch.setattr(CardDB, "_request", staticmethod(request))
    path = tmp_path / "cards.json"
    CardDB(path).ensure(["Shock", "Front // Back", "Fire // Ice"])
    db = CardDB(path)  # 存檔後重新讀
    assert db.get("Shock")["image_uris"] == {"normal": "n", "art_crop": "a"}  # 只存 viewer 用得到的
    assert image_url(db.get("Shock"), "art_crop") == "a"
    assert image_url(db.get("Front"), "normal") == "fn" and image_url(db.get("Back"), "art_crop", "back") == "ba"
    assert image_url(db.get("Fire // Ice"), "normal") == "fi"  # 分割牌只有一張圖，在整張牌上
    assert image_url(db.get("Shock"), "normal", "back") is None
    assert image_url(_card("Old Cache"), "normal") is None  # 舊的快取沒存網址


def test_refresh_images_fills_in_old_cache_entries(tmp_path, monkeypatch):
    """以前的快取沒存卡圖網址：批次重新拿一次資料補上。"""
    path = tmp_path / "cards.json"
    old_dfc = {"name": "Front // Back", "layout": "transform", "card_faces": [{"name": "Front"}, {"name": "Back"}]}
    db = CardDB(path)
    db.cards = {"shock": _card("Shock"), "front // back": old_dfc, "front": old_dfc, "back": old_dfc,
                "new": {**_card("New"), "image_uris": {"normal": "x"}}}
    asked = []

    def request(url, body=None):
        asked.append([i["name"] for i in body["identifiers"]])
        return {"data": [{**_card("Shock"), "image_uris": {"normal": "sn", "art_crop": "sa"}},
                         {**old_dfc, "card_faces": [{"name": "Front", "image_uris": {"normal": "fn"}},
                                                    {"name": "Back", "image_uris": {"normal": "bn"}}]}]}

    monkeypatch.setattr(CardDB, "_request", staticmethod(request))
    assert db.refresh_images(["Shock", "Front", "Back", "New", "Not Cached"]) == 2
    # Scryfall 認不得「A // B」全名，雙面牌用第一面的名字查；已經有網址的、快取裡沒有的不查
    assert asked == [["Shock", "Front"]]
    saved = CardDB(path)
    assert image_url(saved.get("Shock"), "art_crop") == "sa"
    assert image_url(saved.get("Back"), "normal", "back") == "bn" and image_url(saved.get("Front // Back"), "normal") == "fn"
    assert db.refresh_images(["Shock", "Front"]) == 0 and len(asked) == 1  # 補過了就不再查
