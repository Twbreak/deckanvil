"""店家賽：參賽牌組、賽制（MTR 建議）、開始／進度／停止、接回、歷史、彙整、每一屆的名次和對戰、比賽回放、刪除。

不開 Forge：fake_tourney 的 FakePool 代替 Forge 行程池，勝負固定（紅 > 藍，同一副看種子），回放是假的。
真的用 Forge 打是清單上的手動項目（tournament.forge）。
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest

from conftest import TINY, Held, Site, fake_card_images, open_tab, turn_on_images
from fake_tourney import FakePool, install
from featuremark import feature
from playwright.sync_api import Page, expect


@pytest.fixture
def forge(monkeypatch) -> type[FakePool]:
    return install(monkeypatch)


def open_tournament(page: Page) -> None:
    open_tab(page, "tournament")
    expect(page.locator("#tn-home")).to_be_visible()


def add_deck(page: Page, *filenames: str) -> None:
    """用選牌視窗把牌組加進牌組池：勾好再按「加入」，可以一次勾好幾副。"""
    page.click("#tn-add")
    dialog = page.locator("#deck-picker")
    expect(dialog).to_be_visible()
    for f in filenames:
        dialog.locator(".dk", has_text=f).click()
    dialog.locator("#dp-add").click()
    expect(dialog).to_be_hidden()


def pool_row(page: Page, deck: str):
    return page.locator(f'#tn-pool tr[data-deck="{deck}"]')


def player(page: Page, k: int):
    return page.locator(f'#tn-lineup tr[data-player="{k}"]')


def deck_select(page: Page, k: int):
    return player(page, k).locator("select").first


def ai_select(page: Page, k: int):
    return player(page, k).locator("select").nth(1)


def level_select(page: Page, k: int):
    return player(page, k).locator("select").nth(2)


def lineup_values(page: Page, which: int = 0) -> list[str]:
    return [r.locator("select").nth(which).input_value() for r in page.locator("#tn-lineup tr").all()]


def make_ai(site: Site, *names: str) -> None:
    """假的 Forge 設定檔（res/ai/*.ai），風格選單照這些列。"""
    d = site.root / "no-forge" / "res" / "ai"
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        (d / f"{n}.ai").write_text("PLAY_AGGRO=false\n", encoding="utf-8")


def setup(page: Page, lineup: list[str]) -> None:
    """牌組池放紅、藍，參賽者照 lineup（檔名，第一個是我）。"""
    open_tournament(page)
    add_deck(page, "red.txt")
    add_deck(page, "blue.txt")
    page.fill("#tn-count", str(len(lineup)))
    expect(page.locator("#tn-lineup tr")).to_have_count(len(lineup))
    for k, d in enumerate(lineup):
        deck_select(page, k).select_option(f"decks/{d}.txt")


def expect_structure(page: Page, rounds: str, cut: str) -> None:
    expect(page.locator("#tn-rounds")).to_have_value(rounds)
    expect(page.locator("#tn-cut")).to_have_value(cut)


@feature("tournament.pool")
def test_pool_is_picked_used_and_remembered(page: Page):
    open_tournament(page)
    # 參賽者在上、牌組池在下
    assert page.evaluate("""() => !!(document.querySelector('#tn-lineup').compareDocumentPosition(
        document.querySelector('#tn-pool')) & Node.DOCUMENT_POSITION_FOLLOWING)""")
    expect(page.locator("#tn-pool")).to_contain_text("牌組池是空的")
    expect(page.locator("#tn-structure")).to_have_text("先按「＋ 加入牌組」挑牌組池。")
    expect(page.locator("#tn-start")).to_be_disabled()
    expect(page.locator("#tn-random-decks")).to_be_disabled()

    # 選牌視窗：點牌組是勾選，可以勾好幾副再一起加入
    page.click("#tn-add")
    dialog = page.locator("#deck-picker")
    expect(dialog.locator("#dp-title")).to_have_text("加入牌組池")
    add = dialog.locator("#dp-add")
    expect(add).to_be_disabled()
    expect(dialog.locator(".dk", has_text="Tiny")).to_have_class(re.compile(r"\bblocked\b"))  # 張數不合法
    red = dialog.locator(".dk", has_text="red.txt")
    red.click()
    expect(red).to_have_attribute("aria-pressed", "true")
    expect(dialog.locator("#dp-count")).to_have_text("勾了 1 副")
    expect(add).to_have_text("加入 1 副")
    red.press(" ")  # 鍵盤也能勾，焦點留在原本那張
    expect(red).to_have_attribute("aria-pressed", "false")
    expect(red).to_be_focused()
    expect(add).to_be_disabled()
    dialog.locator("#dp-all").click()  # 全選目前顯示的（張數不合法的不算）
    expect(add).to_have_text("加入 2 副")
    expect(dialog.locator("#dp-all")).to_have_text("取消勾選目前顯示的")
    expect(page.locator("#tn-pool tr[data-deck]")).to_have_count(0)  # 按「加入」之前還沒加
    add.click()
    expect(dialog).to_be_hidden()

    pool = [r.get_attribute("data-deck") for r in page.locator("#tn-pool tr[data-deck]").all()]
    assert sorted(pool) == ["decks/blue.txt", "decks/red.txt"]
    expect(pool_row(page, "decks/red.txt")).to_contain_text("Test Red")
    assert lineup_values(page) == pool * 4  # 還沒選牌組的人依序輪流用剛加入的牌組
    expect(pool_row(page, "decks/red.txt")).to_contain_text("4 人")
    expect(pool_row(page, "decks/blue.txt")).to_contain_text("4 人")
    expect(page.locator("#tn-start")).to_be_enabled()
    page.click("#tn-add")
    expect(dialog.locator(".dk", has_text="red.txt")).to_contain_text("已經加入")
    expect(dialog.locator(".dk", has_text="red.txt")).to_have_class(re.compile(r"\bblocked\b"))
    expect(dialog.locator("#dp-all")).to_be_disabled()  # 能加的都加了
    dialog.locator("#dp-close").click()
    expect(dialog).to_be_hidden()

    page.reload()
    open_tournament(page)
    expect(page.locator("#tn-pool tr[data-deck]")).to_have_count(2)
    assert lineup_values(page) == pool * 4
    seat = pool.index("decks/blue.txt")
    pool_row(page, "decks/blue.txt").get_by_role("button", name="移除 Test Blue").click()
    expect(page.locator("#tn-pool tr[data-deck]")).to_have_count(1)
    expect(deck_select(page, seat)).to_have_value("")  # 用它的人變成還沒選
    expect(deck_select(page, seat)).to_have_class(re.compile(r"\bmissing\b"))
    expect(page.locator("#tn-structure")).to_have_text("還有 4 個人沒選牌組")
    expect(page.locator("#tn-start")).to_be_disabled()
    deck_select(page, seat).select_option("decks/red.txt")
    expect(page.locator("#tn-structure")).to_have_text("還有 3 個人沒選牌組")
    add_deck(page, "blue.txt")  # 加回來：還沒選的 3 個人先用它
    expect(pool_row(page, "decks/blue.txt")).to_contain_text("3 人")
    expect(pool_row(page, "decks/red.txt")).to_contain_text("5 人")
    expect(page.locator("#tn-start")).to_be_enabled()


@feature("tournament.entries")
def test_lineup_rows_follow_the_count_and_old_settings_move_over(page: Page):
    open_tournament(page)
    add_deck(page, "red.txt")
    add_deck(page, "blue.txt")
    rows = page.locator("#tn-lineup tr")
    expect(rows).to_have_count(8)
    expect(player(page, 0)).to_contain_text("我")
    expect(player(page, 1)).to_contain_text("玩家 2")
    expect(deck_select(page, 0).locator("option")).to_have_text(["Test Red", "Test Blue"])  # 只能從牌組池選
    page.fill("#tn-count", "12")
    expect(rows).to_have_count(12)
    assert set(lineup_values(page)) <= {"decks/red.txt", "decks/blue.txt"}  # 新的人從牌組池隨機給
    assert lineup_values(page, 1) == ["Default"] * 12
    deck_select(page, 0).select_option("decks/blue.txt")
    page.fill("#tn-count", "6")
    expect(rows).to_have_count(6)
    expect(deck_select(page, 0)).to_have_value("decks/blue.txt")  # 從最後面刪，我還在
    page.reload()
    open_tournament(page)
    expect(page.locator("#tn-count")).to_have_value("6")
    expect(rows).to_have_count(6)

    # 舊版的設定（每副牌組設人數、我用哪一副）搬過來：我用的那副排第一
    page.evaluate("""() => {
      localStorage.removeItem('deckanvil.tourney.pool');
      localStorage.removeItem('deckanvil.tourney.lineup');
      localStorage.setItem('deckanvil.tourney.entries', JSON.stringify([{deck: 'decks/red.txt', count: 3}, {deck: 'decks/blue.txt', count: 2}]));
      localStorage.setItem('deckanvil.tourney.me', 'decks/blue.txt');
    }""")
    page.reload()
    open_tournament(page)
    expect(page.locator("#tn-pool tr[data-deck]")).to_have_count(2)
    expect(rows).to_have_count(5)
    assert lineup_values(page) == ["decks/blue.txt", "decks/red.txt", "decks/red.txt", "decks/red.txt", "decks/blue.txt"]
    assert page.evaluate("localStorage.getItem('deckanvil.tourney.entries')") is None


@feature("tournament.random")
def test_random_buttons_deal_decks_and_styles_to_everyone(page: Page, site: Site):
    make_ai(site, "Default", "Reckless", "Cautious")
    open_tournament(page)
    add_deck(page, "red.txt")
    page.fill("#tn-count", "10")
    assert lineup_values(page) == ["decks/red.txt"] * 10
    add_deck(page, "blue.txt")
    expect(page.locator("#tn-random-decks")).to_be_enabled()
    page.evaluate("Math.random = () => 0.999")  # 固定抽到最後一個：每個人（包括我）都換成藍、莽撞
    page.click("#tn-random-decks")
    assert lineup_values(page) == ["decks/blue.txt"] * 10
    expect(pool_row(page, "decks/blue.txt")).to_contain_text("10 人")
    page.click("#tn-random-ai")
    expect(ai_select(page, 9)).to_have_value("Reckless")  # 風格還沒讀回來時會先等
    assert lineup_values(page, 1) == ["Reckless"] * 10
    page.evaluate("Math.random = () => 0.1")  # 抽到第一個
    page.click("#tn-random-decks")
    page.click("#tn-random-ai")
    assert lineup_values(page) == ["decks/red.txt"] * 10
    assert lineup_values(page, 1) == ["Default"] * 10
    deck_select(page, 0).select_option("decks/blue.txt")  # 抽完還能手動改
    ai_select(page, 0).select_option("Cautious")
    page.reload()
    open_tournament(page)
    expect(page.locator("#tn-lineup tr")).to_have_count(10)
    assert lineup_values(page) == ["decks/blue.txt"] + ["decks/red.txt"] * 9
    assert lineup_values(page, 1) == ["Cautious"] + ["Default"] * 9
    page.click("#tn-random-decks")  # 真的隨機：每個人都從牌組池裡抽
    assert set(lineup_values(page)) <= {"decks/red.txt", "decks/blue.txt"}


@feature("tournament.random")
def test_random_styles_wait_for_the_style_list(page: Page, site: Site):
    """剛打開店家賽、風格還沒讀回來就按「隨機分配風格」：等讀回來再抽，不能每個人都變成「預設」。"""
    make_ai(site, "Default", "Reckless", "Cautious")
    held = Held(page, "**/api/forge-ai")
    open_tournament(page)
    held.wait()
    page.fill("#tn-count", "4")
    page.evaluate("Math.random = () => 0.999")  # 固定抽到最後一個
    page.click("#tn-random-ai")
    held.release()
    expect(ai_select(page, 3)).to_have_value("Reckless")
    assert lineup_values(page, 1) == ["Reckless"] * 4


