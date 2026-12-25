"""牌組頁：牌組庫、分組、單副牌頁面（組成、代表牌、編輯、另存、刪除、新增）、抽牌模擬。"""

from __future__ import annotations

import json
import re
import time

from playwright.sync_api import Page, expect

from conftest import BLUE, RED, Held, Site, open_tab, wait_js
from fake_forge_jar import fake_forge_jar, install_fake_forge
from featuremark import feature


def card(page: Page, name: str):
    """牌組庫或選牌視窗裡的一張牌組卡片。"""
    return page.locator(f'.dk[aria-label^="{name}，"]')


def open_deck(page: Page, name: str) -> None:
    open_tab(page, "decks")
    card(page, name).click()
    expect(page.locator("#dd-title")).to_have_text(name)
    expect(page.locator("#dv-body .dv-top")).to_be_visible()


def groups_on_disk(site: Site) -> list[dict]:
    path = site.root / "data" / "deck-groups.json"
    return json.loads(path.read_text(encoding="utf-8"))["groups"] if path.exists() else []


def disk_groups_become(site: Site, check, timeout: float = 5) -> list[dict]:
    """畫面先更新、存檔在背景送：等檔案變成預期的樣子（check 回傳 True），逾時就讓 assert 報出最後的內容。"""
    deadline = time.monotonic() + timeout
    while True:
        try:
            groups = groups_on_disk(site)
        except PermissionError:  # Windows：伺服器剛好在把新檔換上去（write_atomic），等一下再讀
            if time.monotonic() > deadline:
                raise
        else:
            if check(groups) or time.monotonic() > deadline:
                return groups
        time.sleep(0.05)


def group_names_on_disk(site: Site, expected: list[str]) -> list[str]:
    return [g["name"] for g in disk_groups_become(site, lambda gs: [g["name"] for g in gs] == expected)]


def first_group_decks_on_disk(site: Site, expected: list[str]) -> list[str]:
    groups = disk_groups_become(site, lambda gs: bool(gs) and gs[0]["decks"] == expected)
    return groups[0]["decks"] if groups else []


# ---------------------------------------------------------------- 牌組庫


@feature("decks.library")
def test_library_lists_all_decks(page: Page):
    open_tab(page, "decks")
    expect(page.locator("#deck-count")).to_have_text("共 3 副")
    for name in ("Test Red", "Test Blue", "Tiny"):
        expect(card(page, name)).to_be_visible()
    expect(card(page, "Test Red")).to_contain_text("主牌 60・備牌 2")
    expect(card(page, "Tiny")).to_contain_text("不能用來對打")
    expect(page.locator(".dg-name")).to_have_text(["全部牌組"])  # 還沒有分組


@feature("decks.empty")
def test_empty_library_offers_new_deck(page: Page, site: Site):
    for f in (site.root / "decks").iterdir():
        f.unlink()
    open_tab(page, "decks")
    lib = page.locator("#deck-groups")
    expect(lib).to_contain_text("decks/ 裡還沒有牌組。")
    lib.get_by_role("button", name="＋ 新增牌組").click()
    expect(page.locator("#deck-detail")).to_have_attribute("data-mode", "new")


@feature("decks.search")
def test_search_filters_decks(page: Page):
    open_tab(page, "decks")
    page.fill("#deck-search", "blue")
    expect(page.locator("#deck-groups .dk")).to_have_count(1)
    expect(page.locator("#deck-count")).to_have_text("共 3 副，符合 1 副")
    page.fill("#deck-search", "red.txt")  # 檔名也搜得到
    expect(page.locator("#deck-groups .dk")).to_have_count(1)
    page.fill("#deck-search", "沒有這副")
    expect(page.locator("#deck-groups")).to_contain_text("沒有符合「沒有這副」的牌組")


# ---------------------------------------------------------------- 單副牌頁面


