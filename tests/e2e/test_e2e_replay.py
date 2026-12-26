"""回放：對局列表、盤面、換步、log、詳細資料、卡圖。

假對局（conftest.replay_game）有 16 步，其中 1 步是階段（PHASE），預設略過，所以看得到 15 步：
0、1 調度｜2 第 1 回合｜3 上地｜4 施放法師｜5 法師進場（召喚失調）｜6 第 2 回合｜7 對手上地｜
8 第 3 回合｜9 上第二張山｜10 施放雷擊｜11 雷擊傷害｜12 階段｜13 攻擊｜14 戰鬥傷害｜15 勝負
"""

from __future__ import annotations

import re

import pytest
from conftest import LOG_RUN, MULTI_RUN, PNG, REPLAY_RUN, Held, Site, fake_card_images, open_tab, turn_on_images
from featuremark import feature
from playwright.sync_api import Page, expect


def open_game(page: Page, run: str = REPLAY_RUN, n: int = 0) -> None:
    """進入結果（會自動開第一局），要看別局再點；等盤面讀好才回來，不然按鍵會被晚到的讀取蓋掉。"""
    open_tab(page, "replay")
    if page.locator("#tab-replay.browsing").count():
        page.locator(f'#rg-list .rc[data-run="{run}"]').first.click()
    board = page.locator("#board .pbar").first
    expect(page.locator("#game-list li.game.active")).to_have_count(1)
    expect(board).to_be_visible()
    game = page.locator("#game-list li.game").nth(n)
    if not re.search(r"\bactive\b", game.get_attribute("class") or ""):
        game.click()
        expect(game).to_have_class(re.compile(r"\bactive\b"))
        expect(board).to_be_visible()
    expect(page.locator("#step-label")).to_have_text(re.compile(r"^1 / \d+$"))


def go(page: Page, i: int) -> None:
    """點 log 的第 i 步。"""
    page.click(f'#log li[data-i="{i}"]')


def label(page: Page):
    return page.locator("#step-label")


def board_card(page: Page, side: str, name: str):
    return page.locator(f"#board .side-{side} .card", has=page.locator(".c-name", has_text=name))


@feature("replay.games")
def test_game_list(page: Page):
    open_tab(page, "replay")
    page.locator(f'#rg-list .rc[data-run="{REPLAY_RUN}"]').click()
    games = page.locator("#game-list li.game")
    expect(games).to_have_count(3)
    expect(games.nth(0)).to_have_class(re.compile(r"\bactive\b"))  # 進入結果就開第一局
    expect(page.locator("#board .pbar").first).to_be_visible()
    expect(games.nth(0)).to_contain_text("我方勝")
    expect(games.nth(1)).to_contain_text("對手勝")
    expect(games.nth(0)).to_contain_text("3 回合")
    games.nth(1).click()
    expect(games.nth(1)).to_have_class(re.compile(r"\bactive\b"))
    expect(label(page)).to_have_text("1 / 15")
    games.nth(2).press("Enter")
    expect(games.nth(2)).to_have_class(re.compile(r"\bactive\b"))


@feature("replay.view_switch")
def test_view_switch_is_remembered(page: Page):
    open_game(page)
    page.click('#run-view [data-view="analysis"]')
    expect(page.locator("#tab-replay")).to_have_class(re.compile(r"\bview-analysis\b"))
    expect(page.locator("#ana-body")).to_contain_text("總覽")
    page.click("#back-to-runs")
    page.locator(f'#rg-list .rc[data-run="{LOG_RUN}"]').click()  # 換一批結果，還是在分析
    expect(page.locator("#tab-replay")).to_have_class(re.compile(r"\bview-analysis\b"))
    page.click('#run-view [data-view="replay"]')
    expect(page.locator("#tab-replay")).not_to_have_class(re.compile(r"\bview-analysis\b"))
    expect(page.locator("#game-list li.game").first).to_be_visible()


