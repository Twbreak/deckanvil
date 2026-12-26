"""本機 TCP bridge：Java 端（AgentSeats）連進來，依座位把決策請求交給對應的後端。

CLI 的 deckanvil pilot 和網頁對打都經過 viewer.recorder.record_games 用它。一條連線可以有一或兩個
agent 座位，每個座位各有自己的 Backend（各自的筆記和已知牌）。

寫兩種紀錄：decisions.jsonl（給人看的摘要，網頁回放和匯出用）和每局一個訓練檔
games/game-XXX.pilot.jsonl.gz（請求原文、記憶、模型原始回應，見 records.py）。
"""

from __future__ import annotations

import dataclasses
import json
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .. import schemas
from . import records
from .backends import Backend, Decision


@dataclass
class SeatStats:
    decisions: int = 0
    cost: float = 0.0
    seconds: float = 0.0
    retries: int = 0
    fallbacks: int = 0
    delegated: int = 0
    reasked: int = 0  # 答案不符合格式（或外部策略連線失敗），沒送進引擎就再問一次的題數

    def as_dict(self) -> dict:
        return {"decisions": self.decisions, "cost": round(self.cost, 4), "seconds": round(self.seconds, 1),
                "retries": self.retries, "fallbacks": self.fallbacks, "delegated": self.delegated,
                "reasked": self.reasked}


class LineWriter:
    """decisions.jsonl 的寫入端。平行開好幾個 Forge 行程時，每個行程一個 bridge，共用同一個 LineWriter，
    一行一行寫，不會交錯。"""

    def __init__(self, path: Path):
        self._f = path.open("a", encoding="utf-8")
        self._lock = threading.Lock()

    def write(self, line: str) -> None:
        with self._lock:
            self._f.write(line)
            self._f.flush()

    def close(self) -> None:
        with self._lock:
            self._f.close()


def stats_from_decisions(path: Path, seats) -> dict[int, dict]:
    """從 decisions.jsonl 算每個座位的決策統計，跟 PilotBridge.stats_total 一樣的欄位。

    平行好幾個 bridge、或批次指令續跑（前面的局是上一次跑的）時，整批的統計用這個算。"""
    tot = {int(s): SeatStats() for s in seats}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        st = tot.get(r.get("seat"))
        if st is None:
            continue
        if not (r.get("answer") or {}).get("delegate"):
            st.decisions += 1
        st.cost += r.get("cost") or 0
        st.seconds += r.get("seconds") or 0
        st.reasked += bool(r.get("reasked"))
        status = r.get("status")
        if status == "retry":
            st.retries += 1
        elif status == "fallback":
            st.fallbacks += 1
        elif status == "delegated":
            st.delegated += 1
    return {s: st.as_dict() for s, st in tot.items()}


@dataclass
class DecisionEvent:
    """給 UI 用的一筆決策摘要。"""

    game: int
    seat: int
    kind: str
    turn: int | None
    phase: str | None
    choice: str
    reason: str
    seconds: float
    cost: float
    error: str | None = None
    status: str | None = None  # outcome 回來後才有：ok／retry／fallback／delegated
    absent: str | None = None  # 模型現在沒有在打、決定都由 Forge AI 代打的原因（見 ABSENT_AFTER）


ABSENT_AFTER = 3  # 連續幾題問不到模型，就當作它沒有在打；額度用完（Backend.paused）不用等到這麼多題


