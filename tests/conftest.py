import pytest

from deckanvil import scryfall


@pytest.fixture(autouse=True)
def scryfall_gate(monkeypatch):
    """每個測試一個新的 Scryfall 排隊器，而且不真的睡：測試之間不互相影響，也不會慢下來。
    要測排隊本身，用 scryfall.Gate(clock=..., sleep=...) 自己建一個。"""
    gate = scryfall.Gate(sleep=lambda s: None)
    monkeypatch.setattr(scryfall, "GATE", gate)
    return gate
