import gzip
import io
import json
import shutil
import threading
import urllib.parse
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB, CardNotFound
from deckanvil.viewer.recorder import parse_progress, recorder_command
from deckanvil.viewer.runs import list_runs, load_replay, read_run
from deckanvil.viewer.server import create_app

from test_viewer_textlog import LOG

CARDS = {
    "mountain": {"name": "Mountain", "type_line": "Basic Land — Mountain", "mana_cost": ""},
    "soul-scar mage": {"name": "Soul-Scar Mage", "type_line": "Creature — Human Wizard", "mana_cost": "{R}",
                       "oracle_text": "Prowess"},
    "lightning strike": {"name": "Lightning Strike", "type_line": "Instant", "mana_cost": "{1}{R}",
                         "oracle_text": "Lightning Strike deals 3 damage to any target."},
}
KUMANO = {"name": "Kumano Faces Kakkazan // Etching of Kumano", "layout": "transform", "type_line": "Enchantment — Saga // Enchantment Creature — Human Shaman",
          "card_faces": [{"name": "Kumano Faces Kakkazan", "mana_cost": "{R}", "type_line": "Enchantment — Saga", "oracle_text": "I — 1 damage"},
                         {"name": "Etching of Kumano", "mana_cost": "", "type_line": "Enchantment Creature — Human Shaman", "oracle_text": "Haste"}]}
CARDS.update({"kumano faces kakkazan // etching of kumano": KUMANO, "kumano faces kakkazan": KUMANO, "etching of kumano": KUMANO})

ARENA = """About
Name Test Red

Deck
20 Mountain
4 Soul-Scar Mage
4 Lightning Strike

Sideboard
2 Lightning Strike
"""


def _replay(seat_winner=0):
    state = {"turn": 1, "active": 0, "phase": "MAIN1", "players": [], "stack": []}
    return {"schema": "deckanvil-replay/1", "source": "forge-events", "approximate": False, "game": 0, "seed": 1,
            "players": [{"seat": 0, "name": "Ai(1)-A", "deck": "A"}, {"seat": 1, "name": "Ai(2)-B", "deck": "B"}],
            "result": {"winner": seat_winner, "turns": 1, "ms": 10, "timedOut": False, "error": None},
            "steps": [{"i": 0, "kind": "TURN", "text": "Turn 1 (Ai(1)-A)", "state": state}]}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "decks").mkdir()
    (tmp_path / "decks" / "red.txt").write_text(ARENA, encoding="utf-8")
    rec = tmp_path / "results" / "replay-20261210-120000"
    (rec / "games").mkdir(parents=True)
    with gzip.open(rec / "games" / "game-000.json.gz", "wt", encoding="utf-8") as f:
        json.dump(_replay(), f)
    (rec / "run.json").write_text(json.dumps({"deck": "A", "opponent": "B", "games": [
        {"index": 0, "file": "game-000.json.gz", "winner": 0, "turns": 1, "ms": 10, "steps": 1}]}), encoding="utf-8")
    logs = tmp_path / "results" / "forge-20261210-110000" / "logs"
    logs.mkdir(parents=True)
    (logs / "a__vs__b__000.log").write_text(LOG, encoding="utf-8")
    return tmp_path


@pytest.fixture
def client(project: Path, monkeypatch) -> TestClient:
    return _client(project, monkeypatch, CARDS)


def _client(project: Path, monkeypatch, cards: dict) -> TestClient:
    db = CardDB(project / "cards.json")
    db.cards = dict(cards)

    def ensure(names):  # 測試不連網：快取裡沒有就當作 Scryfall 找不到
        missing = [n for n in names if n not in db]
        if missing:
            raise CardNotFound("、".join(missing))

    monkeypatch.setattr(db, "ensure", ensure)
    env = ForgeEnv(project / "no-forge", project / "forge-user")
    return TestClient(create_app(project, env, db))


def test_list_runs_and_load(project: Path):
    runs = list_runs(project / "results")
    assert [r["id"] for r in runs] == ["replay-20261210-120000", "forge-20261210-110000"]
    assert all("games" not in r for r in runs)  # 清單只有摘要，每一局用 read_run 拿
    assert [r["game_count"] for r in runs] == [1, 2]
    rec, log = (read_run(project / "results", r["id"]) for r in runs)
    assert rec["kind"] == "replay" and rec["games"] == [{"id": "game-000", "winner": 0, "turns": 1, "steps": 1}]
    assert log["kind"] == "forge-log" and [g["id"] for g in log["games"]] == ["a__vs__b__000.0", "a__vs__b__000.1"]
    assert load_replay(project / "results", rec["id"], "game-000")["source"] == "forge-events"
    assert load_replay(project / "results", log["id"], "a__vs__b__000.0")["source"] == "forge-log"
    for bad_run, bad_game in [("..", "game-000"), (rec["id"], "../run"), (rec["id"], "game-999"), (log["id"], "a__vs__b__000.5")]:
        with pytest.raises(FileNotFoundError):
            load_replay(project / "results", bad_run, bad_game)


