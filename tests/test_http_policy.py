"""外部策略伺服器（需求 A1，docs/policy-server.md）：請求和回應格式、重問和退回、批次和評測、範例伺服器。

策略伺服器是真的 HTTP 伺服器（只聽 127.0.0.1）。單獨測格式時假的 Java 端直接連 bridge，批次和評測用
fake_rollout.FakeRecorder 代替 Forge 行程。
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import fake_rollout
from deckanvil import cli, schemas
from deckanvil.compare import settings_diff
from deckanvil.evaluate import load_pilot
from deckanvil.pilot import manapay, prompt, records
from deckanvil.pilot.backends import ForgeBackend
from deckanvil.pilot.bridge import PilotBridge, run_id
from deckanvil.pilot.http_policy import MAX_NOTES, HttpPolicyBackend
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from deckanvil.rollout import JobError, load_job
from deckanvil.viewer.runs import list_runs
from fake_rollout import FakeRecorder
from featuremark import feature

from test_eval import go as go_eval, write_bench
from test_pilot_records import play, requests
from test_prompt_version import _choice_actions
from test_rollout import go, proj, write_job  # noqa: F401 — proj：假專案（牌組 red／blue／green、假 Forge）

ROOT = Path(__file__).resolve().parents[1]
LANDS = [{"id": i, "name": "Mountain", "colors": "R", "tapped": False} for i in (11, 12, 13)]  # Java 端附在 priority 上的
PASS = {"action": "pass", "reason": "先等等"}


class PolicyServer:
    """可以設定回答的策略伺服器。replies：路徑 → 依序的回答，用完就一直重複最後一個。回答是 dict（200 的 JSON）、
    字串（200 的原文）、整數（HTTP 狀態碼）、"DROP"（不回應就斷線），或 ("SLOW", 秒數)。沒設定的路徑回 404。"""

    def __init__(self, **replies):
        self.replies = {"/" + k: (list(v) if isinstance(v, list) else [v]) for k, v in replies.items()}
        self.got: list[tuple[str, dict]] = []
        lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, body):
                with lock:
                    fake.got.append((self.path, body))
                    left = fake.replies.get(self.path, [404])
                    r = left.pop(0) if len(left) > 1 else left[0]
                if isinstance(r, tuple):
                    time.sleep(r[1])
                    r = PASS
                if r == "DROP":
                    return
                if isinstance(r, int):
                    return self.send_error(r)
                raw = (r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass  # 等太久，對方已經斷線

            def do_GET(self):
                self.answer({})

            def do_POST(self):
                self.answer(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def bodies(self, path: str) -> list[dict]:
        return [b for p, b in self.got if p == path]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def policy():
    made = []

    def make(**replies):
        made.append(PolicyServer(**replies))
        return made[-1]

    yield make
    for s in made:
        s.close()


@pytest.fixture
def example():
    """examples/policy_server.py：永遠選第一個合法動作。"""
    spec = importlib.util.spec_from_file_location("policy_server", ROOT / "examples" / "policy_server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    httpd = mod.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield mod, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def ask(server: PolicyServer, req: dict = SAMPLE_REQUEST, **kw):
    b = HttpPolicyBackend(server.url, **kw)
    b.start_game(dict(SAMPLE_HELLO))
    return b, b.decide(req)


# ---- 格式 ----

@feature("pilot.http_policy")
def test_request_is_exactly_what_the_training_file_has(tmp_path: Path, policy):
    """伺服器收到的 hello、request、memory 跟訓練檔存的一樣：訓練時和對戰時可以用同一段程式組 prompt。"""
    reqs = requests()
    reqs[1]["state"]["opponent"]["graveyard"] = [{"id": 60, "name": "Opt"}]
    s = policy(info={"model": "student-v3", "checkpoint": "step-1200"}, start_game={}, end_game={}, decide=[
        {"action": "a1", "targets": [["p1"]], "reason": "打臉", "notes": "對手只剩 3 點",
         "meta": {"model": "student-v3b", "tokens": 812, "logprobs": [-0.1]}},
        {"delegate": True, "reason": "不確定"},
        {"action": "a2"}])
    out = tmp_path / "rollout-x" / "matches" / "m01-swap"
    backend = HttpPolicyBackend(s.url, timeout=5)
    backend.stops = ["own:MAIN1"]
    answers = play(PilotBridge({0: backend}, out, accept_timeout=5), [reqs, reqs[:1]])
    assert answers[0] == {"type": "answer", "id": 1, "action": "a1", "targets": [["p1"]]}
    assert answers[1]["delegate"] and answers[1]["reason"] == "不確定" and answers[2]["action"] == "a2"

    game = records.read_game(records.record_path(out, 0))
    start, ds = game["starts"][0], game["decisions"]
    got = s.bodies("/decide")
    assert len(got) == 4
    for body, d in zip(got, ds):
        assert body["schema"] == schemas.DECIDE == "deckanvil-decide/1"
        assert (body["run"], body["game"], body["seat"], body["seed"]) == ("rollout-x~m01-swap", 0, 0, None)
        assert body["hello"] == start["hello"] and body["request"] == d["obs"] and body["memory"] == d["memory"]
        assert "retry_reason" not in body
    # 筆記留到下一題（交給 Forge AI 那題沒寫筆記，也留著）；對手秀過的牌包含這一題看得到的。下一局重新開始
    assert [b["memory"]["notes"] for b in got] == ["", "對手只剩 3 點", "對手只剩 3 點", ""]
    assert [b["memory"]["known_cards"] for b in got] == \
        [["Plains", "Island"], ["Plains", "Island", "Opt"], ["Plains", "Island", "Opt"], ["Plains", "Island"]]

    assert start["pilot"] == {"backend": "http", "model": "student-v3", "stops": ["own:MAIN1"], "url": s.url, "timeout": 5,
                              "server_model": {"model": "student-v3", "checkpoint": "step-1200"}}
    # 伺服器回的原文都留著，包括它自己的 meta
    assert json.loads(ds[0]["response"]["content"])["meta"]["logprobs"] == [-0.1]
    assert ds[1]["status"] == "delegated" and ds[1]["error"] is None  # 自己決定交給 Forge AI 不是錯誤
    summary = lines(out / "decisions.jsonl")
    assert {x["backend"] for x in summary} == {"http"}  # 每個決策都看得出來自外部策略
    assert [x["model"] for x in summary] == ["student-v3b", "student-v3", "student-v3", "student-v3"]
    assert summary[0]["usage"] == {"tokens": 812} and summary[0]["reason"] == "打臉"

    assert [b["hello"]["game"] for b in s.bodies("/start_game")] == [0, 1]
    end = s.bodies("/end_game")[0]
    assert end == {"schema": "deckanvil-decide/1", "run": "rollout-x~m01-swap", "game": 0, "seat": 0, "seed": None,
                   "winner": 0, "draw": False, "turns": 7, "timed_out": False}


@feature("pilot.http_policy")
def test_prompt_cannot_be_rebuilt_from_an_external_policy(tmp_path: Path, policy):
    """prompt 是伺服器組的，用 prompt.py 重組出來的不是模型看到的東西，要直接說明，不能悄悄給錯的。"""
    backend = HttpPolicyBackend(policy(decide=PASS).url)
    play(PilotBridge({0: backend}, tmp_path, accept_timeout=5), [[SAMPLE_REQUEST]])
    d = next(records.iter_decisions(tmp_path))
    assert records.prompt_version(d["start"]) is None and "prompt_version" not in d["start"]["pilot"]
    with pytest.raises(ValueError, match="外部策略伺服器"):
        records.rebuild_prompt(d)
    with pytest.raises(ValueError, match="外部策略伺服器"):
        records.rebuild_system(d["start"])
    view = next(records.training_view(tmp_path, 0))
    assert view["pilot"]["backend"] == "http" and view["decisions"][0]["memory"]["known_cards"] == ["Plains", "Island"]


def test_run_id_matches_the_results_list(tmp_path: Path):
    assert run_id(tmp_path / "replay-1") == "replay-1"
    assert run_id(tmp_path / "rollout-x" / "matches" / "m01") == "rollout-x~m01"


@feature("pilot.records")
def test_opponent_cards_are_tracked_for_every_backend(tmp_path: Path):
    """known_cards 每種駕駛都有：拿 Claude、Forge AI 打的紀錄訓練時，欄位跟對戰時一樣。"""
    second = copy.deepcopy(SAMPLE_REQUEST)
    second["state"]["battlefield"]["opponent"] = []  # 之前看過的牌離開了，還是記得
    second["state"]["opponent"]["exile"] = [{"id": 61, "name": "Memory Deluge"}]
    play(PilotBridge({0: ForgeBackend()}, tmp_path, accept_timeout=5), [[SAMPLE_REQUEST, second]])
    assert [d["memory"]["known_cards"] for d in records.iter_decisions(tmp_path)] == \
        [["Plains", "Island"], ["Plains", "Island", "Memory Deluge"]]


@feature("pilot.records")
def test_opponent_cards_counts_only_their_cards():
    obs = {"state": {
        "opponent": {"graveyard": [{"id": 1, "name": "Opt"}], "revealed_hand": [{"id": 2, "name": "Duress"}]},
        "battlefield": {
            "opponent": [{"id": 3, "name": "Island"}, {"id": 4, "name": "Island"}, {"id": 5, "name": "Samurai", "token": True},
                         {"id": 6, "face_down": True}, {"id": 7, "name": "My Bear", "owner": "you"}],
            "you": [{"id": 8, "name": "Mountain"}, {"id": 9, "name": "Stolen Sphinx", "owner": "opponent"}]},
        "stack": [{"source": 10, "name": "Counterspell", "controller": "opponent"},
                  {"source": 5, "name": "Samurai", "controller": "opponent"},  # 衍生物的異能
                  {"source": 7, "name": "My Bear", "controller": "opponent"},  # 對手操控的我方的牌
                  {"source": 11, "name": "Shock", "controller": "you"}]}}
    assert records.opponent_cards(obs) == ["Island", "Stolen Sphinx", "Opt", "Duress", "Counterspell"]
    assert records.opponent_cards({}) == []


# ---- 重問和退回 ----

@feature("pilot.http_policy")
@pytest.mark.parametrize("bad, why", [
    ("{壞掉", "不是 JSON"),
    ({"action": 3}, "action 要是字串"),
    ({"action": "pass", "notes": {"x": 1}}, "notes 要是字串"),
    ({"action": "pass", "notes": "字" * (MAX_NOTES + 1)}, "notes 最多"),
    (500, "伺服器回應 500"),
    ("DROP", "連線中斷|連不到"),
    (("SLOW", 1), "超過 0.3 秒沒有回應"),
])
def test_one_more_try_then_forge_ai(tmp_path: Path, policy, bad, why):
    s = policy(decide=[bad, {"action": "a2", "notes": "好"}])
    _, d = ask(s, timeout=0.3)
    assert d.answer == {"action": "a2", "targets": None} and d.error is None
    assert re.search(why, d.reasked)
    first, second = s.bodies("/decide")
    assert "retry_reason" not in first and second == {**first, "retry_reason": d.reasked}

    b, d = ask(policy(decide=bad), timeout=0.3)
    assert d.answer["delegate"] and re.search(why, d.error) and "2 次" in d.error and d.reasked
    assert b.memory()["notes"] == ""  # 沒被接受的回答，筆記也不算
    assert (d.response is None) == (bad in (500, "DROP") or isinstance(bad, tuple))  # 有收到東西就留原文


@feature("pilot.http_policy")
def test_reask_is_recorded_in_both_files(tmp_path: Path, policy):
    s = policy(decide=["{壞掉", PASS, PASS])
    play(PilotBridge({0: HttpPolicyBackend(s.url)}, tmp_path, accept_timeout=5), [[SAMPLE_REQUEST, SAMPLE_REQUEST]])
    for rows in (lines(tmp_path / "decisions.jsonl"), list(records.iter_decisions(tmp_path))):
        assert "不是 JSON" in rows[0]["reasked"] and rows[0]["status"] == "ok" and "reasked" not in rows[1]
    assert "不是 JSON" in next(records.training_view(tmp_path, 0))["decisions"][0]["reasked"]


@feature("pilot.http_policy")
def test_optional_endpoints_never_stop_a_game(tmp_path: Path, policy):
    """只有 /decide 的伺服器就能用；/start_game、/end_game 壞掉也照打，原因記在紀錄裡。"""
    b, d = ask(policy(decide=PASS))
    assert d.answer["action"] == "pass" and b.model is None
    assert "start_error" not in b.config() and "server_model" not in b.config()

    broken = HttpPolicyBackend(policy(info="OK", start_game=500, end_game="DROP", decide=PASS).url)
    out = play(PilotBridge({0: broken}, tmp_path, accept_timeout=5), [[SAMPLE_REQUEST], [SAMPLE_REQUEST]])
    assert [a["action"] for a in out] == ["pass", "pass"]
    assert "500" in records.read_start(records.record_path(tmp_path, 1), 0)["pilot"]["start_error"]


@feature("pilot.errors")
def test_engine_rejection_reaches_the_server_as_an_error_object(policy):
    """Forge 退回上一次的答案再問時，請求多一個分類好的 error_info；第一次問沒有。"""
    s = policy(decide=[PASS, PASS])
    b = HttpPolicyBackend(s.url)
    b.start_game(dict(SAMPLE_HELLO))
    b.decide(SAMPLE_REQUEST)
    b.decide(dict(SAMPLE_REQUEST, attempt=2, error="第 1 組目標 p9 不在候選清單裡", previous={"action": "a1"}))
    first, retry = s.bodies("/decide")
    assert "error_info" not in first
    assert retry["error_info"] == {"code": "INVALID_TARGET", "field": "targets", "retryable": True, "slot": 1}
    assert retry["request"]["error"] == "第 1 組目標 p9 不在候選清單裡"  # 原文照樣在 request 裡


@feature("pilot.http_policy")
def test_notes_can_be_cleared_and_can_hold_state(policy):
    s = policy(decide=[{"action": "pass", "notes": "x" * 5000}, {"action": "pass"}, {"action": "pass", "notes": ""}])
    b = HttpPolicyBackend(s.url)
    b.start_game(dict(SAMPLE_HELLO))
    seen = []
    for _ in range(3):
        b.decide(SAMPLE_REQUEST)
        seen.append(len(b.memory()["notes"]))
    assert seen == [5000, 5000, 0]  # 不像 LLM 駕駛會截斷到 600 字；沒寫 notes 是保留，空字串是清掉


@feature("pilot.http_policy")
def test_server_is_checked_before_playing(policy):
    s = policy(info={"model": "student-v4"}, decide=PASS)
    with pytest.raises(RuntimeError, match="上的模型是 student-v4，設定寫的是 student-v3"):
        HttpPolicyBackend(s.url, model="student-v3")
    assert HttpPolicyBackend(s.url + "/", model="student-v4").config()["url"] == s.url
    with pytest.raises(RuntimeError, match="500"):
        HttpPolicyBackend(policy(info=500).url)
    with pytest.raises(RuntimeError, match="沒有回應"):
        HttpPolicyBackend(policy(info=("SLOW", 1)).url, timeout=0.2)
    s.close()
    with pytest.raises(RuntimeError, match="連不到"):
        HttpPolicyBackend(s.url)


# ---- 批次和評測 ----

def job_with(policies: dict, pilots: list[str], **kw) -> dict:
    return {"games": 4, "pairings": [{"decks": ["decks/red.txt", "decks/blue.txt"], "pilots": pilots}],
            "policies": policies, **kw}


@feature("pilot.http_policy", "cli.rollout")
def test_example_server_plays_a_whole_batch(proj, example, monkeypatch):  # noqa: F811
    """完成條件：永遠選第一個合法動作的策略伺服器跑完整局，紀錄裡每個決策都標明來自外部策略。"""
    monkeypatch.setattr(fake_rollout, "SAMPLE_REQUEST", {**SAMPLE_REQUEST, "mana_sources": LANDS})
    root, env = proj
    _, url = example
    job = write_job(root, **job_with({"first": {"type": "http", "url": url}}, ["policy:first", "forge"]))
    state = go(root, env, job)
    assert state["status"] == "done" and state["games_done"] == 8
    assert state["groups"][0]["profiles"] == {"0": {"id": "first", "name": "first", "backend": "http", "url": url,
                                                    "timeout": 60, "stops": "minimal"}}
    for gid, seat in (("m01", 0), ("m01-swap", 1)):
        gdir = root / "results" / "rollout-job" / "matches" / gid
        rows = lines(gdir / "decisions.jsonl")
        assert len(rows) == 4 and {(r["backend"], r["model"], r["seat"], r["status"]) for r in rows} == \
            {("http", "first-legal", seat, "ok")}
        assert all(r["answer"] == {"action": "a1", "targets": [["p0"]], "pay": ["11:R", "12:R"]} for r in rows)  # 第一個動作、第一個目標
        run = json.loads((gdir / "run.json").read_text(encoding="utf-8"))
        assert run["pilots"][str(seat)] == "first（外部策略）"
        assert run["pilot_config"][str(seat)]["server_model"] == {"model": "first-legal"}
    assert go(root, env, job)["games_done"] == 8  # 再跑一次：設定一樣就接著跑
    with pytest.raises(JobError, match="駕駛設定改了"):
        go(root, env, write_job(root, **job_with({"first": {"type": "http", "url": url, "timeout": 5}},
                                                 ["policy:first", "forge"])))


@feature("pilot.http_policy")
def test_two_servers_play_each_other(proj, policy):  # noqa: F811
    """雙方可以是不同的策略伺服器（例如新模型對舊模型），紀錄分得清楚。"""
    root, env = proj
    a = policy(info={"model": "v3"}, start_game={}, decide=PASS)
    b = policy(info={"model": "v2"}, start_game={}, decide={"action": "a2"})
    job = job_with({"new": {"type": "http", "url": a.url, "model": "v3"}, "old": {"type": "http", "url": b.url}},
                   ["policy:new", "policy:old"], swap_seats=False)
    assert go(root, env, write_job(root, **job))["status"] == "done"
    gdir = root / "results" / "rollout-job" / "matches" / "m01"
    rows = lines(gdir / "decisions.jsonl")
    assert {(r["seat"], r["model"], r["answer"]["action"]) for r in rows} == {(0, "v3", "pass"), (1, "v2", "a2")}
    assert {x["seat"] for x in a.bodies("/decide")} == {0} and {x["seat"] for x in b.bodies("/decide")} == {1}
    # 平行好幾個 Forge 時請求會交錯，（run、game、seat）要認得出是哪一局
    assert sorted({(x["run"], x["game"]) for x in a.bodies("/start_game")}) == [("rollout-job~m01", g) for g in range(4)]
    run = json.loads((gdir / "run.json").read_text(encoding="utf-8"))
    assert run["pilots"] == {"0": "new（外部策略：v3）", "1": "old（外部策略）"}
    assert "rollout-job~m01" in {r["id"] for r in list_runs(root / "results")}  # run 就是結果列表的 id


@feature("pilot.http_policy")
def test_prompt_upgrade_does_not_block_external_policies(proj, policy, monkeypatch):  # noqa: F811
    root, env = proj
    job = write_job(root, **job_with({"x": {"type": "http", "url": policy(decide=PASS).url}}, ["policy:x", "forge"]))
    FakeRecorder.stop_after = 3
    assert go(root, env, job)["status"] == "incomplete"
    FakeRecorder.reset()
    monkeypatch.setattr(prompt, "VERSION", "deckanvil-prompt/99")
    assert go(root, env, job)["status"] == "done"


@feature("pilot.http_policy")
@pytest.mark.parametrize("setting, message", [
    ({"type": "http"}, "沒有寫策略伺服器的位址"),
    ({"type": "http", "url": "file:///etc"}, "http:// 或 https://"),
    ({"type": "http", "url": "http://h:9", "timeout": 0}, "timeout 要是 1～3600"),
    ({"type": "http", "url": "http://h:9", "model": 3}, "model 要是文字"),
    ({"type": "http", "url": "http://h:9", "stops": "lots"}, "停點等級"),
    ({"type": "http", "url": "http://h:9", "temperature": 0, "hide_opponent": True}, "不能用 hide_opponent、temperature"),
    ({"type": "http", "url": "http://h:9", "backend": "openai"}, "不能用 backend"),
])
def test_bad_settings_are_explained(proj, setting, message):  # noqa: F811
    root, _ = proj
    with pytest.raises(JobError, match=message):
        load_job(write_job(root, **job_with({"x": setting}, ["policy:x", "forge"])), root)


@feature("pilot.http_policy", "cli.eval", "cli.compare")
def test_eval_and_compare_external_policies(proj, policy, monkeypatch, capsys):  # noqa: F811
    root, env = proj
    monkeypatch.chdir(root)
    s = policy(info=[{"model": "v3", "step": 100}], decide={"action": "a2", "meta": {"tokens": 10}})
    bench = write_bench(root, decks=["decks/red.txt"], games=2)
    (root / "v3.json").write_text(json.dumps({"type": "http", "url": s.url, "model": "v3"}), encoding="utf-8")
    (root / "any.json").write_text(json.dumps({"type": "http", "url": s.url}), encoding="utf-8")
    assert load_pilot("any.json", root).name == "http-backend"
    a = go_eval(root, env, bench, "v3.json")
    assert a["pilot"]["name"] == "v3" and a["pilot"]["label"] == "v3（外部策略：v3）"
    assert a["pilot"]["config"]["backend"] == "http" and "prompt_version" not in a["pilot"]["config"]
    assert a["pilot"]["server_models"] == [{"model": "v3", "step": 100}]
    assert a["decisions"]["points"] == 4 and a["decisions"]["legal_rate"] == 1.0 and a["decisions"]["tokens"] == {"tokens": 40}

    s.replies["/info"] = [{"model": "v4", "step": 200}]  # 同一個位址換了模型：設定寫了 model 就擋下來
    with pytest.raises(RuntimeError, match="上的模型是 v4"):
        go_eval(root, env, write_bench(root, decks=["decks/red.txt"], games=4), "v3.json")
    b = go_eval(root, env, bench, "any.json", name="v4")
    assert {d["field"]: (d["a"], d["b"]) for d in settings_diff(a, b)} == \
        {"model": ("v3", None), "server_model.model": ("v3", "v4"), "server_model.step": (100, 200)}
    other = {"pilot": {"config": {"backend": "openai", "model": "v3", "effort": "low", "stops": "minimal", "timeout": 60}}}
    assert {d["field"] for d in settings_diff(a, other)} == {"backend"}  # 沒有的欄位不列
    assert cli.main(["compare", "results/eval-bench-v3", "results/eval-bench-v4"]) == 0
    assert "策略伺服器的模型：A v3；B v4" in capsys.readouterr().out


# ---- 範例伺服器 ----

@feature("pilot.choices")
def test_modes_and_x_reach_forge_as_answered(tmp_path: Path, policy):
    """模式、X、分配的點數都照外部策略的回答送給 Forge，也寫進紀錄；回答沒寫就不多送欄位。"""
    req = {**SAMPLE_REQUEST, "actions": _choice_actions()}
    s = policy(decide=[{"action": "a1", "modes": [0, 3], "targets": [["s1"]]}, {"action": "a4", "x": 3, "targets": [["p1", "p1", "41"]]},
                       {"action": "pass"}])
    out = tmp_path / "run"
    answers = play(PilotBridge({0: HttpPolicyBackend(s.url, timeout=5)}, out, accept_timeout=5), [[req, {**req}, {**req}]])
    got = [{k: v for k, v in a.items() if k not in ("type", "id")} for a in answers]
    assert got[0] == {"action": "a1", "modes": [0, 3], "targets": [["s1"]]}
    assert got[1] == {"action": "a4", "x": 3, "targets": [["p1", "p1", "41"]]}
    assert "modes" not in got[2] and "x" not in got[2]
    rows = lines(out / "decisions.jsonl")
    assert rows[0]["answer"] == got[0] and rows[1]["choice"].startswith("Rolling Thunder（X＝3） → 對手×2")


@feature("pilot.choices")
def test_example_picks_modes_x_and_divides(example):
    """範例伺服器的第一個合法動作要選模式、X、分配點數時，回答要合規則。"""
    mod, _ = example
    lands = [{"id": i, "colors": c, "tapped": False} for i, c in enumerate("WWWWWUUUUBRRRRR", 1)]
    reqs = {a["id"]: {"kind": "priority", "actions": [a], "mana_sources": lands} for a in _choice_actions() if a["id"] != "pass"}
    got = {k: mod.choose({"request": r}) for k, r in reqs.items()}
    pay = {k: a.pop("pay") for k, a in got.items()}
    assert {k: len(p) for k, p in pay.items()} == {"a1": 4, "a2": 3, "a3": 5, "a4": 5, "a5": 3}  # a2 的模式要加付 {1}，a4、a5 有 X
    assert got == {
        "a1": {"action": "a1", "modes": [0, 3], "targets": [["s1"]]},
        "a2": {"action": "a2", "modes": [2], "targets": [["p1"]]},
        "a3": {"action": "a3", "modes": [0] * 5, "targets": []},
        "a4": {"action": "a4", "x": 3, "targets": [["p1"] * 3]},
        "a5": {"action": "a5", "x": 2, "targets": [[41]]},
    }
    assert all(prompt.answer_problem("priority", a) is None for a in got.values())


@feature("pilot.http_policy")
def test_example_answers_every_kind(example):
    mod, _ = example
    hand = [{"id": 1, "name": "Opt"}, {"id": 2, "name": "Island"}]
    for req in ({"kind": "mulligan", "hand": hand}, {"kind": "tuck", "hand": hand, "count": 1},
                {"kind": "attack", "attackers": [{"id": 5, "can_attack": [45, "p1"]}], "defenders": []},
                {"kind": "block", "attackers": [], "blockers": []}, SAMPLE_REQUEST, {**SAMPLE_REQUEST, "error": "不行"}):
        answer = mod.choose({"request": req})
        assert prompt.answer_problem(req["kind"], answer) is None, (req["kind"], answer)
    assert mod.choose({"request": {"kind": "tuck", "hand": hand, "count": 1}}) == {"cards": [1]}
    assert answer == {"action": "pass"}  # 被 Forge 拒絕過就讓過，不會一直送一樣的
    assert mod.SCHEMA == schemas.DECIDE


@feature("pilot.http_policy")
def test_example_writes_how_to_pay(example):
    """要付法術力的動作一定要寫 pay（引擎不會替它挑）：只用付得出來的來源，付不起的動作跳過，不用付的是空的。"""
    mod, _ = example

    def choose(*actions, sources=LANDS, pool="", **kw):
        acts = [{"id": f"a{i}", "kind": "spell", "card": 30 + i, "name": "x", "from": "Hand", "text": "", **a}
                for i, a in enumerate(actions, 1)]
        req = {"kind": "priority", "actions": [*acts, {"id": "pass", "text": "讓過"}], "mana_sources": sources,
               "state": {"you": {"mana_pool_colors": pool}}, **kw}
        answer = mod.choose({"request": req})
        assert prompt.answer_problem("priority", answer) is None
        return answer["action"], answer.get("pay")

    assert choose({"cost": "{1}{R}"}) == ("a1", ["11:R", "12:R"])
    assert choose({"kind": "land"}) == ("a1", [])
    assert choose({"cost": "{U}"}, {"cost": "{R}"}) == ("a2", ["11:R"])  # 第一個付不起，換下一個
    assert choose({"cost": "{3}{R}"}) == ("pass", None)
    assert choose({"cost": "{1}{R}"}, sources=[{**LANDS[0], "tapped": True}, LANDS[1]], pool="G") == ("a1", ["12:R", "pool:G"])
    dual = {"id": 5, "name": "Volcanic Island", "colors": "UR", "tapped": False}
    assert choose({"cost": "{U}{R}"}, sources=[dual, LANDS[0]]) == ("a1", ["5:U", "11:R"])
    assert choose({"cost": "{1}{R}"}, sources=[LANDS[0], dual]) == ("a1", ["11:R", "5:U"])  # 雙色地留著最後用
    assert choose({"cost": "{1}, {T}", "card": 11, "kind": "ability"}) == ("a1", ["12:R"])  # 要橫置自己的不能拿自己付
    ring, karoo = {"id": 6, "colors": "C", "amounts": {"C": 2}, "tapped": False}, {"id": 7, "colors": "GU", "together": "GU", "tapped": False}
    assert choose({"cost": "{2}"}, sources=[ring]) == ("a1", ["6:C"])  # 一次產兩點的只寫一次
    assert choose({"cost": "{G}{U}"}, sources=[karoo]) == ("a1", ["7:G"])
    court = {"id": 8, "colors": "CR", "tapped": False, "limit": {"colors": "R", "text": "Spend this mana only to cast a creature spell"}}
    assert choose({"cost": "{R}"}, sources=[court]) == ("pass", None)
    assert choose({"cost": "{1}{U/P}"}) == ("a1", ["life", "11:R"])

    # 跟腳本駕駛用的付款程式比對：一般的費用挑的來源一樣多
    for cost in ("{R}", "{1}{R}", "{2}{R}"):
        assert choose({"cost": cost})[1] == manapay.autopay({"mana_sources": LANDS}, {"cost": cost})


@feature("pilot.http_policy")
def test_example_pays_for_effects_and_answers_numbers_and_names(example):
    mod, _ = example

    def choose(kind, hello=None, **req):
        answer = mod.choose({"request": {"kind": kind, **req}, "hello": hello or {}})
        assert answer.get("delegate") or prompt.answer_problem(kind, answer) is None, answer
        return answer

    unless = {"modes": {"min": 1, "max": 1, "options": [{"mode": 0, "text": "支付"}, {"mode": 1, "text": "不支付"}]}, "mana_sources": LANDS}
    assert choose("effect_options", pay_cost="{3}", **unless) == {"modes": [0], "pay": ["11:R", "12:R", "13:R"]}
    assert choose("effect_options", pay_cost="{4}", **unless) == {"modes": [1], "pay": []}
    assert choose("effect_options", pay_cost="{3}", error="付錯了", **unless) == {"modes": [1], "pay": []}
    assert choose("trigger_choices", pay_cost="{R}", x=[0, 1, 2], mana_sources=LANDS) == {"targets": [], "x": 2, "pay": ["11:R", "12:R"]}
    assert choose("trigger_choices", pay_cost="{U}", x=[0, 1], mana_sources=LANDS) == {"x": 0, "pay": []}

    assert choose("number", min=2, max=5) == {"x": 2}
    assert choose("name", seen=["Shock", "Opt"]) == {"action": "Shock"}
    assert choose("name", dict(SAMPLE_HELLO), seen=[]) == {"action": "Monastery Swiftspear"}
    assert choose("name", seen=["Shock"], error="不符合條件") == {"delegate": True}


def test_clear_notes_only_after_success(tmp_path, policy):
    s = policy(decide=[{"action": "a2", "notes": n} for n in ("保留藍色", "", "", "新計畫")])
    backend = HttpPolicyBackend(s.url, timeout=5)
    play(PilotBridge({0: backend}, tmp_path), [[SAMPLE_REQUEST] * 4],
         outcomes=iter(["played", "failed", "played", "played"]))
    assert [r["memory"]["notes"] for r in s.bodies("/decide")] == ["", "保留藍色", "保留藍色", ""]


@feature("pilot.effects")
def test_effect_choices_reach_forge(tmp_path, policy, example):
    candidates = [{"id": 10, "name": "Forest"}, {"id": 11, "name": "Island"}]
    reqs = [dict(SAMPLE_REQUEST, kind=k, candidates=candidates, min=0, max=1, source="Test")
            for k in ("search", "discard", "sacrifice", "scry", "trigger")]
    replies = [{"cards": []}, {"cards": [11]}, {"cards": [10]}, {"cards": [11], "bottom": [10]}, {"accept": False}]
    server = policy(decide=list(replies))
    answers = play(PilotBridge({0: HttpPolicyBackend(server.url)}, tmp_path), [reqs])
    for req, reply, answer in zip(reqs, replies, answers, strict=True):
        assert {k: v for k, v in answer.items() if k not in ("id", "type")} == reply
        assert not prompt.answer_problem(req["kind"], example[0].choose({"request": req}))
    rows = lines(tmp_path / "decisions.jsonl")
    assert "Island" in rows[3]["choice"] and "Forest" in rows[3]["choice"]
    assert "拒絕" in rows[4]["choice"]
    assert prompt.answer_problem("trigger", {"accept": 1})
    assert prompt.answer_problem("scry", {"cards": [10]})
    assert prompt.answer_problem("discard", {"cards": [True]})


@feature("pilot.resolution")
def test_resolution_choices(tmp_path, policy, example):
    cards = [{"id": 10, "name": "Forest"}, {"id": 11, "name": "Island"}]
    modes = {"min": 1, "max": 1, "options": [{"mode": 0, "text": "Draw"}]}
    slots = [{"min": 1, "max": 1, "candidates": [{"ref": "p0", "text": "Self"}]}]
    reqs = [dict(SAMPLE_REQUEST, kind=k, candidates=cards, min=1, max=2)
            for k in ("surveil", "order", "effect")]
    reqs += [dict(SAMPLE_REQUEST, kind="trigger_choices", targets=slots, source="Test"),
             dict(SAMPLE_REQUEST, kind="effect_options", modes=modes)]
    replies = [{"cards": [10], "graveyard": [11]}, {"cards": [11, 10]}, {"cards": [11]},
               {"targets": [["p0"]]}, {"modes": [0]}]
    server = policy(decide=list(replies))
    answers = play(PilotBridge({0: HttpPolicyBackend(server.url)}, tmp_path), [reqs])
    for req, reply, answer in zip(reqs, replies, answers, strict=True):
        assert {k: v for k, v in answer.items() if k not in ("id", "type")} == reply
        assert not prompt.answer_problem(req["kind"], example[0].choose({"request": req}))
    rows = lines(tmp_path / "decisions.jsonl")
    assert "墳墓場：[11] Island" in rows[0]["choice"]
    assert "Self" in rows[3]["choice"] and "Draw" in rows[4]["choice"]
    assert prompt.answer_problem("surveil", {"cards": [10]})
    assert prompt.answer_problem("effect_options", {"modes": [True]})


@feature("pilot.stack_damage")
def test_stack_damage_policy(tmp_path, policy, example):
    modes = {"min": 2, "max": 2, "options": [{"mode": 0, "text": "Draw"}, {"mode": 1, "text": "Scry"}]}
    recipients = [{"ref": 5, "text": "Bear", "lethal": 2},
                  {"ref": "p1", "text": "Opponent", "defender": True, "requires_lethal": True}]
    reqs = [dict(SAMPLE_REQUEST, kind="trigger_order", modes=modes, prompt="Stack"),
            dict(SAMPLE_REQUEST, kind="combat_damage", recipients=recipients, total=5, source="Rhino")]
    replies = [{"modes": [1, 0]}, {"damage": [4, 1]}]
    server = policy(decide=list(replies))
    answers = play(PilotBridge({0: HttpPolicyBackend(server.url)}, tmp_path), [reqs])
    assert answers[0]["modes"] == [1, 0] and answers[1]["damage"] == [4, 1]
    assert example[0].choose({"request": reqs[0]}) == {"modes": [0, 1]}
    assert example[0].choose({"request": reqs[1]}) == {"damage": [5, 0]}
    rows = lines(tmp_path / "decisions.jsonl")
    assert rows[0]["choice"].index("Scry") < rows[0]["choice"].index("Draw")
    assert "Bear 4 點" in rows[1]["choice"] and "Opponent 1 點" in rows[1]["choice"]
    for bad in ([-1, 6], [True, 4], [2.5, 2.5]):
        assert prompt.answer_problem("combat_damage", {"damage": bad})
    assert prompt.answer_problem("trigger_order", {})
