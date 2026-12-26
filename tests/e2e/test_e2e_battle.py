"""對打：選牌組、交換、局數、駕駛、開始／進度／停止、接回進行中的對打。

不開 Forge：FakeForge 代替錄製器，把測試專案裡那批回放複製成這次的結果。
真的用 Forge 對打是清單上的手動項目（battle.forge）。
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from pathlib import Path

import pytest

from deckanvil.viewer.forgeai import ForgeAi

from conftest import (LOG_RUN, REPLAY_RUN, Held, PageErrors, Site, add_forge_styles, block_storage, open_page, open_tab, saved,
                      set_saved, wait_js)
from deckanvil import forgeupdate
from deckanvil.forgeupdate import Extracted, Release
from deckanvil.home import saved_forge_dir
from deckanvil.viewer import forgesetup
from deckanvil.viewer import prefs as viewer_prefs
from deckanvil.viewer import server as viewer_server
from deckanvil.viewer.recorder import RecordedGame, RecordRun
from featuremark import feature
from playwright.sync_api import Browser, Page, expect


class FakeForge:
    """代替 recorder.record_games。gate：設了才開始打第一局（測接回）；delay：每局之間等幾秒（測停止）。"""

    def __init__(self, site: Site, delay: float = 0.0):
        self.site = site
        self.delay = delay
        self.gate: threading.Event | None = None
        self.calls: list[dict] = []
        self.extra: list[dict] = []  # 其他參數（parallel、agents、agent_factory…）

    def __call__(self, env, mine: Path, opponent: Path, *, games: int, out_dir: Path, seed=None,
                 on_game=None, on_output=None, cancel: threading.Event | None = None, **kw):
        self.calls.append({"mine": mine.name, "opponent": opponent.name, "games": games, "seed": seed})
        self.extra.append(kw)
        on_output("Forge 啟動")
        if self.gate is not None:
            self.gate.wait(15)
        src = self.site.root / "results" / REPLAY_RUN
        (out_dir / "games").mkdir(parents=True)
        shutil.copytree(src / "decks", out_dir / "decks")
        played = []
        for i in range(games):
            if cancel is not None and cancel.is_set():
                break
            name = f"game-{i:03d}.json.gz"
            shutil.copy(src / "games" / f"game-{i % 3:03d}.json.gz", out_dir / "games" / name)
            g = RecordedGame(index=i, file=name, winner=i % 3 == 1 and 1 or 0, turns=3, ms=1200, steps=16)
            played.append(g)
            on_game(g)
            time.sleep(self.delay)
        (out_dir / "run.json").write_text(json.dumps({
            "deck": "Test Red", "opponent": "Test Blue", "seed": seed, "finished": not (cancel and cancel.is_set()),
            "games": [{"index": g.index, "file": g.file, "winner": g.winner, "turns": g.turns, "ms": g.ms,
                       "steps": g.steps} for g in played]}), encoding="utf-8")
        return RecordRun(out_dir=out_dir, deck="Test Red", opponent="Test Blue", games=played, seed=seed)


@pytest.fixture
def forge(site: Site, monkeypatch) -> FakeForge:
    fake = FakeForge(site)
    monkeypatch.setattr(viewer_server.recorder, "record_games", fake)
    return fake


def open_battle(page: Page) -> None:
    open_tab(page, "battle")
    expect(page.locator("#bt-mine-deck .bt-name")).to_be_visible()
    expect(page.locator("#battle-opp-pilot")).to_have_value(re.compile("."))  # 駕駛、難度、風格的選單也讀回來了


def chosen(page: Page) -> tuple[str, str]:
    return page.input_value("#battle-mine"), page.input_value("#battle-opp")


@feature("battle.decks")
def test_default_decks_and_remembered_choice(page: Page):
    open_battle(page)
    mine, opp = chosen(page)
    assert {mine, opp} == {"decks/blue.txt", "decks/red.txt"}  # 張數不合法的 tiny 不會被預設挑中
    expect(page.locator("#bt-mine-deck")).to_contain_text("主牌 60")
    expect(page.locator("#bt-mine-deck .rc-art")).to_have_count(1)  # 代表牌
    page.click("#bt-swap")
    page.reload()
    open_battle(page)
    assert chosen(page) == (opp, mine)


@feature("battle.picker", "tournament.pool")
@pytest.mark.parametrize("tab, button", [("battle", "#bt-mine-deck"), ("tournament", "#tn-add")])
def test_picker_waits_for_the_deck_list(page: Page, site: Site, tab: str, button: str):
    """剛切到這一頁、牌組清單還沒讀回來就按：等清單回來再開選牌視窗，不能當成沒有牌組而跳到牌組頁。"""
    held = []
    page.route("**/api/decks", lambda route: held.append(route), times=1)
    open_tab(page, tab)
    page.click(button)
    while not held:
        page.wait_for_timeout(20)
    page.wait_for_timeout(100)
    expect(page.locator(f"#tab-{tab}")).to_have_class(re.compile(r"\bactive\b"))
    dialog = page.locator("#deck-picker")
    expect(dialog).to_be_hidden()
    page.click(button)  # 等不及又按一次也只開一個
    held.pop().continue_()
    expect(dialog).to_be_visible()
    expect(dialog.locator(".dk", has_text="red.txt")).to_be_visible()


@feature("battle.picker", "tournament.pool")
def test_picker_does_not_pop_up_after_leaving_the_page(page: Page, site: Site):
    """按了之後、清單回來之前就切到別頁：不要在別頁跳出選牌視窗。"""
    held = []
    page.route("**/api/decks", lambda route: held.append(route), times=1)
    open_tab(page, "tournament")
    page.click("#tn-add")
    open_tab(page, "settings")
    while not held:
        page.wait_for_timeout(20)
    with page.expect_response("**/api/decks"):
        held.pop().continue_()
    page.wait_for_timeout(200)
    expect(page.locator("#deck-picker")).to_be_hidden()
    expect(page.locator("#tab-settings")).to_have_class(re.compile(r"\bactive\b"))


@feature("battle.picker")
def test_deck_picker(page: Page, site: Site):
    page.request.put(site.url + "api/deck-groups",
                     data={"groups": [{"id": "red", "name": "紅色", "decks": ["decks/red.txt"]}]})
    open_battle(page)
    page.click("#bt-mine-deck")
    dialog = page.locator("#deck-picker")
    expect(dialog).to_be_visible()
    expect(dialog.locator(".dp-group h3")).to_have_text([re.compile("^紅色"), re.compile("^未分組")])
    tiny = dialog.locator(".dk", has_text="Tiny")
    expect(tiny).to_have_class(re.compile(r"\bblocked\b"))
    expect(tiny).to_contain_text("不能用來對打")
    expect(dialog.locator(".dk.active")).to_contain_text("目前選的")

    page.fill("#dp-search", "blue")
    expect(dialog.locator(".dk")).to_have_count(1)
    page.fill("#dp-search", "沒有這副")
    expect(dialog).to_contain_text("沒有符合「沒有這副」的牌組")
    page.fill("#dp-search", "")
    tiny.click()  # 不能選的點了沒反應
    expect(dialog).to_be_visible()
    target = "decks/red.txt" if page.input_value("#battle-mine") != "decks/red.txt" else "decks/blue.txt"
    dialog.locator(".dk", has_text=target.removeprefix("decks/")).click()
    expect(dialog).to_be_hidden()
    assert page.input_value("#battle-mine") == target

    page.click("#bt-opp-deck")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.click("#bt-opp-deck")
    page.click("#dp-to-decks")
    expect(page.locator("#tab-decks")).to_have_class(re.compile(r"\bactive\b"))
    expect(page.locator("#deck-detail")).to_have_attribute("data-mode", "new")


@feature("battle.swap")
def test_swap_decks_and_pilots(page: Page):
    open_battle(page)
    mine, opp = chosen(page)
    page.select_option("#battle-opp-pilot", label="LLM：Claude Sonnet 5.5（claude-sonnet-5-5）")
    page.click("#bt-swap")
    assert chosen(page) == (opp, mine)
    expect(page.locator("#battle-mine-pilot")).to_have_value("claude-sonnet")
    expect(page.locator("#battle-opp-pilot")).to_have_value("forge")
    assert saved(page, "mine", "minePilot") == \
        [opp, "claude-sonnet"]


@feature("battle.games")
def test_game_count_chips_and_estimate(page: Page):
    open_battle(page)
    chip = page.locator('.bt-chips button[data-games="10"]')
    chip.click()
    expect(page.locator("#battle-games")).to_have_value("10")
    expect(chip).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#bt-estimate")).to_have_text("10 局，Forge AI 每局約 1～3 秒")
    expect(page.locator('.bt-chips button[data-games="100"]')).to_be_hidden()  # 沒開大量對局
    page.fill("#battle-games", "40")
    expect(page.locator("#bt-estimate")).to_contain_text("40 局，預估")
    expect(chip).to_have_attribute("aria-pressed", "false")


@feature("battle.bulk", "settings.bulk")
def test_bulk_mode_raises_the_limit(page: Page):
    open_tab(page, "settings")
    page.click('#tab-settings .subtabs button[data-sub="battle"]')
    expect(page.locator("#opt-parallel")).to_be_disabled()
    page.check("#opt-bulk")
    expect(page.locator("#opt-parallel")).to_be_enabled()
    page.select_option("#opt-parallel", "4")
    open_battle(page)
    expect(page.locator('.bt-chips button[data-games="1000"]')).to_be_visible()
    expect(page.locator("#battle-games")).to_have_attribute("max", "1000")
    page.click('.bt-chips button[data-games="500"]')
    expect(page.locator("#bt-estimate")).to_contain_text("同時跑 4 個 Forge")
    page.reload()  # 設定會記住
    open_tab(page, "settings")
    page.click('#tab-settings .subtabs button[data-sub="battle"]')
    expect(page.locator("#opt-bulk")).to_be_checked()
    expect(page.locator("#opt-parallel")).to_have_value("4")


@feature("battle.bulk", "settings.bulk", "settings.saved")
def test_settings_are_kept_when_the_browser_blocks_storage(page: Page, site: Site, browser: Browser, errors: PageErrors):
    """瀏覽器擋住網站資料：不用另外設定，改的照樣記住；換一個瀏覽器打開也一樣。"""
    block_storage(page)
    open_tab(page, "settings")
    page.click('#tab-settings .subtabs button[data-sub="battle"]')
    page.locator("#opt-bulk").click()
    page.select_option("#opt-parallel", "4")
    page.reload()
    with open_page(browser, site, errors) as other:
        for pg in (page, other):
            open_tab(pg, "settings")
            pg.click('#tab-settings .subtabs button[data-sub="battle"]')
            expect(pg.locator("#opt-bulk")).to_be_checked()
            expect(pg.locator("#opt-parallel")).to_have_value("4")
            expect(pg.locator("#store-warn")).to_be_hidden()


@feature("settings.saved")
def test_a_change_right_before_reloading_is_kept(page: Page):
    for i in range(15):
        page.evaluate("i => { store('deckanvil.parallel', `x${i}`); }", i)
        page.evaluate("i => { store('deckanvil.parallel', String(i)); }", i)  # 前一次還在送
        page.reload()
        assert saved(page, "parallel") == [str(i)]


@feature("settings.unsaved")
def test_settings_still_work_when_the_folder_cannot_be_written(page: Page, site: Site, errors: PageErrors, monkeypatch):
    def full(path, data, encoding="utf-8"):
        raise OSError(28, "No space left on device")

    errors.allow("/api/viewer-settings")
    with monkeypatch.context() as m:
        m.setattr(viewer_prefs, "write_atomic", full)
        open_tab(page, "settings")
        page.click('#tab-settings .subtabs button[data-sub="battle"]')
        page.locator("#opt-bulk").click()
        expect(page.locator("#store-warn")).to_contain_text("存不進 DeckAnvil 的資料夾")
        expect(page.locator("#opt-bulk")).to_be_checked()
        open_battle(page)
        expect(page.locator("#battle-games")).to_have_attribute("max", "1000")
        open_tab(page, "settings")
    page.select_option("#opt-parallel", "4")  # 又能寫了：下次改設定時，之前沒存到的一起存
    expect(page.locator("#store-warn")).to_be_hidden()
    wait_js(page, "Prefs.saved()")
    data = json.loads((site.root / "data" / "viewer-settings.json").read_text(encoding="utf-8"))
    assert (data["deckanvil.bulk"], data["deckanvil.parallel"]) == ("1", "4")


@feature("battle.pilots")
def test_pilot_choice_limits_games(page: Page, site: Site):
    open_battle(page)
    expect(page.locator("#battle-pilot-note")).to_be_hidden()  # 有駕駛可以選，不用提示
    page.select_option("#battle-mine-pilot", "claude-sonnet")
    expect(page.locator("#battle-games")).to_have_value("1")  # 沒動過的局數改成 1
    expect(page.locator("#battle-games")).to_have_attribute("max", "10")
    expect(page.locator('.bt-chips button[data-games="20"]')).to_be_disabled()
    note = page.locator("#battle-pilot-note")
    expect(note).to_contain_text("一局大約 10～20 分鐘")
    expect(note).to_contain_text("Claude API 按用量計費")
    expect(page.locator("#bt-estimate")).to_contain_text("預估 10～20 分鐘")

    (site.root / "data" / "pilot-settings.json").write_text('{"version": 1, "profiles": []}', encoding="utf-8")
    page.reload()
    open_battle(page)
    expect(note).to_contain_text("想讓 LLM 來打？")
    note.get_by_role("button", name="設定 → LLM 駕駛").click()
    expect(page.locator('#tab-settings .subtabs button[data-sub="pilot"]')).to_have_attribute("aria-selected", "true")


def ai_values(page: Page) -> dict[str, tuple[str, str, str]]:
    """雙方的（駕駛, 難度, 風格）。"""
    return {side: tuple(page.input_value(f"#battle-{side}-{what}") for what in ("pilot", "level", "style"))
            for side in ("mine", "opp")}


@feature("battle.forge_level", "battle.forge_style", "battle.swap")
def test_level_and_style_can_be_combined(page: Page, site: Site, forge: FakeForge):
    add_forge_styles(site.root, "Reckless", "Default", "Hardest", "Cautious", "Hard", "Experimental", "Zany")
    open_battle(page)
    for side in ("mine", "opp"):
        expect(page.locator(f"#battle-{side}-level option")).to_have_text(["快速", "普通", "困難", "最難"])
        expect(page.locator(f"#battle-{side}-style option")).to_have_text(["預設", "謹慎", "莽撞", "實驗", "Zany"])
        assert ai_values(page)[side] == ("forge", "Fast", "Default")  # 沒選的話跟以前一樣
    note, estimate = page.locator("#battle-pilot-note"), page.locator("#bt-estimate")
    expect(note).to_be_hidden()
    page.click('.bt-chips button[data-games="10"]')
    page.get_by_label("對手難度").select_option(label="最難")
    expect(note).to_contain_text("先把幾種打法各試打幾次")
    expect(note).to_contain_text("每局多花約 5～20 秒")
    expect(note).to_contain_text("同一個種子重跑不一定一樣")
    expect(estimate).to_have_text("10 局，預估 1～5 分鐘")
    page.get_by_label("我方難度").select_option(label="最難")
    expect(note).to_contain_text("每局多花約 10～40 秒")
    expect(estimate).to_have_text("10 局，預估 2～8 分鐘")  # 雙方都試算，多一倍
    page.get_by_label("我方難度").select_option(label="快速")
    page.get_by_label("我方風格").select_option(label="莽撞")  # 只選風格：不試算，時間跟以前一樣
    expect(estimate).to_have_text("10 局，預估 1～5 分鐘")

    page.click("#bt-swap")
    assert ai_values(page) == {"mine": ("forge", "Hardest", "Default"), "opp": ("forge", "Fast", "Reckless")}
    page.select_option("#battle-mine-style", "Cautious")
    page.click("#battle-start")
    expect(page.locator("#battle-msg")).to_contain_text("完成：")
    expect(page.locator("#battle-msg")).to_contain_text("同一個種子重跑不一定一樣")
    kw = forge.extra[-1]
    assert kw["forge_ai"] == {0: ForgeAi("Hardest", "Cautious"), 1: ForgeAi("Fast", "Reckless")}
    assert kw["pilots"] == {0: "Forge AI・最難・謹慎", 1: "Forge AI・快速・莽撞"}
    assert kw["agents"] is None and kw["timeout"] > 120  # 不是 LLM；試算的長局不能被當成逾時
    page.reload()  # 會記住
    open_battle(page)
    assert ai_values(page) == {"mine": ("forge", "Hardest", "Cautious"), "opp": ("forge", "Fast", "Reckless")}

    page.select_option("#battle-mine-level", "Fast")
    page.click("#battle-start")
    expect(page.locator("#battle-msg")).to_contain_text("填同一個種子可重跑出相同結果")  # 只有風格時照樣可以重現
    assert forge.extra[-1]["timeout"] == 120
    for side in ("mine", "opp"):
        page.select_option(f"#battle-{side}-style", "Default")
    page.click("#battle-start")
    wait_js(page, "() => document.querySelector('#battle-start').disabled === false")
    assert forge.extra[-1]["forge_ai"] is None  # 快速、預設就是原本的 Forge AI


@feature("battle.forge_level", "battle.forge_style")
def test_choices_from_the_old_single_menu_are_converted(page: Page, site: Site):
    """以前難度和風格是同一個選單（「forge:設定檔」），選過的換成對應的組合。"""
    add_forge_styles(site.root, "Default", "Reckless", "Hard", "Hardest")
    for old, expected in (("Hardest", ("forge", "Hardest", "Default")), ("Hard", ("forge", "Hard", "Default")),
                          ("Reckless", ("forge", "Hardest", "Reckless"))):  # 以前一律用最強的試算量
        set_saved(page, oppLevel=None, oppStyle=None, oppPilot=f"forge:{old}")
        page.reload()
        open_battle(page)
        assert ai_values(page) == {"mine": ("forge", "Fast", "Default"), "opp": expected}


REMEMBERED = {"mine": "decks/blue.txt", "minePilot": "forge", "mineLevel": "Hard", "mineStyle": "Reckless",
              "opp": "decks/red.txt", "oppPilot": "forge", "oppLevel": "Hardest", "oppStyle": "Cautious"}


def remembered(page: Page) -> dict[str, str]:
    return dict(zip(REMEMBERED, saved(page, *REMEMBERED), strict=True))


def open_battle_late(page: Page, site: Site, late: str) -> Held:
    """上次選的都不是預設值；打開對打頁，扣住選單（forge-ai）或牌組清單（decks）的回應。"""
    add_forge_styles(site.root, "Default", "Reckless", "Cautious")
    set_saved(page, **REMEMBERED)
    held = Held(page, f"**/api/{late}")
    open_tab(page, "battle")
    held.wait()
    return held


@feature("battle.start", "battle.decks", "battle.forge_level", "battle.forge_style")
@pytest.mark.parametrize("late", ["forge-ai", "decks"])
def test_start_waits_for_the_remembered_choices(page: Page, site: Site, forge: FakeForge, late: str):
    """選單或牌組還沒讀回來就按「開始對打」：等讀回來，用上次選的開打，不能照預設開打、還把記住的蓋掉。"""
    held = open_battle_late(page, site, late)
    page.click("#battle-start")
    page.wait_for_timeout(200)
    assert not forge.calls
    held.release()
    expect(page.locator("#battle-msg")).to_contain_text("完成：")
    assert [(c["mine"], c["opponent"]) for c in forge.calls] == [("blue.txt", "red.txt")]
    assert forge.extra[-1]["forge_ai"] == {0: ForgeAi("Hard", "Reckless"), 1: ForgeAi("Hardest", "Cautious")}
    assert remembered(page) == REMEMBERED


@feature("battle.swap")
@pytest.mark.parametrize("late", ["forge-ai", "decks"])
def test_swap_waits_for_the_remembered_choices(page: Page, site: Site, late: str):
    """選單或牌組還沒讀回來就按「交換」：等讀回來再對調，不能把記住的蓋成預設值。"""
    held = open_battle_late(page, site, late)
    page.click("#bt-swap")
    held.release()
    expect(page.locator("#battle-mine")).to_have_value("decks/red.txt")
    assert ai_values(page) == {"mine": ("forge", "Hardest", "Cautious"), "opp": ("forge", "Hard", "Reckless")}
    swapped = {k.replace("mine", "?").replace("opp", "mine").replace("?", "opp"): v for k, v in REMEMBERED.items()}
    assert remembered(page) == swapped


@feature("battle.start")
def test_a_battle_being_started_is_followed_once(page: Page, forge: FakeForge):
    """「開始對打」已經送到、回應還沒回來時切走再切回：接回進行中的對打時不要跟開始的那次各跟一遍。"""
    forge.gate = threading.Event()
    open_battle(page)
    page.evaluate("() => { window.follows = 0; const f = followBattle; followBattle = (j) => { follows++; return f(j); }; }")
    held = Held(page, "**/api/battles", method="POST")
    page.click("#battle-start")
    held.wait()
    open_tab(page, "replay")
    with page.expect_response("**/api/jobs"):
        open_tab(page, "battle")
    page.wait_for_timeout(200)
    held.release()
    expect(page.locator("#battle-msg")).to_contain_text("0 / ")
    forge.gate.set()
    expect(page.locator("#battle-msg")).to_contain_text("完成：")
    assert page.evaluate("follows") == 1


@feature("battle.forge_level", "battle.forge_style")
def test_llm_can_face_a_forge_level(page: Page, site: Site, forge: FakeForge, fake_pilots, errors):
    add_forge_styles(site.root, "Default", "Reckless")
    open_battle(page)
    page.select_option("#battle-mine-level", "Hard")
    page.select_option("#battle-mine-pilot", "claude-sonnet")
    expect(page.locator("#battle-mine-ai")).to_be_hidden()  # LLM 沒有難度和風格
    page.select_option("#battle-opp-level", "Hardest")
    page.select_option("#battle-opp-style", "Reckless")
    expect(page.locator("#battle-pilot-note")).to_contain_text("一局大約 10～20 分鐘")  # 只有一方是 LLM
    expect(page.locator("#battle-pilot-note")).to_contain_text("先把幾種打法各試打幾次")
    page.click("#battle-start")
    expect(page.locator("#battle-msg")).to_contain_text("完成：")
    kw = forge.extra[-1]
    assert kw["forge_ai"] == {1: ForgeAi("Hardest", "Reckless")} and set(kw["agents"]) == {0} and kw["timeout"] == 7200
    page.select_option("#battle-mine-pilot", "forge")
    expect(page.locator("#battle-mine-ai")).to_be_visible()
    expect(page.locator("#battle-mine-level")).to_have_value("Hard")  # 換回 Forge AI：原本選的還在

    # 選了之後 Forge 換成沒有這個風格的版本：伺服器拒絕並說明，重新整理後回到預設
    (site.root / "no-forge" / "res" / "ai" / "Reckless.ai").unlink()
    errors.allow("HTTP 400 POST")
    page.click("#battle-start")
    expect(page.locator("#battle-msg")).to_contain_text("Forge 沒有「Reckless」這個風格，請重新選")
    page.reload()
    open_battle(page)
    expect(page.locator("#battle-opp-style")).to_have_value("Default")
    expect(page.locator("#battle-opp-level")).to_have_value("Hardest")


@feature("battle.forge_level")
def test_results_say_which_forge_level_played(page: Page, site: Site):
    path = site.root / "results" / REPLAY_RUN / "run.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**meta, "pilots": {"0": "Forge AI", "1": "Forge AI・最難"}}), encoding="utf-8")
    open_tab(page, "replay")
    tag = page.locator(".rc-tags", has_text="完整回放").locator(".rc-tag", has_text="最難")
    expect(tag).to_have_text("Forge AI 對 Forge AI・最難")
    expect(tag).not_to_have_class(re.compile(r"\bllm\b"))


@feature("battle.start")
def test_start_follow_and_open_results(page: Page, forge: FakeForge, errors):
    open_battle(page)
    mine, opp = chosen(page)
    page.click('.bt-chips button[data-games="3"]')
    page.click("#bt-adv-toggle")
    page.fill("#battle-seed", "42")
    with page.expect_request(lambda r: r.url.endswith("/api/battles")) as req:
        page.click("#battle-start")
    body = req.value.post_data_json
    assert (body["mine"], body["opponent"], body["games"], body["seed"]) == (mine, opp, 3, 42)
    msg = page.locator("#battle-msg")
    expect(msg).to_contain_text("完成：")
    expect(msg).to_contain_text("亂數種子 42")
    expect(page.locator("#battle-output")).to_contain_text("第 3 局")
    assert forge.calls == [{"mine": Path(mine).name, "opponent": Path(opp).name, "games": 3, "seed": 42}]

    expect(page.locator("#battle-analysis")).to_be_visible()  # 打完自動分析好了
    page.click("#battle-view")
    expect(page.locator("#tab-replay")).to_have_class(re.compile(r"\bactive\b"))
    expect(page.locator("#game-list li.game")).to_have_count(3)
    expect(page.locator("#board .pbar").first).to_be_visible()
    open_tab(page, "battle")
    page.click("#battle-analysis")
    expect(page.locator("#tab-replay")).to_have_class(re.compile(r"\bview-analysis\b"))
    expect(page.locator("#ana-body .ana-section h2").first).to_have_text("總覽")

    # 伺服器拒絕：顯示原因
    # 回到對打頁會重新載入駕駛清單，載完會把局數夾回上限（60 → 50）。
    # 先在舊選項上做記號，等清單換掉再填，否則 60 可能在送出前被改掉。
    page.eval_on_selector("#battle-mine-pilot option", "o => o.dataset.stale = '1'")
    open_tab(page, "battle")
    expect(page.locator("#battle-mine-pilot option[data-stale]")).to_have_count(0)
    errors.allow("HTTP 400 POST")
    page.fill("#battle-games", "60")
    page.click("#battle-start")
    expect(msg).to_contain_text("失敗：")
    expect(msg).to_contain_text("一次最多 50 局")


@feature("battle.start")
@pytest.mark.parametrize("late", ["清單", "每一局"])
def test_opening_results_does_not_pull_me_out_of_another_run(page: Page, forge: FakeForge, late: str):
    """按「觀看回放」後結果清單（或那批的每一局）還在讀，就先點了別的結果：留在點的那個，不能被拉到剛打完的那批。"""
    open_battle(page)
    page.click('.bt-chips button[data-games="1"]')
    page.click("#battle-start")
    expect(page.locator("#battle-msg")).to_contain_text("完成：")
    held = Held(page, "**/api/runs" if late == "清單" else "**/api/runs/*")
    page.click("#battle-view")
    held.wait()
    if late == "每一局":  # 已經進到剛打完的結果了：先回列表，回列表時重讀的清單也還沒到
        again = Held(page, "**/api/runs")
        page.click("#back-to-runs")
        again.wait()
    page.locator(f'#rg-list .rc[data-run="{LOG_RUN}"]').click()
    expect(page.locator("#board .pbar").first).to_be_visible()
    held.release()
    if late == "每一局":
        again.release()
    expect(page.locator("#run-head .rh-id")).to_have_text(LOG_RUN)
    expect(page.locator("#game-list li.game.active")).to_have_count(1)  # 盤面也還是這批的局


@feature("battle.start")
def test_stop_keeps_finished_games(page: Page, forge: FakeForge):
    forge.delay = 0.6
    open_battle(page)
    page.click('.bt-chips button[data-games="20"]')
    page.click("#battle-start")
    expect(page.locator("#battle-cancel")).to_be_visible()
    expect(page.locator("#battle-msg")).to_contain_text("我方")  # 打完第一局才有勝負
    page.click("#battle-cancel")
    expect(page.locator("#battle-msg")).to_contain_text("已停止，保留")
    expect(page.locator("#battle-cancel")).to_be_hidden()
    expect(page.locator("#battle-start")).to_be_enabled()


@feature("battle.resume")
def test_reload_resumes_following_the_battle(page: Page, forge: FakeForge):
    forge.gate = threading.Event()
    open_battle(page)
    page.click('.bt-chips button[data-games="1"]')
    page.click("#battle-start")
    expect(page.locator("#battle-msg")).to_contain_text("Forge 啟動中")
    page.reload()
    open_battle(page)
    expect(page.locator("#battle-msg")).to_contain_text(re.compile("接回進行中的對打|Forge 啟動中"))
    expect(page.locator("#battle-start")).to_be_disabled()
    forge.gate.set()
    expect(page.locator("#battle-msg")).to_contain_text("完成：")
    expect(page.locator("#battle-view")).to_be_visible()


@feature("battle.pilots")
def test_llm_estimate_follows_stop_level(page: Page, site: Site):
    """停點越多，一局要問的決策越多、打越久：預估時間乘上倍數，超過兩小時改寫小時。"""
    profiles = [{"id": "full", "name": "完整停點", "backend": "claude", "model": "claude-sonnet-5-5", "stops": "full"},
                {"id": "std", "name": "加強停點", "backend": "claude", "model": "claude-sonnet-5-5", "stops": "standard"}]
    (site.root / "data" / "pilot-settings.json").write_text(json.dumps(
        {"version": 1, "profiles": profiles, "servers": {"claude": {"backend": "claude", "parallel": 2}}}), encoding="utf-8")
    open_battle(page)
    page.select_option("#battle-mine-pilot", "std")
    note = page.locator("#battle-pilot-note")
    expect(note).to_contain_text("一局大約 15～30 分鐘")
    expect(note).to_contain_text("停點有「加強」，決策次數約為精簡的 1.5 倍")
    expect(page.locator("#bt-estimate")).to_have_text("1 局，預估 15～30 分鐘")
    page.select_option("#battle-mine-pilot", "full")
    expect(note).to_contain_text("一局大約 25～60 分鐘")
    expect(note).to_contain_text("停點有「完整」")
    page.click('.bt-chips button[data-games="20"]')
    expect(page.locator("#bt-estimate")).to_have_text("20 局，預估 4.2～10 小時（同時跑 2 局）")
    expect(note).not_to_contain_text("兩邊都是 LLM")


@feature("battle.pilots")
def test_llm_vs_llm_doubles_the_estimate(page: Page, site: Site):
    """兩邊都是 LLM：每局要問的決策多一倍、兩邊輪流問，時間加倍；停點不一樣時照多的那邊算。"""
    profiles = [{"id": "full", "name": "完整停點", "backend": "claude", "model": "claude-sonnet-5-5", "stops": "full"},
                {"id": "std", "name": "加強停點", "backend": "claude", "model": "claude-sonnet-5-5", "stops": "standard"}]
    (site.root / "data" / "pilot-settings.json").write_text(json.dumps(
        {"version": 1, "profiles": profiles, "servers": {"claude": {"backend": "claude", "parallel": 2}}}), encoding="utf-8")
    open_battle(page)
    page.select_option("#battle-mine-pilot", "std")
    page.select_option("#battle-opp-pilot", "std")
    note = page.locator("#battle-pilot-note")
    expect(note).to_contain_text("一局大約 30～60 分鐘")
    expect(note).to_contain_text("兩邊都是 LLM，每局要問的決策多一倍、兩邊輪流問，時間加倍（已經算進預估）")
    expect(page.locator("#bt-estimate")).to_have_text("1 局，預估 30～60 分鐘")
    page.select_option("#battle-opp-pilot", "full")
    expect(note).to_contain_text("一局大約 50～120 分鐘")
    page.click('.bt-chips button[data-games="20"]')
    expect(page.locator("#bt-estimate")).to_have_text("20 局，預估 8.3～20 小時（同時跑 2 局）")


def llm_settings(site: Site, claude_parallel: int) -> None:
    """預設的兩個駕駛，Claude 設定成同時跑 claude_parallel 局；駕駛換成不呼叫 API 的假駕駛。"""
    profiles = [{"id": "claude-sonnet", "name": "Claude Sonnet 5.5", "backend": "claude", "model": "claude-sonnet-5-5"}]
    (site.root / "data" / "pilot-settings.json").write_text(json.dumps(
        {"version": 1, "profiles": profiles, "servers": {"claude": {"backend": "claude", "parallel": claude_parallel}}}),
        encoding="utf-8")


@pytest.fixture
def fake_pilots(monkeypatch):
    from deckanvil.pilot.backends import Backend

    made = []

    def make(profile, keep_prompts=False, unload=True):
        b = Backend()
        made.append(b)
        return b

    monkeypatch.setattr(viewer_server.pilot_settings, "make_backend", make)
    return made


def slot_usage(page: Page, site: Site) -> dict:
    return {s["key"]: s["used"] for s in page.request.get(site.url + "api/pilot/servers").json()}


@feature("battle.llm_parallel", "battle.pilots")
def test_llm_battle_runs_games_in_parallel(page: Page, site: Site, forge: FakeForge, fake_pilots):
    llm_settings(site, 3)
    open_battle(page)
    page.select_option("#battle-mine-pilot", "claude-sonnet")
    games = page.locator("#battle-games")
    expect(games).to_have_attribute("max", "30")  # 同時 3 局 × 每個名額 10 局
    expect(page.locator('.bt-chips button[data-games="20"]')).to_be_enabled()
    expect(page.locator('.bt-chips button[data-games="100"]')).to_be_hidden()
    expect(page.locator("#battle-pilot-note")).to_contain_text("同時跑 3 局，一次最多 30 局")
    page.click('.bt-chips button[data-games="10"]')
    expect(page.locator("#bt-estimate")).to_have_text("10 局，預估 40～80 分鐘（同時跑 3 局）")
    page.click("#battle-start")
    expect(page.locator("#battle-msg")).to_contain_text("完成：")
    kw = forge.extra[-1]
    assert kw["parallel"] == 3 and kw["timeout"] == 7200 and set(kw["agents"]) == {0}
    assert set(kw["agent_factory"]()) == {0} and len(fake_pilots) == 2  # 每個 Forge 一組新的駕駛
    assert slot_usage(page, site) == {"claude": 0}  # 打完名額還回去


@feature("pilot.absent", "battle.start")
def test_progress_says_when_the_llm_is_not_playing(page: Page, site: Site, forge: FakeForge, fake_pilots, monkeypatch):
    from deckanvil.pilot.bridge import DecisionEvent

    llm_settings(site, 1)
    steps = [threading.Event() for _ in range(3)]
    why = "Gemini 今天的免費次數用完了"

    def say(on_decision, game, absent=None):
        on_decision(DecisionEvent(game, 0, "priority", 4, None, "交給 Forge AI" if absent else "讓過", "", 1.0, 0.0,
                                  absent, "delegated" if absent else "ok", absent))

    def record(*a, on_decision, **kw):
        say(on_decision, 0)
        for (game, absent), step in zip([(0, why), (1, None), (1, why)], steps):
            step.wait(15)
            say(on_decision, game, absent)
        time.sleep(0.1)
        return forge(*a, **kw)

    monkeypatch.setattr(viewer_server.recorder, "record_games", record)
    open_battle(page)
    page.select_option("#battle-mine-pilot", "claude-sonnet")
    page.click('.bt-chips button[data-games="3"]')
    page.click("#battle-start")
    notice = page.locator("#battle-absent")
    expect(page.locator("#battle-decision-list li")).to_have_count(1)
    expect(notice).to_be_hidden()
    steps[0].set()
    expect(notice).to_contain_text(f"我方 LLM 現在沒有在打，決定都由 Forge AI 代打。原因：{why}")
    steps[1].set()
    expect(notice).to_be_hidden()  # 又問得到了
    steps[2].set()
    expect(page.locator("#battle-msg")).to_contain_text("完成：")
    expect(notice).to_be_hidden()  # 改寫在完成訊息裡
    expect(page.locator("#battle-msg")).to_contain_text(f"⚠ 我方 LLM 有 2 局中途不能用，有些決定由 Forge AI 代打，那幾局不能算它的成績。原因：{why}")
    expect(page.locator("#battle-output")).to_contain_text(f"第 1 局第 4 回合起，我方 LLM 沒有在打，由 Forge AI 代打：{why}")


@feature("battle.llm_parallel")
def test_llm_slots_full_or_short(page: Page, site: Site, forge: FakeForge, fake_pilots, errors):
    llm_settings(site, 3)
    slots = site.app.state.llm_slots
    assert slots.acquire(["claude"], 2, "店家賽") == 2  # 像店家賽正在用 2 個
    forge.gate = threading.Event()

    # 只剩 1 個名額：照拿到的數量跑，並說明
    open_battle(page)
    page.select_option("#battle-mine-pilot", "claude-sonnet")
    page.fill("#battle-games", "5")
    page.click("#battle-start")
    msg = page.locator("#battle-msg")
    expect(msg).to_contain_text("LLM 名額只剩 1 個（店家賽用了 2 個），這次同時跑 1 局")
    assert forge.extra[-1]["parallel"] == 1
    assert slot_usage(page, site) == {"claude": 3}

    # 名額全滿：伺服器拒絕並說明誰在用
    errors.allow("HTTP 409 POST")
    body = {"mine": "decks/red.txt", "opponent": "decks/blue.txt", "games": 2, "mine_pilot": "claude-sonnet"}
    r = page.request.post(site.url + "api/battles", data=body)
    assert r.status == 409
    assert "Claude API 同時 3 局的名額都在用（店家賽用了 2 個、對打用了 1 個）" in r.json()["detail"]

    # 局數上限：同時 3 局 × 10
    errors.allow("HTTP 400 POST")
    r = page.request.post(site.url + "api/battles", data={**body, "games": 31})
    assert r.status == 400 and "一次最多 30 局" in r.json()["detail"]

    forge.gate.set()
    expect(msg).to_contain_text("完成：")
    assert slot_usage(page, site) == {"claude": 2}  # 對打的還回去了，店家賽的還在
    slots.release(["claude"], 2, "店家賽")
    assert slot_usage(page, site) == {"claude": 0}


# ---------------------------------------------------------------- 第一次安裝 Forge


class FakeInstall:
    """代替 forgeupdate.update：下載到一半停住，等測試放行；fail 設了就失敗。"""

    def __init__(self, monkeypatch):
        self.gate = threading.Event()
        self.fail: str | None = None
        self.calls = 0
        monkeypatch.setattr(forgesetup.forgeupdate, "update", self)

    def __call__(self, env, *, log, **kw):
        self.calls += 1
        log("下載 forge-installer-2.0.16.tar.bz2（290 MB）…")
        log("  40%")
        assert self.gate.wait(15)
        if self.fail:
            raise RuntimeError(self.fail)
        env.forge_dir.mkdir()
        (env.forge_dir / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"jar")
        forgeupdate.write_info(env.forge_dir, Release("release", "v2.0.16", "forge-installer-2.0.16.tar.bz2", "u", 0, ""),
                               Extracted(env.forge_dir, True, 170 * 2**20, 5950, 305 * 2**20))
        return True


def forge_panel(page: Page, tab: str = "battle"):
    return page.locator(f"#tab-{tab} [data-forge-setup]")


@feature("battle.forge_setup")
def test_install_forge_from_the_page(page: Page, site: Site, monkeypatch):
    install = FakeInstall(monkeypatch)
    open_tab(page, "battle")
    panel = forge_panel(page)
    expect(panel).to_contain_text("先安裝 Forge 才能對打")
    panel.get_by_role("button", name="安裝 Forge").click()
    expect(panel).to_contain_text("40%")
    page.reload()  # 安裝在背景繼續，重新整理後接著顯示
    open_tab(page, "tournament")
    expect(forge_panel(page, "tournament")).to_contain_text("40%")
    open_tab(page, "room")
    expect(forge_panel(page, "room")).to_contain_text("40%")
    open_tab(page, "tournament")
    install.gate.set()
    expect(forge_panel(page, "tournament")).to_contain_text("Forge 2.0.16 裝好了")
    expect(forge_panel(page, "tournament")).to_contain_text("佔 170 MB，略過了 305 MB")
    assert install.calls == 1
    forge_panel(page, "tournament").get_by_role("button", name="關閉").click()
    expect(forge_panel(page, "tournament")).to_be_hidden()
    open_tab(page, "battle")  # 另一頁的框也一起關掉，切換分頁不會又出現
    expect(page.locator("#battle-start")).to_be_visible()
    open_tab(page, "tournament")
    expect(forge_panel(page, "tournament")).to_be_hidden()
    page.reload()
    open_tab(page, "battle")
    expect(page.locator("#battle-start")).to_be_visible()
    expect(forge_panel(page)).to_be_hidden()


@feature("battle.forge_setup")
def test_install_forge_failure_can_be_retried(page: Page, monkeypatch):
    install = FakeInstall(monkeypatch)
    install.fail = "連不上 GitHub"
    install.gate.set()
    open_tab(page, "battle")
    panel = forge_panel(page)
    panel.get_by_role("button", name="安裝 Forge").click()
    expect(panel.locator(".fs-error")).to_contain_text("連不上 GitHub")
    install.fail = None
    panel.get_by_role("button", name="再試一次").click()
    expect(panel).to_contain_text("裝好了")


@feature("battle.forge_setup")
def test_install_forge_needs_a_jdk(page: Page, monkeypatch):
    install = FakeInstall(monkeypatch)
    java = {"ok": False, "version": None, "problem": "找不到 Java。Forge 需要 JDK 17 以上。"}
    monkeypatch.setattr(forgesetup, "java_status", lambda env: dict(java))
    open_tab(page, "battle")
    panel = forge_panel(page)
    expect(panel).to_contain_text("找不到 Java")
    expect(panel.get_by_role("link", name="Adoptium")).to_have_attribute("href", re.compile("^https://adoptium.net/"))
    expect(panel.get_by_role("button", name="安裝 Forge")).to_have_count(0)
    java.update(ok=True, problem=None)  # 使用者裝好 JDK 了
    panel.get_by_role("button", name="重新檢查").click()
    expect(panel.get_by_role("button", name="安裝 Forge")).to_be_visible()
    assert install.calls == 0


@feature("battle.welcome", "battle.forge_folder")
def test_first_visit_installs_forge_where_i_choose(page: Page, site: Site, monkeypatch):
    install = FakeInstall(monkeypatch)
    install.gate.set()
    set_saved(page, welcomeSeen=None)
    page.reload()
    welcome = page.locator("#welcome")
    expect(welcome).to_be_visible()
    box = welcome.get_by_label("安裝位置")
    expect(box).to_have_value(str(site.root / "no-forge"))
    target = site.root.parent / "my games" / "Forge"
    target.mkdir(parents=True)  # 先建好的空資料夾也可以
    box.fill(str(target))
    welcome.get_by_role("button", name="安裝 Forge").click()
    expect(welcome).to_contain_text("裝好了")
    expect(welcome.locator(".fs-path")).to_have_text(str(target))
    assert any(target.glob("forge-gui-desktop-*.jar"))
    assert saved_forge_dir(site.root) == target
    welcome.get_by_role("button", name="進入主畫面").click()
    expect(welcome).to_be_hidden()
    open_tab(page, "settings")
    page.click('#tab-settings .subtabs button[data-sub="battle"]')
    expect(page.locator("#forge-where")).to_contain_text(str(target))
    set_saved(page, welcomeSeen=None)
    with page.expect_response("**/api/status"):  # 已經有 Forge：直接進主畫面
        page.reload()
    expect(welcome).to_be_hidden()


@feature("battle.welcome")
def test_first_visit_can_skip_the_install(page: Page):
    set_saved(page, welcomeSeen=None)
    page.reload()
    welcome = page.locator("#welcome")
    welcome.get_by_role("button", name="先不安裝").click()
    expect(welcome).to_be_hidden()
    page.reload()
    wait_js(page, "typeof showWelcome === 'function'")
    expect(welcome).to_be_hidden()
    open_tab(page, "settings")
    page.click('#tab-settings .subtabs button[data-sub="battle"]')
    page.get_by_role("button", name="開啟安裝步驟").click()
    expect(welcome).to_be_visible()


@feature("battle.forge_folder")
def test_bad_folder_is_explained(page: Page, site: Site, monkeypatch, errors):
    errors.allow("HTTP 400")
    install = FakeInstall(monkeypatch)
    open_tab(page, "battle")
    panel = forge_panel(page)
    panel.get_by_label("安裝位置").fill(str(site.root))
    panel.get_by_role("button", name="安裝 Forge").click()
    expect(panel.get_by_role("alert")).to_contain_text("已經有東西了")
    expect(panel.get_by_label("安裝位置")).to_have_value(str(site.root))  # 打的字還在，可以接著改
    assert install.calls == 0
