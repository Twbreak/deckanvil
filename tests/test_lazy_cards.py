"""延遲載入卡片腳本（LOAD_CARD_SCRIPTS_LAZILY）：寫偏好設定、判斷哪些牌延遲載入時 Forge 找不到、
用到這種牌時自動改回完整載入、打完掃 Forge 輸出當第二道防線，以及 custom/cards/ 的自訂牌照常可以用。

Forge 的真實行為（用 Forge 2.0.16 量過）：
- 延遲載入時 Forge 從 res/editions 找卡名；沒列在任何版本裡的牌找不到，只在 stderr 印
  An unsupported card was requested: "<卡名>" from "null". 然後把那張牌從牌組拿掉繼續打
- 完整載入時同一批牌會被放進 UNKNOWN 版本，照常可以用
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from deckanvil import cli, forge, forgecheck, forgeupdate
from deckanvil.forge import (LAZY_PREF, ForgeEnv, dck_card_names, edition_card_names, lazy_unsafe_cards,
                             preferences_path, prepare_card_loading, unsupported_cards, write_card_loading)
from deckanvil.scryfall import CardDB
from deckanvil.viewer import recorder
from deckanvil.viewer.recorder import record_games

from test_bulk_battle import FakeForge, _fake_env
from test_forge_update import _check, fake_forge_runs, make_forge, project, run_update, write_custom  # noqa: F401

FORGE_UNSUPPORTED = ('An unsupported card was requested: "Goblin Bruiser" from "null". \n'
                     "Forge could not find this card in the Database. Any chance you might have mistyped the card name?\n")

EDITION = """[metadata]
Code=TST
Date=2026-01-01
Name=Test Set
Type=Expansion

[cards]
1 C Lightning Bolt @Christopher Moeller
2 R Fire // Ice @Franz Vohwinkel
S12 U Kumano Faces Kakkazan $SomeFunction
3 C +2 Mace @Unknown
4 L Mountain @John Avon
Unholy Heat|SPG

