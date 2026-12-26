"""資安測試：別的網站、別人給的結果 zip、放在旁邊的假程式，都不能動到這台電腦。

威脅和做法見 docs/security.md。全部在臨時資料夾裡跑，不連網。
"""

from __future__ import annotations

import gzip
import io
import json
import os
import re
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deckanvil import programs
from deckanvil.forge import ForgeEnv
from deckanvil.forgelog import _CMD_DECKS, find_dck
from deckanvil.report import ReportError, report_path
from deckanvil.scryfall import CardDB
from deckanvil.viewer import appwindow
from deckanvil.viewer.server import LOCAL_HOSTS, create_app
from deckanvil.viewer.textlog import split_games
from featuremark import feature

REPLAY = gzip.compress(json.dumps({"players": [], "steps": []}).encode())
EVIL = {"Origin": "https://evil.example"}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    for d in ("decks", "results", "data/cache"):
        (folder / d).mkdir(parents=True)
    (folder / "decks" / "a.txt").write_text("Deck\n60 Mountain\n", encoding="utf-8")
    return folder


@pytest.fixture
def client(root: Path) -> TestClient:
    app = create_app(root, ForgeEnv(root / "forge", root / "forge-user", java="no-such-java"),
                     CardDB(root / "data" / "cache" / "cards.json"), allowed_hosts=LOCAL_HOSTS)
    return TestClient(app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False)


def import_files(client: TestClient, files: dict[str, str | bytes]) -> dict:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    r = client.post("/api/runs/import", content=buf.getvalue(), headers={"Content-Type": "application/zip"})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def touched(monkeypatch) -> list[str]:
    """程式問過檔案系統的路徑。Windows 上光是檢查 \\\\主機\\分享 存不存在就會連過去，可能送出登入雜湊。"""
    seen: list[str] = []
    for name in ("resolve", "exists", "is_file", "stat", "read_text", "open"):
        real = getattr(Path, name)

        def spy(self, *a, _real=real, **kw):
            seen.append(str(self))
            return _real(self, *a, **kw)

        monkeypatch.setattr(Path, name, spy)
    return seen


# ================================================================ 使用者打開的惡意網站


@feature("security.web")
@pytest.mark.parametrize("headers", [
    EVIL, {"Origin": "null"}, {"Origin": "http://127.0.0.1:9999"}, {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},  # localhost 的其他連接埠也算 same-site
])
def test_other_sites_cannot_call_the_api(client: TestClient, headers: dict):
    for method, path in (("GET", "/api/decks"), ("GET", "/api/pilot/models?host=http://192.168.0.1/reboot?x="),
                         ("POST", "/api/card-images/prefetch"), ("POST", "/api/card-images/prefetch/cancel"),
                         ("DELETE", "/api/cache/images?scope=all")):
        assert client.request(method, path, headers=headers).status_code == 403, (method, path)


