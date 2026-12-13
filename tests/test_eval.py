"""評測指令 deckanvil eval（需求 E1）：評測組格式、受測駕駛、指標、換駕駛跑格式一樣、中斷後續跑。

不開 Java：跟 test_rollout.py 一樣用 fake_rollout.FakeRecorder 代替 Forge 行程。LLM 駕駛換成固定回答的假後端
（每次嘗試 1.5 秒、0.01 美元），Forge 的判定照 FakeRecorder.statuses。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deckanvil import cli, evaluate, rollout, schemas
from deckanvil.evaluate import decision_metrics, load_bench, load_pilot, out_dir, run_eval
from deckanvil.compare import compare_all
from deckanvil.pilot import openai_compat, prompt
from deckanvil.pilot.backends import Backend, Decision
from deckanvil.rollout import JobError
from deckanvil.scryfall import CardDB
from deckanvil.viewer.runs import list_runs
from fake_rollout import FakeRecorder
from featuremark import feature

from test_rollout import proj  # noqa: F401 — 同一個假專案（牌組 red／blue／green、假 Forge）


class Student(Backend):
    """固定回答「讓過」的假 LLM 駕駛；第 2 局放棄（交給 Forge AI），像模型格式錯或連線斷掉。"""

    name = "openai"
    model = "student-7b"

    def __init__(self):
        self.game = None

    def start_game(self, hello):
        self.game = hello.get("game")

    def decide(self, req):
        if self.game == 2:
            return Decision({"delegate": True, "reason": "格式錯"}, error="格式錯")
        return Decision({"action": "pass"}, reason="先讓過", seconds=1.5, cost=0.01,
                        usage={"input_tokens": 100, "output_tokens": 20})


def plan(g: int, seat: int) -> list[str]:
    """第 1、4 局不合法一次、重問後合法；第 5 局重問後還是不合法（交給 Forge AI）。"""
    return ["retry", "ok"] if g % 3 == 1 else ["retry", "fallback"] if g == 5 else ["ok"]


def write_bench(root: Path, name: str = "bench", **kw) -> Path:
    bench = {"schema": "deckanvil-bench/1", "decks": ["decks/red.txt", "decks/green.txt"],
             "opponents": ["decks/blue.txt"], "games": 6, "seed": 11}
    bench.update(kw)
    path = root / f"{name}.json"
    path.write_text(json.dumps(bench), encoding="utf-8")
    return path


def write_policy(root: Path, **kw) -> Path:
    path = root / "student.json"
    path.write_text(json.dumps({"backend": "openai", "base_url": "http://127.0.0.1:8000/v1", "model": "student-7b",
                                **kw}), encoding="utf-8")
    return path


@pytest.fixture
def student(monkeypatch):
    monkeypatch.setattr(rollout, "make_backend", lambda profile: Student())
    FakeRecorder.statuses = plan


def go(root, env, bench_path: Path, pilot: str, name: str | None = None, **kw) -> dict:
    return run_eval(load_bench(bench_path, root), load_pilot(pilot, root, name), env, db=CardDB(root / "cards.json"),
                    cache_dir=root / "cache", root=root, log=lambda *a: None, parallel=kw.pop("parallel", 4), **kw)


def shape(x):
    """JSON 的結構（鍵和型別，不看值）：比較兩份 eval.json 格式一不一樣。"""
    if isinstance(x, dict):
        return {k: shape(v) for k, v in x.items()}
    if isinstance(x, list):
        return [shape(x[0])] if x else []
    return "value"


@feature("cli.eval")
def test_forge_and_llm_pilots_give_the_same_format(proj, student):
    """完成條件：同一份評測組換不同駕駛跑，eval.json 格式完全一樣，可以直接比較。"""
    root, env = proj
    bench = write_bench(root)
    base = go(root, env, bench, "forge")
    llm = go(root, env, bench, str(write_policy(root)))
    assert out_dir(load_bench(bench, root), load_pilot("forge", root), root) == root / "results" / "eval-bench-forge"
    assert (root / "results" / "eval-bench-student-7b" / "eval.json").is_file()  # 沒給 --name 就用模型名稱
    on_disk = json.loads((root / "results" / "eval-bench-forge" / "eval.json").read_text(encoding="utf-8"))
    assert on_disk == base and base["schema"] == "deckanvil-eval/1"

    # 格式一樣：Forge AI 沒有 LLM 決策，那些欄位是 null，鍵都還在
    assert base["decisions"] is None and base["pilot"]["config"] is None
    nulls = dict(base, decisions=llm["decisions"], pilot=dict(base["pilot"], config=llm["pilot"]["config"]),
                 games=[dict(g, decisions=1, fallbacks=0, seconds=1.0, cost=0.0) for g in base["games"]])
    assert shape(nulls) == shape(llm)

    # 勝負：假 Forge 的局號 0～5 是 座位 0 勝、座位 1 勝、平、座位 1 勝、座位 0 勝、平，受測方坐兩邊各一次
    for data in (base, llm):
        assert data["status"] == "done" and data["games_done"] == data["games_total"] == 24
        assert {k: data["result"][k] for k in ("games", "wins", "losses", "draws", "win_rate")} == \
            {"games": 24, "wins": 8, "losses": 8, "draws": 8, "win_rate": 0.5}
        lo, hi = data["result"]["ci95"]
        assert lo < 0.5 < hi
        assert [p["deck"] for p in data["pairings"]] == ["decks/red.txt", "decks/green.txt"]
        assert data["pairings"][0]["deck_name"] == "Red" and data["pairings"][0]["opponent_name"] == "Blue"
        assert data["by_seat"]["0"]["wins"] == data["by_seat"]["1"]["wins"] == 4
        # 每一局對得起來：（受測牌組、對手、座位、局號），給 E2 的配對比較用
        keys = [(g["deck"], g["opponent"], g["seat"], g["game"]) for g in data["games"]]
        assert len(set(keys)) == 24
    assert [(g["deck"], g["seat"], g["game"], g["result"]) for g in base["games"]] == \
        [(g["deck"], g["seat"], g["game"], g["result"]) for g in llm["games"]]  # 同一個種子同一批牌局

    d = llm["decisions"]
    # 每組 6 局各 1 個決策點；第 1、4 局重問一次後合法、第 5 局重問後還是不合法、第 2 局模型放棄
    assert d["points"] == 24 and d["attempts"] == 36 and d["answered"] == 32 and d["accepted"] == 16
    assert d["legal_rate"] == 0.5 and d["retry_rate"] == 0.5 and d["fallback_rate"] == pytest.approx(0.3333)
    assert d["fallbacks"] == {"illegal": 4, "gave_up": 4}
    # 每個決策點的秒數（重問的兩次加起來）：放棄 0、合法 1.5、重問過 3.0 → 每組 0、1.5、1.5、3、3、3
    assert d["seconds"] == {"total": 48.0, "mean": 2.0, "median": 2.25, "p90": 3.0}
    assert d["cost"]["total"] == 0.32 and d["cost"]["per_game"] == pytest.approx(0.32 / 24, abs=1e-4)
    assert d["tokens"] == {"input_tokens": 3200, "output_tokens": 640}
    assert d["by_kind"]["priority"]["points"] == 24
    g5 = next(g for g in llm["games"] if g["game"] == 5 and g["seat"] == 0 and g["deck"] == "decks/red.txt")
    assert g5["decisions"] == 1 and g5["fallbacks"] == 1 and g5["seconds"] == 3.0
    assert llm["pilot"]["name"] == "student-7b" and llm["pilot"]["config"]["model"] == "student-7b"
    assert llm["pilot"]["label"] == "student-7b：student-7b"  # 網頁和 run.json 顯示的駕駛名稱用評測的名字
    assert llm["bench"]["seed"] == 11 and llm["bench"]["decks"][0]["sha1"]


@feature("cli.eval")
def test_resume_after_crash_and_refuse_changed_pilot(proj, student):
    root, env = proj
    bench = write_bench(root, decks=["decks/red.txt"])
    policy = str(write_policy(root))
    FakeRecorder.stop_after = 5  # 打到第 6 局當機
    first = go(root, env, bench, policy)
    assert first["status"] == "incomplete" and first["games_done"] == 5 and first["games_total"] == 12
    on_disk = json.loads((root / "results" / "eval-bench-student-7b" / "eval.json").read_text(encoding="utf-8"))
    assert on_disk["games_done"] == 5  # 沒打完也先算好已經打完的局
    assert on_disk["decisions"]["points"] == 5  # 當機那局的決策不算

    FakeRecorder.stop_after = None
    second = go(root, env, bench, policy)
    assert second["status"] == "done" and second["games_done"] == 12 and second["decisions"]["points"] == 12

    FakeRecorder.started.clear()
    again = go(root, env, bench, policy)  # 都打完了：不開 Forge，只重算
    assert FakeRecorder.started == [] and again["result"] == second["result"]
    fewer = go(root, env, write_bench(root, decks=["decks/red.txt"], games=4), policy)  # 局數改小：只算前 4 局
    assert FakeRecorder.started == [] and fewer["games_done"] == 8 and fewer["decisions"]["points"] == 8
    assert {g["game"] for g in fewer["games"]} == {0, 1, 2, 3}
    write_bench(root, decks=["decks/red.txt"])

    # 同一個模型換設定：資料夾一樣，要用 --name 分開
    write_policy(root, stops="full")
    with pytest.raises(JobError, match="--name"):
        go(root, env, bench, policy)
    other = go(root, env, bench, policy, name="student-full")
    assert other["status"] == "done" and other["pilot"]["config"]["stops"] == "full"


@feature("cli.eval", "cli.compare", "pilot.sampling")
def test_same_model_with_and_without_thinking(proj, monkeypatch, capsys):
    """A3 待補的完成條件：同一個模型開、關思考各跑一次評測組，兩份 eval.json 的駕駛設定不一樣，compare 標出差在哪裡。"""
    root, env = proj
    monkeypatch.chdir(root)
    seen = []

    def chat(url, body, timeout):
        seen.append(body)
        return {"choices": [{"message": {"content": json.dumps({"action": "pass"})}}]}, False

    monkeypatch.setattr(openai_compat, "chat", chat)
    server = {"root": "/models/a", "max_model_len": 16384}
    monkeypatch.setattr(openai_compat, "list_models", lambda url: {"ok": True, "models": [{"id": "student-7b", **server}]})
    bench = write_bench(root, decks=["decks/red.txt"], games=2)
    for name, on, parallel in (("think", True, 4), ("nothink", False, 2)):
        policy = write_policy(root, chat_template_kwargs={"enable_thinking": on})
        seen.clear()
        data = go(root, env, bench, str(policy), name=name, parallel=parallel)
        assert data["pilot"]["config"]["chat_template_kwargs"] == {"enable_thinking": on}
        assert data["pilot"]["server_models"] == [server] and data["parallel"] == [parallel]
        assert seen and all(b["chat_template_kwargs"] == {"enable_thinking": on} for b in seen)
        server = {"root": "/models/b", "max_model_len": 16384}  # 同一個名稱，換了模型檔
    data = compare_all(root / "results" / "eval-bench-think", [root / "results" / "eval-bench-nothink"])
    assert data["comparisons"][0]["settings_diff"] == [
        {"field": "chat_template_kwargs", "a": {"enable_thinking": True}, "b": {"enable_thinking": False}},
        {"field": "server_model.root", "a": "/models/a", "b": "/models/b"}]
    assert cli.main(["compare", "results/eval-bench-think", "results/eval-bench-nothink"]) == 0
    text = capsys.readouterr().out
    assert 'chat_template_kwargs：A {"enable_thinking": true}；B {"enable_thinking": false}' in text
    assert "平行數不同（A 平行 4 局、B 平行 2 局）" in text and "不能直接比" in text

    # 打完後再執行一次（-p 用預設的 1）只重算，平行數還是打那些局時的
    assert go(root, env, bench, str(policy), name="nothink", parallel=1)["parallel"] == [2]


@feature("pilot.sampling")
def test_eval_notices_the_server_model_changed_halfway(proj, monkeypatch, capsys):
    root, env = proj
    monkeypatch.chdir(root)
    monkeypatch.setattr(openai_compat, "chat", lambda *a: (
        {"choices": [{"message": {"content": json.dumps({"action": "pass"})}}]}, False))
    info = {"id": "student-7b", "root": "/models/a"}
    monkeypatch.setattr(openai_compat, "list_models", lambda url: {"ok": True, "models": [dict(info)]})
    write_bench(root, decks=["decks/red.txt"], games=4)
    write_policy(root)
    argv = ["eval", "bench.json", "--pilot", "student.json", "--forge-dir", str(env.forge_dir), "--user-dir",
            str(env.user_dir)]
    FakeRecorder.stop_after = 3
    assert cli.main(argv) == 1 and "中途換過" not in capsys.readouterr().out
    FakeRecorder.reset()
    info["root"] = "/models/b"
    assert cli.main(argv) == 0 and "中途換過伺服器上的模型" in capsys.readouterr().out
    data = json.loads((root / "results" / "eval-bench-student-7b" / "eval.json").read_text(encoding="utf-8"))
    assert data["pilot"]["server_models"] == [{"root": "/models/a"}, {"root": "/models/b"}]


@feature("pilot.prompt_version")
def test_eval_keeps_the_prompt_version_the_games_used(proj, student, monkeypatch):
    """eval.json 記的是打那些局時的 prompt 版本；prompt.py 升版後重算也不會變。"""
    root, env = proj
    bench, policy = write_bench(root, decks=["decks/red.txt"], games=1), str(write_policy(root))
    assert go(root, env, bench, policy)["pilot"]["config"]["prompt_version"] == schemas.PROMPT
    monkeypatch.setattr(prompt, "VERSION", "deckanvil-prompt/99")
    assert go(root, env, bench, policy)["pilot"]["config"]["prompt_version"] == schemas.PROMPT


@feature("cli.eval")
def test_bench_stops_override_the_pilot_setting(proj, student):
    root, env = proj
    data = go(root, env, write_bench(root, decks=["decks/red.txt"], games=1, stops="standard"),
              str(write_policy(root, stops="full")))
    assert data["pilot"]["config"]["stops"] == "standard" and data["bench"]["stops"] == "standard"


@pytest.mark.parametrize("change, message", [
    ({"schema": "deckanvil-job/1"}, "schema 要是 deckanvil-bench/1"),
    ({"seed": None}, "一定要寫 seed"),
    ({"games": 0}, "games 要是 1 以上"),
    ({"pilots": ["forge", "forge"]}, "不認得的欄位：pilots"),
    ({"decks": []}, "decks 要是至少一個"),
    ({"decks": ["decks/nope.txt"]}, "找不到牌表 decks/nope.txt"),
    ({"opponents": ["decks/blue.txt", "decks/blue.txt"]}, "opponents 有重複"),
    ({"stops": "loud"}, "stops 要是"),
    ({"swap_seats": "yes"}, "swap_seats 要是 true 或 false"),
    ({"timeout": 5}, "timeout 要是 10 以上"),
])
@feature("cli.eval")
def test_bench_validation(proj, change, message):
    root, _ = proj
    bench = {"schema": "deckanvil-bench/1", "decks": ["decks/red.txt"], "opponents": ["decks/blue.txt"],
             "games": 2, "seed": 1, **change}
    bench = {k: v for k, v in bench.items() if v is not None}
    path = root / "b.json"
    path.write_text(json.dumps(bench), encoding="utf-8")
    with pytest.raises(JobError, match=message):
        load_bench(path, root)


@feature("cli.eval")
def test_pilot_specs(proj):
    root, _ = proj
    assert load_pilot("forge", root).job_pilot == "forge"
    web = load_pilot("profile:claude-sonnet", root)  # 網頁「設定」的預設 LLM 設定
    assert web.job_pilot == "profile:claude-sonnet" and web.profile["backend"] == "claude"
    assert web.name == web.profile["model"]
    f = load_pilot(str(write_policy(root)), root, name="mine")
    assert f.name == "mine" and f.job_pilot == "policy:mine" and f.policies["mine"]["model"] == "student-7b"
    (root / "flow.json").write_text('{"backend": "forge"}', encoding="utf-8")
    assert load_pilot("flow.json", root).name == "forge-backend"  # 相對路徑從專案算起；沒有模型時用後端名稱
    with pytest.raises(JobError, match="找不到 LLM 設定"):
        load_pilot("profile:nope", root)
    with pytest.raises(JobError, match="--pilot 要是"):
        load_pilot("nope.json", root)
    (root / "bad.json").write_text('{"backend": "openai"}', encoding="utf-8")
    with pytest.raises(JobError, match="沒有選模型"):
        load_pilot("bad.json", root)


@feature("cli.eval")
def test_decision_metrics_without_decisions():
    d = decision_metrics([], 3)
    assert d["cost"]["total"] == 0.0 and isinstance(d["cost"]["total"], float)
    assert d["points"] == 0 and d["legal_rate"] is None and d["seconds"]["mean"] is None and d["per_game"] == 0


@feature("cli.eval", "results.rollout")
def test_eval_groups_show_in_results_list(proj):
    root, env = proj
    go(root, env, write_bench(root, decks=["decks/red.txt"], games=2), "forge")
    ids = {r["id"] for r in list_runs(root / "results")}
    assert ids == {"eval-bench-forge~m01", "eval-bench-forge~m01-swap"}


@feature("cli.eval")
def test_cli_eval(proj, student, monkeypatch, capsys):
    root, env = proj
    monkeypatch.chdir(root)
    write_bench(root, games=3)
    write_policy(root)
    base = ["--forge-dir", str(env.forge_dir), "--user-dir", str(env.user_dir), "-p", "2"]
    assert cli.main(["eval", "bench.json", "--pilot", "student.json", *base]) == 0
    text = capsys.readouterr().out
    assert "評測組 bench，受測駕駛 student-7b" in text and "合計" in text and "95% 信賴區間" in text
    assert "合法率" in text and "退回 Forge AI" in text and "eval-bench-student-7b" in text
    assert cli.main(["eval", "bench.json", "--pilot", "forge", *base]) == 0
    text = capsys.readouterr().out
    assert "合計" in text and "合法率" not in text  # Forge AI 沒有 LLM 決策
    assert cli.main(["eval", "bench.json", "--pilot", "profile:nope", *base]) == 2
    assert "找不到 LLM 設定" in capsys.readouterr().err


@feature("cli.eval")
def test_results_dir_keeps_everything_out_of_results(proj, student, monkeypatch, capsys, tmp_path):
    """--results-dir：結果全部寫到別的專案；打到一半把資料夾搬走，指到新位置也能接著跑。"""
    root, env = proj
    monkeypatch.chdir(root)
    write_bench(root, games=3)
    write_policy(root)
    run = lambda where, *more: cli.main(["eval", "bench.json", "--pilot", "student.json", "--results-dir", str(where),  # noqa: E731
                                         "--forge-dir", str(env.forge_dir), "--user-dir", str(env.user_dir), *more])
    FakeRecorder.stop_after = 5
    first = tmp_path / "llm" / "results"
    run(first)
    partial = json.loads((first / "eval-bench-student-7b" / "eval.json").read_text(encoding="utf-8"))
    assert partial["status"] == "incomplete" and partial["games_done"] == 5
    FakeRecorder.stop_after = None
    moved = first.rename(tmp_path / "moved")
    capsys.readouterr()
    assert run(moved) == 0
    assert str(moved) in capsys.readouterr().out
    data = json.loads((moved / "eval-bench-student-7b" / "eval.json").read_text(encoding="utf-8"))
    assert data["status"] == "done" and data["games_done"] == data["games_total"] == 12
    assert data["games"][:5] == partial["games"][:5]
    run(moved, "--check")
    assert len(list(moved.glob("check-bench-student-7b-*"))) == 1
    assert not (root / "results").exists() and not first.exists()


@feature("cli.eval")
def test_example_bench_is_valid():
    """repo 附的範例評測組用的是 repo 裡的範例牌組，要一直能讀。"""
    repo = Path(__file__).resolve().parents[1]
    bench = load_bench(repo / "benches" / "example.json", repo)
    assert bench.name == "example" and bench.seed and bench.decks == ["decks/example-mono-red.txt"]
    job = evaluate.bench_job(bench, load_pilot("forge", repo), repo)
    assert [g.id for g in job.groups] == ["m01", "m01-swap"] and job.out == repo / "results" / "eval-example-forge"


@feature("cli.eval")
def test_ctrl_c_still_writes_eval_json(proj, monkeypatch):
    """Ctrl+C 時批次指令往上丟 KeyboardInterrupt；丟出去之前先把打完的局算進 eval.json。"""
    root, env = proj
    real = evaluate.run_rollout

    def interrupted(*a, **kw):
        real(*a, **kw)
        raise KeyboardInterrupt

    monkeypatch.setattr(evaluate, "run_rollout", interrupted)
    with pytest.raises(KeyboardInterrupt):
        go(root, env, write_bench(root, decks=["decks/red.txt"], games=2), "forge")
    data = json.loads((root / "results" / "eval-bench-forge" / "eval.json").read_text(encoding="utf-8"))
    assert data["games_done"] == 4 and data["result"]["games"] == 4