@feature("tournament.structure")
def test_rounds_and_top_cut_follow_mtr_and_can_be_changed(page: Page):
    setup(page, ["red"] * 4 + ["blue"] * 4)
    expect_structure(page, "0", "8")
    expect(page.locator("#tn-cut")).to_be_disabled()
    expect(page.locator("#tn-structure")).to_have_text("全部 8 人直接單淘汰（MTR 建議）")
    for n, expected in ((9, ("5", "4")), (17, ("5", "8")), (33, ("6", "8"))):
        page.fill("#tn-count", str(n))
        expect_structure(page, *expected)
    expect(page.locator("#tn-structure")).to_have_text("瑞士 6 輪，前 8 名進決賽圈（單淘汰）（MTR 建議）")
    expect(page.locator("#tn-estimate")).to_contain_text("每屆 103 場比賽")  # 6 輪 × 16 場 + 7 場

    page.fill("#tn-count", "4")
    expect(page.locator("#tn-structure")).to_contain_text("參賽人數要在 5～64 人之間")
    expect(page.locator("#tn-start")).to_be_disabled()

    page.fill("#tn-count", "9")
    page.fill("#tn-rounds", "4")
    page.select_option("#tn-cut", "8")
    expect(page.locator("#tn-auto")).to_be_visible()
    expect(page.locator("#tn-structure")).to_have_text("瑞士 4 輪，前 8 名進決賽圈（單淘汰）")
    page.reload()
    open_tournament(page)
    expect_structure(page, "4", "8")  # 自己改的記住了
    page.click("#tn-auto")
    expect_structure(page, "5", "4")
    expect(page.locator("#tn-auto")).to_be_hidden()