@feature("decks.open", "decks.check")
def test_open_deck_shows_composition(page: Page):
    open_deck(page, "Test Red")
    expect(page.locator("#dd-path")).to_have_text("red.txt")
    expect(page.locator("#dv-issues")).to_contain_text("Test Red：主牌 60 張、備牌 2 張")
    expect(page.locator(".dv-group h3").first).to_contain_text("生物")
    expect(page.locator(".dv-sideboard")).to_contain_text("備牌")
    expect(page.locator("#deck-editor, .deck-editor")).to_be_hidden()  # 沒按「編輯」不能改牌表
    page.click("#dd-back")
    expect(page.locator("#deck-library")).to_be_visible()


@feature("decks.open")
def test_deck_always_opens_on_composition(page: Page):
    """用過抽牌模擬之後，再打開牌組也要回到「組成」（之前會一直停在模擬，代表牌看起來像不見了）。"""
    open_deck(page, "Test Red")
    page.click('#dd-tabs button[data-dd="goldfish"]')
    expect(page.locator("#deck-goldfish")).to_be_visible()
    expect(page.locator("#deck-view")).to_be_hidden()
    page.click("#dd-back")
    open_deck(page, "Test Blue")
    expect(page.locator("#deck-view")).to_be_visible()
    expect(page.locator(".dv-pick").first).to_be_attached()
    page.reload()
    open_deck(page, "Test Red")
    expect(page.locator("#deck-view")).to_be_visible()


@feature("decks.open")
def test_only_the_last_opened_deck_is_shown(page: Page):
    """點了一副、還在讀的時候又點另一副或按新增：前一副的回應晚到，不能把畫面換掉。"""
    open_tab(page, "decks")
    held = Held(page, "**/api/decks/decks/red.txt")
    card(page, "Test Red").click()
    open_deck(page, "Test Blue")
    held.release()
    expect(page.locator("#dd-title")).to_have_text("Test Blue")
    expect(page.locator("#dv-body")).to_contain_text("Counterspell")

    page.click("#dd-back")
    held = Held(page, "**/api/decks/decks/red.txt")
    card(page, "Test Red").click()
    page.click("#deck-new")
    page.fill("#deck-text", "Deck\n60 Island\n")
    held.release()
    expect(page.locator("#dd-title")).to_have_text("新增牌組")
    expect(page.locator("#deck-text")).to_have_value("Deck\n60 Island\n")


@feature("decks.new", "decks.check")
def test_late_card_data_does_not_fill_the_new_deck_page(page: Page):
    """打開一副牌、組成還沒畫好就去新增牌組：晚到的卡牌資料不能把那副牌的組成畫在新增的頁面上。"""
    open_tab(page, "decks")
    expect(card(page, "Test Blue")).to_be_visible()  # 封面的卡牌資料已經讀好，接下來扣住的是組成要用的
    held = Held(page, "**/api/cards", method="POST")
    card(page, "Test Blue").click()
    held.wait()
    expect(page.locator("#dv-issues")).to_contain_text("Test Blue：主牌 60 張")
    page.click("#dd-back")
    page.click("#deck-new")
    held.release()
    expect(page.locator("#dv-body")).to_contain_text("貼上牌表後按「檢查」")


@feature("decks.cover")
def test_set_and_reset_cover(page: Page, site: Site):
    open_deck(page, "Test Red")
    expect(page.locator(".dv-cover-name")).to_contain_text("Soul-Scar Mage")  # 自動挑：張數多的生物
    tile = page.locator(".dv-card", has_text="Lightning Strike").first
    tile.hover()
    tile.locator(".dv-pick").click()
    expect(page.locator(".dv-cover-name")).to_contain_text("Lightning Strike")
    expect(page.locator(".dv-card.is-cover")).to_contain_text("Lightning Strike")
    covers = json.loads((site.root / "data" / "deck-covers.json").read_text(encoding="utf-8"))
    assert covers == {"Test Red": "Lightning Strike"}
    page.click("#dd-back")
    expect(card(page, "Test Red")).to_contain_text("手動代表牌")  # 牌組庫的封面跟著換
    card(page, "Test Red").click()
    page.get_by_role("button", name=re.compile("改回自動")).click()
    expect(page.locator(".dv-cover-name")).to_contain_text("Soul-Scar Mage")
    assert json.loads((site.root / "data" / "deck-covers.json").read_text(encoding="utf-8")) == {}


