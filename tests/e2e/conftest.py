"""瀏覽器自動測試的共用設定。

每個測試：
- 一個臨時專案資料夾（假的卡牌資料、幾副牌組、兩批結果），不連網、不用 Forge，不碰真正的 decks/、data/。
- 一個在背景執行緒跑的 viewer（隨機連接埠）。
- 一個新的瀏覽器分頁（乾淨的 localStorage）。網頁上出現任何 JS 錯誤，測試就算失敗。

瀏覽器用電腦上已經裝好的 Edge（Windows 內建）或 Chrome，不另外下載；都沒有時看錯誤訊息裡的安裝方法。
"""

from __future__ import annotations

import base64
import gzip
import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 讓 e2e 測試也能 import tests/ 底下的共用模組

import uvicorn  # noqa: E402
from playwright.sync_api import Browser, Page, Playwright, expect, sync_playwright  # noqa: E402

from deckanvil.forge import ForgeEnv  # noqa: E402
from deckanvil.scryfall import CardDB, CardNotFound, norm  # noqa: E402
from deckanvil.viewer import forgesetup  # noqa: E402
from deckanvil.viewer import server as viewer_server  # noqa: E402
from deckanvil.viewer.server import create_app  # noqa: E402

from test_viewer_textlog import LOG  # noqa: E402

TIMEOUT_MS = 8000
expect.set_options(timeout=TIMEOUT_MS)  # expect() 等畫面變化的上限，跟操作的逾時一樣


def _card(name, type_line, cost="", cmc=0, text="", colors=(), produced=None, **extra):
    data = {"name": name, "type_line": type_line, "mana_cost": cost, "cmc": cmc, "oracle_text": text,
            "colors": list(colors), "color_identity": list(colors), "layout": "normal",
            "artist": f"{name} Painter", **extra}  # 要有 artist：沒有的話開卡圖時會向 Scryfall 補（連網）
    if produced:
        data["produced_mana"] = list(produced)
    return data


KUMANO = {"name": "Kumano Faces Kakkazan // Etching of Kumano", "layout": "transform", "cmc": 1, "colors": ["R"],
          "artist": "Kumano Painter",
          "type_line": "Enchantment — Saga // Enchantment Creature — Human Shaman",
          "card_faces": [{"name": "Kumano Faces Kakkazan", "mana_cost": "{R}", "type_line": "Enchantment — Saga",
                          "oracle_text": "I — 1 damage"},
                         {"name": "Etching of Kumano", "mana_cost": "", "type_line": "Enchantment Creature — Human Shaman",
                          "oracle_text": "Haste", "power": "2", "toughness": "2"}]}
CARD_LIST = [
    _card("Mountain", "Basic Land — Mountain", produced="R"),
    _card("Island", "Basic Land — Island", produced="U"),
    _card("Soul-Scar Mage", "Creature — Human Wizard", "{R}", 1, "Prowess", "R", power="1", toughness="2"),
    _card("Lightning Strike", "Instant", "{1}{R}", 2, "Lightning Strike deals 3 damage to any target.", "R"),
    _card("Opt", "Instant", "{U}", 1, "Scry 1. Draw a card.", "U"),
    _card("Tolarian Scholar", "Creature — Human Wizard", "{2}{U}", 3, "", "U", power="2", toughness="3"),
    _card("Counterspell", "Instant", "{U}{U}", 2, "Counter target spell.", "U"),
    KUMANO,
]
CARDS = {c["name"].lower(): c for c in CARD_LIST}
CARDS.update({"kumano faces kakkazan": KUMANO, "etching of kumano": KUMANO})

RED = """About
Name Test Red

Deck
24 Mountain
16 Soul-Scar Mage
16 Lightning Strike
4 Kumano Faces Kakkazan

Sideboard
2 Lightning Strike
"""
BLUE = """About
Name Test Blue

Deck
24 Island
16 Opt
12 Tolarian Scholar
8 Counterspell
"""
TINY = """About
Name Tiny

Deck
10 Mountain
"""