def test_api_runs_replay_cards(client: TestClient):
    runs = client.get("/api/runs").json()
    assert len(runs) == 2
    r = client.get("/api/replay/forge-20261210-110000/a__vs__b__000.0")
    assert r.status_code == 200 and r.json()["approximate"] is True
    assert client.get("/api/replay/forge-20261210-110000/nope.0").status_code == 404
    cards = client.post("/api/cards", json=["Soul-Scar Mage", "Human Token"]).json()
    assert cards["Soul-Scar Mage"]["oracle_text"] == "Prowess" and cards["Human Token"] is None


def test_api_decks_check_and_save(client: TestClient, project: Path):
    decks = client.get("/api/decks").json()
    assert decks == [{"path": "decks/red.txt", "name": "Test Red", "main": 28, "side": 2,
                      "problem": "主牌只有 28 張（至少要 40 張）", "cover": "Soul-Scar Mage", "auto": "Soul-Scar Mage",
                      "manual": None, "stale": False, "colors": "R"}]
    assert client.get("/api/decks/decks/red.txt").json()["text"] == ARENA

    ok = client.post("/api/decks/check", json={"text": ARENA}).json()
    assert ok == {"name": "Test Red", "main": 28, "side": 2, "unknown": [], "tokens": [], "problem": "主牌只有 28 張（至少要 40 張）",
                  "forge_checked": False, "forge_missing": [], "ai_weak": [], "ai_never_casts": {},
                  "cards": [{"name": "Mountain", "count": 20, "section": "main", "flag": None},
                            {"name": "Soul-Scar Mage", "count": 4, "section": "main", "flag": None},
                            {"name": "Lightning Strike", "count": 4, "section": "main", "flag": None},
                            {"name": "Lightning Strike", "count": 2, "section": "sideboard", "flag": None}],
                  "cover_key": "Test Red", "cover": "Soul-Scar Mage", "auto": "Soul-Scar Mage", "manual": None, "stale": False, "colors": "R"}
    bad = client.post("/api/decks/check", json={"text": ARENA + "1 Not A Real Card\n"}).json()
    assert bad["unknown"] == ["Not A Real Card"]
    assert bad["cards"][-1] == {"name": "Not A Real Card", "count": 1, "section": "sideboard", "flag": "unknown"}
    assert client.post("/api/decks/check", json={"text": "hello"}).status_code == 400

    saved = client.post("/api/decks", json={"text": ARENA}).json()
    assert saved["path"] == "decks/Test Red.txt"
    assert (project / "decks" / "Test Red.txt").read_text(encoding="utf-8") == ARENA
    assert client.post("/api/decks", json={"text": ARENA}).status_code == 409
    assert client.post("/api/decks", json={"text": ARENA, "overwrite": True}).status_code == 200
    # 牌組只有 decks/ 一個資料夾：舊版網頁送來的 folder 不理它，也不會寫到別的地方
    assert client.post("/api/decks", json={"text": ARENA, "folder": "gauntlet", "filename": "old"}).json()["path"] == "decks/old.txt"
    assert not (project / "gauntlet").exists()
    assert client.post("/api/decks", json={"text": ARENA, "filename": "../../evil"}).json()["path"] == "decks/evil.txt"


def test_api_battle_rejects_unknown_deck(client: TestClient):
    r = client.post("/api/battles", json={"mine": "decks/red.txt", "opponent": "../secret.txt", "games": 1})
    assert r.status_code == 404
    assert client.post("/api/battles", json={"mine": "decks/red.txt", "opponent": "decks/red.txt", "games": 0}).status_code == 422


def test_home_page(client: TestClient):
    r = client.get("/")
    assert r.status_code == 200 and "deckanvil" in r.text
    assert client.get("/static/app.js").status_code == 200


def test_recorder_progress_and_command(tmp_path: Path):
    g = parse_progress("REPLAY\t2\tgame-002.json.gz\t-\t17\t1500\t420\n")
    assert (g.index, g.file, g.winner, g.turns, g.ms, g.steps) == (2, "game-002.json.gz", None, 17, 1500, 420)
    assert parse_progress("REPLAY\t0\tgame-000.json.gz\t1\t9\t800\t200").winner == 1
    assert parse_progress("Read cards: 864 files") is None

    forge = tmp_path / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    env = ForgeEnv(forge, tmp_path / "user")
    cmd = recorder_command(env, tmp_path / "classes", ("a.dck", "b.dck"), tmp_path / "out", 3, 7, 60)
    assert cmd[cmd.index("--games") + 1] == "3" and cmd[cmd.index("--seed") + 1] == "7"
    assert "ReplayRecorder" in cmd and cmd[-1].endswith("b.dck")


