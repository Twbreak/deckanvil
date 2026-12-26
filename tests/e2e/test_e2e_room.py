"""跟朋友打：開房間、用代碼加入、兩邊各自的牌桌、斷線接回。

兩台電腦＝兩個 DeckAnvil 伺服器、兩個瀏覽器設定檔。瀏覽器之間是真的 WebRTC 直連（同一台電腦，不用 STUN）；
找對方用的中繼站由 FakeRelay 代替，不連網。Forge 用 FakeFriendTable 代替，照劇本各送一份畫面給雙方。
"""

from __future__ import annotations

import json
import queue
import re
import socket
import threading
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, Playwright, expect

from conftest import PageErrors, Site, block_storage, launch_browser, open_page, open_tab, serve_site
from deckanvil.viewer import server as viewer_server
from featuremark import feature
from test_e2e_battle import FakeForge, chosen, open_battle
from test_e2e_play import ME, OPP, PRIORITY, state

WAIT = 30_000  # 第一次找到對方要幾秒


@pytest.fixture(scope="module")
def browser(playwright: Playwright) -> Browser:
    """這裡的瀏覽器另外開：兩個網頁只走 127.0.0.1 互連。

    預設會把本機位址換成 xxx.local 的名字，要查區域網路才知道是誰；macOS 會跳出權限視窗，沒有人按允許
    （例如 GitHub 的主機）就連不上。--disable-features 會蓋掉 Playwright 自己的那一份，所以其他測試不用這個。
    """
    b = launch_browser(playwright, ("--allow-loopback-in-peer-connection", "--disable-features=WebRtcHideLocalIpsWithMdns"))
    yield b
    b.close()


class FakeRelay:
    """Nostr 中繼站：收到的事件轉給訂閱那個主題的網頁。只在這個測試的行程裡。"""

    def __init__(self):
        self.subs: dict[tuple[int, str], tuple[object, dict]] = {}
        self.events: list[dict] = []
        self.down = False

    def attach(self, page: Page) -> None:
        page.route_web_socket(re.compile(r"^wss://"), self._open)

    def _open(self, ws) -> None:
        ws.on_message(lambda text: self._message(ws, json.loads(text)))
        ws.on_close(lambda *a: [self.subs.pop(k) for k in list(self.subs) if k[0] == id(ws)])

    def _message(self, ws, m: list) -> None:
        if m[0] == "REQ":
            self.subs[id(ws), m[1]] = (ws, m[2])
            for e in self.events:
                if self._match(m[2], e) and e["kind"] < 20000:
                    ws.send(json.dumps(["EVENT", m[1], e]))
            ws.send(json.dumps(["EOSE", m[1]]))
        elif m[0] == "CLOSE":
            self.subs.pop((id(ws), m[1]), None)
        elif m[0] == "EVENT":
            self.events.append(m[1])
            ws.send(json.dumps(["OK", m[1]["id"], True, ""]))
            for (_, sub), (other, want) in list(self.subs.items()):
                if self._match(want, m[1]):
                    other.send(json.dumps(["EVENT", sub, m[1]]))

    @staticmethod
    def _match(want: dict, e: dict) -> bool:
        return e["kind"] in want["kinds"] and any(t[0] == "x" and t[1] in want["#x"] for t in e["tags"])


class FakeFriendTable(FakeForge):
    """扮演 Forge：座位 0 是房主、1 是朋友，各一條連線。"""

    def __init__(self, site: Site):
        super().__init__(site)
        self.ready, self.over = threading.Event(), threading.Event()
        self.got = [queue.Queue(), queue.Queue()]
        self.conns: list[socket.socket] = []
        self.opponent_text = ""
        self.decks: list[str] = []  # 每一局房主用的牌組

    def __call__(self, env, mine, opponent, *, human=None, friend=None, cancel=None, out_dir, **kw):
        assert human and friend
        self.opponent_text = opponent.read_text(encoding="utf-8")
        self.decks.append(Path(mine).name)
        self.over.clear()
        self.conns = []
        for seat, (session, flag) in enumerate(((human, "--link"), (friend, "--friend"))):
            args = session.java_args(flag)
            assert args[0] == flag
            host, port = args[1].split(":")
            session.start()
            conn = socket.create_connection((host, int(port)))
            self.conns.append(conn)
            threading.Thread(target=self._read, args=(seat, conn), daemon=True).start()
        self.send(0, type="hello", you="Test Red", opponent="Test Blue", players=[ME, OPP])
        self.send(1, type="hello", you="Test Blue", opponent="Test Red", players=[OPP, ME])
        self.ready.set()
        while not self.over.wait(0.05) and not cancel.is_set():
            pass
        for c in self.conns:
            c.close()
        self.ready.clear()
        return super().__call__(env, mine, opponent, cancel=cancel, out_dir=out_dir, **kw)

    def _read(self, seat: int, conn: socket.socket) -> None:
        try:
            for line in conn.makefile("r", encoding="utf-8"):
                self.got[seat].put(json.loads(line))
        except OSError:
            pass

    def send(self, seat: int, **m) -> None:
        self.conns[seat].sendall((json.dumps(m) + "\n").encode())

    def show(self, seat: int, card: str, **kw) -> None:
        s = state(**kw)
        s["you"]["hand"] = [{"id": 50 + seat, "name": card}]
        self.send(seat, type="state", state=s, log=[], card_texts={})

    def prompt(self, seat: int) -> None:
        self.send(seat, type="input", prompt=PRIORITY, card=None, ok="OK", cancel="End Turn", ok_on=True, cancel_on=True,
                  undo=False, cards=[], targets=[], chosen=[], actionable=[{"card": 50 + seat, "zone": "Hand", "text": "x"}])

    def finish(self, winner: int) -> None:
        for seat in (0, 1):
            self.send(seat, type="game_over", winner=winner if seat == 0 else 1 - winner, turns=7, steps=16, error=None)
        self.over.set()


