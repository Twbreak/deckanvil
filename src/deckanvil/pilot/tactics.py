"""每個優先權決策獨享的 MCP Streamable HTTP 工具，沒有寫入實戰的操作。"""
from __future__ import annotations

import http.client
import json
import secrets
import time
import subprocess
import threading
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer

from ..programs import command
from .errors import classify

# 目前只提供不需要額外選擇的一般單目標瞬間。這份清單與雙方牌表無關。
RESPONSES = {
    "反擊": ("Counterspell", "Negate", "Essence Scatter"),
    "移除": ("Lightning Bolt", "Shock", "Doom Blade", "Murder", "Swords to Plowshares"),
    "戰鬥詭計": ("Giant Growth", "Titanic Growth", "Disfigure"),
}
RESPONSE_NAMES = {name for names in RESPONSES.values() for name in names}
RESPONSE_FIELDS = ("action", "targets", "pay")


# 每條路線都要從開局重打，對手選「最難」時長局一條要十幾秒
MAX_STEPS = 40  # 模型一次最多寫 12 步；接續的路線還包括已經走過的步驟和自動讓過的
LINE_SECONDS = 30    # 一條路線最多幾秒
TOTAL_SECONDS = 150  # 一次推演（最多 4 條，含分歧重驗）最多幾秒


class PlanError(ValueError):
    """模型照著訊息就能修正的路線格式錯誤。訊息只用固定文字或模型自己填的值，可以原文交給模型。
    其他例外（重播、連線、引擎）只回籠統的失敗，不把內部訊息放進提示。"""

    def __init__(self, message: str, field: str = "simulate"):
        super().__init__(message)
        self.field = field

    @property
    def info(self) -> dict:
        """決策協議的錯誤物件（見 errors.py），加上可以原文給模型的說明。"""
        from .errors import error

        return error("INVALID_PLAN_FORMAT", self.field, message=str(self))


TOOL = {
    "name": "forge_simulate",
    "description": ("從目前優先權推演 1 到 4 條路線。lines 每條是依序的決策陣列，每步填 kind 和正常回答欄位。"
                    '例如 {"lines":[[{"kind":"priority","action":"a1","pay":["11:R"]}],[{"kind":"priority","action":"pass","pay":[]}]]}。'
                    "在 priority 後接 response，action 填假設牌名，targets 填目標，pay 必須指定公開來源和顏色。不指定回應時對手讓過。"
                    "可用假設：" + "、".join(sorted(RESPONSE_NAMES)) + "。未知手牌與牌庫用同一份假設重發，不代表實戰抽牌。"
                    "needs_choice 時補上指定 kind 的決策再送整條路線；步驟跟引擎問的不同時也停在那裡。"
                    "寫了 attack 或 block 會打到戰鬥傷害結算，對手的選擇由 Forge AI 決定。只在實戰題目選最後的實戰動作。"),
    "inputSchema": {"type": "object", "required": ["lines"], "additionalProperties": False, "properties": {
        "lines": {"type": "array", "minItems": 1, "maxItems": 4, "items": {
            "type": "array", "minItems": 1, "maxItems": MAX_STEPS, "items": {
                "type": "object", "required": ["kind"], "properties": {"kind": {"type": "string"}},
                "additionalProperties": True}}}}},
}


def expand_move(move: dict, history: list) -> list:
    """重用本題內模型自己指定的前綴。不得改寫已提交的紀錄。"""
    from .prompt import ANSWER_FIELDS, continuation

    if "resume" not in move and "repair" not in move:
        if set(move) - set(ANSWER_FIELDS["priority"]):
            raise PlanError("簡式路線只能填自己的首步")
        return [{"kind": "priority", **move}]
    asked = "resume" if "resume" in move else "repair"
    n = move[asked]
    if type(n) is not int or not 1 <= n <= len(history):
        known = f"本題的路線編號是 1～{len(history)}" if history else "還沒有可以延續的路線"
        raise PlanError(f"未知路線編號「{str(n)[:20]}」：{known}", asked)
    row = history[n - 1]
    key, fields = continuation(row)
    if not key:
        raise PlanError(f"路線 {n} 不需要補選或修正付款", asked)
    if set(move) != {key, *fields}:
        raise PlanError(f"路線 {n} 只能填 {key} 和 {'、'.join(fields)}", key)
    if key == "repair":
        return [{**row["line"][0], "pay": move["pay"]}]
    return [*row["line"], {"kind": row["kind"], **{k: move[k] for k in fields}}]