@feature("replay.view_switch")
def test_view_picked_while_the_games_load_is_kept(page: Page):
    """剛進結果、每一局的清單還沒讀回來就切「回放｜分析」：讀回來之後照使用者選的，不能又切回上次的畫面。"""
    tab = page.locator("#tab-replay")
    open_tab(page, "replay")
    held = Held(page, f"**/api/runs/{REPLAY_RUN}")
    page.locator(f'#rg-list .rc[data-run="{REPLAY_RUN}"]').click()
    page.click('#run-view [data-view="analysis"]')
    held.release()
    expect(tab).to_have_class(re.compile(r"\bview-analysis\b"))
    expect(page.locator("#ana-body .ana-section h2").first).to_be_visible()

    page.click("#back-to-runs")
    held = Held(page, f"**/api/runs/{LOG_RUN}")
    page.locator(f'#rg-list .rc[data-run="{LOG_RUN}"]').click()  # 上次看的是分析
    page.click('#run-view [data-view="replay"]')
    held.release()
    expect(tab).not_to_have_class(re.compile(r"\bview-analysis\b"))
    expect(page.locator("#game-list li.game.active")).to_be_visible()
    expect(page.locator("#board .pbar").first).to_be_visible()


@feature("replay.board", "replay.combat")
def test_board_shows_players_and_battlefield(page: Page):
    open_game(page)
    page.keyboard.press("End")
    expect(label(page)).to_have_text("15 / 15")
    opp_bar = page.locator("#board .side-opp .pbar")
    expect(opp_bar).to_contain_text("對手")
    expect(opp_bar).to_contain_text("Test Blue")
    expect(opp_bar).to_contain_text("♥ 16")
    expect(opp_bar).to_contain_text("牌庫 50")
    expect(page.locator("#board .side-me .row-hand")).to_contain_text("手牌 0")
    lands = page.locator("#board .side-me .row-lands")
    expect(lands).to_contain_text("Mountain")
    expect(lands).to_contain_text("×2")  # 兩張一樣的山疊成一疊
    expect(page.locator("#board .side-me .row-perm")).to_contain_text("Soul-Scar Mage")
    expect(page.locator("#board .middle")).to_contain_text("第 3 回合")

    go(page, 5)  # 剛進場：召喚失調
    mage = board_card(page, "me", "Soul-Scar Mage")
    expect(mage).to_have_class(re.compile(r"\bsick\b"))
    expect(mage).to_contain_text("召喚失調")
    expect(mage).to_contain_text("1/2")
    go(page, 13)  # 攻擊中、橫置
    expect(mage).to_have_class(re.compile(r"\battacking\b"))
    expect(mage).to_have_class(re.compile(r"\btapped\b"))
    expect(mage).to_contain_text("攻擊中")


@feature("replay.opp_hand")
def test_opponent_hand_can_be_hidden(page: Page):
    open_game(page)
    opp_hand = page.locator("#board .side-opp .row-hand")
    expect(opp_hand).to_contain_text("Counterspell")
    open_tab(page, "settings")
    page.click('#tab-settings .subtabs button[data-sub="display"]')
    page.uncheck("#opt-hands")
    open_tab(page, "replay")
    expect(opp_hand.locator(".card.back")).to_have_count(1)
    expect(opp_hand).not_to_contain_text("Counterspell")


@feature("replay.zones")
def test_graveyard_list(page: Page):
    open_game(page)
    page.keyboard.press("End")
    page.locator("#board .side-me button.pile", has_text="墳墓場 1").click()
    detail = page.locator("#detail")
    expect(detail).to_contain_text("墳墓場（1）")
    detail.get_by_text("Lightning Strike").click()
    expect(detail.locator("h3")).to_have_text("Lightning Strike")
    page.locator("#board .side-opp button.pile", has_text="放逐 0").click()
    expect(detail).to_contain_text("沒有牌")


@feature("replay.step")
def test_step_buttons_and_slider(page: Page):
    open_game(page)
    page.click("#btn-next")
    expect(label(page)).to_have_text("2 / 15")
    page.click("#btn-prev")
    expect(label(page)).to_have_text("1 / 15")
    page.click("#btn-next-turn")  # 第 1 回合開始（第 2 步）
    expect(label(page)).to_have_text("3 / 15")
    page.click("#btn-next-turn")
    expect(label(page)).to_have_text("7 / 15")
    expect(page.locator("#board .middle")).to_contain_text("第 2 回合")
    page.click("#btn-prev-turn")  # 在回合開頭，再往前一個回合
    expect(label(page)).to_have_text("3 / 15")
    page.locator("#slider").fill("10")
    expect(label(page)).to_have_text("11 / 15")


