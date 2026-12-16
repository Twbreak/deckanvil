"""deckanvil eval --check（正式評測開跑前每副牌先打一局）和評測進行中逐副的警告。

不開 Java、不呼叫 LLM：Forge 用 fake_rollout.FakeRecorder 代替（每副牌的題目照 FakeRecorder.questions），
LLM 駕駛換成固定選第一張牌的假後端。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deckanvil import cli, evaluate, preflight, rollout
from deckanvil.evaluate import deck_warnings, load_bench, load_pilot, too_many_fallbacks
from deckanvil.pilot.backends import Backend, Decision
from deckanvil.pilot.sample import SAMPLE_REQUEST
from deckanvil.rollout import JobError
from deckanvil.viewer.runs import list_runs
from fake_rollout import FakeRecorder
from featuremark import feature

from test_eval import go, write_bench, write_policy
from test_rollout import proj  # noqa: F401 — 同一個假專案（牌組 red／blue／green、假 Forge）

OK = (["ok"], {})
REFUSED = (["retry", "fallback"], {})  # 選了 Lightning Strike，重問還是不行，交給 Forge AI


class Caster(Backend):
    """每題都打清單上的第一張牌（Lightning Strike）；被退回時再選一次，give_in 是 True 時改成讓過。"""

    name = "openai"
    model = "student-7b"
    give_in = False

    def decide(self, req):
        if req.get("broken"):  # 模擬連線斷掉
            return Decision({"delegate": True, "reason": "連不上"}, error="連不上")
        return Decision({"action": "pass" if req["attempt"] > 1 and self.give_in else req["actions"][0]["id"]})


@pytest.fixture
def check(proj, monkeypatch, capsys):
    """check(題目, 指令多加的參數) → (結束代碼, stdout)。題目：牌組檔名 → 那副牌每一局要問的題目；沒寫的是 10 題都正常。"""
    root, env = proj
    monkeypatch.chdir(root)
    monkeypatch.setattr(rollout, "make_backend", lambda profile: Caster())
    monkeypatch.setattr(Caster, "give_in", False)
    write_bench(root)  # red、green 對 blue，每組 6 局、雙方各坐一次
    write_policy(root)

    def run(questions: dict, *extra: str, pilot: str = "student.json") -> tuple[int, str]:
        FakeRecorder.questions = lambda deck, game: questions.get(deck, [OK] * 10)
        code = cli.main(["eval", "bench.json", "--pilot", pilot, "--forge-dir", str(env.forge_dir),
                         "--user-dir", str(env.user_dir), *extra])
        text = capsys.readouterr()
        return code, text.out + text.err

    return run


def warned(text: str) -> list[str]:
    """印了警告的牌組（一打完先印一次、最後再列一次，這裡合起來）。"""
    return sorted({line.split("：")[1].split(" ")[0] for line in text.splitlines() if line.startswith("警告：")})


@feature("cli.eval_check")
def test_check_names_the_bad_deck_even_when_the_average_looks_fine(proj, check):
    """完成條件：一副牌一直被退回、另一副正常，檢查指出是哪一副並以非 0 結束。

    正常那副的題目多，全部平均只有 0.9%，低於門檻；所以一定是逐副判斷的。"""
    root, _ = proj
    code, text = check({"red": [OK] * 200, "green": [OK] * 18 + [REFUSED] * 2}, "--check")
    assert code == 1 and warned(text) == ["Green"]
    assert not too_many_fallbacks(220, 2)
    assert "Green：20 個決策裡有 2 個退回 Forge AI（10.0%，超過 2%）；選了卻沒打出來：Lightning Strike 2 次" in text
    assert "2 副裡有 1 副有問題，先處理再開始正式評測：Green" in text
    table = {line.split()[0]: line.split()[1:] for line in text.splitlines() if line.startswith(("Red ", "Green "))
             and "選了" not in line}
    #                        對手   決策   合法率    重問率   退回     Forge 決定細節 選了沒打出來
    assert table["Red"] == ["Blue", "200", "100.0%", "0.0%", "0.0%", "0", "0", "正常"]
    assert table["Green"] == ["Blue", "20", "81.8%", "10.0%", "10.0%", "0", "2", "有問題"]

    # 每副牌只打 1 局，結果跟正式評測分開，網頁的結果列表看得到、可以回放
    [folder] = [p for p in (root / "results").iterdir()]
    assert folder.name.startswith("check-bench-student-7b-")
    assert {(r["id"], r["game_count"]) for r in list_runs(root / "results")} == \
        {(f"{folder.name}~m01", 1), (f"{folder.name}~m02", 1)}


@feature("cli.eval_check")
def test_check_passes_when_every_deck_is_fine(check):
    """偶爾一次逾時或格式錯不算有問題。"""
    code, text = check({"green": [OK] * 19 + [(["ok"], {"broken": True})]}, "--check")
    assert code == 0 and warned(text) == [] and "2 副都正常，可以開始正式評測" in text


@feature("cli.eval_check")
def test_a_bad_deck_is_printed_as_soon_as_its_game_ends(proj, check):
    """一局可能要四十分鐘：有問題的那副一打完就先印，不用等其他牌組，想停可以馬上停。"""
    root, _ = proj
    write_bench(root, decks=["decks/green.txt", "decks/red.txt"])
    code, text = check({"green": [REFUSED] * 5}, "--check")
    early, summary = text.split("[m02] ")  # 第二副打完
    assert code == 1 and warned(early) == ["Green"] and warned(summary) == ["Green"]


DETAILS = copy.deepcopy(SAMPLE_REQUEST["actions"])
DETAILS[1]["forge_decides_details"] = True
FAILED = "（系統）上一個動作（Lightning Strike deals 3 damage to any target.）沒有成功執行，Forge 已退回費用"


@feature("cli.eval_check")
@pytest.mark.parametrize("bad, give_in, message", [
    # 被退回之後改成讓過：沒有退回 Forge AI，但想打的牌沒打出來
    ([(["retry", "ok"], {})] * 2 + [OK] * 98, True, "選了卻沒打出來：Lightning Strike 2 次"),
    # 通過檢查、施放時卻失敗：status 是 ok，下一題的 recent 才看得到
    ([OK] + [(["ok"], {"recent": [FAILED]})] * 2 + [OK] * 97, False, "選了卻沒打出來：Lightning Strike 2 次"),
    ([(["ok"], {"actions": DETAILS})] * 6 + [OK] * 94, False,
     "6 題的選項有「Forge 決定細節」的牌（6.0%，超過 5%），Forge AI 覺得不划算就會擋掉：Monastery Swiftspear"),
    ([(["ok"], {"broken": True})] * 5, False, "5 個決策裡有 5 個退回 Forge AI（100.0%"),
    ([], False, "駕駛一題都沒有被問到"),
])
def test_every_kind_of_problem_is_reported(check, monkeypatch, bad, give_in, message):
    monkeypatch.setattr(Caster, "give_in", give_in)
    code, text = check({"green": bad}, "--check")
    assert code == 1 and warned(text) == ["Green"] and message in text


@feature("cli.eval_check")
def test_not_a_problem(check, monkeypatch):
    """重問後打出同一張牌不算沒打出來；Forge 決定細節的題目不到 5% 也不算。"""
    code, text = check({"green": [(["retry", "ok"], {})] * 5 + [(["ok"], {"actions": DETAILS})] * 5 + [OK] * 90}, "--check")
    assert code == 0 and "沒打出來的牌" not in text


@feature("cli.eval_check")
def test_a_game_that_did_not_finish_is_a_problem(check):
    FakeRecorder.stop_after = 1
    code, text = check({}, "--check")
    assert code == 1 and warned(text) == ["Green"] and "這一局沒打完" in text


@feature("cli.eval_check")
def test_check_is_separate_from_the_real_run_and_always_starts_over(proj, check, monkeypatch):
    """正式評測打到一半時檢查：正式的結果一個檔案都沒變，之後接著跑。再檢查一次會重打，不會拿上次的結果。"""
    root, _ = proj
    FakeRecorder.stop_after = 5
    assert check({})[0] == 1
    FakeRecorder.stop_after = None
    real = root / "results" / "eval-bench-student-7b"

    def files():
        return {p: p.read_bytes() for p in real.rglob("*") if p.is_file()}

    before = files()
    for minute, bad, want in ((1, [REFUSED] * 5, 1), (2, [OK] * 5, 0)):  # 第一次有問題，「改好」之後再檢查
        clock = SimpleNamespace(now=lambda: evaluate.dt.datetime(2026, 12, 14, 9, minute))
        monkeypatch.setattr(preflight, "dt", SimpleNamespace(datetime=clock))
        assert check({"green": bad}, "--check")[0] == want
    assert files() == before
    assert sorted(p.name for p in (root / "results").iterdir()) == [
        "check-bench-student-7b-20261214-090100", "check-bench-student-7b-20261214-090200", "eval-bench-student-7b"]
    FakeRecorder.started.clear()
    code, text = check({})
    assert code == 0 and "上次已經打完 5 局，這次打剩下的 19 局" in text


@feature("cli.eval_check")
def test_check_games(proj):
    """每副受測牌組一組、一局；對手有同一副牌就打內戰，沒有就輪流挑。停點和逾時照評測組。"""
    root, _ = proj
    pilot = load_pilot(str(write_policy(root)), root)
    bench = load_bench(write_bench(root, opponents=["decks/blue.txt", "decks/green.txt"], stops="full", timeout=900), root)
    job = preflight.check_job(bench, pilot, root)
    assert [tuple(d.stem for d in g.decks) for g in job.groups] == [("red", "blue"), ("green", "green")]
    assert [g.pilots for g in job.groups] == [("policy:student-7b", "forge")] * 2
    assert (job.games, job.seed, job.timeout) == (1, 11, 900) and job.groups[0].profiles[0]["stops"] == "full"
    bench = load_bench(write_bench(root, decks=["decks/red.txt", "decks/green.txt"],
                                   opponents=["decks/blue.txt", "decks/red.txt"]), root)
    assert [g.decks[1].stem for g in preflight.check_job(bench, pilot, root).groups] == ["red", "red"]
    (root / "flow.json").write_text('{"backend": "forge"}', encoding="utf-8")
    for spec in ("forge", "flow.json"):  # 每一步本來就是 Forge AI 決定的
        with pytest.raises(JobError, match="沒有東西可以檢查"):
            preflight.check_job(bench, load_pilot(spec, root), root)


@feature("cli.eval_check")
def test_check_refuses_forge_and_handles_ctrl_c(proj, check, monkeypatch):
    root, _ = proj
    code, text = check({}, "--check", pilot="forge")
    assert code == 2 and "沒有東西可以檢查" in text and not (root / "results").exists()

    def interrupted(*a, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(preflight, "run_rollout", interrupted)
    code, text = check({}, "--check")
    assert code == 130 and "從頭檢查" in text


@feature("cli.eval_check")
def test_java_still_reports_failed_casts_with_the_same_words():
    """「施放失敗」只能從 Java 端寫的那一行認出來，那邊改了字這裡要跟著改。"""
    java = Path(__file__).resolve().parents[1] / "src/deckanvil/java/agent-pilot/deckanvil/pilot/PlayerControllerAgent.java"
    [line] = [x for x in java.read_text(encoding="utf-8").splitlines() if '"上一個動作（" + describe(' in x]
    assert preflight.FAILED_CAST in line


# ---- 正式評測進行中的警告 ----

@feature("cli.eval_warnings")
def test_a_bad_deck_is_warned_during_the_run(proj, check):
    """某一副超過門檻就馬上警告一次（不停止），結束時再列一次；全部平均很低也要抓到。"""
    root, _ = proj
    write_bench(root, decks=["decks/green.txt", "decks/red.txt"])
    code, text = check({"red": [OK] * 500, "green": [OK] * 18 + [REFUSED] * 2})
    assert code == 0 and "24／24" in text  # 警告不會讓評測停下來，也不影響結束代碼
    lines = text.splitlines()
    live, final = [i for i, line in enumerate(lines) if line.startswith("警告：")]
    assert "Green 有 10.0% 的決策退回 Forge AI 決定（1 局、20 個決策裡 2 個），超過 2%" in lines[live]
    assert live < next(i for i, line in enumerate(lines) if line.startswith("[m02] "))  # 下一副牌開打之前就看得到
    assert "Green 有 10.0% 的決策退回 Forge AI 決定（12 局、240 個決策裡 24 個）" in lines[final]
    data = json.loads((root / "results" / "eval-bench-student-7b" / "eval.json").read_text(encoding="utf-8"))
    assert data["decisions"]["fallback_rate"] < evaluate.FALLBACK_LIMIT and len(deck_warnings(data)) == 1


@feature("cli.eval_warnings")
def test_warning_counts_games_from_before_a_restart(proj, check):
    """每局 100 題裡 2 題退回是 2%，沒超過；續跑後多一次才超過，前一次打完的局要算進去。"""
    root, env = proj
    write_bench(root, decks=["decks/green.txt"], games=4, swap_seats=False)
    border = [OK] * 98 + [(["ok"], {"broken": True}), (["retry", "fallback"], {})]
    FakeRecorder.stop_after = 3
    code, text = check({"green": border})
    assert code == 1 and warned(text) == []
    FakeRecorder.stop_after = None
    code, text = check({"green": border[1:] + [(["retry", "ok"], {"broken": False}), (["retry", "fallback"], {})]})
    [live] = [line for line in text.splitlines() if line.startswith("警告：") and "評測會繼續跑" in line]
    assert code == 0 and "Green 有 2.2% 的決策退回 Forge AI 決定（4 局、401 個決策裡 9 個）" in live


@feature("cli.eval_warnings")
def test_no_warning_when_forge_ai_decides_by_design(proj, monkeypatch):
    """backend 是 forge 的駕駛（測流程用）每題都交給 Forge AI，不警告。"""
    root, env = proj
    monkeypatch.setattr(evaluate, "DeckWatch", None)  # 用到就會出錯
    (root / "flow.json").write_text('{"backend": "forge"}', encoding="utf-8")
    FakeRecorder.questions = lambda deck, game: [OK] * 5
    data = go(root, env, write_bench(root, games=1), "flow.json")
    assert data["decisions"]["fallback_rate"] == 1 and deck_warnings(data) == []


@feature("cli.eval_warnings")
def test_a_broken_watcher_does_not_stop_the_games(proj, check, monkeypatch):
    """警告是在跟 Forge 通訊的執行緒裡算的，出錯不能把後面的局一起弄停。"""
    def broken(*a):
        raise RuntimeError("壞掉了")

    monkeypatch.setattr(evaluate, "too_many_fallbacks", broken)
    monkeypatch.setattr(evaluate, "deck_warnings", lambda data: [])
    code, text = check({})
    assert code == 0 and "24／24" in text and "檢查第 1 局的決策時出錯：RuntimeError: 壞掉了" in text