FULL = ARENA.replace("20 Mountain", "52 Mountain")


def test_empty_deck_is_flagged_and_rejected(client: TestClient, project: Path):
    # 實際踩到的狀況：有一個 0 位元組的牌組檔，對手開局就因為抽不到牌判負
    (project / "decks" / "Name Azorius Control-Nov 13, 2026 .txt").write_text("", encoding="utf-8")
    (project / "decks" / "red.txt").write_text(FULL, encoding="utf-8")
    decks = {d["path"]: d for d in client.get("/api/decks").json()}
    assert decks["decks/red.txt"]["problem"] is None
    empty = decks["decks/Name Azorius Control-Nov 13, 2026 .txt"]
    assert empty["main"] == 0 and "沒有任何主牌" in empty["problem"]

    r = client.post("/api/battles", json={"mine": "decks/red.txt",
                                          "opponent": "decks/Name Azorius Control-Nov 13, 2026 .txt", "games": 1})
    assert r.status_code == 400 and "沒有任何主牌" in r.json()["detail"]
    assert client.post("/api/decks/check", json={"text": FULL}).json()["problem"] is None


def test_save_never_writes_empty_or_odd_filenames(client: TestClient, project: Path):
    # 使用者的空檔「Name Azorius Control-Nov 13, 2026 .txt」不是 viewer 產生的：
    # viewer 存檔一定有主牌、檔名會去掉前後空白，而且 Arena 的 Name 行只會變成牌組名稱
    before = set((project / "decks").iterdir())
    for text in ["", "About\nName Azorius Control-Nov 13, 2026\n", "Sideboard\n2 Lightning Strike\n"]:
        assert client.post("/api/decks", json={"text": text}).status_code == 400
    assert set((project / "decks").iterdir()) == before

    arena = "About\nName Azorius Control-Nov 13, 2026\n\nDeck\n60 Mountain\n"
    r = client.post("/api/decks", json={"text": arena}).json()
    assert r == {"path": "decks/Azorius Control-Nov 13, 2026.txt", "name": "Azorius Control-Nov 13, 2026"}
    assert (project / r["path"]).read_text(encoding="utf-8") == arena
    r = client.post("/api/decks", json={"text": arena, "filename": "  spaced name  "}).json()
    assert r["path"] == "decks/spaced name.txt"


def test_battle_without_seed_gets_a_recorded_seed(client: TestClient, project: Path, monkeypatch):
    # 沒填種子時伺服器挑一個並回報，使用者才能重跑出同樣的結果
    from deckanvil.viewer import recorder

    full = ARENA.replace("20 Mountain", "52 Mountain")
    (project / "decks" / "red.txt").write_text(full, encoding="utf-8")
    seen = []
    monkeypatch.setattr(recorder, "record_games", lambda *a, **k: seen.append(k["seed"]) or (_ for _ in ()).throw(RuntimeError("stop")))
    body = {"mine": "decks/red.txt", "opponent": "decks/red.txt", "games": 1}
    job = client.post("/api/battles", json=body).json()
    assert isinstance(job["seed"], int) and job["seed"] > 0
    assert client.post("/api/battles", json={**body, "seed": 42}).json()["seed"] == 42
    import time
    for _ in range(50):
        if len(seen) == 2:
            break
        time.sleep(0.02)
    assert sorted(seen) == sorted([job["seed"], 42])


def test_pages_are_always_revalidated(client: TestClient):
    # 更新 viewer 後，瀏覽器不能沿用舊的 app.js／logtext.js
    assert client.get("/").headers["cache-control"] == "no-store"  # 裡面有設定（prefs.py），每次都要拿新的
    static = client.get("/static/app.js")
    assert static.status_code == 200
    assert static.headers["cache-control"] == "no-cache"
    assert client.get("/static/logtext.js").headers["cache-control"] == "no-cache"
    assert client.get("/api/runs").headers["cache-control"] == "no-store"