@feature("replay.keys")
def test_keyboard_shortcuts(page: Page):
    open_game(page)
    keys = page.keyboard
    keys.press("ArrowRight")
    expect(label(page)).to_have_text("2 / 15")
    keys.press("End")
    expect(label(page)).to_have_text("15 / 15")
    keys.press("Home")
    expect(label(page)).to_have_text("1 / 15")
    keys.press("PageDown")
    expect(label(page)).to_have_text("3 / 15")
    keys.press("PageDown")
    expect(label(page)).to_have_text("7 / 15")
    keys.press("PageUp")
    expect(label(page)).to_have_text("3 / 15")
    keys.press("ArrowLeft")
    expect(label(page)).to_have_text("2 / 15")
    keys.press(" ")
    expect(page.locator("#btn-play")).to_have_text("⏸")
    keys.press(" ")
    expect(page.locator("#btn-play")).to_have_text("▶")
    # 播放會馬上前進一步，停在第幾步要看第二下空白鍵有沒有搶在它前面；先回到第一步再測
    keys.press("Home")
    expect(label(page)).to_have_text("1 / 15")
    page.focus("#opt-skip-phase")  # 焦點在輸入元件上時按鍵不換步
    keys.press("End")
    expect(label(page)).to_have_text("1 / 15")


@feature("replay.autoplay")
def test_autoplay_runs_to_the_end(page: Page):
    open_game(page)
    page.select_option("#speed", "120")
    page.click("#btn-play")
    expect(page.locator("#btn-play")).to_have_text("⏸")
    expect(label(page)).to_have_text("15 / 15")
    expect(page.locator("#btn-play")).to_have_text("▶")  # 播到最後自己停


@feature("replay.skip_phase")
def test_skip_phase_steps(page: Page):
    open_game(page)
    expect(page.locator("#log li.log-phase")).to_have_count(0)
    page.uncheck("#opt-skip-phase")
    expect(label(page)).to_have_text("1 / 16")
    expect(page.locator("#log li.log-phase")).to_have_count(1)
    assert page.evaluate("localStorage.getItem('deckanvil.skipPhase')") == "0"
    page.reload()
    open_game(page)
    expect(label(page)).to_have_text("1 / 16")


@feature("replay.log")
def test_log_jumps_and_is_translated(page: Page):
    open_game(page)
    line = page.locator('#log li[data-i="3"]')
    expect(line).to_have_attribute("title", "Ai(1)-Test Red played Mountain (1)")  # 滑鼠停著看英文原文
    expect(line).to_have_class(re.compile(r"\bseat-me\b"))
    shown = line.inner_text()
    assert "played" not in shown and "我方" in shown, shown
    line.click()
    expect(line).to_have_class(re.compile(r"\bcurrent\b"))
    expect(label(page)).to_have_text("4 / 15")
    expect(page.locator('#log li[data-i="7"]')).to_have_class(re.compile(r"\bseat-opp\b"))


LAYOUT = """() => {
  const box = (s) => { const r = document.querySelector(s).getBoundingClientRect(); return [r.top, r.bottom]; };
  return { scroll: window.scrollY, height: window.innerHeight, pageHeight: document.documentElement.scrollHeight,
           board: box("#board"), controls: box("#tab-replay .controls"), log: box("#log"), current: box("#log li.current") };
}"""