def got(page: Page, table: FakeFriendTable, seat: int) -> dict:
    """等 Forge 收到動作。假的中繼站跑在 Playwright 的執行緒裡，不能整個停下來等。"""
    for _ in range(500):
        try:
            return table.got[seat].get_nowait()
        except queue.Empty:
            page.wait_for_timeout(20)
    raise AssertionError("Forge 沒有收到動作")


@pytest.fixture
def table(site: Site, monkeypatch) -> FakeFriendTable:
    monkeypatch.setattr(viewer_server, "ROOM_STUN", [])
    fake = FakeFriendTable(site)
    monkeypatch.setattr(viewer_server.recorder, "record_games", fake)
    return fake


@pytest.fixture
def relay(page: Page) -> FakeRelay:
    r = FakeRelay()
    r.attach(page)
    return r


@pytest.fixture
def friend(browser: Browser, table, relay: FakeRelay, tmp_path: Path, monkeypatch):
    """朋友的電腦：另一個 DeckAnvil、另一個瀏覽器設定檔。"""
    with serve_site(tmp_path / "friend", monkeypatch) as other, open_page(browser, other, PageErrors()) as pg:
        relay.attach(pg)
        yield pg


def open_page_room(page: Page) -> None:
    open_tab(page, "room")
    expect(page.locator("#rm-deck .bt-name")).to_be_visible()


def pick(page: Page, button: str, deck: str) -> None:
    page.click(button)
    page.locator("#deck-picker .dk", has_text=deck).click()
    expect(page.locator("#deck-picker")).to_be_hidden()


def open_room(page: Page) -> str:
    open_page_room(page)
    page.click("#room-open")
    expect(page.locator("#room-status")).to_contain_text("把代碼傳給朋友")
    code = page.inner_text("#rm-mine")
    assert re.fullmatch(r"[A-HJKMNP-Z2-9]{5}-[A-HJKMNP-Z2-9]{5}", code)
    return code


def join(page: Page, code: str) -> None:
    open_page_room(page)
    page.fill("#room-code", code)
    page.click("#room-join")


def both_at_the_table(page: Page, friend: Page, table: FakeFriendTable) -> str:
    code = open_room(page)
    join(friend, code.lower().replace("-", " "))  # 小寫、少了橫線也可以
    for pg in (page, friend):
        expect(pg.locator("#tab-room")).to_have_class(re.compile("playing"), timeout=WAIT)
        expect(pg.locator("#tab-room > .rm")).to_be_hidden()
    assert table.ready.wait(10)
    table.show(0, "Lightning Strike")
    table.show(1, "Opt", active="opponent")
    table.prompt(0)
    expect(page.locator("#play-mine")).to_contain_text("Lightning Strike")
    expect(friend.locator("#play-mine")).to_contain_text("Opt")
    return code


@feature("room.deck")
def test_deck_is_chosen_first_and_kept_apart_from_battle(page: Page, friend: Page, table: FakeFriendTable):
    open_battle(page)
    mine, opp = chosen(page)
    open_page_room(page)
    assert page.input_value("#room-deck") == mine  # 還沒選過：先用對打頁的我方
    pick(page, "#rm-deck", Path(opp).name)
    page.reload()
    open_battle(page)
    assert chosen(page) == (mine, opp)
    code = open_room(page)
    assert page.input_value("#room-deck") == opp
    expect(page.locator("#rm-deck")).to_be_disabled()  # 房間用的就是這副，要換先取消
    page.click("#room-close")
    expect(page.locator("#rm-deck")).to_be_enabled()
    code = open_room(page)
    open_page_room(friend)
    pick(friend, "#rm-deck", "blue.txt")
    join(friend, code)
    expect(page.locator("#tab-room")).to_have_class(re.compile("playing"), timeout=WAIT)
    assert table.ready.wait(10)
    assert table.decks == [Path(opp).name]
    assert "Island" in table.opponent_text


@feature("room.deck")
def test_only_one_table_at_a_time(page: Page, friend: Page, table: FakeFriendTable):
    """牌桌只有一張：跟朋友打的時候對打頁不能開始，牌桌也還在自己那一頁。"""
    both_at_the_table(page, friend, table)
    for pg in (page, friend):
        open_battle(pg)
        expect(pg.locator("#tab-battle > .bt")).to_be_visible()
        pg.click("#battle-start")
        expect(pg.locator("#battle-msg")).to_contain_text("打完再開始")
        expect(pg.locator("#battle-start")).to_be_enabled()
        open_tab(pg, "room")
        expect(pg.locator("#play-mine")).to_be_visible()
    assert len(table.decks) == 1


