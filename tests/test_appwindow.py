"""像一般程式一樣使用：獨立視窗、從網頁結束、視窗關掉後自動結束（viewer/appwindow.py）。不開真的瀏覽器。"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from deckanvil import selfupdate
from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB
from deckanvil.viewer import appwindow, server
from deckanvil.viewer.server import create_app
from featuremark import feature

URL = "http://127.0.0.1:8765/"


@pytest.fixture
def opened(monkeypatch) -> dict[str, list]:
    out = {"window": [], "tab": []}
    monkeypatch.setattr(appwindow.sys, "platform", "linux")  # macOS 的開法另外測
    monkeypatch.setattr(appwindow.subprocess, "Popen", lambda cmd, **kw: out["window"].append(cmd))
    monkeypatch.setattr(appwindow.webbrowser, "open", lambda url: out["tab"].append(url))
    return out


@feature("app.window")
def test_opens_a_window_or_falls_back_to_a_tab(opened, monkeypatch, tmp_path: Path):
    monkeypatch.setattr(appwindow, "browsers", lambda: [tmp_path / "a", tmp_path / "b"])
    appwindow.open_window(URL)
    assert opened == {"window": [[str(tmp_path / "a"), f"--app={URL}"]], "tab": []}

    def broken(cmd, **kw):
        raise OSError("壞掉的安裝")

    monkeypatch.setattr(appwindow.subprocess, "Popen", broken)
    appwindow.open_window(URL)
    assert opened["tab"] == [URL]
    monkeypatch.setattr(appwindow, "browsers", lambda: [])
    appwindow.open_window(URL)
    assert opened["tab"] == [URL, URL]


@feature("app.window")
@pytest.mark.parametrize(("prog", "first"), [("ChromeHTML", "chrome.exe"), ("MSEdgeHTM", "msedge.exe"),
                                             ("FirefoxURL-308046B0AF4A39CB", "chrome.exe"), (None, "chrome.exe")])
def test_windows_prefers_chrome_unless_edge_is_the_default(monkeypatch, tmp_path: Path, prog, first):
    class Key:
        __enter__ = __exit__ = lambda self, *a: None

    def value(key, name):
        if prog is None:
            raise OSError("沒有設定")
        return prog, 1

    monkeypatch.setitem(sys.modules, "winreg", SimpleNamespace(HKEY_CURRENT_USER=0, OpenKey=lambda *a: Key(), QueryValueEx=value))
    for p in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        (tmp_path / p).parent.mkdir(parents=True)
        (tmp_path / p).write_bytes(b"")
    monkeypatch.setattr(appwindow, "WINDOWS", True)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    found = appwindow.browsers()
    assert len(found) == 2 and found[0].name == first
    (tmp_path / "Google/Chrome/Application/chrome.exe").unlink()
    assert [p.name for p in appwindow.browsers()] == ["msedge.exe"]  # 沒有 Chrome 就用 Edge


@feature("app.window")
def test_mac_opens_the_browser_like_the_dock_does(opened, monkeypatch):
    """直接執行 Chrome 的話，macOS 不讓它讀自己的設定檔，一啟動就當掉。"""
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    ran = []
    monkeypatch.setattr(appwindow.sys, "platform", "darwin")
    monkeypatch.setattr(appwindow, "browsers", lambda: [chrome])
    monkeypatch.setattr(appwindow.subprocess, "run", lambda cmd, **kw: ran.append(cmd))
    appwindow.open_window(URL)
    assert ran == [["/usr/bin/open", "-n", "-a", str(Path("/Applications/Google Chrome.app")), "--args", f"--app={URL}"]]
    assert not opened["window"] and not opened["tab"]

    def broken(cmd, **kw):
        raise appwindow.subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(appwindow.subprocess, "run", broken)
    appwindow.open_window(URL)
    assert opened["tab"] == [URL]


def serve_answer(body: bytes):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


@feature("app.window")
def test_second_start_opens_the_running_one(opened, monkeypatch, tmp_path: Path):
    monkeypatch.setattr(appwindow, "browsers", lambda: [tmp_path / "chrome"])
    env = ForgeEnv(tmp_path / "forge", tmp_path / "forge-user")
    for body, ours in ((b'{"app": "DeckAnvil"}', True), (b"<html>other</html>", False), (b"[1]", False)):
        httpd = serve_answer(body)
        port = httpd.server_address[1]
        try:
            if ours:
                server.serve(tmp_path, env, port=port, window=True)
                assert opened["window"] == [[str(tmp_path / "chrome"), f"--app=http://127.0.0.1:{port}/"]]
            else:  # 別的程式佔著：照樣說清楚，不要把它的網頁當成自己的打開
                with pytest.raises(ValueError, match="已經有程式在用"):
                    server.serve(tmp_path, env, port=port, window=True)
        finally:
            httpd.shutdown()
            httpd.server_close()
    assert len(opened["window"]) == 1


@feature("app.window")
def test_start_while_the_old_one_is_ending(opened, monkeypatch, tmp_path: Path):
    """按了結束馬上又打開：等舊的關完再開新的，不要連到快要不見的那一個。"""
    import uvicorn

    httpd = serve_answer(b'{"app": "DeckAnvil", "quitting": true}')
    port, ran = httpd.server_address[1], []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: ran.append(1))

    def end():
        time.sleep(1)
        httpd.shutdown()
        httpd.server_close()

    threading.Thread(target=end, daemon=True).start()
    server.serve(tmp_path, ForgeEnv(tmp_path / "forge", tmp_path / "forge-user"), port=port, window=True)
    assert ran == [1] and not opened["window"] and not opened["tab"]


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@feature("app.autoquit")
def test_only_closed_pages_count_as_gone():
    clock = Clock()
    p = appwindow.Presence(clock)
    clock.now += appwindow.CLOSED_GRACE + 1
    assert not p.gone()  # 瀏覽器還在開
    p.set("a", True)
    p.set("b", True)
    clock.now += 100_000  # 最小化、電腦睡著，很久沒有消息：網頁還開著
    assert not p.gone()
    p.set("a", False)
    clock.now += 100_000
    assert not p.gone()
    p.set("b", False)
    assert not p.gone()
    clock.now += appwindow.CLOSED_GRACE - 1
    assert not p.gone()
    p.set("b2", True)  # 重新整理：馬上又開了
    clock.now += 1000
    assert not p.gone()
    p.set("b2", False)
    clock.now += appwindow.CLOSED_GRACE
    assert p.gone() and not p.gone(appwindow.HUMAN_GRACE)


@feature("app.autoquit")
def test_never_opened_still_ends():
    clock = Clock()
    p = appwindow.Presence(clock)
    clock.now += appwindow.START_GRACE
    assert p.gone()


@feature("app.autoquit")
def test_waits_for_work_and_for_the_player(monkeypatch):
    clock = Clock()
    p = appwindow.Presence(clock)
    p.set("a", True)
    p.set("a", False)
    working, playing, left = [True] * 50, [True], []
    ticks = []

    def sleep(_s):
        clock.now += 10
        ticks.append(clock.now)

    monkeypatch.setattr(appwindow.time, "sleep", sleep)
    appwindow.quit_when_unused(p, lambda: bool(working and working.pop()), lambda: bool(playing), lambda: left.append(1))
    # 50 次都在忙（不結束），之後照「自己打到一半」等滿十分鐘
    assert left == [1] and len(ticks) == 50 + appwindow.HUMAN_GRACE // 10


@feature("app.quit")
def test_quit_stops_running_games_first(tmp_path: Path, monkeypatch):
    (tmp_path / "decks").mkdir()
    (tmp_path / "decks" / "a.txt").write_text("60 Mountain\n", encoding="utf-8")
    order, started = [], threading.Event()

    def record_games(*a, cancel, **kw):
        started.set()
        assert cancel.wait(10)
        time.sleep(0.3)  # Forge 關掉要一點時間
        order.append("forge")
        raise RuntimeError("中止")

    monkeypatch.setattr(server.recorder, "record_games", record_games)
    app = create_app(tmp_path, ForgeEnv(tmp_path / "forge", tmp_path / "forge-user"), CardDB(tmp_path / "cards.json"))
    done = threading.Event()
    app.state.quit = lambda: (order.append("server"), done.set())
    client = TestClient(app)
    assert client.get("/api/app").json()["busy"] is None and not app.state.working()
    r = client.post("/api/battles", json={"mine": "decks/a.txt", "opponent": "decks/a.txt", "games": 1})
    assert r.status_code == 200, r.text
    assert started.wait(10) and app.state.working() and not app.state.playing()
    assert "對打" in client.get("/api/app").json()["busy"]
    for _ in range(3):  # 連按好幾下只算一次
        assert client.post("/api/app/quit", json={}).status_code == 200
    assert done.wait(10)
    time.sleep(0.2)
    assert order == ["forge", "server"]


@feature("settings.update.app")
@pytest.mark.parametrize(("hidden", "flag"), [(True, "CREATE_NO_WINDOW"), (False, "CREATE_NEW_CONSOLE")])
def test_restart_after_update_keeps_the_console_hidden(monkeypatch, hidden: bool, flag: str):
    seen = {}
    monkeypatch.setattr(subprocess, flag, 0x1234, raising=False)
    monkeypatch.setattr(selfupdate.subprocess, "Popen", lambda cmd, **kw: seen.update(kw, cmd=cmd))
    selfupdate.relaunch(["viewer", "--app"], hidden=hidden)
    assert seen["creationflags"] == 0x1234 and seen["cmd"][1:] == ["viewer", "--app"]
