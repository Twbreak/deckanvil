"""整個網頁共通的：分頁、深色模式、舊設定搬家、卡圖預覽、沒存的改動。"""

from __future__ import annotations

import json
import re
import threading
import time

from conftest import MULTI_RUN, PNG, REPLAY_RUN, Site, fake_card_images, open_tab, saved, turn_on_images, wait_js
from featuremark import feature
from playwright.sync_api import Page, expect

from test_e2e_replay import board_card, open_game

UNLOAD_BLOCKED = """() => {
    const e = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(e);
    return e.defaultPrevented;
}"""


@feature("app.tabs")
def test_top_tabs(page: Page):
    expect(page.locator("#tab-replay")).to_have_class(re.compile(r"\bactive\b"))
    for name in ("battle", "room", "tournament", "decks", "settings", "replay"):
        open_tab(page, name)
        expect(page.locator(f"#tab-{name}")).to_have_class(re.compile(r"\bactive\b"))
        expect(page.locator(f'.tabs button[data-tab="{name}"]')).to_have_attribute("aria-selected", "true")
        expect(page.locator("section.tab.active")).to_have_count(1)
    open_tab(page, "decks")
    page.reload()  # 一打開一律在「結果」
    expect(page.locator("#tab-replay")).to_have_class(re.compile(r"\bactive\b"))


@feature("app.dark")
def test_dark_mode_follows_the_system(page: Page):
    bg = "getComputedStyle(document.body).backgroundColor"
    page.emulate_media(color_scheme="light")
    light = page.evaluate(bg)
    page.emulate_media(color_scheme="dark")
    dark = page.evaluate(bg)
    assert light != dark

    def brightness(css: str) -> int:
        return sum(int(x) for x in re.findall(r"\d+", css)[:3])

    assert brightness(dark) < brightness(light)


@feature("app.legacy_keys")
def test_old_settings_are_moved(page: Page, site: Site):
    (site.root / "data" / "viewer-settings.json").unlink()  # 還沒用過新版
    page.evaluate("""() => {
        localStorage.setItem("mtgsim.images", "1");
        localStorage.setItem("mtgsim.hands", "0");
        localStorage.setItem("deckanvil.hands", "1");  // 新的已經有值：不被舊的蓋掉
        localStorage.setItem("deckanvil.welcomeSeen", "1");
    }""")
    page.reload()
    wait_js(page, "typeof showTab === 'function'")
    keys = page.evaluate("Object.keys(localStorage).filter((k) => k.startsWith('mtgsim.'))")
    assert keys == []
    assert saved(page, "images", "hands") == ["1", "1"]
    open_tab(page, "settings")
    expect(page.locator("#opt-images")).to_be_checked()


@feature("app.preview")
def test_hover_preview_needs_images_on(page: Page):
    fake_card_images(page)
    open_game(page)
    page.keyboard.press("End")
    preview = page.locator("#card-preview")
    board_card(page, "me", "Soul-Scar Mage").hover()
    page.wait_for_timeout(500)
    expect(preview).to_be_hidden()  # 沒開卡圖不預覽

    turn_on_images(page)
    board_card(page, "me", "Soul-Scar Mage").hover()
    expect(preview).to_be_visible()
    expect(preview.locator(".card-frame.loaded")).to_have_count(1)
    page.mouse.move(5, 5)
    expect(preview).to_be_hidden()

    open_tab(page, "decks")  # 牌組庫的代表牌也能預覽
    page.locator("#deck-groups .dk .dk-cover").first.hover()
    expect(preview).to_be_visible()


RED_ART, BLUE_ART = "Soul-Scar Mage Painter", "Opt Painter"  # 兩副牌代表牌的畫家
WOTC = " © Wizards of the Coast"


def record_decks(page: Page, site: Site) -> None:
    """讓回放結果記得雙方的牌表副本（真的錄的結果都有），卡片才有代表牌。"""
    meta = site.root / "results" / REPLAY_RUN / "run.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    meta.write_text(json.dumps({**data, "deck_snapshots": ["decks/red.txt", "decks/blue.txt"]}), encoding="utf-8")
    page.reload()
    wait_js(page, "typeof showTab === 'function'")


