"""設定頁：子分頁、顯示、下載牌組卡圖、卡片語言、詞彙表、LLM 駕駛、依電腦配置設定、快取、聲明。

LLM 駕駛的模型清單是 conftest 給的固定假資料（不連 Ollama、不查 Claude 憑證）。
測試不會按「試問一題」（那會真的呼叫模型），那是清單上的手動項目。
"""

from __future__ import annotations

import io
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest
from conftest import CARDS, PNG, Held, Site, open_tab, saved
from deckanvil.pilot import apikeys
from fakeplatform import KEYS, FakePlatform, use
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
    for sub in ("language", "pilot", "battle", "cache", "updates", "notice", "display"):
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
    assert saved(page, "cardLang") == ["en"]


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


@feature("settings.glossary")
def test_glossary_reload_keeps_unsaved_edits(page: Page, site: Site):
    """每次切到「卡片語言」都會重新載入詞彙表；回應在打字或儲存之後才到，也不能蓋掉「尚未儲存」和剛存的內容。"""
    text, msg = page.locator("#gl-text"), page.locator("#gl-msg")
    expect(text).not_to_have_value("")  # 打開網頁時的第一次載入
    open_sub(page, "language")
    expect(msg).to_contain_text("預設詞彙表")
    held = []

    def reload_late() -> None:
        """切走再切回來，扣住重新載入的回應。"""
        open_sub(page, "display")
        page.route("**/api/glossary", lambda route: held.append((route, route.fetch())), times=1)
        open_sub(page, "language")
        while not held:
            page.wait_for_timeout(20)

    def let_go() -> None:
        route, response = held.pop()
        with page.expect_response("**/api/glossary"):
            route.fulfill(response=response)
        page.wait_for_timeout(100)  # 等網頁處理完回應

    reload_late()
    text.press("Control+End")
    text.type("\nTestword = 測試詞")
    let_go()
    expect(msg).to_have_text("尚未儲存")
    assert "Testword = 測試詞" in text.input_value()

    reload_late()  # 這次的回應是儲存前的舊內容
    page.click("#gl-save")
    expect(msg).to_contain_text("已儲存到 data/glossary-zht.txt")
    let_go()
    expect(msg).to_contain_text("已儲存到 data/glossary-zht.txt")
    assert "Testword = 測試詞" in text.input_value()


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


@feature("settings.pilot.helpers")
def test_notes_are_on_and_rehearsal_is_off_by_default(page: Page, site: Site):
    path = site.root / "data" / "pilot-settings.json"
    open_sub(page, "pilot")
    page.click("#pilot-new")
    page.click('.pilot-type[data-backend="ollama"]')
    page.fill("#pf-name", "開關駕駛")
    form, notes, rehearsal = page.locator("#pilot-form"), page.get_by_label("賽前筆記"), page.get_by_label("沙盤推演")
    expect(notes).to_be_checked()
    expect(rehearsal).not_to_be_checked()
    expect(form).to_contain_text("這副牌的小抄")
    expect(form).to_contain_text("試走幾種打法")

    def save() -> dict:
        form.get_by_role("button", name="儲存").click()
        expect(page.locator("#pf-msg")).to_contain_text("已儲存")
        expect(page.locator("#pf-dirty")).to_be_hidden()
        return next(p for p in json.loads(path.read_text(encoding="utf-8"))["profiles"] if p["name"] == "開關駕駛")

    saved = save()
    assert "cheatsheet" not in saved and "tactics" not in saved
    notes.uncheck()
    rehearsal.check()
    expect(page.locator("#pf-dirty")).to_be_visible()
    saved = save()
    assert saved["cheatsheet"] is False and saved["tactics"] is True
    page.reload()
    open_sub(page, "pilot")
    page.locator("#pilot-list li", has_text="開關駕駛").click()
    expect(notes).not_to_be_checked()
    expect(rehearsal).to_be_checked()
    notes.check()
    assert "cheatsheet" not in save()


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


@pytest.fixture
def chatgpt(monkeypatch):
    """假的 ChatGPT 官方 API。"""
    server = FakePlatform(KEYS["chatgpt"], models=["gpt-6.2-sol", "gpt-6-luna", "gpt-7-new"])
    use(monkeypatch, "chatgpt", server)
    yield server
    server.close()


def add_cloud_pilot(page: Page, backend: str) -> None:
    page.click("#pilot-new")
    page.click(f'.pilot-type[data-backend="{backend}"]')
    expect(page.locator("#key-panel")).to_be_visible()


