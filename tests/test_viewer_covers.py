import json
from pathlib import Path

from deckanvil.deck import parse_deck_text
from deckanvil.scryfall import CardDB
from deckanvil.viewer.covers import CoverOverrides, DeckCovers, cover_key, deck_colors, describe_cover, pick_cover
from deckanvil.viewer.runs import list_runs, run_deck_paths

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
    assert covers.get(f) == {"cover": "Soul-Scar Mage", "auto": "Soul-Scar Mage", "manual": None, "stale": False,
                             "colors": "R"}
    f.write_text("Deck\n3 Teferi, Hero of Dominaria\n20 Island\n", encoding="utf-8")
    import os
    os.utime(f, (f.stat().st_atime, f.stat().st_mtime + 5))
    assert covers.get(f)["cover"] == "Teferi, Hero of Dominaria"
    assert covers.get(None)["cover"] is None
    assert covers.get(tmp_path / "missing.txt") == DeckCovers.EMPTY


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


def test_run_deck_paths_finds_decks_moved_into_decks_folder(tmp_path: Path):
    # gauntlet/ 合併進 decks/ 之後，舊結果記的原始路徑不見了：改找專案 decks/ 裡同檔名的牌表
    run = tmp_path / "results" / "replay-20261210-120000"
    run.mkdir(parents=True)
    (tmp_path / "decks").mkdir()
    moved = tmp_path / "decks" / "azorius.txt"
    moved.write_text("Deck\n4 Lightning Strike\n", encoding="utf-8")
    meta = {"deck_files": [str(tmp_path / "gauntlet" / "azorius.txt"),  # 這台電腦錄的
                           "D:\\other\\gauntlet\\azorius.txt"]}  # 別台 Windows 錄的，用反斜線
    assert run_deck_paths(run, meta) == [moved.resolve(), moved.resolve()]
    assert run_deck_paths(run, {"deck_files": [str(tmp_path / "gauntlet" / "gone.txt")]}) == [None, None]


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
    assert [(d["cover"], d["colors"]) for d in p["decks"]] == [("Soul-Scar Mage", "R"), (None, "")]


def test_cover_overrides_by_deck_name(tmp_path: Path):
    db = _db(tmp_path)
    store = CoverOverrides(tmp_path / "data" / "deck-covers.json")
    deck = parse_deck_text("About\nName Test Red\n\nDeck\n4 Soul-Scar Mage\n4 Lightning Strike\n20 Mountain\n")
    assert describe_cover(deck, db, store)["cover"] == "Soul-Scar Mage"
    store.set("Test Red ", "Lightning Strike")  # 名稱前後空白不影響
    d = describe_cover(deck, db, store)
    assert (d["cover"], d["auto"], d["manual"], d["stale"]) == ("Lightning Strike", "Soul-Scar Mage", "Lightning Strike", False)
    assert json.loads((tmp_path / "data" / "deck-covers.json").read_text(encoding="utf-8")) == {"Test Red": "Lightning Strike"}
    # 另一個實例（例如重開 viewer）讀得到
    assert CoverOverrides(tmp_path / "data" / "deck-covers.json").get("Test Red") == "Lightning Strike"
    # 牌表拿掉那張牌：改回自動，標記 stale
    gone = parse_deck_text("About\nName Test Red\n\nDeck\n4 Soul-Scar Mage\n20 Mountain\n")
    d = describe_cover(gone, db, store)
    assert (d["cover"], d["manual"], d["stale"]) == ("Soul-Scar Mage", None, True)
    # 雙面牌寫正面名稱也對得上
    store.set("Test Red", "Kumano Faces Kakkazan // Etching of Kumano")
    dfc = parse_deck_text("About\nName Test Red\n\nDeck\n4 Kumano Faces Kakkazan\n4 Soul-Scar Mage\n")
    assert describe_cover(dfc, db, store)["manual"] == "Kumano Faces Kakkazan // Etching of Kumano"
    store.set("Test Red", None)
    assert store.get("Test Red") is None