def wait_done(page: Page) -> None:
    expect(page.locator("#tn-msg")).to_contain_text(re.compile("完成 |已停止"), timeout=20000)


@feature("tournament.level")
def test_everyone_can_have_their_own_level(page: Page, forge, site: Site):
    make_ai(site, "Default", "Reckless", "Hard", "Hardest")
    setup(page, ["blue"] + ["red"] * 4 + ["blue"] * 4)
    page.fill("#tn-events", "2")
    every, estimate = page.get_by_label("全部難度"), page.locator("#tn-estimate")
    assert lineup_values(page, 2) == ["Fast"] * 9  # 預設都是快速：跟以前一樣快
    expect(level_select(page, 0).locator("option")).to_have_text(["快速", "普通", "困難", "最難"])
    expect(ai_select(page, 0).locator("optgroup").first.locator("option")).to_have_text(["預設", "莽撞"])  # 困難、最難是難度
    expect(estimate).to_contain_text("2 屆共 46 場")
    expect(estimate).not_to_contain_text("先試算")
    every.select_option(label="最難")  # 一次設定每個人
    assert lineup_values(page, 2) == ["Hardest"] * 9
    expect(estimate).to_contain_text("有人會先試算：預估 6～33 分鐘，同一個種子重跑不一定一樣")
    page.fill("#tn-count", "10")  # 大家都一樣時，新來的人也一樣
    assert lineup_values(page, 2) == ["Hardest"] * 10
    page.fill("#tn-count", "9")
    every.select_option(label="快速")
    level_select(page, 0).select_option(label="最難")
    level_select(page, 1).select_option(label="普通")
    ai_select(page, 1).select_option("Reckless")
    expect(every.locator("option:checked")).to_have_text("各自選")
    page.reload()  # 會記住
    open_tournament(page)
    expect(page.locator("#tn-lineup tr")).to_have_count(9)
    levels = ["Hardest", "Normal"] + ["Fast"] * 7
    assert lineup_values(page, 2) == levels
    page.fill("#tn-events", "1")
    with page.expect_request(lambda r: r.url.endswith("/api/tournaments") and r.method == "POST") as req:
        page.click("#tn-start")
    assert [p["level"] for p in req.value.post_data_json["players"]] == levels
    wait_done(page)
    page.click("#tn-view")
    expect(page.locator("#tn-detail .tn-head")).to_contain_text("不換備牌・先試算・亂數種子")
    event = page.locator("#tn-event")
    expect(event.locator("table thead")).to_contain_text("難度・風格")
    expect(event.locator("table tbody tr.me")).to_contain_text("最難・預設")
    expect(event.locator("table tbody tr", has_text="玩家 2")).to_contain_text("普通・莽撞")
    expect(event.locator("table tbody tr", has_text="玩家 3")).to_contain_text("快速・預設")
    page.locator("#tn-detail .back-link").click()
    expect(page.locator("#tn-list .tn-item")).to_contain_text("打完 1／1 屆・先試算")


@feature("tournament.level", "tournament.ai")
def test_old_setup_with_one_search_switch_is_converted(page: Page, site: Site):
    """以前困難、最難是風格選單裡的一種，試算是整場一個「先試算」開關。"""
    make_ai(site, "Default", "Reckless", "Hard", "Hardest")
    old = [{"deck": "decks/red.txt", "ai": x, "pilot": None} for x in ("Reckless", "Hard", "Hardest", "Default", "Default")]
    for switch, levels in (("1", ["Hardest", "Hard", "Hardest", "Hardest", "Hardest"]), ("0", ["Fast"] * 5)):
        page.evaluate("""([lineup, on]) => {
            localStorage.setItem('deckanvil.tourney.pool', '["decks/red.txt"]');
            localStorage.setItem('deckanvil.tourney.lineup', JSON.stringify(lineup));
            localStorage.setItem('deckanvil.tourney.search', on); }""", [old, switch])
        page.reload()
        open_tournament(page)
        expect(page.locator("#tn-lineup tr")).to_have_count(5)
        assert lineup_values(page, 1) == ["Reckless"] + ["Default"] * 4
        assert lineup_values(page, 2) == levels