@feature("replay.small_window")
@pytest.mark.parametrize("size", [(1280, 600), (1000, 700), (820, 560), (390, 780)])
def test_log_follows_without_scrolling_the_page(page: Page, size: tuple[int, int]):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    open_game(page)
    if size[0] <= 700:  # 手機寬度：對局列表在最上面，捲過它之後牌桌和 log 剛好佔滿一個畫面
        page.evaluate("document.querySelector('.table-wrap').scrollIntoView({ block: 'start' })")
    before = page.evaluate(LAYOUT)
    if size[0] > 700:
        assert before["pageHeight"] <= before["height"], "整頁不該捲動，各區自己捲"

    def check(detail_open: bool = False) -> None:
        now = page.evaluate(LAYOUT)
        assert now["scroll"] == before["scroll"], "網頁被捲走"
        assert now["board"] == before["board"], "牌桌的位置跑掉"
        if not detail_open:
            assert now["log"] == before["log"], "log 的位置跑掉"
        for part in ("board", "controls", "log"):  # 三個都在畫面裡，不用捲網頁
            assert now[part][0] >= -1 and now[part][1] <= now["height"] + 1, (part, now)
        assert now["board"][1] - now["board"][0] >= 150 and now["log"][1] - now["log"][0] >= 80, now
        assert now["current"][0] >= now["log"][0] - 1 and now["current"][1] <= now["log"][1] + 1, "目前步驟不在 log 的可見範圍"

    check()
    for _ in range(14):
        page.keyboard.press("ArrowRight")
        check()
    expect(label(page)).to_have_text("15 / 15")
    page.keyboard.press("Home")
    check()
    page.select_option("#speed", "120")
    page.click("#btn-play")
    expect(label(page)).to_have_text("15 / 15")
    check()
    board_card(page, "me", "Soul-Scar Mage").click()  # 詳細資料變長時 log 會變矮，但不能被擠掉
    expect(page.locator("#detail h3")).to_have_text("Soul-Scar Mage")
    page.wait_for_timeout(100)  # 等 ResizeObserver 重新對齊
    check(detail_open=True)


@feature("replay.copy_log")
def test_copy_log(page: Page, site: Site):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=site.url.rstrip("/"))
    open_game(page)
    go(page, 3)
    page.click("#log-copy")
    expect(page.locator("#log-copy")).to_have_text("已複製")
    text = page.evaluate("navigator.clipboard.readText()")
    assert REPLAY_RUN in text and "Test Red" in text and "Test Blue" in text
    assert "◀ 目前步驟" in text and "7" in text  # 亂數種子


@feature("replay.detail")
def test_card_detail(page: Page):
    open_game(page)
    page.keyboard.press("End")
    board_card(page, "me", "Soul-Scar Mage").click()
    detail = page.locator("#detail")
    expect(detail.locator("h3")).to_have_text("Soul-Scar Mage")
    expect(detail).to_contain_text("Creature — Human Wizard")
    expect(detail).to_contain_text("Prowess")
    expect(detail).to_contain_text("1/2")
    expect(board_card(page, "me", "Soul-Scar Mage")).to_have_class(re.compile(r"\bselected\b"))


@feature("replay.approx")
def test_text_log_replay_is_marked_approximate(page: Page):
    open_game(page, LOG_RUN)
    expect(page.locator("#approx-banner")).to_be_visible()
    expect(page.locator("#run-summary")).to_contain_text("盤面為近似重建")
    page.click("#back-to-runs")
    open_game(page, REPLAY_RUN)
    expect(page.locator("#approx-banner")).to_be_hidden()


@feature("replay.pairs")
def test_switch_pairing_in_a_batch(page: Page):
    open_tab(page, "replay")
    page.locator(f'#rg-list .rc[data-run="{MULTI_RUN}"]').first.click()
    pairs = page.locator("#run-summary .rh-pair")
    expect(pairs).to_have_count(2)
    expect(page.locator("#game-list li.matchup")).to_have_count(2)
    pairs.filter(has_text="Mono Green").click()
    expect(page.locator("#run-head")).to_contain_text("Mono Green")
    expect(page.locator("#game-list li.game.active")).to_be_visible()


@feature("replay.export")
def test_export_markdown(page: Page):
    open_tab(page, "replay")
    page.locator(f'#rg-list .rc[data-run="{REPLAY_RUN}"]').click()
    with page.expect_download() as dl:
        page.click("#export-run")
    assert dl.value.suggested_filename.endswith(".md")
    assert "Test Red" in open(dl.value.path(), encoding="utf-8").read()
    expect(page.locator("#game-list li.game.active")).to_have_count(1)
    expect(page.locator("#export-game")).to_be_enabled()
    with page.expect_download() as dl:
        page.click("#export-game")
    assert dl.value.suggested_filename.endswith(".md")


@feature("replay.land_colors")
def test_land_frame_matches_its_mana(page: Page):
    fake_card_images(page)
    turn_on_images(page, table_art=True)
    open_game(page)
    page.keyboard.press("End")
    for side, name, cls, frame in (("me", "Mountain", "c-r", "rgb(196, 71, 47)"), ("opp", "Island", "c-u", "rgb(58, 118, 189)")):
        land = board_card(page, side, name)
        expect(land).to_have_class(re.compile(rf"\b{cls}\b"))
        expect(land).to_have_css("background-color", frame)