@feature("settings.pilot.key", "settings.pilot")
def test_paste_replace_and_delete_an_api_key(page: Page, site: Site, vault, chatgpt):
    key = KEYS["chatgpt"]
    open_sub(page, "pilot")
    page.click("#pilot-new")
    expect(page.locator('#pilot-picker [data-status="chatgpt"]')).to_contain_text("還沒有 API 憑證")
    expect(page.locator('.pilot-type[data-backend="chatgpt"]')).to_contain_text("ChatGPT 訂閱不包含")
    page.click('.pilot-type[data-backend="chatgpt"]')
    panel, state, msg, box = (page.locator(x) for x in ("#key-panel", "#key-state", "#key-msg", "#key-input"))
    expect(panel).to_contain_text("API 用量另外計費，ChatGPT 訂閱不包含")
    expect(panel).to_contain_text("一局會問很多次")
    expect(panel.get_by_role("link", name="在平台設用量上限")).to_have_attribute(
        "href", "https://platform.openai.com/settings/organization/limits")
    expect(page.locator("#pf-warn")).to_contain_text("還沒有憑證")
    expect(page.locator("#pf-base-url")).to_be_hidden()  # 官方平台不能改位址
    expect(page.locator("#pf-model")).to_have_value("gpt-6.2-sol")
    expect(page.locator("#pf-model-hint")).to_contain_text("$2")
    assert box.evaluate("e => getComputedStyle(e).webkitTextSecurity") == "disc"  # 貼的時候旁邊的人看不到

    box.fill(key[:-4] + "ZZZZ")
    page.click("#key-save")
    expect(msg).to_contain_text("不接受這組 API key")
    expect(box).to_have_value("")
    assert not vault.items

    box.fill(key)
    page.click("#key-save")
    expect(msg).to_contain_text("連上 ChatGPT 了")
    expect(msg).to_contain_text("還沒有真的問過模型，請按下面的「試問一題」確認")
    expect(state).to_contain_text("只能更換或刪除")
    expect(box).to_be_hidden()
    expect(page.locator("#pf-warn")).to_be_hidden()
    assert list(vault.items.values()) == [key]
    assert page.locator("#pf-model option").evaluate_all("os => os.map(o => o.value)") == ["gpt-6.2-sol", "gpt-6-luna", "gpt-7-new"]
    page.select_option("#pf-model", "gpt-7-new")
    expect(page.locator("#pf-model-hint")).to_contain_text("沒有這個模型的價格")
    page.select_option("#pf-model", "gpt-6-luna")
    page.locator("#pilot-form").get_by_role("button", name="儲存").click()
    expect(page.locator("#pf-msg")).to_contain_text("已儲存")
    file = (site.root / "data" / "pilot-settings.json").read_text(encoding="utf-8")
    saved = next(p for p in json.loads(file)["profiles"] if p["backend"] == "chatgpt")
    assert saved["model"] == "gpt-6-luna" and key not in file

    page.reload()  # 重新整理之後：還在，但網頁上沒有金鑰
    open_sub(page, "pilot")
    page.locator("#pilot-list button", has_text="GPT-6 Luna").click()
    expect(state).to_contain_text("✓ 已存在")
    assert key not in page.content() and not page.evaluate("k => JSON.stringify({...localStorage, ...sessionStorage}).includes(k)", key)
    page.click("#key-test")
    expect(msg).to_contain_text("這組金鑰可以用。還沒有真的問過模型，請按下面的「試問一題」確認")

    page.click("#key-replace")
    box.fill("sk-another-wrong-key")
    page.click("#key-save")
    expect(msg).to_contain_text("不接受")
    assert list(vault.items.values()) == [key]  # 沒換成功，原本的還在
    page.click("#key-cancel")
    expect(box).to_be_hidden()

    page.once("dialog", lambda d: d.accept())
    page.click("#key-delete")
    expect(msg).to_contain_text("已經從這台電腦刪除")
    expect(state).to_contain_text("還沒有貼上 API key")
    assert not vault.items


@feature("settings.pilot.key", "security.keys")
def test_half_pasted_key_does_not_follow_to_another_platform(page: Page, vault):
    open_sub(page, "pilot")
    add_cloud_pilot(page, "chatgpt")
    page.fill("#key-input", KEYS["chatgpt"])
    add_cloud_pilot(page, "gemini")
    expect(page.locator("#key-title")).to_have_text("Gemini 的 API key")
    expect(page.locator("#key-input")).to_have_value("")
    page.fill("#key-input", KEYS["claude"])  # 貼錯平台
    page.click("#key-save")
    expect(page.locator("#key-msg")).to_contain_text("看起來是 Claude 的金鑰，沒有送出去")
    page.locator("#pilot-list button", has_text="gemma4").click()
    expect(page.locator("#key-panel")).to_be_hidden()  # 本機模型不用金鑰


@feature("settings.pilot.key")
def test_claude_key_panel_shows_the_order_and_what_is_used_now(page: Page):
    open_sub(page, "pilot")
    page.locator("#pilot-list button", has_text="Claude Sonnet").click()
    panel = page.locator("#key-panel")
    expect(panel).to_contain_text("現在用的是：測試用憑證")
    expect(panel).to_contain_text("這裡存的 API key → 環境變數 ANTHROPIC_API_KEY → ANTHROPIC_AUTH_TOKEN → ant auth login")


