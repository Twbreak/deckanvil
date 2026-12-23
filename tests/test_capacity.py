"""LLM 同時跑幾局：名額表、伺服器設定存讀、偵測（讀伺服器設定、實測）。全部用本機的假伺服器，不連真的 vLLM。"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from deckanvil.pilot import capacity, settings
from deckanvil.pilot.slots import LlmSlots
from featuremark import feature

ANSWER = {"reason": "對手剩 3 點，直接燒臉", "notes": "", "action": "a1", "targets": [["p1"]], "keep": True,
          "cards": [], "attacks": [], "blocks": []}

METRICS = """# HELP vllm:num_requests_running Number of requests in model execution batches.
# TYPE vllm:num_requests_running gauge
vllm:num_requests_running{engine="0",model_name="gemma-4-12b"} %(running)d
vllm:num_requests_waiting{engine="0",model_name="gemma-4-12b"} %(waiting)d
vllm:kv_cache_usage_perc{engine="0",model_name="gemma-4-12b"} 0.25
vllm:cache_config_info{block_size="16",cache_dtype="auto",engine="0",num_gpu_blocks="12500",prefix_caching="True"} 1.0
vllm:num_preemptions_total{engine="0",model_name="gemma-4-12b"} %(preempt)d
"""


class FakeServer(ThreadingHTTPServer):
    # 還沒接起來的連線可以排幾個。預設 5 個：好幾題同時連進來時，macOS 會把多的連線直接切斷
    request_queue_size = 128


class FakeVllm:
    """假的 vLLM：同時最多處理 slots 題，多的排隊；每題 delay 秒。fail_over：同時超過這麼多題就回 503。"""

    def __init__(self, slots=4, delay=0.3, *, vllm=True, props_slots=None, fail_over=None, busy=0):
        self.slots, self.delay, self.vllm, self.props_slots, self.fail_over = slots, delay, vllm, props_slots, fail_over
        self.sem = threading.Semaphore(slots)
        self.lock = threading.Lock()
        self.running = busy
        self.waiting = 0
        self.inflight = 0
        self.max_inflight = 0
        self.systems: list[str] = []
        self.bodies: list[dict] = []
        self.preempt = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body: bytes, ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code, data):
                self._send(code, json.dumps(data, ensure_ascii=False).encode())

            def do_GET(self):
                if self.path == "/v1/models":
                    return self._json(200, {"data": [{"id": "gemma-4-12b", "max_model_len": 32768}]})
                if self.path == "/metrics" and fake.vllm:
                    with fake.lock:
                        text = METRICS % {"running": fake.running, "waiting": fake.waiting, "preempt": fake.preempt}
                    return self._send(200, text.encode(), "text/plain")
                if self.path == "/props" and fake.props_slots:
                    return self._json(200, {"total_slots": fake.props_slots})
                self._json(404, {"error": "not found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/tokenize":  # 假的 tokenizer：兩個字一個 token
                    chars = sum(len(m["content"]) for m in body["messages"])
                    return self._json(200, {"count": chars // 2, "max_model_len": 32768})
                with fake.lock:
                    fake.inflight += 1
                    fake.max_inflight = max(fake.max_inflight, fake.inflight)
                    over = fake.fail_over is not None and fake.inflight > fake.fail_over
                    fake.systems.append(body["messages"][0]["content"][:40])
                    fake.bodies.append(body)
                    fake.waiting += 1
                if not over:
                    with fake.sem:
                        with fake.lock:
                            fake.waiting -= 1
                            fake.running += 1
                        time.sleep(fake.delay)
                        with fake.lock:
                            fake.running -= 1
                with fake.lock:  # 先扣掉再回答：對方一收到就送下一題，後扣的話會多算一題
                    fake.inflight -= 1
                    if over:
                        fake.waiting -= 1
                if over:
                    return self._json(503, {"error": {"message": "server overloaded"}})
                chars = sum(len(m["content"]) for m in body["messages"])
                self._json(200, {"choices": [{"index": 0, "message": {"content": json.dumps(ANSWER)},
                                              "finish_reason": "stop"}],
                                 "usage": {"prompt_tokens": chars // 2,
                                           "completion_tokens": body.get("max_tokens") or 500}})

        self.server = FakeServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def vllm():
    servers = []

    def make(**kw):
        s = FakeVllm(**kw)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.close()


@pytest.fixture
def steady(monkeypatch):
    """steady(假伺服器)：題目照樣真的送，每秒輸出多少改用伺服器設定的速度算，不看碼錶。
    比「有沒有變快」的測試用：GitHub 的 macOS 機器忙的時候，量到的速度差好幾成。"""
    real = capacity.run_level

    def use(server: FakeVllm) -> None:
        def run_level(profile, n, system, user, **kw):
            lv = real(profile, n, system, user, **kw)
            if lv.requests:  # 量到的速度還是要算對：題數 × 輸出 ÷ 時間
                assert lv.tok_s == pytest.approx(lv.requests * lv.output_tokens / lv.wall, rel=0.1)
            lv.tok_s = min(n, server.slots) * capacity.PROBE_OUTPUT / server.delay
            return lv

        monkeypatch.setattr(capacity, "run_level", run_level)

    return use


def profile(url: str, **kw) -> dict:
    return settings.normalize({"name": "vLLM gemma", "backend": "openai", "base_url": url, "model": "gemma-4-12b",
                               "timeout": 60, **kw})


# ---------------------------------------------------------------- 名額表


@feature("battle.llm_parallel")
def test_slots_partial_and_release():
    limits = {"vllm": 4, "claude": 2}
    slots = LlmSlots(lambda k: limits.get(k, 1))
    assert slots.acquire(["vllm"], 3, "店家賽") == 3
    assert slots.acquire(["vllm"], 3, "對打") == 1  # 只剩 1 個
    assert slots.acquire(["vllm"], 1, "對打") == 0
    assert slots.usage()["vllm"] == {"limit": 4, "used": 4, "holders": {"店家賽": 3, "對打": 1}}
    assert slots.busy_text("vllm") == "店家賽用了 3 個、對打用了 1 個"
    slots.release(["vllm"], 1, "店家賽")
    assert slots.free("vllm") == 1
    # 兩台伺服器都要拿到：取比較少的那邊
    assert slots.acquire(["vllm", "claude"], 5, "對打") == 1
    assert slots.holders("claude") == {"對打": 1}
    slots.release(["vllm", "claude"], 1, "對打")
    slots.release(["vllm"], 1, "對打")
    slots.release(["vllm"], 2, "店家賽")
    assert slots.usage() == {}


def test_slots_limit_change_and_wait():
    limits = {"k": 2}
    slots = LlmSlots(lambda k: limits[k])
    assert slots.acquire(["k"], 2, "a") == 2
    limits["k"] = 1  # 調低：已經拿的不受影響，新的拿不到
    assert slots.acquire(["k"], 1, "b") == 0
    assert slots.wait_release(0.05) is False
    threading.Timer(0.05, lambda: slots.release(["k"], 2, "a")).start()
    assert slots.wait_release(2) is True
    assert slots.acquire(["k"], 3, "b") == 1


# ---------------------------------------------------------------- 設定檔


@feature("settings.pilot.parallel")
def test_servers_saved_with_profiles(tmp_path):
    p1 = profile("http://127.0.0.1:8000/v1/")
    p2 = dict(profile("http://127.0.0.1:8000/v1"), name="vLLM 另一組", id="other", effort="high")
    claude = settings.normalize({"name": "Claude", "backend": "claude", "model": "claude-sonnet-5-5"})
    assert settings.server_key(p1) == settings.server_key(p2) == "http://127.0.0.1:8000/v1"
    assert settings.server_key(claude) == "claude"
    settings.save_profiles(tmp_path, [p1, p2, claude], {"http://127.0.0.1:8000/v1": {"parallel": 6}})
    assert settings.server_parallel(tmp_path, "http://127.0.0.1:8000/v1") == 6
    assert settings.server_parallel(tmp_path, "claude") == 1  # 沒設定過是 1
    settings.record_check(tmp_path, "http://127.0.0.1:8000/v1", "openai",
                          {"time": "2026-12-11T14:03:00", "recommended": 4, "probe": True, "reasons": ["a", "b"]})
    # 只存駕駛（沒帶 servers）：同時局數和偵測結果都留著
    settings.save_profiles(tmp_path, [p1, p2, claude])
    s = settings.load_servers(tmp_path)["http://127.0.0.1:8000/v1"]
    assert s["parallel"] == 6 and s["checked"]["recommended"] == 4 and s["backend"] == "openai"
    # 超過上限會被夾住；沒有駕駛在用的伺服器拿掉
    settings.save_profiles(tmp_path, [claude], {"claude": {"parallel": 99}})
    assert settings.load_servers(tmp_path) == {"claude": {"backend": "claude", "parallel": settings.MAX_LLM_PARALLEL}}
    assert [p["name"] for p in settings.load_profiles(tmp_path)] == ["Claude"]
    with pytest.raises(settings.SettingsError):
        settings.save_profiles(tmp_path, [claude], {"claude": {"parallel": "很多"}})


# ---------------------------------------------------------------- 讀伺服器


@feature("settings.pilot.capacity")
def test_parse_metrics_both_names():
    m = capacity.parse_metrics(METRICS % {"running": 2, "waiting": 1, "preempt": 3})
    assert m == {"running": 2, "waiting": 1, "kv_tokens": 200_000, "kv_usage": 0.25, "preemptions": 3}
    old = "vllm:gpu_cache_usage_perc{model_name=\"x\"} 0.5\nvllm:num_requests_running{model_name=\"x\"} 0\n"
    assert capacity.parse_metrics(old)["kv_usage"] == 0.5
    assert capacity.parse_metrics("# nothing\nprocess_cpu_seconds_total 1.0\n") is None


def test_read_server_kinds(vllm):
    s = vllm(busy=2)
    info = capacity.read_server(profile(s.url))
    assert (info.kind, info.kv_tokens, info.max_model_len, info.busy) == ("vllm", 200_000, 32768, 2)
    llama = vllm(vllm=False, props_slots=3)
    assert capacity.read_server(profile(llama.url)).slots == 3
    plain = vllm(vllm=False)
    assert capacity.read_server(profile(plain.url)).kind == "unknown"
    claude = settings.normalize({"name": "C", "backend": "claude", "model": "claude-haiku-5-5"})
    assert capacity.read_server(claude).kind == "claude"
    system, user = capacity.sample_messages(profile(s.url))
    assert capacity.count_prompt_tokens(profile(s.url)) == (len(system) + len(user)) // 2
    assert "Azorius" in system + user  # 有開 hide_opponent 的設定，範例題也照樣隱藏，量到的才是實際會送的大小
    assert "Azorius" not in "".join(capacity.sample_messages({**profile(s.url), "hide_opponent": True}))


# ---------------------------------------------------------------- 實際對局的大小


def write_decisions(path, model, sizes):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for i, o in sizes:
            f.write(json.dumps({"schema": "deckanvil-decisions/1", "kind": "priority", "model": model,
                                "usage": {"input_tokens": i, "output_tokens": o}}) + "\n")


@feature("settings.pilot.capacity")
def test_decision_stats_from_results(tmp_path):
    results = tmp_path / "results"
    # 對打的回放、評測的配對、店家賽的比賽都算；別的模型、沒有 usage 的不算
    write_decisions(results / "replay-1" / "decisions.jsonl", "gemma-4-12b", [(2000, 2000)] * 20)
    write_decisions(results / "eval-x" / "matches" / "m01" / "decisions.jsonl", "gemma-4-12b",
                    [(2500, 4000)] * 8 + [(3000, 9000)] * 2)
    write_decisions(results / "tourney-1" / "matches" / "e01-r1-t1" / "decisions.jsonl", "other-model", [(1, 1)] * 50)
    (results / "replay-1" / "decisions.jsonl").open("a", encoding="utf-8").write('{"model": "gemma-4-12b"}\nnot json\n')
    st = capacity.decision_stats(results, "gemma-4-12b")
    assert st == {"count": 30, "p90_total": 6500, "p90_output": 4000}
    assert capacity.decision_stats(results, "nobody") is None  # 不到 30 個決策不算數


# ---------------------------------------------------------------- 實測

FAST = {"seconds": 0.3, "interval": 0.02}  # 測試用：每一級只送 0.3 秒
QUEUE = {"seconds": 0.8, "interval": 0.02}  # 要看出排隊的測試送久一點，排隊的時間才會比收尾長


@feature("settings.pilot.capacity")
def test_probe_prompt_is_padded_to_game_size(vllm):
    s = vllm()
    p = profile(s.url)
    base_system, base_user = capacity.sample_messages(p)
    base = (len(base_system) + len(base_user)) // 2
    assert base < capacity.PROBE_INPUT  # 範例題比實際對局小
    system, user = capacity.probe_prompt(p, tokenize=True)
    assert system == base_system and "容量測試：下面重複一次盤面" in user
    assert abs((len(system) + len(user)) // 2 - capacity.PROBE_INPUT) < 60
    # 沒有 /tokenize：用字數估
    _, user2 = capacity.probe_prompt(p, tokenize=False)
    assert abs((len(system) + len(user2)) / capacity.CHARS_PER_TOKEN - capacity.PROBE_INPUT) < 60


@feature("settings.pilot.capacity")
def test_probe_finds_server_limit(vllm, steady):
    s = vllm(slots=4, delay=0.2)
    steady(s)
    p = profile(s.url)
    seen = []
    system, user = capacity.probe_prompt(p, tokenize=True)
    best, why, levels = capacity.probe(p, 16, system, user, vllm=True, metrics=lambda: capacity.read_metrics(s.url),
                                       on_level=seen.append, **QUEUE)
    assert best == 4
    assert [lv.n for lv in levels] == [1, 2, 4, 8] and seen == levels
    assert "同時 8 題時伺服器開始排隊" in why
    first = levels[0]
    assert first.output_tokens == capacity.PROBE_OUTPUT and first.requests >= 2 and not first.errors
    assert levels[2].tok_s > levels[1].tok_s * 1.5 > first.tok_s * 2  # 4 題以內每秒輸出的 token 跟著題數變多
    assert levels[3].queue_avg > capacity.QUEUE_AVG
    # 直接打 /chat/completions：vLLM 固定輸出長度；每題的系統提示前面都有不一樣的亂數，前綴快取不會共用
    assert all(b["max_tokens"] == b["min_tokens"] == capacity.PROBE_OUTPUT for b in s.bodies)
    assert len(set(s.systems)) == len(s.systems)


def test_probe_without_queue_info_needs_two_levels_without_gain(vllm, steady):
    s = vllm(slots=4, delay=0.2, vllm=False)  # 不是 vLLM：讀不到排隊，靠吞吐量判斷
    steady(s)
    p = profile(s.url)
    best, why, levels = capacity.probe(p, 16, *capacity.probe_prompt(p, tokenize=False), **FAST)
    assert best == 4 and [lv.n for lv in levels] == [1, 2, 4, 8, 16]
    assert "連續兩級都沒有變快" in why and "比同時 4 題" in why
    assert not any("min_tokens" in b for b in s.bodies)


def test_probe_keeps_going_after_one_noisy_level(monkeypatch):
    """同時 2 題剛好沒變快（雜訊），4 題又明顯變快：用 4，不要停在 1。"""
    speed = {1: 77, 2: 80, 4: 230, 8: 240, 16: 250}
    monkeypatch.setattr(capacity, "run_level", lambda profile, n, system, user, **kw: capacity.Level(
        n, requests=n, tok_s=speed[n], per_req=speed[n] / n, decide=10))
    best, why, levels = capacity.probe(profile("http://x/v1"), 16, "s", "u")
    assert best == 4 and [lv.n for lv in levels] == [1, 2, 4, 8, 16] and "連續兩級" in why
    # 測到上限時最後一級剛好沒變快：照樣用前面最好的
    best, why, levels = capacity.probe(profile("http://x/v1"), 8, "s", "u")
    assert best == 4 and "比同時 4 題的 230 個多不到 15%" in why


def test_probe_stops_on_errors_and_cap(vllm, steady):
    s = vllm(slots=8, delay=0.1, fail_over=2)
    steady(s)
    p = profile(s.url)
    best, why, levels = capacity.probe(p, 16, "s", "u", **FAST)
    assert best == 2 and "出錯" in why and [lv.n for lv in levels] == [1, 2, 4]
    s2 = vllm(slots=8, delay=0.1)
    steady(s2)
    best, why, levels = capacity.probe(profile(s2.url), 3, "s", "u", **FAST)
    assert best == 3 and [lv.n for lv in levels] == [1, 2, 3] and "上限 3" in why


def test_stop_reason_queue_and_latency():
    ok = capacity.Level(4, tok_s=300, per_req=75, decide=50, slowest=30)
    assert capacity.stop_reason(ok, 300) is None
    short_queue = capacity.Level(4, tok_s=300, per_req=75, decide=50, waiting=1, queue_avg=0.2, queue_secs=1.0)
    assert capacity.stop_reason(short_queue, 300) is None  # 短暫排一題是正常的
    assert "排隊" in capacity.stop_reason(capacity.Level(4, queue_avg=0.8, queue_secs=2), 300)
    assert "排隊" in capacity.stop_reason(capacity.Level(4, queue_avg=0.3, queue_secs=6), 300)
    slow = capacity.Level(8, per_req=30, decide=123, slowest=60)
    assert "三分之一" in capacity.stop_reason(slow, 300)  # 照實際對局的輸出長度估一題要 123 秒
    assert "一半" in capacity.stop_reason(capacity.Level(8, slowest=160), 300)
    assert "出錯" in capacity.stop_reason(capacity.Level(8, errors=["503"]), 300)


# ---------------------------------------------------------------- 建議值

MEM5 = (5, "可用記憶體 17.0 GB，保留 2 GB、每個 Forge 估 1 GB（實測約 0.5 GB） → 最多 5 個")
HISTORY = {"count": 777, "p90_total": 6495, "p90_output": 3709}


@feature("settings.pilot.capacity")
def test_recommend_probe_first_kv_as_hint():
    p = profile("http://127.0.0.1:8000/v1")
    info = capacity.ServerInfo("vllm", kv_tokens=46_080, max_model_len=32768)
    probed = (4, "同時 8 題時伺服器開始排隊", [capacity.Level(1, requests=2, input_tokens=2500, output_tokens=2000)])
    out = capacity.recommend(p, info, memory=MEM5, probed=probed, history=HISTORY)
    assert out["recommended"] == 4  # 實測為準，KV 估計（5 局）只當參考
    assert any("777 個決策" in r and "P90 是 6,495" in r and "8,119 token" in r and "夠同時 5 局" in r
               and "只當參考" in r for r in out["reasons"])
    assert any(r.startswith("實測（每題輸入約 2,500、輸出 2,000 token）") for r in out["reasons"])
    assert not out["warnings"]
    # KV 估計比實測少：照實測，但提醒
    out = capacity.recommend(p, capacity.ServerInfo("vllm", kv_tokens=20_000), memory=MEM5, probed=probed,
                             history=HISTORY)
    assert out["recommended"] == 4 and "KV 快取只夠同時 2 局" in out["warnings"][0]
    # 沒實測：KV 估計是上限；沒有對局紀錄時每題用 8,000
    out = capacity.recommend(p, info, memory=(None, "讀不到記憶體大小"))
    assert out["recommended"] == capacity.kv_cap(46_080, 8_000) == 5
    assert any("還沒有這個模型的對局紀錄，每題先用 8,000 token 算" in r for r in out["reasons"])


def test_recommend_other_servers():
    p = profile("http://127.0.0.1:8000/v1")
    # llama-server 的 slot、伺服器忙的提醒、Claude 不實測
    out = capacity.recommend(p, capacity.ServerInfo("llama-server", slots=3, running=1), memory=(8, "x"))
    assert out["recommended"] == 3 and out["warnings"]
    claude = settings.normalize({"name": "C", "backend": "claude", "model": "claude-haiku-5-5"})
    out = capacity.recommend(claude, capacity.ServerInfo("claude"), memory=(8, "x"))
    assert out["recommended"] == capacity.CLAUDE_SUGGEST
    # 實測連一題都不成功
    info = capacity.ServerInfo("vllm", kv_tokens=200_000)
    out = capacity.recommend(p, info, memory=(8, "x"), probed=(0, "同時 1 題時有 1 題出錯", []))
    assert out["recommended"] == 0 and "連一題都問不成功" in out["warnings"][-1]


def test_run_job_records_progress(vllm, steady):
    s = vllm(slots=2, delay=0.5)  # 一題久一點：送題慢了一拍，也看得出後面有人在排隊
    steady(s)
    job = capacity.CapacityJob("j1", s.url, probe=True)
    capacity.run_job(job, profile(s.url), memory=(6, "可用記憶體 20.0 GB…→ 最多 6 個"), history=HISTORY, **QUEUE)
    assert job.status == "done" and job.recommended == 2
    assert [lv["n"] for lv in job.levels] == [1, 2, 4]
    assert job.levels[0]["decide"] > 0 and job.info["kind"] == "vllm" and job.time