@feature("tournament.start", "tournament.sideboard", "tournament.summary", "tournament.events")
def test_start_follow_and_read_the_results(page: Page, forge, errors, site: Site):
    setup(page, ["blue"] + ["red"] * 4 + ["blue"] * 4)
    page.fill("#tn-events", "2")
    expect(page.locator("#tn-sideboard")).not_to_be_checked()  # 預設不換備牌
    page.check("#tn-sideboard")
    page.click("#tn-adv-toggle")
    page.fill("#tn-seed", "42")
    expect(page.locator("#tn-estimate")).to_contain_text("每屆 23 場比賽，2 屆共 46 場")
    with page.expect_request(lambda r: r.url.endswith("/api/tournaments") and r.method == "POST") as req:
        page.click("#tn-start")
    body = req.value.post_data_json
    lineup = ["blue"] + ["red"] * 4 + ["blue"] * 4
    assert body == {"players": [{"deck": f"decks/{d}.txt", "ai": "Default", "level": "Fast", "pilot": "forge"} for d in lineup],
                    "swiss_rounds": 5, "top_cut": 4, "events": 2, "sideboard": True, "seed": 42, "parallel": 3}
    wait_done(page)
    expect(page.locator("#tn-msg")).to_contain_text("完成 2 屆")
    expect(page.locator("#tn-msg")).to_contain_text("亂數種子 42")
    expect(page.locator("#tn-output")).to_contain_text("第 2 屆決賽")
    expect(page.locator("#tn-start")).to_be_enabled()

    page.click("#tn-view")
    detail = page.locator("#tn-detail")
    expect(detail).to_be_visible()
    expect(detail.locator(".tn-head")).to_contain_text("9 人・瑞士 5 輪・前 4 名進決賽圈・打完 2／2 屆・換備牌・亂數種子 42")
    me = page.locator("#tn-me")
    expect(me.locator("h3")).to_have_text("我的成績：Test Blue")
    for label in ("平均名次", "進決賽圈", "奪冠", "平均瑞士戰績", "名次分布（2 屆）"):
        expect(me).to_contain_text(label)
    expect(me.locator("table tbody tr")).to_have_count(2)  # 對紅、對藍
    decks = page.locator("#tn-decks tbody tr")
    expect(decks).to_have_count(2)
    expect(decks.first).to_contain_text("Test Red")  # 紅一定贏藍，平均名次比較前面
    expect(decks.first).to_contain_text("2 次")  # 兩屆冠軍都是紅

    event = page.locator("#tn-event")
    expect(event.locator("#tn-events-chips button")).to_have_count(2)
    expect(event.locator("#tn-events-chips button").first).to_have_attribute("aria-pressed", "true")
    expect(event.locator("table tbody tr")).to_have_count(9)
    expect(event.locator("table tbody tr.me")).to_have_count(1)
    expect(event.locator("table thead")).to_contain_text("牌組")
    expect(event.locator("table tbody tr.me")).to_contain_text("Test Blue")
    rounds = event.locator("#tn-round-chips button")
    expect(rounds).to_have_text(["第 1 輪", "第 2 輪", "第 3 輪", "第 4 輪", "第 5 輪", "四強", "決賽"])
    expect(rounds.last).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#tn-pairings li")).to_have_count(1)
    expect(page.locator("#tn-pairings li")).to_contain_text(re.compile(r"\(\d\)"))  # 決賽圈有種子
    rounds.first.click()
    expect(page.locator("#tn-pairings li")).to_have_count(5)
    expect(page.locator("#tn-pairings li", has_text="輪空")).to_have_count(1)
    event.locator("#tn-events-chips button").nth(1).click()
    expect(event.locator("#tn-events-chips button").nth(1)).to_have_attribute("aria-pressed", "true")
    expect(rounds.last).to_have_attribute("aria-pressed", "true")  # 換一屆從決賽開始看

    # 伺服器拒絕：顯示原因（牌組在頁面讀進來之後被改成張數不合法）
    page.click("#tn-detail .back-link")
    (site.root / "decks" / "red.txt").write_text(TINY, encoding="utf-8")
    errors.allow("HTTP 400 POST")
    page.click("#tn-start")
    expect(page.locator("#tn-msg")).to_contain_text("失敗：decks/red.txt")
    expect(page.locator("#tn-msg")).to_contain_text("請先到「牌組」頁修正")


@feature("tournament.replay", "tournament.history")
def test_match_replays_and_history(page: Page, forge):
    setup(page, ["red"] * 3 + ["blue"] * 2)
    page.fill("#tn-events", "1")
    page.click("#tn-start")
    wait_done(page)
    history = page.locator("#tn-list .tn-item")
    expect(history).to_have_count(1)
    expect(history).to_contain_text("5 人・全部人單淘汰・打完 1／1 屆")
    expect(history).to_contain_text("Test Red ×3、Test Blue ×2")
    expect(history).to_contain_text("我用 Test Red：平均第")
    history.click()
    page.locator("#tn-round-chips button").first.click()  # 八強（5 人，3 個輪空）
    match = page.locator("#tn-pairings li", has=page.get_by_role("button", name="回放"))
    expect(match).to_have_count(1)
    match.get_by_role("button", name="回放").click()

    expect(page.locator("#tab-replay")).to_have_class(re.compile(r"\bactive\b"))
    expect(page.locator("#back-to-runs")).to_have_text("← 回到店家賽")
    expect(page.locator("#run-head .rh-label")).to_contain_text("第 1 屆・八強：")
    expect(page.locator("#game-list li.game").first).to_be_visible()
    assert page.locator("#game-list li.game").count() in (2, 3)  # 三戰兩勝
    expect(page.locator("#board .pbar").first).to_be_visible()
    expect(page.locator("#run-view")).to_be_hidden()  # 只有回放，沒有分析、匯出
    expect(page.locator("#tab-replay .export-tools")).to_be_hidden()
    page.click("#back-to-runs")
    expect(page.locator("#tab-tournament")).to_have_class(re.compile(r"\bactive\b"))
    expect(page.locator("#tn-round-chips button").first).to_have_attribute("aria-pressed", "true")  # 回到原本那一輪

    open_tab(page, "replay")  # 結果列表不列店家賽的比賽
    expect(page.locator("#rg-count")).to_have_text("4 組對戰")
    page.locator("#rg-list .rc").first.click()
    expect(page.locator("#back-to-runs")).to_have_text("← 所有結果")
    expect(page.locator("#run-view")).to_be_visible()


@feature("tournament.start")
def test_stop_keeps_finished_events(page: Page, forge):
    forge.delay = 0.15
    setup(page, ["red"] * 3 + ["blue"] * 2)
    page.fill("#tn-events", "20")
    page.click("#tn-start")
    expect(page.locator("#tn-cancel")).to_be_visible()
    expect(page.locator("#tn-view")).to_be_visible(timeout=15000)  # 打完第一屆
    page.click("#tn-cancel")
    expect(page.locator("#tn-msg")).to_contain_text("已停止，保留打完的", timeout=15000)
    expect(page.locator("#tn-cancel")).to_be_hidden()
    expect(page.locator("#tn-start")).to_be_enabled()
    expect(page.locator("#tn-list .tn-item")).to_contain_text("中途停止")