def _state(turn, active, phase, red_field=(), blue_field=(), life=(20, 20), hand=None, red_grave=()):
    zones = [{"hand": hand if hand is not None else [], "battlefield": list(red_field), "graveyard": list(red_grave),
              "exile": [], "command": []},
             {"hand": [{"id": 30, "name": "Counterspell"}], "battlefield": list(blue_field), "graveyard": [],
              "exile": [], "command": []}]
    return {"turn": turn, "active": active, "phase": phase, "stack": [],
            "players": [{"seat": 0, "life": life[0], "poison": 0, "library": 50, "zones": zones[0]},
                        {"seat": 1, "life": life[1], "poison": 0, "library": 50, "zones": zones[1]}]}


def replay_game(index: int, winner: int) -> dict:
    """錄製器格式的一局：調度、上地、施放、階段、攻擊、傷害。盤面有兩張一樣的地（疊成 ×2）、
    對手手牌、墳墓場的牌，回放頁的每個功能都有東西可以看。"""
    mage = {"id": 10, "name": "Soul-Scar Mage", "power": 1, "toughness": 2}
    strike = {"id": 11, "name": "Lightning Strike"}
    m1, m2 = {"id": 1, "name": "Mountain"}, {"id": 3, "name": "Mountain"}
    island = {"id": 2, "name": "Island"}
    t3 = dict(red_grave=[strike])
    steps = [
        ("MULLIGAN", "Ai(1)-Test Red has kept a hand of 7 cards", _state(0, 0, "UNTAP", hand=[mage, strike])),
        ("MULLIGAN", "Ai(2)-Test Blue has kept a hand of 7 cards", _state(0, 0, "UNTAP", hand=[mage, strike])),
        ("TURN", "Turn 1 (Ai(1)-Test Red)", _state(1, 0, "UPKEEP", hand=[mage, strike])),
        ("LAND", "Ai(1)-Test Red played Mountain (1)", _state(1, 0, "MAIN1", [m1], hand=[mage, strike])),
        ("STACK_ADD", "Ai(1)-Test Red cast Soul-Scar Mage (10)", _state(1, 0, "MAIN1", [{**m1, "tapped": True}], hand=[strike])),
        ("ZONE_CHANGE", "Soul-Scar Mage (10) entered the battlefield",
         _state(1, 0, "MAIN1", [{**m1, "tapped": True}, {**mage, "sick": True}], hand=[strike])),
        ("TURN", "Turn 2 (Ai(2)-Test Blue)", _state(2, 1, "UPKEEP", [m1, mage], hand=[strike])),
        ("LAND", "Ai(2)-Test Blue played Island (2)", _state(2, 1, "MAIN1", [m1, mage], [island], hand=[strike])),
        ("TURN", "Turn 3 (Ai(1)-Test Red)", _state(3, 0, "UPKEEP", [m1, mage], [island], hand=[strike])),
        ("LAND", "Ai(1)-Test Red played Mountain (3)", _state(3, 0, "MAIN1", [m1, m2, mage], [island], hand=[strike])),
        ("STACK_ADD", "Ai(1)-Test Red cast Lightning Strike (11) targeting Ai(2)-Test Blue",
         _state(3, 0, "MAIN1", [{**m1, "tapped": True}, {**m2, "tapped": True}, mage], [island], hand=[])),
        ("DAMAGE", "Lightning Strike (11) deals 3 damage to Ai(2)-Test Blue",
         _state(3, 0, "MAIN1", [{**m1, "tapped": True}, {**m2, "tapped": True}, mage], [island], (20, 17), [], **t3)),
        ("PHASE", "Ai(1)-Test Red's Declare Attackers Step",
         _state(3, 0, "COMBAT_DECLARE_ATTACKERS", [{**m1, "tapped": True}, {**m2, "tapped": True}, mage], [island],
                (20, 17), [], **t3)),
        ("COMBAT", "Ai(1)-Test Red assigned Soul-Scar Mage (10) to attack Ai(2)-Test Blue",
         {**_state(3, 0, "COMBAT_DECLARE_ATTACKERS", [{**m1, "tapped": True}, {**m2, "tapped": True},
                                                      {**mage, "tapped": True}], [island], (20, 17), [], **t3),
          "combat": [{"attacker": 10, "defender": "p1", "blockers": []}]}),
        ("DAMAGE", "Soul-Scar Mage (10) deals 1 combat damage to Ai(2)-Test Blue",
         _state(3, 0, "COMBAT_DAMAGE", [{**m1, "tapped": True}, {**m2, "tapped": True}, {**mage, "tapped": True}],
                [island], (20, 16), [], **t3)),
        ("GAME_OUTCOME", "Ai(1)-Test Red has won!" if winner == 0 else "Ai(2)-Test Blue has won!",
         _state(3, 0, "COMBAT_END", [{**m1, "tapped": True}, {**m2, "tapped": True}, {**mage, "tapped": True}],
                [island], (20, 16), [], **t3)),
    ]
    return {"schema": "deckanvil-replay/1", "source": "forge-events", "approximate": False, "game": index, "seed": 7,
            "players": [{"seat": 0, "name": "Ai(1)-Test Red", "deck": "Test Red"},
                        {"seat": 1, "name": "Ai(2)-Test Blue", "deck": "Test Blue"}],
            "result": {"winner": winner, "turns": 3, "ms": 1200, "timedOut": False, "error": None},
            "steps": [{"i": i, "kind": k, "text": t, "state": s} for i, (k, t, s) in enumerate(steps)]}