def test_card_image_is_cached_locally(client: TestClient, project: Path, monkeypatch):
    import io
    import urllib.request

    calls = []

    def fake_urlopen(req, timeout=0):
        calls.append(req.full_url)
        return io.BytesIO(b"\xff\xd8fake-jpeg")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    for _ in range(2):
        r = client.get("/api/card-image", params={"name": "Lightning Strike", "version": "art_crop"})
        assert r.status_code == 200 and r.content == b"\xff\xd8fake-jpeg"
    assert len(calls) == 1 and "version=art_crop" in calls[0] and "exact=Lightning+Strike" in calls[0]
    # 卡圖不會變，瀏覽器可以長期快取（不被 API 的 no-store 蓋掉）
    assert r.headers["cache-control"] == "max-age=604800"
    assert client.get("/api/card-image", params={"name": "Lightning Strike", "version": "png"}).status_code == 400
    assert client.get("/api/card-image", params={"name": "No Such Card"}).status_code == 404


def test_double_faced_card_images(client: TestClient, monkeypatch):
    import io
    import urllib.request

    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: calls.append(req.full_url) or io.BytesIO(b"jpg"))
    info = client.post("/api/cards", json=["Etching of Kumano", "Lightning Strike"]).json()
    assert info["Etching of Kumano"]["dfc"] is True and info["Lightning Strike"]["dfc"] is False
    assert [f["name"] for f in info["Etching of Kumano"]["faces"]] == ["Kumano Faces Kakkazan", "Etching of Kumano"]
    assert client.get("/api/card-image", params={"name": "Etching of Kumano", "face": "back"}).status_code == 200
    assert client.get("/api/card-image", params={"name": "Etching of Kumano"}).status_code == 200
    assert len(calls) == 2 and "face=back" in calls[0] and "face=" not in calls[1]  # 正反面分開快取
    assert client.get("/api/card-image", params={"name": "Lightning Strike", "face": "back"}).status_code == 404
    assert client.get("/api/card-image", params={"name": "Etching of Kumano", "face": "side"}).status_code == 400


def test_card_image_uses_url_from_card_cache(project: Path, monkeypatch):
    """卡片快取有卡圖網址就直接從 cards.scryfall.io 抓（不限速），不用每張圖都問 /cards/named（每秒只能 2 次）。"""
    import io
    import urllib.request

    strike = {**CARDS["lightning strike"], "image_uris": {"normal": "https://cards.scryfall.io/normal/ls.jpg",
                                                          "art_crop": "https://cards.scryfall.io/art_crop/ls.jpg"}}
    kumano = {**KUMANO, "card_faces": [{**KUMANO["card_faces"][0], "image_uris": {"normal": "https://cards.scryfall.io/normal/k1.jpg"}},
                                       {**KUMANO["card_faces"][1], "image_uris": {"normal": "https://cards.scryfall.io/normal/k2.jpg"}}]}
    cards = {**CARDS, "lightning strike": strike, "etching of kumano": kumano}
    client = _client(project, monkeypatch, cards)
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: calls.append(req.full_url) or io.BytesIO(b"jpg"))
    for params in ({"name": "Lightning Strike", "version": "art_crop"}, {"name": "Lightning Strike"},
                   {"name": "Etching of Kumano"}, {"name": "Etching of Kumano", "face": "back"}, {"name": "Mountain"}):
        assert client.get("/api/card-image", params=params).status_code == 200
    assert calls[:4] == ["https://cards.scryfall.io/art_crop/ls.jpg", "https://cards.scryfall.io/normal/ls.jpg",
                         "https://cards.scryfall.io/normal/k1.jpg", "https://cards.scryfall.io/normal/k2.jpg"]
    assert "/cards/named?" in calls[4] and "exact=Mountain" in calls[4]  # 舊快取沒存網址：照舊問 Scryfall


def test_host_check_blocks_dns_rebinding(project: Path):
    from deckanvil.viewer.server import LOCAL_HOSTS

    env = ForgeEnv(project / "forge", project / "forge-user")
    app = create_app(project, env, CardDB(project / "cards.json"), allowed_hosts=LOCAL_HOSTS)
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    assert c.get("/api/jobs").status_code == 200
    assert c.get("/api/jobs", headers={"host": "localhost:8765"}).status_code == 200
    assert c.get("/api/jobs", headers={"host": "evil.example:8765"}).status_code == 400


def test_job_list_and_ollama_host_must_be_http(client: TestClient):
    assert client.get("/api/jobs").json() == []
    r = client.get("/api/pilot/models", params={"host": "file:///C:/Windows/win.ini"}).json()
    assert r["ollama"]["ok"] is False and "http://" in r["ollama"]["error"]


REC, LOG_RUN = "replay-20261210-120000", "forge-20261210-110000"


