import json
import urllib.error

import pytest

from deckanvil.scryfall import CardDB, CardNotFound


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
    monkeypatch.setattr("deckanvil.scryfall.time.sleep", lambda s: None)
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
    monkeypatch.setattr("deckanvil.scryfall.time.sleep", lambda s: None)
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
