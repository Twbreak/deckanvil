"""AI 分析報告（deckanvil.report）與對打完自動分析。"""

import json
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from deckanvil import report
from deckanvil.analyze import cached_analysis
from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB
from deckanvil.viewer.server import create_app

from test_analyze import A, B, make_log
from test_replaylog import make_replay_run

OLLAMA = {"id": "loc", "name": "本機", "backend": "ollama", "model": "qwen3:8b", "effort": "medium",
          "num_ctx": 16384, "timeout": 300, "ollama_host": "http://127.0.0.1:11434"}


def analyzed(tmp_path: Path) -> Path:
    run = make_replay_run(tmp_path)
    cached_analysis(run)
    return run


def test_build_input_has_stats_decks_cards_and_key_games(tmp_path):
    run = analyzed(tmp_path)
    cards = tmp_path / "cards.json"
    cards.write_text(json.dumps({"never cast": {"name": "Never Cast", "mana_cost": "{9}", "type_line": "Sorcery",
                                               "oracle_text": "Do nothing."}}), encoding="utf-8")
    text, notes = report.build_input(run, 300_000, cards)
    assert text.startswith("# 統計報告") and "## " + A in text  # report.md 全文
    assert f"### {A}" in text and "Never Cast ｜ {9} ｜ Sorcery ｜ Do nothing." in text
    assert "# 關鍵局的精簡紀錄" in text and notes == []

    # 長度不夠時截斷或略過關鍵局，並說明
    head_len = len(text.split("# 關鍵局的精簡紀錄")[0])
    short, notes = report.build_input(run, head_len + 2500, cards)
    assert len(short) <= head_len + 2500 + 200 and notes


def test_settings_store_only_custom_prompt(tmp_path):
    assert report.load_settings(tmp_path) == {"profile": None, "prompt": None}
    assert report.save_settings(tmp_path, "loc", report.DEFAULT_PROMPT)["prompt"] is None  # 跟預設一樣不存
    report.save_settings(tmp_path, "loc", "  只看換牌  ")
    assert report.load_settings(tmp_path) == {"profile": "loc", "prompt": "只看換牌"}
    report.settings_path(tmp_path).write_text("壞掉", encoding="utf-8")
    assert report.load_settings(tmp_path)["prompt"] is None


def test_generate_writes_report_with_default_prompt(tmp_path, monkeypatch):
    run = analyzed(tmp_path)
    seen = {}

    def fake(profile, system, user, on_progress):
        seen.update(system=system, user=user)
        on_progress("# 結論", "撰寫中…")
        return {"text": "# 結論\n\n換牌", "usage": {}, "cost": 0.0}

    monkeypatch.setattr(report, "_run_ollama", fake)
    out = report.generate(run, OLLAMA, "   ")
    assert seen["system"] == report.DEFAULT_PROMPT and "# 統計報告" in seen["user"]
    saved = report.read_report(run)
    assert saved["text"].startswith("# 結論") and "本機（qwen3:8b）" in saved["meta"]
    assert out["path"].endswith("ai-report.md")

    monkeypatch.setattr(report, "_run_ollama", lambda *a: {"text": "  ", "usage": {}, "cost": 0.0})
    try:
        report.generate(run, OLLAMA, "自訂")
        raise AssertionError("空白回答要報錯")
    except report.ReportError as e:
        assert "沒有寫出任何內容" in str(e)


def test_ollama_context_is_at_least_16k():
    assert report.num_ctx({**OLLAMA, "num_ctx": 4096}) == 16384
    assert report.budget_for({**OLLAMA, "num_ctx": 32768}) > report.budget_for(OLLAMA)


def make_client(tmp_path: Path) -> TestClient:
    make_log(tmp_path / "results")
    env = ForgeEnv(tmp_path / "forge", tmp_path / "results" / "forge-user")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "pilot-settings.json").write_text(json.dumps({"profiles": [
        OLLAMA, {"id": "sk", "name": "skill", "backend": "skill"}]}), encoding="utf-8")
    return TestClient(create_app(tmp_path, env, CardDB(tmp_path / "cards.json")))