@feature("security.web")
def test_own_page_and_tools_can_call_the_api(client: TestClient):
    for headers in ({}, {"Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}):
        assert client.get("/api/decks", headers=headers).status_code == 200, headers


@feature("security.web")
def test_foreign_host_header_is_refused(client: TestClient):
    assert client.get("/api/decks", headers={"Host": "evil.example"}).status_code == 400


@feature("security.web")
def test_page_cannot_be_framed_and_only_runs_its_own_scripts(client: TestClient):
    r = client.get("/")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


@feature("security.web")
@pytest.mark.parametrize("path", ["/api/decks/%5C%5Cevil%5Cshare/x.txt", "/api/decks/decks/%5C%5Cevil%5Cx.txt",
                                  "/api/decks/decks/C:x.txt", "/api/tournaments/%5C%5Cevil%5Cshare"])
def test_network_paths_in_urls_never_reach_the_file_system(client: TestClient, touched: list[str], path: str):
    assert client.get(path).status_code == 404
    assert not [p for p in touched if "evil" in p or "C:x" in p]


@feature("security.web", "app.quit")
def test_other_sites_cannot_quit_or_keep_it_alive(client: TestClient):
    """結束、回報網頁開關：別的網站按不到，也不能讓沒人用的程式一直開著。"""
    left, state = [], client.app.state
    state.quit = lambda: left.append(1)
    state.presence.last = before = -1e9
    for headers in (EVIL, {"Origin": "null"}, {"Origin": "http://127.0.0.1:9999"}, {"Sec-Fetch-Site": "same-site"}):
        assert client.get("/api/app", headers=headers).status_code == 403
        assert client.post("/api/app/quit", json={}, headers=headers).status_code == 403
        assert client.post("/api/app/page", json={"id": "x", "open": True}, headers=headers).status_code == 403
    assert client.post("/api/app/quit", json={}, headers={"Host": "evil.example"}).status_code == 400  # DNS rebinding
    assert state.presence.last == before and not state.presence.pages
    # 網頁表單不用問過瀏覽器就送得出去的格式，就算沒有 Origin 也不收
    for kind in ("text/plain", "application/x-www-form-urlencoded"):
        assert client.post("/api/app/quit", content="{}", headers={"Content-Type": kind}).status_code == 422
    assert client.get("/api/app/quit").status_code == 405  # 放在 <img> 裡沒有用
    time.sleep(0.2)
    assert not left


@feature("security.web", "app.quit")
@pytest.mark.parametrize(("host", "allowed"), [("127.0.0.1", True), ("localhost", True), ("0.0.0.0", False),
                                              ("::", False), ("192.168.1.5", False)])
def test_other_computers_cannot_quit(tmp_path: Path, monkeypatch, host: str, allowed: bool):
    import uvicorn

    from deckanvil.viewer import server

    apps = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: apps.append(self.config.app))
    monkeypatch.setattr("socket.socket.connect_ex", lambda self, addr: 1)
    server.serve(tmp_path, ForgeEnv(tmp_path / "forge", tmp_path / "forge-user"), host=host, open_browser=False)
    c = TestClient(apps[0], base_url="http://127.0.0.1")
    assert c.get("/api/app").json()["can_quit"] is allowed
    if not allowed:
        assert c.post("/api/app/quit", json={}).status_code == 409


@feature("security.web")
def test_page_reports_are_bounded(client: TestClient):
    for i in range(appwindow.MAX_PAGES + 50):
        assert client.post("/api/app/page", json={"id": f"p{i}", "open": True}).status_code == 200
    assert len(client.app.state.presence.pages) == appwindow.MAX_PAGES
    assert client.post("/api/app/page", json={"id": "x" * 65, "open": True}).status_code == 422


@feature("security.programs", "app.window")
def test_browser_is_never_taken_from_the_current_folder(tmp_path: Path, monkeypatch):
    """環境變數是相對路徑、或目前資料夾有同名程式，都不能執行到它。"""
    fake = tmp_path / "Google/Chrome/Application/chrome.exe"
    fake.parent.mkdir(parents=True)
    fake.write_bytes(b"")
    (tmp_path / "msedge.exe").write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(appwindow, "WINDOWS", True)
    monkeypatch.setattr(appwindow, "_edge_is_default", lambda: False)
    for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.setenv(k, ".")
    assert appwindow.browsers() == []
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert appwindow.browsers() == [fake]


# ================================================================ 別人給的結果 zip


@feature("security.import")
@pytest.mark.parametrize("name", ["{outside}", "\\\\evil\\s\\x.dck", "C:x.dck", "../x.dck"])
def test_log_cannot_point_at_decks_elsewhere(client: TestClient, tmp_path: Path, touched: list[str], name: str):
    outside = tmp_path / "outside.dck"
    outside.write_text("[Main]\n4 Mountain\n", encoding="utf-8")
    name = name.format(outside=outside)
    import_files(client, {"forge-x/logs/a.log": f"$ java sim -d {name} b.dck\nAi(1)-A vs Ai(2)-B - 1 game of Constructed\n"
                          "Game Result: Game 1 ended in 5 ms. Ai(1)-A has won!\n"})
    touched.clear()
    assert client.get("/api/runs").status_code == 200
    assert not [p for p in touched if "outside" in p or "evil" in p or "x.dck" in p]
    assert find_dck(name, [tmp_path]) is None


@feature("security.import")
def test_tournament_cannot_point_at_decks_elsewhere(client: TestClient, tmp_path: Path, touched: list[str]):
    outside = tmp_path / "outside.dck"
    outside.write_text("[Main]\n4 Mountain\n", encoding="utf-8")
    decks = [{"name": "x", "count": 1, "snapshot": s} for s in (str(outside), "../../../outside.dck", "\\\\evil\\s\\x.dck")]
    import_files(client, {"tournament-x/games/game-000.json.gz": REPLAY,
                          "tournament-x/tournament.json": json.dumps({"kind": "tournament", "decks": decks})})
    touched.clear()
    assert client.get("/api/tournaments/tournament-x").status_code == 200
    assert not [p for p in touched if "outside" in p or "evil" in p]


@feature("security.import")
def test_analysis_cannot_name_files_elsewhere(client: TestClient, root: Path, tmp_path: Path):
    """analysis.json 的代號會拿來組檔名：能跳出去的話，按「產生 AI 報告」就會蓋掉別的 .md。"""
    victim = tmp_path / "victim.md"
    victim.write_text("secret", encoding="utf-8")
    slug = "/../../../../../victim"
    data = {"format": "deckanvil-analysis/3", "decks": [{"slug": slug, "deck": "d", "matchups": [], "key_games": [], "games": []}]}
    import_files(client, {"replay-x/games/game-000.json.gz": REPLAY, "replay-x/analysis/source/games.log": "x",
                          "replay-x/analysis/analysis.json": json.dumps(data), "replay-x/analysis/report.md": "x",
                          "replay-x/analysis/ai-report--/x": "", "replay-x/analysis/report--/x": ""})
    assert "secret" not in client.get("/api/analysis/replay-x").text
    r = client.post("/api/analysis/replay-x/ai-report", params={"deck": slug}, json={"profile": "x"})
    assert r.status_code in (400, 404)
    assert victim.read_text(encoding="utf-8") == "secret"
    with pytest.raises(ReportError):
        report_path(root, slug)


@feature("security.import")
@pytest.mark.parametrize("run", ['{"games": [{}]}', '{"games": 5}', "[]", '{"deck": {"a": 1}}', '{"pilots": []}',
                                 '{"games": [{"file": "a", "winner": 0, "turns": {}, "steps": 1}]}', "[" * 100_000])
def test_damaged_result_can_still_be_listed_and_deleted(client: TestClient, root: Path, monkeypatch, run: str):
    from deckanvil.viewer import server

    trashed: list[str] = []
    monkeypatch.setattr(server, "trash", lambda p: trashed.append(p.name))
    monkeypatch.setattr(server, "recycle_problem", lambda p: None)
    import_files(client, {"replay-bad/games/game-000.json.gz": REPLAY, "replay-bad/run.json": run,
                          "replay-ok/games/game-000.json.gz": REPLAY})
    r = client.get("/api/runs")
    assert r.status_code == 200 and {x["id"] for x in r.json()} == {"replay-bad", "replay-ok"}
    assert client.post("/api/runs/delete", json={"ids": ["replay-bad"]}).json()["deleted"] == ["replay-bad"]
    assert trashed == ["replay-bad"]


@feature("security.import")
@pytest.mark.parametrize("body", ['{"kind": "tournament", "decks": [{}]}', '{"kind": "tournament", "summary": []}',
                                  '{"kind": "tournament", "config": 3, "created": 5}', "[" * 100_000])
def test_damaged_tournament_does_not_break_the_history(client: TestClient, body: str):
    import_files(client, {"tournament-bad/games/game-000.json.gz": REPLAY, "tournament-bad/tournament.json": body,
                          "tournament-ok/games/game-000.json.gz": REPLAY,
                          "tournament-ok/tournament.json": '{"kind": "tournament", "created": "2026-12-16T00:00:00", "finished": true}'})
    r = client.get("/api/tournaments")
    assert r.status_code == 200 and "tournament-ok" in {x["id"] for x in r.json()}
    assert client.get("/api/tournaments/tournament-bad").status_code < 500


@feature("security.import")
@pytest.mark.parametrize("encoding", ["gzip", "identity"])
def test_replay_that_unpacks_to_huge_size_is_refused(client: TestClient, monkeypatch, encoding: str):
    from deckanvil import fileio

    monkeypatch.setattr(fileio, "MAX_GZIP_BYTES", 1 << 20)
    bomb = gzip.compress(b'{"players":[],"steps":[],"pad":"' + b"a" * (2 << 20) + b'"}')
    import_files(client, {"replay-x/games/game-000.json.gz": bomb, "replay-x/games/game-001.json.gz": REPLAY,
                          "replay-x/games/game-002.json.gz": b"not gzip"})
    headers = {"Accept-Encoding": encoding}
    assert client.get("/api/replay/replay-x/game-000", headers=headers).status_code == 400
    assert client.get("/api/replay/replay-x/game-001", headers=headers).json()["steps"] == []
    assert client.get("/api/replay/replay-x/game-002", headers=headers).status_code == 400


@feature("security.import")
def test_crafted_log_lines_do_not_hang():
    start = time.perf_counter()
    for k in (500, 4000, 20_000):
        assert split_games("Ai(1)-a" + " vs Ai(2)-b" * k + " - x" * k) == []
        split_games("Ai(1)-a vs Ai(2)-b - 1 game of X\n" + "Combat: " + "x (1" * k)
        _CMD_DECKS.search(("sim " * k + " -d " * k)[:8000])
    assert time.perf_counter() - start < 5


def test_header_names_are_still_read():
    """換掉會卡住的正規表示式之後，名稱裡有「 vs 」「 - 」的牌組讀法要跟以前一樣。"""
    for a, b in (("Red", "Blue"), ("A vs B", "C"), ("Mono - Red", "Blue vs X")):
        [g] = split_games(f"Ai(1)-{a} vs Ai(2)-{b} - 3 games of Constructed\nGame Result: Game 1 ended in 5 ms. Ai(1)-{a} has won!\n")
        assert g.players == [f"Ai(1)-{a}", f"Ai(2)-{b}"] and g.winner == 0


# ================================================================ 匯出給別人


@feature("security.export")
def test_export_hides_user_names_in_paths(client: TestClient, root: Path):
    d = root / "results" / "replay-x"
    (d / "games").mkdir(parents=True)
    (d / "games" / "game-000.json.gz").write_bytes(REPLAY)
    paths = ["C:\\Users\\real name\\DeckAnvil\\decks\\a.txt", "/Users/realname/DeckAnvil/decks/b.txt"]
    (d / "run.json").write_text(json.dumps({"deck": "A", "deck_files": paths}), encoding="utf-8")
    (d / "recorder.log").write_text("$ java -cp C:\\Users\\realname\\x.jar;/home/realname/y\n", encoding="utf-8")
    os.utime(d / "run.json", (1_760_000_000, 1_760_000_000))
    r = client.post("/api/runs/export", json={"ids": ["replay-x"]})
    z = zipfile.ZipFile(io.BytesIO(r.content))
    for n in z.namelist():
        assert b"realname" not in z.read(n) and b"real name" not in z.read(n), n
    names = [p.replace("\\", "/").rsplit("/", 1)[-1] for p in json.loads(z.read("replay-x/run.json"))["deck_files"]]
    assert names == ["a.txt", "b.txt"]  # 檔名留著：匯入的人有同名牌表時還對得上
    assert z.getinfo("replay-x/run.json").date_time[0] == 2025  # 時間留著：分析快取靠它判斷新舊
    assert "realname" in (d / "recorder.log").read_text(encoding="utf-8")  # 自己的檔案不動


# ================================================================ 放在旁邊的假程式（Windows）


@feature("security.programs")
def test_windows_never_runs_programs_next_to_the_exe(tmp_path: Path, monkeypatch):
    downloads, data, jdk = tmp_path / "Downloads", tmp_path / "data", tmp_path / "jdk"
    for d in (downloads, data, jdk):
        d.mkdir()
        (d / "java.exe").write_bytes(b"x")
    monkeypatch.setattr(programs, "WINDOWS", True)
    monkeypatch.setattr(programs.sys, "executable", str(downloads / "DeckAnvil.exe"))
    monkeypatch.chdir(data)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", str(downloads), str(data), str(jdk)]))
    assert programs.which("java") == str(jdk / "java.exe")
    assert programs.command(["java", "-version"]) == [str(jdk / "java.exe"), "-version"]
    assert programs.command([str(downloads / "java.exe")]) == [str(downloads / "java.exe")]  # 使用者自己指定的
    (jdk / "java.exe").unlink()
    with pytest.raises(FileNotFoundError):  # 找不到就不跑，不能把「java」交給 Windows 自己找
        programs.command(["java", "-version"])


@feature("security.programs")
def test_every_program_launch_uses_the_safe_lookup():
    """直接把「java」這種名稱交給 subprocess 或 shutil.which 的寫法，Windows 會先找旁邊的檔案。"""
    src = Path(programs.__file__).parent
    bad = []
    for f in src.rglob("*.py"):
        if f.name == "programs.py":
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            launches = re.search(r"(subprocess\.(run|Popen|call|check_output)|_POPEN)\((?!command\(|\[ant,|\s*$)", line)
            if launches or "shutil.which(" in line or "os.system(" in line:
                bad.append(f"{f.relative_to(src)}:{n}")
    assert not bad
