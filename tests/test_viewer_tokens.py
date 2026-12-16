"""衍生物：向 Scryfall 查同名的，再用這一局出現過的牌挑出是哪一種。"""

import pytest

from deckanvil.viewer import tokens
from deckanvil.viewer.tokens import TokenDB


def _token(id, makers, **extra):
    return {"id": id, "name": "Hero", "type_line": "Token Creature — Hero", "colors": [],
            "image_uris": {"normal": f"https://cards.scryfall.io/{id}.jpg", "art_crop": f"https://cards.scryfall.io/{id}-a.jpg"},
            "all_parts": [{"id": id, "name": "Hero"}, *({"id": m, "name": m} for m in makers)], **extra}


HEROES = [_token("ff", ["Astrologian's Planisphere", "Front // Back"]), _token("marvel", ["Some Hero Maker"], colors=["W"])]


@pytest.fixture
def db(tmp_path, monkeypatch) -> TokenDB:
    monkeypatch.setattr(tokens, "_request", lambda name: HEROES if name == "Hero" else [])
    return TokenDB(tmp_path / "cache" / "tokens.json")


def test_picks_the_kind_made_by_a_card_in_this_game(db):
    assert db.pick("Hero Token", {"astrologian's planisphere", "plains"})["id"] == "ff"
    assert db.pick("Hero Token", {"back"})["id"] == "ff"
    assert db.pick("Hero Token", {"some hero maker"})["id"] == "marvel"


def test_does_not_guess(db):
    assert db.pick("Hero Token", {"plains"}) is None
    assert db.pick("Nothing Token", {"plains"}) is None
    assert db.pick("Hero", {"some hero maker"}) is None


def test_lookup_is_cached_but_a_failed_one_is_retried(db, monkeypatch):
    def offline(name):
        raise OSError("offline")

    monkeypatch.setattr(tokens, "_request", offline)
    assert db.variants("Hero") == []
    monkeypatch.setattr(tokens, "_request", lambda name: HEROES)
    assert len(db.variants("Hero")) == 2
    monkeypatch.setattr(tokens, "_request", offline)
    again = TokenDB(db.path)
    assert len(again.variants("Hero")) == 2
    assert again.image("marvel", "normal").endswith("marvel.jpg") and again.image("x", "normal") is None