@feature("decks.cover.filename")
def test_set_cover_without_deck_name(page: Page, site: Site):
    """Arena 匯出的牌表只有 Deck 段落、沒有 Name：依檔名記錄，一樣能換代表牌。"""
    arena = "Deck\n24 Mountain\n16 Soul-Scar Mage\n16 Lightning Strike\n4 Kumano Faces Kakkazan\n"
    (site.root / "decks" / "arena.txt").write_text(arena, encoding="utf-8")
    page.reload()
    wait_js(page, "typeof showTab === 'function'")
    open_deck(page, "arena")
    expect(page.locator(".dv-cover-name")).to_contain_text("Soul-Scar Mage")
    expect(page.locator("#dv-cover-msg")).to_contain_text("依檔名記錄")
    tile = page.locator(".dv-card", has_text="Lightning Strike").first
    tile.hover()
    tile.locator(".dv-pick").click()
    expect(page.locator(".dv-cover-name")).to_contain_text("Lightning Strike")
    covers = json.loads((site.root / "data" / "deck-covers.json").read_text(encoding="utf-8"))
    assert covers == {"arena": "Lightning Strike"}
    page.click("#dd-back")
    expect(card(page, "arena")).to_contain_text("手動代表牌")  # 牌組庫的封面跟著換
    expect(card(page, "Test Red")).not_to_contain_text("手動代表牌")
    card(page, "arena").click()
    page.get_by_role("button", name=re.compile("改回自動")).click()
    expect(page.locator(".dv-cover-name")).to_contain_text("Soul-Scar Mage")
    assert json.loads((site.root / "data" / "deck-covers.json").read_text(encoding="utf-8")) == {}


# ---------------------------------------------------------------- 分組


def add_group(page: Page, name: str) -> None:
    page.click("#group-add")
    box = page.locator(".dg-rename")
    expect(box).to_be_focused()
    box.fill(name)
    box.press("Enter")
    expect(page.locator(".dg-name", has_text=name)).to_be_visible()


def section(page: Page, name: str):
    return page.locator(".dg", has=page.locator(".dg-name", has_text=re.compile(f"^{re.escape(name)}$")))


def drag_deck(page: Page, name: str, group: str) -> None:
    """把牌組卡片拖到分組。先等封面的卡牌資料讀回來、清單重畫過：按下去的瞬間卡片被換掉時，
    Playwright 會重試，但不會先放開滑鼠，之後的拖曳和點擊網頁都收不到。"""
    wait_js(page, "decks.length && decks.every((d) => !d.cover || d.cover in cardInfo)")
    card(page, name).drag_to(section(page, group))


@feature("decks.group.create", "decks.group.rename")
def test_create_and_rename_group(page: Page, site: Site):
    open_tab(page, "decks")
    add_group(page, "快攻")
    expect(page.locator(".dg-name")).to_have_text(["快攻", "未分組"])  # 有分組之後，「全部牌組」變成「未分組」
    assert group_names_on_disk(site, ["快攻"]) == ["快攻"]
    head = section(page, "快攻").locator(".dg-head")
    head.hover()
    head.get_by_role("button", name="把「快攻」改名").click()
    box = page.locator(".dg-rename")
    box.fill("紅色快攻")
    box.press("Enter")
    expect(page.locator(".dg-name").first).to_have_text("紅色快攻")
    assert group_names_on_disk(site, ["紅色快攻"]) == ["紅色快攻"]
    page.reload()
    open_tab(page, "decks")
    expect(page.locator(".dg-name").first).to_have_text("紅色快攻")


