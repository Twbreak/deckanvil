"""自己打（對打頁的「我自己」）：牌桌、提示、問題、接回、投降、中止、打完。

不開 Forge：FakeTable 代替 record_games，用跟 Java 一樣的 socket 連進 PlaySession，照劇本送畫面、記下玩家的動作。
真的跟 Forge 打是清單上的手動項目（play.forge）。
"""

from __future__ import annotations

import json
import queue
import re
import socket
import threading
import time
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from deckanvil.viewer.forgeai import ForgeAi

from conftest import LOG_RUN, Held, Site, add_forge_styles, open_tab, wait_js
from deckanvil.viewer import server as viewer_server
from featuremark import feature
from test_e2e_battle import FakeForge, open_battle

ME, OPP = "Ai(1)-Test Red", "Ai(2)-Test Blue"
PRIORITY = f"Priority: {ME}\nTurn: 3 ({ME})\nPhase: Main, precombat\nStack: Empty"
MAGE = {"id": 10, "name": "Soul-Scar Mage", "power": 1, "toughness": 2}
SCHOLAR = {"id": 21, "name": "Tolarian Scholar", "power": 2, "toughness": 3}


def state(**kw) -> dict:
    s = {"turn": 3, "active": "you", "phase": "MAIN1", "stack": [],
         "you": {"ref": "p0", "life": 18, "poison": 0, "library": 50, "mana_pool": "", "graveyard": [], "exile": [],
                 "hand": [{"id": 11, "name": "Lightning Strike"}, {"id": 12, "name": "Mountain"}]},
         "opponent": {"ref": "p1", "life": 20, "poison": 0, "library": 49, "hand_count": 6, "exile": [],
                      "graveyard": [{"id": 22, "name": "Opt"}]},
         "battlefield": {"you": [{"id": 1, "name": "Mountain"}, MAGE], "opponent": [{"id": 20, "name": "Island"}, SCHOLAR]}}
    return {**s, **kw}


class FakeTable(FakeForge):
    """真人對打時由測試扮演 Forge；其他時候跟 FakeForge 一樣。"""

    def __init__(self, site: Site):
        super().__init__(site)
        self.ready = threading.Event()
        self.over = threading.Event()
        self.got: queue.Queue = queue.Queue()
        self.conn: socket.socket | None = None
        self.session = None  # 伺服器上的這一局（play.PlaySession）
        self.frames = 0  # 送了幾格盤面
        self.out_dir: Path | None = None

    def __call__(self, env, mine, opponent, *, human=None, cancel=None, out_dir, **kw):
        if human is None:
            return super().__call__(env, mine, opponent, cancel=cancel, out_dir=out_dir, **kw)
        self.out_dir = out_dir
        self.session, self.frames = human, 0
        self.over.clear()
        host, port = human.java_args()[1].split(":")
        human.start()
        self.conn = socket.create_connection((host, int(port)))
        threading.Thread(target=self._read, args=(self.conn,), daemon=True).start()
        self.send(type="hello", you="Test Red", opponent="Test Blue", players=[ME, OPP])
        self.ready.set()
        while not self.over.wait(0.05) and not cancel.is_set():
            pass
        self.conn.close()
        self.ready.clear()
        run = super().__call__(env, mine, opponent, cancel=cancel, out_dir=out_dir, **kw)
        meta = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
        pilots = {str(seat): name for seat, name in kw["pilots"].items()}
        (out_dir / "run.json").write_text(json.dumps({**meta, "pilots": pilots}), encoding="utf-8")
        return run

    def _read(self, conn: socket.socket) -> None:
        try:
            for line in conn.makefile("r", encoding="utf-8"):
                self.got.put(json.loads(line))
        except OSError:
            pass

    def send(self, **m) -> None:
        self.conn.sendall((json.dumps(m) + "\n").encode())

    def state(self, log=(), **kw) -> None:
        self.frames += 1
        self.send(type="state", state=state(**kw), log=[{"kind": k, "text": t} for k, t in log], card_texts={})

    def input(self, prompt: str = PRIORITY, **kw) -> None:
        self.send(**{"type": "input", "prompt": prompt, "card": None, "ok": "OK", "cancel": "End Turn", "ok_on": True,
                     "cancel_on": True, "undo": False, "cards": [], "targets": [], "chosen": [], "actionable": [], **kw})

    def ask(self, id: int, title: str, options: list[dict], **kw) -> None:
        self.send(**{"type": "ask", "id": id, "kind": "choose", "title": title, "options": options, "min": 1, "max": 1,
                     "ordered": False, "selected": [], **kw})

    def finish(self, winner: int) -> None:
        self.send(type="game_over", winner=winner, turns=7, steps=16, error=None)
        self.over.set()

    def action(self) -> dict:
        return self.got.get(timeout=8)

    def nothing(self) -> bool:
        return self.got.empty()


@pytest.fixture
def table(site: Site, monkeypatch):
    fake = FakeTable(site)
    monkeypatch.setattr(viewer_server.recorder, "record_games", fake)
    yield fake
    fake.over.set()


def on_server(table: FakeTable) -> None:
    """等伺服器收完目前送出的每一格盤面。"""
    end = time.monotonic() + 8
    while not (got := table.session.view(timeout=0)["frames"]) or got[-1]["n"] < table.frames - 1:
        assert time.monotonic() < end, "伺服器沒有收到全部的盤面"
        time.sleep(0.01)


def sit_down(page: Page, table: FakeTable) -> None:
    """從對打頁開一局，送第一份盤面，輪到我動作。"""
    open_battle(page)
    page.select_option("#battle-mine-pilot", "human")
    page.click("#battle-start")
    expect(page.locator("#play")).to_be_visible()
    assert table.ready.wait(8)
    table.state()
    table.input(actionable=[{"card": 11, "text": "Lightning Strike (11)"}])
    expect(page.locator("#play-prompt")).to_contain_text("輪到你")


def mine(page: Page, card: int):
    return page.locator(f'#play [data-card="{card}"]')