def test_export_runs_zips_result_folders(client: TestClient, project: Path):
    r = client.post("/api/runs/export", json={"ids": [REC]})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert f"filename*=UTF-8''{REC}.zip" in r.headers["content-disposition"]
    folder = project / "results" / REC
    expected = sorted(f"{REC}/{f.relative_to(folder).as_posix()}" for f in folder.rglob("*") if f.is_file())
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert sorted(names) == expected and f"{REC}/games/game-000.json.gz" in names
    # 好幾批：每批一個資料夾，重複送的只打包一次
    r = client.post("/api/runs/export", json={"ids": [REC, LOG_RUN, REC]})
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert {n.split("/")[0] for n in names} == {REC, LOG_RUN} and len(names) == len(set(names))
    assert urllib.parse.unquote(r.headers["content-disposition"]).endswith("-2批.zip")
    # 只能打包 results/ 底下的結果資料夾
    for bad in (["../decks"], [".."], ["nope"], ["results"]):
        assert client.post("/api/runs/export", json={"ids": bad}).status_code == 404
    assert client.post("/api/runs/export", json={"ids": []}).status_code == 422


def test_delete_runs_moves_folders_to_trash(client: TestClient, project: Path, monkeypatch):
    from deckanvil.viewer import server

    trashed = []

    def fake_trash(path: Path) -> None:  # 測試不真的丟進資源回收筒
        if path.name == "replay-locked":
            raise OSError("檔案正由另一個程序使用")
        trashed.append(path.name)
        shutil.rmtree(path)

    monkeypatch.setattr(server, "trash", fake_trash)
    monkeypatch.setattr(server, "recycle_problem", lambda path: None)
    # 格式不對、跑出 results/、跟資料夾名稱不完全一樣的：整批都不動
    for bad in (["../decks"], [".."], ["../decks", REC], [REC + "."]):
        assert client.post("/api/runs/delete", json={"ids": bad}).status_code == 404
    r = client.post("/api/runs/delete", json={"ids": [REC.upper()]})
    if (project / "results" / REC.upper()).exists():  # Windows、macOS 不分大小寫：開得到，但名稱不一樣
        assert r.status_code == 404
    else:  # Linux 分大小寫：沒有這個資料夾，當成已經不在了
        assert r.json()["deleted"] == [] and r.json()["skipped"][0]["id"] == REC.upper()
    assert trashed == [] and (project / "results" / REC).is_dir()
    # 已經不在的（例如在別的分頁刪掉了）另外列出，其他的照刪
    r = client.post("/api/runs/delete", json={"ids": ["nope"]}).json()
    assert r["deleted"] == [] and r["skipped"][0]["id"] == "nope" and "不在" in r["skipped"][0]["reason"]

    assert client.post("/api/runs/delete", json={"ids": [REC]}).json() == {"deleted": [REC], "skipped": []}
    assert trashed == [REC] and not (project / "results" / REC).exists()
    assert (project / "results" / LOG_RUN).is_dir() and (project / "decks" / "red.txt").is_file()
    assert [r["id"] for r in client.get("/api/runs").json()] == [LOG_RUN]

    # 移到資源回收筒失敗（例如檔案被佔用）：回報原因，資料夾留著
    (project / "results" / "replay-locked" / "games").mkdir(parents=True)
    r = client.post("/api/runs/delete", json={"ids": ["replay-locked"]}).json()
    assert r == {"deleted": [], "skipped": [{"id": "replay-locked", "reason": "移到資源回收筒失敗：檔案正由另一個程序使用"}]}
    assert (project / "results" / "replay-locked").is_dir()


def test_run_id_must_match_folder_case_when_resolve_keeps_case(client: TestClient, project: Path, monkeypatch):
    # macOS 不分大小寫，但 resolve() 不會換成資料夾真正的名稱：「REPLAY-X」照樣開到 replay-x，
    # AI 報告「只跑一份」、產生中不能刪的檢查就被繞過。這裡把 resolve 換成同樣的行為，在 Windows 上也測得到
    import os

    from deckanvil.viewer import server

    monkeypatch.setattr(server, "trash", lambda path: pytest.fail("名稱不一樣的不該被刪"))
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
    assert client.get(f"/api/runs/{REC}").status_code == 200
    for bad in (REC.upper(), REC + "."):
        assert client.get(f"/api/runs/{bad}").status_code == 404
        assert client.post(f"/api/analysis/{bad}/ai-report", json={"profile": "x"}).status_code == 404
    assert client.post("/api/runs/delete", json={"ids": [REC + "."]}).status_code == 404