def reload_decks_late(page: Page, url: str) -> Held:
    """切走再切回牌組頁，頁面會重讀清單；扣住這次的回應（內容是現在的）。"""
    expect(page.locator("#deck-count")).to_have_text("共 3 副")  # 第一次已經讀好
    open_tab(page, "settings")
    held = Held(page, url)
    open_tab(page, "decks")
    held.wait()
    return held


@feature("decks.group.create", "decks.group.rename")
def test_late_group_list_keeps_new_groups(page: Page, site: Site):
    """切回牌組頁會重讀分組；回應比新增、改名晚到時是舊的，不能把剛改的蓋掉（之前連檔案都會跟著變回去）。"""
    open_tab(page, "decks")
    held = reload_decks_late(page, "**/api/deck-groups")
    add_group(page, "快攻")
    held.release()
    expect(page.locator(".dg-name")).to_have_text(["快攻", "未分組"])
    add_group(page, "控制")  # 之後再存，也不會少了前一個
    assert group_names_on_disk(site, ["快攻", "控制"]) == ["快攻", "控制"]


@feature("decks.group.create")
def test_adding_a_group_waits_for_the_saved_ones(page: Page, site: Site):
    """剛打開牌組頁、分組還沒讀回來就按「＋ 新增分組」：等讀回來再加，不能只存新的那個，把原本的分組蓋掉。"""
    saved = [{"id": "g-old", "name": "原本的", "decks": ["decks/red.txt"]}]
    (site.root / "data" / "deck-groups.json").write_text(json.dumps({"groups": saved}), encoding="utf-8")
    held = Held(page, "**/api/deck-groups")
    open_tab(page, "decks")
    page.click("#group-add")
    page.wait_for_timeout(200)
    held.release()
    box = page.locator(".dg-rename")
    expect(box).to_be_focused()
    box.fill("快攻")
    box.press("Enter")
    expect(page.locator(".dg-name")).to_have_text(["原本的", "快攻", "未分組"])
    assert group_names_on_disk(site, ["原本的", "快攻"]) == ["原本的", "快攻"]
    assert groups_on_disk(site)[0]["decks"] == ["decks/red.txt"]


@feature("decks.group.rename")
def test_typing_a_group_name_survives_a_late_deck_list(page: Page, site: Site):
    """正在打分組名稱時牌組清單才回來：輸入框不能被換掉，打到一半的字要留著。"""
    open_tab(page, "decks")
    held = reload_decks_late(page, "**/api/decks")
    page.click("#group-add")
    box = page.locator(".dg-rename")
    expect(box).to_be_focused()
    page.keyboard.type("Ag")
    held.release()
    expect(box).to_be_focused()
    expect(box).to_have_value("Ag")
    page.keyboard.type("gro")
    page.keyboard.press("Enter")
    expect(page.locator(".dg-name")).to_have_text(["Aggro", "未分組"])
    assert group_names_on_disk(site, ["Aggro"]) == ["Aggro"]


@feature("decks.group.create")
def test_slow_reload_does_not_drop_a_new_group(page: Page, site: Site):
    open_tab(page, "decks")
    held = reload_decks_late(page, "**/api/deck-groups")  # 重新讀，內容是還沒有分組的時候
    page.click("#group-add")
    box = page.locator(".dg-rename")
    box.fill("控")
    held.release()
    expect(box).to_have_value("控")  # 打到一半的字還在
    box.fill("控制")
    box.press("Enter")
    expect(page.locator(".dg-name").first).to_have_text("控制")
    assert group_names_on_disk(site, ["控制"]) == ["控制"]