@feature("settings.pilot.key")
def test_unusable_vault_is_explained(page: Page, monkeypatch):
    def missing():
        raise apikeys.VaultError("系統的密碼庫不能用，所以沒辦法儲存 API key")

    monkeypatch.setattr(apikeys, "_vault", missing)
    open_sub(page, "pilot")
    add_cloud_pilot(page, "gemini")
    expect(page.locator("#key-state")).to_contain_text("系統的密碼庫不能用")
    expect(page.locator("#key-input")).to_be_hidden()


@feature("settings.pilot", "settings.pilot.openai")
@pytest.mark.parametrize("url", ["**/api/pilot/profiles", "**/api/pilot/models*"])
def test_adding_a_pilot_waits_for_the_settings(page: Page, url: str):
    """剛打開 LLM 駕駛、設定或模型清單還沒讀回來就新增：等讀回來再加，不能被蓋掉，也不能沒有模型。"""
    held = Held(page, url)
    open_sub(page, "pilot")
    page.click("#pilot-new")
    page.click('.pilot-type[data-backend="openai"]')
    page.wait_for_timeout(200)
    page.dispatch_event('.pilot-type[data-backend="openai"]', "click")  # 等不及又按一次也只加一個
    held.release()
    expect(page.locator("#pf-kind")).to_have_text("OpenAI 相容伺服器")
    expect(page.locator("#pf-model")).to_have_value("local-model")
    expect(page.locator("#pf-name")).to_have_value("local-model（OpenAI 相容）")
    expect(page.locator("#pilot-list li")).to_have_count(3)  # 原本的兩個加上新的


@feature("settings.pilot", "settings.pilot.openai")
def test_late_model_list_keeps_what_i_am_typing(page: Page):
    """切回 LLM 駕駛會重讀模型清單（連不到伺服器時要好幾秒）；回來時不能把打到一半的字換掉。"""
    add_openai_pilot(page)
    page.click(".pf-advanced summary")
    for field, text in (("#pf-base-url", "http://192.168"), ("#pf-name", "Lab ")):
        open_sub(page, "display")
        held = Held(page, "**/api/pilot/models*")
        open_sub(page, "pilot")
        page.fill(field, "")
        page.locator(field).press_sequentially(text)
        held.release()
        expect(page.locator(field)).to_have_value(text)
        expect(page.locator(field)).to_be_focused()


@feature("settings.pilot.openai")
def test_older_model_list_does_not_replace_the_newer_one(page: Page):
    """位址連改兩次，第一個位址的回應比較晚到：畫面要照後來的位址。"""
    add_openai_pilot(page)
    page.click(".pf-advanced summary")
    box = page.locator("#pf-base-url")
    held = Held(page, re.compile(r"/api/pilot/models\?.*11434%2Fv1"))
    box.fill("http://127.0.0.1:11434/v1")  # 這個位址是 Ollama，會出現警告
    box.press("Tab")
    held.wait()
    with page.expect_response(re.compile(r"/api/pilot/models\?.*8080")):
        box.fill("http://127.0.0.1:8080/v1")
        box.press("Tab")
    held.release()
    expect(page.locator("#pf-warn")).to_be_hidden()
    expect(page.locator("#pf-model")).to_have_value("local-model")


@feature("settings.pilot")
def test_edits_made_while_saving_stay_unsaved(page: Page, site: Site):
    """按了儲存又繼續改：存好的是按下去那時候的內容，之後改的要留在畫面上、標成還沒儲存。"""
    path = site.root / "data" / "pilot-settings.json"
    names = lambda: [p["name"] for p in json.loads(path.read_text(encoding="utf-8"))["profiles"]]  # noqa: E731
    add_openai_pilot(page)
    page.fill("#pf-name", "第一版")
    save = page.locator("#pilot-form").get_by_role("button", name="儲存")
    held = Held(page, "**/api/pilot/profiles", method="PUT")
    save.click()
    held.wait()
    page.fill("#pf-name", "第二版")
    page.select_option("#pf-parallel", "3")
    held.release()
    expect(page.locator("#pf-name")).to_have_value("第二版")
    expect(page.locator("#pf-parallel")).to_have_value("3")
    expect(page.locator("#pf-dirty")).to_be_visible()
    expect(page.locator("#pilot-list")).to_contain_text("第二版")
    assert "第一版" in names()
    save.click()
    expect(page.locator("#pf-dirty")).to_be_hidden()
    assert "第二版" in names() and "第一版" not in names()
    assert json.loads(path.read_text(encoding="utf-8"))["servers"]["http://127.0.0.1:1234/v1"]["parallel"] == 3