def test_api_deck_cover_changes_decks_and_runs(client, project: Path):  # noqa: F811
    rec = project / "results" / "replay-20261210-120000"
    meta = json.loads((rec / "run.json").read_text(encoding="utf-8"))
    meta["deck_files"] = [str(project / "decks" / "red.txt")]
    (rec / "run.json").write_text(json.dumps(meta), encoding="utf-8")

    r = client.put("/api/deck-covers", json={"deck": "Test Red", "card": "Lightning Strike"})
    assert r.status_code == 200 and r.json() == {"deck": "Test Red", "card": "Lightning Strike"}
    [deck] = client.get("/api/decks").json()
    assert (deck["cover"], deck["manual"], deck["auto"]) == ("Lightning Strike", "Lightning Strike", "Soul-Scar Mage")
    runs = {x["id"]: x for x in client.get("/api/runs").json()}
    assert runs["replay-20261210-120000"]["pairings"][0]["decks"][0]["cover"] == "Lightning Strike"
    from test_viewer_server import ARENA
    assert client.post("/api/decks/check", json={"text": ARENA}).json()["cover"] == "Lightning Strike"

    # 改回自動
    assert client.put("/api/deck-covers", json={"deck": "Test Red", "card": None}).status_code == 200
    assert client.get("/api/decks").json()[0]["cover"] == "Soul-Scar Mage"
    # 快取裡沒有的牌、空的牌組名稱不收
    assert client.put("/api/deck-covers", json={"deck": "Test Red", "card": "Not A Real Card"}).status_code == 400
    assert client.put("/api/deck-covers", json={"deck": "", "card": "Lightning Strike"}).status_code == 422


def test_cover_key_falls_back_to_filename():
    arena = parse_deck_text("Deck\n4 Soul-Scar Mage\n20 Mountain\n", default_name="")  # Arena 匯出：沒有 Name
    named = parse_deck_text("About\nName Test Red\n\nDeck\n4 Soul-Scar Mage\n", default_name="")
    assert cover_key(named, "red") == "Test Red"
    assert cover_key(arena, "紅先鋒") == "紅先鋒"
    assert cover_key(arena, "0-紅先鋒", snapshot=True) == "紅先鋒"  # 結果資料夾裡的副本：去掉座位編號
    assert cover_key(arena, "0-紅先鋒") == "0-紅先鋒"  # decks/ 裡的檔案本來就叫這個名字
    assert cover_key(arena) == ""  # 新牌組還沒存檔：不能指定


def test_api_deck_cover_without_name(client, project: Path):  # noqa: F811
    arena = "Deck\n20 Mountain\n4 Soul-Scar Mage\n4 Lightning Strike\n"
    (project / "decks" / "紅先鋒.txt").write_text(arena, encoding="utf-8")
    rec = project / "results" / "replay-20261210-120000"
    (rec / "decks").mkdir()
    (rec / "decks" / "0-紅先鋒.txt").write_text(arena, encoding="utf-8")  # 對打留下的牌表副本
    meta = json.loads((rec / "run.json").read_text(encoding="utf-8"))
    meta["deck_snapshots"] = ["decks/0-紅先鋒.txt"]
    (rec / "run.json").write_text(json.dumps(meta), encoding="utf-8")

    def check(**extra):
        return client.post("/api/decks/check", json={"text": arena, **extra}).json()

    r = check(path="decks/紅先鋒.txt")
    assert (r["name"], r["cover_key"], r["cover"], r["manual"]) == ("", "紅先鋒", "Soul-Scar Mage", None)
    assert check()["cover_key"] == ""  # 新牌組還沒存檔

    assert client.put("/api/deck-covers", json={"deck": "紅先鋒", "card": "Lightning Strike"}).status_code == 200
    assert check(path="decks/紅先鋒.txt")["manual"] == "Lightning Strike"
    decks = {d["path"]: d for d in client.get("/api/decks").json()}
    assert (decks["decks/紅先鋒.txt"]["cover"], decks["decks/紅先鋒.txt"]["manual"]) == ("Lightning Strike", "Lightning Strike")
    assert decks["decks/red.txt"]["manual"] is None  # 有 Name 的牌組不受影響
    runs = {x["id"]: x for x in client.get("/api/runs").json()}
    assert runs["replay-20261210-120000"]["pairings"][0]["decks"][0]["manual"] == "Lightning Strike"


def test_run_deck_paths_only_trusts_files_inside_project(tmp_path: Path):
    # 匯入別人給的結果：run.json 的路徑可能指到專案外面或網路分享，不能去讀（也不能去檢查存不存在）
    project = tmp_path / "proj"
    run = project / "results" / "replay-20261210-120000"
    run.mkdir(parents=True)
    (project / "decks").mkdir()
    inside = project / "decks" / "mine.txt"
    inside.write_text("Deck\n40 Island\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("Deck\n40 Island\n", encoding="utf-8")
    assert run_deck_paths(run, {"deck_files": [str(inside), str(outside)]}) == [inside, None]
    assert run_deck_paths(run, {"deck_files": [str(project / "decks" / ".." / ".." / "secret.txt")]}) == [None, None]
    assert run_deck_paths(run, {"deck_snapshots": [str(outside)]}) == [None, None]
    # 網路路徑：只拿檔名去專案 decks/ 找
    assert run_deck_paths(run, {"deck_files": ["\\\\evil-host\\share\\mine.txt"]}) == [inside, None]
    assert run_deck_paths(run, {"deck_snapshots": ["\\\\evil-host\\share\\x.txt"]}) == [None, None]