@feature("replay.tokens")
def test_token_shows_its_own_art_and_text(page: Page):
    """文字 log 的結果裡有 Human Token；假資料有兩種 Human，只有一種是這一局的牌產生的。"""
    fake_card_images(page)
    asked = []
    page.route("**/api/token-image**", lambda r: (asked.append(r.request.url),
                                                  r.fulfill(status=200, content_type="image/png", body=PNG)))
    turn_on_images(page, table_art=True)
    page.locator(f'#rg-list .rc[data-run="{LOG_RUN}"]').click()
    page.locator("#log li", has_text="Human Token").first.click()
    token = page.locator("#board .card", has=page.locator(".c-name", has_text="Human Token")).first
    expect(token).to_have_class(re.compile(r"\bhas-art\b"))
    expect(token).to_have_class(re.compile(r"\bc-w\b"))
    token.click()
    expect(page.locator("#detail")).to_contain_text("Token Creature — Human")
    expect(page.locator("#detail .detail-frames .loaded")).to_have_count(1)
    assert asked and all("id=right" in u for u in asked)


@feature("replay.images")
def test_card_images(page: Page):
    asked = fake_card_images(page)
    turn_on_images(page, table_art=True)
    open_game(page)
    page.keyboard.press("End")
    expect(page.locator("#board")).to_have_class(re.compile(r"\bart-mode\b"))
    mage = board_card(page, "me", "Soul-Scar Mage")
    expect(mage).to_have_class(re.compile(r"\bhas-art\b"))
    mage.click()
    expect(page.locator("#detail .detail-frames img")).to_have_count(1)
    expect(page.locator("#detail .detail-frames .loaded")).to_have_count(1)
    assert any("version=normal" in u for u in asked) and any("version=art_crop" in u for u in asked)


# 假的瀏覽器翻譯：要先下載模型（分 20 次回報進度），之後每一句過一下才翻好
FAKE_TRANSLATOR = """
self.Translator = {
  availability: async () => "downloadable",
  create({ monitor } = {}) {
    const m = new EventTarget();
    if (monitor) monitor(m);
    return new Promise((resolve) => {
      let i = 0;
      const timer = setInterval(() => {
        m.dispatchEvent(Object.assign(new Event("downloadprogress"), { loaded: ++i / 20 }));
        if (i < 20) return;
        clearInterval(timer);
        resolve({ translate: async (s) => { await new Promise((r) => setTimeout(r, 20)); return "譯" + s; } });
      }, 30);
    });
  },
};
"""


@feature("replay.images")
@pytest.mark.parametrize("missing", [False, True], ids=["found", "missing"])
def test_translating_does_not_reload_images(page: Page, errors, missing: bool):
    """下載翻譯模型、翻譯的時候會一直重畫詳細資料：卡圖（或「找不到卡圖」）要留在原地，不能重新載入而閃爍。"""
    page.add_init_script(FAKE_TRANSLATOR)
    asked = fake_card_images(page)
    if missing:
        errors.allow("api/card-image")
        page.route("**/api/card-image**", lambda route: (asked.append(route.request.url), route.fulfill(status=404)))
    page.reload()
    open_game(page)
    turn_on_images(page)
    go(page, 5)
    board_card(page, "me", "").first.click()
    frame = page.locator("#detail .detail-frames .card-frame")
    expect(frame).to_have_class(re.compile("failed" if missing else "loaded"))
    before = len(asked)
    page.evaluate("""() => {
      const settled = () => document.querySelector("#detail .card-frame")?.matches(".loaded, .failed");
      window.blinks = 0;
      new MutationObserver(() => { if (!settled()) window.blinks++; })
        .observe(document.querySelector("#detail"), { childList: true, subtree: true, attributes: true });
    }""")
    page.locator("#detail .tr-toggle").click()
    expect(page.locator("#detail .lang-tag.mt")).to_be_visible()
    expect(page.locator("#detail h3")).to_contain_text("譯")
    expect(page.locator("#detail")).not_to_contain_text("翻譯中…")
    assert page.evaluate("window.blinks") == 0
    assert len(asked) == before
    expect(frame.locator(".frame-name")).to_contain_text("譯")  # 沿用的框，牌名照樣換成中文
