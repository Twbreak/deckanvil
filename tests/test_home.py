"""資料放哪個資料夾（home.py）：專案資料夾、~/DeckAnvil、自己指定。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from deckanvil import cli, home
from deckanvil.forgecheck import SMOKE_DECKS
from deckanvil.viewer import recorder
from featuremark import feature

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = Path(home.__file__).resolve().parent


@pytest.fixture
def elsewhere(tmp_path: Path, monkeypatch) -> Path:
    """不是專案的資料夾（使用者隨便在哪裡開終端機）。"""
    folder = tmp_path / "desktop"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


@pytest.fixture
def ran(monkeypatch) -> list:
    """記下 viewer 啟動時的資料夾，不真的開網頁。"""
    seen: list[Path] = []
    monkeypatch.setattr("deckanvil.viewer.server.serve", lambda root, env, **kw: seen.append(root.resolve()))
    return seen


@feature("cli.home")
def test_outside_a_project_uses_the_default_home(elsewhere: Path, ran, capsys):
    assert cli.main(["viewer"]) == 0
    assert ran == [home.DEFAULT_HOME.resolve()]
    assert str(home.DEFAULT_HOME) in capsys.readouterr().err
    assert sorted(p.name for p in (home.DEFAULT_HOME / "decks").iterdir()) == \
        ["example-azorius-control.txt", "example-mono-red.txt"]
    assert list(elsewhere.iterdir()) == []  # 執行指令的地方不留東西


@feature("cli.home")
def test_deleted_examples_do_not_come_back(elsewhere: Path, ran, monkeypatch):
    cli.main(["viewer"])
    for f in (home.DEFAULT_HOME / "decks").iterdir():
        f.unlink()
    monkeypatch.chdir(elsewhere)
    cli.main(["viewer"])
    assert list((home.DEFAULT_HOME / "decks").iterdir()) == []


@feature("cli.home")
@pytest.mark.parametrize("marker", home.MARKERS)
def test_inside_a_project_nothing_changes(elsewhere: Path, ran, capsys, marker: str):
    (elsewhere / marker).mkdir(parents=True)
    assert cli.main(["viewer"]) == 0
    assert ran == [elsewhere.resolve()] and capsys.readouterr().err == ""
    assert not home.DEFAULT_HOME.exists()


@feature("cli.home")
def test_home_option_wins_over_environment(elsewhere: Path, tmp_path: Path, ran, monkeypatch):
    monkeypatch.setenv(home.ENV_VAR, str(tmp_path / "from-env"))
    cli.main(["viewer"])
    monkeypatch.chdir(elsewhere)
    cli.main(["--home", "mine", "viewer"])
    assert ran == [(tmp_path / "from-env").resolve(), (elsewhere / "mine").resolve()]


@feature("cli.home")
def test_files_are_found_here_first_then_in_home(elsewhere: Path, monkeypatch):
    (elsewhere / "mine.txt").write_text("Deck\n60 Mountain\n", encoding="utf-8")
    seen = {}
    monkeypatch.setattr(cli, "cmd_convert", lambda args: seen.update(vars(args)) or 0)
    assert cli.main(["convert", "mine.txt", "-o", "out.dck"]) == 0
    assert seen["deck"].samefile(elsewhere / "mine.txt") and seen["output"].parent.samefile(elsewhere)
    monkeypatch.chdir(elsewhere)
    assert cli.main(["convert", "decks/example-mono-red.txt"]) == 0
    assert seen["deck"].resolve() == (home.DEFAULT_HOME / "decks" / "example-mono-red.txt").resolve()
    assert seen["deck"].exists()


@feature("cli.home")
def test_advanced_commands_and_explicit_forge_stay_here(elsewhere: Path, ran, monkeypatch):
    monkeypatch.setattr(cli, "cmd_rollout", lambda args: 0)
    assert cli.main(["rollout", "job.json"]) == 0
    assert cli.main(["viewer", "--forge-dir", "../forge"]) == 0
    assert Path(os.getcwd()).samefile(elsewhere) and ran == [elsewhere.resolve()]
    assert not home.DEFAULT_HOME.exists()


@feature("cli.home")
def test_packaged_examples_match_the_repo():
    """範例牌組在 repo 和套件裡各有一份，改了一邊要改另一邊。"""
    # 用文字比：Windows 的 git 可能把其中一份換成 CRLF
    repo = {p.name: p.read_text("utf-8") for p in (ROOT / "decks").glob("example-*.txt")}
    assert repo and {p.name: p.read_text("utf-8") for p in home.EXAMPLES.glob("*.txt")} == repo


def test_runtime_files_live_inside_the_package():
    """執行時要用的檔案都要在套件裡：放在外面的話，用安裝檔裝的人會缺檔案，在 repo 裡跑卻一切正常。"""
    for p in (recorder.JAVA_SOURCE, recorder.BRANCH_SOURCE, recorder.PILOT_SOURCES, recorder.PLAY_SOURCES, *SMOKE_DECKS):
        assert p.exists() and p.is_relative_to(PACKAGE), p


@feature("app.exe")
def test_double_clicked_exe_opens_its_own_window(monkeypatch, tmp_path: Path):
    from deckanvil import __main__ as entry

    calls, shown = [], []

    def fake_main(argv):
        calls.append(argv)
        if len(calls) == 2:
            print("錯誤：連接埠 8765 已經有程式在用", file=entry.sys.stderr)
            return 1
        if len(calls) == 3:
            raise RuntimeError("沒想到的錯誤")
        return 0

    monkeypatch.setattr(entry, "main", fake_main)
    monkeypatch.setattr(entry, "own_console", lambda: False)
    monkeypatch.setattr(entry, "show_error", shown.append)
    assert entry.run([], frozen=True) == 0 and calls == [["viewer", "--app"]] and not shown
    # 終端機藏起來了：說好的錯誤和沒想到的錯誤都要跳出來
    assert entry.run([], frozen=True) == 1 and "連接埠 8765" in shown[0]
    assert entry.run(["--home", "x", "viewer", "--app"], frozen=True) == 1 and "沒想到的錯誤" in shown[1]  # 更新後重新啟動的
    entry.run(["goldfish", "x.txt"], frozen=True)
    entry.run([], frozen=False)  # python -m deckanvil：跟 deckanvil 指令一樣
    assert calls[3:] == [["goldfish", "x.txt"], []] and len(shown) == 2


@feature("app.exe")
def test_own_terminal_is_replaced_by_a_hidden_one(monkeypatch):
    from deckanvil import __main__ as entry

    calls, restarts = [], []
    monkeypatch.setattr(entry, "main", lambda argv: calls.append(argv) or 0)
    monkeypatch.setattr(entry, "own_console", lambda: True)
    monkeypatch.setattr(entry.selfupdate, "relaunch", lambda argv, **kw: restarts.append((argv, kw)))
    hidden = {"hidden": True, "env": {entry.RESTARTED: "1"}}
    assert entry.run([], frozen=True) == 0 and restarts == [(["viewer", "--app"], hidden)] and not calls
    # 0.2.6 更新後啟動新版用的參數，沒有 --app：也要藏起來、能自己結束
    old = ["--home", "h", "viewer", "--host", "127.0.0.1", "--port", "8765", "--no-browser", "--xmx", "3g"]
    entry.run(old, frozen=True)
    assert restarts[1] == ([*old, "--app"], hidden) and not calls
    entry.run(["forge-check"], frozen=True)  # 其他指令照常
    assert calls == [["forge-check"]] and len(restarts) == 2
    monkeypatch.setenv(entry.RESTARTED, "1")  # 重開的那一個不能再重開
    entry.run(["viewer", "--app"], frozen=True)
    assert calls[1:] == [["viewer", "--app"]] and len(restarts) == 2 and entry.RESTARTED not in entry.os.environ

    def blocked(*a, **kw):
        raise OSError("被防毒擋下")

    monkeypatch.setattr(entry.selfupdate, "relaunch", blocked)
    entry.run([], frozen=True)  # 重開不了：留著終端機照常用
    assert calls[2:] == [["viewer", "--app"]]


@feature("app.exe")
def test_port_that_cannot_be_used_is_shown(monkeypatch, tmp_path: Path):
    """連接埠被系統保留（Hyper-V、WSL）時，uvicorn 記一行就直接 sys.exit，不會丟一般的例外。"""
    import socket

    from deckanvil import __main__ as entry
    from deckanvil.viewer import appwindow

    shown, opened = [], []
    monkeypatch.setattr(entry, "show_error", shown.append)
    monkeypatch.setattr(entry, "own_console", lambda: False)
    monkeypatch.setattr(appwindow, "open_window", opened.append)
    monkeypatch.setattr(socket.socket, "connect_ex", lambda self, addr: 1)  # 看起來沒有人在用
    monkeypatch.chdir(tmp_path)
    with socket.create_server(("127.0.0.1", 0)) as s:
        argv = ["--home", str(tmp_path / "h"), "viewer", "--app", "--port", str(s.getsockname()[1])]
        assert entry.run(argv, frozen=True) != 0
    assert len(shown) == 1 and shown[0].strip() and not opened


@feature("app.exe")
def test_error_window_keeps_a_copy(monkeypatch, tmp_path: Path, capsys):
    import ctypes

    from deckanvil import __main__ as entry

    boxes = []
    user32 = type("user32", (), {"MessageBoxW": staticmethod(lambda *a: boxes.append(a))})
    monkeypatch.setattr(ctypes, "windll", type("windll", (), {"user32": user32}), raising=False)
    monkeypatch.setattr(entry, "ERROR_LOG", tmp_path / "new" / "startup-error.log")
    entry.show_error("很長" * 5000 + "真正的原因")
    assert "真正的原因" in boxes[0][1] and "startup-error.log" in boxes[0][1] and len(boxes[0][1]) < 1500
    assert entry.ERROR_LOG.read_text("utf-8").startswith("很長")


@feature("app.exe")
def test_exe_hides_the_console():
    spec = (ROOT / "DeckAnvil.spec").read_text("utf-8")
    assert "hide_console='hide-early'" in spec and "console=True" in spec  # 指令用法還是要有輸出


@feature("cli.viewer")
def test_viewer_says_when_the_port_is_taken(elsewhere: Path, capsys):
    import socket

    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
        assert cli.main(["viewer", "--no-browser", "--port", str(port)]) == 1
    assert "可能是 DeckAnvil 已經開著" in capsys.readouterr().err
