"""決策後端：forge（全部交給 Forge AI，測流程用）、claude（Claude API）、ollama（本機模型）、
openai（OpenAI 相容伺服器：LM Studio、llama-server…）、chatgpt 和 gemini（官方 API，見 platforms.py）。
外部策略伺服器在 http_policy.py。"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .apikeys import scrub
from .prompt import (ANSWER_FIELDS, OPTIONAL_FIELDS, TRUNCATED, VERSION, answer_fields, answer_problem, answer_schema,
                     deck_block, estimate_tokens, fit_text, format_retry, opponent_name, render_request, system_prompt)
from .protocol import ARRANGE, arrange_problem, model_field, to_engine

# 每百萬 token 的價格（美元）：輸入、輸出、快取讀取。快取寫入（5 分鐘）是輸入的 1.25 倍。
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),  # 快取讀取價格是估計值
    # OpenAI、Gemini：2026-12-26 查的官方價格。算出來的費用是估計，實際以平台的帳單為準
    "gpt-6.3-astra": (8.00, 40.00, 0.40),
    "gpt-6.2-sol": (2.00, 10.00, 0.10),
    "gpt-6.1-terra": (1.00, 5.00, 0.05),
    "gpt-6-luna": (0.10, 0.50, 0.01),
    "gemini-helium": (1.50, 7.50, 0.075),
    "gemini-4-carbon": (4.00, 20.00, 0.20),
    "gemini-4-neon": (3.00, 15.00, 0.15),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-3.8-flash": (1.50, 7.50, 0.15),  # 2027 年起的價格；2026-12-31 以前是一半
    "gemini-3.5-flash-lite": (0.30, 2.50, 0.03),
    "gemini-3.1-flash-lite": (0.25, 1.50, 0.025),
    "gemini-3.1-pro-preview": (2.00, 12.00, 0.20),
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
    # 模型的原始回應（解析前的完整輸出、思考內容、停止原因），寫進訓練檔；沒呼叫模型時是 None
    response: dict[str, Any] | None = None
    model: str | None = None    # 這一題實際回答的模型（外部策略自己說的）；None 就是後端的 model
    reasked: str | None = None  # 第一次因為連線或格式問題失敗、又問了一次時，第一次失敗的原因
    malformed: str | None = None  # 模型有回答，但不符合答案格式（或被截斷）的原因；逾時、連線錯誤、拒答不算
    first_response: dict[str, Any] | None = None  # 又問了一次時，第一次的原始回應


def _response(**fields: Any) -> dict[str, Any]:
    """原始回應只留有值的欄位。"""
    return {k: v for k, v in fields.items() if v not in (None, "")}


def parse_answer(raw: str, kind: str, *, model: bool = False) -> tuple[dict[str, Any] | None, dict[str, Any], str | None]:
    """LLM 輸出的文字 → （要送回 Java 的欄位, 整個 JSON, 錯誤）。

    model 是 True 時讀模型的答案格式（排列類是 arrange，見 protocol.py）再轉成引擎的欄位；外部策略伺服器直接用
    引擎的欄位（False）。

    有錯誤時欄位是 None，呼叫端要交給 Forge AI。以前回傳空答案，Java 端把缺少的 attacks 當成空陣列，
    結果變成「不攻擊」，狀態還記成成功；Ollama 用完 num_ctx、輸出被截斷時就會這樣。
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None, {}, f"回答不是 JSON：{raw[:200]}"
    if not isinstance(data, dict):
        return None, {}, f"回答不是 JSON 物件：{raw[:200]}"
    if model and kind in ARRANGE:
        if problem := arrange_problem(kind, data.get("arrange")):
            return None, data, f"回答格式不對（{problem}）：{raw[:200]}"
        return to_engine(kind, {"arrange": data["arrange"]}), data, None
    answer = {k: data.get(k) for k in ANSWER_FIELDS.get(kind, ()) if k not in OPTIONAL_FIELDS or data.get(k) is not None}
    problem = answer_problem(kind, answer)
    # 不遵守 schema 的後端仍可能輸出「[53]:R」。讓引擎重問，不把付款錯誤轉成委派；其他欄位留著，重問後還是寫錯時引擎會補付款。
    if problem and "pay" in answer and not answer_problem(kind, {**answer, "pay": []}):
        return {**answer, "payment_error": problem}, data, None
    if problem:
        return None, data, f"回答格式不對（{problem}）：{raw[:200]}"
    return answer, data, None


# 打牌指示能用多少 token：context 扣掉系統提示和牌表（開局時算）、最長的一題、思考加答案。
# 最長的一題是三局實際對局量到的（4,782 token）；答案跟 report.OUTPUT_TOKENS 一樣。
QUESTION_TOKENS = 4800
OUTPUT_TOKENS = 4096
MIN_INSTRUCTION_TOKENS = 500  # context 再小也留這麼多
MIN_SHEET_TOKENS = 200  # 打牌指示用剩的不到這麼多時，不放賽前筆記

PASS_STEP = {"kind": "priority", "action": "pass", "pay": [], "modes": [], "x": 0, "targets": []}  # 推演時自動讓過的一步


