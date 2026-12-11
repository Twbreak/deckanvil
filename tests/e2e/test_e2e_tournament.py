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

from conftest import TINY, Site, open_tab
from fake_tourney import FakePool, install
from featuremark import feature
from playwright.sync_api import Page, expect


@pytest.fixture
def forge(monkeypatch) -> type[FakePool]:
    return install(monkeypatch)


def open_tournament(page: Page) -> None:
    open_tab(page, "tournament")
    expect(page.locator("#tn-home")).to_be_visible()


def add_deck(page: Page, filename: str) -> None:
    page.click("#tn-add")
    dialog = page.locator("#deck-picker")
    expect(dialog).to_be_visible()
    dialog.locator(".dk", has_text=filename).click()
    expect(dialog).to_be_hidden()


def row(page: Page, deck: str):
    return page.locator(f'#tn-entries tr[data-deck="{deck}"]')


def set_count(page: Page, deck: str, n: int) -> None:
    row(page, deck).locator('input[type="number"]').fill(str(n))


def setup(page: Page, red: int, blue: int) -> None:
    open_tournament(page)
    add_deck(page, "red.txt")
    add_deck(page, "blue.txt")
    set_count(page, "decks/red.txt", red)
    set_count(page, "decks/blue.txt", blue)


def expect_structure(page: Page, rounds: str, cut: str) -> None:
    expect(page.locator("#tn-rounds")).to_have_value(rounds)
    expect(page.locator("#tn-cut")).to_have_value(cut)


@feature("tournament.entries")
def test_entries_are_picked_counted_and_remembered(page: Page):
    open_tournament(page)
    expect(page.locator("#tn-entries")).to_contain_text("還沒有參賽牌組")
    expect(page.locator("#tn-start")).to_be_disabled()
    add_deck(page, "red.txt")
    expect(row(page, "decks/red.txt")).to_contain_text("Test Red")
    expect(row(page, "decks/red.txt").locator('input[type="radio"]')).to_be_checked()  # 第一副自動是「我」
    page.click("#tn-add")
    dialog = page.locator("#deck-picker")
    expect(dialog.locator(".dk", has_text="Tiny")).to_have_class(re.compile(r"\bblocked\b"))  # 張數不合法
    expect(dialog.locator(".dk", has_text="red.txt")).to_contain_text("已經加入")
    dialog.locator(".dk", has_text="blue.txt").click()
    expect(dialog).to_be_hidden()
    set_count(page, "decks/red.txt", 3)
    set_count(page, "decks/blue.txt", 4)
    expect(page.locator("#tn-players")).to_have_text("共 7 人")
    row(page, "decks/blue.txt").locator('input[type="radio"]').check()

    page.reload()
    open_tournament(page)
    expect(page.locator("#tn-entries tr[data-deck]")).to_have_count(2)
    expect(row(page, "decks/red.txt").locator('input[type="number"]')).to_have_value("3")
    expect(row(page, "decks/blue.txt").locator('input[type="radio"]')).to_be_checked()
    row(page, "decks/blue.txt").get_by_role("button", name="移除 Test Blue").click()
    expect(page.locator("#tn-entries tr[data-deck]")).to_have_count(1)
    expect(row(page, "decks/red.txt").locator('input[type="radio"]')).to_be_checked()  # 「我」移到剩下的那副
    expect(page.locator("#tn-players")).to_have_text("共 3 人")


@feature("tournament.structure")
def test_rounds_and_top_cut_follow_mtr_and_can_be_changed(page: Page):
    setup(page, 4, 4)
    expect_structure(page, "0", "8")
    expect(page.locator("#tn-cut")).to_be_disabled()
    expect(page.locator("#tn-structure")).to_have_text("全部 8 人直接單淘汰（MTR 建議）")
    for red, blue, expected in ((4, 5, ("5", "4")), (12, 5, ("5", "8")), (28, 5, ("6", "8"))):
        set_count(page, "decks/red.txt", red)
        set_count(page, "decks/blue.txt", blue)
        expect_structure(page, *expected)
    expect(page.locator("#tn-structure")).to_have_text("瑞士 6 輪，前 8 名進決賽圈（單淘汰）（MTR 建議）")
    expect(page.locator("#tn-estimate")).to_contain_text("每屆 103 場比賽")  # 6 輪 × 16 場 + 7 場

    set_count(page, "decks/red.txt", 2)
    set_count(page, "decks/blue.txt", 2)
    expect(page.locator("#tn-structure")).to_contain_text("參賽人數要在 5～64 人之間")
    expect(page.locator("#tn-start")).to_be_disabled()

    set_count(page, "decks/red.txt", 4)
    set_count(page, "decks/blue.txt", 5)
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


@feature("tournament.start", "tournament.sideboard", "tournament.summary", "tournament.events")
def test_start_follow_and_read_the_results(page: Page, forge, errors, site: Site):
    setup(page, 4, 5)
    row(page, "decks/blue.txt").locator('input[type="radio"]').check()
    page.fill("#tn-events", "2")
    expect(page.locator("#tn-sideboard")).not_to_be_checked()  # 預設不換備牌
    page.check("#tn-sideboard")
    page.click("#tn-adv-toggle")
    page.fill("#tn-seed", "42")
    expect(page.locator("#tn-estimate")).to_contain_text("每屆 23 場比賽，2 屆共 46 場")
    with page.expect_request(lambda r: r.url.endswith("/api/tournaments") and r.method == "POST") as req:
        page.click("#tn-start")
    body = req.value.post_data_json
    assert body == {"entries": [{"deck": "decks/red.txt", "count": 4}, {"deck": "decks/blue.txt", "count": 5}],
                    "me": "decks/blue.txt", "swiss_rounds": 5, "top_cut": 4, "events": 2, "sideboard": True,
                    "seed": 42, "parallel": 3}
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
    setup(page, 3, 2)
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
    setup(page, 3, 2)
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
    setup(page, 3, 2)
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
    setup(page, 3, 2)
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
    setup(page, 4, 5)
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
    if red:
        expect(pie(page, "cut").locator(".tn-pie-labels")).to_contain_text(f"{round(red / 8 * 100)}%・{red} 人次")
    expect(pie(page, "field").locator("svg")).to_have_attribute("aria-label", "參賽：Test Blue 56%、Test Red 44%")
    expect(pie(page, "field").locator(".tn-pie-labels")).to_contain_text("56%・5 人")
    assert pie(page, "field").locator(".tn-pie-slice title").first.text_content() == "Test Blue：5 人（56%）"
    expect(pie(page, "field").locator(".tn-pie-slice path").first).to_have_attribute("fill", re.compile(r"var\(--"))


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
        "其他（3 副）：6 人（13%）\n牌組 7、牌組 8、牌組 9"
    assert slice_counts(page, "champ") == {"": 1}  # 冠軍是「牌組 9」，在「其他」裡