@feature("app.art_credit")
def test_art_credit_next_to_every_cover(page: Page, site: Site):
    """只用插畫的封面：同一個畫面要列出畫家和版權。"""
    record_decks(page, site)
    fake_card_images(page)
    card = page.locator(f'#rg-list .rc[data-run="{REPLAY_RUN}"]')
    expect(card.locator(".rc-art-name").first).to_have_text("Soul-Scar Mage")
    expect(page.locator(".art-credit")).to_have_count(0)  # 沒開卡圖：沒有插畫，不標

    turn_on_images(page)
    both = f"插畫：{RED_ART}、{BLUE_ART}{WOTC}"
    expect(card.locator(".art-credit")).to_have_text(both)
    card.click()
    expect(page.locator("#run-head .art-credit")).to_have_text(both)
    page.click('#run-view [data-view="analysis"]')
    expect(page.locator("#ana-decks .rc-art img")).to_have_count(2)
    expect(page.locator("#ana-credit")).to_be_hidden()  # 同樣的兩張圖，上面標過了不重複

    open_tab(page, "battle")
    for side, artist in (("red", RED_ART), ("blue", BLUE_ART)):
        deck = page.locator("#tab-battle .bt-deck", has_text=f"{side}.txt")
        expect(deck.locator(".art-credit")).to_have_text(f"插畫：{artist}{WOTC}")
    page.click("#bt-mine-deck")
    expect(page.locator("#dp-list .dk", has_text="red.txt").locator(".art-credit")).to_have_text(f"插畫：{RED_ART}{WOTC}")
    page.keyboard.press("Escape")
    open_tab(page, "room")
    expect(page.locator("#rm-deck .art-credit")).to_have_text(re.compile(f"^插畫：({RED_ART}|{BLUE_ART}){WOTC}$"))

    open_tab(page, "decks")
    red = page.locator("#deck-groups .dk", has_text="red.txt")
    expect(red.locator(".art-credit")).to_have_text(f"插畫：{RED_ART}{WOTC}")
    red.click()
    expect(page.locator(".dv-top .art-credit")).to_have_text(f"插畫：{RED_ART}{WOTC}")

    open_tab(page, "settings")
    page.uncheck("#opt-images")
    open_tab(page, "decks")
    expect(page.locator(".dv-top")).to_be_visible()
    expect(page.locator(".dv-top .art-credit")).to_have_count(0)


@feature("app.art_credit")
def test_art_credit_for_a_batch_lists_the_other_decks(page: Page, site: Site):
    """一批好幾組對戰：標頭只有一組的封面，分析左欄其他牌組的小圖另外列，寫明是哪張牌。"""
    run = site.root / "results" / MULTI_RUN
    (run / "decks").mkdir()
    for f, card in (("a", "Soul-Scar Mage"), ("b", "Opt"), ("c", "Lightning Strike")):
        (run / "decks" / f"{f}.dck").write_text(f"[metadata]\nName={f}\n[Main]\n30 {card}\n30 Mountain\n", encoding="utf-8")
    green = run / "logs" / "c__vs__b__000.log"
    green.write_text(green.read_text(encoding="utf-8").replace("-d a.dck b.dck", "-d c.dck b.dck"), encoding="utf-8")
    page.reload()
    wait_js(page, "typeof showTab === 'function'")
    fake_card_images(page)
    turn_on_images(page)
    page.locator(f'#rg-list .rc[data-run="{MULTI_RUN}"]', has_text="Mono Red").click()
    expect(page.locator("#run-head .art-credit")).to_have_text(f"插畫：{RED_ART}、{BLUE_ART}{WOTC}")
    page.click('#run-view [data-view="analysis"]')
    expect(page.locator("#ana-decks .rc-art img")).to_have_count(3)
    expect(page.locator("#ana-credit")).to_have_text(f"插畫：Lightning Strike（Lightning Strike Painter）{WOTC}")


