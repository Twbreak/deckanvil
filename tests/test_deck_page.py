"""牌組頁：抽牌模擬 API、分組、編輯存回原檔、刪除牌組。"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_viewer_server import ARENA, CARDS, client, project  # noqa: F401  （pytest fixture）

RED = "decks/red.txt"


# ---------------------------------------------------------------- 抽牌模擬


def test_goldfish_api(client: TestClient):
    r = client.post("/api/goldfish", json={"text": ARENA, "games": 1000, "turns": 6, "seed": 7,
                                           "needs": ["Lightning Strike", "Soul-Scar Mage + Nope Card"]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["labels"] == ["先手", "後手"] and d["games"] == 1000 and d["turns"] == 6 and d["keep"] == [2, 5]
    assert d["deck"]["name"] == "Test Red" and d["deck"]["lands"] == 20 and d["deck"]["size"] == 28
    assert d["deck"]["size_warning"]  # 28 張不是 40／60
    assert [n["label"] for n in d["needs"]] == ["Lightning Strike", "Soul-Scar Mage + Nope Card"]
    assert d["notes"] == ["條件裡的「nope card」不在主牌裡，這組條件不會成立"]
    assert all(rates[-1] == 0 for rates in d["needs"][1]["rates"])  # 抓不到不在主牌裡的牌
    assert d["flood"]["turn"] == 6 and len(d["mana"]) == 2

    same = client.post("/api/goldfish", json={"text": ARENA, "games": 1000, "turns": 6, "seed": 7,
                                              "needs": ["Lightning Strike", "Soul-Scar Mage + Nope Card"]}).json()
    assert same["land_drop"] == d["land_drop"]  # 同一個 seed 結果一樣

    one = client.post("/api/goldfish", json={"text": ARENA, "games": 1000, "on": "draw"}).json()
    assert one["labels"] == ["後手"] and len(one["land_drop"]) == 1


@pytest.mark.parametrize("body, status, message", [
    ({"text": ARENA, "keep_min": 4, "keep_max": 3}, 400, "最少不能比最多大"),
    ({"text": "About\nName X\n\nDeck\n4 No Such Card\n20 Mountain\n"}, 400, "Scryfall 找不到：No Such Card"),
    ({"text": "Sideboard\n2 Mountain\n"}, 400, "沒有讀到主牌"),
    ({"text": ARENA, "games": 10}, 422, None),
    ({"text": ARENA, "turns": 13}, 422, None),
    ({"text": ARENA, "on": "first"}, 422, None),
])
def test_goldfish_api_rejects(client: TestClient, body, status, message):
    r = client.post("/api/goldfish", json=body)
    assert r.status_code == status
    if message:
        assert message in r.json()["detail"]


# ---------------------------------------------------------------- 分組


def test_deck_groups_roundtrip(client: TestClient, project: Path):
    assert client.get("/api/deck-groups").json() == {"groups": []}
    groups = [{"id": "g-aggro", "name": "  快攻  ", "decks": [RED]}, {"id": "g-empty", "name": "空的", "decks": []}]
    r = client.put("/api/deck-groups", json={"groups": groups})
    assert r.status_code == 200
    saved = [{"id": "g-aggro", "name": "快攻", "decks": [RED]}, {"id": "g-empty", "name": "空的", "decks": []}]
    assert r.json()["groups"] == saved
    assert client.get("/api/deck-groups").json()["groups"] == saved
    on_disk = json.loads((project / "data" / "deck-groups.json").read_text(encoding="utf-8"))
    assert on_disk == {"groups": saved}
    assert (project / "decks" / "red.txt").read_text(encoding="utf-8") == ARENA  # 分組不動牌組檔案


def test_deck_groups_one_group_per_deck_and_hide_missing(client: TestClient):
    groups = [{"id": "a", "name": "A", "decks": [RED, "decks/gone.txt", RED]},
              {"id": "b", "name": "B", "decks": [RED]}]
    saved = client.put("/api/deck-groups", json={"groups": groups}).json()["groups"]
    assert saved[0]["decks"] == [RED, "decks/gone.txt"] and saved[1]["decks"] == []
    shown = client.get("/api/deck-groups").json()["groups"]
    assert shown[0]["decks"] == [RED]  # 檔案不在了就不列出來


@pytest.mark.parametrize("groups, message", [
    ([{"id": "a", "name": "A"}, {"id": "a", "name": "B"}], "代號重複"),
    ([{"id": "a b", "name": "A"}], "代號格式不對"),
    ([{"id": "a", "name": "   "}], "名稱不能是空的"),
    ([{"id": "a", "name": "x" * 41}], "最多 40 個字"),
    ([{"id": "a", "name": "A", "decks": ["../secret.txt"]}], "不是 decks/ 裡的牌組"),
    ([{"id": "a", "name": "A", "decks": ["decks/../x.txt"]}], "不是 decks/ 裡的牌組"),
    ([{"id": "a", "name": "A", "decks": ["results/x/run.json"]}], "不是 decks/ 裡的牌組"),
    ([{"id": "a", "name": "A", "decks": "decks/red.txt"}], "牌組清單格式不對"),
    (["nope"], "格式不對"),
])
def test_deck_groups_rejects_bad_data(client: TestClient, project: Path, groups, message):
    r = client.put("/api/deck-groups", json={"groups": groups})
    assert r.status_code == 400 and message in r.json()["detail"]
    assert not (project / "data" / "deck-groups.json").exists()


def test_corrupt_groups_file_means_no_groups(client: TestClient, project: Path):
    (project / "data").mkdir(exist_ok=True)
    (project / "data" / "deck-groups.json").write_text("{壞掉", encoding="utf-8")
    assert client.get("/api/deck-groups").json() == {"groups": []}
    assert client.put("/api/deck-groups", json={"groups": [{"id": "a", "name": "A"}]}).status_code == 200


# ---------------------------------------------------------------- 編輯、刪除


def test_edit_saves_back_to_the_same_file(client: TestClient, project: Path):
    edited = ARENA.replace("4 Lightning Strike\n\nSideboard", "8 Lightning Strike\n\nSideboard").replace("\n", "\r\n")
    r = client.post("/api/decks", json={"text": edited, "path": RED})
    assert r.status_code == 200 and r.json() == {"path": RED, "name": "Test Red"}
    assert (project / "decks" / "red.txt").read_text(encoding="utf-8") == edited.replace("\r\n", "\n").strip() + "\n"
    assert sorted(p.name for p in (project / "decks").iterdir()) == ["red.txt"]  # 沒有多出另一個檔案

    (project / "decks" / "old.dck").write_text("[metadata]\nName=Old\n[Main]\n20 Mountain\n", encoding="utf-8")
    assert client.post("/api/decks", json={"text": ARENA, "path": "decks/old.dck"}).status_code == 200
    assert (project / "decks" / "old.dck").read_text(encoding="utf-8") == ARENA  # 副檔名照舊，不會變成 old.txt
    for bad in ("decks/missing.txt", "../decks/red.txt", "results/red.txt", "decks/../decks/red.txt/.."):
        assert client.post("/api/decks", json={"text": ARENA, "path": bad}).status_code == 404, bad


def test_delete_deck_moves_it_to_trash_and_out_of_its_group(client: TestClient, project: Path, monkeypatch):
    from deckanvil.viewer import server

    trashed = []

    def fake_trash(path: Path) -> None:  # 測試不真的丟進資源回收筒
        trashed.append(path.name)
        path.unlink()

    monkeypatch.setattr(server, "trash", fake_trash)
    monkeypatch.setattr(server, "recycle_problem", lambda path: None)
    (project / "decks" / "blue.txt").write_text(ARENA.replace("Test Red", "Test Blue"), encoding="utf-8")
    client.put("/api/deck-groups", json={"groups": [{"id": "a", "name": "A", "decks": [RED, "decks/blue.txt"]}]})

    assert client.post("/api/decks/delete", json={"path": "../decks/red.txt"}).status_code == 404
    r = client.post("/api/decks/delete", json={"path": RED})
    assert r.status_code == 200 and trashed == ["red.txt"] and not (project / "decks" / "red.txt").exists()
    assert client.get("/api/deck-groups").json()["groups"][0]["decks"] == ["decks/blue.txt"]
    on_disk = json.loads((project / "data" / "deck-groups.json").read_text(encoding="utf-8"))
    assert on_disk["groups"][0]["decks"] == ["decks/blue.txt"]
    assert [d["path"] for d in client.get("/api/decks").json()] == ["decks/blue.txt"]
    assert client.post("/api/decks/delete", json={"path": RED}).status_code == 404  # 已經刪掉了


def test_delete_deck_refuses_when_it_would_be_permanent(client: TestClient, project: Path, monkeypatch):
    from deckanvil.viewer import server

    monkeypatch.setattr(server, "trash", lambda path: pytest.fail("不該刪"))
    monkeypatch.setattr(server, "recycle_problem", lambda path: "這個磁碟沒有資源回收筒")
    r = client.post("/api/decks/delete", json={"path": RED})
    assert r.status_code == 409 and "請自己到檔案總管刪除" in r.json()["detail"]
    assert (project / "decks" / "red.txt").exists()