@feature("tournament.resume")
def test_reload_resumes_following(page: Page, forge):
    forge.gate = threading.Event()
    setup(page, ["red"] * 3 + ["blue"] * 2)
    page.fill("#tn-events", "1")
    page.click("#tn-start")
    expect(page.locator("#tn-cancel")).to_be_visible()
    expect(page.locator("#tn-list .tn-item")).to_contain_text("進行中")  # 一開始就列在歷史
    page.reload()
    open_tournament(page)
    expect(page.locator("#tn-cancel")).to_be_visible()
    expect(page.locator("#tn-start")).to_be_disabled()
    expect(page.locator("#tn-list .tn-item")).to_contain_text("進行中")
    forge.gate.set()
    wait_done(page)
    expect(page.locator("#tn-msg")).to_contain_text("完成 1 屆")


@feature("tournament.delete")
def test_delete_moves_the_tournament_to_trash(page: Page, forge, site: Site):
    setup(page, ["red"] * 3 + ["blue"] * 2)
    page.fill("#tn-events", "1")
    page.click("#tn-start")
    wait_done(page)
    page.click("#tn-view")
    expect(page.locator("#tn-delete")).to_be_visible()
    tid = json.loads(page.evaluate("JSON.stringify(tnDetailId)"))
    page.once("dialog", lambda d: d.accept())
    page.click("#tn-delete")
    expect(page.locator("#tn-home")).to_be_visible()
    expect(page.locator("#tn-list")).to_contain_text("還沒有打過店家賽")
    assert site.trashed == [tid] and not (site.root / "results" / tid).exists()


@feature("tournament.history")
def test_interrupted_tournament_is_marked(page: Page, site: Site):
    d = site.root / "results" / "tournament-20261201-100000-deadbeef"
    d.mkdir()
    (d / "tournament.json").write_text(json.dumps({
        "kind": "tournament", "created": "2026-12-01T10:00:00", "running": True, "finished": False,
        "config": {"players": 9, "swiss_rounds": 5, "top_cut": 4, "events": 10, "sideboard": False, "seed": 1},
        "decks": [], "entrants": [], "events": [], "summary": {"events": 0, "me": None, "decks": []}}), encoding="utf-8")
    open_tournament(page)
    item = page.locator("#tn-list .tn-item")
    expect(item).to_contain_text("中斷")
    expect(item).to_contain_text("打完 0／10 屆")
    item.click()
    expect(page.locator("#tn-detail")).to_contain_text("沒打完 viewer 就被關掉了")
    # 沒有「我的成績」、還沒有資料的區塊不能印出「null」
    assert "null" not in page.locator("#tn-detail").inner_text()


def add_history(site: Site, *days: str) -> list[str]:
    """歷史裡放幾次沒打完的店家賽，回傳 id。"""
    ids = [f"tournament-202612{day}-100000-0000000{i}" for i, day in enumerate(days)]
    for tid, day in zip(ids, days):
        d = site.root / "results" / tid
        d.mkdir()
        (d / "tournament.json").write_text(json.dumps({
            "kind": "tournament", "created": f"2026-12-{day}T10:00:00", "running": False, "finished": False, "cancelled": True,
            "config": {"players": 9, "swiss_rounds": 5, "top_cut": 4, "events": 10, "sideboard": False, "seed": int(day)},
            "decks": [], "entrants": [], "events": [], "summary": {"events": 0, "me": None, "decks": []}}), encoding="utf-8")
    return ids


@feature("tournament.history")
def test_only_the_last_opened_tournament_is_shown(page: Page, site: Site):
    """連點兩次店家賽、或又回到列表，前一次的回應晚到：不能把畫面換掉。"""
    first, second = add_history(site, "01", "02")
    open_tournament(page)
    item = {tid: page.locator(f'#tn-list .tn-item[data-id="{tid}"]') for tid in (first, second)}
    held = Held(page, f"**/api/tournaments/{first}")
    item[first].click()
    item[second].click()
    expect(page.locator("#tn-detail")).to_be_visible()
    held.release()
    assert page.evaluate("tnDetailId") == second
    expect(page.locator("#tn-detail")).to_contain_text("種子 2")

    held = Held(page, f"**/api/tournaments/{second}")
    open_tab(page, "tournament")  # 正在看的那次會重讀
    held.wait()
    page.get_by_role("button", name="← 店家賽").click()
    held.release()
    expect(page.locator("#tn-home")).to_be_visible()
    expect(page.locator("#tn-detail")).to_be_hidden()


@feature("tournament.replay")
def test_a_late_match_does_not_switch_the_page(page: Page, forge):
    """按了比賽的「回放」、還在讀的時候切到別頁：讀好之後不能把人拉到結果頁。"""
    setup(page, ["red"] * 3 + ["blue"] * 2)
    page.fill("#tn-events", "1")
    page.click("#tn-start")
    wait_done(page)
    page.click("#tn-view")
    page.locator("#tn-round-chips button").first.click()
    held = Held(page, re.compile(r"/api/runs/."))
    page.locator("#tn-pairings li").get_by_role("button", name="回放").first.click()
    held.wait()
    open_tab(page, "settings")
    held.release()
    expect(page.locator("#tab-settings")).to_have_class(re.compile(r"\bactive\b"))
    expect(page.locator("#tab-replay")).not_to_have_class(re.compile(r"\bactive\b"))