[tokens]
1 C Goblin Token @Somebody
"""


def forge_with_editions(tmp_path: Path, text: str = EDITION, **kw) -> ForgeEnv:
    env = make_forge(tmp_path / "forge", **kw)
    ed = env.forge_dir / "res" / "editions"
    ed.mkdir(parents=True, exist_ok=True)
    (ed / "Test Set.txt").write_text(text, encoding="utf-8")
    return env


def write_dck(env: ForgeEnv, name: str, cards: dict[str, int], sideboard: dict[str, int] | None = None) -> Path:
    lines = ["[metadata]", f"Name={name}", "[Main]", *(f"{n} {c}" for c, n in cards.items())]
    if sideboard:
        lines += ["[Sideboard]", *(f"{n} {c}" for c, n in sideboard.items())]
    p = env.deck_dir("Constructed") / f"{name}.dck"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def prefs(env: ForgeEnv) -> str:
    return preferences_path(env).read_text(encoding="ascii")


# ---------------------------------------------------------------- 偏好設定檔


def test_write_card_loading_creates_file(tmp_path: Path):
    env = ForgeEnv(tmp_path / "forge", tmp_path / "user")
    write_card_loading(env, True)
    assert prefs(env) == f"{LAZY_PREF}=true\n"
    assert preferences_path(env) == tmp_path / "user" / "preferences" / "forge.preferences"


def test_write_card_loading_keeps_other_settings(tmp_path: Path):
    """Forge 介面也會寫這個檔：其他設定、順序、換行都不能動，重複的鍵只留一個。"""
    env = ForgeEnv(tmp_path / "forge", tmp_path / "user")
    path = preferences_path(env)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"UI_SKIN=Dark\r\nLOAD_CARD_SCRIPTS_LAZILY=false\r\nUI_DIR=D:/\xe5\x8d\xa1/\r\n"
                     b"LOAD_CARD_SCRIPTS_LAZILY=false\r\n")
    write_card_loading(env, True)
    assert path.read_bytes() == b"UI_SKIN=Dark\r\nLOAD_CARD_SCRIPTS_LAZILY=true\r\nUI_DIR=D:/\xe5\x8d\xa1/\r\n"
    write_card_loading(env, False)
    assert path.read_bytes() == b"UI_SKIN=Dark\r\nLOAD_CARD_SCRIPTS_LAZILY=false\r\nUI_DIR=D:/\xe5\x8d\xa1/\r\n"


def test_write_card_loading_skips_when_unchanged(tmp_path: Path):
    """平行開好幾個 Forge 時每次都會呼叫：值一樣就不要重寫檔案。"""
    env = ForgeEnv(tmp_path / "forge", tmp_path / "user")
    write_card_loading(env, True)
    path = preferences_path(env)
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    write_card_loading(env, True)
    assert path.stat().st_mtime_ns == 1_000_000_000


# ---------------------------------------------------------------- 哪些牌延遲載入時找不到


def test_edition_card_names_parses_forge_formats(tmp_path: Path):
    names = edition_card_names(forge_with_editions(tmp_path))
    for n in ("lightning bolt", "fire // ice", "fire", "ice", "kumano faces kakkazan", "+2 mace", "mountain",
              "unholy heat"):
        assert n in names, n
    assert "goblin token" not in names  # [tokens] 不算
    assert not any("=" in n for n in names)  # [metadata] 不算


def test_edition_card_names_follows_forge_version(tmp_path: Path):
    env = forge_with_editions(tmp_path)
    assert "goblin bruiser" not in edition_card_names(env)
    (env.forge_dir / "res" / "editions" / "Test Set.txt").write_text(EDITION + "\n[cards]\n9 C Goblin Bruiser\n",
                                                                      encoding="utf-8")
    assert "goblin bruiser" not in edition_card_names(env)  # 同一份 Forge：用記在記憶體的
    make_forge(tmp_path / "forge", "2.0.17-SNAPSHOT")  # 換了 Forge（指紋不同）就重讀
    assert "goblin bruiser" in edition_card_names(env)


def test_lazy_unsafe_cards(tmp_path: Path):
    env = forge_with_editions(tmp_path)
    write_custom(env, "Deckanvil Test Bear")
    assert lazy_unsafe_cards(env, ["Lightning Bolt", "LIGHTNING  bolt", "Fire // Ice", "Goblin Bruiser",
                                   "Deckanvil Test Bear", "A-Unholy Heat"]) == ["A-Unholy Heat", "Goblin Bruiser"]


def test_dck_card_names(tmp_path: Path):
    p = tmp_path / "x.dck"
    p.write_text("[metadata]\nName=3 Colors\n[Commander]\n1 Atraxa, Grand Unifier\n[Main]\n4 Fire // Ice|MH2\n"
                 "20 Mountain\n[Sideboard]\n2 Unholy Heat\n", encoding="utf-8")
    assert dck_card_names(p) == ["Atraxa, Grand Unifier", "Fire // Ice", "Mountain", "Unholy Heat"]


# ---------------------------------------------------------------- 每次開 Forge 前決定載入方式


def test_prepare_uses_lazy_loading_for_normal_decks(tmp_path: Path):
    env = forge_with_editions(tmp_path)
    logs = []
    a = write_dck(env, "a", {"Lightning Bolt": 4, "Mountain": 56})
    b = write_dck(env, "b", {"Fire // Ice": 4, "Mountain": 56}, sideboard={"Unholy Heat": 2})
    assert prepare_card_loading(env, [a, b], log=logs.append) is True
    assert prefs(env) == f"{LAZY_PREF}=true\n" and logs == []


def test_prepare_falls_back_when_a_card_is_in_no_edition(tmp_path: Path):
    """延遲載入時 Forge 會把這張牌從牌組拿掉繼續打：這次要改回完整載入，並說明原因。"""
    env = forge_with_editions(tmp_path)
    write_card_loading(env, True)  # 上一次對打留下的設定
    logs = []
    a = write_dck(env, "a", {"Lightning Bolt": 4, "Mountain": 56})
    b = write_dck(env, "b", {"Goblin Bruiser": 20, "Mountain": 40})
    assert prepare_card_loading(env, [a, b], log=logs.append) is False
    assert prefs(env) == f"{LAZY_PREF}=false\n"
    assert len(logs) == 1 and "Goblin Bruiser" in logs[0] and "完整載入" in logs[0]


def test_prepare_keeps_custom_cards_open(tmp_path: Path):
    """custom/cards/ 的自訂牌不在版本資料裡，但 Forge 一律完整載入它們：照樣可以延遲載入其他牌。"""
    env = forge_with_editions(tmp_path)
    write_custom(env, "Deckanvil Test Bear")
    a = write_dck(env, "a", {"Deckanvil Test Bear": 20, "Mountain": 40})
    assert prepare_card_loading(env, [a], log=pytest.fail) is True


def test_prepare_respects_no_lazy_cards(tmp_path: Path):
    env = forge_with_editions(tmp_path)
    env.lazy_cards = False
    write_card_loading(env, True)
    a = write_dck(env, "a", {"Lightning Bolt": 4, "Mountain": 56})
    assert prepare_card_loading(env, [a], log=pytest.fail) is False
    assert prefs(env) == f"{LAZY_PREF}=false\n"


def test_prepare_without_edition_data_loads_everything(tmp_path: Path):
    """版本資料讀不到（Forge 不完整）時寧可完整載入，不要冒險讓 Forge 悄悄少讀牌。"""
    env = make_forge(tmp_path / "forge")
    logs = []
    a = write_dck(env, "a", {"Lightning Bolt": 4})
    assert prepare_card_loading(env, [a], log=logs.append) is False
    assert prefs(env) == f"{LAZY_PREF}=false\n" and logs


def test_cli_no_lazy_cards_flag():
    parser = cli.build_parser()
    assert cli._env(parser.parse_args(["forge-sim", "decks"])).lazy_cards is True
    assert cli._env(parser.parse_args(["forge-sim", "decks", "--no-lazy-cards"])).lazy_cards is False
    assert cli._env(parser.parse_args(["forge-check", "--no-lazy-cards"])).lazy_cards is False


def test_forge_update_checks_new_version_with_same_setting(project, monkeypatch):
    seen = []
    monkeypatch.setattr(forgeupdate, "run_checks",
                        lambda env, **kw: seen.append(env.lazy_cards) or forgeupdate_ok(env))
    project.env.lazy_cards = False
    run_update(project)
    assert seen == [False]


def forgeupdate_ok(env):
    from test_forge_update import _ok_report
    return _ok_report(env)


# ---------------------------------------------------------------- 每條開 Forge 的路都會先決定


def test_gauntlet_decides_once_for_all_parallel_forges(tmp_path: Path, monkeypatch):
    """forge-sim 平行開好幾個 Forge：所有牌組一起判斷，大家用同一個設定（不會互相蓋掉）。"""
    env = forge_with_editions(tmp_path)
    cards = {"mine": {"Lightning Bolt": 4, "Mountain": 56}, "safe": {"Mountain": 60},
             "odd": {"Goblin Bruiser": 20, "Mountain": 40}}
    decks = {}
    for name in cards:
        decks[name] = tmp_path / f"{name}.txt"
        decks[name].write_text("Deck\n60 Mountain\n", encoding="utf-8")

    def install(path, env, fmt, db, used, index):
        write_dck(env, path.stem, cards[path.stem])
        return path.stem, f"{path.stem}.dck"

    seen = []

    def run_chunk(env, a, b, names, games, fmt, quiet, log_path, timeout):
        seen.append(prefs(env).strip())
        return forge.Tally(wins=games)

    monkeypatch.setattr(forge, "forge_card_index", lambda env: {})
    monkeypatch.setattr(forge, "_install_deck", install)
    monkeypatch.setattr(forge, "run_chunk", run_chunk)
    kw = dict(games=4, chunk=2, parallel=2, fmt="Constructed", quiet=True, timeout=10, db=None)
    forge.run_gauntlet(env, [decks["mine"]], [decks["safe"]], out_dir=tmp_path / "o1", **kw)
    assert seen == [f"{LAZY_PREF}=true"] * 2
    seen.clear()
    forge.run_gauntlet(env, [decks["mine"]], [decks["safe"], decks["odd"]], out_dir=tmp_path / "o2", **kw)
    assert seen == [f"{LAZY_PREF}=false"] * 4  # 有一副用到找不到的牌：整批完整載入


def test_run_chunk_warns_when_forge_drops_a_card(tmp_path: Path, monkeypatch, capsys):
    env = make_forge(tmp_path / "forge")
    monkeypatch.setattr(forge.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0, b"Game Result: Game 1 ended in 900 ms. Ai(1)-A has won!\n", FORGE_UNSUPPORTED.encode()))
    t = forge.run_chunk(env, "a.dck", "b.dck", ("A", "B"), 1, "Constructed", True, tmp_path / "x.log", 10)
    assert t.wins == 1
    out = capsys.readouterr().out
    assert "Forge 找不到 Goblin Bruiser" in out and "結果不能信" in out
    assert unsupported_cards(FORGE_UNSUPPORTED) == ["Goblin Bruiser"]


class DroppingForge(FakeForge):
    """錄製器行程，但 Forge 說找不到某張牌（延遲載入漏讀時的真實輸出）。"""

    def __init__(self, cmd, **kwargs):
        super().__init__(cmd, **kwargs)
        self.stdout = iter([FORGE_UNSUPPORTED.splitlines(keepends=True)[0], *self.stdout])


def test_recorder_prepares_and_flags_dropped_cards(tmp_path: Path, monkeypatch):
    env, deck = _fake_env(tmp_path, monkeypatch)
    prepared = []
    monkeypatch.setattr(recorder, "prepare_card_loading", lambda env, files: prepared.append(files) or True)
    monkeypatch.setattr(recorder.subprocess, "Popen", DroppingForge)
    out = tmp_path / "results" / "replay-x"
    run = record_games(env, deck, deck, games=2, db=CardDB(tmp_path / "cards.json"), out_dir=out, seed=1,
                       cache_dir=tmp_path / "cache")
    assert prepared == [[env.deck_dir("Constructed") / "a.dck"] * 2]
    assert run.missing_cards == ["Goblin Bruiser"]
    assert run.warning and "Forge 找不到 Goblin Bruiser" in run.warning  # 網頁對打完成時會附上這段
    assert len(run.games) == 2


def test_pilot_prepares_card_loading(tmp_path: Path, monkeypatch):
    from deckanvil.pilot import runner

    env = make_forge(tmp_path / "forge")
    prepared = []
    monkeypatch.setattr(runner, "compile_java", lambda env, javac: tmp_path / "build")
    monkeypatch.setattr(runner, "forge_card_index", lambda env: {})
    monkeypatch.setattr(runner, "_install_deck", lambda p, env, fmt, db, used, index: (p.stem, f"{p.stem}.dck"))
    monkeypatch.setattr(runner, "prepare_card_loading", lambda env, files: prepared.append(files) or True)

    class Stop(Exception):
        pass

    def bridge(*a, **kw):
        raise Stop  # 決定好載入方式之後就停，不用真的開 Forge

    monkeypatch.setattr(runner, "PilotBridge", bridge)
    with pytest.raises(Stop):
        runner.run_pilot(env, tmp_path / "a.txt", tmp_path / "b.txt", backend=None, out_dir=tmp_path / "out",
                         verbose=False)
    assert [p.name for p in prepared[0]] == ["a.dck", "b.dck"]


# ---------------------------------------------------------------- forge-check 抓得到延遲載入出問題


def test_forge_check_blames_forge_when_sim_drops_cards(fake_forge_runs, monkeypatch):
    def sim(env, a, b, names, games, fmt, quiet, log_path, timeout):
        log_path.write_text("Game Result: Game 1 ended in 1000 ms. Ai(1)-A has won!\n" + FORGE_UNSUPPORTED,
                            encoding="utf-8")
        return forge.Tally(wins=1)

    monkeypatch.setattr(forgecheck, "run_chunk", sim)
    monkeypatch.setattr(forgecheck, "prepare_card_loading", lambda env, files, log: True)
    monkeypatch.setattr(recorder, "record_games", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("略過")))
    report, _ = _check(fake_forge_runs)
    sim_step = next(s for s in report.steps if s.key == "sim")
    assert sim_step.status == "fail" and sim_step.blame == "forge"
    assert "Goblin Bruiser" in sim_step.detail and "--no-lazy-cards" in sim_step.detail


def test_forge_check_reports_loading_mode(fake_forge_runs, monkeypatch):
    monkeypatch.setattr(forgecheck, "prepare_card_loading", lambda env, files, log: True)
    monkeypatch.setattr(recorder, "record_games", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("略過")))
    report, _ = _check(fake_forge_runs)
    assert "只載入用到的卡片腳本" in next(s for s in report.steps if s.key == "sim").detail


def test_forge_check_blames_forge_when_recorder_drops_cards(fake_forge_runs, monkeypatch):
    def record(env, mine, opponent, **kw):
        out = kw["out_dir"]
        (out / "games").mkdir(parents=True)
        return recorder.RecordRun(out, "A", "B", games=[recorder.RecordedGame(0, "game-000.json.gz", 0, 7, 900, 120)],
                                  missing_cards=["Goblin Bruiser"], warning="Forge 找不到 Goblin Bruiser")

    monkeypatch.setattr(recorder, "record_games", record)
    report, _ = _check(fake_forge_runs)
    step = next(s for s in report.steps if s.key == "record")
    assert step.status == "fail" and step.blame == "forge" and "Goblin Bruiser" in step.detail


def test_pilot_warns_when_forge_drops_a_card(tmp_path: Path, monkeypatch, capsys):
    from deckanvil.pilot import runner
    from deckanvil.pilot.backends import ForgeBackend

    env = make_forge(tmp_path / "forge")
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(runner, "compile_java", lambda env, javac: tmp_path / "build")
    monkeypatch.setattr(runner, "forge_card_index", lambda env: {})
    monkeypatch.setattr(runner, "_install_deck", lambda p, env, fmt, db, used, index: (p.stem, f"{p.stem}.dck"))
    monkeypatch.setattr(runner, "prepare_card_loading", lambda env, files: True)

    class Bridge:
        error, results, address = None, [], "127.0.0.1:1"

        def __init__(self, *a, **kw):
            pass

        def run(self):
            pass

        def stats_total(self):
            raise SystemExit  # 掃完 Forge 輸出就停

    class Proc:
        returncode = 0

        def __init__(self, cmd, stdout, **kw):
            stdout.write(FORGE_UNSUPPORTED)

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(runner, "PilotBridge", Bridge)
    monkeypatch.setattr(runner.subprocess, "Popen", Proc)
    with pytest.raises(SystemExit):
        runner.run_pilot(env, tmp_path / "a.txt", tmp_path / "b.txt", backend=ForgeBackend(), out_dir=out,
                         verbose=False)
    assert "Forge 找不到 Goblin Bruiser" in capsys.readouterr().out
