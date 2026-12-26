"""一台 LLM 伺服器同時可以跑幾局：讀伺服器的設定、實測同時問好幾題、看這台電腦的記憶體，取最小值。

網頁「設定 → LLM 駕駛」的「偵測…」用這裡；結果只是建議，要使用者自己套用、儲存（見 settings.record_check）。

一局同時只有一個請求在等 LLM（Forge 等回答才繼續，一局 99% 以上的時間都在等），所以「同時 N 局」就是
「伺服器同時 N 個請求」，跟停點無關（停點只改變一局打多久）。

建議值是下面幾項的最小值，每一項都寫成一句理由：
1. 伺服器設定（不花資源）：vLLM 的 KV 快取能同時放幾題（/metrics 的 vllm:cache_config_info；每題的大小用
   results/ 裡實際對局的 P90，沒有紀錄時用 DEFAULT_TOKENS），llama-server 開了幾個 slot（/props 的 total_slots）。
   LM Studio、Ollama 讀不到，只靠實測。有實測時 KV 這項只當參考（放不下的請求 vLLM 會排隊、搶占，不會出錯）。
2. 實測（使用者勾選才做，會佔用顯示卡）：題目大小接近實際對局（輸入約 PROBE_INPUT、輸出固定 PROBE_OUTPUT token），
   同時 1、2、4、8… 題各持續送 LEVEL_SECONDS 秒，比每秒輸出的 token。出錯、持續排隊、一題太慢就停；
   沒有明顯變快的級數連續兩級才停。
3. 這台電腦的記憶體：每局一個 Forge（viewer.sysinfo.memory_cap）。
4. 上限 MAX_LLM_PARALLEL。付費平台（Claude、ChatGPT、Gemini）不實測（會花錢），先建議最多 CLOUD_SUGGEST 局。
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
from pathlib import Path
from typing import Any

from . import openai_compat
from .sample import SAMPLE_HELLO, SAMPLE_REQUEST
from .platforms import CLOUD, label
from .settings import MAX_LLM_PARALLEL

LEVELS = (1, 2, 4, 8, 16)  # 實測時同時送幾題（再加上上限本身）
MIN_GAIN = 1.15  # 每秒輸出的 token 比目前最好的那一級多不到 15% 就算沒有變快
NO_GAIN_LIMIT = 2  # 連續這麼多級沒變快才停
PROBE_INPUT = 2_500  # 實測每題的輸入補到大約這麼多 token（實際對局平均約 2,500）
PROBE_OUTPUT = 2_000  # 實測每題輸出這麼多 token（實際對局平均約 2,200、P90 約 3,700，大頭是思考）
LEVEL_SECONDS = 20.0  # 每一級持續送題這麼久
METRICS_INTERVAL = 0.5
QUEUE_AVG = 0.5  # 這一級平均超過這麼多題在排隊才算排隊（vLLM 偶爾短暫排一題是正常的）
QUEUE_SECONDS = 5.0  # 或連續排隊超過這麼多秒
LATENCY_SHARE = 1 / 3  # 照實際對局的輸出長度估，一題的秒數要在逾時的三分之一以內
DEFAULT_OUTPUT_P90 = 3_700  # 沒有對局紀錄時，實際對局每題輸出的 P90
DEFAULT_TOKENS = 8_000  # 沒有對局紀錄時，KV 估計每題用這麼多 token（輸入加輸出）
HISTORY_MIN = 30  # 至少這麼多個決策才用實際的紀錄
HISTORY_MARGIN = 1.25  # 實際紀錄的 P90 多留兩成五
KV_SAFETY = 0.9  # KV 快取只算九成，留一點給波動
CHARS_PER_TOKEN = 2.5  # 讀不到 /tokenize 時，估 token 數用的每 token 字數
CLOUD_SUGGEST = 4


# ---------------------------------------------------------------- 讀伺服器


def parse_metrics(text: str) -> dict | None:
    """vLLM 的 /metrics（Prometheus 文字格式）。不是 vLLM（沒有 vllm: 開頭的指標）回傳 None。

    回傳 running／waiting（目前在算、在排隊的請求數，所有模型加總）、kv_tokens（KV 快取總共幾個 token：
    cache_config_info 標籤的 num_gpu_blocks × block_size）、kv_usage（KV 快取用了幾成，新舊兩種指標名稱）、
    preemptions（開機以來被搶占幾次：KV 快取不夠時 vLLM 會先停掉一題、之後重算）。"""
    out: dict[str, Any] = {"running": 0, "waiting": 0, "kv_tokens": None, "kv_usage": None, "preemptions": None}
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
        elif name in ("vllm:num_preemptions_total", "vllm:num_preemptions"):
            out["preemptions"] = (out["preemptions"] or 0) + int(v)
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
    kind: str  # vllm／llama-server／ollama／unknown，或付費平台（claude／chatgpt／gemini）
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
    if backend in CLOUD:
        return ServerInfo(backend)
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
    slots = openai_compat.total_slots(base, timeout)
    return ServerInfo("llama-server", slots=slots) if slots else ServerInfo("unknown")


def sample_messages(profile: dict) -> tuple[str, str]:
    """範例盤面的 (系統提示, 盤面)，跟駕駛實際送的一樣格式。"""
    from .prompt import deck_block, opponent_name, render_request, system_prompt

    hide = bool(profile.get("hide_opponent"))
    system = system_prompt(profile.get("instructions") or "") + "\n\n" + deck_block(SAMPLE_HELLO, hide)
    user = render_request(copy.deepcopy(SAMPLE_REQUEST), "", {c["name"] for c in SAMPLE_HELLO["deck"]},
                          opponent_name(SAMPLE_HELLO) if hide else None)
    return system, user


def count_prompt_tokens(profile: dict, timeout: float = 5) -> int | None:
    """用 vLLM 的 /tokenize 算範例題的輸入有幾個 token；其他伺服器沒有這個端點，回傳 None。"""
    return count_tokens(profile, *sample_messages(profile), timeout=timeout)


def count_tokens(profile: dict, system: str, user: str, timeout: float = 5) -> int | None:
    """vLLM 的 /tokenize：這組訊息有幾個輸入 token。其他伺服器沒有這個端點，回傳 None。"""
    body = {"model": profile["model"], "messages": [{"role": "system", "content": system},
                                                    {"role": "user", "content": user}]}
    try:
        with openai_compat._open(_root(profile["base_url"]), "/tokenize", body, timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return int(data["count"])
    except (openai_compat.CompatError, OSError, ValueError, KeyError, TypeError):
        return None


# ---------------------------------------------------------------- 實際對局的大小


def _p90(xs: list[int]) -> int:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, math.ceil(len(xs) * 0.9) - 1)]


def decision_stats(results_dir: Path, model: str, *, max_files: int = 300) -> dict | None:
    """這台電腦用這個模型打過的決策（results/ 裡的 decisions.jsonl，帶 usage 的那些）有多大。

    回傳 count（幾個決策）、p90_total（每題輸入加輸出的 P90）、p90_output（輸出的 P90）；
    不到 HISTORY_MIN 個決策回傳 None。重問的每一次嘗試都算一題（伺服器也真的算了那麼多次）。"""
    files: list[Path] = []
    for pattern in ("*/decisions.jsonl", "*/matches/*/decisions.jsonl"):  # 對打、評測／批次、店家賽的比賽
        files += results_dir.glob(pattern)
    try:
        files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        pass
    totals: list[int] = []
    outputs: list[int] = []
    for f in files[:max_files]:
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or rec.get("model") != model:
                continue
            u = rec.get("usage") or {}
            try:
                i, o = int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
            except (TypeError, ValueError, AttributeError):
                continue
            if i > 0 and o > 0:
                totals.append(i + o)
                outputs.append(o)
    if len(totals) < HISTORY_MIN:
        return None
    return {"count": len(totals), "p90_total": _p90(totals), "p90_output": _p90(outputs)}


# ---------------------------------------------------------------- 實測


@dataclass
class Level:
    n: int  # 同時幾題
    wall: float = 0.0  # 這一級從開始送到最後一題回來的秒數
    requests: int = 0  # 回答成功幾題
    mean: float = 0.0  # 每題平均秒數
    slowest: float = 0.0
    tok_s: float = 0.0  # 合計每秒輸出幾個 token（這一級的吞吐量）
    per_req: float = 0.0  # 每一題每秒輸出幾個 token（平均）
    decide: float = 0.0  # 照實際對局的輸出（P90）估，這麼多題同時跑時一題要幾秒
    input_tokens: int = 0  # 每題平均的輸入、輸出 token
    output_tokens: int = 0
    errors: list[str] = field(default_factory=list)
    waiting: int | None = None  # 這一級期間伺服器最多幾題在排隊（vLLM 才有）
    queue_avg: float | None = None  # 平均幾題在排隊
    queue_secs: float | None = None  # 最長連續排隊幾秒
    preemptions: int | None = None  # KV 快取不夠、被搶占重算了幾次


@dataclass
class Ask:
    seconds: float
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


def probe_prompt(profile: dict, *, tokenize: bool, target: int = PROBE_INPUT) -> tuple[str, str]:
    """實測用的 (系統提示, 盤面)：範例盤面補到大約 target 個輸入 token，接近實際對局的大小
    （範例題只有約 1,300 token，實際對局平均約 2,500）。tokenize：用 vLLM 的 /tokenize 算，不然用字數估。"""
    system, user = sample_messages(profile)
    chars = len(system) + len(user)
    base = count_tokens(profile, system, user) if tokenize else None
    est = base or round(chars / CHARS_PER_TOKEN)
    if est < target:
        per_token = chars / base if base else CHARS_PER_TOKEN
        need = max(1, int((target - est) * per_token))
        filler = (user * (need // max(1, len(user)) + 1))[:need]
        user += "\n\n（容量測試：下面重複一次盤面，讓題目大小接近實際對局）\n" + filler
    return system, user


def _post_json(url: str, body: dict, timeout: float) -> dict:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"伺服器回應 {e.code}：{e.read()[:200].decode('utf-8', 'replace')}") from e


def ask_once(profile: dict, system: str, user: str, *, vllm: bool, output: int = PROBE_OUTPUT) -> Ask:
    """直接打伺服器問一題，不經過駕駛（不檢查答案合不合法，只量速度）。固定最多輸出 output 個 token，
    vLLM 再加 min_tokens 讓每題都剛好這麼長（不然每題長短不一，雜訊比差異還大）。
    系統提示最前面加一段亂數，不讓前綴快取把好幾題當成同一題（實際對局每局的牌表都不一樣）。"""
    nonce = f"（容量測試 {uuid.uuid4().hex}）\n"
    messages = [{"role": "system", "content": nonce + system}, {"role": "user", "content": user}]
    timeout = float(profile.get("timeout") or 300)
    t0 = time.perf_counter()
    try:
        if profile["backend"] == "ollama":
            data = _post_json(profile["ollama_host"].rstrip("/") + "/api/chat",
                              {"model": profile["model"], "messages": messages, "stream": False,
                               "options": {"num_ctx": profile.get("num_ctx") or 16384, "num_predict": output}},
                              timeout)
            i, o = data.get("prompt_eval_count"), data.get("eval_count")
        else:
            body = {"model": profile["model"], "messages": messages, "max_tokens": output, "stream": False}
            if vllm:
                body["min_tokens"] = output
            with openai_compat._open(profile["base_url"], "/chat/completions", body, timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            u = data.get("usage") or {}
            i, o = u.get("prompt_tokens"), u.get("completion_tokens")
    except Exception as e:  # noqa: BLE001 — 回報給網頁
        return Ask(time.perf_counter() - t0, f"{type(e).__name__}: {e}")
    return Ask(time.perf_counter() - t0, None, int(i or 0), int(o or 0))


def run_level(profile: dict, n: int, system: str, user: str, *, vllm: bool = False,
              metrics: Callable[[], dict | None] | None = None, seconds: float = LEVEL_SECONDS,
              interval: float = METRICS_INTERVAL, output_p90: int = DEFAULT_OUTPUT_P90,
              cancel: threading.Event | None = None) -> Level:
    """n 個名額各自連續送題，持續 seconds 秒（之後不再送新題，等送出去的回來）。
    metrics 有給（vLLM）時每 interval 秒讀一次，看有沒有排隊、有沒有被搶占。"""
    results: list[Ask] = []
    lock = threading.Lock()
    barrier = threading.Barrier(n + 1)
    deadline = [math.inf]

    def worker() -> None:
        barrier.wait()
        while True:
            r = ask_once(profile, system, user, vllm=vllm)
            with lock:
                results.append(r)
            if r.error or time.perf_counter() >= deadline[0] or (cancel is not None and cancel.is_set()):
                return

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(n)]
    for t in threads:
        t.start()
    deadline[0] = time.perf_counter() + seconds
    barrier.wait()
    t0 = time.perf_counter()
    samples: list[tuple[float, int]] = []
    first = last = None
    while any(t.is_alive() for t in threads):
        if metrics is not None:
            m = metrics()
            if m is not None:
                samples.append((time.perf_counter(), m.get("waiting") or 0))
                first = first if first is not None else m
                last = m
        for t in threads:
            t.join(interval / max(1, len(threads)))
    wall = max(time.perf_counter() - t0, 1e-6)
    ok = [r for r in results if not r.error]
    lv = Level(n, wall=round(wall, 2), requests=len(ok), errors=[r.error for r in results if r.error])
    if ok:
        secs = [r.seconds for r in ok]
        lv.mean, lv.slowest = round(sum(secs) / len(secs), 2), round(max(secs), 2)
        lv.input_tokens = round(sum(r.input_tokens for r in ok) / len(ok))
        lv.output_tokens = round(sum(r.output_tokens for r in ok) / len(ok))
        out = sum(r.output_tokens for r in ok) or len(ok) * PROBE_OUTPUT  # 伺服器沒回報 token 數時用固定長度算
        lv.tok_s = round(out / wall, 1)
        rates = [(r.output_tokens or PROBE_OUTPUT) / r.seconds for r in ok if r.seconds > 0]
        lv.per_req = round(sum(rates) / len(rates), 1) if rates else 0.0
        lv.decide = round(output_p90 / lv.per_req, 1) if lv.per_req else 0.0
    if samples:
        lv.waiting = max(w for _, w in samples)
        lv.queue_avg = round(sum(w for _, w in samples) / len(samples), 2)
        longest, since = 0.0, None
        for t, w in samples:
            if w > 0:
                since = t if since is None else since
                longest = max(longest, t - since)
            else:
                since = None
        lv.queue_secs = round(longest, 1)
    if first is not None and last is not None and first.get("preemptions") is not None:
        lv.preemptions = max(0, int((last.get("preemptions") or 0) - (first.get("preemptions") or 0)))
    return lv


def stop_reason(level: Level, timeout: float) -> str | None:
    """這一級一定不能用的理由（出錯、排隊、太慢）；可以用回傳 None。有沒有變快在 probe 裡比。"""
    if level.errors:
        return f"同時 {level.n} 題時有 {len(level.errors)} 題出錯（{level.errors[0][:120]}）"
    if (level.queue_avg or 0) > QUEUE_AVG or (level.queue_secs or 0) > QUEUE_SECONDS:
        return (f"同時 {level.n} 題時伺服器開始排隊（平均 {level.queue_avg or 0:.1f} 題在等，"
                f"最長連續排隊 {level.queue_secs or 0:.0f} 秒）")
    if level.decide > timeout * LATENCY_SHARE:
        return (f"同時 {level.n} 題時每題每秒只輸出 {level.per_req:.0f} 個 token，照實際對局的輸出長度估一題要 "
                f"{level.decide:.0f} 秒，超過逾時（{timeout:.0f} 秒）的三分之一，碰到長的決策容易逾時")
    if level.slowest > timeout / 2:
        return f"同時 {level.n} 題時最慢一題要 {level.slowest:.0f} 秒，超過逾時（{timeout:.0f} 秒）的一半"
    return None


def levels_to_test(cap: int) -> list[int]:
    """1、2、4、8、16 裡比上限小的，最後加上上限本身（例如上限 6 就測 1、2、4、6）。"""
    cap = max(1, cap)
    return [x for x in LEVELS if x < cap] + [cap]


def probe(profile: dict, cap: int, system: str, user: str, *, vllm: bool = False,
          metrics: Callable[[], dict | None] | None = None, on_level: Callable[[Level], None] | None = None,
          cancel: threading.Event | None = None, seconds: float = LEVEL_SECONDS,
          interval: float = METRICS_INTERVAL, output_p90: int = DEFAULT_OUTPUT_P90) -> tuple[int, str, list[Level]]:
    """一級一級加題數，回傳 (可以同時幾題, 理由, 每一級的結果)。連一題都問不成功時是 0。

    出錯、排隊、太慢就停在上一個能用的級數。每秒輸出的 token 比目前最好的那一級多不到 15% 算沒有變快，
    但不馬上停（一級的雜訊可能就有這麼大），連續兩級都沒變快才停；中間那級沒變快、下一級又明顯變快，就用下一級。"""
    levels: list[Level] = []
    best, best_lv, no_gain, gain_why = 0, None, 0, ""
    timeout = float(profile.get("timeout") or 300)
    for n in levels_to_test(cap):
        if cancel is not None and cancel.is_set():
            return best, "已停止", levels
        lv = run_level(profile, n, system, user, vllm=vllm, metrics=metrics, seconds=seconds, interval=interval,
                       output_p90=output_p90, cancel=cancel)
        levels.append(lv)
        if on_level:
            on_level(lv)
        why = stop_reason(lv, timeout)
        if why:
            return best, why, levels
        if best_lv is None or lv.tok_s >= best_lv.tok_s * MIN_GAIN:
            best, best_lv, no_gain = n, lv, 0
            continue
        no_gain += 1
        gain_why = (f"同時 {n} 題每秒輸出 {lv.tok_s:.0f} 個 token，比同時 {best} 題的 {best_lv.tok_s:.0f} 個"
                    f"多不到 {round((MIN_GAIN - 1) * 100)}%")
        if no_gain >= NO_GAIN_LIMIT:
            return best, gain_why + "，連續兩級都沒有變快", levels
    if no_gain:
        return best, gain_why, levels
    return best, f"測到同時 {best} 題都還有變快（測到上限 {cap} 為止）", levels


# ---------------------------------------------------------------- 建議值


def kv_cap(kv_tokens: int, per_request: int) -> int:
    return max(1, math.floor(kv_tokens * KV_SAFETY / per_request))


def recommend(profile: dict, info: ServerInfo, *, memory: tuple[int | None, str],
              probed: tuple[int, str, list[Level]] | None = None, history: dict | None = None) -> dict:
    """綜合起來的建議值和理由。memory：(這台電腦最多開幾個 Forge, 理由)；history：decision_stats 的結果。

    有實測時以實測為準（實測的題目大小已經接近實際對局），vLLM 的 KV 估計只用來提醒；
    沒實測時 KV 估計就是上限。"""
    caps: list[int] = []
    reasons: list[str] = []
    warnings: list[str] = []
    probed_ok = probed is not None and probed[0] > 0
    kv_hint: int | None = None
    if info.kind in CLOUD:
        caps.append(CLOUD_SUGGEST)
        reasons.append(f"{label(info.kind)} API 的上限看你的用量等級（每分鐘請求數、token 數），先建議最多 {CLOUD_SUGGEST} 局；"
                       "同時跑越多費用不變，只是比較快")
    if info.kind == "vllm":
        if info.kv_tokens:
            if history:
                per = round(history["p90_total"] * HISTORY_MARGIN)
                how = (f"這台電腦用這個模型打過的 {history['count']:,} 個決策，每題輸入加輸出的 P90 是 "
                       f"{history['p90_total']:,} token，多留兩成五算 {per:,} token")
            else:
                per = DEFAULT_TOKENS
                how = f"還沒有這個模型的對局紀錄，每題先用 {per:,} token 算"
            n = kv_cap(info.kv_tokens, per)
            text = f"vLLM 的 KV 快取共 {info.kv_tokens:,} token，{how} → 夠同時 {n} 局"
            if probed_ok:
                kv_hint = n
                reasons.append(text + "（有實測，這項只當參考）")
            else:
                caps.append(n)
                reasons.append(text)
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
        best, why, levels = probed
        size = (f"每題輸入約 {levels[0].input_tokens:,}、輸出 {levels[0].output_tokens:,} token"
                if levels and levels[0].requests else "")
        head = f"實測（{size}）" if size else "實測"
        if best:
            caps.append(best)
        reasons.append(f"{head}：{why} → 最多 {best} 局" if best else f"{head}：{why}")
    if info.busy:
        warnings.append(f"偵測時伺服器上有 {info.busy} 個請求在跑（可能是別人在用），實測的數字會偏低")
    mem, mem_why = memory
    reasons.append("讀不到這台電腦的記憶體大小" if mem is None else f"這台電腦{mem_why}（每局一個 Forge）")
    if mem is not None:
        caps.append(mem)
    caps.append(MAX_LLM_PARALLEL)
    if probed is not None and probed[0] == 0:
        return {"recommended": 0, "reasons": reasons, "warnings": warnings + ["連一題都問不成功，先確認駕駛設定和伺服器"]}
    rec = max(1, min(caps))
    if kv_hint is not None and kv_hint < rec:
        warnings.append(f"照實際對局的大小估，KV 快取只夠同時 {kv_hint} 局；同時跑 {rec} 局時，盤面變大後伺服器"
                        "可能會排隊、變慢。打起來常常有決策逾時（交給 Forge AI）就調低")
    return {"recommended": rec, "reasons": reasons, "warnings": warnings}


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


def run_job(job: CapacityJob, profile: dict, *, memory: tuple[int | None, str], info: ServerInfo | None = None,
            history: dict | None = None, cancel: threading.Event | None = None,
            seconds: float = LEVEL_SECONDS, interval: float = METRICS_INTERVAL) -> None:
    """在背景執行緒跑偵測，進度和結果寫在 job 上。history：decision_stats 的結果（實際對局的大小）。"""
    try:
        info = info or read_server(profile)
        job.info = asdict(info)
        probed = None
        if job.probe and info.kind not in CLOUD:
            caps = [MAX_LLM_PARALLEL] + [c for c in (memory[0], info.slots) if c]
            cap = min(caps)
            vllm = info.kind == "vllm"
            metrics = (lambda: read_metrics(profile["base_url"], 2)) if vllm else None
            todo = levels_to_test(cap)
            job.message = "準備題目…"
            system, user = probe_prompt(profile, tokenize=vllm)
            job.message = "同時 1 題…"

            def on_level(lv: Level) -> None:
                job.levels.append(asdict(lv))
                nxt = next((x for x in todo if x > lv.n), None)
                job.message = f"同時 {nxt} 題…" if nxt else "整理結果…"

            probed = probe(profile, cap, system, user, vllm=vllm, metrics=metrics, on_level=on_level, cancel=cancel,
                           seconds=seconds, interval=interval,
                           output_p90=(history or {}).get("p90_output") or DEFAULT_OUTPUT_P90)
        out = recommend(profile, info, memory=memory, probed=probed, history=history)
        job.recommended, job.reasons, job.warnings = out["recommended"], out["reasons"], out["warnings"]
        job.time = dt.datetime.now().isoformat(timespec="seconds")
        job.status = "done"
        job.message = f"建議同時跑 {job.recommended} 局" if job.recommended else "沒辦法建議"
    except Exception as e:  # noqa: BLE001 — 錯誤要回報給網頁
        job.status = "error"
        job.message = str(e)