@feature("tournament.events")
def test_half_scheduled_rounds_say_what_is_left(page: Page, site: Site):
    """打到一半的屆：同一輪只排了一部分時寫還有幾桌沒排；四強只排了一場時，標籤還是「四強」。"""
    from deckanvil.tournament import Result, Tournament, event_rows, summarize

    decks = [{"name": "Test Red", "file": "decks/red.txt", "snapshot": "decks/0-red.txt", "count": 16}]
    entrants = [{"name": f"Test Red #{k + 1}", "deck": 0, "me": False} for k in range(16)]
    win = Result((2, 0))
    first = Tournament(1, 16, 5, 8, seed=1)  # 第 2 輪只打完第 1～4 桌：第 3 輪只排了第一區
    for p in first.advance():
        first.report(p.id, win)
    for p in first.advance()[:4]:
        first.report(p.id, win)
    first.advance()
    assert len(first.swiss[2]) == 4
    second = Tournament(2, 16, 5, 8, seed=2)  # 八強打完前兩場：四強只排了第一場
    batch = second.advance()
    while batch[0].stage == "swiss":
        for p in batch:
            second.report(p.id, win)
        batch = second.advance()
    for p in batch[:2]:
        second.report(p.id, win)
    second.advance()
    assert [len(r) for r in second.playoff] == [4, 1]
    events = [first, second]
    d = site.root / "results" / "tournament-20261201-100000-0ddba11"
    d.mkdir()
    (d / "tournament.json").write_text(json.dumps({
        "kind": "tournament", "created": "2026-12-01T10:00:00", "running": False, "finished": False, "cancelled": True,
        "config": {"players": 16, "swiss_rounds": 5, "top_cut": 8, "events": 2, "sideboard": False, "seed": 1},
        "decks": decks, "entrants": entrants,
        "events": [dict(t.to_json(), rows=event_rows(t, entrants)) for t in events],
        "summary": summarize(entrants, decks, events)}), encoding="utf-8")
    open_tournament(page)
    page.locator("#tn-list .tn-item").click()
    rounds = page.locator("#tn-round-chips button")
    expect(rounds).to_have_text(["第 1 輪", "第 2 輪", "第 3 輪"])
    expect(rounds.last).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#tn-pairings li")).to_have_count(4)
    expect(page.locator("#tn-unscheduled")).to_have_text("還有 4 桌要等同一區打完上一輪才排")
    rounds.nth(1).click()  # 排完的輪不寫
    expect(page.locator("#tn-pairings li")).to_have_count(8)
    expect(page.locator("#tn-unscheduled")).to_have_count(0)
    page.locator("#tn-events-chips button").nth(1).click()
    expect(rounds).to_have_text(["第 1 輪", "第 2 輪", "第 3 輪", "第 4 輪", "第 5 輪", "八強", "四強"])
    expect(page.locator("#tn-pairings li")).to_have_count(1)
    expect(page.locator("#tn-unscheduled")).to_have_text("還有 1 場等前一輪打完才排")


def pie(page: Page, key: str):
    return page.locator(f'#tn-pies figure[data-pie="{key}"]')


def slice_counts(page: Page, key: str) -> dict[str, int]:
    return {s.get_attribute("data-deck"): int(s.get_attribute("data-count"))
            for s in pie(page, key).locator(".tn-pie-slice").all()}


@feature("tournament.share")
def test_deck_share_pies(page: Page, forge, site: Site):
    setup(page, ["red"] * 4 + ["blue"] * 5)
    page.fill("#tn-events", "2")
    page.click("#tn-start")
    wait_done(page)
    page.click("#tn-view")
    expect(page.locator("#tn-pies figure")).to_have_count(3)
    expect(pie(page, "field").locator("figcaption")).to_have_text("參賽共 9 人")
    expect(pie(page, "cut").locator("figcaption")).to_have_text("進決賽圈2 屆共 8 個名額")
    expect(pie(page, "champ").locator("figcaption")).to_have_text("冠軍2 屆")
    # 三張圖同一個順序（依參賽人數）：藍 5 人在前、紅 4 人在後
    assert slice_counts(page, "field") == {"decks/blue.txt": 5, "decks/red.txt": 4}
    assert [s.get_attribute("data-deck") for s in pie(page, "field").locator(".tn-pie-slice").all()] == \
        ["decks/blue.txt", "decks/red.txt"]
    # 進決賽圈、冠軍：跟每一屆的名次表對得上（0 人次的牌組不畫）
    tid = page.evaluate("tnDetailId")
    data = page.request.get(f"{site.url}api/tournaments/{tid}").json()
    cut: dict[str, int] = {}
    champ: dict[str, int] = {}
    for e in data["events"]:
        for r in e["rows"]:
            f = data["decks"][r["deck"]]["file"]
            if r["cut"]:
                cut[f] = cut.get(f, 0) + 1
            if r["place"] == 1:
                champ[f] = champ.get(f, 0) + 1
    assert sum(cut.values()) == 8 and sum(champ.values()) == 2
    assert slice_counts(page, "cut") == cut
    assert slice_counts(page, "champ") == champ
    order = ["decks/blue.txt", "decks/red.txt"]
    for key, counts in (("cut", cut), ("champ", champ)):
        assert [s.get_attribute("data-deck") for s in pie(page, key).locator(".tn-pie-slice").all()] == \
            [f for f in order if f in counts]
    red = cut.get("decks/red.txt", 0)
    if red:  # 網頁的 Math.round 是四捨五入；Python 的 round 會把 62.5 變成 62
        expect(pie(page, "cut").locator(".tn-pie-labels")).to_contain_text(f"{int(red / 8 * 100 + 0.5)}%・{red} 人次")
    expect(pie(page, "field").locator("svg")).to_have_attribute("aria-label", "參賽：Test Blue 56%、Test Red 44%")
    expect(pie(page, "field").locator(".tn-pie-labels")).to_contain_text("56%・5 人")
    assert pie(page, "field").locator(".tn-pie-slice title").first.text_content() == "Test Blue：5 人（56%）"
    expect(pie(page, "field").locator(".tn-pie-slice path").first).to_have_attribute("fill", re.compile(r"var\(--"))


@feature("tournament.share", "app.art_credit")
def test_pies_use_card_art_and_list_the_artists(page: Page, forge, site: Site):
    """開了卡圖：圓餅圖用代表牌的插畫填，下方集中列出每張插畫的畫家和版權。"""
    fake_card_images(page)
    turn_on_images(page)
    setup(page, ["red"] * 4 + ["blue"] * 5)
    red, blue, wotc = "Soul-Scar Mage（Soul-Scar Mage Painter）", "Opt（Opt Painter）", " © Wizards of the Coast"
    expect(page.locator("#tn-pool-credit")).to_have_text(f"插畫：{red}、{blue}{wotc}")
    page.fill("#tn-events", "1")
    page.click("#tn-start")
    wait_done(page)
    page.click("#tn-view")
    expect(pie(page, "field").locator(".tn-pie-slice image")).to_have_count(2)
    # 滑鼠停在扇形上不能改變卡圖的顏色（Scryfall 的圖片規定），只顯示提示
    part = pie(page, "field").locator(".tn-pie-slice").first
    part.hover()
    assert part.evaluate("n => n.matches(':hover') && getComputedStyle(n).filter") == "none"
    # 三張圓餅圖和表格用到同一張牌，只列一次
    expect(page.locator("#tn-decks > .art-credit")).to_have_text(re.compile("^插畫：[^、]+、[^、]+ © Wizards of the Coast$"))
    for text in (red, blue):
        expect(page.locator("#tn-decks > .art-credit")).to_contain_text(text)
    expect(page.locator("#tn-detail .art-credit")).to_have_count(1)
    page.locator("#tn-detail .back-link").click()
    pool_row(page, "decks/blue.txt").get_by_role("button", name=re.compile("^移除")).click()
    expect(page.locator("#tn-pool-credit")).to_have_text(f"插畫：{red}{wotc}")  # 拿掉一副，畫家也跟著少一個


