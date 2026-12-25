"""牌與牌的串聯驗證：「A 會帶動 B」這句話，在 Forge 裡把兩張牌放在一起看 B 有沒有反應。

作法是比較兩次：同一個盤面、同一套操作，一次有 A、一次沒有 A。只有「有 A」時才出現的 B 的反應才算數：
- trigger：B 的觸發式異能進了堆疊
- usable：B 多了一種打法（例如有東西可以犧牲、費用變少、模式可以選）
- power：B 的力量變大
- attack：B 剛進場就能攻擊

usable，和 B 從手上打出來時的 trigger，還要跟「把 A 換成一隻普通的熊」比：隨便一隻生物、隨便一個咒語就能滿足的，
不算 A 帶動 B。

操作由程式做（Probe），不問模型：把 A 能做的都做一遍，選擇照幾種固定的偏好輪流試。所以模型打牌的能力不影響結果。
反應要對得上：check 給了兩張牌的引用時，看到的反應是引用的那一句才算確認。B 有反應、但是別的異能，另外放在 others，
不能拿來替原來的說法背書。

看到反應證明串聯成立；沒看到只代表這幾種擺法試不出來（例如要跨回合），不能證明串聯是錯的。
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from itertools import combinations
from typing import Any

from . import combo
from .combo import TOKEN, Combo, Runner
from .pilot.backends import Backend, Decision
from .pilot.manapay import autopay

BEAR = "Grizzly Bears"  # 對手場上的生物：給「消滅目標生物」這類異能指定。也是對照組裡代替 A 的普通牌
BASICS = {"W": "Plains", "U": "Island", "B": "Swamp", "R": "Mountain", "G": "Forest"}
PLANS = 3        # 選擇的偏好有幾套（見 Probe._rank）
REPEAT = 2       # 同一個動作最多做幾次
MAX_QUESTIONS = 40
KINDS = ("trigger", "usable", "power", "attack")


def _plain(text: str) -> str:
    """去掉牌的 id 和 Forge 附在最後的「[Zone Changer: …]」，不同盤面的同一個異能才比得起來。"""
    text = re.sub(r"\s*(\(Targeting: |\[[A-Z][A-Za-z ]*: ).*$", "", text or "", flags=re.S)
    text = re.sub(r"(\s*\[[^\[\]]*\])+\s*$", "", text)
    return re.sub(r"\s+", " ", re.sub(r"\s*\(\d+\)|\[\d+\]\s*", "", text)).strip()


class Probe(Backend):
    """照固定偏好操作的駕駛：先做 first 的每一個動作，再做 second 的（在手上才打），然後全部攻擊。順便記下 second 能做什麼。"""

    name = "probe"
    hands_off = True  # 不會答的題目交給 Forge AI、答案被退回也繼續打：這裡只看 B 有沒有反應，不評分

    def __init__(self, first: str | None, second: str, plan: int):
        self.first, self.second, self.plan = first, second, plan
        self.done: Counter = Counter()
        self.seen: dict[str, set[str]] = {k: set() for k in KINDS}
        self.power = 0
        self.casts: set[str] = set()  # usable 裡面，從手上打出 second 本身的那幾種

    # ---- 觀察 second

    def look(self, board: dict) -> None:
        for s in board["stack"]:
            if s["seat"] == 0 and s.get("trigger") and s["name"] == self.second:
                self.seen["trigger"].add(_plain(s["text"]))
        for c in board["players"][0]["battlefield"]:
            if c["name"] == self.second:
                self.power = max(self.power, c.get("power") or 0)

    # ---- 回答

    def decide(self, req: dict) -> Decision:
        answer = getattr(self, "_" + req["kind"], None)
        return Decision(answer(req) if answer else {"delegate": True})

    def _priority(self, req: dict) -> dict:
        actions = [a for a in req["actions"] if a["id"] != "pass"]
        for a in actions:
            if a.get("name") == self.second:
                cost = (a.get("cost") or "").replace("CARDNAME", self.second)
                text = f"{_plain(a.get('text', '')).split('（法術力異能：')[0]}｜{cost}"
                self.seen["usable"].add(text)
                if a.get("kind") == "spell":
                    self.casts.add(text)
                self.seen["usable"].update(o["text"] for o in (a.get("modes") or {}).get("options", []))
        if req["state"].get("stack"):
            return {"action": "pass"}  # 先結算，不搶著回應
        # 有可選費用的牌，付和不付各是一個動作：偶數套先付
        wanted = [a for a in actions if a.get("name") == self.first] or [
            a for a in actions if a.get("name") == self.second and a.get("from") == "Hand"]
        wanted.sort(key=lambda a: ("（選付：" in a.get("text", "")) == bool(self.plan % 2))
        for a in wanted:
            key = (a["name"], _plain(a.get("text", "")))
            if self.done[key] >= REPEAT:
                continue
            self.done[key] += 1
            return {"action": a["id"], **self._details(req, a)}
        return {"action": "pass"}

    def _details(self, req: dict, a: dict) -> dict:
        """模式、X、目標、付款。"""
        out: dict[str, Any] = {}
        xs = a.get("x")
        x = None
        if xs:
            x = out["x"] = max(n for n in xs if n <= 3) if min(xs) <= 3 else min(xs)
        slots = a.get("targets") or []
        if modes := a.get("modes"):
            size = max(modes["min"], min(1, modes["max"]))
            sets = list(combinations(modes["options"], size))
            pick = sets[self.plan * max(1, len(sets) // PLANS) % len(sets)] if sets else ()
            out["modes"] = [o["mode"] for o in pick]
            slots = slots + [t for o in pick for t in o.get("targets") or []]
        out["targets"] = [self._targets(req, s) for s in slots]
        cost = req.get("pay_cost") or a.get("cost") or ""
        if "cost" in a or req.get("pay_cost"):
            out["pay"] = autopay(req, {**a, "cost": cost}, x) or autopay(req, {**a, "cost": cost}, x, convoke=True) or []
        return out

    def _targets(self, req: dict, slot: dict) -> list:
        n = min(max(slot["min"], 1), slot["max"])
        refs = [c["ref"] for c in sorted(slot["candidates"], key=lambda c: self._rank(req, c["ref"]))][:n]
        if refs and slot.get("divide"):
            refs += [refs[0]] * (slot["divide"] - len(refs))
        return refs

    def _rank(self, req: dict, ref: Any) -> int:
        """偏好：第 0 套先用自己的雜牌（衍生物），第 1 套先用對手的，第 2 套先用 second 自己。"""
        seat = req.get("seat", 0)
        who = "other"
        if str(ref) in ("p0", "p1"):
            who = "me" if str(ref) == f"p{seat}" else "opp"
        else:
            field = req["state"].get("battlefield") or {}
            for side in ("you", "opponent"):
                for c in field.get(side) or []:
                    if str(c.get("id")) == str(ref):
                        who = ("theirs" if side == "opponent" else "second" if c["name"] == self.second
                               else "first" if c["name"] == self.first else "mine")
        order = (("mine", "opp", "theirs", "other", "first", "second", "me"),
                 ("theirs", "opp", "other", "mine", "first", "second", "me"),
                 ("second", "me", "first", "mine", "other", "opp", "theirs"))[self.plan % PLANS]
        return order.index(who)

    def _cards(self, req: dict) -> dict:
        n = min(max(req.get("min", 1), 1), req.get("max", 1), len(req["candidates"]))
        return {"cards": [c["id"] for c in sorted(req["candidates"], key=lambda c: self._rank(req, c["id"]))][:n]}

    _discard = _sacrifice = _search = _effect = _cards

    def _trigger(self, req: dict) -> dict:
        return {"accept": True}

    def _trigger_choices(self, req: dict) -> dict:
        return self._details(req, req)

    def _trigger_order(self, req: dict) -> dict:
        return {"modes": [o["mode"] for o in req["modes"]["options"]]}

    def _effect_options(self, req: dict) -> dict:
        options = [o["mode"] for o in req["modes"]["options"]]
        n = max(req["modes"]["min"], min(1, req["modes"]["max"]))
        if req.get("pay_cost"):  # 「除非支付」：第一個選項是付
            return {"modes": options[:1], "pay": autopay(req, {"cost": req["pay_cost"]}) or []}
        return {"modes": options[:n], "pay": []}

    def _attack(self, req: dict) -> dict:
        self.seen["attack"].update("可以攻擊" for c in req["attackers"] if c["name"] == self.second)
        foe = f"p{1 - req.get('seat', 0)}"
        # 第 1 套讓 second 留守，其他套全部攻擊
        return {"attacks": [{"attacker": c["id"], "defender": foe} for c in req["attackers"]
                            if foe in c.get("can_attack", [foe]) and not (self.plan % PLANS == 1 and c["name"] == self.second)]}

    def _block(self, req: dict) -> dict:
        return {"blocks": []}


class Checker:
    """同一副牌的串聯一條一條驗證。cards 是 Forge 的牌表資料，tokens 是這副牌做得出來的衍生物（名稱 → 腳本）。"""

    def __init__(self, runner: Runner, cards: list[dict], tokens: dict[str, str]):
        self.runner, self.cards = runner, cards
        self.info = {c["name"]: c for c in cards}
        colors = [c for c in BASICS if any(c in str(x.get("cost") or "") for x in cards)] or ["G"]
        self.lands = [BASICS[c] for c in colors for _ in range(max(3, -(-9 // len(colors))))]
        self.library = [c["name"] for c in cards for _ in range(2)]
        self.spare = [TOKEN + script for script in list(tokens.values())[:3] for _ in range(2)]
        self.runs = 0
        self._ran: dict[tuple, dict] = {}  # 同樣的擺法只跑一次（沒有 A、把 A 換成熊的那幾次，同一個 B 共用）

    def _type(self, name: str) -> str:
        return str(self.info[name].get("type") or "")

    def _permanent(self, name: str) -> bool:
        return not re.search(r"\b(Instant|Sorcery)\b", self._type(name))

    def _filler(self, a: str, b: str) -> list[str]:
        """雜牌：可以被犧牲、放指示物的東西。先用這副牌做得出來的衍生物，沒有就用牌組裡別的生物。"""
        others = [c["name"] for c in self.cards if c["name"] not in (a, b) and "Creature" in self._type(c["name"])
                  and "Legendary" not in self._type(c["name"])]
        return self.spare or others[:2]

    def setups(self, a: str, b: str):
        """（A 放哪, B 放哪, 有沒有雜牌, 對手墳墓場有沒有先放 7 張, 第幾套偏好），比較可能有反應的在前面。

        放 7 張是為了「墳墓場有八張以上」這類門檻，只試一輪。"""
        places = [("hand", "battlefield"), ("battlefield", "battlefield"), ("battlefield", "hand"), ("hand", "hand")]
        places = [(x, y) for x, y in places if (x == "hand" or self._permanent(a)) and (y == "hand" or self._permanent(b))]
        for plan in range(PLANS):
            for filler, yard in ((True, False), (False, False), (False, True))[:3 if plan == 0 else 2]:
                for x, y in places:
                    yield x, y, filler, yard, plan

    def _run(self, a: str | None, b: str, where: tuple[str, str], filler: list[str], yard: bool, plan: int) -> dict:
        key = (a, b, where if a else where[1], tuple(filler), yard, plan)
        if key not in self._ran:
            self._ran[key] = self._play(a, b, where, filler, yard, plan)
        return self._ran[key]

    def _play(self, a: str | None, b: str, where: tuple[str, str], filler: list[str], yard: bool, plan: int) -> dict:
        lands = self.lands + ["Forest"] * 2 * (a == BEAR)  # 熊要打得出來
        me: dict[str, Any] = {"battlefield": [*lands, *filler], "hand": self.lands[:1], "library": self.library}
        # 手上固定有一張地：不然任何一張 A 都能當成 B 要棄的牌，算成「有 A 才能打」
        for card, zone in ((b, where[1]), (a, where[0])):
            if card:
                me[zone] = [*me[zone], card]
        opp = {"battlefield": [BEAR, BEAR], "graveyard": ["Plains"] * 7 * yard}
        probe = Probe(a, b, plan)
        r = combo.run_trial(self.runner, Combo(f"{a} → {b}", me, opp, []), probe, deck=self.cards,
                            max_decisions=MAX_QUESTIONS, strict=False, on_board=probe.look)
        self.runs += 1
        return {"seen": probe.seen, "casts": probe.casts, "power": probe.power, "setup": r["reason"] != "setup",
                "played": [s["choice"] for s in r["steps"] if not s["auto"] and s["status"] == "ok"
                           and s["kind"] not in ("attack", "block") and not s["choice"].startswith("讓過")]}

    def _line(self, name: str, text: str) -> str:
        """牌面上最像 text 的那一行：Forge 的異能說明和牌面的寫法有一點不一樣。"""
        lines = [x.strip() for x in str(self.info[name].get("text") or "").replace(" / ", "\n").splitlines() if x.strip()]
        text = text.casefold()
        return max(lines, key=lambda x: (text in x.casefold(), difflib.SequenceMatcher(None, text, x.casefold()).ratio()), default="")

    def _fits(self, kind: str, text: str, cast: bool, b: str, quotes: tuple[str, str] | None) -> bool:
        """B 的這個反應是不是引用說的那件事。quotes 是（A 的引用, B 的引用），沒有給就什麼反應都算。"""
        if quotes is None or cast:  # 整張牌變得打得出來、變便宜：不管引用哪一句都算
            return True
        if kind == "power":
            return any(re.search(r"[+][\dX]|power", q) for q in quotes)
        if kind == "attack":
            return any("haste" in q.casefold() for q in quotes)
        line = self._line(b, quotes[1])
        return line.startswith("Choose ") or line == self._line(b, text.split("｜")[0])

    def _reactions(self, a: str, b: str, where: tuple[str, str], *how: Any) -> list[tuple[str, str, bool]]:
        """只有「有 A」時才出現的 B 的反應：（種類, 說明, 是不是整張牌的打法）。"""
        base, got = self._run(None, b, where, *how), self._run(a, b, where, *how)
        if not (base["setup"] and got["setup"]):
            return []
        new = {k: got["seen"][k] - base["seen"][k] for k in ("trigger", "usable", "attack")}
        if new["usable"] or (new["trigger"] and where[1] == "hand"):
            bear = self._run(BEAR, b, where, *how)["seen"]
            new["usable"] -= bear["usable"]
            if where[1] == "hand":
                new["trigger"] -= bear["trigger"]
        found = [(k, t, t in got["casts"]) for k in ("trigger", "usable", "attack") for t in sorted(new[k])]
        if got["power"] > base["power"] > 0:
            found.append(("power", f"力量 {base['power']} → {got['power']}", False))
        return found

    def _one_way(self, a: str, b: str, quotes: tuple[str, str] | None) -> tuple[dict | None, dict | None]:
        """回傳（對得上引用的反應, 沒有對得上的時候看到的別的反應）。

        墳墓場先放 7 張時看到的別的反應不算：隨便一張去墳墓場的牌都會跨過門檻。"""
        filler = self._filler(a, b)
        other = None
        for x, y, use_filler, yard, plan in self.setups(a, b):
            if use_filler and not filler:
                continue
            spare = filler if use_filler else []
            for kind, text, cast in self._reactions(a, b, (x, y), spare, yard, plan):
                fits = self._fits(kind, text, cast, b, quotes)
                if fits or (other is None and not yard):
                    evidence = {"kind": kind, "text": text, "cast": cast, "from_zone": x, "to_zone": y, "spare": use_filler,
                                "graveyard": yard, "played": self._run(a, b, (x, y), spare, yard, plan)["played"]}
                    if fits:
                        return evidence, None
                    other = evidence
        return None, other

    def check(self, a: str, b: str, quotes: tuple[str, str] | None = None) -> dict:
        """A 會不會帶動 B。quotes 是（A 的引用, B 的引用）。回傳：

        - verified、evidence：有沒有看到引用說的那個反應，和它的內容
        - flipped：反過來（B 帶動 A）才對得上。模型常把方向寫反
        - others：看到了，但不是引用說的那件事：[{"from", "to", "evidence"}]
        - runs：在 Forge 裡試了幾次
        """
        before = self.runs
        others = []
        evidence, other = self._one_way(a, b, quotes)
        if other:
            others.append({"from": a, "to": b, "evidence": other})
        flipped = False
        if evidence is None:
            evidence, other = self._one_way(b, a, quotes and quotes[::-1])
            flipped = evidence is not None
            if other:
                others.append({"from": b, "to": a, "evidence": other})
        return {"verified": evidence is not None, "evidence": evidence, "flipped": flipped,
                "others": others if evidence is None else [], "runs": self.runs - before}


def describe(evidence: dict, a: str, b: str) -> str:
    """給人看的一句話：Forge 看到了什麼。"""
    text = evidence["text"]
    if evidence.get("cast"):
        return f"有 {a} 時才能這樣打 {b}：費用 {text.rsplit('｜', 1)[-1] or '0'}"
    return {"trigger": f"{b} 觸發：{text}", "usable": f"有 {a} 時 {b} 多一種打法：{text.replace('｜', '，費用 ').removesuffix('，費用 ')}",
            "power": f"{b} 的{text}", "attack": f"{b} 剛進場就能攻擊"}[evidence["kind"]]