@feature("settings.pilot")
@pytest.mark.parametrize("answered", [False, True])
def test_late_model_list_keeps_the_test_question(page: Page, answered: bool):
    """「試問一題」還在等（或剛答完）的時候模型清單才回來：試問的結果要看得到。"""
    add_openai_pilot(page)
    open_sub(page, "display")
    models = Held(page, "**/api/pilot/models*")
    open_sub(page, "pilot")
    answers = []
    page.route("**/api/pilot/test", lambda route: answers.append(route))  # 不真的問模型
    page.click("#pf-test")
    expect(page.locator("#pf-test-result")).to_contain_text("試問中")
    answer = {"matches_expected": True, "ok": True, "choice": "施放 Lightning Strike", "reason": "直接贏",
              "seconds": 1.5, "expected": {"text": "施放 Lightning Strike"}}
    result = page.locator("#pf-test-result")
    if answered:
        answers.pop().fulfill(json=answer)
        expect(result).to_contain_text("✓ 答對了")
        models.release()
    else:
        models.release()
        answers.pop().fulfill(json=answer)
        expect(result).to_contain_text("✓ 答對了")
    expect(result).to_be_visible()


@feature("settings.pilot")
def test_late_model_list_after_deleting_every_pilot(page: Page):
    """改了位址、模型清單還沒回來就把駕駛刪光：回來時沒有駕駛可以填，不能出現 JS 錯誤。"""
    open_sub(page, "pilot")
    expect(page.locator("#pilot-list li")).to_have_count(2)
    page.locator("#pilot-list li").first.click()
    page.click(".pf-advanced summary")
    held = Held(page, "**/api/pilot/models*")
    page.fill("#pf-host", "http://127.0.0.1:11435")
    page.locator("#pf-host").press("Tab")
    page.on("dialog", lambda d: d.accept())
    for left in (1, 0):
        page.click("#pf-delete")
        expect(page.locator("#pilot-list li")).to_have_count(left)
    held.release()
    expect(page.locator("#pilot-form")).to_be_hidden()


@feature("settings.pilot", "replay.step")
def test_sliders_reach_both_ends(page: Page):
    """拉桿（停點、回放的步驟）沒有內距和邊框，拉到底時圓點貼齊兩端，不會留空。"""
    for slider in ("#pf-stops", "#slider"):
        box = page.locator(slider).evaluate(
            "e => { const s = getComputedStyle(e); return [s.paddingLeft, s.paddingRight, s.borderLeftWidth, s.borderRightWidth]; }")
        assert box == ["0px"] * 4, slider


@feature("settings.pilot", "pilot.sampling", "pilot.hide_opponent")
def test_saving_keeps_hand_written_sampling(page: Page, site: Site):
    """表單沒有取樣參數和 hide_opponent 這些欄位；手動寫進設定檔的，從網頁改別的欄位再儲存時要留著。"""
    path = site.root / "data" / "pilot-settings.json"
    extra = {"temperature": 0, "chat_template_kwargs": {"enable_thinking": False}, "keep_prompts": True,
             "hide_opponent": True}
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"version": 1, "profiles": [
        {"id": "vllm", "name": "vLLM", "backend": "openai", "model": "local-model",
         "base_url": "http://127.0.0.1:8000/v1", **extra}]}), encoding="utf-8")
    open_sub(page, "pilot")
    page.locator("#pilot-list li").click()
    page.fill("#pf-name", "改過名字")
    page.locator("#pilot-form").get_by_role("button", name="儲存").click()
    expect(page.locator("#pf-msg")).to_contain_text("已儲存")
    [saved] = json.loads(path.read_text(encoding="utf-8"))["profiles"]
    assert saved["name"] == "改過名字" and {k: saved.get(k) for k in extra} == extra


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
    assert saved(page, "parallel") == [n]


def fake_bench(monkeypatch, speeds: dict[int, float], gate: threading.Event | None = None) -> None:
    """不開 Forge 的實測：每一級回報 speeds[n]（每秒步數）；gate 設了才打完第一級。"""
    from deckanvil.viewer import forgebench, sysinfo
    from deckanvil.viewer.recorder import RecordedGame

    def record(env, mine, opponent, *, games, on_game, cancel, **kw):
        for i in range(games):
            on_game(RecordedGame(index=i, file=f"game-{i:03d}.json.gz", winner=0, turns=5, ms=900, steps=40))
        if gate is not None:
            while not gate.wait(0.05) and not cancel.is_set():
                pass
        else:
            time.sleep(0.3)

    real = forgebench.run_job
    monkeypatch.setattr(forgebench, "install_decks", lambda env, cache_dir, work: (
        [work / "a.txt", work / "b.txt"], [("紅", "a.dck"), ("綠", "b.dck")]))
    monkeypatch.setattr(forgebench, "measure", lambda n, games: forgebench.Level(
        n, len(games), 20.0, round(speeds[n] / 40, 2), speeds[n]))
    monkeypatch.setattr(forgebench, "run_job", lambda job, env, **kw: real(job, env, record=record, **kw))
    monkeypatch.setattr(sysinfo, "cpu_count", lambda: 12)
    monkeypatch.setattr(sysinfo, "forge_memory_cap", lambda xmx: (6, "記憶體夠 6 個"))