@feature("tournament.share")
def test_deck_share_pies_fold_small_decks_into_others(page: Page, site: Site):
    """9 副牌組：參賽人數前 6 名以外的併成「其他」；沒有決賽圈就不畫那張。"""
    d = site.root / "results" / "tournament-20261201-100000-cafebabe"
    d.mkdir()
    counts = [9, 8, 7, 6, 5, 4, 3, 2, 1]
    decks = [{"name": f"牌組 {k + 1}", "file": f"decks/d{k}.txt", "snapshot": "decks/none.txt", "count": n}
             for k, n in enumerate(counts)]
    entrants = [{"name": x["name"], "deck": k, "me": False} for k, x in enumerate(decks) for _ in range(x["count"])]
    rows = [{"place": p + 1, "player": p, "name": e["name"], "deck": e["deck"], "me": False, "cut": False,
             "points": 0, "wins": 0, "losses": 0, "draws": 0, "omw": 0, "gwp": 0, "ogw": 0}
            for p, e in enumerate(reversed(entrants))]  # 第 1 名是「牌組 9」
    (d / "tournament.json").write_text(json.dumps({
        "kind": "tournament", "created": "2026-12-01T10:00:00", "running": False, "finished": True,
        "config": {"players": 45, "swiss_rounds": 6, "top_cut": 0, "events": 1, "sideboard": False, "seed": 1},
        "decks": decks, "entrants": entrants,
        "events": [{"number": 1, "players": 45, "swiss_rounds": 6, "top_cut": 0, "seed": 1, "tiebreak": [],
                    "swiss": [], "playoff": [], "cut": [], "finished": True, "rows": rows}],
        "summary": {"events": 1, "me": None, "decks": [
            {"deck": k, "name": x["name"], "players": x["count"], "avg_place": 1.0, "top_cut": None, "champions": 0,
             "wins": 0, "losses": 0, "draws": 0, "rate": 0.5} for k, x in enumerate(decks)]}}), encoding="utf-8")
    open_tournament(page)
    page.locator("#tn-list .tn-item").click()
    expect(page.locator("#tn-pies figure")).to_have_count(2)  # 沒有決賽圈
    field = slice_counts(page, "field")
    assert list(field.values()) == [9, 8, 7, 6, 5, 4, 6]  # 最後一塊是「其他」：3 + 2 + 1
    expect(pie(page, "field").locator(".tn-pie-labels")).to_contain_text("其他（3 副）")
    assert pie(page, "field").locator(".tn-pie-slice title").last.text_content() == \
        "其他（3 副）：6 人（13%）\n牌組 7 3 人、牌組 8 2 人、牌組 9 1 人"
    assert slice_counts(page, "champ") == {"": 1}  # 冠軍是「牌組 9」，在「其他」裡



@feature("tournament.ai", "tournament.events")
def test_styles_are_listed_sent_and_shown(page: Page, forge, site: Site):
    make_ai(site, "Reckless", "Default", "Cautious")
    setup(page, ["red"] * 3 + ["blue"] * 2)
    expect(ai_select(page, 0).locator('optgroup[label="Forge AI 的風格"] option')).to_have_text(["預設", "謹慎", "莽撞"])
    ai_select(page, 0).select_option("Reckless")
    ai_select(page, 3).select_option("Cautious")
    page.fill("#tn-events", "1")
    with page.expect_request(lambda r: r.url.endswith("/api/tournaments") and r.method == "POST") as req:
        page.click("#tn-start")
    assert [p["ai"] for p in req.value.post_data_json["players"]] == ["Reckless", "Default", "Default", "Cautious",
                                                                      "Default"]
    wait_done(page)
    page.click("#tn-view")
    event = page.locator("#tn-event")
    expect(event.locator("table thead")).to_contain_text("風格")
    expect(event.locator("table tbody tr.me")).to_contain_text("莽撞")
    expect(event.locator("table tbody tr", has_text="玩家 4")).to_contain_text("謹慎")
    page.locator("#tn-round-chips button").first.click()
    expect(page.locator("#tn-pairings")).to_contain_text("（Test Red・莽撞）")


RED_B = """About
Name Test Red B

Deck
24 Mountain
16 Soul-Scar Mage
12 Lightning Strike
4 Kumano Faces Kakkazan
4 Opt
"""


@feature("tournament.themes", "tournament.share")
def test_similar_decks_are_one_slice(page: Page, forge, site: Site):
    (site.root / "decks" / "red2.txt").write_text(RED_B, encoding="utf-8")  # 紅改了幾張的版本
    page.reload()
    open_tournament(page)
    for f in ("red.txt", "red2.txt", "blue.txt"):
        add_deck(page, f)
    lineup = ["red"] * 3 + ["red2"] * 2 + ["blue"] * 4
    page.fill("#tn-count", str(len(lineup)))
    for k, d in enumerate(lineup):
        deck_select(page, k).select_option(f"decks/{d}.txt")
    page.fill("#tn-events", "1")
    page.click("#tn-start")
    wait_done(page)
    page.click("#tn-view")
    slices = pie(page, "field").locator(".tn-pie-slice")
    expect(slices).to_have_count(2)  # 兩副紅合成一塊
    assert [(s.get_attribute("data-decks"), s.get_attribute("data-count")) for s in slices.all()] == \
        [("decks/red.txt|decks/red2.txt", "5"), ("decks/blue.txt", "4")]
    expect(pie(page, "field").locator(".tn-pie-labels")).to_contain_text("Test Red 等 2 副")
    assert slices.first.locator("title").text_content() == "Test Red 等 2 副：5 人（56%）\nTest Red 3 人、Test Red B 2 人"
    expect(page.locator("#tn-themes")).to_contain_text("Test Red、Test Red B 算同一個主題")
    expect(page.locator("#tn-decks tbody tr")).to_have_count(3)  # 表格還是每副牌一列


VLLM = {"id": "local", "name": "本機 vLLM", "backend": "openai", "model": "m1", "base_url": "http://127.0.0.1:8000/v1"}