def test_delete_skips_run_still_recording(client: TestClient, project: Path, monkeypatch):
    # 對打錄製中的結果資料夾（名稱結尾是工作 id）不能刪
    from deckanvil.viewer import recorder, server

    (project / "decks" / "red.txt").write_text(ARENA.replace("20 Mountain", "52 Mountain"), encoding="utf-8")
    release = threading.Event()

    def slow_record(*a, **k):
        release.wait(5)
        raise RuntimeError("stop")

    monkeypatch.setattr(recorder, "record_games", slow_record)
    monkeypatch.setattr(server, "trash", lambda path: pytest.fail("錄製中的結果不該被刪"))
    job = client.post("/api/battles", json={"mine": "decks/red.txt", "opponent": "decks/red.txt", "games": 1}).json()
    busy = project / "results" / f"replay-20261211-000000-{job['id']}"
    (busy / "games").mkdir(parents=True)
    try:
        r = client.post("/api/runs/delete", json={"ids": [busy.name]}).json()
        assert r == {"deleted": [], "skipped": [{"id": busy.name, "reason": "還在錄製中"}]}
        assert busy.is_dir()
        r = client.post("/api/runs/export", json={"ids": [busy.name]})  # 錄到一半的也不能打包
        assert r.status_code == 409 and "錄製中" in r.json()["detail"]
    finally:
        release.set()



def test_export_skips_missing_runs_and_junctions(client: TestClient, project: Path, tmp_path_factory):
    # 選的結果有一批已經不在：其他照樣打包，標頭告訴網頁少了幾批
    r = client.post("/api/runs/export", json={"ids": [REC, "replay-gone"]})
    assert r.status_code == 200 and r.headers["x-missing-runs"] == "1"
    assert {n.split("/")[0] for n in zipfile.ZipFile(io.BytesIO(r.content)).namelist()} == {REC}
    assert client.post("/api/runs/export", json={"ids": ["replay-gone"]}).status_code == 404
    # 結果資料夾裡的 junction（或符號連結）不跟進，不會把外面的檔案打包出去
    import os
    if os.name == "nt":
        import _winapi
        secret = tmp_path_factory.mktemp("outside")
        (secret / "secret.txt").write_text("不該被打包", encoding="utf-8")
        _winapi.CreateJunction(str(secret), str(project / "results" / REC / "linked"))
        names = zipfile.ZipFile(io.BytesIO(client.post("/api/runs/export", json={"ids": [REC]}).content)).namelist()
        assert names and not any("secret" in n or "linked" in n for n in names)


def test_delete_refuses_when_recycle_bin_would_delete_permanently(client: TestClient, project: Path, monkeypatch):
    # send2trash 在 Windows 上不會問「要永久刪除嗎？」：沒有資源回收筒的磁碟、資料夾太大時會直接刪掉
    from deckanvil.viewer import server

    real_check = server.recycle_problem
    monkeypatch.setattr(server, "trash", lambda path: pytest.fail("會被永久刪除時不能丟"))
    monkeypatch.setattr(server, "recycle_problem", lambda path: "這個磁碟沒有資源回收筒")
    r = client.post("/api/runs/delete", json={"ids": [REC]}).json()
    assert r["deleted"] == [] and r["skipped"][0]["reason"].startswith("這個磁碟沒有資源回收筒")
    assert (project / "results" / REC).is_dir()
    # 真的檢查一次專案所在的磁碟：不能出錯（一般的本機硬碟應該沒問題）
    assert real_check(project) is None