class Preview:
    def __init__(self, env, classes, job, hidden_name=None):
        self.env, self.classes, self.job = env, classes, job
        self.hidden_name = hidden_name
        self.seed = secrets.randbits(62)
        self.calls = 0

    def run(self, lines):
        from ..branch import _command
        from .prompt import ANSWER_FIELDS, MAX_CONTINUATIONS, MAX_SIMULATIONS, answer_problem

        if self.calls >= MAX_SIMULATIONS + MAX_CONTINUATIONS:
            raise PlanError("這題的推演次數已用完")
        if not isinstance(lines, list) or not 1 <= len(lines) <= 4:
            raise PlanError("需提供 1 至 4 條路線")
        tasks = []
        for i, steps in enumerate(lines):
            if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
                raise PlanError(f"每條路線限 1 至 {MAX_STEPS} 個決策")
            for index, step in enumerate(steps):
                kind = step.get("kind") if isinstance(step, dict) else None
                if kind == "response":
                    if not index or steps[index - 1]["kind"] != "priority":
                        raise PlanError("response 必須緊接 priority")
                    if (set(step) != {"kind", *RESPONSE_FIELDS} or not isinstance(step["action"], str)
                            or step["action"] not in RESPONSE_NAMES):
                        raise PlanError("不支援這種假設回應")
                    targets = step["targets"]
                    if (answer_problem("priority", step) or not isinstance(targets, list)
                            or len(targets) != 1 or not isinstance(targets[0], list) or len(targets[0]) != 1):
                        raise PlanError("假設回應需要指定一個目標")
                    continue
                if not isinstance(kind, str) or kind not in ANSWER_FIELDS or set(step) - {"kind", *ANSWER_FIELDS[kind]}:
                    raise PlanError("步驟只能填 kind 和該決策的回答欄位")
                if problem := answer_problem(kind, step):
                    raise PlanError(problem)
            if steps[0]["kind"] != "priority":
                raise PlanError("第一步要是 priority")
            tasks.append(dict(candidate=str(i), seed=self.seed, deal=0, steps=steps, answer=steps[0]))
        self.calls += 1
        deadline = time.monotonic() + TOTAL_SECONDS

        def play(batch, retry=False):
            data = dict(self.job, id="preview", tasks=batch, timeout=LINE_SECONDS)
            if retry and data.get("ai"):
                data["ai"] = {**data["ai"], "profiles": data["ai"]["retry_profiles"]}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            try:
                proc = subprocess.run(command(_command(self.env, self.classes)), cwd=self.env.forge_dir,
                                      input=json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8",
                                      errors="replace", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      timeout=remaining)
            except subprocess.TimeoutExpired:
                return
            for line in proc.stdout.splitlines():
                if line.startswith("DECKANVIL "):
                    row = json.loads(line.removeprefix("DECKANVIL "))
                    if row.get("type") == "playout":
                        yield row

        results = [{"status": "unavailable"} for _ in tasks]
        for row in play(tasks):
            index = int(row["candidate"])
            # 包含首條在內，異能選項順序都可能分歧；會試算的對手也可能因為時間上限算得深淺不同，重驗時放寬時間。
            # 只重驗一次，仍須通過逐題比對。
            isolated = row["status"] == "diverged"
            if isolated:
                retry = next(play([tasks[index]], retry=True), None)
                if retry and int(retry["candidate"]) == index:
                    row = retry
            status = row["status"]
            out = {"status": status}
            if isolated:
                out["isolated_retry"] = True
            out.update({k: row[k] for k in ("used", "path", "mismatch") if row.get(k) is not None})
            # 只回傳錯誤代碼和抽出的費用符號或編號（errors.classify），不透傳 Java 原文、對手付款或重播差異。
            if status in ("illegal", "not_played") and row.get("reason"):
                out["error"] = classify(row["reason"])
            if status in ("resolved", "needs_choice"):
                obs = row["observation"]
                out["decision"] = {k: v for k, v in obs.items()
                                   if k not in ("id", "attempt", "log_index", "recent", "previous", "error", "type")}
            elif status == "ok":
                out.update(status="game_over", winner=row.get("winner"), life=row.get("life"))
            results[int(row["candidate"])] = out
        if self.hidden_name:
            def mask(x):
                if isinstance(x, str):
                    return x.replace(self.hidden_name, "對手")
                if isinstance(x, list):
                    return [mask(i) for i in x]
                return {k: mask(v) for k, v in x.items()} if isinstance(x, dict) else x
            results = mask(results)
        return {"results": results}


def dispatch(preview, msg):
    base = {"jsonrpc": "2.0", "id": msg.get("id")}
    method, args = msg.get("method"), msg.get("params", {})
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "deckanvil-tactics", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call" and args.get("name") == TOOL["name"]:
        try:
            data = preview.run(**args["arguments"])
            result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                      "structuredContent": data, "isError": False}
        except PlanError as exc:
            result = {"isError": True, "content": [{"type": "text", "text": str(exc)}],
                      "structuredContent": {"error": exc.info}}
        except (ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired):
            result = {"isError": True, "content": [{"type": "text", "text": "無法完成推演"}]}
    else:
        return dict(base, error={"code": -32601, "message": "Unknown method or tool"})
    return dict(base, result=result)


@contextmanager
def connect(preview):
    """模型直接作答時，無須開 socket 或啟動伺服器。"""
    with ExitStack() as stack:
        rpc = None

        def invoke(method, params=None):
            nonlocal rpc
            if rpc is None:
                rpc = stack.enter_context(_serve(preview))
            return rpc(method, params)

        yield invoke


@contextmanager
def _serve(preview):
    path = "/mcp/" + secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_error(405)

        def do_POST(self):
            if self.path != path or "Origin" in self.headers:
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 65536:
                    return self.send_error(413)
                msg = json.loads(self.rfile.read(size))
                if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                    return self.send_error(400)
                if "id" not in msg:
                    self.send_response(202)
                    self.end_headers()
                    return
                body = json.dumps(dispatch(preview, msg)).encode()
            except (ValueError, AttributeError, TypeError):
                return self.send_error(400)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()

        def rpc(method, params=None):
            msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
            if not method.startswith("notifications/"):
                msg["id"] = secrets.token_hex(8)
            conn = http.client.HTTPConnection(*server.server_address, timeout=TOTAL_SECONDS + 10)
            try:
                conn.request("POST", path, json.dumps(msg), {"Content-Type": "application/json",
                             "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"})
                res = conn.getresponse()
                if res.status == 202:
                    return None
                if res.status != 200:
                    raise ValueError("MCP 請求失敗")
                reply = json.loads(res.read())
                if "error" in reply:
                    raise ValueError(reply["error"]["message"])
                return reply["result"]
            finally:
                conn.close()

        try:
            rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "deckanvil", "version": "1"}})
            rpc("notifications/initialized")
            yield rpc
        finally:
            server.shutdown()
            thread.join()
