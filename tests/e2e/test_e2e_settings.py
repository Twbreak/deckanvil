"""設定頁：子分頁、顯示、卡片語言、詞彙表、LLM 駕駛、依電腦配置設定、快取。

LLM 駕駛的模型清單是 conftest 給的固定假資料（不連 Ollama、不查 Claude 憑證）。
測試不會按「試問一題」（那會真的呼叫模型），那是清單上的手動項目。
"""

from __future__ import annotations

import json
import re

from conftest import Site, open_tab
from featuremark import feature
from playwright.sync_api import Page, expect

from test_e2e_replay import board_card, open_game


def open_sub(page: Page, sub: str) -> None:
    open_tab(page, "settings")
    page.click(f'#tab-settings .subtabs button[data-sub="{sub}"]')
    expect(page.locator(f"#sub-{sub}")).to_have_class(re.compile(r"\bactive\b"))


@feature("settings.tabs")
def test_subtabs_remember_the_last_one(page: Page):
    open_tab(page, "settings")
    expect(page.locator("#sub-display")).to_have_class(re.compile(r"\bactive\b"))
    for sub in ("language", "pilot", "battle", "cache", "display"):
        page.click(f'#tab-settings .subtabs button[data-sub="{sub}"]')
        expect(page.locator(f"#sub-{sub}")).to_have_class(re.compile(r"\bactive\b"))
        expect(page.locator(f'#tab-settings .subtabs button[data-sub="{sub}"]')).to_have_attribute("aria-selected", "true")
    page.click('#tab-settings .subtabs button[data-sub="cache"]')
    page.reload()
    open_tab(page, "settings")
    expect(page.locator("#sub-cache")).to_have_class(re.compile(r"\bactive\b"))


@feature("settings.display")
def test_display_options_are_remembered(page: Page):
    open_sub(page, "display")
    expect(page.locator("#opt-hands")).to_be_checked()
    expect(page.locator("#opt-table-art")).to_be_disabled()  # 沒開卡圖不能開牌桌卡圖
    page.check("#opt-images")
    expect(page.locator("#opt-table-art")).to_be_enabled()
    page.check("#opt-table-art")
    page.uncheck("#opt-hands")
    page.reload()
    open_sub(page, "display")
    expect(page.locator("#opt-images")).to_be_checked()
    expect(page.locator("#opt-table-art")).to_be_checked()
    expect(page.locator("#opt-hands")).not_to_be_checked()
    page.uncheck("#opt-images")
    expect(page.locator("#opt-table-art")).to_be_disabled()


@feature("settings.card_lang")
def test_official_chinese_card_names(page: Page):
    open_sub(page, "language")
    page.check('input[name="card-lang"][value="zht"]')
    open_game(page)
    page.keyboard.press("End")
    expect(page.locator("#board .side-me .row-lands")).to_contain_text("山脈")
    page.locator("#board .side-me button.pile", has_text="墳墓場 1").click()
    page.locator("#detail").get_by_text("雷擊").click()
    detail = page.locator("#detail")
    expect(detail.locator("h3")).to_have_text("雷擊")
    expect(detail).to_contain_text("雷擊對任意一個目標造成3點傷害。")
    expect(detail).to_contain_text("官方繁中（M19）")
    expect(detail).to_contain_text("Lightning Strike")  # 英文名另外列出
    expect(board_card(page, "me", "Soul-Scar Mage")).to_be_visible()  # 沒有繁中版的維持英文

    open_sub(page, "language")
    page.check('input[name="card-lang"][value="en"]')
    open_tab(page, "replay")
    expect(page.locator("#board .side-me .row-lands")).to_contain_text("Mountain")
    assert page.evaluate("localStorage.getItem('deckanvil.cardLang')") == "en"


@feature("settings.glossary")
def test_edit_and_reset_glossary(page: Page, site: Site):
    custom = site.root / "data" / "glossary-zht.txt"
    open_sub(page, "language")
    text = page.locator("#gl-text")
    expect(text).not_to_have_value("")
    expect(page.locator("#gl-msg")).to_contain_text("預設詞彙表")
    text.press("End")
    text.press("Control+End")
    text.type("\nTestword = 測試詞")
    expect(page.locator("#gl-msg")).to_have_text("尚未儲存")
    page.click("#gl-save")
    expect(page.locator("#gl-msg")).to_contain_text("已儲存到 data/glossary-zht.txt")
    assert "Testword = 測試詞" in custom.read_text(encoding="utf-8")

    page.reload()
    open_sub(page, "language")
    expect(page.locator("#gl-msg")).to_contain_text("改過的詞彙表")
    page.once("dialog", lambda d: d.accept())
    page.click("#gl-reset")
    expect(page.locator("#gl-msg")).to_have_text("已改回預設詞彙表")
    assert not custom.exists()
    expect(text).not_to_contain_text("Testword")


