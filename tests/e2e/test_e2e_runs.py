"""結果列表：卡片、排序、搜尋、篩選、選取、匯出、匯入、刪除。"""

from __future__ import annotations

import io
import json
import re
import shutil
import zipfile

from conftest import LOG_RUN, MULTI_RUN, REPLAY_RUN, Held, Site, open_tab
from featuremark import feature
from playwright.sync_api import Page, expect


def cards(page: Page):
    return page.locator("#rg-list .rc")


def run_card(page: Page, run: str):
    return page.locator(f'#rg-list .rc[data-run="{run}"]')


def deck_names(page: Page) -> list[str]:
    return [" vs ".join(c.locator(".rc-deck-name").all_inner_texts()) for c in cards(page).all()]


@feature("runs.list")
def test_cards_show_each_pairing(page: Page):
    expect(cards(page)).to_have_count(4)  # 回放 1 組、文字 log 1 組、一批兩組
    rec = run_card(page, REPLAY_RUN)
    expect(rec).to_contain_text("Test Red")
    expect(rec).to_contain_text("Test Blue")
    expect(rec).to_contain_text("2 勝 1 敗")
    expect(rec).to_contain_text("3 局")
    expect(rec.locator(".rc-tag")).to_contain_text(["完整回放"])
    expect(rec.locator(".rc-art")).to_have_count(2)  # 雙方的代表牌
    expect(run_card(page, LOG_RUN).locator(".rc-tag").first).to_have_text("文字 log")
    expect(run_card(page, MULTI_RUN)).to_have_count(2)
    expect(run_card(page, MULTI_RUN).first).to_contain_text("同一批 2 組對戰")


@feature("runs.empty")
def test_empty_results_points_to_battle(page: Page, site: Site):
    page.wait_for_load_state("networkidle")  # 伺服器還在讀結果時，Windows 刪不掉
    shutil.rmtree(site.root / "results")
    page.reload()
    expect(page.locator("#rg-list")).to_contain_text("results/ 裡還沒有對局結果。")
    page.get_by_role("button", name="到「對打」頁跑幾局").click()
    expect(page.locator("#tab-battle")).to_have_class("tab active")