REPLAY_RUN = "replay-20261210-120000"
LOG_RUN = "forge-20261209-110000"
MULTI_RUN = "forge-20261208-100000"  # 一批裡有兩組對戰
GREEN_LOG = LOG.replace("Mono Red (test)", "Mono Green (test)")

# 繁中印刷的快取：有繁中版的兩張，其他查過了沒有（None），切到繁中時不會連 Scryfall
ZHT = {
    "mountain": {"set": "M21", "released": "2020-07-03", "name": "山脈", "type_line": "基本地 ～山脈", "text": "",
                 "image": {}, "faces": []},
    "lightning strike": {"set": "M19", "released": "2018-07-13", "name": "雷擊", "type_line": "瞬間",
                         "text": "雷擊對任意一個目標造成3點傷害。", "image": {}, "faces": []},
}


def add_forge_styles(root: Path, *names: str) -> None:
    """假的 Forge 裝了哪些設定檔（對打頁和店家賽的風格選單看 res/ai）。"""
    ai = root / "no-forge" / "res" / "ai"
    ai.mkdir(parents=True, exist_ok=True)
    for n in names:
        (ai / f"{n}.ai").write_text("PLAY_AGGRO=false\nFLAT_MC_TURN_BUDGET_MS=2000\n", encoding="utf-8")


