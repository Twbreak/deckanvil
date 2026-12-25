"""開局前的小抄 deckanvil cheatsheet：提案、靜態檢查、試打、重寫一次、小抄只寫通過的。

不開 Forge、不呼叫模型：Forge 用 tests/fake_scenario.py，模型的回答是寫好的。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from deckanvil import cheatsheet, cli, combo, schemas
from deckanvil.cheatsheet import SheetError, check_proposal, make_sheet, parse_proposals, render
from deckanvil.forge import ForgeEnv
from deckanvil.pilot.backends import Backend, Decision
from featuremark import feature

FAKE = [sys.executable, str(Path(__file__).with_name("fake_scenario.py"))]
DECK = {"Lightning Bolt": 4, "Trigger Bolt": 4, "Mountain": 20}
LOST3 = [{"type": "opp_life_lost", "at_least": 3}]
GOOD = {"name": "打臉", "hand": ["Lightning Bolt"], "battlefield": ["Mountain"], "how": "Bolt 打對手", "claims": LOST3}
TOO_MUCH = {**GOOD, "name": "打很大", "claims": [{"type": "opp_life_lost", "at_least": 9}]}
NOT_IN_DECK = {**GOOD, "name": "沒這張", "hand": ["Black Lotus"]}


class FirstAction(Backend):
    """有牌可以打就打第一張、指定對手，沒有就讓過。"""

    name = "first"
    model = "fake-model"

    def start_game(self, hello: dict) -> None:
        self._open_game(hello)

    def decide(self, req: dict) -> Decision:
        acts = [a for a in req["actions"] if a["id"] != "pass"]
        return Decision({"action": acts[0]["id"], "targets": [["p1"]]} if acts else {"action": "pass"}, reason="測試")


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setattr(combo, "open_runner", lambda env, cards, out, **kw: combo.Runner(FAKE, tmp_path, out / "forge.log"))
    monkeypatch.setattr(combo, "_environment", lambda env: None)
    (tmp_path / "deck.txt").write_text("About\nName Burn\n\nDeck\n4 Lightning Bolt\n4 Trigger Bolt\n20 Mountain\n", encoding="utf-8")
    return tmp_path


def sheet(proj: Path, *answers) -> tuple[dict, list[tuple[str, str]], list[str]]:
    asked, log, replies = [], [], list(answers)

    def ask(system: str, user: str) -> dict:
        asked.append((system, user))
        a = replies.pop(0)
        return {"text": a if isinstance(a, str) else json.dumps({"combos": a}, ensure_ascii=False), "usage": {}, "cost": 0.0}
    state = make_sheet(proj / "deck.txt", ForgeEnv(proj / "forge", proj / "user"), ask, FirstAction, proj / "out",
                       log=log.append)
    return state, asked, log


@feature("cli.cheatsheet")
def test_only_combos_that_passed_the_trial_get_on_the_sheet(proj):
    state, asked, _ = sheet(proj, [GOOD, TOO_MUCH, NOT_IN_DECK], [])
    assert [e["name"] for e in state["combos"]] == ["打臉"]
    e = state["combos"][0]
    assert e["claims"][0]["observed"] == 3 and e["played"] == ["Lightning Bolt → 對手"]  # Forge 看到的，不是模型說的
    assert [(r["name"], r["stage"], r["reason"]) for r in state["rejected"]] == [
        ("打很大", "trial", "claims"), ("沒這張", "static", "static")]
    assert "Black Lotus" in state["rejected"][1]["detail"]
    # 模型看到的是 Forge 的牌表
    assert "- 4 Lightning Bolt {R} — Instant — deals 3 damage" in asked[0][1]
    # 小抄的文字只有通過的那一條
    assert state["text"] == render(state["combos"]) and "打很大" not in state["text"] and "對手少 3 點生命" in state["text"]
    saved = cheatsheet.read_sheet(proj / "out" / "cheatsheet.json")
    assert saved["schema"] == schemas.CHEATSHEET and saved["deck"]["name"] == "Burn" and saved["pilot"]["model"] == "fake-model"
    assert (proj / "out" / "cheatsheet.txt").read_text(encoding="utf-8").strip() == state["text"]
    assert (proj / "out" / "trials" / e["record"]).is_file()


@feature("cli.cheatsheet")
def test_failed_combos_get_one_rewrite_with_the_reason(proj):
    fixed = {**TOO_MUCH, "claims": LOST3}
    state, asked, log = sheet(proj, [GOOD, TOO_MUCH], [fixed, GOOD])
    assert [(e["name"], e["round"]) for e in state["combos"]] == [("打臉", 1), ("打很大", 2)]
    assert len(asked) == 2 and "要至少 9，實際 3" in asked[1][1] and "你實際打的：Lightning Bolt → 對手" in asked[1][1]
    assert "打完的時候：起始手牌都打出來了；場上 1 塊地都用完了" in asked[1][1]
    assert "打很大" in asked[1][1] and '"name": "打臉"' not in asked[1][1]  # 只重寫沒過的
    assert len(state["asks"]) == 2

    # 重寫後還是沒過就丟掉，不再問第三次；重寫的回答壞掉也不影響已經通過的
    state, asked, _ = sheet(proj, [GOOD, TOO_MUCH], [TOO_MUCH])
    assert [e["name"] for e in state["combos"]] == ["打臉"] and len(asked) == 2 and len(state["rejected"]) == 2
    state, _, log = sheet(proj, [GOOD, TOO_MUCH], "抱歉我不知道", "還是不知道")
    assert [e["name"] for e in state["combos"]] == ["打臉"] and any("重寫沒有成功" in x for x in log)


@feature("cli.cheatsheet")
def test_rewrite_says_which_cards_could_not_be_paid_for(proj):
    """兩張 Bolt 只有一塊地：重寫時看得到哪張沒打出來、要多少費用、地用完了。"""
    short = {**TOO_MUCH, "hand": ["Lightning Bolt", "Lightning Bolt"]}
    state, asked, _ = sheet(proj, [short], [])
    assert "打完的時候：手上沒打出來的：Lightning Bolt {R}；場上 1 塊地都用完了，要再付任何費用得多擺地" in asked[1][1]
    assert state["rejected"][0]["left"].startswith("手上沒打出來的：Lightning Bolt")


@feature("cli.cheatsheet")
def test_choices_forge_made_are_allowed_and_noted(proj):
    state, _, _ = sheet(proj, [{**GOOD, "name": "代選", "hand": ["Trigger Bolt"]}, GOOD])
    assert [e["name"] for e in state["combos"]] == ["代選", "打臉"]
    assert state["combos"][0]["forge_chose"] == [{"method": "chooseTargetsFor", "result": "Grizzly Bears"}]
    one, two = state["text"].split("2. 打臉")
    assert "註：試打時異能的目標是遊戲引擎替你決定的" in one and "註：" not in two


@feature("cli.cheatsheet")
def test_empty_sheet_and_unusable_answer(proj):
    state, asked, _ = sheet(proj, [])
    assert state["combos"] == [] and state["text"] == "" and len(asked) == 1
    # 回答讀不出來就再問一次；兩次都不行才放棄，原文留在 asks.json
    state, asked, log = sheet(proj, '{"combos": [{"name": "被截斷', [GOOD])
    assert [e["name"] for e in state["combos"]] == ["打臉"] and len(asked) == 2 and any("再問一次" in x for x in log)
    first, second = (user for _, user in asked)  # 第二次是同一題，加上錯在哪
    assert second.startswith(first) and "被截斷" in second[len(first):] and cheatsheet.RETRY in second
    with pytest.raises(SheetError, match="asks.json"):
        sheet(proj, "我覺得這副牌沒有組合", "還是沒有")
    saved = json.loads((proj / "out" / "asks.json").read_text(encoding="utf-8"))
    assert [a["response"] for a in saved] == ["我覺得這副牌沒有組合", "還是沒有"]


@pytest.mark.parametrize("change, message", [
    ({"hand": ["Black Lotus"]}, "牌表裡沒有：Black Lotus"),
    ({"hand": ["Lightning Bolt"] * 5}, "用 5 張，牌表 4 張"),
    ({"hand": [], "battlefield": []}, "都是空的"),
    ({"battlefield": ["Mountain"] * 11}, "場上最多 10 張"),
    ({"claims": []}, "至少要一項"),
    ({"claims": [{"type": "left_battlefield", "name": "x"}]}, "type 只能是"),
    ({"claims": [{"type": "on_battlefield", "name": "x", "side": "opp"}]}, "只能看自己這邊"),
    ({"claims": [{"type": "power"}]}, "name"),
    ({"how": ""}, "沒有 how"),
    ({"name": None}, "沒有 name"),
])
def test_static_check_says_what_is_wrong(change, message):
    c, problem = check_proposal({**GOOD, **change}, DECK)
    assert c is None and message in problem


def test_static_check_accepts_and_sets_the_goal():
    c, problem = check_proposal(GOOD, DECK)
    assert problem is None and c.me == {"hand": ["Lightning Bolt"], "battlefield": ["Mountain"]} and c.opp == {}
    assert "Bolt 打對手" in c.goal and "試打" in c.goal
    # 這個種類用不到的欄位不算錯
    c, problem = check_proposal({**GOOD, "claims": [{"type": "opp_life_lost", "at_least": 3, "name": "", "counter": "P1P1"}]}, DECK)
    assert problem is None and c.claims == LOST3


def test_parse_proposals_tolerates_wrapping_text():
    text = '好的：\n```json\n{"combos": [{"name": "a"}, "壞的", {"name": "b"}, {"name": "c"}]}\n```'
    assert [c["name"] for c in parse_proposals(text, 2)] == ["a", "b"]


@feature("cli.cheatsheet")
def test_cli(proj, monkeypatch, capsys):
    forge = proj / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    monkeypatch.chdir(proj)
    (proj / "pilot.json").write_text(json.dumps({"backend": "ollama", "model": "fake-model"}), encoding="utf-8")
    monkeypatch.setattr(cheatsheet, "profile_ask", lambda profile: lambda system, user: {
        "text": json.dumps({"combos": [GOOD]}, ensure_ascii=False)})
    monkeypatch.setattr("deckanvil.rollout.make_backend", lambda profile: FirstAction())
    assert cli.main(["cheatsheet", "deck.txt", "--pilot", "pilot.json", "--forge-dir", "forge"]) == 0
    text = capsys.readouterr().out
    assert "1. 打臉" in text and "通過 1 條" in text
    assert (proj / "results" / "cheatsheet-deck-fake-model" / "cheatsheet.json").is_file()
    assert cli.main(["cheatsheet", "nope.txt", "--pilot", "pilot.json", "--forge-dir", "forge"]) == 2
    assert "找不到牌表" in capsys.readouterr().err


TOKENS = {"Treasure Token": "c_a_treasure_sac"}


@feature("cli.cheatsheet")
def test_tokens_the_deck_makes_can_start_on_the_battlefield():
    raw = {**GOOD, "battlefield": ["Mountain", "Treasure token", "treasure"],
           "claims": [{"type": "on_battlefield", "name": "Treasure", "at_least": 1}]}
    c, problem = check_proposal(raw, DECK, TOKENS)
    assert problem is None and c.me["battlefield"] == ["Mountain", "T:c_a_treasure_sac", "T:c_a_treasure_sac"]
    assert c.claims[0]["name"] == "Treasure Token" and "Treasure Token" in c.goal
    assert cheatsheet._start(c.me, TOKENS)["battlefield"] == ["Mountain", "Treasure Token", "Treasure Token"]
    assert "Treasure Token" in cheatsheet.deck_listing([], TOKENS)
    # 這副牌做不出來的、放在手上的都不行
    assert "牌表裡沒有：Food token" in check_proposal({**GOOD, "battlefield": ["Food token"]}, DECK, TOKENS)[1]
    assert "牌表裡沒有：Treasure token" in check_proposal({**GOOD, "hand": ["Treasure token"]}, DECK, TOKENS)[1]


@feature("cli.cheatsheet")
def test_stray_words_between_card_names_are_dropped_but_typos_are_not():
    c, problem = check_proposal({**GOOD, "battlefield": ["Mountain", "打出的牌", "使える"]}, DECK)
    assert problem is None and c.me["battlefield"] == ["Mountain"]
    assert "Mountian" in check_proposal({**GOOD, "battlefield": ["Mountian"]}, DECK)[1]


def test_deck_tokens_come_from_the_card_scripts(tmp_path):
    from deckanvil.forge import deck_tokens

    cards, scripts = tmp_path / "forge/res/cardsfolder/b", tmp_path / "forge/res/tokenscripts"
    cards.mkdir(parents=True)
    scripts.mkdir()
    (cards / "boggarts_feast_boggarts_end.txt").write_text(
        "Name:Boggart's Feast\nSVar:T:DB$ Token | TokenScript$ goblin,treasure | TokenOwner$ You\n", encoding="utf-8")
    (cards / "boggarts_feast_day.txt").write_text(
        "Name:Boggart's Feast Day\nSVar:T:DB$ Token | TokenScript$ food\n", encoding="utf-8")
    for s, n in (("goblin", "Goblin Token"), ("treasure", "Treasure Token"), ("food", "Food Token")):
        (scripts / f"{s}.txt").write_text(f"Name:{n}\n", encoding="utf-8")
    env = ForgeEnv(tmp_path / "forge", tmp_path / "user")
    assert deck_tokens(env, ["Boggart's Feast // Boggart's End", "Mountain"]) == {
        "Goblin Token": "goblin", "Treasure Token": "treasure"}


def _entry(name: str, steps: int) -> dict:
    return {"name": name, "start": {"hand": ["Lightning Bolt"]}, "how": "Bolt 打對手",
            "played": [f"Lightning Bolt（付 [{i}] Mountain R）→ 對手" for i in range(steps)],
            "claims": [{"type": "opp_life_lost", "observed": 3}]}


@feature("cli.cheatsheet")
def test_sheet_length_follows_the_model():
    """放得下寫每一步；放不下改用一句話的打法；再放不下從後面整條拿掉並註明。"""
    entries = [_entry(f"組合{i}", 30) for i in range(5)]
    full, short = render(entries), render(entries, short=True)
    assert cheatsheet.fit(entries, None) == (full, "full") and cheatsheet.fit(entries, 100_000) == (full, "full")
    assert cheatsheet.fit(entries, 1000) == (short, "short") and "打法：Bolt 打對手" in short
    text, length = cheatsheet.fit(entries, 150)
    assert length == "cut" and "組合0" in text and "組合4" not in text and "context 放不下" in text
    assert cheatsheet.fit([], 100) == ("", "full")


@feature("cli.cheatsheet")
def test_sheet_for_a_small_model_is_shorter_and_keeps_the_full_text(proj, monkeypatch):
    monkeypatch.setattr(FirstAction, "room", 40, raising=False)
    state, _, log = sheet(proj, [GOOD])
    assert state["length"] == "cut" and state["room"] == 40 and len(state["text"]) < len(state["full_text"])
    assert state["full_text"] == render(state["combos"]) and any("放不進" in x for x in log)


@feature("cli.cheatsheet")
def test_truncated_or_empty_answer_tells_the_model_why(proj):
    """被截斷的那次要它寫短一點；重寫沒過的提案時讀不出來，也一樣附原因。"""
    replies = [{"text": '{"combos": [', "truncated": True}, {"text": json.dumps({"combos": [TOO_MUCH]})},
               {"text": ""}, {"text": json.dumps({"combos": [GOOD]})}]
    asked = []

    def ask(system, user):
        asked.append(user)
        return replies.pop(0)
    state = make_sheet(proj / "deck.txt", ForgeEnv(proj / "forge", proj / "user"), ask, FirstAction, proj / "out",
                       log=lambda x: None)
    assert [e["name"] for e in state["combos"]] == ["打臉"] and len(asked) == 4
    assert asked[1].endswith(cheatsheet.RETRY_SHORTER) and "輸出被截斷" in asked[1]
    assert "上一次的回答" not in asked[2]  # 下一題不帶前一題的錯誤
    assert asked[3].startswith(asked[2]) and "沒有寫出任何內容" in asked[3]
    saved = json.loads((proj / "out" / "asks.json").read_text(encoding="utf-8"))
    assert [a["user"] for a in saved] == asked  # 紀錄存的是真正送出去的


def _objects(schema):
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            yield schema
        for v in schema.values():
            yield from _objects(v)


@feature("cli.cheatsheet")
def test_every_backend_is_held_to_the_proposal_format(monkeypatch):
    """三種後端都用 schema 限制格式；嚴格模式要求欄位都必填、不准多填，用不到的填 null 也讀得懂。"""
    from deckanvil import report

    sent = {}
    for name in ("ollama", "openai", "claude"):
        monkeypatch.setattr(report, f"_run_{name}", lambda *a, _n=name, **kw: sent.update({_n: kw["schema"]}) or {"text": "{}"})
        cheatsheet.profile_ask({"backend": name, "model": "m"})("s", "u")
    assert sent["ollama"] == cheatsheet.PROPOSAL_SCHEMA and sent["openai"] == sent["claude"]
    objects = list(_objects(sent["openai"]))
    assert len(objects) == 3 and all(o["additionalProperties"] is False and o["required"] == list(o["properties"]) for o in objects)
    claim = {"type": "opp_life_lost", "at_least": 3, "name": None, "counter": None}
    made, why = cheatsheet.check_proposal({**GOOD, "graveyard": [], "claims": [claim]}, {"Lightning Bolt": 4, "Mountain": 20})
    assert why is None and "name" not in made.claims[0]