class AbsentPilots:
    """LLM 中途不能用、由 Forge AI 代打的狀況，給對打和店家賽的進度用。好幾個 bridge 的執行緒會一起呼叫。"""

    def __init__(self) -> None:
        self._now: dict[str, str] = {}
        self._games: dict[str, dict[str, None]] = {}  # 誰 → 有代打的局
        self._reasons: dict[str, str] = {}
        self._lock = threading.Lock()

    def add(self, who: str, game: str, ev: DecisionEvent) -> bool:
        """記一個決策。回傳是不是這一局第一次由 Forge AI 代打。"""
        with self._lock:
            if not ev.absent:
                if not ev.error:
                    self._now.pop(who, None)
                return False
            self._now[who] = self._reasons[who] = ev.absent
            games = self._games.setdefault(who, {})
            new = game not in games
            games[game] = None
            return new

    def now(self) -> list[str]:
        """現在的狀況，一個駕駛一句。"""
        with self._lock:
            return [f"{who} LLM 現在沒有在打，決定都由 Forge AI 代打。原因：{why}" for who, why in self._now.items()]

    def summary(self) -> list[str]:
        """打完的說明，一個駕駛一句。"""
        with self._lock:
            return [f"{who} LLM 有 {len(games)} 局中途不能用，有些決定由 Forge AI 代打，那幾局不能算它的成績。"
                    f"原因：{self._reasons[who]}" for who, games in self._games.items()]


@dataclass
class GameResult:
    game: int
    winner: int | None
    draw: bool
    turns: int
    ms: int
    timed_out: bool
    error: str | None
    seats: dict[int, dict] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)


def _names(cards: list, key: str = "id", label: str = "name") -> dict[str, str]:
    """id → 名稱；id 一律轉成字串比對（LLM 可能回字串，也可能回整數）。"""
    return {str(c.get(key)): str(c.get(label)) for c in cards if isinstance(c, dict)}


def _items(x) -> list:
    return x if isinstance(x, list) else [] if x is None else [x]


def _field(x, key: str):
    return x.get(key, "?") if isinstance(x, dict) else x


def describe_choice(req: dict, d: Decision) -> str:
    """把回答寫成一句人看得懂的話（終端機和網頁共用）。

    回答還沒經過 Java 檢查，型別可能不對（例如模型沒照格式輸出），這裡不能因此丟例外。
    """
    try:
        return _describe(req, d.answer)
    except Exception:  # noqa: BLE001 — 只是給人看的摘要，壞掉就印原始 JSON
        return json.dumps(d.answer, ensure_ascii=False, default=str)


def with_fixed_pay(d: Decision, fixed: dict | None) -> Decision:
    """引擎替駕駛補了付款（outcome 的 pay_fixed）時，換成實際付的明細，寫給人看的選擇才會跟盤面一樣。"""
    if not fixed:
        return d
    return dataclasses.replace(d, answer={**{k: v for k, v in d.answer.items() if k != "payment_error"}, "pay": fixed["pay"]})


