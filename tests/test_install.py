"""安裝測試：做出安裝檔、裝進全新的環境、在空資料夾啟動網頁，跟第一次安裝的使用者一樣。

要連網下載套件，所以平常跳過；發佈前執行：
DECKANVIL_INSTALL_TEST=1 uv run pytest tests/test_install.py

打包好的執行檔（DeckAnvil.spec）也用同一套檢查：另外設 DECKANVIL_EXE=dist/DeckAnvil.exe。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not os.environ.get("DECKANVIL_INSTALL_TEST"),
                                reason="沒有設定 DECKANVIL_INSTALL_TEST（要連網）")


@pytest.fixture(scope="module")
def wheel(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("dist")
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(out), str(ROOT)], check=True)
    [path] = out.glob("*.whl")
    return path


@pytest.fixture(scope="module")
def program(request, tmp_path_factory) -> Path:
    """要測的 deckanvil：打包好的執行檔，或裝進全新環境的安裝檔。"""
    if exe := os.environ.get("DECKANVIL_EXE"):
        return (ROOT / exe).resolve()
    wheel = request.getfixturevalue("wheel")
    venv = tmp_path_factory.mktemp("env") / "venv"
    subprocess.run(["uv", "venv", "--python", "3.14", str(venv)], check=True)
    scripts = venv / ("Scripts" if os.name == "nt" else "bin")
    subprocess.run(["uv", "pip", "install", "--python", str(venv), str(wheel)], check=True)
    return scripts / "deckanvil"


def test_wheel_contents(wheel: Path):
    names = set(zipfile.ZipFile(wheel).namelist())
    for part in ("java/forge-events/ReplayRecorder.java", "java/agent-pilot/deckanvil/pilot/AgentSeats.java",
                 "java/human-play/PlayGame.java", "examples/example-mono-red.txt", "viewer/static/index.html"):
        assert f"deckanvil/{part}" in names, part
    assert not [n for n in names if "tests/" in n or "test_" in n or ".DS_Store" in n]


def test_viewer_starts_in_an_empty_folder(program: Path, tmp_path: Path):
    here, home = tmp_path / "desktop", tmp_path / "home"
    here.mkdir()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "DECKANVIL_HOME": str(home), "PYTHONIOENCODING": "utf-8"}
    with (tmp_path / "viewer.log").open("wb") as log:
        proc = subprocess.Popen([str(program), "viewer", "--no-browser", "--port", str(port)],
                                cwd=here, env=env, stdout=log, stderr=log)
        try:
            def get(path: str, timeout: float = 5) -> bytes:
                return urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout).read()

            deadline = time.monotonic() + 60
            while True:
                try:
                    page = get("/")
                    break
                except OSError:
                    if proc.poll() is not None or time.monotonic() > deadline:
                        pytest.fail("網頁沒有啟動：\n" + (tmp_path / "viewer.log").read_text("utf-8", "replace"))
                    time.sleep(0.3)
            assert b"DeckAnvil" in page and get("/static/forgesetup.js")
            assert len(json.loads(get("/api/decks"))) == 2
            # 會執行 java 和 javac（程式裡各最多等 30 秒）；剛開機的 GitHub 機器第一次啟動 Java 可能超過 5 秒
            assert json.loads(get("/api/forge/setup", timeout=70))["installed"] is False
            # 裝好、打包好之後找得到系統的密碼庫（API key 存在那裡）。只查有沒有 DeckAnvil 存的，不會寫入
            if sys.platform in ("win32", "darwin"):
                assert json.loads(get("/api/pilot/models", timeout=70))["keys"]["problem"] is None
            # 命令列也能用
            check = subprocess.run([str(program), "forge-check", "--quick"], cwd=here, env=env, capture_output=True)
            # 看報告檔，不看輸出：打包好的執行檔不理會 PYTHONIOENCODING，英文 Windows 上導向檔案的中文會變成「?」
            [report] = (home / "data" / "forge-check").glob("*.md")
            assert check.returncode == 1 and "找不到 forge-gui-desktop" in report.read_text("utf-8")
            # 從網頁結束：整個程式要真的關掉（雙擊開的沒有終端機可以關）
            quit_ = urllib.request.Request(f"http://127.0.0.1:{port}/api/app/quit", data=b"{}",
                                           headers={"Content-Type": "application/json"})
            urllib.request.urlopen(quit_, timeout=5).read()
            assert proc.wait(20) == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(15)
    assert list(here.iterdir()) == []