def test_ai_report_api(tmp_path, monkeypatch):
    client = make_client(tmp_path)
    st = client.get("/api/report/settings").json()
    assert st["default_prompt"] == report.DEFAULT_PROMPT and st["prompt"] is None
    assert [p["id"] for p in st["profiles"]] == ["loc"]  # 舊的 Claude Code（skill）設定讀取時會被略過

    # 還沒有基本數據分析就不能產生
    assert client.post("/api/analysis/forge-test/ai-report", json={"profile": "loc"}).status_code == 400
    data = client.get("/api/analysis/forge-test").json()
    assert [d["ai_report"] for d in data["decks"]] == [None, None]
    assert client.get("/api/analysis/forge-test/ai-report").json() == {"status": "none"}
    # 被略過的舊 skill 設定、不存在的設定都不能用
    assert client.post("/api/analysis/forge-test/ai-report", json={"profile": "sk"}).status_code == 400
    assert client.post("/api/analysis/forge-test/ai-report", json={"profile": "nope"}).status_code == 400

    monkeypatch.setattr(report, "_run_ollama", lambda *a: {"text": "# AI 結論", "usage": {}, "cost": 0.0})
    r = client.post("/api/analysis/forge-test/ai-report", json={"profile": "loc", "prompt": "自訂 prompt"})
    assert r.status_code == 200, r.text
    for _ in range(100):
        job = client.get("/api/analysis/forge-test/ai-report").json()
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "done" and job["text"] == "# AI 結論", job
    assert client.get("/api/report/settings").json()["prompt"] == "自訂 prompt"  # 記住這次的選擇
    first, second = client.get("/api/analysis/forge-test").json()["decks"]
    assert first["ai_report"]["text"].startswith("# AI 結論") and second["ai_report"] is None  # 沒給 deck＝第一副牌
    assert (tmp_path / "results" / "forge-test" / "analysis" / "ai-report--5-red-test.md").exists()
    # 分析裡沒有的牌組不能用（slug 會拿來組檔名）
    bad = client.post("/api/analysis/forge-test/ai-report?deck=..%2Fx", json={"profile": "loc"})
    assert bad.status_code == 404
    assert client.get("/api/analysis/forge-test/ai-report?deck=nope").status_code == 404


def test_battle_runs_analysis_when_done(tmp_path, monkeypatch):
    from deckanvil.viewer import recorder

    client = make_client(tmp_path)
    deck = "Deck\n60 Mountain\n"
    (tmp_path / "decks").mkdir()
    (tmp_path / "decks" / "red.txt").write_text(deck, encoding="utf-8")

    def fake_record(env, mine, opp, *, out_dir, **kw):
        run = make_replay_run(tmp_path / "rec")
        run.rename(out_dir)
        return SimpleNamespace(out_dir=out_dir, games=[1, 2], warning=None)

    monkeypatch.setattr(recorder, "record_games", fake_record)
    job = client.post("/api/battles", json={"mine": "decks/red.txt", "opponent": "decks/red.txt", "games": 2}).json()
    for _ in range(200):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "done" and job["analysis"] == "ready", job
    assert (tmp_path / "results" / job["run_id"] / "analysis" / "report.md").exists()


def test_ai_report_starts_only_once_per_run(tmp_path, monkeypatch):
    # 同時按好幾次、或用「forge-test.」「FORGE-TEST」這種 Windows 會開到同一個資料夾的網址，都只能跑一份（Claude 會計費）
    import threading
    from concurrent.futures import ThreadPoolExecutor

    client = make_client(tmp_path)
    client.get("/api/analysis/forge-test")  # 先算基本數據分析
    release, calls = threading.Event(), []

    def slow(*a):
        calls.append(1)
        release.wait(5)
        return {"text": "# AI 結論", "usage": {}, "cost": 0.0}

    monkeypatch.setattr(report, "_run_ollama", slow)
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: client.post("/api/analysis/forge-test/ai-report",
                                                    json={"profile": "loc"}).status_code, range(8)))
    assert sorted(codes) == [200] + [409] * 7
    for alias in ("forge-test.", "FORGE-TEST"):
        assert client.post(f"/api/analysis/{alias}/ai-report", json={"profile": "loc"}).status_code == 404
    # 產生中不能刪
    r = client.post("/api/runs/delete", json={"ids": ["forge-test"]}).json()
    assert r["deleted"] == [] and "AI" in r["skipped"][0]["reason"]
    release.set()
    for _ in range(100):
        if client.get("/api/analysis/forge-test/ai-report").json()["status"] != "running":
            break
        time.sleep(0.05)
    assert len(calls) == 1