@feature("decks.group.drag")
def test_drag_deck_into_group_and_back(page: Page, site: Site):
    open_tab(page, "decks")
    add_group(page, "控制")
    drag_deck(page, "Test Blue", "控制")
    expect(section(page, "控制").locator(".dk")).to_have_count(1)
    expect(section(page, "控制")).to_contain_text("Test Blue")
    assert first_group_decks_on_disk(site, ["decks/blue.txt"]) == ["decks/blue.txt"]
    drag_deck(page, "Test Blue", "未分組")
    expect(section(page, "控制").locator(".dk")).to_have_count(0)
    assert first_group_decks_on_disk(site, []) == []
    assert (site.root / "decks" / "blue.txt").read_text(encoding="utf-8") == BLUE  # 分組不動牌組檔案


@feature("decks.group.select")
def test_change_group_from_deck_page(page: Page, site: Site):
    open_tab(page, "decks")
    add_group(page, "控制")
    card(page, "Test Blue").click()
    page.select_option("#dd-group", label="控制")
    expect(page.locator("#dd-group option:checked")).to_have_text("控制")
    page.click("#dd-back")
    expect(section(page, "控制")).to_contain_text("Test Blue")
    assert first_group_decks_on_disk(site, ["decks/blue.txt"]) == ["decks/blue.txt"]


@feature("decks.group.collapse")
def test_collapse_group_is_remembered(page: Page, site: Site):
    open_tab(page, "decks")
    add_group(page, "控制")
    drag_deck(page, "Test Blue", "控制")
    section(page, "控制").locator(".dg-toggle").click()
    expect(section(page, "控制").locator(".dk")).to_have_count(0)
    expect(section(page, "控制").locator(".dg-n")).to_have_text("1")
    in_group = lambda gs: [g["decks"] for g in gs] == [["decks/blue.txt"]]  # noqa: E731
    assert in_group(disk_groups_become(site, in_group))  # 存檔在背景送：存好了才重新整理，不然還沒送出的會被取消
    page.reload()
    open_tab(page, "decks")
    expect(section(page, "控制").locator(".dg-n")).to_have_text("1")  # 清單讀回來了，才看得出是收合而不是還沒畫
    expect(section(page, "控制").locator(".dk")).to_have_count(0)
    page.fill("#deck-search", "blue")  # 搜尋時收合的分組也會打開
    expect(section(page, "控制").locator(".dk")).to_have_count(1)


@feature("decks.group.reorder", "decks.group.delete")
def test_reorder_and_delete_groups(page: Page, site: Site):
    open_tab(page, "decks")
    add_group(page, "甲")
    add_group(page, "乙")
    drag_deck(page, "Test Red", "甲")
    head = section(page, "乙").locator(".dg-head")
    head.hover()
    head.get_by_role("button", name="往上移").click()
    expect(page.locator(".dg-name")).to_have_text(["乙", "甲", "未分組"])
    assert group_names_on_disk(site, ["乙", "甲"]) == ["乙", "甲"]
    head = section(page, "甲").locator(".dg-head")
    head.hover()
    page.once("dialog", lambda d: d.dismiss())  # 有牌組的分組會先問；按取消就不刪
    head.get_by_role("button", name="刪除分組「甲」（牌組不會刪除）").click()
    expect(page.locator(".dg-name")).to_have_text(["乙", "甲", "未分組"])
    page.once("dialog", lambda d: d.accept())
    head.get_by_role("button", name="刪除分組「甲」（牌組不會刪除）").click()
    expect(page.locator(".dg-name")).to_have_text(["乙", "未分組"])
    expect(section(page, "未分組")).to_contain_text("Test Red")
    assert (site.root / "decks" / "red.txt").exists()


# ---------------------------------------------------------------- 編輯、另存、新增、刪除