@pytest.fixture
def llm(site: Site, monkeypatch):
    """一個 OpenAI 相容伺服器的駕駛，同時跑 2 局；駕駛換成不呼叫 LLM 的（每題都交給 Forge AI）。"""
    from deckanvil.pilot import settings as pilot_settings
    from deckanvil.pilot.backends import ForgeBackend

    (site.root / "data" / "pilot-settings.json").write_text(json.dumps(
        {"version": 1, "profiles": [VLLM], "servers": {VLLM["base_url"]: {"backend": "openai", "parallel": 2}}}),
        encoding="utf-8")
    monkeypatch.setattr(pilot_settings, "make_backend", lambda profile, keep_prompts=False, unload=True: ForgeBackend())
    return VLLM


@feature("tournament.llm")
def test_llm_estimate_follows_stop_level(page: Page, forge, llm, site: Site):
    """LLM 駕駛的停點是「完整」：每場三戰兩勝的時間和總時間都乘上倍數，並說明。"""
    path = site.root / "data" / "pilot-settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profiles"][0]["stops"] = "full"
    path.write_text(json.dumps(data), encoding="utf-8")
    make_ai(site, "Default")
    setup(page, ["red"] * 3 + ["blue"] * 3)
    ai_select(page, 1).select_option("llm:local")
    page.fill("#tn-events", "1")
    estimate = page.locator("#tn-estimate")
    expect(estimate).to_contain_text("最多約 3 場有 LLM（每場三戰兩勝約 1.3～3 小時），同時最多 2 場 → 約 2.5～6 小時")
    expect(estimate).to_contain_text("停點有「完整」，決策次數約為精簡的 2.5～3 倍")


@feature("tournament.llm")
def test_llm_vs_llm_counts_double_in_the_estimate(page: Page, forge, llm, site: Site):
    """兩個 LLM 參賽者可能碰頭：那場只佔一個名額，但要問兩倍的決策，時間照兩場算。"""
    make_ai(site, "Default")
    setup(page, ["red"] * 3 + ["blue"] * 3)
    ai_select(page, 0).select_option("llm:local")
    ai_select(page, 1).select_option("llm:local")
    page.fill("#tn-events", "1")
    expect(page.locator("#tn-estimate")).to_contain_text(  # 6 人單淘汰 5 場，兩人最多各打 3 場、最多碰頭 1 場
        "最多約 5 場有 LLM（每場三戰兩勝約 30～60 分鐘；其中最多約 1 場兩邊都是 LLM，要問兩倍的決策，時間加倍），"
        "同時最多 2 場 → 約 1.5～3 小時")


@feature("tournament.llm", "tournament.random", "tournament.schedule")
def test_llm_pilots_can_enter_the_tournament(page: Page, forge, llm, site: Site):
    make_ai(site, "Default", "Reckless")
    setup(page, ["red"] * 3 + ["blue"] * 3)
    select = ai_select(page, 1)
    expect(select.locator('optgroup[label="LLM 駕駛"] option')).to_have_text(["本機 vLLM（m1）"])
    select.select_option("llm:local")
    page.fill("#tn-events", "1")
    expect(page.locator("#tn-estimate")).to_contain_text(  # 6 人單淘汰最多 3 輪，兩場一批
        "有 LLM 駕駛：最多約 3 場有 LLM（每場三戰兩勝約 30～60 分鐘），同時最多 2 場 → 約 1～2 小時")
    page.evaluate("Math.random = () => 0.999")
    page.click("#tn-random-ai")  # 選了 LLM 的人不動
    assert lineup_values(page, 1) == ["Reckless", "llm:local"] + ["Reckless"] * 4
    page.reload()
    open_tournament(page)
    expect(page.locator("#tn-lineup tr")).to_have_count(6)
    assert lineup_values(page, 1)[1] == "llm:local"
    slots = site.app.state.llm_slots
    assert slots.acquire([VLLM["base_url"]], 2, "對打") == 2  # 對打佔滿名額：有 LLM 的比賽要等
    FakePool.delay = 0.3
    with page.expect_request(lambda r: r.url.endswith("/api/tournaments") and r.method == "POST") as req:
        page.click("#tn-start")
    assert req.value.post_data_json["players"][1] == {"deck": "decks/red.txt", "ai": "Default", "level": "Fast", "pilot": "local"}
    assert req.value.post_data_json["players"][0]["pilot"] == "forge"
    expect(page.locator("#tn-msg")).to_contain_text("等 LLM 名額（對打用了 2 個）", timeout=10000)
    slots.release([VLLM["base_url"]], 2, "對打")
    expect(page.locator("#tn-decision")).to_contain_text("玩家 2（LLM）剛決定", timeout=10000)
    wait_done(page)
    expect(page.locator("#tn-decision")).to_be_hidden()
    assert slots.usage() == {}
    page.click("#tn-view")
    event = page.locator("#tn-event")
    expect(event.locator("table thead")).to_contain_text("風格")
    expect(event.locator("table tbody tr", has_text="玩家 2")).to_contain_text("LLM：本機 vLLM")
    page.locator("#tn-round-chips button").first.click()
    expect(page.locator("#tn-pairings")).to_contain_text("（Test Red・LLM：本機 vLLM）")


@feature("tournament.llm")
def test_deleted_pilot_blocks_start(page: Page, forge, llm, site: Site):
    setup(page, ["red"] * 3 + ["blue"] * 3)
    ai_select(page, 2).select_option("llm:local")
    (site.root / "data" / "pilot-settings.json").write_text(json.dumps({"version": 1, "profiles": [
        dict(VLLM, id="other", name="別的駕駛")]}), encoding="utf-8")  # 選好之後駕駛被刪掉了
    page.reload()
    open_tournament(page)
    select = ai_select(page, 2)
    expect(select).to_have_class(re.compile("missing"))
    expect(select.locator("option:checked")).to_have_text("找不到的駕駛")
    expect(page.locator("#tn-structure")).to_have_text("玩家 3選的 LLM 駕駛找不到了（可能被刪掉了），請重新選")
    expect(page.locator("#tn-start")).to_be_disabled()
    select.select_option("Default")  # 換回 Forge AI 就能開始
    expect(select).not_to_have_class(re.compile("missing"))
    expect(page.locator("#tn-start")).to_be_enabled()
