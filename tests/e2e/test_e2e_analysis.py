"""分析：各章節、視角、導覽、排序、對局列表、重新分析、AI 報告的顯示。

用回放那批（3 局：Test Red 贏 2 輸 1）。
"""

from __future__ import annotations

import re

from conftest import REPLAY_RUN, Site, open_tab
from featuremark import feature
from playwright.sync_api import Page, expect

SECTIONS = ["總覽", "先後手、調度、對局長度", "法術力與節奏", "每張牌", "輸局模式", "傷害來源",
            "對手的互動與威脅", "關鍵局與對局列表", "AI 分析報告"]


def open_analysis(page: Page, run: str = REPLAY_RUN) -> None:
    open_tab(page, "replay")
    page.locator(f'#rg-list .rc[data-run="{run}"]').first.click()
    page.click('#run-view [data-view="analysis"]')
    expect(page.locator("#ana-body .ana-section h2").first).to_have_text("總覽")


@feature("analysis.load")
def test_every_section_is_rendered(page: Page):
    open_analysis(page)
    expect(page.locator("#ana-body .ana-section h2")).to_have_text(SECTIONS)
    expect(page.locator("#ana-overview")).to_contain_text("Test Blue")
    expect(page.locator("#ana-cards")).to_contain_text("Soul-Scar Mage")
    expect(page.locator("#ana-losses")).not_to_contain_text("沒有輸局。")  # 有一局輸了


@feature("analysis.persp")
def test_switch_perspective(page: Page):
    open_analysis(page)
    persp = page.locator("#ana-decks .ana-persp")
    expect(persp).to_have_count(2)
    expect(persp.nth(0)).to_have_attribute("aria-checked", "true")
    expect(persp.nth(0)).to_contain_text("Test Red")
    expect(page.locator("#ana-cards")).to_contain_text("Lightning Strike")
    persp.nth(1).click()
    expect(persp.nth(1)).to_have_attribute("aria-checked", "true")
    expect(page.locator("body")).to_have_class(re.compile(r"\bpersp-seat2\b"))  # 座位 2：圖表顏色對調
    expect(page.locator("#ana-cards")).to_contain_text("Island")
    expect(page.locator("#ana-cards")).not_to_contain_text("Lightning Strike")


@feature("analysis.nav")
def test_section_nav_scrolls_the_report(page: Page):
    open_analysis(page)
    links = page.locator("#ana-nav a")
    expect(links).to_have_count(len(SECTIONS))
    links.filter(has_text="關鍵局").click()
    page.wait_for_function("document.querySelector('#ana-body').scrollTop > 100")
    assert page.url.rstrip("/").endswith(str(page.url.split("/")[2])) or "#" not in page.url  # 網址不變


@feature("analysis.cards_sort")
def test_card_table_sorting(page: Page):
    open_analysis(page)
    head = page.locator("#ana-cards th.sortable", has_text="牌").first
    head.click()
    expect(head).to_contain_text(re.compile("[▲▼]"))
    first = head.inner_text()
    head.click()
    expect(head).not_to_have_text(first)  # 再點一次反過來
    rows = page.locator("#ana-cards table tbody tr")
    names = [r.locator("td").first.inner_text() for r in rows.all()]
    assert names == sorted(names, key=str.lower) or names == sorted(names, key=str.lower, reverse=True), names


@feature("analysis.games")
def test_game_list_filter_and_jump_to_replay(page: Page):
    open_analysis(page)
    box = page.locator("#ana-games")
    pick = box.get_by_label("篩選對局")
    expect(pick).to_have_value("losses")
    expect(box).to_contain_text("1 局")
    pick.select_option("all")
    expect(box).to_contain_text("3 局")
    pick.select_option("wins")
    expect(box).to_contain_text("2 局")
    box.locator("table").get_by_role("button", name="回放").first.click()
    expect(page.locator("#tab-replay")).not_to_have_class(re.compile(r"\bview-analysis\b"))
    expect(page.locator("#game-list li.game.active")).to_be_visible()
    expect(page.locator("#board .pbar").first).to_be_visible()


@feature("analysis.refresh")
def test_refresh_reanalyses(page: Page):
    open_analysis(page)
    with page.expect_response(lambda r: "refresh=true" in r.url and r.status == 200):
        page.click("#ana-refresh")
    expect(page.locator("#ana-refresh")).to_be_enabled()
    expect(page.locator("#ana-body .ana-section h2").first).to_have_text("總覽")


@feature("analysis.ai_report_view")
def test_saved_reports_are_shown(page: Page, site: Site):
    open_analysis(page)  # 先算好分析，才知道每副牌的 slug
    ai = page.locator("#ana-ai")
    expect(ai).to_contain_text("還沒有 Test Red 視角的 AI 報告")
    expect(ai).to_contain_text("/deck-analysis")
    expect(ai.get_by_label("用哪一組 LLM 寫報告").locator("option")).not_to_have_count(0)  # 預設的駕駛（不會真的呼叫）

    folder = site.root / "results" / REPLAY_RUN / "analysis"
    (folder / "ai-report--test-red.md").write_text(
        "<!-- 測試模型（test-model） -->\n### 結論\n\n- **Soul-Scar Mage** 很重要\n- 第二點\n", encoding="utf-8")
    (folder / "claude-report.md").write_text(
        "### Claude 的看法\n\n| 牌 | 評價 |\n|---|---|\n| `Lightning Strike` | 好 |\n", encoding="utf-8")
    page.click("#ana-refresh")
    expect(ai.locator(".ai-report h5")).to_have_text("結論")  # 報告的 ### 往下降兩級，不會比章節標題大
    expect(ai.locator(".ai-report strong")).to_have_text("Soul-Scar Mage")
    expect(ai).to_contain_text("測試模型（test-model）（analysis/ai-report--test-red.md）")
    expect(ai).to_contain_text("Claude Code 寫的報告")
    expect(ai.locator("table td").first).to_have_text("Lightning Strike")
    expect(ai.locator(".card-ref", has_text="Lightning Strike")).to_have_count(1)  # 報告裡的牌名可以預覽卡圖