def test_build_input_keeps_losses_first_when_budget_is_tight(tmp_path):
    # 長度只夠放幾局時，要放排在前面的輸局，不是把長度都留給最後一局勝局
    an = tmp_path / "run" / "analysis"
    (an / "key-games").mkdir(parents=True)
    (an / "report.md").write_text("# 統計\n", encoding="utf-8")
    (an / "analysis.json").write_text(json.dumps({"decks": []}), encoding="utf-8")
    for i in range(10):
        (an / "key-games" / f"loss-{i:02d}.txt").write_text(f"輸局 {i}\n" + "x" * 5000, encoding="utf-8")
    (an / "key-games" / "win-fastest.txt").write_text("勝局\n" + "y" * 5000, encoding="utf-8")
    head, _ = report.build_input(tmp_path / "run", 10_000_000)
    head_len = len(head.split("## loss-00")[0])

    text, notes = report.build_input(tmp_path / "run", head_len + 3 * 2100 + 200)
    assert "## loss-00" in text and "## loss-01" in text and "## loss-02" in text
    assert "## win-fastest" not in text and "## loss-03" not in text
    assert sum("略過關鍵局" in n for n in notes) == 8
    assert sum("太長" in n for n in notes) == 3


class _FakeResp:
    """urlopen 的假回應：一行一行吐 Ollama 的串流；fail 是讀到一半要丟的例外。"""

    def __init__(self, lines, fail=None):
        self.lines, self.fail = lines, fail

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        yield from (json.dumps(x).encode() + b"\n" for x in self.lines)
        if self.fail:
            raise self.fail

    def close(self):
        pass


def test_ollama_truncated_report_is_marked_and_timeout_is_readable(tmp_path, monkeypatch):
    import urllib.request

    run = analyzed(tmp_path)
    monkeypatch.setattr(report, "_ollama_think", lambda profile: None)
    stream = [{"message": {"content": "# 結論\n\n寫到一半"}},
              {"done": True, "done_reason": "length", "prompt_eval_count": 10, "eval_count": 8192}]
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: _FakeResp(stream))
    out = report.generate(run, OLLAMA)
    assert out["truncated"] and report.TRUNCATED_NOTE in out["text"]
    saved = report.read_report(run)
    assert report.TRUNCATED_NOTE in saved["text"] and "輸出被截斷" in saved["meta"]  # 存起來的也看得出來

    # 連上之後讀資料逾時（TimeoutError，不是 URLError）：要轉成看得懂的 ReportError
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=0: _FakeResp([{"message": {"content": "#"}}], fail=TimeoutError("timed out")))
    try:
        report.generate(run, OLLAMA)
        raise AssertionError("逾時要報錯")
    except report.ReportError as e:
        assert "沒有回應" in str(e)


def test_report_input_has_no_local_absolute_path(tmp_path):
    # report.md 以前記著本機絕對路徑（含 Windows 使用者名稱），會被送給 Claude
    run = analyzed(tmp_path)
    md = run / "analysis" / "report.md"
    assert str(run.resolve()) not in md.read_text(encoding="utf-8")
    md.write_text(f"- 來源：`{run.resolve()}`\n", encoding="utf-8")  # 舊版產生的
    text, _ = report.build_input(run, 300_000)
    assert str(run.resolve()) not in text and f"`{run.name}`" in text
    assert json.loads((run / "analysis" / "analysis.json").read_text(encoding="utf-8"))["source"] == run.name