@feature("settings.sysinfo.bench")
def test_benchmark_sets_parallel_to_the_measured_best(page: Page, monkeypatch):
    """勾了實測：先照配置設好，再一級一級測，停在不再明顯變快的那一級，設成之前最快的數量並記住。"""
    fake_bench(monkeypatch, {1: 100, 2: 170, 3: 210, 4: 250, 6: 260})
    open_sub(page, "battle")
    page.check("#opt-bulk")
    expect(page.locator("#sys-bench-last")).to_be_hidden()  # 還沒測過
    page.click("#sys-detect")
    expect(page.locator("#sysc-bench")).not_to_be_checked()  # 要自己勾才會開 Forge
    expect(page.locator("#sys-consent")).to_contain_text("約 3～5 分鐘")
    expect(page.locator("#sys-consent")).to_contain_text("不能開對打和店家賽")
    page.check("#sysc-bench")
    page.click("#sysc-ok")
    expect(page.locator("#sys-result")).to_contain_text("已設定成同時跑")  # 配置的建議值照樣先設好
    expect(page.locator("#sys-bench-msg")).to_contain_text("實測中")
    expect(page.locator("#sys-bench-msg")).to_contain_text("最多測到 6 個")
    expect(page.locator("#sys-detect")).to_be_disabled()  # 測的時候不能再按一次
    expect(page.locator("#sys-bench-msg")).to_have_text("已依實測設定成同時跑 4 個 Forge")
    rows = page.locator("#sys-bench-levels tbody tr")
    expect(rows).to_have_count(5)  # 1、2、3、4、6：6 個沒有明顯變快
    expect(rows.nth(0)).to_contain_text("1.0 倍")
    expect(rows.nth(3)).to_contain_text("6.25")  # 每秒打完幾局
    expect(rows.nth(3)).to_contain_text("2.5 倍")
    expect(page.locator("#sys-bench-reasons")).to_contain_text("同時 6 個是 1 個的 2.6 倍，4 個是 2.5 倍：多開 2 個至少要多 0.4 倍才划算")
    expect(page.locator("#sys-bench-stop")).to_be_hidden()
    expect(page.locator("#sys-detect")).to_be_enabled()
    expect(page.locator("#opt-parallel")).to_have_value("4")
    assert saved(page, "parallel") == ["4"]
    expect(page.locator("#sys-bench-last")).to_contain_text("同時 4 個 Forge 最划算")
    page.reload()  # 上次實測的結果會記住
    open_sub(page, "battle")
    expect(page.locator("#sys-bench-last")).to_contain_text("上次實測")
    expect(page.locator("#sys-bench-last")).to_contain_text("同時 4 個 Forge 最划算")
    expect(page.locator("#opt-parallel")).to_have_value("4")


@feature("settings.sysinfo.bench")
def test_benchmark_can_be_stopped_and_blocks_battles(page: Page, site: Site, monkeypatch, errors):
    """實測中不能開對打；按「停止」就停，同時跑幾個維持配置算出來的數量。"""
    gate = threading.Event()
    fake_bench(monkeypatch, {1: 100, 2: 170, 3: 210, 4: 250, 6: 260}, gate)
    open_sub(page, "battle")
    page.check("#opt-bulk")
    page.click("#sys-detect")
    page.check("#sysc-bench")
    page.click("#sysc-ok")
    expect(page.locator("#sys-bench-msg")).to_contain_text("暖機")
    before = page.locator("#opt-parallel").input_value()
    req = urllib.request.Request(site.url + "api/battles", method="POST", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"mine": "decks/red.txt", "opponent": "decks/blue.txt", "games": 1}).encode())
    with pytest.raises(urllib.error.HTTPError) as blocked:
        urllib.request.urlopen(req)
    assert blocked.value.code == 409 and "正在實測" in json.loads(blocked.value.read())["detail"]
    page.click("#sys-bench-stop")
    expect(page.locator("#sys-bench-msg")).to_have_text("實測已停止，沒有改設定")
    expect(page.locator("#opt-parallel")).to_have_value(before)
    expect(page.locator("#sys-bench-last")).to_be_hidden()
    expect(page.locator("#sys-detect")).to_be_enabled()


def add_openai_pilot(page: Page) -> None:
    open_sub(page, "pilot")
    page.click("#pilot-new")
    page.click('.pilot-type[data-backend="openai"]')
    expect(page.locator("#pf-model")).to_have_value("local-model")