def build_project(root: Path) -> Path:
    (root / "decks").mkdir(parents=True)
    for name, text in (("red.txt", RED), ("blue.txt", BLUE), ("tiny.txt", TINY)):
        (root / "decks" / name).write_text(text, encoding="utf-8")
    rec = root / "results" / REPLAY_RUN
    (rec / "games").mkdir(parents=True)
    (rec / "decks").mkdir()
    (rec / "decks" / "red.txt").write_text(RED, encoding="utf-8")
    (rec / "decks" / "blue.txt").write_text(BLUE, encoding="utf-8")
    games = []
    for i, winner in enumerate((0, 1, 0)):
        game = replay_game(i, winner)
        fname = f"game-{i:03d}.json.gz"
        with gzip.open(rec / "games" / fname, "wt", encoding="utf-8") as f:
            json.dump(game, f)
        games.append({"index": i, "file": fname, "winner": winner, "turns": 3, "ms": 1200, "steps": len(game["steps"])})
    (rec / "run.json").write_text(json.dumps({"deck": "Test Red", "opponent": "Test Blue", "games": games,
                                              "seed": 7, "finished": True}), encoding="utf-8")
    logs = root / "results" / LOG_RUN / "logs"
    logs.mkdir(parents=True)
    (logs / "a__vs__b__000.log").write_text(LOG, encoding="utf-8")
    multi = root / "results" / MULTI_RUN / "logs"
    multi.mkdir(parents=True)
    (multi / "a__vs__b__000.log").write_text(LOG, encoding="utf-8")
    (multi / "c__vs__b__000.log").write_text(GREEN_LOG, encoding="utf-8")
    cache = root / "data" / "cache"
    cache.mkdir(parents=True)
    zht = {norm(c["name"]): ZHT.get(norm(c["name"])) for c in CARD_LIST}
    (cache / "cards-zht.json").write_text(json.dumps(zht, ensure_ascii=False), encoding="utf-8")
    def human(id, colors, maker):  # 衍生物也不連網：兩種 Human，只有一種是測試用的牌產生的
        return {"id": id, "name": "Human", "type_line": "Token Creature — Human", "oracle_text": "", "colors": colors,
                "images": {"normal": "https://cards.scryfall.io/x.jpg", "art_crop": "https://cards.scryfall.io/y.jpg"},
                "makers": [maker]}

    (cache / "tokens.json").write_text(json.dumps({"human": [human("wrong", ["R"], "other card"),
                                                             human("right", ["W"], "soul-scar mage")]}), encoding="utf-8")
    return root


@dataclass
class Site:
    url: str
    root: Path
    trashed: list[str] = field(default_factory=list)
    app: object = None  # viewer 的 FastAPI app（app.state.llm_slots 是 LLM 名額表）
    db: CardDB | None = None  # 卡片資料（假的快取），測試可以改裡面的牌


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def site(tmp_path: Path, monkeypatch) -> Site:
    with serve_site(tmp_path / "project", monkeypatch) as out:
        yield out


@contextmanager
def serve_site(folder: Path, monkeypatch):
    """開一個假專案的 viewer。跟朋友打的測試會開兩個，當成兩台電腦。"""
    root = build_project(folder)
    # 第一次打開的安裝步驟會蓋住整頁：測試預設當作已經看過
    (root / "data" / "viewer-settings.json").write_text('{"deckanvil.welcomeSeen": "1"}', encoding="utf-8")
    db = CardDB(root / "data" / "cache" / "cards.json")
    db.cards = dict(CARDS)

    def ensure(names):  # 不連網：快取裡沒有就當作 Scryfall 找不到
        missing = [n for n in names if n not in db]
        if missing:
            raise CardNotFound("、".join(missing))

    monkeypatch.setattr(db, "ensure", ensure)
    out = Site("", root, db=db)

    def fake_trash(path: Path) -> None:  # 不真的丟進資源回收筒
        out.trashed.append(path.name)
        path.unlink() if path.is_file() else __import__("shutil").rmtree(path)

    monkeypatch.setattr(viewer_server, "trash", fake_trash)
    monkeypatch.setattr(viewer_server, "recycle_problem", lambda path: None)
    # LLM 駕駛的模型清單：不連這台電腦的 Ollama、不查 Claude 憑證，每台電腦結果一樣
    monkeypatch.setattr(viewer_server.pilot_settings, "ollama_models", lambda host="": {
        "ok": True, "models": [{"id": "llama-test:8b", "size_gb": 4.9, "params": "8B", "quant": "Q4_K_M", "thinking": False}]})
    monkeypatch.setattr(viewer_server.pilot_settings, "claude_credentials", lambda: {"ok": True, "source": "測試用憑證"})
    compat = viewer_server.pilot_settings.openai_compat

    def openai_models(base_url=""):  # OpenAI 相容伺服器：位址是 Ollama 的 11434 埠時回報「這是 Ollama」
        if ":11434" in base_url:
            return {"ok": False, "ollama": True, "error": compat.OLLAMA_HINT, "models": [{"id": "llama-test:8b"}]}
        return {"ok": True, "models": [{"id": "local-model"}]}

    monkeypatch.setattr(compat, "list_models", openai_models)
    # 安裝引導：不看這台電腦有沒有 Java（安裝本身由測試換掉 forgeupdate.update）
    monkeypatch.setattr(forgesetup, "java_status", lambda env: {"ok": True, "version": "測試用 Java 17", "problem": None})
    app = create_app(root, ForgeEnv(root / "no-forge", root / "forge-user"), db)
    out.app = app
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            pytest.fail("viewer 沒有啟動")
        time.sleep(0.02)
    out.url = f"http://127.0.0.1:{port}/"
    yield out
    server.should_exit = True
    thread.join(timeout=10)


