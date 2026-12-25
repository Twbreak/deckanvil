"""外部策略伺服器的範例：永遠選第一個合法、付得起的動作。格式見 docs/policy-server.md。

只用標準函式庫，不需要安裝 DeckAnvil。用法：

    python examples/policy_server.py --port 9000

任務檔的 policies 寫 {"first": {"type": "http", "url": "http://127.0.0.1:9000"}}，駕駛寫 policy:first。
要接自己的模型，把 choose() 換掉就好。
"""

from __future__ import annotations

import argparse
import json
import re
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
    if kind == "number":  # 付幾點生命、減多少費用這類：選最小的
        return {"x": req["min"]}
    if kind == "name":  # 說一個牌名：這局看過的優先，沒有就說自己牌表裡的。都不行就交給 Forge AI
        names = req.get("seen") or [c["name"] for c in body.get("hello", {}).get("deck", []) if "Land" not in c.get("type", "")]
        return {"action": names[0]} if names and not req.get("error") else {"delegate": True}
    if kind == "priority":
        if not req.get("error"):  # 有 error 是 Forge 不接受上一個回答、又問了一次
            for action in req["actions"]:
                if action["id"] != "pass" and (answer := details(req, action, kind)) is not None:
                    return {"action": action["id"], **answer}
        return {"action": "pass"}
    # trigger_choices、effect_options：選項直接寫在題目上。付不起、或上次付錯了，就不付
    answer = details(req, req, kind) if not (req.get("pay_cost") and req.get("error")) else None
    if answer is None:
        return {"modes": [1], "pay": []} if kind == "effect_options" else {"x": 0, "pay": []}
    return answer


def details(req: dict, first: dict, kind: str) -> dict | None:
    """這個動作（或題目）的目標、模式、X、付款明細；算不出怎麼付是 None。"""
    x = max(first["x"]) if first.get("x") else None  # 選 X 的動作：選能選的最大值
    answer: dict = {}
    cost = first.get("cost") or ""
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
        cost += "".join(m.get("cost") or "" for m in picked)  # 有些模式要加付費用
    if req.get("pay_cost"):  # 效果要你付的：有 x 時是付幾次
        cost = req["pay_cost"] * (1 if x is None else x)
    if kind == "priority" or req.get("pay_cost"):  # 引擎不會替你挑來源，要付的一定要寫 pay
        answer["pay"] = pick_mana(req, cost, x or 0, first.get("card"))
        if answer["pay"] is None:
            return None
    return answer


def pick_mana(req: dict, cost: str, x: int, card: int | None) -> list[str] | None:
    """從 mana_sources 和法術力池挑出剛好付清 cost 的來源；不用付是 []，付不出來是 None。

    很簡單的挑法：先付有顏色的，挑能產的顏色最少的來源。不會用召集、即興，也不用有使用限制的顏色。"""
    need = []
    for symbol in re.findall(r"\{([^}]+)\}", cost):
        if symbol == "X":
            need += ["1"] * x
        elif symbol.isdigit():
            need += ["1"] * int(symbol)
        elif symbol not in ("T", "Q", "E"):  # 橫置、重置、能量不是法術力
            need.append(symbol)
    pool = list(((req.get("state") or {}).get("you") or {}).get("mana_pool_colors") or "")
    extra: list[str] = []  # 一次產好幾點的來源還沒用掉的
    pay: list[str] = []
    left = {}  # 來源 → 能用的顏色
    for s in req.get("mana_sources") or []:
        limited = (s.get("limit") or {}).get("colors", "")
        colors = [c for c in s["colors"] if c not in limited and (s.get("amounts") or {}).get(c, 1) > 0]
        if colors and not s.get("tapped") and not ("{T}" in cost and s["id"] == card):  # 要橫置自己的異能不能再拿自己付
            left[s["id"]] = (colors, s)

    def take(colors: str) -> bool:
        for have, name in ((extra, None), (pool, "pool")):
            for c in colors:
                if c in have:
                    have.remove(c)
                    if name:
                        pay.append(f"{name}:{c}")
                    return True
        fits = [i for i, (can, _) in left.items() if any(c in can for c in colors)]
        if not fits:
            return False
        best = min(fits, key=lambda i: len(left[i][0]))
        can, source = left.pop(best)
        color = next(c for c in colors if c in can)
        pay.append(f"{best}:{color}")
        # together：寫哪一色都同時產這幾點；amounts：這個顏色一次產幾點。都只寫一次
        made = source.get("together") or color * (source.get("amounts") or {}).get(color, 1)
        extra.extend(made.replace(color, "", 1))
        return True

    for symbol in sorted(need, key=lambda n: n == "1"):
        colors = "WUBRGC" if symbol == "1" else "".join(c for c in symbol if c in "WUBRGC")
        if not take(colors):
            if not symbol.endswith("/P"):
                return None
            pay.append("life")  # 非瑞克西亞法術力：沒有那個顏色就付 2 點生命
    return pay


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
            self.reply({**choose(body), "reason": "第一個付得起的合法動作", "meta": {"model": MODEL}})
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
    ap = argparse.ArgumentParser(description="範例策略伺服器：永遠選第一個合法、付得起的動作")
    ap.add_argument("--port", type=int, default=9000)
    args = ap.parse_args()
    print(f"策略伺服器在 http://127.0.0.1:{args.port}，按 Ctrl+C 結束", flush=True)
    try:
        make_server(args.port).serve_forever()
    except KeyboardInterrupt:
        pass