@feature("room.open", "room.join", "room.table", "room.finish")
def test_two_players_from_code_to_result(page: Page, friend: Page, table: FakeFriendTable, site: Site):
    both_at_the_table(page, friend, table)
    assert "Deck" in table.opponent_text and len(list((site.root / "decks").iterdir())) == 3  # 朋友的牌組不會留在我的牌組裡
    expect(friend.locator("body")).not_to_contain_text("Lightning Strike")  # 看不到對方的手牌
    expect(page.locator("#play-mine")).not_to_contain_text("Opt")
    page.click("#play-ok")
    assert got(page, table, 0) == {"type": "ok"}
    table.prompt(1)
    friend.wait_for_timeout(400)
    friend.click("#play-mine [data-id='51'], #play-mine .card >> nth=0")
    assert got(friend, table, 1) == {"type": "card", "id": 51}
    assert table.got[0].empty()
    table.finish(1)
    expect(page.locator("#play-ask")).to_contain_text("你輸了")
    expect(friend.locator("#play-ask")).to_contain_text("你贏了")
    expect(friend.locator("#play-ask")).to_contain_text("回放存在房主的電腦上")
    expect(page.locator("#play-replay")).to_be_visible()
    expect(page.locator("#play-again")).to_have_count(0)
    friend.click("#play-back")
    expect(friend.locator("#room-open")).to_be_visible()
    page.click("#play-back")
    expect(page.locator("#room-open")).to_be_visible()


@feature("room.open", "room.join", "room.reconnect")
def test_room_works_when_the_browser_blocks_storage(page: Page, friend: Page, table: FakeFriendTable):
    """兩邊的瀏覽器都擋住網站資料時照樣能開局，重新整理後也接得回來。"""
    for pg in (page, friend):
        block_storage(pg)
    both_at_the_table(page, friend, table)
    friend.reload()
    open_tab(friend, "room")
    expect(friend.locator("#play-mine")).to_contain_text("Opt", timeout=WAIT)
    page.reload()
    expect(friend.locator("#play-peer")).to_contain_text("斷線", timeout=WAIT)
    open_tab(page, "room")
    expect(page.locator("#play-mine")).to_contain_text("Lightning Strike")
    expect(friend.locator("#play-peer")).to_have_text("已連線", timeout=WAIT)


@feature("room.reconnect")
def test_either_side_can_reload_and_continue(page: Page, friend: Page, table: FakeFriendTable):
    both_at_the_table(page, friend, table)
    friend.reload()
    open_tab(friend, "room")
    expect(friend.locator("#play-mine")).to_contain_text("Opt", timeout=WAIT)
    page.reload()
    expect(friend.locator("#play-peer")).to_contain_text("斷線", timeout=WAIT)
    open_battle(page)
    expect(page.locator("#battle-msg")).to_contain_text("你正在跟朋友打")
    open_tab(page, "room")
    expect(page.locator("#play-mine")).to_contain_text("Lightning Strike")
    expect(friend.locator("#play-peer")).to_have_text("已連線", timeout=WAIT)
    table.show(1, "Tolarian Scholar")
    expect(friend.locator("#play-mine")).to_contain_text("Tolarian Scholar", timeout=WAIT)


@feature("room.leave")
def test_friend_leaves_and_host_quits(page: Page, friend: Page, table: FakeFriendTable):
    both_at_the_table(page, friend, table)
    expect(friend.locator("#play-quit")).to_have_text("離開")
    for pg in (page, friend):
        pg.on("dialog", lambda d: d.accept())
    friend.click("#play-quit")
    assert got(friend, table, 1) == {"type": "concede"}
    expect(friend.locator("#room-open")).to_be_visible()
    expect(page.locator("#play-peer")).to_contain_text("離開")
    page.click("#play-quit")
    expect(page.locator("#room-open")).to_be_visible()


@feature("room.problems")
def test_bad_code_and_bad_deck_are_explained(page: Page, friend: Page, table: FakeFriendTable, errors: PageErrors):
    open_page_room(friend)
    friend.fill("#room-code", "ABC")
    friend.click("#room-join")
    expect(friend.locator("#room-status")).to_contain_text("10 個英文字母和數字")
    code = open_room(page)
    friend.route("**/api/decks/decks/*", lambda r: r.fulfill(json={"path": "x", "text": "Deck\n3 Mountain\n"}))
    errors.allow("/api/battles")  # 伺服器拒絕朋友的牌組
    join(friend, code)
    expect(friend.locator("#room-status")).to_contain_text("主牌只有 3 張", timeout=WAIT)
    expect(page.locator("#room-status")).to_contain_text("房間還開著")
    page.click("#room-close")
    expect(page.locator("#room-open")).to_be_visible()
    assert not table.calls
