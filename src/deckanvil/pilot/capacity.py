"""一台 LLM 伺服器同時可以跑幾局：讀伺服器的設定、實測同時問好幾題、看這台電腦的記憶體，取最小值。

網頁「設定 → LLM 駕駛」的「偵測…」用這裡；結果只是建議，要使用者自己套用、儲存（見 settings.record_check）。

建議值是下面幾項的最小值，每一項都寫成一句理由：
1. 伺服器設定（不花資源）：vLLM 的 KV 快取能同時放幾題（/metrics 的 vllm:cache_config_info），
   llama-server 開了幾個 slot（/props 的 total_slots）。LM Studio、Ollama 讀不到，只靠實測。
2. 實測（使用者勾選才做，會佔用顯示卡）：同時送 1、2、4、8、16 題範例盤面，到出錯、太慢、伺服器開始排隊、
   或每分鐘題數不再明顯增加為止。
3. 這台電腦的記憶體：每局一個 Forge（viewer.sysinfo.memory_cap）。
4. 上限 MAX_LLM_PARALLEL。Claude 不實測（會花錢），先建議最多 CLAUDE_SUGGEST 局。
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from . import openai_compat
from .sample import SAMPLE_HELLO, SAMPLE_REQUEST
from .settings import MAX_LLM_PARALLEL

LEVELS = (1, 2, 4, 8, 16)  # 實測時同時送幾題
MIN_GAIN = 1.15  # 每分鐘題數比上一級多不到 15% 就算沒有變快
MIN_TOKENS_PER_REQUEST = 16_000  # 實際對局的盤面比範例大得多，算 KV 快取時每題至少用這麼多
KV_SAFETY = 0.9  # KV 快取只算九成，留一點給前綴快取和波動
OUTPUT_GUESS = {"low": 1_000, "medium": 3_000, "high": 6_000, "xhigh": 8_000, "max": 8_000}  # 沒實測時的輸出預估
CLAUDE_SUGGEST = 4
METRICS_INTERVAL = 0.5


# ---------------------------------------------------------------- 讀伺服器


def parse_metrics(text: str) -> dict | None:
    """vLLM 的 /metrics（Prometheus 文字格式）。不是 vLLM（沒有 vllm: 開頭的指標）回傳 None。

    回傳 running／waiting（目前在算、在排隊的請求數，所有模型加總）、kv_tokens（KV 快取總共幾個 token：
    cache_config_info 標籤的 num_gpu_blocks × block_size）、kv_usage（KV 快取用了幾成，新舊兩種指標名稱）。"""
    out: dict[str, Any] = {"running": 0, "waiting": 0, "kv_tokens": None, "kv_usage": None}
    found = False
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z_:][\w:]*)(\{(.*)\})?\s+(\S+)", line)
        if not m or not m.group(1).startswith("vllm:"):
            continue
        found = True
        name, labels, value = m.group(1), m.group(3) or "", m.group(4)
        try:
            v = float(value)
        except ValueError:
            continue
        if name == "vllm:num_requests_running":
            out["running"] += int(v)
        elif name == "vllm:num_requests_waiting":
            out["waiting"] += int(v)
        elif name in ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc"):
            out["kv_usage"] = max(out["kv_usage"] or 0.0, v)
        elif name == "vllm:cache_config_info":
            lab = dict(re.findall(r'(\w+)="([^"]*)"', labels))
            try:
                blocks, size = int(lab.get("num_gpu_blocks") or 0), int(lab.get("block_size") or 0)
            except ValueError:
                blocks = size = 0
            if blocks and size:
                out["kv_tokens"] = blocks * size
    return out if found else None


def _get_json(url: str, timeout: float) -> Any:
    import urllib.request

    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _get_text(url: str, timeout: float) -> str:
    import urllib.request

    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _root(base_url: str) -> str:
    return re.sub(r"/v1$", "", base_url)


def read_metrics(base_url: str, timeout: float = 3) -> dict | None:
    """讀 vLLM 的 /metrics；連不到或不是 vLLM 回傳 None。"""
    try:
        return parse_metrics(_get_text(_root(base_url) + "/metrics", timeout))
    except (OSError, ValueError):
        return None


@dataclass
class ServerInfo:
    kind: str  # vllm／llama-server／ollama／claude／unknown
    kv_tokens: int | None = None
    max_model_len: int | None = None
    slots: int | None = None  # llama-server 的 total_slots
    running: int | None = None  # 目前在跑的請求（vLLM 才讀得到）
    waiting: int | None = None

    @property
    def busy(self) -> int:
        return (self.running or 0) + (self.waiting or 0)


def read_server(profile: dict, timeout: float = 3) -> ServerInfo:
    """讀伺服器的設定和目前狀態。讀不到的欄位是 None，不丟例外。"""
    backend = profile["backend"]
    if backend == "claude":
        return ServerInfo("claude")
    if backend == "ollama":
        return ServerInfo("ollama")
    base = profile["base_url"]
    metrics = read_metrics(base, timeout)
    if metrics is not None:
        info = ServerInfo("vllm", kv_tokens=metrics["kv_tokens"], running=metrics["running"],
                          waiting=metrics["waiting"])
        try:
            data = _get_json(base + "/models", timeout)
            for m in data.get("data") or []:
                if isinstance(m, dict) and m.get("id") == profile["model"] and m.get("max_model_len"):
                    info.max_model_len = int(m["max_model_len"])
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return info
    try:
        props = _get_json(_root(base) + "/props", timeout)
        if isinstance(props, dict) and props.get("total_slots"):
            return ServerInfo("llama-server", slots=int(props["total_slots"]))
    except (OSError, ValueError, TypeError):
        pass
    return ServerInfo("unknown")


def count_prompt_tokens(profile: dict, timeout: float = 5) -> int | None:
    """用 vLLM 的 /tokenize 算範例題的輸入有幾個 token；其他伺服器沒有這個端點，回傳 None。"""
    from .prompt import deck_block, render_request, system_prompt

    system = system_prompt(profile.get("instructions") or "") + "\n\n" + deck_block(SAMPLE_HELLO)
    user = render_request(copy.deepcopy(SAMPLE_REQUEST), "", {c["name"] for c in SAMPLE_HELLO["deck"]})
    body = {"model": profile["model"], "messages": [{"role": "system", "content": system},
                                                    {"role": "user", "content": user}]}
    try:
        with openai_compat._open(_root(profile["base_url"]), "/tokenize", body, timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return int(data["count"])
    except (openai_compat.CompatError, OSError, ValueError, KeyError, TypeError):
        return None


# ---------------------------------------------------------------- 實測


@dataclass
class Level:
    n: int  # 同時幾題
    wall: float = 0.0  # 從同時送出到最後一題回來的秒數
    mean: float = 0.0  # 每題平均秒數
    slowest: float = 0.0
    per_min: float = 0.0  # 每分鐘回答幾題
    errors: list[str] = field(default_factory=list)
    waiting: int | None = None  # 這一級期間伺服器最多幾題在排隊（vLLM 才有）
    tokens: int = 0  # 每題平均的輸入加輸出 token


def ask_once(profile: dict, make_backend: Callable[[dict], Any]) -> tuple[float, str | None, int]:
    """用範例盤面問一題：(秒數, 錯誤, 輸入加輸出 token)。系統提示最前面加一段亂數，
    不讓伺服器的前綴快取把好幾題當成同一題（實際對局每局的牌表都不一樣）。"""
    t0 = time.perf_counter()
    try:
        backend = make_backend(profile)
    except Exception as e:  # noqa: BLE001 — 回報給網頁
        return time.perf_counter() - t0, str(e), 0
    if hasattr(backend, "unload"):
        backend.unload = False  # Ollama：測完不要卸載模型，使用者可能接著就要開打
    try:
        backend.start_game(copy.deepcopy(SAMPLE_HELLO))
        if isinstance(getattr(backend, "system", None), str):
            backend.system = f"（容量測試 {uuid.uuid4().hex}）\n" + backend.system
        d = backend.decide(copy.deepcopy(SAMPLE_REQUEST))
    except Exception as e:  # noqa: BLE001
        return time.perf_counter() - t0, f"{type(e).__name__}: {e}", 0
    finally:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass
    secs = d.seconds or (time.perf_counter() - t0)
    tokens = int(d.usage.get("input_tokens", 0)) + int(d.usage.get("output_tokens", 0))
    return secs, d.error, tokens


def run_level(profile: dict, n: int, make_backend: Callable[[dict], Any],
              metrics: Callable[[], dict | None] | None = None) -> Level:
    """同時送 n 題。metrics 有給（vLLM）時每 METRICS_INTERVAL 秒讀一次，記下最多幾題在排隊。"""
    results: list[tuple[float, str | None, int]] = []
    lock = threading.Lock()
    barrier = threading.Barrier(n + 1)

    def one() -> None:
        barrier.wait()
        r = ask_once(profile, make_backend)
        with lock:
            results.append(r)

    threads = [threading.Thread(target=one, daemon=True) for _ in range(n)]
    for t in threads:
        t.start()
    barrier.wait()
    t0 = time.perf_counter()
    waiting: int | None = None
    while any(t.is_alive() for t in threads):
        if metrics is not None:
            m = metrics()
            if m is not None:
                waiting = max(waiting or 0, m.get("waiting") or 0)
        for t in threads:
            t.join(METRICS_INTERVAL / max(1, len(threads)))
    wall = max(time.perf_counter() - t0, 1e-6)
    secs = [r[0] for r in results]
    errors = [r[1] for r in results if r[1]]
    return Level(n, wall=round(wall, 2), mean=round(sum(secs) / len(secs), 2), slowest=round(max(secs), 2),
                 per_min=round(len([r for r in results if not r[1]]) / wall * 60, 2), errors=errors,
                 waiting=waiting, tokens=round(sum(r[2] for r in results) / len(results)))


def stop_reason(level: Level, prev: Level | None, timeout: float) -> str | None:
    """這一級不能用的理由（取上一級）；可以用回傳 None。"""
    if level.errors:
        return f"同時 {level.n} 題時有 {len(level.errors)} 題出錯（{level.errors[0][:120]}）"
    if level.slowest > timeout / 2:
        return f"同時 {level.n} 題時最慢一題要 {level.slowest:.0f} 秒，超過逾時（{timeout:.0f} 秒）的一半"
    if level.waiting:
        return f"同時 {level.n} 題時伺服器開始排隊（最多 {level.waiting} 題在等）"
    if prev is not None and level.per_min < prev.per_min * MIN_GAIN:
        return (f"同時 {level.n} 題每分鐘 {level.per_min:.1f} 題，比同時 {prev.n} 題的 {prev.per_min:.1f} 題"
                f"多不到 {round((MIN_GAIN - 1) * 100)}%")
    return None


def probe(profile: dict, cap: int, make_backend: Callable[[dict], Any], *,
          metrics: Callable[[], dict | None] | None = None, on_level: Callable[[Level], None] | None = None,
          cancel: threading.Event | None = None) -> tuple[int, str, list[Level]]:
    """一級一級加題數，回傳 (可以同時幾題, 理由, 每一級的結果)。連一題都問不成功時是 0。"""
    levels: list[Level] = []
    best, prev = 0, None
    timeout = float(profile.get("timeout") or 300)
    for n in [x for x in LEVELS if x <= cap] or [1]:
        if cancel is not None and cancel.is_set():
            return best, "已停止", levels
        lv = run_level(profile, n, make_backend, metrics)
        levels.append(lv)
        if on_level:
            on_level(lv)
        why = stop_reason(lv, prev, timeout)
        if why:
            return best, why, levels
        best, prev = n, lv
    return best, f"測到同時 {best} 題都還有變快（測到上限 {cap} 為止）", levels


# ---------------------------------------------------------------- 建議值


def kv_cap(kv_tokens: int, per_request: int) -> int:
    return max(1, math.floor(kv_tokens * KV_SAFETY / per_request))


def recommend(profile: dict, info: ServerInfo, *, memory: tuple[int | None, str],
              probed: tuple[int, str, list[Level]] | None = None, prompt_tokens: int | None = None) -> dict:
    """綜合起來的建議值和理由。memory：(這台電腦最多開幾個 Forge, 理由)。"""
    caps: list[int] = []
    reasons: list[str] = []
    warnings: list[str] = []
    if info.kind == "claude":
        caps.append(CLAUDE_SUGGEST)
        reasons.append(f"Claude API 的上限看你的用量等級（每分鐘請求數、token 數），先建議最多 {CLAUDE_SUGGEST} 局；"
                       "同時跑越多費用不變，只是比較快")
    if info.kind == "vllm":
        if info.kv_tokens:
            if probed and probed[2] and probed[2][0].tokens:
                measured, how = probed[2][0].tokens, "實測範例題"
            elif prompt_tokens:
                measured = prompt_tokens + OUTPUT_GUESS.get(profile.get("effort") or "medium", 3_000)
                how = "範例題的輸入加上預估的輸出"
            else:
                measured, how = 0, ""
            per = max(measured, MIN_TOKENS_PER_REQUEST)
            n = kv_cap(info.kv_tokens, per)
            caps.append(n)
            detail = f"{how}約 {measured:,} token，實際對局的盤面比較大，每題用 {per:,} token 算" if measured \
                else f"每題用 {per:,} token 算"
            reasons.append(f"vLLM 的 KV 快取共 {info.kv_tokens:,} token，{detail} → 最多 {n} 局")
        else:
            reasons.append("vLLM 沒有回報 KV 快取大小（/metrics 沒有 vllm:cache_config_info）")
        if info.max_model_len:
            reasons.append(f"模型的 context 長度 {info.max_model_len:,} token")
    elif info.kind == "llama-server" and info.slots:
        caps.append(info.slots)
        reasons.append(f"llama-server 開了 {info.slots} 個 slot（-np）→ 最多 {info.slots} 局")
    elif info.kind == "ollama":
        reasons.append("Ollama 讀不到同時處理幾題，要靠實測；想同時跑更多可以調環境變數 OLLAMA_NUM_PARALLEL")
    elif info.kind == "unknown":
        reasons.append("讀不到伺服器設定（不是 vLLM 或 llama-server），要靠實測")
    if probed is not None:
        best, why, _ = probed
        if best:
            caps.append(best)
        reasons.append(f"實測：{why} → 最多 {best} 局" if best else f"實測：{why}")
    if info.busy:
        warnings.append(f"偵測時伺服器上有 {info.busy} 個請求在跑（可能是別人在用），實測的數字會偏低")
    mem, mem_why = memory
    reasons.append("讀不到這台電腦的記憶體大小" if mem is None else f"這台電腦{mem_why}（每局一個 Forge）")
    if mem is not None:
        caps.append(mem)
    caps.append(MAX_LLM_PARALLEL)
    if probed is not None and probed[0] == 0:
        return {"recommended": 0, "reasons": reasons, "warnings": warnings + ["連一題都問不成功，先確認駕駛設定和伺服器"]}
    return {"recommended": max(1, min(caps)), "reasons": reasons, "warnings": warnings}


# ---------------------------------------------------------------- 背景工作（網頁用）


@dataclass
class CapacityJob:
    id: str
    key: str  # 伺服器 key
    probe: bool
    status: str = "running"  # running／done／error
    message: str = "讀伺服器設定…"
    info: dict | None = None
    levels: list[dict] = field(default_factory=list)
    recommended: int | None = None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    time: str = ""

    def to_json(self) -> dict:
        return asdict(self)


def run_job(job: CapacityJob, profile: dict, *, memory: tuple[int | None, str],
            make_backend: Callable[[dict], Any], info: ServerInfo | None = None,
            cancel: threading.Event | None = None) -> None:
    """在背景執行緒跑偵測，進度和結果寫在 job 上。"""
    try:
        info = info or read_server(profile)
        job.info = asdict(info)
        probed = None
        prompt_tokens = None
        if job.probe and info.kind != "claude":
            caps = [MAX_LLM_PARALLEL] + [c for c in (memory[0], info.slots) if c]
            cap = min(caps)
            metrics = (lambda: read_metrics(profile["base_url"], 2)) if info.kind == "vllm" else None
            job.message = "同時 1 題…"

            def on_level(lv: Level) -> None:
                job.levels.append(asdict(lv))
                nxt = next((x for x in LEVELS if x > lv.n and x <= cap), None)
                job.message = f"同時 {nxt} 題…" if nxt else "整理結果…"

            probed = probe(profile, cap, make_backend, metrics=metrics, on_level=on_level, cancel=cancel)
        elif info.kind == "vllm":
            prompt_tokens = count_prompt_tokens(profile)
        out = recommend(profile, info, memory=memory, probed=probed, prompt_tokens=prompt_tokens)
        job.recommended, job.reasons, job.warnings = out["recommended"], out["reasons"], out["warnings"]
        job.time = dt.datetime.now().isoformat(timespec="seconds")
        job.status = "done"
        job.message = f"建議同時跑 {job.recommended} 局" if job.recommended else "沒辦法建議"
    except Exception as e:  # noqa: BLE001 — 錯誤要回報給網頁
        job.status = "error"
        job.message = str(e)
