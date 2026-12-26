import platform

import pytest

from deckanvil import home, scryfall
from deckanvil.pilot import apikeys, platforms
from deckanvil.pilot.backends import Backend
from fakeplatform import FakeVault


@pytest.fixture(autouse=True, scope="session")
def os_name():
    """Python 第一次查作業系統名稱時，在 macOS、Linux 上會執行 uname，之後就記住。先查好，
    不然單獨跑錄製器的測試時，uname 會被換成假的 Forge 行程。"""
    platform.platform(terse=True)


@pytest.fixture(autouse=True)
def scryfall_gate(monkeypatch):
    """每個測試一個新的 Scryfall 排隊器，而且不真的睡：測試之間不互相影響，也不會慢下來。
    要測排隊本身，用 scryfall.Gate(clock=..., sleep=...) 自己建一個。"""
    gate = scryfall.Gate(sleep=lambda s: None)
    monkeypatch.setattr(scryfall, "GATE", gate)
    return gate


@pytest.fixture(autouse=True)
def default_home(tmp_path_factory, monkeypatch):
    """命令列在專案資料夾以外執行時會用 ~/DeckAnvil：測試換成臨時資料夾，不碰使用者真正的資料。"""
    monkeypatch.delenv(home.ENV_VAR, raising=False)
    monkeypatch.setattr(home, "DEFAULT_HOME", tmp_path_factory.mktemp("home") / "DeckAnvil")


@pytest.fixture(autouse=True)
def vault(monkeypatch) -> FakeVault:
    """假的系統密碼庫，不碰使用者真正的金鑰。平台的網址也換成連不到的位址：測試就算漏了換，也不會把東西送出去。"""
    fake = FakeVault()
    monkeypatch.setattr(apikeys, "_vault", lambda: fake)
    monkeypatch.setattr(apikeys, "ANTHROPIC_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(platforms, "BASE_URLS", dict.fromkeys(platforms.BASE_URLS, "http://127.0.0.1:9/v1"))
    monkeypatch.setattr(platforms, "_found", {})
    monkeypatch.setattr(platforms, "_sleep", lambda seconds, stop: False)
    return fake


@pytest.fixture(autouse=True)
def no_real_sheets(tmp_path_factory, monkeypatch):
    """駕駛預設會到 results/ 找賽前筆記：測試不讀使用者真正的 results/。"""
    monkeypatch.setattr(Backend, "sheets_dir", tmp_path_factory.mktemp("sheets"))