def launch_browser(p: Playwright, args: tuple[str, ...] = ()) -> Browser:
    problems = []
    for channel in ("msedge", "chrome", None):  # None：playwright 自己下載的 Chromium
        try:
            return p.chromium.launch(channel=channel, headless=True, args=list(args))
        except Exception as e:  # noqa: BLE001 - 每一種都試，最後一起報
            problems.append(f"{channel or 'chromium'}：{str(e).splitlines()[0]}")
    pytest.fail("找不到可以用的瀏覽器（Edge、Chrome 都沒有）。可以執行 uv run playwright install chromium 下載一個。\n"
                + "\n".join(problems))


@pytest.fixture(scope="session")
def playwright() -> Playwright:
    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="session")
def browser(playwright: Playwright) -> Browser:
    b = launch_browser(playwright)
    yield b
    b.close()


@dataclass
class PageErrors:
    """網頁上的 JS 錯誤。預期會出現的（例如故意讓 API 失敗）用 allow() 排除。"""

    seen: list[str] = field(default_factory=list)
    allowed: list[str] = field(default_factory=list)

    def allow(self, text: str) -> None:
        self.allowed.append(text)

    def unexpected(self) -> list[str]:
        return [e for e in self.seen if not any(a in e for a in self.allowed)]


@pytest.fixture
def errors() -> PageErrors:
    return PageErrors()


@pytest.fixture
def page(browser: Browser, site: Site, errors: PageErrors) -> Page:
    with open_page(browser, site, errors) as pg:
        yield pg


@contextmanager
def open_page(browser: Browser, site: Site, errors: PageErrors):
    """一個新的瀏覽器設定檔，打開 site；結束時檢查有沒有 JS 錯誤。"""
    ctx = browser.new_context(viewport={"width": 1280, "height": 900}, locale="zh-TW")
    pg = ctx.new_page()
    pg.set_default_timeout(TIMEOUT_MS)
    pg.on("pageerror", lambda e: errors.seen.append(f"pageerror: {e}"))
    # 「Failed to load resource」不附網址，改由 response 記下是哪個網址失敗
    pg.on("console", lambda m: m.type == "error" and not m.text.startswith("Failed to load resource")
          and errors.seen.append(f"console: {m.text}"))
    pg.on("response", lambda r: r.status >= 400 and errors.seen.append(f"HTTP {r.status} {r.request.method} {r.url}"))
    # 重新整理、關分頁時還沒回來的請求會被瀏覽器中斷（ERR_ABORTED），那不是錯誤
    pg.on("requestfailed", lambda r: "ERR_ABORTED" not in (r.failure or "")
          and errors.seen.append(f"request failed: {r.url} {r.failure}"))
    pg.goto(site.url)
    wait_js(pg, "typeof showTab === 'function'")
    yield pg
    ctx.close()
    assert not errors.unexpected(), "網頁上出現 JS 錯誤：\n" + "\n".join(errors.unexpected())