@feature("settings.pilot.parallel")
def test_parallel_is_shared_per_server(page: Page, site: Site):
    path = site.root / "data" / "pilot-settings.json"
    add_openai_pilot(page)
    expect(page.locator("#pf-parallel")).to_have_value("1")  # 沒設定過是 1
    expect(page.locator("#pf-parallel-hint")).to_contain_text("http://127.0.0.1:1234/v1）的所有駕駛共用")
    expect(page.locator("#pf-parallel-hint")).to_contain_text("伺服器同時要處理幾個請求，跟停點無關")
    page.select_option("#pf-parallel", "4")
    page.locator("#pilot-form").get_by_role("button", name="儲存").click()
    expect(page.locator("#pf-msg")).to_contain_text("已儲存")
    expect(page.locator("#pf-dirty")).to_be_hidden()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["servers"]["http://127.0.0.1:1234/v1"]["parallel"] == 4

    # 同一台伺服器的另一個駕駛看到一樣的數字；換伺服器位址就是另一台
    page.click("#pilot-new")
    page.click('.pilot-type[data-backend="openai"]')
    expect(page.locator("#pf-parallel")).to_have_value("4")
    page.click(".pf-advanced summary")
    page.fill("#pf-base-url", "http://127.0.0.1:8000/v1")
    page.locator("#pf-base-url").press("Tab")
    expect(page.locator("#pf-parallel")).to_have_value("1")
    expect(page.locator("#pf-parallel-hint")).to_contain_text("http://127.0.0.1:8000/v1")
    page.click("#pf-delete")  # 還沒存的新駕駛直接拿掉（不然重新整理會問要不要離開）

    page.reload()  # 存檔後重新整理還在；Claude 駕駛的說明不一樣
    open_sub(page, "pilot")
    page.locator("#pilot-list button", has_text="local-model").click()
    expect(page.locator("#pf-parallel")).to_have_value("4")
    page.locator("#pilot-list button", has_text="Claude Sonnet").click()
    expect(page.locator("#pf-parallel-hint")).to_contain_text("所有 Claude 駕駛共用")


@feature("settings.pilot.capacity")
def test_detect_capacity(page: Page, site: Site, monkeypatch, errors):
    """偵測：伺服器忙時先問、實測一級一級填表、建議值取最小、套用後要儲存才生效。不連真的伺服器。"""
    from deckanvil.pilot import capacity
    from deckanvil.viewer import sysinfo

    monkeypatch.setattr(capacity, "read_server", lambda profile, timeout=3: capacity.ServerInfo("claude")
                        if profile["backend"] == "claude" else capacity.ServerInfo(
                            "vllm", kv_tokens=200_000, max_model_len=32768, running=2, waiting=0))
    monkeypatch.setattr(sysinfo, "forge_memory_cap",
                        lambda xmx: (6, "可用記憶體 20.0 GB，保留 2 GB、每個 Forge 估 1 GB（實測約 0.5 GB） → 最多 6 個"))

    def fake_level(profile, n, system, user, **kw):
        import time

        time.sleep(0.3)
        speed = {1: 77, 2: 140, 4: 150, 6: 152}[n]  # 2 題以後沒有明顯變快
        return capacity.Level(n, wall=25, requests=n, mean=24.0, slowest=26.0, tok_s=speed, per_req=75, decide=49,
                              input_tokens=2500, output_tokens=2000,
                              waiting=1 if n == 6 else 0, queue_avg=0.1 if n == 6 else 0.0, queue_secs=0.5 if n == 6 else 0.0)

    monkeypatch.setattr(capacity, "probe_prompt", lambda profile, tokenize: ("系統", "盤面"))
    monkeypatch.setattr(capacity, "run_level", fake_level)
    path = site.root / "data" / "pilot-settings.json"
    add_openai_pilot(page)
    page.locator("#pilot-form").get_by_role("button", name="儲存").click()
    expect(page.locator("#pf-msg")).to_contain_text("已儲存")

    page.click("#pf-detect")
    dialog = page.locator("#cap-dialog")
    expect(dialog).to_be_visible()
    expect(page.locator("#cap-server")).to_have_text("http://127.0.0.1:1234/v1")
    expect(page.locator("#cap-probe")).to_be_checked()
    page.click("#cap-start")
    expect(page.locator("#cap-busy")).to_contain_text("伺服器上現在有 2 個請求在跑")  # 別人在用：先問
    page.click("#cap-force")
    rows = page.locator("#cap-levels tbody tr")
    expect(rows).to_have_count(4)  # 記憶體夠 6 個 Forge：測 1、2、4、6
    expect(rows.nth(1)).to_contain_text("140")
    expect(rows.nth(3)).to_contain_text("排隊平均 0.1 題")  # 短暫排隊不算排隊
    result = page.locator("#cap-result")
    expect(result).to_contain_text("建議同時跑 2 局")
    expect(result).to_contain_text("KV 快取共 200,000 token，還沒有這個模型的對局紀錄，每題先用 8,000 token 算 → 夠同時 22 局（有實測，這項只當參考）")
    expect(result).to_contain_text("實測（每題輸入約 2,500、輸出 2,000 token）")
    expect(result).to_contain_text("比同時 2 題的 140 個多不到 15%，連續兩級都沒有變快")
    expect(result).to_contain_text("偵測時伺服器上有 2 個請求在跑")
    page.click("#cap-apply")
    expect(dialog).to_be_hidden()
    expect(page.locator("#pf-parallel")).to_have_value("2")
    expect(page.locator("#pf-dirty")).to_be_visible()  # 套用了還沒存
    expect(page.locator("#pf-parallel-check")).to_contain_text("上次偵測")
    assert json.loads(path.read_text(encoding="utf-8"))["servers"]["http://127.0.0.1:1234/v1"]["parallel"] == 1
    page.locator("#pilot-form").get_by_role("button", name="儲存").click()
    expect(page.locator("#pf-msg")).to_contain_text("已儲存")
    server = json.loads(path.read_text(encoding="utf-8"))["servers"]["http://127.0.0.1:1234/v1"]
    assert server["parallel"] == 2 and server["checked"]["recommended"] == 2 and server["checked"]["probe"]

    # Claude：不實測，只依記憶體和速率限制建議
    page.locator("#pilot-list button", has_text="Claude Sonnet").click()
    page.click("#pf-detect")
    expect(page.locator("#cap-probe-row")).to_be_hidden()
    page.click("#cap-start")
    expect(result).to_contain_text(f"建議同時跑 {capacity.CLOUD_SUGGEST} 局")
    expect(page.locator("#cap-levels")).to_be_hidden()
    page.click("#cap-cancel")