@feature("app.art_credit")
def test_art_credit_when_artist_or_image_is_missing(page: Page, site: Site, errors):
    """查不到畫家照實寫；圖載不到就沒有插畫，不標畫家。"""
    site.db.cards["soul-scar mage"] = {**site.db.cards["soul-scar mage"], "artist": None}
    errors.allow("card-image")
    record_decks(page, site)

    def handle(route):
        if "name=Opt" in route.request.url:
            route.fulfill(status=404, body="")
        else:
            route.fulfill(status=200, content_type="image/png", body=PNG)

    page.route("**/api/card-image**", handle)
    turn_on_images(page)
    card = page.locator(f'#rg-list .rc[data-run="{REPLAY_RUN}"]')
    expect(card.locator(".rc-art img")).to_have_count(1)
    expect(card.locator(".art-credit")).to_have_text(f"插畫：查不到畫家{WOTC}")


@feature("app.unsaved_guard")
def test_unsaved_changes_block_leaving(page: Page, site: Site):
    assert page.evaluate(UNLOAD_BLOCKED) is False
    open_tab(page, "decks")
    page.locator("#deck-groups .dk", has_text="Test Red").click()
    page.click("#dd-edit")
    page.locator("#deck-text").press("Control+End")
    page.locator("#deck-text").type("\n1 Mountain")
    assert page.evaluate(UNLOAD_BLOCKED) is True
    page.once("dialog", lambda d: d.accept())
    page.click("#deck-cancel")
    assert page.evaluate(UNLOAD_BLOCKED) is False

    open_tab(page, "settings")
    page.click('#tab-settings .subtabs button[data-sub="pilot"]')
    page.locator("#pilot-list li button").first.click()
    page.fill("#pf-name", "改過的名字")
    assert page.evaluate(UNLOAD_BLOCKED) is True


def ask_to_quit(page: Page, answer: bool) -> str:
    """按「結束」，回答確認框；回傳框裡寫了什麼。"""
    asked = []
    page.once("dialog", lambda d: (asked.append(d.message), d.accept() if answer else d.dismiss()))
    page.click("#app-quit")
    expect(page.locator("#app-quit")).to_be_enabled()
    return asked[0]


@feature("app.quit")
def test_quit_button(page: Page, site: Site):
    expect(page.locator("#app-quit")).to_be_hidden()  # 沒有開放結束（例如給區域網路用）
    done = threading.Event()
    site.app.state.quit = done.set
    page.reload()
    expect(page.locator("#app-quit")).to_be_visible()
    page.evaluate("window.close = () => { window.closedByApp = true; }")
    assert ask_to_quit(page, False) == "要結束 DeckAnvil 嗎？"
    expect(page.locator("#app-ended")).to_be_hidden()
    assert not done.is_set()

    open_tab(page, "decks")
    page.click("#deck-new")
    page.fill("#deck-text", "60 Mountain")
    assert "沒儲存的改動" in ask_to_quit(page, True)
    expect(page.locator("#app-ended")).to_contain_text("已經結束")
    assert done.wait(5) and page.evaluate("window.closedByApp")
    assert not page.evaluate(UNLOAD_BLOCKED)  # 剛剛問過了，關視窗時不再問一次


@feature("app.autoquit")
def test_page_says_when_it_opens_and_closes(page: Page, site: Site):
    pages = site.app.state.presence.pages

    def becomes(n: int) -> None:
        end = time.monotonic() + 5
        while len(pages) != n:
            assert time.monotonic() < end, pages
            page.wait_for_timeout(20)

    becomes(1)
    [first] = pages
    page.reload()
    end = time.monotonic() + 5
    while first in pages or len(pages) != 1:  # 舊的走了、新的來了
        assert time.monotonic() < end, pages
        page.wait_for_timeout(20)
    pages.clear()  # 更新後換了一個程式，不知道原本開了哪些：回到這個網頁時要再說一次
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    becomes(1)
    page.goto(site.url + "static/license.txt")
    becomes(0)
