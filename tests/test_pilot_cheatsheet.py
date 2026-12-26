"""賽前筆記（小抄）放進對局的系統提示：怎麼找、開關、長度、紀錄。不開 Forge、不連模型。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from deckanvil import cli, schemas
from deckanvil.cheatsheet import find_sheet
from deckanvil.pilot import records, settings
from deckanvil.pilot.backends import Backend, ClaudeBackend
from deckanvil.pilot.bridge import PilotBridge
from deckanvil.pilot.prompt import estimate_tokens
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from featuremark import feature
from test_format_guard import GOOD, ollama
from test_pilot_records import play

DECK = SAMPLE_HELLO["deck"]


def write_sheet(results: Path, name: str, plan: str, *, cards=DECK, model="m", age=0, links=0, schema=schemas.CHEATSHEET) -> Path:
    link = {"from": "甲", "to": "乙", "effect": "互相帶動" * 10, "from_quote": "a" * 200, "to_quote": "b" * 200,
            "verified": True, "by": "model", "seen": "觸發", "evidence": {"kind": "trigger"}}
    path = results / f"cheatsheet-{name}" / "cheatsheet.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema": schema, "deck": {"cards": cards}, "pilot": {"model": model}, "plan": plan,
                                "roles": [], "links": [link] * links, "avoid": []}, ensure_ascii=False), encoding="utf-8")
    os.utime(path, (1_000_000 - age, 1_000_000 - age))
    return path


def pilot(replies=(), *, sheet=None, **kw):
    be, sent = ollama(list(replies), **kw)
    be.cheatsheet = sheet
    return be, sent


@feature("pilot.cheatsheet")
def test_finds_the_sheet_of_this_deck(tmp_path):
    assert find_sheet(tmp_path, DECK, "m") is None
    write_sheet(tmp_path, "other", "別副牌", cards=[{"name": "Island Fish", "type": "Creature"}])
    write_sheet(tmp_path, "v1", "舊格式", schema="deckanvil-cheatsheet/1")
    (tmp_path / "cheatsheet-broken").mkdir()
    (tmp_path / "cheatsheet-broken" / "cheatsheet.json").write_text("{", encoding="utf-8")
    assert find_sheet(tmp_path, DECK, "m") is None
    write_sheet(tmp_path, "newer", "別的模型寫的", model="x")
    assert find_sheet(tmp_path, DECK, "m")[1]["plan"] == "別的模型寫的"
    write_sheet(tmp_path, "mine-old", "舊的", age=20)
    write_sheet(tmp_path, "mine", "同一個模型寫的", age=10)
    assert find_sheet(tmp_path, DECK, "m")[1]["plan"] == "同一個模型寫的"  # 同模型優先，再來是最新的
    # 張數和基本地不同還是同一副；換過牌就不是
    changed = [{**c, "count": 1} for c in DECK] + [{"name": "Wastes", "type": "Basic Land", "count": 3}]
    assert find_sheet(tmp_path, changed, "m") and find_sheet(tmp_path, DECK + [{"name": "New Card", "type": "Instant"}], "m") is None


@feature("pilot.cheatsheet")
def test_sheet_reaches_the_model_and_the_records(tmp_path, monkeypatch):
    monkeypatch.setattr(Backend, "sheets_dir", tmp_path)
    write_sheet(tmp_path, "burn", "一直打臉")
    be, sent = pilot([GOOD], instructions="先下地")
    bridge = PilotBridge({0: be}, tmp_path / "out", accept_timeout=5)
    play(bridge, [[SAMPLE_REQUEST]])
    system = sent[0]["messages"][0]["content"]
    assert system.index("先下地") < system.index("你的賽前筆記") < system.index("主軸：一直打臉") < system.index("你的主牌")
    start = next(records.iter_decisions(tmp_path / "out"))["start"]
    assert start["pilot"]["cheatsheet_source"] == "cheatsheet-burn" and start["pilot"]["cheatsheet_length"] == "full"
    assert records.rebuild_system(start) == system and bridge.notices == []


@feature("pilot.cheatsheet")
def test_claude_gets_the_sheet_too(tmp_path, monkeypatch):
    monkeypatch.setattr(Backend, "sheets_dir", tmp_path)
    write_sheet(tmp_path, "burn", "一直打臉")
    be = ClaudeBackend.__new__(ClaudeBackend)
    be.model, be.instructions, be.cheatsheet = "m", "", None
    be.start_game(SAMPLE_HELLO)
    assert "主軸：一直打臉" in be.system[0]["text"]


@feature("pilot.cheatsheet")
def test_off_and_missing(tmp_path, monkeypatch):
    """關掉就不放；沒有筆記照常打，只有明寫要用時才提醒。"""
    monkeypatch.setattr(Backend, "sheets_dir", tmp_path)
    for sheet, warned in ((None, False), (True, True), (False, False)):
        be, _ = pilot(sheet=sheet)
        be.start_game(SAMPLE_HELLO)
        assert be.sheet is None and "賽前筆記" not in be.system and "cheatsheet_text" not in be.config()
        assert bool(be.sheet_problem) is warned
    write_sheet(tmp_path, "burn", "一直打臉")
    be, _ = pilot(sheet=False)
    be.start_game(SAMPLE_HELLO)
    assert "賽前筆記" not in be.system


@feature("pilot.cheatsheet")
def test_sheet_shares_the_room_with_instructions(tmp_path, monkeypatch):
    monkeypatch.setattr(Backend, "sheets_dir", tmp_path)
    write_sheet(tmp_path, "burn", "一直打臉", links=200)
    lengths = {}
    for ctx in (131072, 14336):
        be, _ = pilot(num_ctx=ctx)
        be.start_game(SAMPLE_HELLO)
        lengths[ctx] = be.sheet["length"]
        assert estimate_tokens(be.sheet["text"]) <= be.room
    assert lengths[131072] == "full" and lengths[14336] == "cut" and "只放了前面幾條" in be.sheet_problem
    be, _ = pilot(num_ctx=8192, instructions="先下地再打臉\n" * 3000)  # 打牌指示優先，剩的不夠就不放
    be.start_game(SAMPLE_HELLO)
    assert be.sheet is None and "放不下賽前筆記" in be.sheet_problem


@feature("pilot.cheatsheet")
def test_setting_is_on_unless_turned_off(monkeypatch):
    monkeypatch.setattr(settings, "_make_backend", lambda profile, keep_prompts: Backend())
    base = {"backend": "ollama", "name": "x", "model": "m"}
    assert "cheatsheet" not in settings.normalize(base) and settings.make_backend(settings.normalize(base)).cheatsheet is None
    for on in (True, False):
        profile = settings.normalize({**base, "cheatsheet": on})
        assert profile["cheatsheet"] is on and settings.make_backend(profile).cheatsheet is on
    with pytest.raises(settings.SettingsError, match="cheatsheet 要是 true 或 false"):
        settings.normalize({**base, "cheatsheet": "yes"})
    assert Backend.cheatsheet is False


@feature("pilot.cheatsheet")
def test_command_line_switch():
    args = ["pilot", "a.txt", "b.txt"]
    assert cli.build_parser().parse_args(args).cheatsheet is True
    assert cli.build_parser().parse_args([*args, "--no-cheatsheet"]).cheatsheet is False
