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
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from conftest import Site, open_tab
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
        self.out_dir: Path | None = None

    def __call__(self, env, mine, opponent, *, human=None, cancel=None, out_dir, **kw):
        if human is None:
            return super().__call__(env, mine, opponent, cancel=cancel, out_dir=out_dir, **kw)
        self.out_dir = out_dir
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
    expect(opp).to_contain_text("♥ 20")
    expect(opp).to_contain_text("手牌 6")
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
               options=[{"text": "Tolarian Scholar (21)", "lethal": 3}, {"text": OPP}])
    inputs = box.locator('input[type="number"]')
    expect(box).to_contain_text("致命傷害 3")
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
    for sel in ("#play-mine .card", "#play-ok", "#play-prompt"):
        expect(page.locator(sel).first).to_be_in_viewport(ratio=1)
    at_end = "(e) => e.scrollTop + e.clientHeight >= e.scrollHeight - 8"
    assert log.evaluate(at_end)
    log.evaluate("(e) => (e.scrollTop = 0)")
    table.state(log=[("LAND", f"{ME} played Mountain (99)")])
    expect(log.locator("li")).to_have_count(61)
    assert log.evaluate("(e) => e.scrollTop") == 0  # 往上捲在看舊的，不拉回去
    log.evaluate("(e) => (e.scrollTop = e.scrollHeight)")
    table.state(log=[("LAND", f"{ME} played Mountain (98)")])
    expect(log.locator("li")).to_have_count(62)
    assert log.evaluate(at_end)
    assert page.evaluate("scrollY") == 0
