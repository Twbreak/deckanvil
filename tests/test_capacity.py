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
"""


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
                        text = METRICS % {"running": fake.running, "waiting": fake.waiting}
                    return self._send(200, text.encode(), "text/plain")
                if self.path == "/props" and fake.props_slots:
                    return self._json(200, {"total_slots": fake.props_slots})
                self._json(404, {"error": "not found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/tokenize":
                    return self._json(200, {"count": 3200, "max_model_len": 32768})
                with fake.lock:
                    fake.inflight += 1
                    fake.max_inflight = max(fake.max_inflight, fake.inflight)
                    over = fake.fail_over is not None and fake.inflight > fake.fail_over
                    fake.systems.append(body["messages"][0]["content"][:40])
                    fake.waiting += 1
                try:
                    if over:
                        return self._json(503, {"error": {"message": "server overloaded"}})
                    with fake.sem:
                        with fake.lock:
                            fake.waiting -= 1
                            fake.running += 1
                        time.sleep(fake.delay)
                        with fake.lock:
                            fake.running -= 1
                    self._json(200, {"choices": [{"index": 0, "message": {"content": json.dumps(ANSWER)},
                                                  "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 3500, "completion_tokens": 500}})
                finally:
                    with fake.lock:
                        fake.inflight -= 1
                        if over:
                            fake.waiting -= 1

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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
    m = capacity.parse_metrics(METRICS % {"running": 2, "waiting": 1})
    assert m == {"running": 2, "waiting": 1, "kv_tokens": 200_000, "kv_usage": 0.25}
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
    assert capacity.count_prompt_tokens(profile(s.url)) == 3200


# ---------------------------------------------------------------- 實測


@feature("settings.pilot.capacity")
def test_probe_finds_server_limit(vllm):
    s = vllm(slots=4, delay=0.3)
    seen = []
    best, why, levels = capacity.probe(profile(s.url), 16, settings.make_backend,
                                       metrics=lambda: capacity.read_metrics(s.url), on_level=seen.append)
    assert best == 4
    assert [lv.n for lv in levels] == [1, 2, 4, 8] and seen == levels
    assert "同時 8 題" in why
    assert levels[0].tokens == 4000 and not levels[0].errors
    # 每題的系統提示前面都有不一樣的亂數，前綴快取不會把它們當成同一題
    assert len({x for x in s.systems}) == len(s.systems)


def test_probe_stops_on_errors_and_cap(vllm):
    s = vllm(slots=8, delay=0.2, fail_over=2)
    best, why, levels = capacity.probe(profile(s.url), 16, settings.make_backend)
    assert best == 2 and "出錯" in why and [lv.n for lv in levels] == [1, 2, 4]
    s2 = vllm(slots=8, delay=0.2)
    best, why, levels = capacity.probe(profile(s2.url), 3, settings.make_backend)
    assert best == 2 and [lv.n for lv in levels] == [1, 2] and "上限 3" in why


def test_stop_reason_slow_and_queue():
    prev = capacity.Level(2, per_min=100)
    assert "逾時" in capacity.stop_reason(capacity.Level(4, slowest=40, per_min=300), prev, 60)
    assert "排隊" in capacity.stop_reason(capacity.Level(4, slowest=1, per_min=300, waiting=2), prev, 60)
    assert "15%" in capacity.stop_reason(capacity.Level(4, slowest=1, per_min=110), prev, 60)
    assert capacity.stop_reason(capacity.Level(4, slowest=1, per_min=180), prev, 60) is None


# ---------------------------------------------------------------- 建議值


def test_recommend_takes_minimum():
    p = profile("http://127.0.0.1:8000/v1")
    info = capacity.ServerInfo("vllm", kv_tokens=200_000, max_model_len=32768)
    probed = (8, "測到同時 8 題都還有變快", [capacity.Level(1, tokens=4000)])
    out = capacity.recommend(p, info, memory=(5, "可用記憶體 17.0 GB，保留 2 GB、每個 Forge 最多用 3 GB → 最多 5 個"),
                             probed=probed)
    assert out["recommended"] == 5
    assert any("KV 快取共 200,000 token" in r and "每題用 16,000 token 算" in r and "最多 11 局" in r
               for r in out["reasons"])
    assert any(r.startswith("實測：") for r in out["reasons"])
    # 沒實測：用 /tokenize 的輸入加預估輸出（medium 3000），一樣至少 16k
    out = capacity.recommend(p, info, memory=(None, "讀不到記憶體大小"), prompt_tokens=20_000)
    assert out["recommended"] == capacity.kv_cap(200_000, 23_000) == 7
    # llama-server 的 slot、伺服器忙的提醒、Claude 不實測
    out = capacity.recommend(p, capacity.ServerInfo("llama-server", slots=3, running=1), memory=(8, "x"))
    assert out["recommended"] == 3 and out["warnings"]
    claude = settings.normalize({"name": "C", "backend": "claude", "model": "claude-haiku-5-5"})
    out = capacity.recommend(claude, capacity.ServerInfo("claude"), memory=(8, "x"))
    assert out["recommended"] == capacity.CLAUDE_SUGGEST
    # 實測連一題都不成功
    out = capacity.recommend(p, info, memory=(8, "x"), probed=(0, "同時 1 題時有 1 題出錯", []))
    assert out["recommended"] == 0 and "連一題都問不成功" in out["warnings"][-1]


def test_run_job_records_progress(vllm):
    s = vllm(slots=2, delay=0.2)
    job = capacity.CapacityJob("j1", s.url, probe=True)
    capacity.run_job(job, profile(s.url), memory=(6, "可用記憶體 20.0 GB…→ 最多 6 個"), make_backend=settings.make_backend)
    assert job.status == "done" and job.recommended == 2
    assert [lv["n"] for lv in job.levels] == [1, 2, 4]
    assert job.info["kind"] == "vllm" and job.time
