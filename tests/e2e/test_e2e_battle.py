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

from conftest import REPLAY_RUN, Site, open_tab
from deckanvil.viewer import server as viewer_server
from deckanvil.viewer.recorder import RecordedGame, RecordRun
from featuremark import feature
from playwright.sync_api import Page, expect


class FakeForge:
    """代替 recorder.record_games。gate：設了才開始打第一局（測接回）；delay：每局之間等幾秒（測停止）。"""

    def __init__(self, site: Site, delay: float = 0.0):
        self.site = site
        self.delay = delay
        self.gate: threading.Event | None = None
        self.calls: list[dict] = []

    def __call__(self, env, mine: Path, opponent: Path, *, games: int, out_dir: Path, seed=None,
                 on_game=None, on_output=None, cancel: threading.Event | None = None, **_):
        self.calls.append({"mine": mine.name, "opponent": opponent.name, "games": games, "seed": seed})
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
    assert page.evaluate("[localStorage.getItem('deckanvil.mine'), localStorage.getItem('deckanvil.minePilot')]") == \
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