class Backend:
    tactics = False
    # 賽前筆記（小抄）：開局時從 sheets_dir 找這副牌的，放進系統提示。True 是一定要有，找不到會提醒；
    # None 是有就用；False 不用。只有 settings.make_backend 建的駕駛預設會用
    cheatsheet: bool | None = False
    sheets_dir = Path("results")
    sheet: dict[str, str] | None = None  # 這一局實際放進系統提示的筆記：text、source（資料夾名稱）、length
    sheet_problem: str | None = None  # 要讓使用者知道的：找不到、放不下
    risk = True
    calibration = None
    mcp = None
    name = "base"
    model: str | None = None
    # 停點：什麼時候拿到優先權要問這個後端（見 settings.STOP_LEVELS）；None 用 Java 端的預設（精簡）
    stops: list[str] | None = None
    # 存送出的 prompt：系統提示和每個決策的 prompt 原文寫進訓練檔。prompts_in_decisions 是 True 時 decisions.jsonl
    # 也存一份（CLI 的 --keep-prompts，方便直接打開看）；駕駛設定的 keep_prompts 只寫訓練檔，decisions.jsonl
    # 沒有壓縮，網頁和評測又會整份讀進來，大量對局時會太大
    keep_prompts = False
    prompts_in_decisions = True
    # 讓模型看不到對手的牌組名稱、身分、玩家名稱（駕駛設定的 hide_opponent）。只影響送給模型的文字，訓練檔存的仍是原文
    hide_opponent = False
    known: set[str] = set()  # 自己牌組裡的牌
    notes: str | None = ""
    hidden_name: str | None = None  # 這一局要藏起來的對手名稱
    run: str | None = None  # 這批對局的結果 id（跟網頁結果列表一樣），由 bridge 設定
    opponent_cards: list[str] = []  # 對手到這一題為止秀過的牌，由 bridge 在每個決策之前更新
    paused: str | None = None  # 這一局不再問模型的原因（例如平台的額度用完），之後的決策都交給 Forge AI

    def start_game(self, hello: dict) -> None:
        pass

    def _open_game(self, hello: dict) -> None:
        """會組 prompt 的後端開局時共用：清掉筆記、記下自己的牌和要藏的名稱。"""
        self.notes = ""
        self.known = {c["name"] for c in hello.get("deck", [])}
        if self.tactics:
            self.hide_opponent = True
        self.hidden_name = opponent_name(hello) if self.hide_opponent else None

    # 模型一次能處理多少 token（輸入加輸出）；None 是不限制
    context: int | None = None
    # 上次開局時算的：指示最多放多少 token（None 是不限制）、實際送出的指示、刪短了多少（原本和送出的字數）
    room: int | None = None
    sent_instructions: str | None = None
    trimmed: dict[str, int] | None = None

    def _system_parts(self, hello: dict) -> tuple[str, str]:
        """系統提示的兩段：說明（含打牌指示）、牌表。指示放不下時從後面整行刪，刪了多少記在 trimmed。"""
        text = (getattr(self, "instructions", "") or "").strip()
        deck = deck_block(hello, self.hide_opponent)
        self.room = None
        if self.context:
            output = (getattr(self, "sampling", None) or {}).get("max_tokens") or OUTPUT_TOKENS
            self.room = max(MIN_INSTRUCTION_TOKENS, self.context - estimate_tokens(system_prompt() + deck)
                            - QUESTION_TOKENS - output)
        self.sent_instructions = text if self.room is None else fit_text(text, self.room)
        self.trimmed = ({"from": len(text), "to": len(self.sent_instructions)} if self.sent_instructions != text else None)
        self._find_sheet(hello)
        return system_prompt(self.sent_instructions, self.sheet["text"] if self.sheet else ""), deck

    def _find_sheet(self, hello: dict) -> None:
        """找這副牌的賽前筆記，照打牌指示用剩的長度決定寫法。"""
        self.sheet = self.sheet_problem = None
        if self.cheatsheet is False:
            return
        from ..cheatsheet import find_sheet, fit

        found = find_sheet(self.sheets_dir, hello.get("deck", []), self.model)
        if found is None:
            if self.cheatsheet:
                self.sheet_problem = "找不到這副牌的賽前筆記，這次沒有用；先用 deckanvil cheatsheet 產生（牌表換過牌也要重新產生）"
            return
        path, notes = found
        left = None if self.room is None else self.room - estimate_tokens(self.sent_instructions or "")
        if left is not None and left < MIN_SHEET_TOKENS:
            self.sheet_problem = f"{self.model} 的 context 放不下賽前筆記，這次沒有用"
            return
        text, length = fit(notes, left)
        if text:
            self.sheet = {"text": text, "source": path.parent.name, "length": length}
        if length == "cut":
            self.sheet_problem = f"{self.model} 的 context 放不下全部的賽前筆記，只放了前面幾條"

    def _render(self, req: dict) -> str:
        return render_request(req, self.notes or "", self.known, self.hidden_name) + self._suffix

    def decide(self, req: dict) -> Decision:
        raise NotImplementedError

    def ask(self, req: dict) -> Decision:
        """問一題；答案不符合格式就擋下來，附上原因再問一次（見 check_format）。"""
        return self.check_format(req, self.decide(req))

    def check_format(self, req: dict, first: Decision) -> Decision:
        """答案不符合格式時不送進引擎：附上原因再問一次，記在 reasked 和 first_response。還是不對才交給 Forge AI。

        只管格式（不是 JSON、缺欄位、型別不對、被截斷）。答案合不合規則由引擎檢查，它有自己的重問次數。"""
        if not first.malformed:
            return first
        self._suffix, self._brief = format_retry(first.malformed), first.malformed.startswith(TRUNCATED)
        try:
            d = self.decide(req)
        finally:
            self._suffix, self._brief = "", False
        d.usage = {k: first.usage.get(k, 0) + d.usage.get(k, 0) for k in {**first.usage, **d.usage}}
        d.cost += first.cost
        d.seconds += first.seconds
        d.reasked, d.first_response = first.malformed, first.response
        return d

    _suffix = ""
    _brief = False  # 上一次想太久、答案被截斷：能關掉思考的後端這一次先不思考
    # 戰術推演時覆寫這一題的 schema；None 時照題型用最小 schema（prompt.answer_schema）
    _schema: dict | None = None
    # 排列類的 schema 要不要依每一題的候選收緊（protocol.arrange_schema）。只看這個服務處理 schema 的方式，不看是哪個模型
    question_schema = True

    def _schema_for(self, req: dict) -> dict:
        return self._schema or answer_schema(req["kind"], req if self.question_schema else None)

    def decide_with_tools(self, req: dict, rpc) -> Decision:
        """各模型共用結構化工具請求。只有最後一次回答能修改筆記或送入實戰。

        三種額度分開算（見 prompt.MAX_SIMULATIONS、MAX_FORMAT_FIXES、MAX_CONTINUATIONS）：送新路線去 Forge 推演的次數、
        請求格式不對沒有執行就退回的次數、只接續原有路線（resume／repair）的次數。推演次數用完但還有路線可以接續時，
        只能接續；格式修正用完，或沒有能做的，就只問實戰答案。每一次沒有回答實戰都會用掉其中一種額度，所以一定會結束。"""
        from .prompt import (FOLLOWUP_RULES, MAX_CONTINUATIONS, MAX_FORMAT_FIXES, MAX_SIMULATIONS, TACTICAL_FINAL, TACTICAL_PROBLEMS,
                             TACTICAL_RESULT, TACTICAL_RULES, budget_line, continuation, followup_schema,
                             preview_options, response_context, tactical_schema)
        from .errors import error, with_ids
        from .opponent import advice
        from .tactics import RESPONSE_FIELDS, PlanError, expand_move

        notes = self.notes
        usage = {}
        cost = 0.0
        start = time.perf_counter()
        history = []   # 推演路線的結果（步驟照模型的寫法），line_id 從 1 起，resume／repair 用這個編號
        pending = {}   # 路線編號 → 那條路線停下來等補選的題目
        problems = []  # 沒有執行的請求（格式錯誤、工具失敗），不佔路線編號
        sims = fixes = conts = 0
        context = response_context(req, self.opponent_cards, risk=self.risk, factors=self.calibration)
        self.mcp = rpc
        try:
            while True:
                open_lines = conts < MAX_CONTINUATIONS and any(continuation(r)[0] for r in history)
                final = fixes >= MAX_FORMAT_FIXES or sims >= MAX_SIMULATIONS and not open_lines
                if final:
                    self._schema = answer_schema("priority")
                    self._suffix = ("\n" + TACTICAL_FINAL + "\n"
                                    + (advice(req, self.opponent_cards, self.calibration) if self.risk else ''))
                else:
                    self._schema = tactical_schema(req)
                    if open_lines:
                        self._schema = followup_schema(self._schema, history, pending if self.question_schema else None,
                                                       new_lines=sims < MAX_SIMULATIONS)
                    self._suffix = (TACTICAL_RULES + context + preview_options(req)
                                    + budget_line(MAX_SIMULATIONS - sims, MAX_FORMAT_FIXES - fixes, MAX_CONTINUATIONS - conts))
                    if open_lines:
                        self._suffix += FOLLOWUP_RULES
                if problems:
                    self._suffix += "\n" + TACTICAL_PROBLEMS + "\n" + json.dumps(problems, ensure_ascii=False)
                if history:
                    self._suffix += "\n" + TACTICAL_RESULT + "\n" + json.dumps(history, ensure_ascii=False)
                d = self.decide(req)
                for k, v in d.usage.items():
                    usage[k] = usage.get(k, 0) + v
                cost += d.cost
                raw = (d.response or {}).get("content")
                data = parse_answer(raw, "priority")[1] if raw else {}
                lines = data.get("simulate") if isinstance(data, dict) else None
                intent = data.get("intent") if isinstance(data, dict) else None
                if final and (lines or intent == "compare"):
                    # 不支援嚴格 schema 的伺服器可能仍送推演。禁止誤執行假設動作。
                    self.notes = notes
                    d.answer = {"action": "pass"}
                    d.notes = None
                    d.error = "模型未在推演上限內提交實戰動作，讓過"
                if final or (not lines and intent != "compare"):
                    d.usage, d.cost, d.seconds = usage, cost, time.perf_counter() - start
                    if d.response is not None:
                        d.response["tactical_prompt"] = self._suffix
                        d.response["budget"] = {"simulations": sims, "format_fixes": fixes, "continuations": conts}
                        if problems:
                            d.response["plan_errors"] = problems
                    return d
                self.notes = notes
                if intent == "play" or not lines:
                    fixes += 1
                    problems.append(error("INVALID_PLAN_FORMAT", "intent",
                                          message="compare 要提供 simulate 路線，play 則填 []。請重新選擇。"))
                    continue
                extending = False
                try:
                    if not isinstance(lines, list):
                        raise PlanError("simulate 要是陣列")
                    if len(lines) > 4:
                        raise PlanError("最多四條路線")
                    flat = [isinstance(move, dict) for move in lines]
                    extending = all(flat) and all("resume" in m or "repair" in m for m in lines)
                    if extending and conts >= MAX_CONTINUATIONS:
                        raise PlanError("補選或修正付款的次數已用完")
                    if not extending and sims >= MAX_SIMULATIONS:
                        raise PlanError("推演次數已用完，只能用 resume 或 repair 接續原有的路線")
                    if all(flat):
                        lines = [expand_move(move, history) for move in lines]
                    elif any(flat):
                        raise PlanError("扁平格式和進階格式不可混用")
                    plans = []
                    asked = [pending.get(move.get("resume")) if isinstance(move, dict) else None
                             for move in data["simulate"]]  # 接續的路線最後一步在回答哪一題
                    for line in lines:
                        if not isinstance(line, list) or not all(isinstance(s, dict) and "kind" in s for s in line):
                            raise PlanError("進階格式每條路線是步驟陣列，每一步都要填 kind")
                        plan = []
                        for step in line:
                            kind = step["kind"]
                            if kind != "response" and kind not in ANSWER_FIELDS:
                                raise PlanError(f"不支援的 kind「{str(kind)[:30]}」", "kind")
                            fields = RESPONSE_FIELDS if kind == "response" else answer_fields(kind)
                            plan.append({"kind": kind, **{k: step[k] for k in fields if k in step}})
                            if kind in ARRANGE and (problem := arrange_problem(kind, step.get("arrange"))):
                                raise PlanError(problem, "arrange")
                        plans.append(plan)
                    # 工具收引擎的欄位，歷程留模型自己的寫法
                    result = rpc("tools/call", {"name": "forge_simulate", "arguments": {
                        "lines": [[to_engine(step["kind"], step) for step in plan] for plan in plans]}})
                    if result["isError"]:
                        info = (result.get("structuredContent") or {}).get("error")
                        if info and info.get("code") == "INVALID_PLAN_FORMAT":
                            fixes += 1
                            problems.append(info)
                        else:  # 工具自己失敗（逾時、無法重播）也算一次推演，避免一直重送
                            sims, conts = (sims, conts + 1) if extending else (sims + 1, conts)
                            problems.append({"message": result["content"][0]["text"]})
                        continue
                    sims, conts = (sims, conts + 1) if extending else (sims + 1, conts)
                    for plan, choice, row in zip(plans, asked, result["structuredContent"]["results"], strict=True):
                        obs = row.pop("decision", None)
                        used, path, wrong = row.pop("used", None), row.pop("path", None), row.pop("mismatch", None)
                        if wrong:  # 停在對不上的那一步：路線只留走過的，接續時從這裡開始
                            row["stopped"] = (f"第 {wrong['step']} 步你寫的是 {wrong['planned']}，但現在要決定的是 {wrong['asked']}。"
                                              "這一步和後面的步驟都沒有執行，請接著補選")
                            plan = plan[:used]
                        elif isinstance(row.get("error"), dict) and used and len(plan) > 1:
                            row["error"] = {**row["error"], "step": used}
                        if path and row.get("status") == "needs_choice":
                            # 自動讓過的也寫進路線：接續時從頭重走，少了這些會停在更早的時機
                            plan = [PASS_STEP if i < 0 else plan[i] for i in path]
                        if obs:
                            row["kind"] = obs["kind"]
                            row["view"] = render_request(obs, "", self.known, self.hidden_name)
                            if row.get("status") == "needs_choice":
                                pending[len(history) + 1] = obs
                        if isinstance(row.get("error"), dict):
                            # 接續的路線只多一步，退回的就是那一步，可以指出錯的編號。其他路線只換欄位名稱
                            if choice:
                                row["error"] = with_ids(row["error"], choice, to_engine(plan[-1]["kind"], plan[-1]))
                            elif kinds := [s["kind"] for s in plan if model_field(s["kind"], row["error"].get("field")) == "arrange"]:
                                row["error"] = {**row["error"], "field": model_field(kinds[0], row["error"]["field"])}
                        entry = {"line_id": len(history) + 1, "line": plan, **row}
                        key, fields = continuation(entry)
                        if key:
                            entry["continue_with"] = f"{key}={entry['line_id']}, " + ", ".join(fields)
                        history.append(entry)
                except PlanError as exc:
                    # 格式錯誤講出原因，模型下一輪才知道要改哪裡；沒有執行，不算推演次數
                    fixes += 1
                    problems.append(exc.info)
                except (KeyError, TypeError, ValueError, OSError):
                    sims, conts = (sims, conts + 1) if extending else (sims + 1, conts)
                    problems.append({"message": "推演失敗，請檢查步驟或直接決定"})
        finally:
            self.mcp = None
            self._suffix = ""
            self._schema = None

    def memory(self) -> dict[str, Any]:
        """這一題的記憶，會隨對局改變：之前留下的筆記、對手到這一題為止秀過的牌（prompt.py 只用筆記）。

        訓練檔每個決策存一份，之後只靠紀錄就能重組當時的 prompt（見 records.rebuild_prompt）。"""
        return {"notes": self.notes or "", "known_cards": list(self.opponent_cards)}

    def config(self) -> dict[str, Any]:
        """這個駕駛的設定，寫進訓練檔的開局資料。額外指示會放進系統提示，重組系統提示要用；
        prompt_version 是組 prompt 的 prompt.py 版本，重組時靠它發現 prompt 改過。"""
        sent = self.sent_instructions
        return {"backend": self.name, "model": self.model, "effort": getattr(self, "effort", None),
                "instructions": (getattr(self, "instructions", "") or "") if sent is None else sent, "stops": self.stops,
                "prompt_version": VERSION, **({"instructions_trimmed": self.trimmed} if self.trimmed else {}), **({"hide_opponent": True} if self.hide_opponent else {}),
                **({"tactics": True} if self.tactics else {}),
                **({"cheatsheet_text": self.sheet["text"], "cheatsheet_source": self.sheet["source"],
                    "cheatsheet_length": self.sheet["length"]} if self.sheet else {})}

    def sent_system(self) -> str | None:
        """這一局送給模型的系統提示全文；不呼叫模型的後端是 None。Claude 分兩段送，這裡接成一段，
        跟 records.rebuild_system 一樣。"""
        system = getattr(self, "system", None)
        if isinstance(system, list):
            system = "\n\n".join(b["text"] for b in system)
        return system or None

    def end_game(self, over: dict) -> None:
        pass

    def close(self) -> None:
        """整批對局結束時呼叫（例如讓本機模型釋放 VRAM）。"""