@feature("decks.edit")
def test_edit_and_save_back_to_same_file(page: Page, site: Site):
    open_deck(page, "Test Blue")
    page.click("#dd-edit")
    expect(page.locator("#dd-title")).to_have_text("編輯：Test Blue")
    expect(page.locator("#deck-text")).to_be_visible()
    expect(page.locator("#dd-edit")).to_be_hidden()
    page.fill("#deck-text", BLUE.replace("8 Counterspell", "4 Counterspell\n4 Lightning Strike"))
    expect(page.locator("#dv-stale")).to_be_visible()
    page.click("#deck-check")
    expect(page.locator(".dv-card", has_text="Lightning Strike")).to_be_visible()
    page.click("#deck-save")
    expect(page.locator("#dd-msg")).to_have_text("已儲存修改")
    expect(page.locator("#deck-text")).to_be_hidden()
    assert "4 Lightning Strike" in (site.root / "decks" / "blue.txt").read_text(encoding="utf-8")
    assert sorted(p.name for p in (site.root / "decks").iterdir()) == ["blue.txt", "red.txt", "tiny.txt"]


@feature("decks.edit.guard")
def test_unsaved_changes_are_not_lost_silently(page: Page, site: Site):
    open_deck(page, "Test Blue")
    page.click("#dd-edit")
    page.fill("#deck-text", BLUE + "\n1 Opt\n")
    asked = []
    page.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
    page.click("#dd-back")  # 按取消：留在編輯
    expect(page.locator("#deck-text")).to_be_visible()
    assert asked and "還沒儲存" in asked[0]
    page.once("dialog", lambda d: d.accept())
    page.click("#deck-cancel")  # 放棄改動：回到看牌組，牌表還原
    expect(page.locator("#deck-text")).to_be_hidden()
    expect(page.locator("#dd-title")).to_have_text("Test Blue")
    assert (site.root / "decks" / "blue.txt").read_text(encoding="utf-8") == BLUE


@feature("decks.save_as")
def test_save_as_keeps_original_and_group(page: Page, site: Site):
    open_tab(page, "decks")
    add_group(page, "控制")
    drag_deck(page, "Test Blue", "控制")
    card(page, "Test Blue").click()
    page.click("#dd-edit")
    page.click("#deck-save-as")
    expect(page.locator("#dd-title")).to_have_text("另存新牌組")
    expect(page.locator("#deck-filename")).to_have_value("blue 改")
    expect(page.locator("#deck-result")).to_contain_text("Name 跟原本一樣")
    expect(page.locator("#dd-group option:checked")).to_have_text("控制")
    page.fill("#deck-text", BLUE.replace("Test Blue", "Test Blue v2"))
    page.click("#deck-save")
    expect(page.locator("#dd-msg")).to_have_text("已另存到 decks/blue 改.txt")
    expect(page.locator("#dd-title")).to_have_text("Test Blue v2")
    assert (site.root / "decks" / "blue.txt").read_text(encoding="utf-8") == BLUE
    assert first_group_decks_on_disk(site, ["decks/blue.txt", "decks/blue 改.txt"]) == ["decks/blue.txt", "decks/blue 改.txt"]


@feature("decks.new")
def test_new_deck_into_group_and_overwrite_prompt(page: Page, site: Site, errors):
    open_tab(page, "decks")
    add_group(page, "新的")
    head = section(page, "新的").locator(".dg-head")
    head.hover()
    head.get_by_role("button", name="在「新的」新增牌組").click()
    expect(page.locator("#dd-title")).to_have_text("新增牌組")
    expect(page.locator("#dd-group option:checked")).to_have_text("新的")
    expect(page.locator("#dd-tabs")).to_be_hidden()
    page.fill("#deck-text", "About\nName Fresh\n\nDeck\n24 Mountain\n36 Lightning Strike\n")
    page.click("#deck-save")
    expect(page.locator("#dd-msg")).to_have_text("已儲存到 decks/Fresh.txt")
    assert first_group_decks_on_disk(site, ["decks/Fresh.txt"]) == ["decks/Fresh.txt"]
    # 同名檔案已經存在：先問要不要覆蓋，按取消就不存
    page.click("#dd-back")
    page.click("#deck-new")
    page.fill("#deck-text", "About\nName Other\n\nDeck\n60 Island\n")
    page.fill("#deck-filename", "red")
    errors.allow("HTTP 409 POST")  # 檔名重複，伺服器回 409，網頁問要不要覆蓋
    page.once("dialog", lambda d: d.dismiss())
    page.click("#deck-save")
    expect(page.locator("#deck-result")).to_contain_text("已經存在")
    assert (site.root / "decks" / "red.txt").read_text(encoding="utf-8") == RED


