"""整個網頁共通的：分頁、深色模式、舊設定搬家、卡圖預覽、沒存的改動。"""

from __future__ import annotations

import re

from conftest import Site, fake_card_images, open_tab, turn_on_images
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
    for name in ("battle", "tournament", "decks", "settings", "replay"):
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
def test_old_settings_are_moved(page: Page):
    page.evaluate("""() => {
        localStorage.setItem("mtgsim.images", "1");
        localStorage.setItem("mtgsim.hands", "0");
        localStorage.setItem("deckanvil.hands", "1");  // 新的已經有值：不被舊的蓋掉
    }""")
    page.reload()
    page.wait_for_function("typeof showTab === 'function'")
    keys = page.evaluate("Object.keys(localStorage).filter((k) => k.startsWith('mtgsim.'))")
    assert keys == []
    assert page.evaluate("[localStorage.getItem('deckanvil.images'), localStorage.getItem('deckanvil.hands')]") == ["1", "1"]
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
