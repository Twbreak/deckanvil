"""開局前的小抄 deckanvil cheatsheet：讀牌整理、靜態檢查（牌面原文）、Forge 驗證「誰帶動誰」、重讀一次、小抄文字。

不開 Forge、不呼叫模型：Forge 用 tests/fake_scenario.py，模型的回答是寫好的。真的 Forge 見 test_synergy_forge.py。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from deckanvil import cheatsheet, cli, combo, schemas
from deckanvil.cheatsheet import Cards, SheetError, check_avoid, check_link, check_roles, make_sheet, parse_notes, render
from deckanvil.forge import ForgeEnv
from deckanvil.pilot.backends import Backend, Decision
from featuremark import feature

FAKE = [sys.executable, str(Path(__file__).with_name("fake_scenario.py"))]
WATCH = "Whenever you cast a spell, this creature gets excited."
GOOD = {"from": "Lightning Bolt", "to": "Storm Watcher", "effect": "打出咒語，Watcher 就觸發",
        "from_quote": "deals 3 damage", "to_quote": WATCH}
NO_REACTION = {"from": "Lightning Bolt", "to": "Trigger Bolt", "effect": "兩張都打臉", "from_quote": "deals 3 damage",
               "to_quote": "deals 3 damage"}
BAD_QUOTE = {**GOOD, "to_quote": "Whenever a creature dies, draw a card."}
NOT_IN_DECK = {**GOOD, "from": "Black Lotus"}
ROLES = [{"role": "起頭", "does": "便宜咒語", "cards": ["Lightning Bolt", "trigger bolt", "Black Lotus"]}]
AVOID = [{"card": "Storm Watcher", "text": "不要先打咒語再放它", "quote": WATCH},
         {"card": "Lightning Bolt", "text": "不要留著", "quote": "draw a card"}]


def notes(*links, **more) -> dict:
    """模型的回答：每條串聯寫成「在等的牌，和餵它的牌」。"""
    return {"plan": "一直打便宜的咒語", "roles": ROLES, "avoid": AVOID, "links": [
        {"card": x["to"], "waits_quote": x["to_quote"],
         "fed_by": [{"card": x["from"], "quote": x["from_quote"], "effect": x["effect"]}]} for x in links], **more}


class Pilot(Backend):
    """對局時要用小抄的駕駛：只拿它的設定和指示放得下多少，不會請它打牌。"""

    name = "first"
    model = "fake-model"

    def decide(self, req: dict) -> Decision:
        raise AssertionError("驗證串聯不應該問模型怎麼打")


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setattr(combo, "open_runner", lambda env, cards, out, **kw: combo.Runner(FAKE, tmp_path, out / "forge.log"))
    monkeypatch.setattr(combo, "_environment", lambda env: None)
    (tmp_path / "deck.txt").write_text("About\nName Burn\n\nDeck\n4 Lightning Bolt\n4 Trigger Bolt\n4 Storm Watcher\n20 Mountain\n",
                                       encoding="utf-8")
    return tmp_path


def sheet(proj: Path, *answers) -> tuple[dict, list[tuple[str, str]], list[str]]:
    asked, log, replies = [], [], list(answers)

    def ask(system: str, user: str, schema: dict) -> dict:
        assert schema["properties"]["avoid"]["items"]["properties"]["card"]["enum"] == ["Lightning Bolt", "Trigger Bolt", "Storm Watcher"]
        asked.append((system, user))
        a = replies.pop(0)
        return a if isinstance(a, dict) and "text" in a else {"text": a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)}
    state = make_sheet(proj / "deck.txt", ForgeEnv(proj / "forge", proj / "user"), ask, Pilot, proj / "out", log=log.append)
    return state, asked, log


def pairs(state: dict) -> list[tuple[str, str, bool]]:
    return [(x["from"], x["to"], x["verified"]) for x in state["links"]]


@feature("cli.cheatsheet")
def test_sheet_says_how_the_cards_work_together(proj):
    state, asked, _ = sheet(proj, notes(GOOD))
    assert pairs(state) == [("Lightning Bolt", "Storm Watcher", True)] and len(asked) == 1  # 都沒問題就不重問
    link = state["links"][0]
    assert link["evidence"]["kind"] == "trigger" and link["seen"] == f"Storm Watcher 觸發：{WATCH}"  # Forge 看到的，不是模型說的
    assert link["evidence"]["played"][0].startswith("Lightning Bolt → ")
    # 牌表裡沒有的牌、牌面上沒有的根據都拿掉，記下原因
    assert state["roles"] == [{"role": "起頭", "does": "便宜咒語", "cards": ["Lightning Bolt", "Trigger Bolt"]}]
    assert [a["card"] for a in state["avoid"]] == ["Storm Watcher"]
    assert [(r["kind"], r["detail"]) for r in state["rejected"]] == [
        ("role", "牌表裡沒有：Black Lotus"), ("avoid", "Lightning Bolt 的牌面上沒有這句話：'draw a card'")]
    # 模型看到的是 Forge 的牌表
    assert "- 4 Lightning Bolt {R} — Instant — deals 3 damage" in asked[0][1]
    text = state["text"]
    for part in ("主軸：一直打便宜的咒語", "- 起頭（便宜咒語）：Lightning Bolt、Trigger Bolt", "- Lightning Bolt → Storm Watcher：打出咒語",
                 f"Storm Watcher：「{WATCH}」", "不要做的事：\n- Storm Watcher：不要先打咒語再放它"):
        assert part in text
    saved = cheatsheet.read_sheet(proj / "out" / "cheatsheet.json")
    assert saved["schema"] == schemas.CHEATSHEET and saved["deck"]["name"] == "Burn" and saved["pilot"]["model"] == "fake-model"
    assert (proj / "out" / "cheatsheet.txt").read_text(encoding="utf-8").strip() == text


@feature("cli.cheatsheet")
def test_links_with_problems_are_read_again_once(proj):
    state, asked, _ = sheet(proj, notes(GOOD, BAD_QUOTE, NOT_IN_DECK, NO_REACTION), notes(NO_REACTION, NOT_IN_DECK))
    assert len(asked) == 2
    again = asked[1][1]
    assert "Storm Watcher 的牌面上沒有這句話：'Whenever a creature dies, draw a card.'" in again
    assert "牌表裡沒有：'Black Lotus'" in again and "沒看到 Trigger Bolt 因為 Lightning Bolt 而發生引用的那件事" in again
    assert "- 4 Lightning Bolt {R}" in again and GOOD["effect"] in again
    # 重讀後還是認為成立的留著，標成還沒驗證；牌名錯的丟掉。沒看到反應不代表是錯的
    assert pairs(state) == [("Lightning Bolt", "Storm Watcher", True), ("Lightning Bolt", "Trigger Bolt", False)]
    assert [(r["round"], r["stage"]) for r in state["rejected"] if r["kind"] == "link"] == [
        (1, "static"), (1, "static"), (1, "forge"), (2, "static")]
    sure, maybe = state["text"].split("可能也有帶動，但引擎裡沒試出來")
    assert "→ Storm Watcher" in sure and "→ Trigger Bolt" in maybe and "→ Trigger Bolt" not in sure

    # 重讀後拿掉的就不寫
    state, _, _ = sheet(proj, notes(GOOD, NO_REACTION), notes())
    assert pairs(state) == [("Lightning Bolt", "Storm Watcher", True)]
    # 重讀的回答壞掉：不影響已經確認的，沒看到反應的留著當成還沒驗證
    state, _, log = sheet(proj, notes(GOOD, NO_REACTION), "抱歉我不知道", "還是不知道")
    assert pairs(state)[1] == ("Lightning Bolt", "Trigger Bolt", False) and any("重讀沒有成功" in x for x in log)


@feature("cli.cheatsheet")
def test_direction_follows_what_forge_saw(proj):
    """方向寫反的照 Forge 看到的改過來，引用跟著換；改完跟別條重複的只留一條。"""
    back = {"from": "Storm Watcher", "to": "Lightning Bolt", "effect": "一起用", "from_quote": WATCH, "to_quote": "deals 3 damage"}
    state, asked, _ = sheet(proj, notes(back, GOOD))
    assert pairs(state) == [("Lightning Bolt", "Storm Watcher", True)] and len(asked) == 1
    assert state["links"][0]["flipped"] and state["links"][0]["to_quote"] == WATCH


@feature("cli.cheatsheet")
def test_a_different_reaction_does_not_confirm_the_claim(proj):
    """Forge 看到 B 有反應，但不是模型引用的那一句：模型的說法算還沒驗證，看到的另外記一條。"""
    wrong = {**GOOD, "to_quote": "Flying", "effect": "讓它飛起來"}
    state, asked, _ = sheet(proj, notes(wrong), notes(wrong))
    assert "看到的是別的：Storm Watcher 觸發：" + WATCH in asked[1][1]
    assert [(x["by"], x["verified"], x["to_quote"]) for x in state["links"]] == [("forge", True, WATCH), ("model", False, "Flying")]
    sure, maybe = state["text"].split("可能也有帶動，但引擎裡沒試出來")
    assert "讓它飛起來" in maybe and "讓它飛起來" not in sure and f"Storm Watcher 觸發：{WATCH}" in sure


@feature("cli.cheatsheet")
@pytest.mark.parametrize("reopens", [True, False])
def test_forge_trouble_keeps_the_link_unverified_and_the_sheet_is_written(proj, monkeypatch, reopens):
    """驗證到一半 Forge 壞了：那一條留著當還沒驗證，重開後接著驗；重開不了就剩下的都還沒驗證。小抄照樣寫出來。"""
    (proj / "deck.txt").write_text("Deck\n4 Crash Bolt\n4 Lightning Bolt\n4 Trigger Bolt\n4 Storm Watcher\n20 Mountain\n", encoding="utf-8")
    opened = []

    def open_runner(env, cards, out, **kw):
        opened.append(out)
        if len(opened) > 1 and not reopens:
            raise combo.TrialError("Forge 沒有連回來")
        return combo.Runner(FAKE, proj, out / "forge.log")

    monkeypatch.setattr(combo, "open_runner", open_runner)
    asked = []
    state = make_sheet(proj / "deck.txt", ForgeEnv(proj / "forge", proj / "user"),
                       lambda *a: asked.append(a) or {"text": json.dumps(notes({**GOOD, "from": "Crash Bolt"}, GOOD), ensure_ascii=False)},
                       Pilot, proj / "out", log=lambda s: None)
    assert sorted(pairs(state)) == [("Crash Bolt", "Storm Watcher", False), ("Lightning Bolt", "Storm Watcher", reopens)]
    broken = next(x for x in state["links"] if x["from"] == "Crash Bolt")
    assert "行程結束" in broken["error"] and len(opened) == 2
    assert len(asked) == 1  # 不是模型的錯，不請它重讀
    assert "Crash Bolt → Storm Watcher" in state["text"].split("可能也有帶動")[1]
    assert cheatsheet.read_sheet(proj / "out" / "cheatsheet.json") == state


@feature("cli.cheatsheet")
def test_empty_sheet_and_unusable_answer(proj):
    empty = {"plan": "", "roles": [], "links": [], "avoid": []}
    state, asked, _ = sheet(proj, empty)
    assert state["links"] == [] and state["text"] == "" and len(asked) == 1
    # 回答讀不出來就再問一次；兩次都不行才放棄，原文留在 asks.json
    state, asked, log = sheet(proj, '{"links": [{"from": "被截斷', notes(GOOD))
    assert len(state["links"]) == 1 and len(asked) == 2 and any("再問一次" in x for x in log)
    first, second = (user for _, user in asked)  # 第二次是同一題，加上錯在哪
    assert second.startswith(first) and "被截斷" in second[len(first):] and cheatsheet.RETRY in second
    with pytest.raises(SheetError, match="asks.json"):
        sheet(proj, "我覺得這副牌沒有串聯", "還是沒有")
    saved = json.loads((proj / "out" / "asks.json").read_text(encoding="utf-8"))
    assert [a["response"] for a in saved] == ["我覺得這副牌沒有串聯", "還是沒有"]


CARDS = Cards([{"name": "Lightning Bolt", "count": 4, "text": "Lightning Bolt deals 3 damage to any target."},
               {"name": "Storm Watcher", "count": 4, "text": "Flying\nWhenever you cast a spell — even a small one — draw a card. You lose 1 life."}])
LINK = {"from": "Lightning Bolt", "to": "Storm Watcher", "effect": "打咒語就抽牌", "from_quote": "deals 3 damage",
        "to_quote": "Whenever you cast a spell - even a small one - draw a card."}


@pytest.mark.parametrize("change, message", [
    ({"from": "Black Lotus"}, "牌表裡沒有：'Black Lotus'"),
    ({"to": None}, "牌表裡沒有"),
    ({"to": "lightning bolt"}, "兩張不同的牌"),
    ({"effect": " "}, "沒有 effect"),
    ({"to_quote": "Whenever a creature dies, you gain 2 life."}, "Storm Watcher 的牌面上沒有這句話"),
    ({"from_quote": ""}, "Lightning Bolt 的牌面上沒有這句話"),
])
def test_static_check_says_what_is_wrong(change, message):
    link, problem = check_link({**LINK, **change}, CARDS)
    assert link is None and message in problem


def test_quotes_must_come_from_the_card():
    """大小寫、破折號、引號的寫法不算錯；抄錯一兩個字換成牌面的原文；意思不同的不收。"""
    link, problem = check_link(LINK, CARDS)
    assert problem is None and link["from_quote"] == "Lightning Bolt deals 3 damage to any target."  # 只抄半句的補成整句
    assert CARDS.quote("Storm Watcher", "Whenever you cast a spel — even a small one — draw a card.") == \
        "Whenever you cast a spell — even a small one — draw a card."  # 換成牌面的原文
    assert CARDS.quote("Storm Watcher", "Whenever you cast a spell, each opponent mills four cards") is None
    assert check_roles([{"role": "x", "cards": ["Nope"]}, {"role": "", "cards": ["Lightning Bolt"]}], CARDS)[0] == []
    assert check_avoid([{"card": "Storm Watcher", "text": "別亂抽", "quote": "You lose 1 life."}], CARDS)[1] == []


def test_parse_notes_tolerates_wrapping_text_and_missing_parts():
    got = parse_notes('好的：\n```json\n{"links": [{"card": "a", "waits_quote": "w", "fed_by": [{"card": "b"}, {"card": "a"}, "壞的"]}, '
                      '"壞的", {"card": "c"}], "roles": null}\n```')
    # 一張在等的牌配上每一張餵它的牌，各是一條；自己餵自己的不算
    assert got == {"plan": "", "roles": [], "avoid": [],
                   "links": [{"from": "b", "to": "a", "effect": None, "from_quote": None, "to_quote": "w"}]}


@feature("cli.cheatsheet")
def test_cli(proj, monkeypatch, capsys):
    forge = proj / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    monkeypatch.chdir(proj)
    (proj / "pilot.json").write_text(json.dumps({"backend": "ollama", "model": "fake-model"}), encoding="utf-8")
    systems = []
    monkeypatch.setattr(cheatsheet, "profile_ask", lambda profile: lambda system, user, schema: systems.append(system) or {
        "text": json.dumps(notes(GOOD, NOT_IN_DECK), ensure_ascii=False)})
    monkeypatch.setattr("deckanvil.rollout.make_backend", lambda profile: Pilot())
    assert cli.main(["cheatsheet", "deck.txt", "--pilot", "pilot.json", "--forge-dir", "forge", "--max-links", "1"]) == 0
    text = capsys.readouterr().out
    assert "Lightning Bolt → Storm Watcher" in text and "Forge 確認 1 條，還沒驗證 0 條" in text
    assert len(systems) == 1 and "最多 1 張" in systems[0]  # 超過 --max-links 的不看
    assert (proj / "results" / "cheatsheet-deck-fake-model" / "cheatsheet.json").is_file()
    assert cli.main(["cheatsheet", "nope.txt", "--pilot", "pilot.json", "--forge-dir", "forge"]) == 2
    assert "找不到牌表" in capsys.readouterr().err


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


def _notes(n: int) -> dict:
    link = {"effect": "打出咒語就觸發", "from_quote": "deals 3 damage " * 8, "to_quote": WATCH * 3}
    return {"plan": "打咒語", "roles": [], "avoid": [],
            "links": [{**link, "from": f"牌{i}", "to": "Storm Watcher", "verified": i != 0, "by": "model", "seen": "多一種打法",
                       "evidence": {"kind": "usable"}} for i in range(n)]}


@feature("cli.cheatsheet")
def test_sheet_length_follows_the_model():
    """放得下附牌面原文；放不下不附；再放不下先拿掉還沒驗證的，再從後面整條拿掉並註明。"""
    full, short = render(_notes(6)), render(_notes(6), short=True)
    assert cheatsheet.fit(_notes(6), None) == (full, "full") and cheatsheet.fit(_notes(6), 100_000) == (full, "full")
    assert "「" in full and full.count("引擎看到：多一種打法") == 5 and "「" not in short and all(f"牌{i} →" in short for i in range(6))
    room = cheatsheet.estimate_tokens(short)
    assert cheatsheet.fit(_notes(6), room) == (short, "short")
    text, length = cheatsheet.fit(_notes(6), room - 20)
    assert length == "cut" and "牌1 →" in text and "牌0 →" not in text and "context 放不下" in text
    assert cheatsheet.fit({"plan": "", "roles": [], "links": [], "avoid": []}, 100) == ("", "full")


@feature("cli.cheatsheet")
def test_sheet_for_a_small_model_is_shorter_and_keeps_the_full_text(proj, monkeypatch):
    monkeypatch.setattr(Pilot, "room", 40)
    state, _, log = sheet(proj, notes(GOOD))
    assert state["length"] == "cut" and state["room"] == 40 and len(state["text"]) < len(state["full_text"])
    assert state["full_text"] == render(state) and any("放不進" in x for x in log)


@feature("cli.cheatsheet")
def test_truncated_or_empty_answer_tells_the_model_why(proj):
    """被截斷的那次要它寫短一點；重讀時的回答讀不出來，也一樣附原因。"""
    state, asked, _ = sheet(proj, {"text": '{"links": [', "truncated": True}, notes(BAD_QUOTE), {"text": ""}, notes(GOOD))
    users = [user for _, user in asked]
    assert len(state["links"]) == 1 and len(users) == 4
    assert users[1].endswith(cheatsheet.RETRY_SHORTER) and "輸出被截斷" in users[1]
    assert "上一次的回答" not in users[2]  # 下一題不帶前一題的錯誤
    assert users[3].startswith(users[2]) and "沒有寫出任何內容" in users[3]
    saved = json.loads((proj / "out" / "asks.json").read_text(encoding="utf-8"))
    assert [a["user"] for a in saved] == users  # 紀錄存的是真正送出去的


def _objects(schema):
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            yield schema
        for v in schema.values():
            yield from _objects(v)


@feature("cli.cheatsheet")
def test_every_backend_is_held_to_the_answer_format(monkeypatch):
    """三種後端都用同一份 schema 限制格式；嚴格模式要求欄位都必填、不准多填。"""
    from deckanvil import report

    sent, schema = {}, cheatsheet.notes_schema(["Lightning Bolt"])
    for name in ("ollama", "openai", "claude"):
        monkeypatch.setattr(report, f"_run_{name}", lambda *a, _n=name, **kw: sent.update({_n: kw["schema"]}) or {"text": "{}"})
        cheatsheet.profile_ask({"backend": name, "model": "m"})("s", "u", schema)
    assert sent == {"ollama": schema, "openai": schema, "claude": schema}
    objects = list(_objects(schema))
    assert len(objects) == 5 and all(o["additionalProperties"] is False and o["required"] == list(o["properties"]) for o in objects)


@feature("cli.cheatsheet")
def test_answer_room_is_what_the_prompt_leaves(monkeypatch):
    """留給回答的長度照這一題的 prompt 算：prompt 加回答不能超過 context（vLLM 會回 400）；放不下就說清楚，不送出去。"""
    from deckanvil import report
    from deckanvil.pilot import openai_compat

    sent, served = [], {}
    for name in ("ollama", "openai"):
        monkeypatch.setattr(report, f"_run_{name}", lambda *a, _n=name, **kw: sent.append((_n, kw["max_tokens"])) or {"text": "{}"})
    monkeypatch.setattr(openai_compat, "list_models", lambda url: {"ok": True, "models": [{"id": "m", **served}]})
    size = lambda *texts: sum(cheatsheet.estimate_tokens(t) for t in texts)  # noqa: E731
    system, long = "系統" * 100, "Whenever you cast a spell, draw a card. " * 700
    assert 8000 < size(system, long) < 9500

    def ask(backend, user, **profile):
        cheatsheet.profile_ask({"backend": backend, "model": "m", "base_url": "http://x/v1", **profile})(system, user, {})
        return sent.pop()[1]

    for backend in ("ollama", "openai"):
        room = ask(backend, long, num_ctx=16384)
        assert 4096 < room <= 16384 - size(system, long)
        assert ask(backend, "短的", num_ctx=16384) > room and ask(backend, long, num_ctx=32768) > 16384
    # 伺服器有說自己的 context 多長就用它的（跟打牌時一樣），比設定裡填的準
    served["max_model_len"] = 12000
    assert ask("openai", long, num_ctx=32768) <= 12000 - size(system, long)
    served["max_model_len"] = 8192
    with pytest.raises(SheetError, match="8,192.*放不下|放不下.*8,192"):
        ask("openai", long, num_ctx=32768)
    with pytest.raises(SheetError, match="放不下"):
        ask("ollama", long * 2, num_ctx=16384)
    assert sent == []


def test_summary_tool_reads_the_current_format(proj, tmp_path):
    """tools/cheatsheet_summary.py：統計每次小抄確認、還沒驗證、拿掉的串聯和原因；舊格式、寫不出來的也列出來。"""
    spec = importlib.util.spec_from_file_location("cheatsheet_summary", Path(__file__).resolve().parents[1] / "tools" / "cheatsheet_summary.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    runs = tmp_path / "runs"
    runs.mkdir()
    wrong = {**GOOD, "to_quote": "Flying", "effect": "讓它飛起來"}
    sheet(proj, notes(GOOD, wrong, BAD_QUOTE, NO_REACTION), notes(NO_REACTION, NOT_IN_DECK))
    (proj / "out").rename(runs / "a")
    for name, file, text in (("b", "asks.json", "[{}, {}]"), ("c", "cheatsheet.json", '{"schema": "deckanvil-cheatsheet/1"}')):
        (runs / name).mkdir()
        (runs / name / file).write_text(text, encoding="utf-8")
    a, b, c = rows = [tool.one(runs / n) for n in "abc"]
    assert (a["confirmed"], a["seen_by_forge"], a["unverified"], a["round2"]) == (1, 0, 1, 1)
    assert a["static"] == 2 and a["forge"] == 2 and a["errors"] == 0  # 第一輪的引用不對、第二輪的牌名不對；第一輪兩條沒看到反應
    assert a["reasons"] == {"牌面上沒有這句話": 2, "牌表裡沒有": 2, "Forge 沒看到引用的反應": 2}
    assert not b["ok"] and not c["ok"] and b["asks"] == 2
    text = tool.table(rows)
    assert "Lightning Bolt → Storm Watcher" in text and "舊格式" in text and "寫不出小抄" in text