@feature("decks.new", "decks.library")
def test_new_deck_stays_when_an_older_list_arrives_late(page: Page):
    """存新牌組之前就送出的清單請求最後才回來：是舊的，不能讓新牌組從牌組庫消失。"""
    open_tab(page, "decks")
    held = reload_decks_late(page, "**/api/decks")
    page.click("#deck-new")
    page.fill("#deck-text", "About\nName Fresh\n\nDeck\n24 Mountain\n36 Lightning Strike\n")
    page.click("#deck-save")
    expect(page.locator("#dd-msg")).to_have_text("已儲存到 decks/Fresh.txt")
    held.release()
    page.click("#dd-back")
    expect(page.locator("#deck-count")).to_have_text("共 4 副")
    expect(card(page, "Fresh")).to_be_visible()


@feature("decks.edit")
def test_going_back_while_saving_stays_in_the_library(page: Page, site: Site):
    """按了儲存、還在重讀清單時就回牌組庫：讀完不能又把人拉回那副牌的頁面。"""
    open_deck(page, "Test Blue")
    page.click("#dd-edit")
    page.fill("#deck-text", BLUE.replace("8 Counterspell", "4 Counterspell\n4 Lightning Strike"))
    held = Held(page, "**/api/decks")
    page.click("#deck-save")
    held.wait()  # 存好了，正在重讀清單
    page.click("#dd-back")
    expect(page.locator("#deck-library")).to_be_visible()
    held.release()
    expect(page.locator("#deck-library")).to_be_visible()
    expect(page.locator("#deck-detail")).to_be_hidden()
    expect(page.locator("#lib-msg")).to_have_text("已儲存修改")
    assert "4 Lightning Strike" in (site.root / "decks" / "blue.txt").read_text(encoding="utf-8")


@feature("decks.delete")
def test_delete_deck_moves_to_trash(page: Page, site: Site):
    open_deck(page, "Test Blue")
    page.once("dialog", lambda d: d.dismiss())
    page.click("#dd-delete")
    expect(page.locator("#dd-title")).to_have_text("Test Blue")
    assert site.trashed == []
    page.once("dialog", lambda d: d.accept())
    page.click("#dd-delete")
    expect(page.locator("#lib-msg")).to_have_text("已把「Test Blue」移到資源回收筒")
    expect(card(page, "Test Blue")).to_have_count(0)
    assert site.trashed == ["blue.txt"]


# ---------------------------------------------------------------- 抽牌模擬


@feature("decks.goldfish")
def test_goldfish_runs_and_shows_every_section(page: Page):
    open_deck(page, "Test Red")
    page.click('#dd-tabs button[data-dd="goldfish"]')
    page.select_option("#gf-games", "5000")
    page.fill("#gf-turns", "6")
    page.fill("#gf-needs", "Lightning Strike\nSoul-Scar Mage + Nope Card")
    page.click("#gf-run")
    expect(page.locator("#gf-status")).to_contain_text("完成", timeout=60000)
    result = page.locator("#gf-result")
    for heading in ("調度", "上地", "法術力使用", "顏色到位率", "湊齊條件"):
        expect(result.locator("h3", has_text=heading)).to_be_visible()
    expect(result).to_contain_text("模擬 5,000 局 × 2（先手／後手），到第 6 回合")
    expect(result).to_contain_text("「nope card」不在主牌裡")
    expect(result.locator(".gf-sec", has_text="上地").locator("table").first.locator("thead th")).to_have_count(7)  # 空白＋T1～T6