class ForgeBackend(Backend):
    """不呼叫 LLM：每個決策都交給 Forge AI。用來測整條流程（盤面、合法動作、通訊）。"""

    name = "forge"

    def __init__(self, keep_prompts: bool = False):
        self.keep_prompts = keep_prompts

    def start_game(self, hello: dict) -> None:
        self._open_game(hello)

    def decide(self, req: dict) -> Decision:
        # --keep-prompts 時照樣組出 prompt，方便不花錢檢查模型會看到什麼
        prompt = self._render(req) if self.keep_prompts else None
        return Decision({"delegate": True, "reason": "forge 後端"}, reason="交給 Forge AI", prompt=prompt)


class PassBackend(Backend):
    """不呼叫 LLM、什麼都不做的駕駛：拿到優先權一律讓過（不下地、不施放），不攻擊、不阻擋、留起手牌；
    要選牌放到牌庫底時交給 Forge AI。明顯比任何正常駕駛弱，給評測和配對比較當「一定比較弱」的對照組。"""

    name = "pass"

    def decide(self, req: dict) -> Decision:
        kind = req.get("kind")
        if kind == "mulligan":
            answer: dict[str, Any] = {"keep": True}
        elif kind == "attack":
            answer = {"attacks": []}
        elif kind == "block":
            answer = {"blocks": []}
        elif kind == "priority" and any(a.get("id") == "pass" for a in req.get("actions") or []):
            answer = {"action": "pass"}
        else:
            return Decision({"delegate": True, "reason": "pass 駕駛：交給 Forge AI"}, reason="交給 Forge AI")
        return Decision(answer, reason="pass 駕駛：什麼都不做")