def _describe(req: dict, a: dict) -> str:
    if a.get("delegate"):
        return "交給 Forge AI"
    kind = req["kind"]
    if kind == "combat_damage":
        amounts = _items(a.get("damage"))
        return req["source"] + " → " + "、".join(
            f"[{c['ref']}] {c['text']} {n} 點" for c, n in zip(req["recipients"], amounts))
    if kind in ("priority", "trigger_choices", "effect_options", "trigger_order"):
        if kind != "priority":
            act = dict(req, name=req.get("source") or req.get("prompt") or "效果")
        else:
            act = next((x for x in req.get("actions", []) if x["id"] == a.get("action")), None)
        if act is None:
            return f"（不在清單裡的動作 {a.get('action')}）"
        if act["id"] == "pass":
            return act.get("text") or "讓過"
        s = act.get("name") or act.get("text") or act["id"]
        options = (act.get("modes") or {}).get("options") or []
        details = []
        if options and a.get("modes"):
            texts = {str(o.get("mode")): str(o.get("text")) for o in options}
            details += [texts.get(str(m), f"模式 {m}") for m in _items(a["modes"])]
        if act.get("x") is not None and a.get("x") is not None:
            details.append(f"X＝{a['x']}")
        if a.get("pay"):
            names = _names(req.get("mana_sources", []))
            paid = []
            for item in _items(a["pay"]):
                source, _, color = str(item).partition(":")
                paid.append("生命" if item == "life" else f"池 {color}" if source == "pool"
                            else f"[{source}] {names.get(source, '?')} {color}")
            details.append("付 " + "、".join(paid))
        if a.get("pay_from"):  # prompt 第 14 版以前的紀錄
            names = _names(req.get("mana_sources", []))
            details.append("限用 " + "、".join(f"[{i}] {names.get(str(i), '?')}" for i in _items(a["pay_from"])))
        if a.get("reserve_colors"):
            details.append("保留 " + "".join(_items(a["reserve_colors"])))
        if details:
            s += "（" + "；".join(details) + "）"
        groups = [t for x in (act, *options) for t in x.get("targets") or []]
        if groups and a.get("targets"):
            names = {str(c.get("ref")): str(c.get("text")) for t in groups for c in t.get("candidates", [])}
            picked = []
            for slot in _items(a["targets"]):
                refs = [str(r) for r in _items(slot)]
                for r in dict.fromkeys(refs):  # 分配點數時同一個目標會寫好幾次，寫成「×次數」
                    picked.append(names.get(r, r) + (f"×{refs.count(r)}" if refs.count(r) > 1 else ""))
            if picked:
                s += " → " + "、".join(picked)
        return s
    if kind == "mulligan":
        return "留下起手" if a.get("keep") is True else "重洗"
    if kind == "number":
        return f"選 {a.get('x')}：" + (req.get("source") or req.get("prompt") or "")
    if kind == "name":
        return f"說出 {a.get('action')}：" + (req.get("source") or req.get("prompt") or "")
    if kind == "trigger":
        return ("接受" if a.get("accept") else "拒絕") + "：" + (req.get("source") or req.get("prompt") or "效果")
    if kind in ("search", "discard", "sacrifice", "scry", "surveil", "effect", "order"):
        names = _names(req["candidates"])

        def selected(field):
            return "、".join(f"[{i}] {names.get(str(i), '?')}" for i in _items(a.get(field))) or "無"

        if kind == "scry":
            return f"牌庫頂：{selected('cards')}，牌庫底：{selected('bottom')}"
        if kind == "surveil":
            return f"牌庫頂：{selected('cards')}，墳墓場：{selected('graveyard')}"
        return {"effect": "選牌", "order": "排序", "search": "檢索", "discard": "棄牌", "sacrifice": "犧牲"}[kind] + "：" + selected("cards")
    if kind == "tuck":
        hand = _names(req.get("hand", []))
        return "放到牌庫底：" + "、".join(hand.get(str(i), str(i)) for i in _items(a.get("cards")))
    if kind == "attack":
        att = _names(req.get("attackers", []))
        if not a.get("attacks"):
            return "不攻擊"
        return "攻擊：" + "、".join(
            f"{att.get(str(_field(x, 'attacker')), _field(x, 'attacker'))}→{_field(x, 'defender')}"
            for x in _items(a["attacks"]))
    if kind == "block":
        bl, at = _names(req.get("blockers", [])), _names(req.get("attackers", []))
        if not a.get("blocks"):
            return "不阻擋"
        return "阻擋：" + "、".join(
            f"{bl.get(str(_field(x, 'blocker')), _field(x, 'blocker'))} 擋 "
            f"{at.get(str(_field(x, 'attacker')), _field(x, 'attacker'))}"
            for x in _items(a["blocks"]))
    return json.dumps(a, ensure_ascii=False)


def _options(req: dict) -> list:
    k = req["kind"]
    if k == "combat_damage":
        return [f"{c['ref']}:{c['text']}" for c in req["recipients"]]
    if k == "priority":
        return [f"{a['id']}:{a.get('name', a.get('text'))}" for a in req.get("actions", [])]
    if k in ("trigger_choices", "effect_options", "trigger_order"):
        modes = (req.get("modes") or {}).get("options", [])
        return [f"{m['mode']}:{m['text']}" for m in modes] + [
            f"{c['ref']}:{c['text']}" for x in (req, *modes)
            for t in x.get("targets", []) for c in t["candidates"]]
    if k == "trigger":
        return [req.get("prompt") or req.get("source", "")]
    if k == "number":
        return [f"{req['min']}～{req['max']}"]
    if k == "name":
        return list(req.get("seen", []))
    if k in ("search", "discard", "sacrifice", "scry", "surveil", "effect", "order"):
        return [f"{c['id']}:{c['name']}" for c in req["candidates"]]
    if k in ("mulligan", "tuck"):
        return [f"{c['id']}:{c['name']}" for c in req.get("hand", [])]
    if k == "attack":
        return [f"{c['id']}:{c['name']}" for c in req.get("attackers", [])]
    if k == "block":
        return [f"{c['id']}:{c['name']}" for c in req.get("blockers", [])]
    return []


