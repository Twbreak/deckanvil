"""設定 → 更新：檢查、更新 DeckAnvil 和 Forge。GitHub、下載和重新啟動都是假的。"""

from __future__ import annotations

import threading

import pytest
from conftest import Site, open_tab
from deckanvil import forgeupdate, selfupdate
from deckanvil.forgeupdate import Extracted, Release
from deckanvil.viewer import forgesetup
from featuremark import feature
from playwright.sync_api import Page, expect


def release(version: str) -> Release:
    return Release("release", f"v{version}", "x", "https://example.invalid/x", 290 * 2**20, "2026-12-17")


def open_updates(page: Page):
    open_tab(page, "settings")
    page.click('#tab-settings .subtabs button[data-sub="updates"]')


@pytest.fixture
def app_release(site: Site, monkeypatch):
    state = {"current": "1.0.0", "latest": "1.1.0", "kind": "exe"}
    monkeypatch.setattr(selfupdate, "current_version", lambda: state["current"])
    monkeypatch.setattr(selfupdate, "install_kind", lambda: state["kind"])
    monkeypatch.setattr(selfupdate, "fetch_latest", lambda: release(state["latest"]))
    return state


@feature("settings.update.app")
def test_update_deckanvil_and_restart(page: Page, site: Site, app_release, monkeypatch):
    steps = []
    monkeypatch.setattr(selfupdate, "prepare", lambda *a, **kw: steps.append("prepare"))
    monkeypatch.setattr(selfupdate, "swap", lambda *a: steps.append("swap"))

    def restart():
        steps.append("restart")
        app_release["current"] = "1.1.0"  # 新版起來了

    site.app.state.restart = restart
    open_updates(page)
    box = page.locator("#up-app")
    expect(box).to_contain_text("目前版本：1.0.0")
    box.get_by_role("button", name="檢查更新").click()
    expect(box).to_contain_text("有新版 1.1.0")
    with page.expect_event("load"):  # 新版回答之後，網頁自己重新整理
        box.get_by_role("button", name="更新到 1.1.0").click()
        expect(box).to_contain_text("重新啟動中")
    assert steps == ["prepare", "swap", "restart"]
    open_updates(page)
    expect(box).to_contain_text("目前版本：1.1.0")


@feature("settings.update.app")
def test_failed_update_is_explained(page: Page, app_release, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("雜湊值不符")

    monkeypatch.setattr(selfupdate, "prepare", broken)
    open_updates(page)
    box = page.locator("#up-app")
    box.get_by_role("button", name="檢查更新").click()
    box.get_by_role("button", name="更新到 1.1.0").click()
    expect(box.get_by_role("alert")).to_contain_text("雜湊值不符")
    expect(box.get_by_role("button", name="更新到 1.1.0")).to_be_enabled()


@feature("settings.update.app")
def test_up_to_date_and_other_installs(page: Page, app_release, monkeypatch, errors):
    errors.allow("HTTP 502")
    open_updates(page)
    box = page.locator("#up-app")
    app_release["latest"] = "1.0.0"
    box.get_by_role("button", name="檢查更新").click()
    expect(box).to_contain_text("已經是最新版")
    app_release.update(latest="1.1.0", kind="uv")  # 不是 exe：只給指令
    box.get_by_role("button", name="檢查更新").click()
    expect(box).to_contain_text("uv tool upgrade deckanvil")
    expect(box.get_by_role("button", name="更新到")).to_have_count(0)

    def offline():
        raise RuntimeError("連不上 GitHub")

    monkeypatch.setattr(selfupdate, "fetch_latest", offline)
    box.get_by_role("button", name="檢查更新").click()
    expect(box.get_by_role("alert")).to_contain_text("連不上 GitHub")
    expect(box.get_by_role("button", name="檢查更新")).to_be_enabled()


@feature("settings.update.forge")
def test_update_forge(page: Page, site: Site, monkeypatch, errors):
    errors.allow("HTTP 409")
    forge = site.root / "no-forge"
    forge.mkdir()
    jar = forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar"
    jar.write_bytes(b"jar")
    latest = Release("release", "v2.0.17", "forge-installer-2.0.17.tar.bz2", "u", 290 * 2**20, "2026-12-17")
    monkeypatch.setattr(forgesetup.forgeupdate, "fetch_release", lambda channel: latest)
    gate, fail = threading.Event(), [True]

    def update(env, *, log, channel, **kw):
        assert channel == "release"
        log("  40%")
        assert gate.wait(15)
        if fail[0]:
            raise RuntimeError("沒通過檢查")
        jar.rename(jar.with_name("forge-gui-desktop-2.0.17-jar-with-dependencies.jar"))
        forgeupdate.write_info(forge, latest, Extracted(forge, True, 170 * 2**20, 5950, 305 * 2**20))
        return True

    monkeypatch.setattr(forgesetup.forgeupdate, "update", update)
    open_updates(page)
    box = page.locator("#up-forge")
    expect(box).to_contain_text("目前版本：2.0.16")
    expect(box).not_to_contain_text("佔")  # 自己解壓縮的：不知道是不是完整的，不亂寫
    box.get_by_role("button", name="檢查更新").click()
    expect(box).to_contain_text("有新版 2.0.17")
    box.get_by_role("button", name="更新到 2.0.17").click()
    expect(box).to_contain_text("40%")
    gate.set()
    expect(box.get_by_role("alert")).to_contain_text("沒通過檢查")
    fail[0] = False
    box.get_by_role("button", name="更新到 2.0.17").click()
    expect(box).to_contain_text("Forge 2.0.17 更新完成")
    expect(box).to_contain_text("佔 170 MB，略過了 305 MB DeckAnvil 用不到的檔案（冒險模式、開發工具、卡名翻譯和說明文件）。")
    expect(box.get_by_role("button", name="更新到")).to_have_count(0)
    open_tab(page, "battle")  # 更新不是第一次安裝：對打頁不會冒出「裝好了」的框
    expect(page.locator("#battle-start")).to_be_visible()
    expect(page.locator("#tab-battle [data-forge-setup]")).to_be_hidden()