# Claude 結構化輸出不支援這些限制，送出會被 API 退回（400）。其他後端照原樣送，限制仍有效。
# https://platform.claude.com/docs/en/build-with-claude/structured-outputs/schema-rules
_CLAUDE_UNSUPPORTED = frozenset({"minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum",
                                 "exclusiveMaximum", "multipleOf", "maxItems", "uniqueItems"})


def claude_schema(schema: Any) -> Any:
    """拿掉 Claude 不支援的限制，結構不變。properties 底下是欄位名稱，不當成關鍵字處理。"""
    if isinstance(schema, list):
        return [claude_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key in _CLAUDE_UNSUPPORTED or key == "minItems" and value > 1:
            continue
        if key in ("properties", "$defs", "definitions"):
            out[key] = {name: claude_schema(s) for name, s in value.items()}
        else:
            out[key] = claude_schema(value)
    return out


def price(model: str, usage: dict[str, int]) -> float:
    p = PRICES.get(model) or PRICES.get(re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model))  # 帶日期的是同一個模型的固定版本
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
    context = 200_000
    # API 每換一份 schema 就要重新編譯，送太多種還會被限流，所以排列類的題目用依題型的版本
    # https://platform.claude.com/docs/en/build-with-claude/structured-outputs/later-models
    question_schema = False

    def __init__(self, model: str = "claude-sonnet-5-5", effort: str = "medium", instructions: str = "",
                 fallbacks: bool = True, timeout: float = 120.0, keep_prompts: bool = False):
        import anthropic

        from .apikeys import claude_client

        self.anthropic = anthropic
        self.client = claude_client(timeout)
        self.model = model
        self.effort = effort
        self.instructions = instructions
        self.fallbacks = fallbacks
        self.keep_prompts = keep_prompts
        self.system: list[dict] = []

    def start_game(self, hello: dict) -> None:
        self._open_game(hello)
        rules, deck = self._system_parts(hello)
        self.system = [
            {"type": "text", "text": rules},
            {"type": "text", "text": deck, "cache_control": {"type": "ephemeral"}},
        ]

    def config(self) -> dict[str, Any]:
        return dict(super().config(), fallbacks=self.fallbacks)

    def _call(self, text: str, schema: dict):
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=16000,
            system=self.system,
            messages=[{"role": "user", "content": text}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": claude_schema(schema)}},
        )
        if self.fallbacks and self.model in ("claude-opus-5-5", "claude-sonnet-5-5"):
            return self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        return self.client.messages.create(**kwargs)

    def decide(self, req: dict) -> Decision:
        text = self._render(req)
        t0 = time.perf_counter()
        a = self.anthropic
        try:
            resp = self._call(text, self._schema_for(req))
        except a.RateLimitError as e:
            return self._fail(scrub(f"速率限制：{e.message}"), t0, text)
        except a.APIStatusError as e:
            return self._fail(scrub(f"API 錯誤 {e.status_code}：{e.message}"), t0, text)
        except a.APIConnectionError as e:
            return self._fail(scrub(f"連線錯誤：{e}"), t0, text)
        secs = time.perf_counter() - t0
        u = resp.usage
        usage = {k: int(getattr(u, k, 0) or 0) for k in
                 ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
        cost = price(self.model, usage)
        raw = next((b.text for b in resp.content if b.type == "text"), "")
        thinking = "\n".join(getattr(b, "thinking", "") or "" for b in resp.content if b.type == "thinking")
        response = _response(content=raw, thinking=thinking, stop_reason=resp.stop_reason)
        if resp.stop_reason in ("refusal", "max_tokens"):
            cut = resp.stop_reason == "max_tokens"
            d = self._fail(f"{TRUNCATED}（max_tokens）" if cut else f"模型停止：{resp.stop_reason}", t0, text)
            d.usage, d.cost, d.response = usage, cost, response
            d.malformed = d.error if cut else None
            return d
        answer, data, problem = parse_answer(raw, req["kind"], model=True)
        if answer is None:
            d = self._fail(problem, t0, text)
            d.usage, d.cost, d.response, d.malformed = usage, cost, response, problem
            return d
        if data.get("notes"):
            self.notes = str(data["notes"])[:600]
        return Decision(answer, reason=str(data.get("reason", "")), notes=data.get("notes"), usage=usage,
                        cost=cost, seconds=secs, prompt=text if self.keep_prompts else None, response=response)

    def _fail(self, msg: str, t0: float, text: str) -> Decision:
        return Decision({"delegate": True, "reason": msg}, error=msg, seconds=time.perf_counter() - t0,
                        prompt=text if self.keep_prompts else None)


class OllamaBackend(Backend):
    """本機模型（Ollama /api/chat）。用 format 傳 JSON schema 強制輸出格式；免費，但打牌品質比較差。"""

    name = "ollama"
    # close() 時要不要請 Ollama 卸載模型。viewer 平行跑好幾局（或對打和店家賽同時用同一個 Ollama）時改成 False，
    # 等那個 Ollama 的名額都還回來才卸載（unload_ollama），不然先打完的那局會把別人正在用的模型卸掉
    unload = True

    def __init__(self, model: str = "gemma4:26b", effort: str = "medium", instructions: str = "",
                 host: str = "http://127.0.0.1:11434", num_ctx: int = 16384, timeout: float = 300.0,
                 keep_prompts: bool = False):
        self.model = model
        self.effort = effort
        self.instructions = instructions
        self.host = host.rstrip("/")
        self.num_ctx = num_ctx
        self.timeout = timeout
        self.keep_prompts = keep_prompts
        self.system = ""
        self.think: bool | str | None = None
        tags = self._post_get("/api/tags")
        found = next((m for m in tags.get("models", []) if m.get("name") == model or m.get("model") == model), None)
        if found is None:
            names = "、".join(m.get("name", "?") for m in tags.get("models", []))
            raise RuntimeError(f"Ollama 沒有模型 {model}，目前有：{names}（用 ollama pull {model} 下載）")
        if "thinking" in (found.get("capabilities") or []):
            # gpt-oss 吃 low/medium/high，其他有思考能力的模型只吃 true/false
            if model.startswith("gpt-oss"):
                self.think = {"xhigh": "high", "max": "high"}.get(effort, effort)
            else:
                self.think = effort != "low"

    def _post(self, path: str, body: dict, timeout: float | None = None) -> dict:
        import urllib.error
        import urllib.request

        req = urllib.request.Request(self.host + path, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"Ollama 回應 {e.code}：{detail}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"連不到 Ollama（{self.host}）：{e.reason}") from e

    def _post_get(self, path: str) -> dict:
        import urllib.error
        import urllib.request

        try:
            with urllib.request.urlopen(self.host + path, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.URLError as e:
            raise RuntimeError(f"連不到 Ollama（{self.host}），請確認 Ollama 有在執行：{e.reason}") from e

    @property
    def context(self) -> int:
        return self.num_ctx

    def config(self) -> dict[str, Any]:
        return dict(super().config(), host=self.host, num_ctx=self.num_ctx, think=self.think)

    def close(self) -> None:
        # 打完就卸載模型，把 VRAM 還給其他程式
        if self.unload:
            unload_ollama(self.host, self.model)

    def start_game(self, hello: dict) -> None:
        self._open_game(hello)
        # 系統提示放前面且每次一樣，Ollama 會重用這段前綴的 KV 快取
        self.system = "\n\n".join(self._system_parts(hello))

    def decide(self, req: dict) -> Decision:
        text = self._render(req)
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": self.system}, {"role": "user", "content": text}],
            "format": self._schema_for(req),
            "stream": False,
            "keep_alive": "30m",
            "options": {"num_ctx": self.num_ctx},
        }
        if self.think is not None:
            body["think"] = self.think if not self._brief else "low" if isinstance(self.think, str) else False
        t0 = time.perf_counter()
        try:
            resp = self._post("/api/chat", body)
        except (RuntimeError, TimeoutError, OSError) as e:
            return Decision({"delegate": True, "reason": str(e)}, error=str(e), seconds=time.perf_counter() - t0,
                            prompt=text if self.keep_prompts else None)
        secs = time.perf_counter() - t0
        usage = {"input_tokens": int(resp.get("prompt_eval_count") or 0),
                 "output_tokens": int(resp.get("eval_count") or 0)}
        message = resp.get("message") or {}
        raw = message.get("content", "")
        response = _response(content=raw, thinking=message.get("thinking"), done_reason=resp.get("done_reason"))
        answer, data, problem = parse_answer(raw, req["kind"], model=True)
        if answer is None:
            if resp.get("done_reason") == "length":
                problem = f"{TRUNCATED}（num_ctx {self.num_ctx} 不夠），{problem}"
            return Decision({"delegate": True, "reason": problem}, error=problem, usage=usage, seconds=secs,
                            prompt=text if self.keep_prompts else None, response=response, malformed=problem)
        if data.get("notes"):
            self.notes = str(data["notes"])[:600]
        return Decision(answer, reason=str(data.get("reason", "")), notes=data.get("notes"), usage=usage,
                        seconds=secs, prompt=text if self.keep_prompts else None, response=response)


def unload_ollama(host: str, model: str) -> None:
    """請 Ollama 卸載模型（keep_alive 0）。連不到就算了。"""
    import urllib.request

    req = urllib.request.Request(host.rstrip("/") + "/api/generate",
                                 data=json.dumps({"model": model, "keep_alive": 0}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
    except OSError:
        pass


class OpenAICompatBackend(Backend):
    """OpenAI 相容的 Chat Completions 端點（LM Studio、llama.cpp 的 llama-server、vLLM…）。

    用 response_format 傳 JSON schema 強制輸出格式。context 長度要在伺服器那邊設定（LM Studio 載入模型時、
    llama-server 的 -c），API 沒辦法指定。Ollama 請用 OllamaBackend，理由見 openai_compat.OLLAMA_HINT。
    """

    name = "openai"
    label = "OpenAI 相容伺服器"

    def __init__(self, model: str, effort: str = "medium", instructions: str = "",
                 base_url: str = "http://127.0.0.1:1234/v1", timeout: float = 300.0, keep_prompts: bool = False,
                 sampling: dict[str, Any] | None = None, num_ctx: int = 16384):
        from . import openai_compat as oc

        self.oc = oc
        try:
            self.base_url = oc.check_base_url(base_url)
        except ValueError as e:
            raise RuntimeError(str(e)) from None
        self.model = model
        self.effort = effort
        self.instructions = instructions
        self.timeout = timeout
        self.keep_prompts = keep_prompts
        # 伺服器拒絕 reasoning_effort（模型不會思考）後就不再送
        self.reasoning: str | None = oc.reasoning_effort(effort)
        # 取樣參數和 chat_template_kwargs（見 settings.SAMPLING）：原樣放進每個請求；沒設定的不送，用伺服器的預設
        self.sampling = dict(sampling or {})
        self.system = ""
        info = oc.list_models(self.base_url)  # 連到 Ollama 時 ok 也是 False，error 說明要改用 Ollama 後端
        if not info["ok"]:
            raise RuntimeError(info["error"])
        ids = [m["id"] for m in info["models"]]
        if ids and model not in ids:
            raise RuntimeError(f"{self.base_url} 沒有模型 {model}，目前有：{'、'.join(ids)}")
        # 伺服器說的模型資訊：同一個名稱可能換過模型檔或 context 長度，記下來才看得出來
        self.server_model = {k: v for m in info["models"] if m["id"] == model for k, v in m.items() if k != "id"}
        if self.server_model.get("owned_by") == "llamacpp" and (slots := oc.total_slots(self.base_url)):
            self.server_model["slots"] = slots
        # 伺服器有說（vLLM）就用它的，不然用設定裡填的
        self.context = int(self.server_model.get("max_model_len") or num_ctx)

    def config(self) -> dict[str, Any]:
        out = dict(super().config(), base_url=self.base_url, reasoning_effort=self.reasoning, **self.sampling)
        if self.server_model:
            out["server_model"] = self.server_model
        return out

    def start_game(self, hello: dict) -> None:
        self._open_game(hello)
        # 系統提示放前面且每次一樣，伺服器可以重用這段前綴的 KV 快取（llama-server、LM Studio 預設都會）
        self.system = "\n\n".join(self._system_parts(hello))

    def _send(self, text: str, schema: dict) -> dict:
        """問一次，回傳 Chat Completions 的回應 JSON。"""
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": self.system}, {"role": "user", "content": text}],
            "response_format": self.oc.response_format(schema),
            **self.sampling,
        }
        if self.reasoning:
            body["reasoning_effort"] = self.reasoning
        resp, dropped = self.oc.chat(self.base_url, body, self.timeout)
        if dropped:
            self.reasoning = None
        return resp

    def _usage(self, u: dict) -> tuple[dict[str, int], float]:
        """（用了幾個 token, 費用）。"""
        return {"input_tokens": int(u.get("prompt_tokens") or 0), "output_tokens": int(u.get("completion_tokens") or 0)}, 0.0

    def _refusal(self, choice: dict) -> str | None:
        """模型拒絕回答的原因（不是格式問題，不用再問一次）。"""
        return None

    def _limit(self) -> str:
        limit = self.sampling.get("max_tokens")
        return f"max_tokens {limit} 或伺服器的 context 長度不夠" if limit else "伺服器的 context 長度不夠"

    def decide(self, req: dict) -> Decision:
        text = self._render(req)
        t0 = time.perf_counter()
        prompt = text if self.keep_prompts else None
        try:
            resp = self._send(text, self._schema_for(req))
        except (self.oc.CompatError, TimeoutError, OSError, ValueError) as e:
            msg = f"{self.label}：{e}" if not isinstance(e, TimeoutError) else f"超過 {self.timeout:.0f} 秒沒有回應"
            return Decision({"delegate": True, "reason": msg}, error=msg, seconds=time.perf_counter() - t0, prompt=prompt)
        secs = time.perf_counter() - t0
        usage, cost = self._usage(resp.get("usage") or {})
        choice = (resp.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        raw = message.get("content") or ""
        # 思考內容：vLLM 放在 reasoning，llama-server、LM Studio 放在 reasoning_content
        response = _response(content=raw, reasoning=message.get("reasoning") or message.get("reasoning_content"),
                             finish_reason=choice.get("finish_reason"))
        if refused := self._refusal(choice):
            return Decision({"delegate": True, "reason": refused}, error=refused, usage=usage, cost=cost, seconds=secs,
                            prompt=prompt, response=response)
        answer, data, problem = parse_answer(raw, req["kind"], model=True)
        if answer is None:
            if choice.get("finish_reason") == "length":
                problem = f"{TRUNCATED}（{self._limit()}），{problem}"
            return Decision({"delegate": True, "reason": problem}, error=problem, usage=usage, cost=cost, seconds=secs,
                            prompt=prompt, response=response, malformed=problem)
        if data.get("notes"):
            self.notes = str(data["notes"])[:600]
        return Decision(answer, reason=str(data.get("reason", "")), notes=data.get("notes"), usage=usage, cost=cost,
                        seconds=secs, prompt=prompt, response=response)


class PlatformBackend(OpenAICompatBackend):
    """ChatGPT 和 Gemini 的官方 API。金鑰從系統的密碼庫讀，網址寫死在 platforms.BASE_URLS，都不寫進設定和紀錄。"""

    context = 200_000
    question_schema = False  # OpenAI 每份新的 schema 第一次都要多等；理由跟 ClaudeBackend 一樣

    def __init__(self, platform: str, model: str | None = None, effort: str = "medium", instructions: str = "",
                 timeout: float = 180.0, keep_prompts: bool = False):
        from . import openai_compat, platforms

        self.oc, self.platforms = openai_compat, platforms
        self.name, self.label = platform, platforms.label(platform)
        self.model = model or platforms.PLATFORMS[platform]["models"][0]["id"]
        self.effort = effort
        self.instructions = instructions
        self.timeout = timeout
        self.keep_prompts = keep_prompts
        self.reasoning = platforms.PLATFORMS[platform]["efforts"].get(effort, effort)
        self.system = ""
        self._key = platforms.saved_key(platform)
        self._stop = threading.Event()

    def start_game(self, hello: dict) -> None:
        self.paused = None  # 每一局的第一題再試一次：可能已經過了重新計算的時間，或加了額度
        super().start_game(hello)

    def close(self) -> None:
        self._stop.set()  # 還在等平台的那一題不等了

    def decide(self, req: dict) -> Decision:
        if self.paused:
            return Decision({"delegate": True, "reason": self.paused}, error=self.paused)
        return super().decide(req)

    def config(self) -> dict[str, Any]:
        return dict(Backend.config(self), reasoning_effort=self.reasoning)

    def _send(self, text: str, schema: dict) -> dict:
        body = self.platforms.request_body(self.name, self.model, self.system, text, self.reasoning, schema)
        try:
            resp, self.reasoning = self.platforms.open_chat(self.name, self._key, body, self.timeout, self._stop)
        except self.platforms.PlatformError as e:
            if e.spent:
                self.paused = str(e)
            raise
        with resp:
            return json.loads(resp.read().decode("utf-8"))

    def _usage(self, u: dict) -> tuple[dict[str, int], float]:
        usage = self.platforms.usage_of(u)
        return usage, price(self.model, usage)

    def _refusal(self, choice: dict) -> str | None:
        said = (choice.get("message") or {}).get("refusal")
        if said or choice.get("finish_reason") == "content_filter":
            return f"{self.label} 拒絕回答" + (f"：{str(said)[:200]}" if said else "（內容過濾）")
        return None

    def _limit(self) -> str:
        return "到了輸出長度上限"


def make_backend(name: str, model: str | None, effort: str, keep_prompts: bool = False,
                 ollama_host: str = "http://127.0.0.1:11434", base_url: str = "http://127.0.0.1:1234/v1") -> Backend:
    if name == "forge":
        return ForgeBackend(keep_prompts=keep_prompts)
    if name == "claude":
        return ClaudeBackend(model=model or "claude-sonnet-5-5", effort=effort, keep_prompts=keep_prompts)
    if name == "ollama":
        return OllamaBackend(model=model or "gemma4:26b", effort=effort, host=ollama_host,
                             keep_prompts=keep_prompts)
    if name == "openai":
        if not model:
            raise RuntimeError("OpenAI 相容伺服器要用 --model 指定模型（伺服器上的模型名稱）")
        return OpenAICompatBackend(model=model, effort=effort, base_url=base_url, keep_prompts=keep_prompts)
    if name in ("chatgpt", "gemini"):
        return PlatformBackend(name, model=model, effort=effort, keep_prompts=keep_prompts)
    raise ValueError(f"不認得的後端：{name}（目前有 forge、claude、chatgpt、gemini、ollama、openai）")
