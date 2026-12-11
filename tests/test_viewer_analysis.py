import json
from pathlib import Path

from fastapi.testclient import TestClient

from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB
from deckanvil.viewer.server import create_app

from test_analyze import A, B, make_log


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


def test_home_page_has_analysis_view(tmp_path):
    # 分析併進結果頁：點進結果後用「回放｜分析」切換，沒有獨立的分析分頁和下拉選單
    client, _ = make_client(tmp_path)
    html = client.get("/").text
    assert 'data-view="analysis"' in html and 'id="ana-body"' in html and "/static/analysis.js" in html
    assert 'data-tab="analysis"' not in html and 'id="ana-run"' not in html
    assert client.get("/static/analysis.js").status_code == 200


def test_analysis_api_has_both_perspectives(tmp_path):
    # 雙方各一份：B 的局也對應得到回放 id，每份都有自己的 slug 和 AI 報告欄位
    client, _ = make_client(tmp_path)
    data = client.get("/api/analysis/forge-test").json()
    assert [d["deck"] for d in data["decks"]] == [A, B]
    a, b = data["decks"]
    assert (b["slug"], b["seats"], b["ai_report"]) == ("blue-wall-test", [2], None)
    assert [g["replay"] for g in b["games"]] == [g["replay"] for g in a["games"]]
    assert [g["winner"] for g in b["games"]] == [1, 2]  # B 的視角：第 1 局 B 贏
    assert [g["opponent"] for g in b["games"]] == [A, A]
    assert all(k["replay"] for k in b["key_games"])


def test_static_scripts_do_not_redeclare_globals():
    # 頁面上的腳本共用全域：後載入的同名 function 會默默蓋掉前面的
    # （analysis.js 曾經多了一個 pickDeck，對打頁的選牌視窗就點不動了）
    import re

    static = Path(__file__).parents[1] / "src" / "deckanvil" / "viewer" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    seen: dict[str, str] = {}
    for name in re.findall(r'<script src="/static/([\w.-]+\.js)"', html):
        text = (static / name).read_text(encoding="utf-8")
        for m in re.finditer(r"^(?:async\s+)?function\s+(\w+)|^(?:const|let|var|class)\s+(\w+)", text, re.M):
            ident = m.group(1) or m.group(2)
            assert ident not in seen, f"{ident} 在 {seen[ident]} 和 {name} 都有宣告"
            seen[ident] = name
    assert "pickDeck" in seen and "showAnalysis" in seen
