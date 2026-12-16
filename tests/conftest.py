import platform

import pytest

from deckanvil import home, scryfall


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