def block_storage(page: Page) -> None:
    """瀏覽器設定擋住網站資料：連讀 window.localStorage 都會丟錯（跟真的 Edge、Chrome 一樣）。會重新整理。"""
    page.add_init_script("""for (const k of ["localStorage", "sessionStorage"])
      Object.defineProperty(window, k, { configurable: true, get() {
        throw new DOMException(`Failed to read the '${k}' property from 'Window': Access is denied for this document.`, "SecurityError");
      } });""")
    page.reload()
    wait_js(page, "typeof showTab === 'function'")


def saved(page: Page, *names: str) -> list[str | None]:
    """網頁記住的設定（名稱不含 deckanvil.）。"""
    return page.evaluate("names => names.map((n) => store('deckanvil.' + n))", list(names))


def set_saved(page: Page, **values: str | None) -> None:
    """改網頁記住的設定（None 是刪掉），等存進檔案。之後要重新整理才會套用。"""
    page.evaluate("kv => { for (const k in kv) store('deckanvil.' + k, kv[k]); }", values)
    wait_js(page, "Prefs.saved()")


def wait_js(page: Page, expression: str, timeout: float = 30) -> None:
    """等網頁裡的運算式成立。Playwright 的 wait_for_function 在網頁裡用 eval，會被網頁的 CSP 擋下。"""
    end = time.monotonic() + timeout
    while not page.evaluate(expression):
        assert time.monotonic() < end, f"等不到：{expression}"
        page.wait_for_timeout(20)


class Held:
    """扣住一個 API 回應，每次都能重現「回應比較晚到」：放行之前網頁都等不到。只扣第一個符合的請求，之後的照常。

    fetched=True：伺服器馬上處理，扣住的是處理完的回應，所以內容是扣住那時候的；False：連請求都還沒送到伺服器。"""

    def __init__(self, page: Page, url: str, method: str = "GET", fetched: bool = True):
        self.page, self.url, self.method, self.fetched = page, url, method, fetched
        self.route = self.response = None
        self.ready = False
        page.route(url, self._hold)

    def _hold(self, route) -> None:
        if self.route is not None or route.request.method != self.method:
            return route.fallback()
        self.route = route
        if self.fetched:
            self.response = route.fetch()
        self.ready = True

    def wait(self) -> None:
        """等網頁送出這個請求。"""
        end = time.monotonic() + 10
        while not self.ready:
            assert time.monotonic() < end, "網頁沒有送出要扣住的請求"
            self.page.wait_for_timeout(20)

    def release(self) -> None:
        """放行，等網頁收到、處理完；之後不再攔這個網址（攔著的話，測試在 time.sleep 等檔案時請求會送不出去）。"""
        self.wait()
        asked = self.route.request
        with self.page.expect_response(lambda r: r.url == asked.url and r.request.method == asked.method):
            self.route.fulfill(response=self.response) if self.response else self.route.continue_()
        self.page.unroute(self.url, self._hold)
        self.page.wait_for_timeout(200)


def open_tab(page: Page, name: str) -> None:
    """點上方的分頁（結果／對打／跟朋友打／店家賽／牌組／設定）。"""
    page.click(f'.tabs button[data-tab="{name}"]')


# 1×1 的 PNG：測試卡圖相關功能時代替 Scryfall 的卡圖（不連網）
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")


def fake_card_images(page: Page) -> list[str]:
    """攔下卡圖請求，回傳一張小圖；回傳的 list 會記下要了哪些卡圖。"""
    asked: list[str] = []

    def handle(route):
        asked.append(route.request.url)
        route.fulfill(status=200, content_type="image/png", body=PNG)

    page.route("**/api/card-image**", handle)
    return asked


def turn_on_images(page: Page, table_art: bool = False) -> None:
    """設定 → 顯示：打開「顯示 Scryfall 卡圖」（和「牌桌顯示卡圖」），再回到原本的分頁。"""
    back = page.evaluate("document.querySelector('.tabs button[aria-selected=true]').dataset.tab")
    open_tab(page, "settings")
    page.click('#tab-settings .subtabs button[data-sub="display"]')
    page.check("#opt-images")
    if table_art:
        page.check("#opt-table-art")
    open_tab(page, back)
