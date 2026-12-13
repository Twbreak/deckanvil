"""配對比較 deckanvil compare（需求 E2）和 pass 駕駛（E2 完成條件要的「明顯比較弱的駕駛」）。

完成條件：同一個駕駛跑兩次，差異落在信賴區間內；換掉一個明顯比較弱的駕駛，差異看得出來。
統計的部分用固定種子產生的假 eval.json 測；接到真的評測結果的部分用 fake_rollout 跑評測再比。
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from deckanvil import cli
from deckanvil.compare import CompareError, compare, compare_all, load_eval, settings_diff, sign_test, t95
from deckanvil.pilot.backends import PassBackend
from deckanvil.rollout import load_job, pilot_name
from featuremark import feature

from test_eval import go, write_bench
from test_rollout import proj, write_job  # noqa: F401 — 同一個假專案

DECKS = ["decks/a.txt", "decks/b.txt"]
OPP = "decks/x.txt"


def fake_eval(folder: Path, results: dict[tuple, str], *, seed: int = 7, name: str = "p", status: str = "done",
              sha1: dict[str, str] | None = None) -> Path:
    """寫一份只有比較會用到的欄位的 eval.json。results：(受測牌組, 座位, 局號) → win／loss／draw。"""
    sha1 = sha1 or {}
    games = [{"deck": d, "opponent": OPP, "seat": s, "game": g, "group": f"m-{s}", "result": r, "turns": 10, "ms": 1}
             for (d, s, g), r in sorted(results.items())]
    data = {"schema": "deckanvil-eval/1", "status": status, "games_done": len(games),
            "bench": {"name": "bench", "seed": seed,
                      "decks": [{"path": d, "name": Path(d).stem, "sha1": sha1.get(d, "s-" + d)} for d in DECKS],
                      "opponents": [{"path": OPP, "name": "x", "sha1": sha1.get(OPP, "s-x")}]},
            "pilot": {"name": name, "label": name, "config": None}, "decisions": None, "games": games}
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "eval.json").write_text(json.dumps(data), encoding="utf-8")
    return folder


def simulate(strength: float, luck: dict[tuple, float], rng: random.Random) -> dict[tuple, str]:
    """每一局有自己的「牌運」（同一個種子兩邊一樣）；駕駛越強越容易贏，另外加上駕駛自己的隨機性。"""
    out = {}
    for k, u in luck.items():
        x = strength + u + rng.gauss(0, 0.25)
        out[k] = "win" if x > 0.15 else "loss" if x < -0.15 else "draw"
    return out


def luck_table(n_games: int = 20) -> dict[tuple, float]:
    rng = random.Random(42)
    return {(d, s, g): rng.gauss(0, 0.6) for d in DECKS for s in (0, 1) for g in range(n_games)}


@feature("cli.compare")
def test_same_pilot_twice_is_within_the_interval(tmp_path):
    """完成條件 1：同一個駕駛跑兩次（駕駛本身有隨機性），差異落在信賴區間內、檢定看不出差異。"""
    luck = luck_table()
    for trial in range(5):  # 換幾組隨機性都一樣
        a = load_eval(fake_eval(tmp_path / f"a{trial}", simulate(0.0, luck, random.Random(100 + trial))))
        b = load_eval(fake_eval(tmp_path / f"b{trial}", simulate(0.0, luck, random.Random(200 + trial))))
        c = compare(a, b)
        lo, hi = c["score"]["ci95"]
        assert c["paired"] == 80 and lo <= 0 <= hi and c["verdict"] is None, (trial, c["score"], c["sign_test"])


@feature("cli.compare")
def test_weaker_pilot_shows_up(tmp_path):
    """完成條件 2：換掉一個明顯比較弱的駕駛，差異看得出來。"""
    luck = luck_table()
    a = load_eval(fake_eval(tmp_path / "a", simulate(0.0, luck, random.Random(1)), name="model"))
    b = load_eval(fake_eval(tmp_path / "b", simulate(-0.8, luck, random.Random(2)), name="weak"))
    c = compare(a, b)
    assert c["verdict"] == "a" and c["sign_test"]["p"] < 0.001 and c["score"]["ci95"][0] > 0
    assert c["result"]["a"]["win_rate"] > c["result"]["b"]["win_rate"]
    back = compare(b, a)  # 反過來比：B 比較強
    assert back["verdict"] == "b" and back["score"]["diff"] == -c["score"]["diff"]


@feature("cli.compare")
def test_identical_results(tmp_path):
    games = {(d, s, g): ["win", "loss", "draw"][g % 3] for d in DECKS for s in (0, 1) for g in range(6)}
    c = compare(load_eval(fake_eval(tmp_path / "a", games)), load_eval(fake_eval(tmp_path / "b", games)))
    assert c["score"] == {"a": 0.5, "b": 0.5, "diff": 0.0, "ci95": [0.0, 0.0]}
    assert c["sign_test"] == {"a_better": 0, "b_better": 0, "same": 24, "p": 1.0} and c["verdict"] is None
    # 每組配對、每個座位也各算一份
    assert [(p["deck"], p["paired"]) for p in c["pairings"]] == [("decks/a.txt", 12), ("decks/b.txt", 12)]
    assert c["pairings"][0]["deck_name"] == "a" and set(c["by_seat"]) == {"0", "1"}


@feature("cli.compare")
def test_sign_test_and_t_values():
    assert sign_test(0, 0) == 1.0
    assert sign_test(5, 0) == pytest.approx(0.0625)  # 5 局全是 A 比較好：2 × (1/2)^5
    assert sign_test(6, 0) == pytest.approx(0.03125)
    assert sign_test(8, 2) == sign_test(2, 8) == pytest.approx(2 * (1 + 10 + 45) / 1024)
    assert t95(1) == 12.706 and t95(30) == 2.042
    assert t95(40) == pytest.approx(2.021, abs=0.003) and t95(120) == pytest.approx(1.980, abs=0.002)


@feature("cli.compare")
def test_only_matching_games_are_paired(tmp_path):
    a = load_eval(fake_eval(tmp_path / "a", {("decks/a.txt", 0, g): "win" for g in range(10)}))
    b = load_eval(fake_eval(tmp_path / "b", {("decks/a.txt", 0, g): "loss" for g in range(4)}))
    c = compare(a, b)
    assert c["paired"] == 4 and c["unpaired"] == {"a_only": 6, "b_only": 0, "decks_changed": 0}
    # 牌表內容改過的局不配對
    changed = load_eval(fake_eval(tmp_path / "c", {("decks/a.txt", 0, g): "loss" for g in range(4)},
                                  sha1={"decks/a.txt": "other"}))
    with pytest.raises(CompareError, match="一局都配不起來"):
        compare(a, changed)
    with pytest.raises(CompareError, match="種子不同"):
        compare(a, load_eval(fake_eval(tmp_path / "d", {("decks/a.txt", 0, 0): "win"}, seed=8)))
    (tmp_path / "e").mkdir()
    (tmp_path / "e" / "eval.json").write_text('{"schema": "deckanvil-rollout/1"}', encoding="utf-8")
    with pytest.raises(CompareError, match="不是評測結果"):
        load_eval(tmp_path / "e")
    with pytest.raises(CompareError, match="讀不到"):
        load_eval(tmp_path / "nope")


@feature("cli.compare")
def test_without_deck_drops_every_game_of_that_deck(tmp_path, capsys):
    """--without-deck：那副牌受測的局全部不比，其他的統計跟本來就沒有那副牌時一樣。"""
    luck = luck_table(10)
    new, old = simulate(0.3, luck, random.Random(1)), simulate(0.0, luck, random.Random(2))
    a, b = load_eval(fake_eval(tmp_path / "a", new)), load_eval(fake_eval(tmp_path / "b", old))
    only_b = [load_eval(fake_eval(tmp_path / n, {k: v for k, v in r.items() if k[0] == "decks/b.txt"}))
              for n, r in (("a2", new), ("b2", old))]
    want = compare(*only_b)
    for name in ("a", "A", "a.txt", "decks/a.txt", "decks\\a.txt"):  # 牌組名稱、檔名、路徑都可以
        got = compare(a, b, [name])
        assert got["excluded"] == {"decks": [{"path": "decks/a.txt", "name": "a"}], "games": 20}
        assert got["paired"] == 20 and got["unpaired"] == {"a_only": 0, "b_only": 0, "decks_changed": 0}
        assert {k: got[k] for k in ("result", "score", "sign_test", "verdict", "pairings", "by_seat")} == \
            {k: want[k] for k in ("result", "score", "sign_test", "verdict", "pairings", "by_seat")}
    assert compare(a, b)["excluded"] is None and compare(a, b)["paired"] == 40
    with pytest.raises(CompareError, match="沒有「x」，有的是：a、b"):  # 只當對手的牌組不算受測牌組
        compare(a, b, ["x"])
    with pytest.raises(CompareError, match="已經排除 a、b"):
        compare(a, b, ["a", "b"])

    out = tmp_path / "cmp.json"
    args = ["compare", str(tmp_path / "a"), str(tmp_path / "b"), str(tmp_path / "b"), "--without-deck", "a"]
    assert cli.main([*args, "--json", str(out)]) == 0
    text = capsys.readouterr().out
    assert text.count("排除受測牌組：a（20 局）") == 2 and "配對 20 局" in text
    assert [c["excluded"]["games"] for c in json.loads(out.read_text(encoding="utf-8"))["comparisons"]] == [20, 20]
    assert cli.main([*args[:-1], "nope"]) == 2 and "沒有「nope」" in capsys.readouterr().err


@feature("cli.compare")
def test_cli_compare_against_several_baselines(tmp_path, capsys):
    luck = luck_table(10)
    new = fake_eval(tmp_path / "new", simulate(0.0, luck, random.Random(1)), name="new")
    weak = fake_eval(tmp_path / "weak", simulate(-0.8, luck, random.Random(2)), name="weak")
    half = fake_eval(tmp_path / "half", {k: v for k, v in simulate(0.0, luck, random.Random(3)).items() if k[2] < 5},
                     name="half", status="incomplete")
    out = tmp_path / "cmp.json"
    assert cli.main(["compare", str(new), str(weak), str(half / "eval.json"), "--json", str(out)]) == 0
    text = capsys.readouterr().out
    assert "A：new  對上  B：weak" in text and "A 比較強" in text and "得分差" in text
    assert "只有 A 有 20 局" in text and "B 還沒打完" in text and "受測牌組" in text
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["schema"] == "deckanvil-compare/1" and len(data["comparisons"]) == 2
    assert [c["b"]["name"] for c in data["comparisons"]] == ["weak", "half"]
    assert cli.main(["compare", str(new)]) == 2
    assert "至少要兩份" in capsys.readouterr().err
    assert cli.main(["compare", str(new), str(tmp_path / "nope")]) == 2
    assert "讀不到" in capsys.readouterr().err


def with_pilot(path: Path, config: dict | None, parallel: list[int] | None = None, label: str = "p：m", **pilot) -> Path:
    """把 fake_eval 寫的 eval.json 換成 LLM 駕駛跑出來的樣子。"""
    data = json.loads((path / "eval.json").read_text(encoding="utf-8"))
    data["pilot"] = {"name": "p", "label": label, "config": config, **pilot}
    data["decisions"] = {"points": 9, "legal_rate": 1.0, "retry_rate": 0.0, "fallback_rate": 0.0,
                         "seconds": {"mean": 30.0}, "cost": {"total": 0.0}}
    if parallel is not None:
        data["parallel"] = parallel
    (path / "eval.json").write_text(json.dumps(data), encoding="utf-8")
    return path


OPENAI = {"id": "a", "name": "a", "backend": "openai", "model": "m", "effort": "medium", "num_ctx": 16384, "timeout": 300,
          "ollama_host": "http://127.0.0.1:11434", "base_url": "http://127.0.0.1:8000/v1", "instructions": "",
          "stops": "minimal"}


@feature("cli.compare")
def test_settings_diff_lists_only_what_matters():
    def diff(b: dict, a: dict = OPENAI, **pilot_b):
        out = settings_diff({"pilot": {"config": a}}, {"pilot": {"config": b, **pilot_b}})
        return out if out is None else {d["field"]: (d["a"], d["b"]) for d in out}

    # 名字、這個後端用不到的欄位、只影響存檔的欄位不列；沒有 prompt_version 的舊結果等於第 1 版
    assert diff(dict(OPENAI, id="b", name="b", num_ctx=8192, keep_prompts=True,
                     prompt_version="deckanvil-prompt/1")) == {}
    assert diff(dict(OPENAI, temperature=0, stops="full", prompt_version="deckanvil-prompt/2")) == {
        "stops": ("minimal", "full"), "prompt_version": ("deckanvil-prompt/1", "deckanvil-prompt/2"),
        "temperature": (None, 0)}
    assert diff(dict(OPENAI, hide_opponent=True)) == {"hide_opponent": (None, True)}
    # 後端不同：各自才有的欄位（伺服器位址、取樣參數）不列
    assert diff(dict(OPENAI, backend="claude", model="c", base_url="http://x/v1")) == {
        "backend": ("openai", "claude"), "model": ("m", "c")}
    assert diff(None) is None  # Forge AI 沒有駕駛設定
    assert diff(OPENAI, server_models=[{"root": "/m"}]) == {}  # 有一邊沒記模型資訊，看不出來


@feature("cli.compare")
def test_cli_compare_shows_settings_and_parallel(tmp_path, capsys):
    """標籤一樣、設定不同的兩份結果：印得出哪一份是哪一份、差在哪裡。"""
    games = {("decks/a.txt", 0, g): "win" for g in range(3)}

    def side(name: str, config: dict | None, parallel=None) -> str:
        return str(with_pilot(fake_eval(tmp_path / name, games), config, parallel))

    def run(*paths: str) -> str:
        assert cli.main(["compare", *paths]) == 0
        return capsys.readouterr().out

    a = side("a", dict(OPENAI, temperature=0.7), [4])
    text = run(a, side("b", OPENAI, [1]))
    assert f"A：p：m（{a}）" in text and "temperature：A 0.7；B 沒設定（用伺服器的預設）" in text
    assert "平行數不同（A 平行 4 局、B 平行 1 局）" in text
    assert "隱藏對手資訊：A 沒開；B 有開" in run(a, side("h", dict(OPENAI, temperature=0.7, hide_opponent=True), [4]))
    same = run(a, side("c", dict(OPENAI, temperature=0.7), [4]))
    assert "駕駛設定不同" not in same and "平行數" not in same
    assert "有一邊沒有記錄平行數" in run(a, side("d", OPENAI))  # 舊的 eval.json
    assert "中途改過平行數" in run(side("e", OPENAI, [4, 2]), side("f", OPENAI, [4, 2]))
    forge = str(fake_eval(tmp_path / "forge", games))  # Forge AI 沒有設定也沒有秒數
    text = run(a, forge)
    assert "駕駛設定不同" not in text and "平行數" not in text


@feature("cli.compare", "pilot.pass")
def test_compare_real_eval_results(proj):
    """接到真的評測結果：同一份評測組用 Forge AI 和 pass 駕駛各跑一次再比（假 Forge 的勝負只看局號，所以一樣）。"""
    root, env = proj
    bench = write_bench(root, decks=["decks/red.txt"], games=4)
    (root / "pass.json").write_text('{"backend": "pass"}', encoding="utf-8")
    go(root, env, bench, "forge")
    weak = go(root, env, bench, "pass.json", name="pass")
    assert weak["pilot"]["label"] == "pass（什麼都不做）" and weak["decisions"]["legal_rate"] == 1.0
    data = compare_all(root / "results" / "eval-bench-forge", [root / "results" / "eval-bench-pass"])
    c = data["comparisons"][0]
    assert c["paired"] == 8 and c["score"]["diff"] == 0.0 and c["a"]["name"] == "forge" and c["b"]["name"] == "pass"
    assert c["a"]["decisions"] is None and c["b"]["decisions"]["legal_rate"] == 1.0


@feature("pilot.pass")
def test_pass_pilot_answers():
    b = PassBackend()
    actions = [{"id": "a1", "kind": "land"}, {"id": "pass"}]
    assert b.decide({"kind": "priority", "actions": actions}).answer == {"action": "pass"}
    assert b.decide({"kind": "mulligan"}).answer == {"keep": True}
    assert b.decide({"kind": "attack"}).answer == {"attacks": []}
    assert b.decide({"kind": "block"}).answer == {"blocks": []}
    assert b.decide({"kind": "tuck"}).answer["delegate"] is True  # 選牌放牌庫底交給 Forge AI
    assert b.decide({"kind": "priority", "actions": [{"id": "a1"}]}).answer["delegate"] is True


@feature("pilot.pass")
def test_pass_pilot_in_job_files(proj):
    root, _ = proj
    job = load_job(write_job(root, games=1, pairings=[{"decks": ["decks/red.txt", "decks/blue.txt"],
                                                       "pilots": ["policy:weak", "forge"]}],
                             policies={"weak": {"backend": "pass", "stops": "full"}}), root)
    profile = job.groups[0].profiles[0]
    assert profile == {"id": "weak", "name": "weak", "backend": "pass", "stops": "full"}
    assert pilot_name(profile) == "weak（什麼都不做）"
