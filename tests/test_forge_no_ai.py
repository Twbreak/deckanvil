"""牌表檢查：效果沒有 AI 邏輯、Forge AI 不會施放的咒語（Forge 自己沒有用 AI:RemoveDeck 標記的那種）。

實測（2026-12，Forge 2.0.16）：牌組裡 4 張 Countersculpt（子效果 Empower 沒有 AI 邏輯），不試算的 AI 80 局一次都沒施放。
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from deckanvil.forge import (ForgeEnv, _class_constants, _no_ai_from_classes, _parse_card_script, _uncastable_by_ai,
                             ai_never_casts, check_deck, forge_card_index, index_cache_path, no_ai_apis)
from deckanvil.scryfall import CardDB
from deckanvil.viewer.server import create_app
from fake_forge_jar import API, CONVERTER, fake_forge_jar, install_fake_forge

APIS = ["Counter", "Draw", "Empower", "Effect", "DealDamage", "ControlSpell", "Charm"]
NO_AI = frozenset({"Empower", "ControlSpell"})
COUNTERSCULPT = ("ManaCost:U U\nTypes:Instant\n"
                 "A:SP$ Counter | TargetType$ Spell | ValidTgts$ Card | SubAbility$ DBEmpower | SpellDescription$ Counter target spell.\n"
                 "SVar:DBEmpower:DB$ Empower | Type$ Jace | Num$ 1\n")
CANCEL = "ManaCost:1 U U\nTypes:Instant\nA:SP$ Counter | TargetType$ Spell | ValidTgts$ Card\n"


def classes(jar: bytes) -> tuple[bytes, bytes]:
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(jar)) as z:
        return z.read(API + ".class"), z.read(CONVERTER + ".class")


def test_no_ai_effects_are_read_from_the_jar():
    api_type, converter = classes(fake_forge_jar(APIS, unlisted=["Empower"], cannot=["ControlSpell"]))
    fields, _ = _class_constants(api_type)
    assert {name for _, name, kind in fields.values() if kind == f"L{API};"} == set(APIS)  # 不含 $VALUES，也沒被 long 弄亂編號
    assert _no_ai_from_classes(api_type, converter) == NO_AI


def test_no_ai_effects_empty_when_forge_looks_different(tmp_path: Path):
    """對照表不是預期的樣子（幾乎所有效果都沒列）就不標，寧可漏掉也不要把整副牌標成不會用。"""
    api_type, converter = classes(fake_forge_jar(APIS, unlisted=APIS[1:]))
    assert _no_ai_from_classes(api_type, converter) == frozenset()
    install_fake_forge(tmp_path / "forge", {"Mountain": ""}, jar=b"not a zip")
    assert no_ai_apis(ForgeEnv(tmp_path / "forge", tmp_path / "forge-user")) == frozenset()


def test_which_cards_the_ai_cannot_cast():
    assert _uncastable_by_ai("Name:Countersculpt\n" + COUNTERSCULPT, NO_AI) == ["Empower"]
    assert _uncastable_by_ai("Name:Cancel\n" + CANCEL, NO_AI) == []
    # 主效果就是沒有 AI 的效果
    assert _uncastable_by_ai("Name:Steal It\nTypes:Sorcery\nA:SP$ ControlSpell | ValidTgts$ Card\n", NO_AI) == ["ControlSpell"]
    # 永久物：施放不看它的異能，進場後的觸發還是會發生
    creature = "Name:Jace Fan\nTypes:Creature Human\nPT:2/2\nT:Mode$ ChangesZone | Execute$ TrigEmpower\nSVar:TrigEmpower:DB$ Empower | Num$ 1\n"
    assert _uncastable_by_ai(creature, NO_AI) == []
    # 模式咒語：沒有 AI 的效果只是其中一個選項，AI 可以選別的
    charm = ("Name:Choices\nTypes:Instant\nA:SP$ Charm | Choices$ DBDraw,DBEmpower\n"
             "SVar:DBDraw:DB$ Draw | NumCards$ 1\nSVar:DBEmpower:DB$ Empower | Num$ 1\n")
    assert _uncastable_by_ai(charm, NO_AI) == []
    # 另一面是永久物（例如可以當地打出來）：不算
    two_faced = "Name:Spell Side\nTypes:Sorcery\nA:SP$ ControlSpell | ValidTgts$ Card\nALTERNATE\nName:Land Side\nTypes:Land\n"
    assert _uncastable_by_ai(two_faced, NO_AI) == []
    # 兩種施放方式，只要一種可以就不算
    two_ways = "Name:Either\nTypes:Instant\nA:SP$ Draw | NumCards$ 1\nA:SP$ Empower | Num$ 1\n"
    assert _uncastable_by_ai(two_ways, NO_AI) == []
    # 子效果互相指來指去也不會卡住
    loop = "Name:Loop\nTypes:Instant\nA:SP$ Draw | SubAbility$ A\nSVar:A:DB$ Draw | SubAbility$ B\nSVar:B:DB$ Draw | SubAbility$ A\n"
    assert _uncastable_by_ai(loop, NO_AI) == []


def test_card_index_and_deck_check_flag_them(tmp_path: Path):
    install_fake_forge(tmp_path / "forge", {"Countersculpt": COUNTERSCULPT, "Cancel": CANCEL, "Island": "Types:Basic Land Island\n",
                                           "Marked Card": "Types:Instant\nAI:RemoveDeck:All\nA:SP$ Draw | NumCards$ 1\n"},
                       jar=fake_forge_jar(APIS, unlisted=["Empower"], cannot=["ControlSpell"]))
    env = ForgeEnv(tmp_path / "forge", tmp_path / "forge-user")
    assert _parse_card_script("Name:Countersculpt\n" + COUNTERSCULPT, no_ai_apis(env)) == ("Countersculpt", ["NoAI:Empower"])
    index = forge_card_index(env, tmp_path / "cache")
    assert index["countersculpt"] == ["NoAI:Empower"] and index["cancel"] == [] and index["marked card"] == ["All"]
    assert index_cache_path(env, tmp_path / "cache").name.endswith("-2.json")  # 舊格式的索引（沒有這個標記）不會被沿用
    names = ["Island", "Cancel", "Countersculpt", "Marked Card"]
    assert check_deck(names, index) == ([], ["Countersculpt", "Marked Card"])
    assert ai_never_casts(names, index) == {"Countersculpt": ["Empower"]}
    # 自己寫的卡片腳本（forge-user/custom/cards）也一樣檢查
    custom = env.user_dir / "custom" / "cards" / "h" / "homebrew_counter.txt"
    custom.parent.mkdir(parents=True)
    custom.write_text("Name:Homebrew Counter\n" + COUNTERSCULPT, encoding="utf-8")
    assert forge_card_index(env, tmp_path / "cache")["homebrew counter"] == ["NoAI:Empower"]


def test_deck_check_api_reports_them_with_the_reason(tmp_path: Path):
    install_fake_forge(tmp_path / "forge", {"Countersculpt": COUNTERSCULPT, "Island": "Types:Basic Land Island\n",
                                           "Marked Card": "Types:Instant\nAI:RemoveDeck:All\nA:SP$ Draw | NumCards$ 1\n"},
                       jar=fake_forge_jar(APIS, unlisted=["Empower"]))
    db = CardDB(tmp_path / "cards.json")
    db.cards = {"island": {"name": "Island", "type_line": "Basic Land — Island", "mana_cost": ""},
                "countersculpt": {"name": "Countersculpt", "type_line": "Instant", "mana_cost": "{U}{U}"},
                "marked card": {"name": "Marked Card", "type_line": "Instant", "mana_cost": "{U}"}}
    client = TestClient(create_app(tmp_path, ForgeEnv(tmp_path / "forge", tmp_path / "forge-user"), db))
    r = client.post("/api/decks/check", json={"text": "Deck\n52 Island\n4 Countersculpt\n4 Marked Card\n"}).json()
    assert r["forge_checked"] is True and r["forge_missing"] == []
    assert r["ai_weak"] == ["Countersculpt", "Marked Card"]
    assert r["ai_never_casts"] == {"Countersculpt": ["Empower"]}
    assert [c["flag"] for c in r["cards"]] == [None, "weak", "weak"]