def test_concurrent_analysis_of_same_run(tmp_path):
    # 對打結束的自動分析和打開分析頁同時發生：以前兩邊一起刪、寫 key-games/ 會丟 FileNotFoundError
    from concurrent.futures import ThreadPoolExecutor

    run = make_replay_run(tmp_path)
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda _: cached_analysis(run, refresh=True)["decks"][0]["deck"], range(6)))
    assert len(set(results)) == 1


def test_each_deck_has_its_own_ai_report(tmp_path, monkeypatch):
    """B 的視角：只送 B 的統計和關鍵局，寫到 B 自己的檔案；舊版的 ai-report.md 當成第一副牌的報告。"""
    client = make_client(tmp_path)
    client.get("/api/analysis/forge-test")
    run = tmp_path / "results" / "forge-test"
    seen = []

    def fake(profile, system, user, on_progress):
        seen.append(user)
        return {"text": f"# 報告 {len(seen)}", "usage": {}, "cost": 0.0}

    monkeypatch.setattr(report, "_run_ollama", fake)
    text, _ = report.build_input(run, 300_000, deck="blue-wall-test")
    assert f"\n## {B}\n" in text and f"\n## {A}\n" not in text  # 只有 B 那一節統計
    assert f"### {B}" in text and f"### {A}" in text  # 牌表：自己和對手
    assert "## blue-wall-test--" in text and "## 5-red-test--" not in text  # 只有 B 的關鍵局

    # 舊版的報告：第一副牌讀得到，B 讀不到
    (run / "analysis" / "ai-report.md").write_text("<!-- 舊 -->\n\n# 舊報告\n", encoding="utf-8")
    decks = client.get("/api/analysis/forge-test").json()["decks"]
    assert decks[0]["ai_report"]["text"].startswith("# 舊報告") and decks[1]["ai_report"] is None
    assert client.get("/api/analysis/forge-test/ai-report?deck=blue-wall-test").json() == {"status": "none"}

    def wait(deck):
        for _ in range(100):
            job = client.get(f"/api/analysis/forge-test/ai-report?deck={deck}").json()
            if job["status"] != "running":
                return job
            time.sleep(0.05)

    assert client.post("/api/analysis/forge-test/ai-report?deck=blue-wall-test", json={"profile": "loc"}).status_code == 200
    assert wait("blue-wall-test")["status"] == "done"
    assert f"\n## {A}\n" not in seen[0]
    decks = client.get("/api/analysis/forge-test").json()["decks"]
    assert decks[1]["ai_report"]["text"].strip() == "# 報告 1" and decks[0]["ai_report"]["text"].startswith("# 舊報告")

    # 第一副牌重新產生：寫到自己的檔案，舊版的檔案刪掉
    assert client.post("/api/analysis/forge-test/ai-report?deck=5-red-test", json={"profile": "loc"}).status_code == 200
    assert wait("5-red-test")["status"] == "done"
    assert not (run / "analysis" / "ai-report.md").exists()
    assert client.get("/api/analysis/forge-test").json()["decks"][0]["ai_report"]["text"].strip() == "# 報告 2"


def test_two_perspectives_can_generate_at_the_same_time(tmp_path, monkeypatch):
    import threading

    client = make_client(tmp_path)
    client.get("/api/analysis/forge-test")
    release = threading.Event()

    def slow(*a):
        release.wait(5)
        return {"text": "# AI", "usage": {}, "cost": 0.0}

    monkeypatch.setattr(report, "_run_ollama", slow)
    post = lambda deck: client.post(f"/api/analysis/forge-test/ai-report?deck={deck}", json={"profile": "loc"}).status_code
    assert post("5-red-test") == 200 and post("blue-wall-test") == 200
    assert post("blue-wall-test") == 409  # 同一個視角不能重複送出
    release.set()
    for _ in range(100):
        states = [client.get(f"/api/analysis/forge-test/ai-report?deck={d}").json()["status"]
                  for d in ("5-red-test", "blue-wall-test")]
        if "running" not in states:
            break
        time.sleep(0.05)
    assert states == ["done", "done"]