@feature("play.setup", "battle.swap", "battle.pilots")
def test_choosing_myself_limits_the_setup(page: Page, table: FakeTable):
    open_battle(page)
    page.fill("#battle-games", "8")
    page.select_option("#battle-opp-pilot", "claude-sonnet")
    page.select_option("#battle-mine-pilot", "human")
    expect(page.locator("#battle-opp-pilot")).to_have_value("forge")
    expect(page.locator('#battle-opp-pilot option[value="claude-sonnet"]')).to_be_disabled()
    expect(page.locator('#battle-opp-pilot option[value="human"]')).to_have_count(0)
    expect(page.locator("#battle-games")).to_have_value("1")
    expect(page.locator("#battle-games")).to_have_attribute("max", "1")
    expect(page.locator('.bt-chips button[data-games="3"]')).to_be_disabled()
    expect(page.locator("#bt-estimate")).to_have_text("一次打一局")
    expect(page.locator("#battle-pilot-note")).to_contain_text("對手是 Forge AI")

    before = page.input_value("#battle-mine"), page.input_value("#battle-opp")
    page.click("#bt-swap")  # 只換牌組
    assert (page.input_value("#battle-opp"), page.input_value("#battle-mine")) == before
    expect(page.locator("#battle-mine-pilot")).to_have_value("human")

    page.select_option("#battle-mine-pilot", "forge")
    expect(page.locator("#battle-games")).to_have_value("8")
    expect(page.locator('#battle-opp-pilot option[value="claude-sonnet"]')).to_be_enabled()


