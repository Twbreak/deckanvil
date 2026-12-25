"""命令列：每個不需要 Forge 的指令都實際跑一次（假的卡牌快取、不連網）。

需要 Forge 的（forge-setup、forge-sim、forge-record、pilot）是功能清單上的手動項目；
forge-update 的命令列在 test_forge_update.py。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deckanvil import cli
from deckanvil.scryfall import norm
from featuremark import feature
from test_viewer_textlog import LOG

CARDS = [
    {"name": "Mountain", "type_line": "Basic Land — Mountain", "mana_cost": "", "cmc": 0, "colors": [],
     "color_identity": ["R"], "produced_mana": ["R"], "layout": "normal", "oracle_text": ""},
    {"name": "Lightning Strike", "type_line": "Instant", "mana_cost": "{1}{R}", "cmc": 2, "colors": ["R"],
     "color_identity": ["R"], "layout": "normal", "oracle_text": "Lightning Strike deals 3 damage to any target."},
    {"name": "Soul-Scar Mage", "type_line": "Creature — Human Wizard", "mana_cost": "{R}", "cmc": 1, "colors": ["R"],
     "color_identity": ["R"], "layout": "normal", "oracle_text": "Prowess", "power": "1", "toughness": "2"},
]
DECK = """About
Name CLI Red

Deck
24 Mountain
20 Lightning Strike
16 Soul-Scar Mage
"""
RUN = "forge-20261209-110000"


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    cache = tmp_path / "data" / "cache"
    cache.mkdir(parents=True)
    (cache / "cards.json").write_text(json.dumps({norm(c["name"]): c for c in CARDS}), encoding="utf-8")
    (tmp_path / "decks").mkdir()
    (tmp_path / "decks" / "red.txt").write_text(DECK, encoding="utf-8")
    logs = tmp_path / "results" / RUN / "logs"
    logs.mkdir(parents=True)
    (logs / "a__vs__b__000.log").write_text(LOG, encoding="utf-8")
    return tmp_path


@feature("cli.goldfish")
def test_goldfish(project: Path, capsys):
    assert cli.main(["goldfish", "decks/red.txt", "-n", "1000", "--seed", "1", "--need", "Lightning Strike"]) == 0
    out = capsys.readouterr().out
    for part in ("CLI Red", "60", "調度", "上地", "Lightning Strike"):
        assert part in out, part


@feature("cli.goldfish")
def test_goldfish_reports_unknown_cards(project: Path, capsys, monkeypatch):
    monkeypatch.setattr(cli.CardDB, "ensure", lambda self, names: (_ for _ in ()).throw(cli.CardNotFound("Nope Card")))
    (project / "decks" / "bad.txt").write_text("Deck\n60 Nope Card\n", encoding="utf-8")
    assert cli.main(["goldfish", "decks/bad.txt", "-n", "1000"]) == 1
    assert "Nope Card" in capsys.readouterr().err


@feature("cli.convert")
def test_convert_writes_forge_deck(project: Path, capsys):
    assert cli.main(["convert", "decks/red.txt"]) == 0
    dck = (project / "decks" / "red.dck").read_text(encoding="utf-8")
    assert "[Main]" in dck and "24 Mountain" in dck and "Name=CLI Red" in dck
    assert "主牌 60 張" in capsys.readouterr().out


@feature("cli.export")
def test_export_markdown(project: Path, capsys):
    assert cli.main(["export", f"results/{RUN}"]) == 0
    out = capsys.readouterr().out
    assert "分析檔" in out
    written = list((project / "results" / RUN).glob("*.md"))
    assert len(written) == 1 and "Mono Red" in written[0].read_text(encoding="utf-8")


@feature("cli.analyze")
def test_analyze_writes_reports(project: Path, capsys):
    assert cli.main(["analyze", f"results/{RUN}", "--forge-dir", "no-forge", "--user-dir", "forge-user"]) == 0
    folder = project / "results" / RUN / "analysis"
    assert (folder / "report.md").exists() and (folder / "analysis.json").exists()
    assert "Mono Red" in capsys.readouterr().out
    assert cli.main(["analyze", "--forge-dir", "no-forge"]) == 0  # 沒指定就分析最新的一批


@feature("cli.viewer")
def test_viewer_passes_options(project: Path, monkeypatch):
    seen = {}
    monkeypatch.setattr("deckanvil.viewer.server.serve",
                        lambda root, env, host, port, open_browser, window: seen.update(
                            host=host, port=port, browser=open_browser, window=window))
    assert cli.main(["viewer", "--port", "9999", "--no-browser"]) == 0
    assert seen == {"host": "127.0.0.1", "port": 9999, "browser": False, "window": False}
    assert cli.main(["viewer", "--app"]) == 0
    assert seen == {"host": "127.0.0.1", "port": 8765, "browser": True, "window": True}


@feature("cli.forge_check")
def test_forge_check_without_forge_says_who_to_ask(project: Path, capsys):
    assert cli.main(["forge-check", "--quick", "--forge-dir", "no-forge", "--user-dir", "forge-user"]) == 1
    err = capsys.readouterr().err
    assert "有問題，該找誰修" in err