@feature("runs.day_groups", "runs.sort")
def test_sort_menu_and_day_groups(page: Page):
    expect(page.locator("section.rg-day")).to_have_count(3)  # 三批在不同天（標題是今天／昨天／幾月幾日，看執行測試的日期）
    newest_first = page.locator("section.rg-day h3").all_inner_texts()
    assert len(set(newest_first)) == 3

    page.click("#rg-sort")
    menu = page.locator("#rg-sort-menu")
    expect(menu).to_be_visible()
    expect(menu.get_by_role("menuitemradio")).to_have_count(6)
    menu.get_by_role("menuitemradio", name="牌組名稱").click()
    expect(menu).to_be_hidden()
    expect(page.locator("#rg-sort-label")).to_have_text("牌組名稱")
    expect(page.locator("section.rg-day")).to_have_count(0)  # 不是依時間排就不分天
    expect(page.locator(".rg-grid.rg-flat")).to_have_count(1)
    assert deck_names(page)[0].startswith("Mono Green")

    page.reload()  # 排法會記住
    expect(page.locator("#rg-sort-label")).to_have_text("牌組名稱")

    # 鍵盤：方向鍵在選項間移動，Esc 關掉並回到按鈕
    page.click("#rg-sort")
    expect(menu.get_by_role("menuitemradio", name="牌組名稱")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(menu.get_by_role("menuitemradio").first).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(page.locator("#rg-sort")).to_be_focused()

    page.click("#rg-sort")
    menu.get_by_role("menuitemradio", name="最舊的在前").click()
    expect(page.locator("section.rg-day h3")).to_have_text(newest_first[::-1])


@feature("runs.search")
def test_search_by_deck_name(page: Page):
    page.fill("#rg-search", "green")
    expect(cards(page)).to_have_count(1)
    expect(page.locator("#rg-count")).to_have_text("1／4 組對戰")
    page.fill("#rg-search", "沒有這副牌")
    expect(cards(page)).to_have_count(0)
    expect(page.locator("#rg-list")).to_contain_text("沒有符合的結果。")
    page.fill("#rg-search", "")
    expect(page.locator("#rg-count")).to_have_text("4 組對戰")


@feature("runs.filter")
def test_filter_by_kind(page: Page):
    page.click('.rg-filter button[data-kind="replay"]')
    expect(cards(page)).to_have_count(1)
    expect(page.locator('.rg-filter button[data-kind="replay"]')).to_have_attribute("aria-pressed", "true")
    page.click('.rg-filter button[data-kind="forge-log"]')
    expect(cards(page)).to_have_count(3)
    page.click('.rg-filter button[data-kind=""]')
    expect(cards(page)).to_have_count(4)


@feature("runs.open")
def test_open_run_and_come_back(page: Page):
    run_card(page, REPLAY_RUN).click()
    expect(page.locator("#tab-replay")).not_to_have_class("tab active browsing")
    expect(page.locator("#run-head")).to_contain_text("Test Red")
    # 沒有標籤的結果不能多出一行「null」（replaceChildren 收到 null 會印出來）
    assert "null" not in page.locator("#run-head").inner_text()
    expect(page.locator("#game-list li.game")).to_have_count(3)
    page.click("#back-to-runs")
    expect(page.locator("#tab-replay")).to_have_class("tab active browsing")
    expect(run_card(page, REPLAY_RUN)).to_have_class("rc last")  # 上次進的那一張有標記
    run_card(page, LOG_RUN).press("Enter")  # 鍵盤也能進入
    expect(page.locator("#run-head")).to_contain_text("Mono Red")


@feature("runs.open")
def test_keyboard_focus_survives_the_list_reloading(page: Page):
    """回到列表時先畫舊的清單，背景讀完再重畫一次：選到的那張不能丟掉，按 Enter 要進得去。"""
    run_card(page, REPLAY_RUN).click()
    expect(page.locator("#game-list li.game")).to_have_count(3)
    page.click("#back-to-runs")
    # 找卡片、選到、重讀要一口氣做完：分開做的話，回列表那次重畫可能剛好插在中間，選到的是已經換掉的卡片
    page.evaluate("""async (sel) => {
        const c = document.querySelector(sel);
        c.focus();
        c.dataset.before = "1";
        await loadRuns();
    }""", f'#rg-list .rc[data-run="{LOG_RUN}"]')
    expect(page.locator("#rg-list .rc[data-before]")).to_have_count(0)  # 重畫過了
    expect(run_card(page, LOG_RUN)).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#run-head")).to_contain_text("Mono Red")


def start_selecting(page: Page, mode: str) -> None:
    page.click("#rg-more")
    page.click(f'#rg-more-menu [data-mode="{mode}"]')
    expect(page.locator("#run-gallery")).to_have_class("run-gallery selecting" + (" selecting-delete" if mode == "delete" else ""))


@feature("runs.select")
def test_selection_mode(page: Page):
    page.click("#rg-sort")
    page.locator("#rg-sort-menu").get_by_role("menuitemradio", name="牌組名稱").click()  # 不分天，四張排在一起
    start_selecting(page, "export")
    expect(page.locator("#rg-select")).to_be_visible()
    expect(page.locator("#rg-sel-go")).to_be_disabled()

    first, last = cards(page).first, cards(page).last
    first.click()
    expect(first).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#rg-sel-text")).to_contain_text("已選 1 批")
    last.click(modifiers=["Shift"])  # Shift 選範圍：中間的都選起來
    expect(page.locator("#rg-sel-go")).to_have_text("匯出 3 批")  # 四張卡片是三批結果
    first.click()
    expect(page.locator("#rg-sel-go")).to_have_text("匯出 2 批")  # 一批兩組：點其中一張，兩張一起取消
    expect(run_card(page, MULTI_RUN).first).to_have_attribute("aria-pressed", "false")

    page.click("#rg-sel-all")
    expect(page.locator("#rg-sel-go")).to_have_text("匯出 3 批")
    expect(page.locator("#rg-sel-all")).to_have_text("取消全選")
    page.fill("#rg-search", "green")  # 不在畫面上的也算進去，並且說明
    expect(page.locator("#rg-sel-text")).to_contain_text("不在目前顯示的結果裡")
    page.fill("#rg-search", "")

    page.keyboard.press("Escape")
    expect(page.locator("#run-gallery")).to_have_class("run-gallery")
    expect(page.locator("#rg-select")).to_be_hidden()
    start_selecting(page, "delete")
    page.click("#rg-sel-cancel")
    expect(page.locator("#rg-select")).to_be_hidden()


@feature("runs.export")
def test_export_selected_runs_as_zip(page: Page):
    start_selecting(page, "export")
    run_card(page, REPLAY_RUN).click()
    with page.expect_download() as dl:
        page.click("#rg-sel-go")
    download = dl.value
    assert download.suggested_filename.endswith(".zip")
    names = zipfile.ZipFile(io.BytesIO(open(download.path(), "rb").read())).namelist()
    assert any(n.startswith(f"{REPLAY_RUN}/games/") for n in names), names
    expect(page.locator("#rg-notice")).to_contain_text("已匯出 1 批")


@feature("runs.import")
def test_import_zip_and_reject_other_files(page: Page, site: Site):
    data = page.request.post(site.url + "api/runs/export", data={"ids": [LOG_RUN]}).body()
    shutil.rmtree(site.root / "results" / LOG_RUN)
    page.reload()
    expect(cards(page)).to_have_count(3)

    page.set_input_files("#rg-import-file", files=[{"name": "shared.zip", "mimeType": "application/zip", "buffer": data}])
    expect(page.locator("#rg-notice")).to_contain_text("已匯入 1 批")
    expect(cards(page)).to_have_count(4)
    expect(run_card(page, LOG_RUN)).to_be_visible()

    # 拖檔案到列表上：不是 zip 就提示
    page.evaluate("""() => {
        const dt = new DataTransfer();
        dt.items.add(new File(["hello"], "notes.txt", { type: "text/plain" }));
        document.querySelector("#run-gallery").dispatchEvent(new DragEvent("drop", { dataTransfer: dt, bubbles: true, cancelable: true }));
    }""")
    expect(page.locator("#rg-notice")).to_contain_text("只能匯入 zip 檔")


@feature("runs.delete")
def test_delete_moves_runs_to_trash(page: Page, site: Site):
    start_selecting(page, "delete")
    run_card(page, LOG_RUN).click()
    page.click("#rg-sel-go")
    dialog = page.locator("#rg-confirm")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("刪除 1 批結果？")
    expect(page.locator("#rgc-cancel")).to_be_focused()  # 預設在「取消」，按 Enter 不會誤刪
    page.click("#rgc-ok")
    expect(page.locator("#rg-notice")).to_contain_text("已把 1 批移到資源回收筒")
    expect(run_card(page, LOG_RUN)).to_have_count(0)
    assert site.trashed == [LOG_RUN]
    assert not (site.root / "results" / LOG_RUN).exists()


@feature("runs.delete")
def test_deleted_runs_do_not_come_back_with_a_late_list(page: Page):
    """刪除之前就送出的清單請求，比刪除之後那次還晚回來：舊的清單不能把刪掉的結果又列出來。"""
    expect(cards(page)).to_have_count(4)
    held = Held(page, "**/api/runs")
    open_tab(page, "replay")  # 重讀清單，回應扣著（裡面還有要刪的那批）
    held.wait()
    start_selecting(page, "delete")
    run_card(page, LOG_RUN).click()
    page.click("#rg-sel-go")
    page.click("#rgc-ok")
    expect(page.locator("#rg-notice")).to_contain_text("已把 1 批移到資源回收筒")
    held.release()
    expect(run_card(page, LOG_RUN)).to_have_count(0)
    expect(cards(page)).to_have_count(3)


def add_rollout(root, name: str = "rollout-demo") -> None:
    """批次指令（deckanvil rollout）的結果：rollout.json，每一組在 matches/ 底下，格式跟對打頁錄的回放一樣。"""
    base = root / "results" / name
    for gid in ("m01", "m01-swap"):
        d = base / "matches" / gid
        shutil.copytree(root / "results" / REPLAY_RUN, d)
        meta = json.loads((d / "run.json").read_text(encoding="utf-8"))
        meta["deck_snapshots"] = ["decks/red.txt", "decks/blue.txt"]  # 錄製器一定會留牌表副本
        (d / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    (base / "rollout.json").write_text(json.dumps({"schema": "deckanvil-rollout/1", "status": "done",
                                                   "groups": [{"id": "m01"}, {"id": "m01-swap"}]}), encoding="utf-8")


@feature("results.rollout")
def test_rollout_groups_are_listed_and_open_as_replay_only(page: Page, site: Site):
    add_rollout(site.root)
    page.reload()
    expect(cards(page)).to_have_count(6)  # 原本 4 張，加上批次的 2 組
    group = run_card(page, "rollout-demo~m01")
    expect(group.locator(".rc-tag")).to_contain_text(["完整回放", "批次"])
    expect(group.locator(".rc-art")).to_have_count(2)  # 代表牌從這一組的牌表副本找
    expect(group).to_have_attribute("title", "批次指令的結果（results/rollout-demo/）：只能回放；要刪除或匯出請整批處理那個資料夾")

    # 選取模式：批次的組不能勾，全選也不算進去（刪除、匯出只能整批）
    start_selecting(page, "delete")
    group.click()
    expect(group).to_have_attribute("aria-pressed", "false")
    page.click("#rg-sel-all")
    expect(page.locator("#rg-sel-go")).to_have_text("刪除 3 批")
    page.keyboard.press("Escape")

    # 先在一般的結果切到分析畫面，再進批次的組：還是回放畫面，而且沒有分析、匯出
    run_card(page, REPLAY_RUN).click()
    page.click('#run-view [data-view="analysis"]')
    page.click("#back-to-runs")
    group.click()
    expect(page.locator("#run-head")).to_contain_text("Test Red")
    expect(page.locator("#run-head")).to_contain_text("批次")
    expect(page.locator("#game-list li.game")).to_have_count(3)
    expect(page.locator("#run-view")).to_be_hidden()
    expect(page.locator("#tab-replay")).not_to_have_class("view-analysis")
    expect(page.locator("#board")).not_to_contain_text("從左邊選一局開始回放")  # 自動開了第一局
    expect(page.locator("#back-to-runs")).to_have_text("← 所有結果")
    page.click("#back-to-runs")
    expect(page.locator("#tab-replay")).to_have_class(re.compile(r"\bbrowsing\b"))
    expect(group).to_have_class("rc last rc-batch")