@feature("settings.llm_slots")
def test_llm_slot_list(page: Page, site: Site):
    path = site.root / "data" / "pilot-settings.json"
    data = {"version": 1, "profiles": [
        {"id": "claude-sonnet", "name": "Claude Sonnet 5.5", "backend": "claude", "model": "claude-sonnet-5-5"},
        {"id": "vllm", "name": "vLLM", "backend": "openai", "model": "local-model", "base_url": "http://127.0.0.1:8000/v1"}],
        "servers": {"http://127.0.0.1:8000/v1": {"backend": "openai", "parallel": 6}}}
    path.write_text(json.dumps(data), encoding="utf-8")
    open_sub(page, "battle")
    slots = page.locator("#llm-slots li")
    expect(slots).to_have_count(2)
    expect(slots.filter(has_text="OpenAI 相容伺服器 http://127.0.0.1:8000/v1")).to_contain_text("同時 6 局，目前沒有在用")
    expect(slots.filter(has_text="Claude API")).to_contain_text("同時 1 局")
    page.click("#llm-slots-edit")
    expect(page.locator("#sub-pilot")).to_have_class(re.compile(r"\bactive\b"))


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


def fake_scryfall(monkeypatch, no_images=("Opt",), hold: threading.Event | None = None) -> list[str]:
    """不連網的 Scryfall：/cards/collection 回卡牌資料加上卡圖網址（no_images 裡的牌不回，只能問 /cards/named），
    cards.scryfall.io 的卡圖回小圖，/cards/named 回 404（沒有卡圖）。hold：每張卡圖都等它 set 才回。
    回傳要過的網址。"""
    asked: list[str] = []

    def with_images(card: dict) -> dict:
        slug = card["name"].replace(" ", "-")
        if card.get("layout") == "transform":
            return {**card, "card_faces": [{**f, "image_uris": {v: f"https://cards.scryfall.io/{v}/{i}/{slug}.jpg"
                                                                 for v in ("normal", "art_crop")}}
                                           for i, f in enumerate(card["card_faces"])]}
        return {**card, "image_uris": {v: f"https://cards.scryfall.io/{v}/{slug}.jpg" for v in ("normal", "art_crop", "png")}}

    def urlopen(req, timeout=0):
        url = req.full_url
        asked.append(url)
        parts = urllib.parse.urlsplit(url)
        if parts.path == "/cards/collection":
            names = [i["name"] for i in json.loads(req.data)["identifiers"]]
            found = [with_images(CARDS[n.lower()]) for n in names if n.lower() in CARDS and n not in no_images]
            return io.BytesIO(json.dumps({"data": found}).encode())
        if parts.hostname == "cards.scryfall.io":
            if hold is not None:
                hold.wait(10)
            return io.BytesIO(PNG)
        raise urllib.error.HTTPError(url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return asked


@feature("settings.prefetch_images")
def test_prefetch_deck_images(page: Page, site: Site, monkeypatch):
    (site.root / "decks" / "typo.txt").write_text("Deck\n4 Lightnig Strike\n56 Mountain\n", encoding="utf-8")
    asked = fake_scryfall(monkeypatch)
    open_sub(page, "display")
    page.click("#prefetch-start")
    # 8 張牌（Kumano 是雙面牌，兩面），每面完整卡圖和牌桌插畫：(7 + 2) × 2 = 18 張
    expect(page.locator("#prefetch-msg")).to_contain_text("完成：18 張卡圖")
    msg = page.locator("#prefetch-msg")
    expect(msg).to_contain_text("新下載 16 張、原本就有 0 張")
    expect(msg).to_contain_text("Scryfall 沒有卡圖的 2 張")  # Opt：舊快取沒網址、批次也補不到，/cards/named 回 404
    expect(msg).to_contain_text("Scryfall 找不到的牌：Lightnig Strike")
    expect(page.locator("#prefetch-start")).to_be_enabled()
    expect(page.locator("#prefetch-cancel")).to_be_hidden()
    # 補卡圖網址：舊快取的牌一次批次查，雙面牌用第一面的名字查
    batch = [u for u in asked if u.endswith("/cards/collection")]
    assert len(batch) == 1
    images = site.root / "data" / "cache" / "images"
    assert len(list(images.rglob("*.jpg"))) == 16 and len(list(images.rglob("*.missing"))) == 2
    saved = json.loads((site.root / "data" / "cache" / "cards.json").read_text(encoding="utf-8"))
    assert saved["mountain"]["image_uris"]["normal"] == "https://cards.scryfall.io/normal/Mountain.jpg"
    assert "png" not in saved["mountain"]["image_uris"]  # 只存用得到的版本

    # 再按一次：已經有的不重抓
    asked.clear()
    page.click("#prefetch-start")
    expect(msg).to_contain_text("新下載 0 張、原本就有 16 張")
    assert not [u for u in asked if "cards.scryfall.io" in u]
    # 跟看牌時用的是同一張圖：網頁要卡圖直接拿已經下載好的
    assert page.request.get(site.url + "api/card-image?name=Etching%20of%20Kumano&face=back").body() == PNG
    assert not [u for u in asked if "cards.scryfall.io" in u]


@feature("settings.prefetch_images")
def test_prefetch_can_be_stopped(page: Page, site: Site, monkeypatch):
    hold = threading.Event()
    fake_scryfall(monkeypatch, hold=hold)
    open_sub(page, "display")
    page.click("#prefetch-start")
    expect(page.locator("#prefetch-msg")).to_contain_text("下載卡圖 0／18 張")
    expect(page.locator("#prefetch-bar")).to_be_visible()
    expect(page.locator("#prefetch-start")).to_be_disabled()
    with page.expect_response("**/api/card-images/prefetch/cancel"):  # 伺服器收到停止才放行下載，不然會先全部下載完
        page.click("#prefetch-cancel")
    hold.set()
    expect(page.locator("#prefetch-msg")).to_contain_text("已停止，處理了 1／18 張")
    expect(page.locator("#prefetch-bar")).to_be_hidden()
    expect(page.locator("#prefetch-start")).to_be_enabled()
    # 換到別的子分頁再回來：顯示上一次的結果
    page.click('#tab-settings .subtabs button[data-sub="cache"]')
    page.click('#tab-settings .subtabs button[data-sub="display"]')
    expect(page.locator("#prefetch-msg")).to_contain_text("已停止")


@feature("settings.notice")
def test_notice_page(page: Page):
    open_sub(page, "notice")
    pane = page.locator("#sub-notice")
    expect(page.locator("#fcp-notice")).to_have_text(
        "DeckAnvil is unofficial Fan Content permitted under the Fan Content Policy. Not approved/endorsed by Wizards. "
        "Portions of the materials used are property of Wizards of the Coast. ©Wizards of the Coast LLC.")
    for text in ("跟 Scryfall 沒有關係", "不經手、不轉發", "每秒最多 2 次", "HTTP 429", "不裁掉版權和畫家資訊", "畫家和版權列在同一個畫面", "聯名牌還有其他權利人",
                 "GPL-3.0", "資料會送到哪裡", "GitHub", "Anthropic", "AI 訓練", "不是法律意見"):
        expect(pane).to_contain_text(text)
    expect(page.locator("#license-notice")).to_contain_text("GPL-3.0-only")
    r = page.request.get(page.locator('#license-notice a[href="/static/license.txt"]').evaluate("a => a.href"))
    assert r.ok and "GNU GENERAL PUBLIC LICENSE" in r.text()
    links = pane.locator("a")
    for href in ("https://company.wizards.com/en/legal/fancontentpolicy", "https://scryfall.com/docs/api",
                 "https://scryfall.com/docs/api/rate-limits", "https://github.com/Card-Forge/forge"):
        expect(pane.locator(f'a[href="{href}"]')).to_have_count(1)
    for i in range(links.count()):  # 外部連結在新分頁開，不會離開 DeckAnvil
        expect(links.nth(i)).to_have_attribute("target", "_blank")
