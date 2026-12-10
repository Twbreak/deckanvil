import json
from pathlib import Path

from fastapi.testclient import TestClient

from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB
from deckanvil.viewer.server import create_app

from test_analyze import A, make_log


def make_client(tmp_path: Path) -> tuple[TestClient, Path]:
    make_log(tmp_path / "results")  # results/forge-test/logs、results/forge-user/decks
    env = ForgeEnv(tmp_path / "forge", tmp_path / "results" / "forge-user")
    app = create_app(tmp_path, env, CardDB(tmp_path / "cards.json"))
    return TestClient(app), tmp_path / "results" / "forge-test"


def test_analysis_api_builds_and_caches(tmp_path):
    client, run = make_client(tmp_path)
    r = client.get("/api/analysis/forge-test")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["run"] == "forge-test" and data["claude_report"] is None
    deck = data["decks"][0]
    assert deck["deck"] == A and deck["never_used"] == ["Never Cast"]
    # 每局和關鍵局都對應到回放頁的局 id（從 0 起算）
    assert [g["replay"] for g in deck["games"]] == ["deckanvil_a__vs__deckanvil_b__000.0", "deckanvil_a__vs__deckanvil_b__000.1"]
    assert all(k["replay"].startswith("deckanvil_a__vs__deckanvil_b__000.") for k in deck["key_games"])
    assert {"tags", "winner", "rounds"} <= set(deck["games"][0])
    out = run / "analysis" / "analysis.json"
    assert out.exists() and (run / "analysis" / "report.md").exists()

    # 第二次直接讀快取（把快取改掉看看有沒有被讀到）
    cached = json.loads(out.read_text(encoding="utf-8"))
    cached["decks"][0]["deck"] = "from cache"
    out.write_text(json.dumps(cached), encoding="utf-8")
    assert client.get("/api/analysis/forge-test").json()["decks"][0]["deck"] == "from cache"
    # refresh=true 會重算
    assert client.get("/api/analysis/forge-test?refresh=true").json()["decks"][0]["deck"] == A


def test_analysis_api_shows_claude_report(tmp_path):
    client, run = make_client(tmp_path)
    (run / "analysis").mkdir(parents=True)
    (run / "analysis" / "claude-report.md").write_text("# 報告\n\n- 換牌", encoding="utf-8")
    assert client.get("/api/analysis/forge-test").json()["claude_report"].startswith("# 報告")


def test_analysis_api_errors(tmp_path):
    client, _ = make_client(tmp_path)
    assert client.get("/api/analysis/nope").status_code == 404
    assert client.get("/api/analysis/..").status_code == 404
    replay = tmp_path / "results" / "replay-x" / "games"  # 回放資料夾裡一局都沒有
    replay.mkdir(parents=True)
    r = client.get("/api/analysis/replay-x")
    assert r.status_code == 400 and "沒有可以分析" in r.json()["detail"]


def test_home_page_has_analysis_tab(tmp_path):
    client, _ = make_client(tmp_path)
    html = client.get("/").text
    assert 'data-tab="analysis"' in html and "/static/analysis.js" in html
    assert client.get("/static/analysis.js").status_code == 200
