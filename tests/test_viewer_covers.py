import json
from pathlib import Path

from mtgsim.deck import parse_deck_text
from mtgsim.scryfall import CardDB
from mtgsim.viewer.covers import DeckCovers, deck_colors, pick_cover
from mtgsim.viewer.runs import list_runs, run_deck_paths

from test_viewer_server import CARDS, client, project  # noqa: F401 — pytest fixtures

MORE = {
    "teferi, hero of dominaria": {"name": "Teferi, Hero of Dominaria", "type_line": "Legendary Planeswalker — Teferi",
                                  "mana_cost": "{3}{W}{U}", "cmc": 5, "oracle_text": "+1: Draw a card."},
    "shark typhoon": {"name": "Shark Typhoon", "type_line": "Enchantment", "mana_cost": "{5}{U}", "cmc": 6,
                      "oracle_text": "Whenever you cast a noncreature spell, create a Shark."},
    "island": {"name": "Island", "type_line": "Basic Land — Island", "mana_cost": ""},
    "burning-tree emissary": {"name": "Burning-Tree Emissary", "type_line": "Creature — Human Shaman",
                              "mana_cost": "{R/G}{R/G}", "cmc": 2, "oracle_text": "Add {R}{G}."},
    "boros charm": {"name": "Boros Charm", "type_line": "Instant", "mana_cost": "{R}{W}", "cmc": 2,
                    "oracle_text": "Choose one."},
}


def _db(tmp_path: Path) -> CardDB:
    db = CardDB(tmp_path / "cards.json")
    db.cards = {**CARDS, **MORE}
    return db


def test_cover_prefers_planeswalker_and_creature_over_more_copies(tmp_path: Path):
    db = _db(tmp_path)
    control = parse_deck_text("Deck\n4 Shark Typhoon\n3 Teferi, Hero of Dominaria\n20 Island\n")
    assert pick_cover(control, db) == "Teferi, Hero of Dominaria"
    # 同分比規則敘述長度：Soul-Scar Mage（生物 +2）勝過 Lightning Strike
    red = parse_deck_text("Deck\n20 Mountain\n4 Lightning Strike\n4 Soul-Scar Mage\n")
    assert pick_cover(red, db) == "Soul-Scar Mage"
    # 全部是地、或都不在快取裡：沒有代表牌
    assert pick_cover(parse_deck_text("Deck\n20 Island\n4 Unknown Card\n"), db) is None
    # 指揮官優先
    cmdr = parse_deck_text("Commander\n1 Soul-Scar Mage\n\nDeck\n4 Shark Typhoon\n")
    assert pick_cover(cmdr, db) == "Soul-Scar Mage"


def test_deck_colors_ignore_hybrid_when_already_covered(tmp_path: Path):
    db = _db(tmp_path)
    assert deck_colors(parse_deck_text("Deck\n4 Soul-Scar Mage\n4 Burning-Tree Emissary\n20 Mountain\n"), db) == "R"
    assert deck_colors(parse_deck_text("Deck\n4 Burning-Tree Emissary\n"), db) == "RG"
    assert deck_colors(parse_deck_text("Deck\n4 Boros Charm\n3 Teferi, Hero of Dominaria\n"), db) == "WUR"
    assert deck_colors(parse_deck_text("Deck\n20 Island\n"), db) == ""


def test_deck_covers_cache_follows_file_changes(tmp_path: Path):
    db = _db(tmp_path)
    covers = DeckCovers(db)
    f = tmp_path / "deck.txt"
    f.write_text("Deck\n4 Soul-Scar Mage\n20 Mountain\n", encoding="utf-8")
    assert covers.get(f) == {"cover": "Soul-Scar Mage", "colors": "R"}
    f.write_text("Deck\n3 Teferi, Hero of Dominaria\n20 Island\n", encoding="utf-8")
    import os
    os.utime(f, (f.stat().st_atime, f.stat().st_mtime + 5))
    assert covers.get(f)["cover"] == "Teferi, Hero of Dominaria"
    assert covers.get(None) == {"cover": None, "colors": ""}
    assert covers.get(tmp_path / "missing.txt") == {"cover": None, "colors": ""}


def test_run_deck_paths_prefers_snapshot(tmp_path: Path):
    run = tmp_path / "run"
    (run / "decks").mkdir(parents=True)
    original = tmp_path / "red.txt"
    original.write_text("Deck\n4 Soul-Scar Mage\n", encoding="utf-8")
    (run / "decks" / "0-red.txt").write_text("Deck\n4 Lightning Strike\n", encoding="utf-8")
    meta = {"deck_files": [str(original), str(tmp_path / "gone.txt")],
            "deck_snapshots": ["decks/0-red.txt", "decks/1-gone.txt"]}
    assert run_deck_paths(run, meta) == [(run / "decks" / "0-red.txt").resolve(), None]
    # 舊的結果沒有副本：用原始路徑
    assert run_deck_paths(run, {"deck_files": [str(original)]}) == [original, None]
    # 副本路徑不能跑出結果資料夾
    assert run_deck_paths(run, {"deck_snapshots": ["../red.txt"]}) == [None, None]


def test_list_runs_pairings(project: Path):
    rec = project / "results" / "replay-20261210-120000"
    meta = json.loads((rec / "run.json").read_text(encoding="utf-8"))
    meta["deck_files"] = [str(project / "decks" / "red.txt"), str(project / "gauntlet" / "missing.txt")]
    meta["created"] = "2026-12-10T12:00:30"
    (rec / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    log_run = project / "results" / "forge-20261210-110000"
    (log_run / "decks").mkdir()
    (log_run / "decks" / "a.dck").write_text("[metadata]\nName=Mono Red (test)\n[Main]\n4 Soul-Scar Mage|M19\n", encoding="utf-8")

    runs = {r["id"]: r for r in list_runs(project / "results")}
    p = runs["replay-20261210-120000"]["pairings"]
    assert len(p) == 1 and p[0]["players"] == ["A", "B"] and p[0]["first"] == "game-000"
    assert (p[0]["wins"], p[0]["losses"], p[0]["draws"], p[0]["games"]) == (1, 0, 0, 1)
    assert p[0]["deck_paths"] == [project / "decks" / "red.txt", None]
    assert runs["replay-20261210-120000"]["created"] == "2026-12-10T12:00:30"

    log = runs["forge-20261210-110000"]
    assert log["created"] == "2026-12-10T11:00:00"  # 沒有 summary.json：用資料夾名稱的時間
    [lp] = log["pairings"]
    assert lp["players"] == ["Mono Red (test)", "UW Control (test)"] and lp["games"] == 2
    assert lp["first"] == "a__vs__b__000.0"
    assert lp["deck_paths"] == [log_run / "decks" / "a.dck", None]  # b.dck 不在結果資料夾也不在 forge-user


def test_api_runs_has_covers_not_paths(client, project: Path):  # noqa: F811
    rec = project / "results" / "replay-20261210-120000"
    meta = json.loads((rec / "run.json").read_text(encoding="utf-8"))
    meta["deck_files"] = [str(project / "decks" / "red.txt")]
    (rec / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    runs = {r["id"]: r for r in client.get("/api/runs").json()}
    p = runs["replay-20261210-120000"]["pairings"][0]
    assert "deck_paths" not in p
    assert p["decks"] == [{"cover": "Soul-Scar Mage", "colors": "R"}, {"cover": None, "colors": ""}]
