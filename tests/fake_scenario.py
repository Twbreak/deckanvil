"""假的 ScenarioRunner（Java）：連回 --link，照同樣的訊息格式回答，給 tests/test_combo.py 測流程用。

規則很簡單，只是讓每一種結果都走得到：
- 手上的牌只要有一張沒橫置的 Mountain 就能打，打了就橫置一張 Mountain、進墳墓場、對目標玩家造成 3 點傷害。
- 「Free Bolt」不用地也不離開手牌；「Trigger Bolt」打出去時 Forge AI 會代選一個東西。
- 「Storm Watcher」在場上時，打出任何一張牌它都會觸發（只寫在堆疊上，沒有效果）。
- 牌名有「Missing」的擺不出來（Forge 找不到牌時就是這樣）。
- 「Crash Bolt」一打出去行程就結束，「Hang Bolt」一打出去就不再回應；「Fussy Bolt」第一次的付款一定退回，第二次替它補（pay_fixed）。
- 讓過就換對手的回合。答案的 action 不在清單上就退回，同一題第二次再錯就交給 Forge AI。
"""

import json
import socket
import sys
import time

host, port = sys.argv[sys.argv.index("--link") + 1].rsplit(":", 1)
conn = socket.create_connection((host, int(port)))
out = conn.makefile("w", encoding="utf-8", newline="\n")


def send(**m):
    out.write(json.dumps(m, ensure_ascii=False) + "\n")
    out.flush()


send(type="ready")

class Table:
    def __init__(self, job: dict):
        self.ids = 0
        self.next_card = 1
        self.attempt = 1
        self.stops = job.get("stops")
        zones = {}
        for line in job["state"]:
            key, _, value = line.partition("=")
            zones[key] = value
        self.board = {"turn": 3, "phase": "MAIN1", "active": 0, "over": False, "winner": None, "stack": [],
                      "players": [{"life": int(zones[f"p{i}life"]),
                                   **{z: self.cards(zones[f"p{i}{z}"]) for z in
                                      ("battlefield", "hand", "graveyard", "exile", "library")}} for i in (0, 1)]}
        if job.get("deck") is not None:
            send(type="hello", game=0, seat=0, players=[{"ref": "p0", "name": "me", "deck": "試打", "pilot": "agent"},
                                                        {"ref": "p1", "name": "opp", "deck": "空場", "pilot": "forge"}],
                 deck=[{**c, "cost": "{R}", "type": "Basic Land - Mountain" if c["name"] == "Mountain"
                       else "Creature - Bird 1 / 1" if c["name"] == "Storm Watcher" else "Instant",
                       "text": "Whenever you cast a spell, this creature gets excited.\nFlying" if c["name"] == "Storm Watcher"
                       else "deals 3 damage"} for c in job["deck"]
                       if "Missing" not in c["name"]],
                 missing=[c["name"] for c in job["deck"] if "Missing" in c["name"]], stops=self.stops)
        self.ask()

    def cards(self, text: str) -> list[dict]:
        found = []
        for name in filter(None, text.split(";")):
            if "Missing" in name:
                continue
            found.append({"id": self.next_card, "name": name.split("|")[0], "tapped": "|Tapped" in name, "damage": 0,
                          "attached_to": None, "counters": {}})
            self.next_card += 1
        return found

    def retry(self, m: dict, error: str) -> None:
        """退回答案，同一題附上原因和上次的答案再問一次（跟 PlayerControllerAgent.ask 一樣）。"""
        send(type="outcome", id=self.question["id"], status="retry", error=error)
        self.attempt = 2
        self.ask(error=error, previous={k: v for k, v in m.items() if k != "type"})

    def ask(self, **again) -> None:
        me = self.board["players"][0]
        seat = self.board["active"]
        actions = [{"id": "pass", "kind": "pass", "text": "讓過"}]
        lands = [c for c in me["battlefield"] if c["name"] == "Mountain" and not c["tapped"]]
        if seat == 0:
            for i, c in enumerate(me["hand"]):
                if lands or c["name"] == "Free Bolt":
                    actions.append({"id": f"a{i + 1}", "kind": "spell", "card": c["id"], "name": c["name"], "from": "Hand",
                                    "text": f"施放 {c['name']}", "cost": "{R}",
                                    "targets": [{"slot": 0, "min": 1, "max": 1, "candidates": [
                                        {"ref": "p1", "text": "對手"}, {"ref": "p0", "text": "你"}]}]})
        self.ids += self.attempt == 1
        self.question = {"type": "decide", "id": self.ids, "kind": "priority", "seat": seat, "attempt": self.attempt,
                         "actions": actions, "recent": [], "card_texts": {},
                         "state": {"turn": 3, "phase": "MAIN1", "active": "you" if seat == 0 else "opponent",
                                   "battlefield": {"you": me["battlefield"], "opponent": []}}, **again}
        send(**self.question)

    def answer(self, m: dict) -> None:
        me, opp = self.board["players"]
        self.board["stack"] = []
        act = next((a for a in self.question["actions"] if a["id"] == m.get("action")), None)
        if act is None:
            if self.attempt == 1:
                return self.retry(m, f"沒有這個動作 id：{m.get('action')}")
            send(type="outcome", id=self.question["id"], status="fallback", error=f"沒有這個動作 id：{m.get('action')}")
            act = {"id": "pass"}
        elif act.get("name") == "Fussy Bolt" and self.attempt == 1:
            return self.retry(m, "pay 不夠付：還欠 {R}")
        else:
            fixed = {"pay_fixed": {"reason": "pay 不夠付：還欠 {R}", "pay": []}} if act.get("name") == "Fussy Bolt" else {}
            send(type="outcome", id=self.question["id"], status="ok", **fixed)
        self.attempt = 1
        if act["id"] == "pass":
            self.board["active"] = 1
            return self.ask()
        card = next(c for c in me["hand"] if c["id"] == act["card"])
        if card["name"] == "Crash Bolt":
            sys.exit(1)
        if card["name"] == "Hang Bolt":
            time.sleep(60)
        if card["name"] == "Trigger Bolt":
            send(type="forge_chose", seat=0, method="chooseTargetsFor", result="Grizzly Bears")
        if card["name"] != "Free Bolt":
            next(c for c in me["battlefield"] if c["name"] == "Mountain" and not c["tapped"])["tapped"] = True
            me["hand"].remove(card)
            me["graveyard"].append(card)
        self.board["stack"] = [{"name": c["name"], "seat": 0, "trigger": True, "targets": 0, "candidates": 0,
                                "text": f"Whenever you cast a spell, this creature gets excited. [Card: {card['name']} ({card['id']})]"}
                               for c in me["battlefield"] if c["name"] == "Storm Watcher"]
        hit = opp if m.get("targets") == [["p1"]] else me
        hit["life"] -= 3
        send(type="played", problem=None)
        if opp["life"] <= 0:
            self.board["over"], self.board["winner"] = True, 0
            self.question = None
            return None
        self.ask()


table = None
for line in conn.makefile("r", encoding="utf-8"):
    m = json.loads(line)
    if table is None and m["type"] != "start":
        continue
    match m["type"]:
        case "start":
            table = Table(m)
        case "pilot":
            table.answer(m)
        case "settle":
            send(type="settled", n=m["n"], waiting="pilot" if table.question else "over", error=None, board=table.board)
        case "stop":
            table = None