@feature("settings.pilot")
def test_add_save_and_delete_pilot(page: Page, site: Site):
    path = site.root / "data" / "pilot-settings.json"
    open_sub(page, "pilot")
    expect(page.locator("#pilot-list li")).to_have_count(2)  # 預設的兩個駕駛
    page.click("#pilot-new")
    picker = page.locator("#pilot-picker")
    expect(picker).to_be_visible()
    expect(picker.locator('[data-status="ollama"]')).to_contain_text("找到 1 個模型")
    expect(picker.locator('[data-status="claude"]')).to_contain_text("測試用憑證")
    page.click('.pilot-type[data-backend="ollama"]')

    form = page.locator("#pilot-form")
    expect(form).to_be_visible()
    expect(page.locator("#pf-model")).to_have_value("llama-test:8b")
    expect(page.locator("#pf-dirty")).to_be_visible()
    expect(page.locator("#pilot-list")).to_contain_text("●未儲存")
    page.fill("#pf-name", "測試駕駛")
    page.locator("#pf-stops-scale button", has_text="加強").click()
    expect(page.locator("#pf-stops-scale button", has_text="加強")).to_have_attribute("aria-pressed", "true")
    form.get_by_role("button", name="儲存").click()
    expect(page.locator("#pf-msg")).to_contain_text("已儲存")
    expect(page.locator("#pf-dirty")).to_be_hidden()
    saved = {p["name"]: p for p in json.loads(path.read_text(encoding="utf-8"))["profiles"]}
    assert saved["測試駕駛"]["model"] == "llama-test:8b" and saved["測試駕駛"]["stops"] == "standard"

    page.once("dialog", lambda d: d.accept())
    page.click("#pf-delete")
    expect(page.locator("#pf-msg")).to_contain_text("已刪除「測試駕駛」")
    names = [p["name"] for p in json.loads(path.read_text(encoding="utf-8"))["profiles"]]
    assert "測試駕駛" not in names and len(names) == 2


@feature("settings.pilot.openai")
def test_openai_compatible_pilot(page: Page, site: Site):
    path = site.root / "data" / "pilot-settings.json"
    open_sub(page, "pilot")
    page.click("#pilot-new")
    expect(page.locator('#pilot-picker [data-status="openai"]')).to_contain_text("有 1 個模型")
    page.click('.pilot-type[data-backend="openai"]')

    expect(page.locator("#pf-kind")).to_have_text("OpenAI 相容伺服器")
    expect(page.locator("#pf-base-url")).to_have_value("http://127.0.0.1:1234/v1")
    expect(page.locator("#pf-model")).to_have_value("local-model")
    expect(page.locator("#pf-warn")).to_be_hidden()
    page.click(".pf-advanced summary")
    expect(page.locator("#pf-host")).to_be_hidden()  # Ollama 位址只有 Ollama 駕駛用得到
    expect(page.locator("#pf-ctx-hint")).to_contain_text("伺服器")

    # 位址填成 Ollama：提示改用 Ollama 駕駛（Ollama 的 /v1 會默默截斷 prompt）
    page.fill("#pf-base-url", "http://127.0.0.1:11434/v1")
    page.locator("#pf-base-url").press("Tab")
    expect(page.locator("#pf-warn")).to_contain_text("改用「本機模型（Ollama）」")
    page.fill("#pf-base-url", "http://127.0.0.1:8080/v1/")
    page.locator("#pf-base-url").press("Tab")
    expect(page.locator("#pf-warn")).to_be_hidden()

    page.locator("#pilot-form").get_by_role("button", name="儲存").click()
    expect(page.locator("#pf-msg")).to_contain_text("已儲存")
    expect(page.locator("#pilot-list")).to_contain_text("OpenAI 相容・local-model")
    saved = next(p for p in json.loads(path.read_text(encoding="utf-8"))["profiles"] if p["backend"] == "openai")
    assert saved["base_url"] == "http://127.0.0.1:8080/v1" and saved["model"] == "local-model"
    assert saved["name"] == "local-model（OpenAI 相容）"


@feature("settings.sysinfo")
def test_detect_hardware_sets_parallel(page: Page):
    open_sub(page, "battle")
    expect(page.locator("#sys-detect")).to_be_disabled()  # 大量對局才用得到
    page.check("#opt-bulk")
    page.click("#sys-detect")
    dialog = page.locator("#sys-consent")
    expect(dialog).to_be_visible()
    expect(page.locator("#sysc-cancel")).to_be_focused()  # 先問過才讀
    page.click("#sysc-ok")
    result = page.locator("#sys-result")
    expect(result).to_contain_text("已設定成同時跑")
    n = re.search(r"同時跑 (\d+) 個", result.inner_text()).group(1)
    expect(page.locator("#opt-parallel")).to_have_value(n)
    assert page.evaluate("localStorage.getItem('deckanvil.parallel')") == n


@feature("settings.cache")
def test_cache_sizes_and_clear(page: Page, site: Site):
    open_sub(page, "cache")
    expect(page.locator("#cache-total")).to_contain_text("伺服器快取共")
    zht = page.locator("#cache-list .cache-item", has_text="官方繁中卡牌資料")
    expect(zht).to_contain_text("查過 8 張：有繁中版 2 張、沒有 6 張")
    expect(page.locator("#cache-list")).to_contain_text("機翻結果（這個瀏覽器）")
    zht.get_by_role("button", name="重查沒有繁中版的牌").click()
    expect(page.locator("#cache-msg")).to_have_text("重查沒有繁中版的牌：清掉 6 項")
    expect(zht).to_contain_text("查過 2 張")
    saved = json.loads((site.root / "data" / "cache" / "cards-zht.json").read_text(encoding="utf-8"))
    assert sorted(saved) == ["lightning strike", "mountain"]