@feature("play.setup", "battle.forge_level", "battle.forge_style")
def test_play_against_a_forge_level(page: Page, site: Site, table: FakeTable):
    add_forge_styles(site.root, "Default", "Reckless")
    open_battle(page)
    page.select_option("#battle-opp-level", "Hardest")
    page.select_option("#battle-opp-style", "Reckless")
    page.select_option("#battle-mine-pilot", "human")
    expect(page.locator("#battle-mine-ai")).to_be_hidden()  # 自己打沒有難度和風格
    expect(page.locator("#battle-opp-level")).to_have_value("Hardest")  # 不會被換掉
    expect(page.locator("#battle-opp-style")).to_have_value("Reckless")
    expect(page.locator('#battle-opp-pilot option[value="claude-sonnet"]')).to_be_disabled()
    expect(page.locator("#battle-pilot-note")).to_contain_text("對手是 Forge AI（難度：最難）")
    page.click("#battle-start")
    expect(page.locator("#play")).to_be_visible()
    assert table.ready.wait(8)
    table.state()
    table.finish(winner=0)
    expect(page.locator("#play-again")).to_be_visible()
    assert table.extra[-1]["forge_ai"] == {1: ForgeAi("Hardest", "Reckless")}
    meta = json.loads((table.out_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["pilots"] == {"0": "我自己", "1": "Forge AI・最難・莽撞"}


@feature("play.setup")
def test_start_opens_the_table_and_only_one_game_at_a_time(page: Page, site: Site, table: FakeTable):
    sit_down(page, table)
    expect(page.locator("#tab-battle > .bt")).to_be_hidden()
    body = {"mine": "decks/red.txt", "opponent": "decks/blue.txt", "games": 1, "mine_pilot": "human"}
    r = page.request.post(site.url + "api/battles", data=body)
    assert r.status == 409 and "還有一局沒打完" in r.json()["detail"]


@feature("play.table")
def test_table_shows_the_game_and_sends_clicks(page: Page, table: FakeTable):
    sit_down(page, table)
    opp, me = page.locator("#play-board .side-opp"), page.locator("#play-mine")
    expect(page.locator("#play-opp")).to_contain_text("♥ 20")
    expect(page.locator("#play-opp")).to_contain_text("手牌 6")
    expect(me).to_contain_text("♥ 18")
    expect(me.locator(".card")).to_have_count(2)
    expect(opp.locator(".card")).to_have_count(2)  # 只有戰場上的；手牌只有張數
    expect(mine(page, 11)).to_have_class(re.compile(r"\bcan\b"))

    mine(page, 11).hover()
    expect(page.locator("#play-detail")).to_contain_text("Lightning Strike deals 3 damage")
    mine(page, 11).click()
    assert table.action() == {"type": "card", "id": 11}
    table.send(type="note", kind="bad", title="", text="")
    expect(page.locator("#play-prompt")).to_contain_text("現在不能這樣用「Lightning Strike」")

    # 指定目標：牌、玩家、堆疊上的咒語
    table.state(stack=[{"id": 77, "source": 30, "name": "Counterspell", "controller": "opponent", "text": "Counter"}])
    table.input("Lightning Strike (11) - x\n\nSelect any target", cancel="Cancel", ok_on=False, chosen=[{"card": 10, "text": "x"}],
                targets=[{"card": 21, "text": "x"}, {"player": "p1", "text": "x"}, {"stack": 77, "text": "x"}])
    expect(page.locator("#play .card.target")).to_have_count(1)
    expect(page.locator("#play .card.chosen")).to_have_count(1)
    mine(page, 21).click()
    assert table.action() == {"type": "card", "id": 21}
    page.click('#play [data-player="p1"].target')
    assert table.action() == {"type": "player", "ref": "p1"}
    page.click('#play [data-stack="77"].target')
    assert table.action() == {"type": "stack", "id": 77}

    page.click('[data-pile="1-graveyard"]')
    expect(page.locator("#play-pile")).to_contain_text("對手墳墓場（1）")
    mine(page, 22).click()
    assert table.action() == {"type": "card", "id": 22}
    page.click("#play-pile h3 button")
    expect(page.locator("#play-pile")).to_be_hidden()


MANA = {"code": "mana", "need": 1}
WHY = [  # Java 送的原因 → 網頁寫的句子
    ([{"code": "turn"}], "現在不是你的回合，只能在自己的主階段施放"),
    ([{"code": "turn", "land": True}], "現在不是你的回合，只能在自己的主階段使用地"),
    ([{"code": "phase"}], "現在不是主階段，只能在自己的主階段施放"),
    ([{"code": "phase", "land": True}], "現在不是主階段，只能在自己的主階段使用地"),
    ([{"code": "stack"}], "堆疊上還有東西，結算完才能施放"),
    ([{"code": "stack", "land": True}], "堆疊上還有東西，結算完才能使用地"),
    ([{"code": "land_used", "n": 1, "land": True}], "這回合已經使用過地"),
    ([{"code": "land_used", "n": 2, "land": True}], "這回合已經使用過 2 張地"),
    ([{"code": "mana"}], "法術力不夠"),
    ([{"code": "mana", "need": 2}], "法術力不夠，還差 2 點"),
    ([{**MANA, "colors": {"R": 1}}], "法術力不夠，還差 1 點紅色"),
    ([{"code": "mana", "need": 3, "colors": {"W": 1, "U": 1}}], "法術力不夠，還差 3 點，其中要有 1 點白色、1 點藍色"),
    ([{"code": "mana", "need": 2, "mixed": True}], "法術力不夠，還差 2 點，顏色也湊不齊"),
    ([{**MANA, "enough": True, "colors": {"C": 1}}], "法術力的顏色不對，還缺 1 點無色"),
    ([{**MANA, "enough": True, "mixed": True}], "法術力夠多，但顏色湊不齊"),
    ([{"code": "target"}], "沒有可以選的目標"),
    ([{"code": "forbidden", "by": "Counterspell"}], "「Counterspell」的效果不讓你施放"),
    ([{"code": "forbidden"}], "有效果不讓你施放"),
    ([{"code": "forbidden", "land": True}], "有效果不讓你使用地"),
    ([{"code": "condition"}], "還沒達到牌上寫的施放條件"),
    ([{"code": "cost", "part": "sacrifice"}], "沒有東西可以犧牲來付額外費用"),
    ([{"code": "cost", "part": "discard"}], "手牌不夠棄來付額外費用"),
    ([{"code": "cost", "part": "life"}], "生命不夠付額外費用"),
    ([{"code": "cost", "part": None}], "付不起額外費用"),
    ([{"code": "legendary"}], "要操控傳奇生物或傳奇鵬洛客才能施放"),
    ([{"code": "split_second"}], "堆疊上有轉瞬的咒語，結算完才能施放"),
    ([{"code": "no_cost"}], "沒有法術力費用，不能直接施放"),
    ([{**MANA, "face": "Opt"}, {"code": "target", "face": "Counterspell"}], "「Opt」法術力不夠，還差 1 點；「Counterspell」沒有可以選的目標"),
]


@feature("play.why")
def test_says_why_a_card_cannot_be_used(page: Page, table: FakeTable):
    sit_down(page, table)
    prompt, detail = page.locator("#play-prompt"), page.locator("#play-detail .why")
    for why, text in WHY:
        table.input(why={"12": why})
        mine(page, 11).hover()
        mine(page, 12).hover()  # 不用點，旁邊就寫了
        expect(detail).to_have_text("現在不能用：" + text)
        mine(page, 12).click()  # 照樣送出去，由 Forge 決定；它沒說不行也要說原因
        assert table.action() == {"type": "card", "id": 12}
        expect(prompt).to_have_text("「Mountain」現在不能用：" + text)
    table.send(type="note", kind="bad", title="", text="")  # Forge 也說不行：還是說原因
    page.wait_for_timeout(300)
    expect(prompt).to_have_text("「Mountain」現在不能用：" + text)


@feature("play.why")
def test_no_reason_means_the_old_message(page: Page, table: FakeTable):
    """不知道原因、能用的牌：跟以前一樣。原因跟著盤面更新，不會留著舊的。"""
    sit_down(page, table)
    prompt, detail = page.locator("#play-prompt"), page.locator("#play-detail .why")
    for why in ({}, {"12": [{"code": "沒聽過的"}]}):
        table.input(actionable=[{"card": 11, "text": "x"}], why=why)
        for card, name in ((12, "Mountain"), (11, "Lightning Strike")):
            mine(page, card).hover()
            expect(page.locator("#play-detail h3")).to_have_text(name)
            expect(detail).to_be_hidden()
            mine(page, card).click()
            assert table.action() == {"type": "card", "id": card}
            expect(prompt).not_to_contain_text("現在不能")
            table.send(type="note", kind="bad", title="", text="")
            expect(prompt).to_have_text(f"現在不能這樣用「{name}」")

    mine(page, 12).hover()
    table.input(why={"12": [{"code": "stack", "land": True}]})
    expect(detail).to_have_text("現在不能用：堆疊上還有東西，結算完才能使用地")
    table.input(actionable=[{"card": 12, "text": "x"}], why={})
    expect(detail).to_be_hidden()


@feature("play.why")
def test_says_why_a_target_cannot_be_chosen(page: Page, table: FakeTable):
    sit_down(page, table)
    table.input("Lightning Strike (11) - x\n\nSelect target creature", cancel="Cancel", ok_on=False, cards=[{"card": 10, "text": "x"}], why={})
    prompt, name = page.locator("#play-prompt"), "「Tolarian Scholar」"
    expect(prompt).to_have_text("點選目標生物")
    for why, text in (
        ({"code": "type", "types": ["Artifact", "Enchantment"]}, f"不能選{name}：只能選神器或結界"),
        ({"code": "type", "types": ["Any"]}, f"不能選{name}：只能選生物、鵬洛客、戰役或玩家"),
        ({"code": "prop", "props": ["YouCtrl"]}, f"不能選{name}：只能選由你操控的"),
        ({"code": "prop", "props": ["nonBlue"]}, f"不能選{name}：只能選不是藍色的"),
        ({"code": "prop", "props": ["nonCreature"]}, f"不能選{name}：只能選不是生物的"),
        ({"code": "prop", "props": ["powerGE4"]}, f"不能選{name}：只能選力量 4 以上的"),
        ({"code": "prop", "props": ["attacking", "blocking"]}, f"不能選{name}：只能選正在攻擊的或正在阻擋的"),
        ({"code": "prop", "props": ["wasDealtDamageThisTurn"]}, f"{name}不能當這個的目標"),  # 沒有翻譯的條件
        ({"code": "zone", "zones": ["Graveyard"]}, f"不能選{name}：只能選墳墓場裡的"),
        ({"code": "hexproof"}, f"不能選{name}：它有辟邪"),
        ({"code": "shroud"}, f"不能選{name}：它有帷幕"),
        ({"code": "protection"}, f"不能選{name}：它有保護"),
        ({"code": "cant_target", "by": "Counterspell"}, f"不能選{name}：「Counterspell」的效果讓它不能當目標"),
        ({"code": "cant_target"}, f"{name}不能當這個的目標"),
        ({"code": "not_together"}, f"不能選{name}：不能跟已經選的目標一起選"),
        ({"code": "not_target"}, f"{name}不能當這個的目標"),
    ):
        mine(page, 21).click()
        assert table.action() == {"type": "card", "id": 21}
        table.send(type="note", kind="bad", title="", text="", why=why)
        expect(prompt).to_have_text(text)


@feature("play.target", "play.stack")
def test_targets_are_big_and_lines_show_who_is_aimed_at(page: Page, table: FakeTable):
    sit_down(page, table)
    face = page.locator('#play-opp [data-player="p1"]')
    box = face.bounding_box()
    assert box["width"] >= 70 and box["height"] >= 35
    expect(face).not_to_have_class(re.compile(r"\btarget\b"))
    face.click()
    page.wait_for_timeout(300)
    assert table.nothing()  # 現在不能選，點了不送

    # 我在選目標：牌已經離開手牌，放在堆疊那邊（縮小），線跟著滑鼠，碰到目標就鎖上去
    hand = {"hand": [{"id": 12, "name": "Mountain"}]}
    table.state(you={**state()["you"], **hand})
    table.input("Lightning Strike (11) - x\n\nSelect any target", card=11, cancel="Cancel", ok_on=False, targets=[{"player": "p1", "text": "x"}])
    held = page.locator("#play-stage.slim .stack-item")
    expect(held).to_contain_text("我方準備施放")
    expect(held).to_contain_text("Lightning Strike")
    expect(face).to_have_class(re.compile(r"\btarget\b"))
    expect(face).to_contain_text("點這裡")
    face.hover()
    expect(page.locator("#play-wires .wire.aim.locked")).to_have_count(1)

    # 對手的咒語：大張、有內文，畫線指向目標
    spell = {"id": 77, "source": 30, "name": "Lightning Strike", "controller": "opponent", "kind": "spell", "text": "x", "targets": [{"player": "p0"}, {"card": 10}]}
    below = {"id": 76, "source": 10, "name": "Soul-Scar Mage", "controller": "you", "kind": "trigger", "text": "Prowess"}
    table.state(stack=[spell, below], log=[("STACK_ADD", f"{OPP} cast Lightning Strike targeting {ME}")])
    table.input()
    top, under = page.locator('#play-stage [data-stack="77"]'), page.locator('#play-stage [data-stack="76"]')
    expect(top).to_contain_text("對手施放")
    expect(top.locator(".s-text")).to_contain_text("Lightning Strike deals 3 damage")
    expect(top.locator(".s-text")).to_be_visible()
    expect(under).to_contain_text("我方觸發")
    expect(under.locator(".s-text")).to_be_hidden()
    expect(page.locator("#play-wires .wire.opp")).to_have_count(2)
    # 箭頭停在目標的邊上，目標也亮框；牌桌重畫時線一直都在，不會重新長一次
    expect(page.locator('#play-mine [data-player="p0"]')).to_have_attribute("data-aimed", "opp")
    expect(mine(page, 10)).to_have_attribute("data-aimed", "opp")
    tip, hit = page.locator("#play-wires .wire.opp path").first.bounding_box(), page.locator('#play-mine [data-player="p0"]').bounding_box()
    assert -2 <= hit["y"] - (tip["y"] + tip["height"]) <= 12
    page.evaluate("""() => { window.gaps = 0; new MutationObserver(() => { if (document.querySelectorAll('#play-wires .wire.opp').length < 2) gaps++; })
      .observe(document.querySelector('#play-board'), {childList: true}); }""")
    table.state(stack=[spell, below], phase="MAIN2")
    table.input()
    expect(page.locator("#play .turn")).to_contain_text("戰鬥後")
    expect(page.locator("#play-wires .wire.opp")).to_have_count(2)
    assert page.evaluate("gaps") == 0
    expect(page.locator("#play .recent .used")).to_have_text("Lightning Strike")

    # 堆疊不能蓋住中間那一條字，視窗大小都一樣
    table.state(stack=[spell, below], log=[("STACK_ADD", f"{OPP} cast Tolarian Scholar") for _ in range(5)])
    table.input()
    expect(page.locator("#play .recent .used")).to_have_count(6)
    for width in (1900, 1280, 900, 600):
        page.set_viewport_size({"width": width, "height": 800})
        page.wait_for_timeout(350)
        stage = page.locator("#play-stage").bounding_box()
        for x in page.locator("#play .middle .turn, #play .recent").all():
            b = x.bounding_box()
            assert b["x"] + b["width"] <= stage["x"], width
        assert page.locator("#play .recent").bounding_box()["width"] > 30 or width < 900


def center(page: Page, sel: str) -> float:
    b = page.locator(sel).bounding_box()
    return b["y"] + b["height"] / 2


@feature("play.combat")
def test_combat_lines_up_and_damage_lands(page: Page, table: FakeTable):
    sit_down(page, table)
    two = {**SCHOLAR, "id": 23, "tapped": True}
    field = {"you": [{"id": 1, "name": "Mountain"}, MAGE], "opponent": [{**SCHOLAR, "tapped": True}, two]}
    fight = [{"attacker": 21, "defender": "p0", "blockers": [], "blocked": False}, {"attacker": 23, "defender": "p0", "blockers": [], "blocked": False}]
    table.state(active="opponent", phase="COMBAT_DECLARE_ATTACKERS", battlefield=field, combat=fight)
    table.input("declare blockers for x")
    expect(page.locator(".arena .lane.theirs")).to_have_count(2)
    expect(page.locator("#play-mine .due")).to_have_text("預計 −4")
    expect(page.locator("#play-wires .wire.atk")).to_have_count(2)

    fight = [{**fight[0], "blockers": [10], "blocked": True}, fight[1]]
    table.state(active="opponent", phase="COMBAT_DECLARE_BLOCKERS", battlefield=field, combat=fight,
                log=[("COMBAT", f"{ME} assigned Soul-Scar Mage (10) to block Tolarian Scholar (21).\n{ME} didn't block Tolarian Scholar (23).")])
    expect(page.locator("#play-log li")).to_contain_text("我方 用 Soul-Scar Mage 阻擋 Tolarian Scholar")
    expect(page.locator("#play-log li")).to_contain_text("我方 沒有阻擋 Tolarian Scholar")
    table.input()
    expect(page.locator("#play-mine .due")).to_have_text("預計 −2")
    expect(page.locator("#play-wires .wire.atk")).to_have_count(1)
    lane = page.locator(".arena .lane").first
    expect(lane.locator('[data-card="10"]')).to_have_count(1)
    expect(lane.locator(".clash")).to_have_text("⚔")
    page.wait_for_timeout(400)  # 走到位
    assert center(page, '.arena [data-card="21"]') < center(page, '.arena [data-card="10"]')

    # 撞到才扣血：數字跳出來時，頭像上的生命已經是扣完的
    page.evaluate("""() => { window.seen = []; new MutationObserver((l) => l.forEach((m) => m.addedNodes.forEach((n) =>
      n.classList?.contains('fx-float') && setTimeout(() => seen.push([n.textContent, document.querySelector('#play-mine .life-n').textContent]))))).observe(document.querySelector('#play-fx'), {childList: true}); }""")
    table.state(active="opponent", phase="COMBAT_DAMAGE", battlefield=field, combat=fight, you={**state()["you"], "life": 16},
                log=[("DAMAGE", f"Tolarian Scholar (21) deals 2 damage to Soul-Scar Mage (10).\nSoul-Scar Mage (10) deals 1 damage (Deathtouch) to Tolarian Scholar (21)."
                      f"\nTolarian Scholar (23) deals 2 combat damage to {ME}."), ("LIFE", f"Life: {ME} 18 > 16")])
    table.state(active="opponent", phase="MAIN2", you={**state()["you"], "life": 16})
    table.input()
    expect(page.locator("#play-prompt")).to_contain_text("Tolarian Scholar 對 我方 造成 2 點戰鬥傷害")
    expect(page.locator("#play-prompt")).to_contain_text("要在對手的回合做什麼嗎")
    assert page.evaluate("seen") == [["−2", "18"], ["−1", "18"], ["−2", "16"]]
    expect(page.locator(".arena")).to_have_count(0)
    expect(page.locator("#play-mine")).to_contain_text("♥ 16")


@feature("play.motion")
def test_steps_play_in_order_then_it_is_my_turn(page: Page, table: FakeTable):
    sit_down(page, table)
    say, ok = page.locator("#play-prompt"), page.locator("#play-ok")

    def opponent_casts(n: int) -> None:
        table.state(active="opponent", stack=[{"id": n, "source": 30 + n, "name": "Opt", "controller": "opponent", "kind": "spell", "text": "x"}],
                    log=[("STACK_ADD", f"{OPP} cast Opt")])
        table.state(log=[("STACK_RESOLVE", "Opt")])
        table.input()

    opponent_casts(1)
    expect(page.locator('#play-stage [data-stack="1"]')).to_be_visible()  # 網頁沒被問到也看得到這一步
    expect(say).to_contain_text("對手 施放 Opt")
    expect(ok).to_be_hidden()
    expect(say).to_contain_text("輪到你")
    expect(page.locator("#play-stage .stack-item")).to_have_count(0)

    # 播放中按空白鍵是跳過，不會送出；播完再按才是主要按鈕
    # 每一格都進了網頁的佇列才按：網頁下一次問的時候會帶著它拿到的最後一格
    with page.expect_request(lambda r: "/play?" in r.url and r.url.endswith(f"&frame={table.frames - 1}")):
        for n in range(2, 7):
            opponent_casts(n)
    expect(page.locator("#play-stage .stack-item")).to_have_count(1)
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Space")
    expect(say).to_contain_text("輪到你", timeout=1500)
    assert table.nothing()
    page.keyboard.press("Space")
    assert table.action() == {"type": "ok"}

    # 出牌：從手牌飛到戰場，有分身在路上
    page.evaluate("""() => { window.flew = 0; new MutationObserver((l) => l.forEach((m) => m.addedNodes.forEach((n) =>
      n.classList?.contains('fx-ghost') && flew++))).observe(document.querySelector('#play-fx'), {childList: true}); }""")
    me = {**state()["you"], "hand": [{"id": 11, "name": "Lightning Strike"}]}
    field = {**state()["battlefield"], "you": [{"id": 1, "name": "Mountain"}, {"id": 12, "name": "Mountain"}, MAGE]}
    table.state(you=me, battlefield=field)
    expect(page.locator("#play-mine .card")).to_have_count(1)
    assert page.evaluate("flew") == 1

    page.select_option("#play-speed", "off")  # 關掉：不飛也不停
    table.state()
    expect(page.locator("#play-mine .card")).to_have_count(2)
    assert page.evaluate("flew") == 1
    page.reload()
    open_tab(page, "battle")
    expect(page.locator("#play-speed")).to_have_value("off")


WATCH = """() => { window.flights = []; new MutationObserver((l) => { const now = performance.now(); l.forEach((m) => m.addedNodes.forEach((n) =>
  n.classList?.contains('fx-ghost') && flights.push([n.getAnimations()[0].effect.getTiming().duration, now]))); }).observe(document.querySelector('#play-fx'), {childList: true}); }"""


@feature("play.motion")
def test_opponent_moves_slower_than_i_do(page: Page, table: FakeTable):
    sit_down(page, table)
    page.evaluate(WATCH)
    field = state()["battlefield"]
    mine_now = {**field, "you": [*field["you"], {"id": 12, "name": "Mountain"}]}
    me = {**state()["you"], "hand": [{"id": 11, "name": "Lightning Strike"}]}
    table.state(you=me, battlefield=mine_now)
    table.input()
    expect(page.locator("#play-mine .card")).to_have_count(1)
    page.wait_for_timeout(300)
    table.state(you=me, battlefield={**mine_now, "opponent": [*field["opponent"], {"id": 24, "name": "Island"}]}, log=[("LAND", f"{OPP} played Island (24)")])
    table.input()
    expect(page.locator('#play [data-pile-cards~="24"]')).to_have_count(1)  # 疊進同名的那一疊，也要看得到它飛過去
    wait_js(page, "flights.length >= 2")
    assert [d for d, _ in page.evaluate("flights")][:2] == [260, 450]


@feature("play.motion")
def test_creatures_that_die_together_leave_together(page: Page, table: FakeTable):
    sit_down(page, table)
    page.evaluate(WATCH)
    field = state()["battlefield"]
    grave = {**state()["opponent"], "graveyard": [{"id": 22, "name": "Opt"}, SCHOLAR]}
    # Forge 一張一張報，幾乎同時。扣住網頁下一次的詢問，等兩格都到伺服器才放行，不靠兩格剛好多快送到
    held = Held(page, "**/api/jobs/*/play?*", fetched=False)
    table.input()  # 讓正在等的那一次先回來
    held.wait()
    table.state(battlefield={**field, "opponent": field["opponent"][:1]}, opponent=grave)
    table.state(battlefield={"you": field["you"][:1], "opponent": field["opponent"][:1]}, opponent=grave,
                you={**state()["you"], "graveyard": [MAGE]})
    table.input()
    on_server(table)
    held.release()
    wait_js(page, "flights.length >= 2")  # 提示一開始就是「輪到你」，等它不代表已經重畫
    page.wait_for_timeout(300)  # 多飛的也要抓到
    flights = page.evaluate("flights")
    assert len(flights) == 2 and flights[0][1] == flights[1][1]


@feature("play.stack")
def test_same_triggers_pile_up_and_go_by_quickly(page: Page, table: FakeTable):
    sit_down(page, table)
    pile = [{"id": n, "source": 21, "name": "Tolarian Scholar", "controller": "opponent", "kind": "trigger", "text": "Tolarian Scholar (21) draws", "targets": []} for n in (83, 82, 81)]
    table.state(stack=pile)
    table.input()
    item = page.locator("#play-stage .stack-item")
    expect(item).to_have_count(1)
    expect(item.locator(".s-times")).to_have_text("×3")
    expect(page.locator("#play-prompt")).to_contain_text("要回應嗎")

    # 各自有目標的要分開看
    table.state(stack=[{**s, "targets": [{"player": "p0"}]} for s in pile])
    table.input()
    expect(item).to_have_count(3)

    # 這回合演過的同一種觸發：快快帶過，不用再讀一次（第一次要停 1350）
    table.state()
    table.input()
    expect(item).to_have_count(0)
    page.wait_for_timeout(800)
    page.evaluate("""() => { window.took = null; let t; new MutationObserver(() => { const on = document.querySelector('#play-stage .stack-item');
      if (on && !t) t = performance.now(); if (!on && t && took === null) took = performance.now() - t; }).observe(document.querySelector('#play-stage'), {childList: true}); }""")
    table.state(stack=[{**pile[0], "id": 90}])
    table.state()
    table.input()
    wait_js(page, "took !== null")
    assert page.evaluate("took") < 900


@feature("play.read")
def test_unfamiliar_card_waits_until_i_have_read_it(page: Page, table: FakeTable):
    sit_down(page, table)
    about, ok = page.locator("#play-about"), page.locator("#play-ok")

    def cast(n: int) -> None:  # 施放完沒問我就結算了
        table.state(active="opponent", stack=[{"id": n, "source": n, "name": "Counterspell", "controller": "opponent", "kind": "spell", "text": "x"}],
                    log=[("STACK_ADD", f"{OPP} cast Counterspell")])
        table.state(log=[("STACK_RESOLVE", "Counterspell")])
        table.input()

    cast(60)
    expect(about).to_contain_text("第一次看到這張牌")
    expect(ok).to_have_text("繼續")
    page.wait_for_timeout(1500)
    expect(page.locator('#play-stage [data-stack="60"]')).to_be_visible()  # 不會自己走掉
    ok.dblclick()
    expect(page.locator("#play-prompt")).to_contain_text("輪到你")
    expect(page.locator("#play-stage .stack-item")).to_have_count(0)
    assert table.nothing()  # 「繼續」只給網頁用，不送給 Forge

    cast(61)  # 看過了：停一下就走
    expect(page.locator('#play-stage [data-stack="61"]')).to_be_visible()
    expect(page.locator("#play-prompt")).to_contain_text("輪到你")


def blocks(table: FakeTable, *attackers: tuple[int, list[int]]) -> None:
    """輪到我宣告阻擋；attackers：(攻擊者, 現在擋它的)。"""
    field = {"you": [MAGE, {**MAGE, "id": 13, "name": "Viashino Pyromancer"}, {"id": 1, "name": "Mountain"}],
             "opponent": [{**SCHOLAR, "id": a, "tapped": True} for a, _ in attackers]}
    table.state(active="opponent", phase="COMBAT_DECLARE_BLOCKERS", battlefield=field,
                combat=[{"attacker": a, "defender": "p0", "blockers": b, "blocked": bool(b)} for a, b in attackers])
    used = {x for _, b in attackers for x in b}
    table.input("Select another attacker to declare blockers for.", cancel="Cancel", cancel_on=False,
                actionable=[{"card": c, "text": ""} for c in (10, 13) if c not in used])


@feature("play.block")
def test_blocks_can_change_until_confirmed(page: Page, table: FakeTable):
    sit_down(page, table)
    say, ok, cancel = page.locator("#play-prompt"), page.locator("#play-ok"), page.locator("#play-cancel")
    blocks(table, (21, []), (23, []))
    expect(page.locator("#play-about")).to_have_text("第 3 回合・宣告阻擋")
    expect(ok).to_have_text("不阻擋")
    expect(cancel).to_be_hidden()

    mine(page, 21).click()  # 先點攻擊者：說明要先點自己的，不送出
    expect(say).to_contain_text("先點你要用來阻擋的生物")
    mine(page, 10).click()  # 拿起來，再點一次放下
    expect(mine(page, 10)).to_have_class(re.compile(r"\bchosen\b"))
    expect(mine(page, 23)).to_have_class(re.compile(r"\btarget\b"))
    mine(page, 10).click()
    expect(mine(page, 10)).not_to_have_class(re.compile(r"\bchosen\b"))
    assert table.nothing()

    mine(page, 10).click()
    page.wait_for_timeout(700)
    ok.click()  # 拿著一隻還沒選要擋誰：不會就這樣送出
    expect(say).to_contain_text("還沒選要擋誰")
    assert table.nothing()
    mine(page, 23).click()
    assert table.action() == {"type": "block", "id": 10, "attacker": 23}

    blocks(table, (21, []), (23, [10]))
    expect(ok).to_have_text("確定阻擋（1 隻）")
    mine(page, 10).click()  # 改擋另一隻
    mine(page, 21).click()
    assert table.action() == {"type": "block", "id": 10, "attacker": 21}

    blocks(table, (21, [10]), (23, [13]))
    expect(ok).to_have_text("確定阻擋（2 隻）")
    mine(page, 10).click()  # 已經在擋的點兩次：收回
    mine(page, 10).click()
    assert table.action() == {"type": "unblock", "id": 10}
    cancel.click()
    assert table.action() == {"type": "unblock"}
    page.wait_for_timeout(400)
    ok.click()
    assert table.action() == {"type": "ok"}


@feature("play.block")
def test_one_attacker_needs_one_click(page: Page, table: FakeTable):
    sit_down(page, table)
    blocks(table, (21, []))
    expect(page.locator("#play-prompt")).to_contain_text("再點一次收回")
    page.click("#play-ok")  # 剛輪到阻擋，這一下是上一步多按的
    mine(page, 1).click()
    expect(page.locator("#play-prompt")).to_contain_text("現在不能阻擋")
    assert table.nothing()
    mine(page, 10).click()
    assert table.action() == {"type": "block", "id": 10, "attacker": 21}
    blocks(table, (21, [10]))
    expect(page.locator("#play-ok")).to_have_text("確定阻擋（1 隻）")
    mine(page, 10).click()
    assert table.action() == {"type": "unblock", "id": 10}


@feature("play.prompt")
def test_prompts_and_buttons_are_translated(page: Page, table: FakeTable):
    sit_down(page, table)
    about, say = page.locator("#play-about"), page.locator("#play-prompt")
    ok, cancel = page.locator("#play-ok"), page.locator("#play-cancel")
    expect(about).to_have_text("第 3 回合・你的戰鬥前主階段")
    expect(ok).to_have_text("下一步")
    expect(cancel).to_have_text("結束回合")
    expect(page.locator("#play-undo")).to_be_hidden()
    ok.dblclick()  # 連點兩下只送一次
    assert table.action() == {"type": "ok"}
    page.wait_for_timeout(500)
    assert table.nothing()

    table.input(undo=True)
    page.click("#play-undo")
    assert table.action() == {"type": "undo"}
    table.input(undo=True, cancel="Undo")  # Forge 自己的按鈕就是復原時，不要出現兩顆
    expect(cancel).to_have_text("復原")
    expect(page.locator("#play-undo")).to_be_hidden()

    table.input("Soul-Scar Mage (10) - Deal 2 damage. [Zone Changer: Soul-Scar Mage (10)]\n\nSelect any target", cancel="Cancel")
    expect(about).to_have_text("Soul-Scar Mage - Deal 2 damage.")

    table.input("Lightning Strike (11)\n\nPay Mana Cost: {1}{R}", ok="Auto", cancel="Cancel")
    expect(say).to_contain_text("點地產生法術力")
    expect(ok).to_have_text("自動付費")

    table.state(active="opponent", stack=[{"id": 5, "source": 30, "name": "Opt", "controller": "opponent", "text": "x"}])
    table.input()
    expect(say).to_have_text("對手的「Opt」在堆疊上，要回應嗎？")
    expect(ok).to_have_text("不回應")

    table.state()
    table.input(f"Select creatures to attack {OPP} or select player/card you wish to attack.", cancel="Alpha Strike")
    expect(say).to_contain_text("點要攻擊的生物")
    expect(ok).to_have_text("不攻擊")
    expect(cancel).to_have_text("全部攻擊")
    table.send(type="note", kind="message", title="", text="Attack declaration invalid")
    expect(say).to_contain_text("不能這樣攻擊")

    table.input(f"Do something odd to {OPP} (3)", cancel="")
    page.wait_for_timeout(4100)  # 上一句說明顯示完
    expect(say).to_have_text("Do something odd to 對手")  # 沒翻譯的保留原文，玩家名稱照換
    expect(cancel).to_be_hidden()


@feature("play.ask")
def test_questions(page: Page, table: FakeTable):
    sit_down(page, table)
    box, done = page.locator("#play-ask"), page.locator("#play-ask .primary")

    table.ask(1, "Lightning Strike - Choose a mode", [{"text": "Deal 3 damage"}, {"text": "Draw a card"}])
    expect(box.locator("h3")).to_have_text("選一種模式")
    expect(page.locator("#play-board .card").first).to_be_visible()  # 盤面還看得到
    expect(page.locator("#play-ok")).to_be_hidden()
    box.get_by_role("button", name="Draw a card").click()
    assert table.action() == {"type": "answer", "id": 1, "picks": [1]}
    table.send(type="ask_done", id=1)
    expect(box).to_be_hidden()

    cards = [{"card": 40, "zone": "Library", "text": "Mountain (40)"}, {"card": 41, "zone": "Library", "text": "Soul-Scar Mage (41)"},
             {"card": 42, "zone": "Library", "text": "Lightning Strike (42)"}]
    table.ask(2, "Select up to two cards from your library", cards, min=1, max=2)
    expect(box).to_contain_text("從牌庫選最多 2 張牌")
    expect(done).to_be_disabled()
    for n in (0, 2):
        box.locator(f'[data-opt="{n}"] .card').click()
    box.locator('[data-opt="1"] .card').click()  # 已經選滿，不會加進去
    done.click()
    assert table.action() == {"type": "answer", "id": 2, "picks": [0, 2]}

    table.ask(3, "Select order for simultaneous abilities：Resolve first", [{"text": "A"}, {"text": "B"}], min=2, max=2, ordered=True)
    box.get_by_role("button", name="B", exact=True).click()
    expect(done).to_be_disabled()
    box.get_by_role("button", name="A", exact=True).click()
    expect(box.locator('[data-opt="0"]')).to_have_text("2. A")
    done.click()
    assert table.action() == {"type": "answer", "id": 3, "picks": [1, 0]}

    table.send(type="ask", id=4, kind="amounts", title="Assign damage", total=4, least=0,
               options=[{"text": "Tolarian Scholar (21)", "lethal": 3}, {"text": OPP, "after_lethal": True}])
    inputs = box.locator('input[type="number"]')
    expect(box).to_contain_text("致命傷害 3")
    inputs.nth(0).fill("2")
    inputs.nth(1).fill("2")  # 踐踏：阻擋者還沒分到致命傷害，不能打玩家
    expect(box).to_contain_text("先分到致命傷害")
    expect(done).to_be_disabled()
    inputs.nth(1).fill("0")
    inputs.nth(0).fill("3")
    expect(box).to_contain_text("還有 1 點沒分")
    expect(done).to_be_disabled()
    inputs.nth(1).fill("1")
    done.click()
    assert table.action() == {"type": "answer", "id": 4, "amounts": [3, 1]}

    table.send(type="ask", id=5, kind="text", title="Choose X for Opt", message="", initial="", numeric=True)
    expect(box).to_contain_text("「Opt」的 X 要多少？")
    box.locator("input").fill("2")
    box.locator("input").press("Enter")
    assert table.action() == {"type": "answer", "id": 5, "text": "2"}

    # 踐踏鵬洛客：阻擋者 → 鵬洛客（忠誠度）→ 玩家，前面的夠了才能給後面的
    table.ask(6, "Assign damage", [{"text": "Tolarian Scholar (21)", "lethal": 3}, {"text": "Jace (22)", "lethal": 3, "after_lethal": True},
                                   {"text": OPP, "after_lethal": True}], kind="amounts", total=7, least=0)
    for amounts, allowed in (([2, 5, 0], False), ([3, 2, 2], False), ([5, 2, 0], True), ([3, 3, 1], True)):
        for n, v in enumerate(amounts):
            inputs.nth(n).fill(str(v))
        expect(done).to_be_enabled() if allowed else expect(done).to_be_disabled()


@feature("play.resume")
def test_reload_returns_to_the_table(page: Page, table: FakeTable):
    sit_down(page, table)
    table.state(log=[("LAND", f"{ME} played Mountain (1)")])
    table.ask(9, "Lightning Strike - Choose a mode", [{"text": "One"}, {"text": "Two"}])
    expect(page.locator("#play-ask")).to_contain_text("選一種模式")
    page.reload()
    open_tab(page, "battle")
    expect(page.locator("#play-ask")).to_contain_text("選一種模式")
    expect(page.locator("#play-log li")).to_have_count(1)
    expect(page.locator("#play-mine .card")).to_have_count(2)
    page.locator("#play-ask").get_by_role("button", name="Two").click()
    assert table.action() == {"type": "answer", "id": 9, "picks": [1]}


@feature("play.leave", "play.finish")
def test_concede_then_watch_the_replay(page: Page, table: FakeTable):
    sit_down(page, table)
    page.once("dialog", lambda d: d.dismiss())
    page.click("#play-concede")
    page.wait_for_timeout(200)
    assert table.nothing()  # 沒確認就不送
    page.once("dialog", lambda d: d.accept())
    page.click("#play-concede")
    assert table.action() == {"type": "concede"}
    table.finish(winner=1)
    expect(page.locator("#play-ask h3")).to_have_text("你輸了")
    expect(page.locator("#play-ask")).to_contain_text("共 7 回合")
    expect(page.locator("#play-analysis")).to_be_visible()
    page.click("#play-replay")
    expect(page.locator("#board .pbar").first).to_be_visible()
    expect(page.locator("#log li[data-i]").first).to_be_visible()
    open_tab(page, "battle")
    expect(page.locator("#play")).to_be_hidden()
    expect(page.locator("#battle-start")).to_be_enabled()
    page.reload()
    expect(page.locator("#tab-replay .rc-tag", has_text="自己打 對 Forge AI")).to_have_count(1)


@feature("play.finish")
@pytest.mark.parametrize("late", ["清單", "每一局"])
def test_watching_the_replay_does_not_pull_me_out_of_another_run(page: Page, table: FakeTable, late: str):
    """按「觀看回放」後結果清單（或那個結果的每一局）還在讀，就先點了別的結果：留在點的那個，盤面也是那批的局。"""
    sit_down(page, table)
    table.finish(winner=0)
    expect(page.locator("#play-replay")).to_be_visible()
    held = Held(page, "**/api/runs" if late == "清單" else "**/api/runs/*")
    page.click("#play-replay")
    held.wait()
    if late == "每一局":  # 已經進到剛打完的結果了：先回列表，回列表時重讀的清單也還沒到
        again = Held(page, "**/api/runs")
        page.click("#back-to-runs")
        again.wait()
    page.locator(f'#rg-list .rc[data-run="{LOG_RUN}"]').click()
    expect(page.locator("#board .pbar").first).to_be_visible()
    held.release()
    if late == "每一局":
        again.release()
    expect(page.locator("#run-head .rh-id")).to_have_text(LOG_RUN)
    expect(page.locator("#game-list li.game.active")).to_have_count(1)


@feature("play.finish")
def test_play_again(page: Page, table: FakeTable):
    sit_down(page, table)
    table.finish(winner=0)
    expect(page.locator("#play-ask h3")).to_have_text("你贏了！")
    page.click("#play-again")
    assert table.ready.wait(8)
    table.state()
    table.input()
    expect(page.locator("#play-prompt")).to_contain_text("輪到你")
    expect(page.locator("#play-ask")).to_be_hidden()
    table.finish(winner=0)
    page.click("#play-back")
    expect(page.locator("#tab-battle > .bt")).to_be_visible()


@feature("room.deck")
def test_no_room_while_playing_myself(page: Page, table: FakeTable):
    """牌桌只有一張：自己打到一半不能開房間或加入，回到對打頁那一局還在。"""
    sit_down(page, table)
    open_tab(page, "room")
    expect(page.locator("#rm-deck .bt-name")).to_be_visible()
    page.click("#room-open")
    expect(page.locator("#room-status")).to_contain_text("還有一局在打")
    page.fill("#room-code", "ABCDE-FGHJK")
    page.click("#room-join")
    expect(page.locator("#room-status")).to_contain_text("還有一局在打")
    open_tab(page, "battle")
    expect(page.locator("#play-prompt")).to_contain_text("輪到你")


@feature("play.leave")
def test_quit_keeps_nothing(page: Page, site: Site, table: FakeTable):
    before = sorted(p.name for p in (site.root / "results").iterdir())
    sit_down(page, table)
    page.once("dialog", lambda d: d.accept())
    page.click("#play-quit")
    expect(page.locator("#tab-battle > .bt")).to_be_visible()
    expect(page.locator("#battle-start")).to_be_enabled()
    assert sorted(p.name for p in (site.root / "results").iterdir()) == before


@feature("play.small_window")
@pytest.mark.parametrize("size", [(1280, 800), (900, 640), (600, 800)])
def test_small_window_keeps_hand_and_buttons_in_view(page: Page, table: FakeTable, size):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    sit_down(page, table)
    field = [{"id": 100 + n, "name": "Soul-Scar Mage", "power": n, "toughness": 2} for n in range(24)]
    table.state(battlefield={"you": field, "opponent": [{**c, "id": c["id"] + 100} for c in field]},
                log=[("LAND", f"{ME} played Mountain ({n})") for n in range(60)])
    log = page.locator("#play-log")
    expect(log.locator("li")).to_have_count(60)
    assert page.evaluate("document.documentElement.scrollHeight <= innerHeight")
    for sel in ("#play-mine .card", "#play-ok", "#play-prompt", '#play [data-player="p0"]', '#play [data-player="p1"]'):
        expect(page.locator(sel).first).to_be_in_viewport(ratio=1)
    at_end = "(e) => e.scrollTop + e.clientHeight >= e.scrollHeight - 8"
    assert log.evaluate(at_end)
    before = log.evaluate("(e) => e.clientHeight")
    page.locator("#play-mine .card").first.hover()  # 詳細資料變高、log 變矮，還是停在最底下
    page.wait_for_timeout(300)
    assert log.evaluate(at_end), before
    log.evaluate("(e) => (e.scrollTop = 0)")
    table.state(log=[("LAND", f"{ME} played Mountain (99)")])
    expect(log.locator("li")).to_have_count(61)
    assert log.evaluate("(e) => e.scrollTop") == 0  # 往上捲在看舊的，不拉回去
    log.evaluate("(e) => (e.scrollTop = e.scrollHeight)")
    table.state(log=[("LAND", f"{ME} played Mountain (98)")])
    expect(log.locator("li")).to_have_count(62)
    assert log.evaluate(at_end)
    assert page.evaluate("scrollY") == 0