@feature("decks.goldfish.settings")
def test_goldfish_settings_are_remembered_and_validated(page: Page):
    open_deck(page, "Test Red")
    page.click('#dd-tabs button[data-dd="goldfish"]')
    page.fill("#gf-keep-min", "5")
    page.fill("#gf-keep-max", "3")
    page.click("#gf-run")
    expect(page.locator("#gf-status")).to_contain_text("最少不能比最多大")
    page.fill("#gf-keep-min", "3")
    page.select_option("#gf-on", "draw")
    page.select_option("#gf-games", "5000")
    page.fill("#gf-needs", "Kumano Faces Kakkazan")
    page.click("#gf-run")
    expect(page.locator("#gf-status")).to_contain_text("完成", timeout=60000)
    page.reload()
    open_deck(page, "Test Red")
    page.click('#dd-tabs button[data-dd="goldfish"]')
    expect(page.locator("#gf-on")).to_have_value("draw")
    expect(page.locator("#gf-keep-min")).to_have_value("3")
    expect(page.locator("#gf-needs")).to_have_value("Kumano Faces Kakkazan")  # 湊齊條件跟著牌組記
    page.click("#dd-back")
    open_deck(page, "Test Blue")
    page.click('#dd-tabs button[data-dd="goldfish"]')
    expect(page.locator("#gf-needs")).to_have_value("")


@feature("decks.check")
def test_tokens_in_the_list_are_explained(page: Page, site: Site):
    site.db.cards["hero"] = {"name": "Hero", "layout": "token", "type_line": "Token Creature — Hero", "mana_cost": ""}
    (site.root / "decks" / "red.txt").write_text(RED + "2 Hero\n", encoding="utf-8")
    page.reload()
    open_deck(page, "Test Red")
    expect(page.locator("#dv-issues")).to_contain_text("已略過衍生物")
    expect(page.locator("#dv-issues")).to_contain_text("主牌 60 張、備牌 2 張，可以使用")


@feature("decks.check.ai_never_casts")
def test_spells_the_forge_ai_never_casts_are_listed(page: Page, site: Site):
    """Forge 沒有用 AI:RemoveDeck 標記、但效果沒有 AI 邏輯的咒語：AI 整張都不會施放，牌表檢查要講出來。"""
    counter = ("ManaCost:U U\nTypes:Instant\nA:SP$ Counter | ValidTgts$ Card | SubAbility$ DBEmpower\n"
               "SVar:DBEmpower:DB$ Empower | Type$ Jace | Num$ 1\n")
    install_fake_forge(site.root / "no-forge",
                       {"Mountain": "", "Soul-Scar Mage": "", "Kumano Faces Kakkazan": "", "Test Counter": counter,
                        "Lightning Strike": "Types:Instant\nAI:RemoveDeck:All\n"},
                       jar=fake_forge_jar(["Counter", "Draw", "Empower", "DealDamage"], unlisted=["Empower"]))
    site.db.cards["test counter"] = {"name": "Test Counter", "layout": "normal", "type_line": "Instant", "mana_cost": "{U}{U}",
                                     "cmc": 2, "oracle_text": "Counter target spell. Empower Jace 1.", "colors": ["U"],
                                     "color_identity": ["U"], "artist": "Test Painter"}
    (site.root / "decks" / "red.txt").write_text(RED.replace("24 Mountain", "20 Mountain\n4 Test Counter"), encoding="utf-8")
    page.reload()
    open_deck(page, "Test Red")
    issues = page.locator("#dv-issues")
    expect(issues).to_contain_text("Forge 的 AI 不會施放（效果沒有 AI 邏輯，對打時等於少了這些牌）： Test Counter（Empower）")
    expect(issues).to_contain_text("Forge 標記 AI 不會用（勝率會偏低）： Lightning Strike")  # Forge 自己標記的照舊，兩種不混在一起
    expect(issues).not_to_contain_text("Lightning Strike、")
    expect(issues).not_to_contain_text("Forge 沒有這些牌")
    expect(page.locator("#dv-body")).to_contain_text("AI 不會用")  # 組成圖的牌上也有標記