def run_id(out_dir: Path) -> str:
    """結果 id，跟網頁結果列表一樣：批次的一組是「<批次資料夾>~<組>」，其他就是資料夾名稱（見 viewer.runs）。"""
    out_dir = out_dir.resolve()
    if out_dir.parent.name == "matches":
        return f"{out_dir.parent.parent.name}~{out_dir.name}"
    return out_dir.name


def stop_args(backends: dict[int, Backend]) -> list[str]:
    """Java 端的 --stops 參數：每個有設定停點的座位一個「座位=停點,停點」。"""
    args = []
    for seat in sorted(backends):
        stops = backends[seat].stops
        if stops:
            args += ["--stops", f"{seat}={','.join(stops)}"]
    return args


class PilotBridge:
    """監聽 127.0.0.1 的隨機 port，等 Java 端連進來後處理訊息直到 bye 或斷線。"""

    def __init__(self, backends: dict[int, Backend], out_dir: Path, *,
                 on_decision: Callable[[DecisionEvent], None] | None = None,
                 on_outcome: Callable[[DecisionEvent], None] | None = None,
                 on_game: Callable[[GameResult], None] | None = None,
                 accept_timeout: float = 300.0, decisions: LineWriter | None = None):
        """decisions：共用的 decisions.jsonl 寫入端（平行好幾個 bridge 時），由呼叫端關閉；沒給就自己開一個。"""
        self.preview = None
        self.notices: list[str] = []  # 要讓使用者知道的事（例如打牌指示放不下），跟著結果的警告一起顯示
        self._missed: dict[int, int] = {}  # 座位 → 連續幾題問不到模型
        self.history = []
        self.backends = backends
        self.out_dir = out_dir
        self.on_decision = on_decision
        self.on_outcome = on_outcome
        self.on_game = on_game
        self.results: list[GameResult] = []
        self.error: str | None = None
        out_dir.mkdir(parents=True, exist_ok=True)
        self._own_decisions = decisions is None
        self._decisions = decisions or LineWriter(out_dir / "decisions.jsonl")
        self._pending: dict[int, tuple[dict, DecisionEvent, str | None]] = {}
        self._paying: dict[int, int] = {}  # 座位 → 尚未完成的施放，期間可能再問棄牌或犧牲
        self._train: dict[int, list[dict]] = {}  # 局號 → 這一局訓練檔的每一行（打完才寫出去）
        self._train_open: dict[int, dict] = {}  # 決策 id → 訓練檔裡那一行（等 outcome 回來補上結果）
        self._stats: dict[int, SeatStats] = {s: SeatStats() for s in backends}
        self._seen: dict[int, dict[str, None]] = {s: {} for s in backends}  # 座位 → 這一局對手秀過的牌（照先後）
        for b in backends.values():
            b.run = run_id(out_dir)
        self._game = 0
        self._in_game = False
        self._srv = socket.create_server(("127.0.0.1", 0))
        self._srv.settimeout(accept_timeout)
        self.port = self._srv.getsockname()[1]
        self._thread: threading.Thread | None = None
        self._closed = False

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.port}"

    def java_args(self) -> list[str]:
        """給 ReplayRecorder 的參數：--bridge 加上每個 agent 座位和它的停點。"""
        args = ["--bridge", self.address]
        for seat in sorted(self.backends):
            args += ["--agent", str(seat)]
        return args + stop_args(self.backends)

    # ------------------------------------------------------------------ 執行

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run_safe, name="pilot-bridge", daemon=True)
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def run(self) -> None:
        """在目前的執行緒處理到結束（CLI 用）。"""
        self._run_safe()

    def _run_safe(self) -> None:
        try:
            self._run()
        except Exception as e:  # noqa: BLE001 — 錯誤交給呼叫端回報
            if not self._closed:
                self.error = f"{type(e).__name__}: {e}"
        finally:
            self.close()

    def _run(self) -> None:
        try:
            conn, _ = self._srv.accept()
        except TimeoutError:
            raise RuntimeError("Java 端沒有連上 bridge") from None
        conn.settimeout(None)
        with conn:
            rf = conn.makefile("r", encoding="utf-8", newline="\n")
            wf = conn.makefile("w", encoding="utf-8", newline="\n")
            for line in rf:
                if not line.strip():
                    continue
                msg = json.loads(line)
                t = msg.get("type")
                if t == "hello":
                    self._game = msg["game"]
                    seat = msg.get("seat", 0)
                    if seat == min(self.backends):
                        self.history.clear()
                        self._stats = {s: SeatStats() for s in self.backends}
                        self._in_game = True
                    backend = self.backends[seat]
                    self._seen[seat] = {}
                    backend.start_game(msg)
                    if backend.trimmed:
                        cut = backend.trimmed
                        note = (f"{backend.model} 的 context 放不下全部的打牌指示，{cut['from']:,} 個字只送出前面，"
                                f"共 {cut['to']:,} 個字")
                        if note not in self.notices:
                            self.notices.append(note)
                    if backend.sheet_problem and backend.sheet_problem not in self.notices:
                        self.notices.append(backend.sheet_problem)
                    start = {"type": "start", "game": self._game, "seat": seat, "hello": msg, "pilot": backend.config()}
                    if backend.keep_prompts and (system := backend.sent_system()):
                        start["system"] = system
                    self._train_line(self._game, start)
                elif t == "decide":
                    try:
                        ans = self._decide(msg)
                    except Exception as e:  # noqa: BLE001 — Java 在等這一題的回答，一定要回，不能讓整條連線斷掉
                        ans = {"type": "answer", "id": msg.get("id"), "delegate": True,
                               "reason": f"bridge 錯誤：{type(e).__name__}: {e}"}
                    if self.preview:
                        self.history.append({"obs": msg, "answer": ans})
                    wf.write(json.dumps(ans, ensure_ascii=False, default=str) + "\n")
                    wf.flush()
                elif t == "outcome":
                    if self.preview and self.history:
                        self.history[-1]["status"] = msg["status"]
                    self._pay_fixed(msg)
                    if msg.get("await_play") and msg["id"] in self._pending:
                        parent = self._pending[msg["id"]][0]
                        self._paying[parent["seat"]] = msg["id"]
                    else:
                        self._outcome(msg)
                elif t == "played":
                    # ok 代表選擇合法。施放失敗仍保留 ok 供重播比對，另記 engine_error。
                    self._outcome({**msg, "status": "ok"})
                elif t == "forge_chose":
                    # Forge AI 替駕駛選的（駕駛還不能選的費用）：記下來，不然紀錄上看不出來少問了一題
                    self._train_line(self._game, {k: msg.get(k) for k in ("type", "seat", "method", "result")})
                elif t == "game_over":
                    self._game_over(msg)
                elif t == "bye":
                    break

    def _decide(self, req: dict) -> dict:
        seat = req.get("seat", min(self.backends))
        backend = self.backends.get(seat)
        if backend is None:
            return {"type": "answer", "id": req["id"], "delegate": True}
        self._seen[seat].update(dict.fromkeys(records.opponent_cards(req)))
        backend.opponent_cards = list(self._seen[seat])
        memory = backend.memory()
        committed_notes = backend.notes
        parent = self._paying.get(seat)
        proposed_notes = None
        t0 = time.perf_counter()
        try:
            # 付款問題沿用這次出牌的暫存計畫，失敗不會污染下一次決策。
            if parent is not None and self._pending[parent][2] is not None:
                backend.notes = self._pending[parent][2]
                memory = backend.memory()
            previous_notes = backend.notes
            # 引擎退回答案再問（req 有 error）時只要改正答案，不重開推演：重問有自己的次數上限（Java 的 MAX_ATTEMPTS）
            if self.preview and backend.tactics and req["kind"] == "priority" and not req.get("error"):
                from .tactics import Preview, connect
                env, classes, decks, seed, ai = self.preview
                agents = [{"seat": s, "stops": ",".join(b.stops or [])} for s, b in self.backends.items()]
                job = dict(game=self._game, seed=seed, decks=decks, agents=agents,
                           records=[*self.history, {"obs": req}], target=len(self.history))
                if ai:  # 對手的難度和風格要跟實戰一樣，不然重打會分歧
                    job["ai"] = ai
                with connect(Preview(env, classes, job, getattr(backend, "hidden_name", None))) as rpc:
                    d = backend.decide_with_tools(req, rpc)
                d = backend.check_format(req, d)
            else:
                d = backend.ask(req)
            # 沿用各後端自己的截斷、沿用與清空規則。公開過的牌則不隨動作撤銷。
            if not d.answer.get("delegate") and not d.error and backend.notes != previous_notes:
                proposed_notes = backend.notes
        except Exception as e:  # noqa: BLE001 — 後端沒接到的錯誤（例如 Ollama 回應中斷）只影響這一題，交給 Forge AI
            msg = f"{backend.name} 後端錯誤：{type(e).__name__}: {e}"
            d = Decision({"delegate": True, "reason": msg}, error=msg, seconds=time.perf_counter() - t0)
        finally:
            backend.notes = committed_notes
        st = self._stats[seat]
        if not d.answer.get("delegate"):
            st.decisions += 1
        self._missed[seat] = self._missed.get(seat, 0) + 1 if d.answer.get("delegate") and d.error else 0
        absent = backend.paused or (d.error if self._missed[seat] >= ABSENT_AFTER else None)
        st.cost += d.cost
        st.seconds += d.seconds
        st.reasked += bool(d.reasked)
        state = req.get("state", {})
        ev = DecisionEvent(self._game, seat, req["kind"], state.get("turn"), state.get("phase"),
                           describe_choice(req, d), d.reason, round(d.seconds, 1), round(d.cost, 5), d.error, absent=absent)
        rec = {
            "schema": schemas.DECISIONS,
            "game": self._game, "seat": seat, "id": req["id"], "attempt": req.get("attempt", 1),
            "kind": req["kind"], "turn": state.get("turn"), "phase": state.get("phase"),
            "active": state.get("active"), "log_index": req.get("log_index"),
            "options": _options(req), "answer": d.answer, "choice": ev.choice, "reason": d.reason,
            "notes": d.notes, "backend": backend.name, "model": d.model or backend.model, "usage": d.usage,
            "cost": round(d.cost, 6), "seconds": round(d.seconds, 2), "error": d.error,
            "rejected": req.get("error"),
        }
        if d.prompt and backend.prompts_in_decisions:
            rec["prompt"] = d.prompt
        if d.reasked:
            rec["reasked"] = d.reasked
        self._pending[req["id"]] = (rec, ev, proposed_notes)
        line = {"type": "decision", "game": self._game, "seat": seat, "id": req["id"], "attempt": req.get("attempt", 1),
                "obs": req, "memory": memory, "response": d.response, "answer": d.answer, "error": d.error,
                "status": None}
        if d.prompt:
            line["prompt"] = d.prompt
        if d.reasked:
            line["reasked"] = d.reasked
        if d.first_response:
            line["first_response"] = d.first_response
        self._train_line(self._game, line)
        self._train_open[req["id"]] = line
        if self.on_decision:
            self.on_decision(ev)
        ans = dict(d.answer)
        ans.update({"type": "answer", "id": req["id"]})
        return ans

    def _pay_fixed(self, msg: dict) -> None:
        """引擎替駕駛補了付款：兩種紀錄都寫下原因和實際付的，給人看的選擇改成實際付的。"""
        fixed = msg.get("pay_fixed")
        if not fixed or msg["id"] not in self._pending:
            return
        rec, ev, _ = self._pending[msg["id"]]
        line = self._train_open[msg["id"]]
        rec["pay_fixed"] = line["pay_fixed"] = fixed
        rec["choice"] = ev.choice = (describe_choice(line["obs"], with_fixed_pay(Decision(line["answer"]), fixed))
                                     + "（付款由程式補正）")

    def _outcome(self, msg: dict) -> None:
        rec, ev, notes = self._pending.pop(msg["id"], ({"id": msg["id"]}, None, None))
        status = msg["status"]
        seat = rec.get("seat")
        if self._paying.get(seat) == msg["id"]:
            del self._paying[seat]
        if notes is not None and status == "ok" and not msg.get("error") and rec.get("game") == self._game:
            parent = self._paying.get(seat)
            if parent is not None:
                # 付款子決策的筆記覆蓋較早的提議，跟整筆支付一起提交或撤銷。
                outer, event, _ = self._pending[parent]
                self._pending[parent] = (outer, event, notes)
            else:
                self.backends[seat].notes = notes
        rec["status"] = status
        if msg.get("error"):
            rec["engine_error"] = msg["error"]
        line = self._train_open.pop(msg["id"], None)
        if line is not None:
            line["status"] = status
            if msg.get("error"):
                line["engine_error"] = msg["error"]
        self._decisions.write(json.dumps(rec, ensure_ascii=False) + "\n")
        seat = rec.get("seat")
        if seat in self._stats:
            st = self._stats[seat]
            if status == "retry":
                st.retries += 1
            elif status == "fallback":
                st.fallbacks += 1
            elif status == "delegated":
                st.delegated += 1
        if ev is not None:
            ev.status = status
            if msg.get("error"):
                ev.error = msg["error"]
            if self.on_outcome:
                self.on_outcome(ev)

    def _game_over(self, msg: dict) -> None:
        res = GameResult(msg["game"], msg.get("winner"), bool(msg.get("draw")), int(msg.get("turns") or 0),
                         int(msg.get("ms") or 0), bool(msg.get("timed_out")), msg.get("error"),
                         {s: st.as_dict() for s, st in self._stats.items()}, msg.get("log") or [])
        self._paying.clear()
        self._pending.clear()
        self._train_open.clear()
        self.results.append(res)
        self._in_game = False
        lines = self._train.pop(res.game, None)
        if lines:
            records.write_game(records.record_path(self.out_dir, res.game), lines)
        for b in self.backends.values():
            b.end_game(msg)
        if self.on_game:
            self.on_game(res)

    def _train_line(self, game: int, line: dict) -> None:
        self._train.setdefault(game, [{"type": "header", "schema": records.SCHEMA, "game": game}]).append(line)

    def stats_total(self) -> dict[int, dict]:
        """所有局加總；中途停止時，打到一半那局的決策也算進去。"""
        tot: dict[int, SeatStats] = {s: SeatStats() for s in self.backends}
        seats = [r.seats for r in self.results]
        if self._in_game:
            seats.append({s: st.as_dict() for s, st in self._stats.items()})
        for one in seats:
            for s, d in one.items():
                t = tot[s]
                for k in ("decisions", "retries", "fallbacks", "delegated", "reasked"):
                    setattr(t, k, getattr(t, k) + d[k])
                t.cost += d["cost"]
                t.seconds += d["seconds"]
        return {s: t.as_dict() for s, t in tot.items()}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._srv.close()
        except OSError:
            pass
        if self._own_decisions:
            self._decisions.close()
        # 後端的 close（例如請 Ollama 卸載模型）可能要等進行中的請求結束，放到另一個執行緒，
        # 不卡住呼叫端；不設 daemon，程式結束前還是會等它做完
        backends = list({id(b): b for b in self.backends.values()}.values())
        threading.Thread(target=lambda: [b.close() for b in backends], name="pilot-backend-close").start()
