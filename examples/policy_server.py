"""外部策略伺服器的範例：永遠選第一個合法動作。格式見 docs/policy-server.md。

只用標準函式庫，不需要安裝 DeckAnvil。用法：

    python examples/policy_server.py --port 9000

任務檔的 policies 寫 {"first": {"type": "http", "url": "http://127.0.0.1:9000"}}，駕駛寫 policy:first。
要接自己的模型，把 choose() 換掉就好。
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCHEMA = "deckanvil-decide/1"
MODEL = "first-legal"


def choose(body: dict) -> dict:
    """一個 /decide 請求 → 回答。body["request"] 是盤面和合法動作，body["hello"] 有自己的牌表，
    body["memory"] 有之前留下的筆記和對手秀過的牌。"""
    req = body["request"]
    kind = req["kind"]
    if kind == "mulligan":
        return {"keep": True}
    if kind == "tuck":  # 調度後要放回牌庫底的牌
        return {"cards": [c["id"] for c in req["hand"]][:req["count"]]}
    if kind == "trigger":
        return {"accept": True}
    if kind == "scry":
        return {"cards": [c["id"] for c in req["candidates"]], "bottom": []}
    if kind in ("surveil", "order"):
        ids = [c["id"] for c in req["candidates"]]
        return {"cards": ids, "graveyard": []} if kind == "surveil" else {"cards": ids}
    if kind in ("effect", "search", "discard", "sacrifice"):
        return {"cards": [c["id"] for c in req["candidates"]][:req["min"]]}
    if kind == "trigger_order":
        return {"modes": [o["mode"] for o in req["modes"]["options"]]}
    if kind == "combat_damage":
        return {"damage": [req["total"]] + [0] * (len(req["recipients"]) - 1)}
    if kind == "attack":
        return {"attacks": [{"attacker": a["id"], "defender": a["can_attack"][0]} for a in req["attackers"]]}
    if kind == "block":
        return {"blocks": []}
    resolution = kind in ("trigger_choices", "effect_options")
    first = req if resolution else next((a for a in req["actions"] if a["id"] != "pass"), None)
    if first is None or (not resolution and req.get("error")):  # 有 error 是 Forge 不接受上一個回答、又問了一次
        return {"action": "pass"}
    x = max(first["x"]) if first.get("x") else None  # 選 X 的動作：選能選的最大值
    answer = {} if resolution else {"action": first["id"]}
    if kind != "effect_options":
        answer["targets"] = pick_targets(first.get("targets", []), x)
    if x is not None:
        answer["x"] = x
    if first.get("modes"):
        picked = pick_modes(first["modes"])
        answer["modes"] = [m["mode"] for m in picked]
        # 只寫選到的模式的目標組，照 modes 的順序接起來
        if kind != "effect_options":
            answer["targets"] = [group for m in picked for group in pick_targets(m.get("targets", []), x)]
    return answer


def pick_targets(slots: list[dict], x: int | None) -> list[list]:
    """每組目標選最少的數量，從第一個候選開始。"""
    out = []
    for slot in slots:
        refs = [c["ref"] for c in slot["candidates"] if "x" not in c or x in c["x"]]  # 有些目標只有特定的 X 才合法
        if slot.get("divide"):  # 分配點數：同一個目標寫幾次就是幾點，這裡全部給第一個目標
            out.append(refs[:1] * slot["divide"])
        else:
            out.append(refs[:slot["min"]])
    return out


def pick_modes(modes: dict) -> list[dict]:
    """選最少的模式，從第一個開始；可以重複的就一直選第一個。"""
    options = modes["options"]
    if options[0].get("pawprints"):  # 模式各要幾個 {P}，max 是 {P} 的總數
        return options[:1] * (modes["max"] // options[0]["pawprints"])
    count = max(1, modes["min"])
    return options[:1] * count if modes.get("repeat") else options[:count]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/info":  # 選填：開打前問一次，內容會寫進紀錄
            self.reply({"model": MODEL})
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body.get("schema") != SCHEMA:
            self.reply({"error": f"這個伺服器只懂 {SCHEMA}"}, 400)
        elif self.path == "/decide":
            self.reply({**choose(body), "reason": "第一個合法動作", "meta": {"model": MODEL}})
        else:
            self.send_error(404)  # /start_game、/end_game 選填，這裡用不到

    def reply(self, data: dict, status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args) -> None:  # 一局好幾十個請求，不要每個都印
        pass


def make_server(port: int = 9000, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    """平行打好幾局時會同時有好幾個請求，所以要用多執行緒的伺服器。"""
    return ThreadingHTTPServer((host, port), Handler)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="範例策略伺服器：永遠選第一個合法動作")
    ap.add_argument("--port", type=int, default=9000)
    args = ap.parse_args()
    print(f"策略伺服器在 http://127.0.0.1:{args.port}，按 Ctrl+C 結束", flush=True)
    try:
        make_server(args.port).serve_forever()
    except KeyboardInterrupt:
        pass
