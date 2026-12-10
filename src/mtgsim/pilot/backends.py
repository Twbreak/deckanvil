"""決策後端：forge（全部交給 Forge AI，測流程用）、claude（Claude API）。"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from .prompt import ANSWER_FIELDS, ANSWER_SCHEMA, SYSTEM_PROMPT, deck_block, render_request

# 每百萬 token 的價格（美元）：輸入、輸出、快取讀取。快取寫入（5 分鐘）是輸入的 1.25 倍。
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),  # 快取讀取價格是估計值
}


@dataclass
class Decision:
    answer: dict[str, Any]          # 送回 Java 的欄位；{"delegate": True} 代表交給 Forge AI
    reason: str = ""
    notes: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    cost: float = 0.0
    seconds: float = 0.0
    error: str | None = None
    prompt: str | None = None


class Backend:
    name = "base"
    model: str | None = None

    def start_game(self, hello: dict) -> None:
        pass

    def decide(self, req: dict) -> Decision:
        raise NotImplementedError

    def end_game(self, over: dict) -> None:
        pass


class ForgeBackend(Backend):
    """不呼叫 LLM：每個決策都交給 Forge AI。用來測整條流程（盤面、合法動作、通訊）。"""

    name = "forge"

    def __init__(self, keep_prompts: bool = False):
        self.keep_prompts = keep_prompts
        self.known: set[str] = set()

    def start_game(self, hello: dict) -> None:
        self.known = {c["name"] for c in hello.get("deck", [])}

    def decide(self, req: dict) -> Decision:
        # --keep-prompts 時照樣組出 prompt，方便不花錢檢查模型會看到什麼
        prompt = render_request(req, "", self.known) if self.keep_prompts else None
        return Decision({"delegate": True, "reason": "forge 後端"}, reason="交給 Forge AI", prompt=prompt)


def price(model: str, usage: dict[str, int]) -> float:
    p = PRICES.get(model)
    if not p:
        return 0.0
    inp, out, cache_read = p
    return (usage.get("input_tokens", 0) * inp
            + usage.get("cache_creation_input_tokens", 0) * inp * 1.25
            + usage.get("cache_read_input_tokens", 0) * cache_read
            + usage.get("output_tokens", 0) * out) / 1_000_000


class ClaudeBackend(Backend):
    """Claude API。系統提示加牌表放在快取前綴；每次決策是一個獨立請求，記憶靠 notes。"""

    name = "claude"

    def __init__(self, model: str = "claude-sonnet-5-5", effort: str = "medium",
                 fallbacks: bool = True, timeout: float = 120.0, keep_prompts: bool = False):
        import anthropic

        self.anthropic = anthropic
        self.client = anthropic.Anthropic(timeout=timeout, max_retries=2)
        self.model = model
        self.effort = effort
        self.fallbacks = fallbacks
        self.keep_prompts = keep_prompts
        self.system: list[dict] = []
        self.known: set[str] = set()
        self.notes = ""

    def start_game(self, hello: dict) -> None:
        self.notes = ""
        self.known = {c["name"] for c in hello.get("deck", [])}
        self.system = [
            {"type": "text", "text": SYSTEM_PROMPT},
            {"type": "text", "text": deck_block(hello), "cache_control": {"type": "ephemeral"}},
        ]

    def _call(self, text: str):
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=16000,
            system=self.system,
            messages=[{"role": "user", "content": text}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": ANSWER_SCHEMA}},
        )
        if self.fallbacks and self.model in ("claude-opus-5-5", "claude-sonnet-5-5"):
            return self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        return self.client.messages.create(**kwargs)

    def decide(self, req: dict) -> Decision:
        text = render_request(req, self.notes, self.known)
        t0 = time.perf_counter()
        a = self.anthropic
        try:
            resp = self._call(text)
        except a.RateLimitError as e:
            return self._fail(f"速率限制：{e.message}", t0, text)
        except a.APIStatusError as e:
            return self._fail(f"API 錯誤 {e.status_code}：{e.message}", t0, text)
        except a.APIConnectionError as e:
            return self._fail(f"連線錯誤：{e}", t0, text)
        secs = time.perf_counter() - t0
        u = resp.usage
        usage = {k: int(getattr(u, k, 0) or 0) for k in
                 ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
        cost = price(self.model, usage)
        if resp.stop_reason in ("refusal", "max_tokens"):
            d = self._fail(f"模型停止：{resp.stop_reason}", t0, text)
            d.usage, d.cost = usage, cost
            return d
        raw = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return Decision({}, error=f"回答不是 JSON：{raw[:200]}", usage=usage, cost=cost, seconds=secs,
                            prompt=text if self.keep_prompts else None)
        if data.get("notes"):
            self.notes = str(data["notes"])[:600]
        answer = {k: data.get(k) for k in ANSWER_FIELDS.get(req["kind"], ())}
        return Decision(answer, reason=str(data.get("reason", "")), notes=data.get("notes"), usage=usage,
                        cost=cost, seconds=secs, prompt=text if self.keep_prompts else None)

    def _fail(self, msg: str, t0: float, text: str) -> Decision:
        return Decision({"delegate": True, "reason": msg}, error=msg, seconds=time.perf_counter() - t0,
                        prompt=text if self.keep_prompts else None)


def make_backend(name: str, model: str | None, effort: str, keep_prompts: bool = False) -> Backend:
    if name == "forge":
        return ForgeBackend(keep_prompts=keep_prompts)
    if name == "claude":
        return ClaudeBackend(model=model or "claude-sonnet-5-5", effort=effort, keep_prompts=keep_prompts)
    raise ValueError(f"不認得的後端：{name}（目前有 forge、claude）")
