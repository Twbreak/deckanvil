"""skill 模式：讓 Claude Code（或任何能跑指令的 agent）當駕駛。

對局端（SkillBackend）把每個決策寫成 queue/pending/<id>.json，等 queue/answers/<id>.json；
agent 端用 `mtgsim pilot-wait` 取題目、`mtgsim pilot-answer` 交答案。檔案佇列不需要 API key，
也不需要連線；沒有 agent 在答題時，每個決策逾時後交給 Forge AI。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from .backends import Backend, Decision
from .prompt import ANSWER_FIELDS, answer_problem, deck_block, render_request, system_prompt

DEFAULT_QUEUE = Path("data") / "pilot-queue"
STATE_FILE = "state.json"  # 對局端的狀態：running／done，給 pilot-wait 判斷要不要繼續等
INTRO_SHOWN = ".intro-shown"  # pilot-wait 已經顯示過對局說明的 run:局:座位


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class SkillBackend(Backend):
    name = "skill"

    def __init__(self, queue: Path = DEFAULT_QUEUE, timeout: float = 600.0, instructions: str = "",
                 keep_prompts: bool = False):
        self.queue = Path(queue)
        self.model = "claude-code"
        self.timeout = timeout
        self.instructions = instructions
        self.keep_prompts = keep_prompts
        self.known: set[str] = set()
        self.notes = ""
        self.intro = ""
        self.game = 0
        self.seat = 0
        # 每次對打一個 id：決策編號每次都從 1 開始，被取消的上一次對打如果還在等答案，
        # 靠這個 id 才不會刪掉或收走這一次同編號的題目和答案
        self.run_id = uuid.uuid4().hex[:8]
        self._closed = threading.Event()
        # 清掉上一次留下的題目、答案和「已顯示過對局說明」的紀錄
        for sub in ("pending", "answers"):
            d = self.queue / sub
            if d.exists():
                for f in d.glob("*.json"):
                    f.unlink(missing_ok=True)
        (self.queue / INTRO_SHOWN).unlink(missing_ok=True)
        _write_json(self.queue / STATE_FILE, {"status": "running", "run": self.run_id, "started": time.time(),
                                              "pid": os.getpid()})

    def start_game(self, hello: dict) -> None:
        self.notes = ""
        self.known = {c["name"] for c in hello.get("deck", [])}
        self.game = hello.get("game", 0)
        self.seat = hello.get("seat", 0)
        self.intro = system_prompt(self.instructions) + "\n\n" + deck_block(hello)
        _write_json(self.queue / f"game-seat{self.seat}.json", {"game": self.game, "seat": self.seat, "intro": self.intro})

    def decide(self, req: dict) -> Decision:
        text = render_request(req, self.notes, self.known)
        rid = f"{req['id']:05d}-a{req.get('attempt', 1)}"
        fields = ["reason", "notes", *ANSWER_FIELDS.get(req["kind"], ())]
        pending_path = self.queue / "pending" / f"{rid}.json"
        _write_json(pending_path, {
            "id": rid, "run": self.run_id, "seat": req.get("seat", self.seat), "game": self.game,
            "kind": req["kind"], "fields": fields, "prompt": text, "created": time.time(),
        })
        answer_path = self.queue / "answers" / f"{rid}.json"
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < self.timeout and not self._closed.is_set():
            data = _read_json(answer_path)
            if data is not None and data.pop("_run", None) == self.run_id:
                self._unlink_own(pending_path)
                answer_path.unlink(missing_ok=True)
                secs = time.perf_counter() - t0
                if data.get("notes"):
                    self.notes = str(data["notes"])[:600]
                ans = {k: data.get(k) for k in ANSWER_FIELDS.get(req["kind"], ())}
                return Decision(ans, reason=str(data.get("reason", "")), notes=data.get("notes"), seconds=secs,
                                prompt=text if self.keep_prompts else None)
            time.sleep(0.3)
        self._unlink_own(pending_path)
        msg = ("對局已結束或被取消" if self._closed.is_set()
               else f"{self.timeout:.0f} 秒內沒有收到 Claude Code 的回答")
        return Decision({"delegate": True, "reason": msg}, error=msg, seconds=time.perf_counter() - t0,
                        prompt=text if self.keep_prompts else None)

    def _unlink_own(self, path: Path) -> None:
        """只刪這次對打寫的題目檔：同編號的檔案可能已經是下一次對打的。"""
        data = _read_json(path)
        if data is not None and data.get("run") == self.run_id:
            path.unlink(missing_ok=True)

    def end_game(self, over: dict) -> None:
        _write_json(self.queue / "last-game.json", {k: over.get(k) for k in ("game", "winner", "draw", "turns", "ms")})

    def close(self) -> None:
        self._closed.set()  # 還在等答案的 decide 立刻交給 Forge AI，不用等到逾時
        state = _read_json(self.queue / STATE_FILE) or {}
        if state.get("run") in (None, self.run_id):  # 下一次對打已經開始的話，不要把它標成結束
            _write_json(self.queue / STATE_FILE, {"status": "done", "run": self.run_id, "ended": time.time()})


# ---------------------------------------------------------------- agent 端


def wait_request(queue: Path = DEFAULT_QUEUE, timeout: float = 1800.0, full: bool = False) -> tuple[int, str]:
    """等下一個還沒回答的決策，回傳 (exit code, 要印出來的文字)。0＝有題目，3＝對局已結束，4＝等太久。"""
    seen_intro = queue / INTRO_SHOWN
    t0 = time.time()
    while time.time() - t0 < timeout:
        pending = sorted((queue / "pending").glob("*.json")) if (queue / "pending").exists() else []
        for p in pending:
            req = _read_json(p)
            if req is None:
                continue
            if (queue / "answers" / p.name).exists():
                continue
            parts = []
            intro_key = f"{req.get('run', '')}:{req['game']}:{req['seat']}"
            shown = seen_intro.read_text(encoding="utf-8").split() if seen_intro.exists() else []
            if full or intro_key not in shown:
                g = _read_json(queue / f"game-seat{req['seat']}.json") or {}
                if g.get("intro"):
                    parts += ["===== 對局說明與你的牌表（每局只顯示一次，請記住） =====", g["intro"], ""]
                seen_intro.write_text(" ".join(shown + [intro_key]), encoding="utf-8")
            parts += [f"===== 決策 {req['id']}（座位 {req['seat']}，第 {req['game'] + 1} 局） =====", req["prompt"], "",
                      "回答方式（JSON 一行，欄位：" + "、".join(req["fields"]) + "）：",
                      f"uv run mtgsim pilot-answer {req['id']} '<JSON>'"]
            return 0, "\n".join(parts)
        state = _read_json(queue / STATE_FILE) or {}
        if state.get("status") == "done":
            last = _read_json(queue / "last-game.json") or {}
            seen_intro.unlink(missing_ok=True)
            return 3, f"對局已結束：{json.dumps(last, ensure_ascii=False)}"
        time.sleep(0.5)
    return 4, f"{timeout:.0f} 秒內沒有新的決策（對局可能還沒開始，或在等對手）。可以再執行一次 pilot-wait。"


def submit_answer(rid: str, raw: str, queue: Path = DEFAULT_QUEUE) -> str:
    """寫入答案。JSON 格式錯誤或題目不存在時丟 ValueError。"""
    if not re.fullmatch(r"\d+-a\d+", rid):  # 決策 id 會拿來組檔名，不能有路徑
        raise ValueError(f"決策 id 格式不對：{rid}（像 00012-a1）")
    req = _read_json(queue / "pending" / f"{rid}.json")
    if req is None:
        raise ValueError(f"找不到決策 {rid}（可能已經逾時交給 Forge AI，請重新執行 pilot-wait）")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"答案不是合法的 JSON：{e}") from None
    if not isinstance(data, dict):
        raise ValueError("答案要是 JSON 物件，例如 {\"reason\": \"…\", \"action\": \"a1\", \"targets\": []}")
    missing = [f for f in req["fields"] if f not in data and f not in ("notes",)]
    if missing:
        raise ValueError("缺少欄位：" + "、".join(missing))
    problem = answer_problem(req.get("kind", ""), data)
    if problem:
        raise ValueError(f"答案格式不對：{problem}")
    data["_run"] = req.get("run")  # 對局端只收同一次對打的答案
    _write_json(queue / "answers" / f"{rid}.json", data)
    return f"已送出決策 {rid}。接著執行 uv run mtgsim pilot-wait 等下一個決策。"
