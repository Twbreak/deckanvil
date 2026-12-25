"""「A 會不會帶動 B」用真的 Forge 驗收：已知有帶動和沒有帶動的牌，判定都要正確。

沒有設定 DECKANVIL_FORGE_DIR 就略過。跟組合技試打的驗收一樣，什麼都不寫進 Forge 資料夾、forge-user/ 或 data/cache/。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from deckanvil import combo, synergy
from deckanvil.forge import ForgeEnv, deck_tokens
from featuremark import feature
from test_combo_forge import _link

DECK = ["Boggart Mischief", "Boggart Cursecrafter", "Bolg's Company", "Howlsquad Heavy", "Requiting Hex", "Bitter Triumph",
        "Escape Tunnel", "Sazh's Chocobo", "Cunning Nightbonder", "Omen of the Sea", "Supreme Verdict", "Absorb",
        "Glorious Anthem", "Hill Giant", "Soaring Thought-Thief", "Blackbloom Rogue",
        "Thieves' Guild Enforcer", "Drown in the Loch"]
CASES = [
    # 有帶動
    ("Boggart Mischief", "Boggart Cursecrafter", "trigger", False),  # 做出的哥布林被枯萎弄死
    ("Escape Tunnel", "Sazh's Chocobo", "trigger", False),           # 地牌把別的地找進場
    ("Requiting Hex", "Boggart Mischief", "trigger", False),
    ("Howlsquad Heavy", "Bolg's Company", "usable", False),          # 有衍生物可以犧牲換法術力
    ("Cunning Nightbonder", "Omen of the Sea", "usable", False),     # 閃現的咒語少付 1
    ("Howlsquad Heavy", "Boggart Cursecrafter", "attack", False),    # 給敏捷
    ("Glorious Anthem", "Hill Giant", "power", False),
    ("Boggart Cursecrafter", "Requiting Hex", "trigger", True),      # 方向寫反
    # 沒有帶動：只是把 A 當成任何一個咒語、任何一隻生物、任何一張可以棄的牌
    ("Supreme Verdict", "Absorb", None, False),
    ("Hill Giant", "Bitter Triumph", None, False),
]


@pytest.fixture(scope="module")
def checker(tmp_path_factory):
    real = os.environ.get("DECKANVIL_FORGE_DIR")
    if not real:
        pytest.skip("沒有設定 DECKANVIL_FORGE_DIR（真的 Forge 才跑）")
    tmp = tmp_path_factory.mktemp("synergy")
    home = tmp / "forge"
    home.mkdir()
    for f in Path(real).resolve().iterdir():
        if f.name != "forge.profile.properties":
            _link(f, home / f.name)
    env = ForgeEnv(home, tmp / "forge-user")
    env.write_profile()
    runner = combo.open_runner(env, [*DECK, synergy.BEAR, *synergy.BASICS.values()], tmp / "out", cache_dir=tmp / "cache")
    try:
        cards = combo.forge_deck(runner, [{"name": n, "count": 1} for n in DECK])["deck"]
        yield synergy.Checker(runner, cards, deck_tokens(env, DECK))
    finally:
        runner.close()


@feature("cli.cheatsheet")
@pytest.mark.parametrize("a, b, kind, flipped", CASES)
def test_known_links_are_judged_correctly(checker, a, b, kind, flipped):
    got = checker.check(a, b)
    assert (got["evidence"] or {}).get("kind") == kind and got["flipped"] is flipped, got


EIGHT = "As long as an opponent has eight or more cards in their graveyard, Rogues you control get +1/+0."
ROGUES = "Whenever one or more Rogues you control attack, each opponent mills two cards."
BLOOM = "Blackbloom Rogue gets +3/+0 as long as an opponent has eight or more cards in their graveyard."
HEAVY = "At the beginning of combat on your turn, create a 1/1 red Goblin creature token. That token attacks this combat if able."
ENTERS = "Whenever Thieves' Guild Enforcer or another Rogue you control enters, each opponent mills two cards."
LOCH = "• Destroy target creature with mana value less than or equal to the number of cards in its controller's graveyard."
DIES = "Whenever another Goblin you control dies, this creature deals 1 damage to each opponent."


@feature("cli.cheatsheet")
@pytest.mark.parametrize("a, b, quotes, kind, other", [
    ("Soaring Thought-Thief", "Blackbloom Rogue", (ROGUES, BLOOM), "power", None),    # 磨到第八張就變強
    ("Thieves' Guild Enforcer", "Drown in the Loch", (ENTERS, LOCH), "usable", None),  # 磨掉兩張，才有東西可以指定
    ("Howlsquad Heavy", "Boggart Cursecrafter", (HEAVY, DIES), None, "attack"),       # 引用的是死掉，看到的是敏捷
    ("Howlsquad Heavy", "Boggart Cursecrafter", ("Other Goblins you control have haste.", DIES), "attack", None),
])
def test_the_reaction_has_to_be_the_quoted_one(checker, a, b, quotes, kind, other):
    got = checker.check(a, b, quotes)
    assert (got["evidence"] or {}).get("kind") == kind and not got["flipped"], got
    assert [o["evidence"]["kind"] for o in got["others"]] == ([other] if other else []), got