def _zip(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _import(client: TestClient, data: bytes, name: str = "x.zip", ctype: str = "application/zip"):
    return client.post("/api/runs/import", params={"name": name}, content=data, headers={"Content-Type": ctype})


def test_import_round_trip_from_export(client: TestClient, project: Path):
    # 匯出的 zip 拿到別台電腦匯入：結果資料夾原樣放回 results/，回放、勝負都跟原本一樣
    before = client.get("/api/runs").json()
    exported = client.post("/api/runs/export", json={"ids": [REC, LOG_RUN]}).content
    old_mtime = (project / "results" / REC / "run.json").stat().st_mtime
    for run in (REC, LOG_RUN):
        shutil.rmtree(project / "results" / run)
    assert client.get("/api/runs").json() == []

    r = _import(client, exported, "deckanvil-results.zip", "application/x-zip-compressed")
    assert r.status_code == 200
    assert r.json() == {"imported": sorted([REC, LOG_RUN]), "skipped": [], "ignored": 0}
    assert client.get("/api/runs").json() == before
    assert client.get(f"/api/replay/{REC}/game-000").json()["result"]["winner"] == 0
    assert abs((project / "results" / REC / "run.json").stat().st_mtime - old_mtime) <= 2  # 保留原本的時間
    assert not [p for p in (project / "results").iterdir() if p.name.startswith(".import-")]  # 暫存資料夾清掉了

    # 再匯入一次：同名的結果不覆蓋
    (project / "results" / REC / "note.txt").write_text("自己加的", encoding="utf-8")
    r = _import(client, exported).json()
    assert r["imported"] == [] and {s["id"] for s in r["skipped"]} == {REC, LOG_RUN}
    assert all("同名" in s["reason"] for s in r["skipped"])
    assert (project / "results" / REC / "note.txt").read_text(encoding="utf-8") == "自己加的"


def test_import_accepts_wrapped_and_bare_zips(client: TestClient, project: Path):
    game = gzip.compress(json.dumps(_replay(1)).encode())
    # 整個 results/ 一起壓、macOS 壓縮時附帶的檔案：照樣找得到結果，多的檔案不碰
    data = _zip({"results/replay-20261201-000000/games/game-000.json.gz": game,
                 "results/replay-20261201-000000/.DS_Store": "x",
                 "__MACOSX/results/replay-20261201-000000/games/._game-000.json.gz": "x",
                 "results/readme.txt": "說明"})
    r = _import(client, data).json()
    assert r == {"imported": ["replay-20261201-000000"], "skipped": [], "ignored": 1}
    got = sorted(p.relative_to(project / "results").as_posix() for p in (project / "results").rglob("*") if p.is_file())
    assert "replay-20261201-000000/games/game-000.json.gz" in got
    assert not any("DS_Store" in g or "MACOSX" in g or "readme" in g for g in got)
    # 直接壓結果資料夾的內容（沒有外層資料夾）：用 zip 的檔名當結果名稱，瀏覽器加的「 (1)」去掉
    data = _zip({"games/game-000.json.gz": game, "run.json": "{}"})
    r = _import(client, data, "replay-20261202-000000 (1).zip").json()
    assert r["imported"] == ["replay-20261202-000000"]
    ids = [x["id"] for x in client.get("/api/runs").json()]
    assert "replay-20261202-000000" in ids and "replay-20261201-000000" in ids


def test_import_rejects_unsafe_and_invalid_zips(client: TestClient, project: Path, monkeypatch):
    from deckanvil.viewer import runimport

    game = gzip.compress(json.dumps(_replay()).encode())
    outside = [p.relative_to(project).as_posix() for p in project.rglob("*")]
    data = _zip({
        "../evil/games/game-000.json.gz": game,  # 結果資料夾名稱跑出去
        "replay-a/games/game-000.json.gz": game, "replay-a/../../evil.txt": "x",  # 裡面的檔案跑出去
        "replay-b/games/game-000.json.gz": game, "replay-b/NUL.txt": "x",  # Windows 裝置名稱
        "replay-c/games/game-000.json.gz": game, "replay-c/a:b": "x",  # 看起來像磁碟代號：會寫到 a 槽
        "replay-d/games/game-000.json.gz": game, "replay-d/C:/evil.txt": "x",
        "replay-e/games/game-000.json.gz": game, "replay-e/note.txt:b": "x",  # 檔案串流
        "CON/games/game-000.json.gz": game,
        "replay-ok/games/game-000.json.gz": game,
    })
    r = _import(client, data).json()
    assert r["imported"] == ["replay-ok"]
    assert {s["id"] for s in r["skipped"]} == {"../evil", "replay-a", "replay-b", "replay-c", "replay-d", "replay-e", "CON"}
    # 在解壓縮之前就擋掉，不是等寫檔失敗才發現
    assert all("不能用" in s["reason"] or "不能當" in s["reason"] for s in r["skipped"]), r["skipped"]
    added = sorted(set(p.relative_to(project).as_posix() for p in project.rglob("*")) - set(outside))
    assert added == ["results/replay-ok", "results/replay-ok/games", "results/replay-ok/games/game-000.json.gz"]
    assert not (project / "evil.txt").exists() and not (project / "evil").exists()
    assert not any((project / "results" / n).exists() for n in ("replay-a", "replay-b", "replay-c", "CON"))

    assert _import(client, b"not a zip").status_code == 400
    assert _import(client, _zip({"readme.txt": "沒有結果"})).status_code == 400
    assert _import(client, data, ctype="text/plain").status_code == 415  # 別的網站用表單送不出 zip 的 Content-Type
    assert client.post("/api/runs/import", json={"ids": [REC]}).status_code == 415
    monkeypatch.setattr(runimport, "MAX_UNPACKED", 10)  # 解開後太大（zip 炸彈）
    r = _import(client, _zip({"replay-big/games/game-000.json.gz": game}))
    assert r.status_code == 400 and "GB" in r.json()["detail"] and not (project / "results" / "replay-big").exists()


def test_import_corrupted_entry_leaves_nothing_behind(client: TestClient, project: Path):
    # zip 裡的檔案解到一半發現壞掉（CRC 不對）：這批跳過，不留下殘缺的結果和暫存資料夾
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("replay-bad/games/game-000.json.gz", gzip.compress(json.dumps(_replay()).encode()))
        z.writestr("replay-bad/run.json", "MARKER-0123456789")
    data = buf.getvalue().replace(b"MARKER-0123456789", b"MARKER-9876543210")
    r = _import(client, data).json()
    assert r["imported"] == [] and r["skipped"][0]["id"] == "replay-bad" and "讀不出來" in r["skipped"][0]["reason"]
    assert sorted(p.name for p in (project / "results").iterdir()) == sorted([REC, LOG_RUN])


# ------------------------------------------------------------------ 結果清單：摘要＋快取、單一結果、gz 直送


def test_run_list_cache_follows_run_json_and_deletes(project: Path):
    results = project / "results"
    rec = results / "replay-20261210-120000"
    assert {r["id"]: r["game_count"] for r in list_runs(results)}["replay-20261210-120000"] == 1
    # 錄製中 run.json 會一直更新：清單要讀到新的局數（不能一直用快取）
    meta = json.loads((rec / "run.json").read_text(encoding="utf-8"))
    meta["games"].append({"index": 1, "file": "game-001.json.gz", "winner": 1, "turns": 2, "ms": 10, "steps": 3})
    (rec / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    [summary] = [r for r in list_runs(results) if r["id"] == rec.name]
    assert summary["game_count"] == 2 and summary["pairings"][0]["losses"] == 1
    assert [g["id"] for g in read_run(results, rec.name)["games"]] == ["game-000", "game-001"]
    # 改了清單拿到的資料，不能改到快取
    summary["pairings"][0]["deck_paths"].append("x")
    summary["players"] = ["改掉"]
    again = next(r for r in list_runs(results) if r["id"] == rec.name)
    assert again["players"] == ["A", "B"] and len(again["pairings"][0]["deck_paths"]) == 2
    # 刪掉的結果從清單和快取消失
    shutil.rmtree(rec)
    assert [r["id"] for r in list_runs(results)] == ["forge-20261210-110000"]
    with pytest.raises(FileNotFoundError):
        read_run(results, rec.name)


def test_run_list_cache_follows_new_log_files(project: Path):
    results = project / "results"
    logs = results / "forge-20261210-110000" / "logs"
    assert next(r for r in list_runs(results) if r["kind"] == "forge-log")["game_count"] == 2
    (logs / "a__vs__b__001.log").write_text(LOG, encoding="utf-8")
    assert next(r for r in list_runs(results) if r["kind"] == "forge-log")["game_count"] == 4


def test_api_runs_summary_and_detail(client: TestClient):
    runs = client.get("/api/runs").json()
    assert [r["game_count"] for r in runs] == [1, 2] and all("games" not in r for r in runs)
    assert client.get("/api/runs").json() == runs  # 第二次走快取，代表牌（decks）還在
    assert all("decks" in p and "deck_paths" not in p for r in runs for p in r["pairings"])
    detail = client.get("/api/runs/forge-20261210-110000").json()
    assert [g["id"] for g in detail["games"]] == ["a__vs__b__000.0", "a__vs__b__000.1"]
    assert detail["pairings"][0]["decks"] and detail["game_count"] == 2
    for bad in ("nope", "..", "replay-20261210-120000."):
        assert client.get(f"/api/runs/{bad}").status_code == 404


def test_api_replay_sends_recorded_gzip_as_is(client: TestClient, project: Path):
    url = "/api/replay/replay-20261210-120000/game-000"
    gz = (project / "results" / "replay-20261210-120000" / "games" / "game-000.json.gz").read_bytes()
    r = client.get(url)
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    assert r.json() == _replay() and int(r.headers["content-length"]) == len(gz)
    # 不收 gzip 的客戶端拿到一般的 JSON
    plain = client.get(url, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and plain.json() == _replay()
    assert client.get("/api/replay/replay-20261210-120000/game-999").status_code == 404


def test_api_replay_merges_decisions_instead_of_raw_gzip(client: TestClient, project: Path):
    rec = project / "results" / "replay-20261210-120000"
    (rec / "decisions.jsonl").write_text(json.dumps(
        {"game": 0, "seat": 0, "log_index": 0, "kind": "main", "choice": "Mountain", "reason": "上地",
         "status": "ok"}, ensure_ascii=False) + "\n", encoding="utf-8")
    r = client.get("/api/replay/replay-20261210-120000/game-000")
    assert "content-encoding" not in r.headers
    assert [d["choice"] for d in r.json()["decisions"]] == ["Mountain"]
