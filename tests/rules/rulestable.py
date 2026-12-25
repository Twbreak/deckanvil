"""規則情境測試的牌桌：擺盤面、照情境寫的一步一步做、隨時讀盤面。怎麼寫情境見 docs/rules-scenarios.md。

嚴格模式：情境沒寫到的事一律失敗，不會有人代選。
- 輪到別人、或問的是別種問題時硬要動作 → 失敗。
- 指定的動作、目標、選項不在清單上 → 失敗；駕駛的答案被退回 → 失敗（預期會被退回的用 refuses=）。
- Forge AI 替駕駛座位做了選擇（settled() 沒變多）→ 失敗（不影響結論的才用 forge_may= 放行）。付費要橫置哪些地不算，用盤面檢查。
"""

from __future__ import annotations

import json
import os
import queue
import re
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from deckanvil.pilot.manapay import with_pay

ZONES = ("battlefield", "hand", "graveyard", "exile", "library")
WAIT = 60  # 秒：等 Forge 停下來問下一題的上限


class ScenarioError(AssertionError):
    """情境寫的和實際發生的對不上。"""


@dataclass
class Forge:
    """開著的 Forge 行程（ScenarioRunner），所有情境共用。"""
    cmd: list[str]
    cwd: Path
    log: Path
    inbox: queue.Queue = field(default_factory=queue.Queue)

    def __post_init__(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as server:
            server.settimeout(120)
            self._out = open(self.log, "w", encoding="utf-8")
            self.proc = subprocess.Popen([*self.cmd, "--link", f"127.0.0.1:{server.getsockname()[1]}"], cwd=self.cwd,
                                         stdout=self._out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            try:
                self.conn, _ = server.accept()
            except TimeoutError:
                self.proc.kill()
                raise RuntimeError(f"Forge 沒有連回來，看 {self.log}：\n{self.log.read_text(encoding='utf-8')[-3000:]}") from None
        threading.Thread(target=self._read, daemon=True).start()
        self.receive("ready")

    def _read(self) -> None:
        try:
            for line in self.conn.makefile(encoding="utf-8"):
                self.inbox.put(json.loads(line))
        except (OSError, ValueError):
            pass
        self.inbox.put({"type": "closed"})

    def send(self, m: dict) -> None:
        self.conn.sendall((json.dumps(m, ensure_ascii=False) + "\n").encode())

    def receive(self, until: str, n: int | None = None) -> list[dict]:
        """讀到這種訊息為止，回傳讀到的全部。"""
        out, limit = [], time.monotonic() + WAIT + 30
        while True:
            try:
                m = self.inbox.get(timeout=max(0.1, limit - time.monotonic()))
            except queue.Empty:
                raise ScenarioError(f"Forge 沒有回應，看 {self.log}") from None
            if m["type"] == "closed":
                raise ScenarioError(f"Forge 行程結束了，看 {self.log}")
            out.append(m)
            if m["type"] == until and m.get("n") == n:
                return out

    def close(self) -> None:
        self.conn.close()
        self.proc.kill()
        self.proc.wait()
        self._out.close()


class Board:
    """某一刻的盤面，直接從 Forge 讀的。名稱重複時用「牌名#2」指第二張（照擺的順序）。"""

    def __init__(self, raw: dict):
        self.raw = raw
        self.phase, self.active = raw["phase"], raw["active"]
        self.stack = [s["name"] for s in raw["stack"]]  # 最上面的在前

    def names(self, seat: int, zone: str = "battlefield") -> list[str]:
        return sorted(c["name"] for c in self.raw["players"][seat][zone])

    def life(self, seat: int) -> int:
        return self.raw["players"][seat]["life"]

    def card(self, seat: int, name: str, zone: str = "battlefield") -> dict:
        base, _, nth = name.partition("#")
        found = [c for c in self.raw["players"][seat][zone] if c["name"] == base]
        if len(found) < int(nth or 1):
            raise ScenarioError(f"{zone} 沒有 {name}，有的是 {self.names(seat, zone)}")
        return found[int(nth or 1) - 1]

    def tapped(self, seat: int) -> list[str]:
        return sorted(c["name"] for c in self.raw["players"][seat]["battlefield"] if c["tapped"])

    def find(self, ref: int) -> str:
        return next((c["name"] for p in self.raw["players"] for z in ZONES for c in p[z] if c["id"] == ref), f"#{ref}")


class Seat:
    def __init__(self, table: Table, index: int):
        self.table, self.index = table, index

    def __repr__(self) -> str:
        return ("我方", "對手")[self.index]

    # 盤面的捷徑
    @property
    def life(self) -> int:
        return self.table.board.life(self.index)

    @property
    def battlefield(self) -> list[str]:
        return self.table.board.names(self.index)

    @property
    def hand(self) -> list[str]:
        return self.table.board.names(self.index, "hand")

    @property
    def graveyard(self) -> list[str]:
        return self.table.board.names(self.index, "graveyard")

    @property
    def tapped(self) -> list[str]:
        return self.table.board.tapped(self.index)

    def card(self, name: str, zone: str = "battlefield") -> dict:
        return self.table.board.card(self.index, name, zone)


class Pilot(Seat):
    """由 PlayerControllerAgent 控制的座位（LLM 駕駛用的那一個）。"""

    def _question(self, *kinds: str) -> dict:
        q = self.table.question
        if self.table.waiting != "pilot" or q["seat"] != self.index or q["kind"] not in kinds:
            raise ScenarioError(f"現在不是問{self}的 {'／'.join(kinds)}：{self.table.describe()}")
        return q

    def _answer(self, ans: dict, refuses: str | None) -> None:
        question = self.table.question
        if question and question.get("kind") == "priority":
            ans = with_pay(question, ans)  # 沒寫 pay 就用測試的貪婪法補上；Forge 只照明細付
        self.table.answer(ans)
        outcome = self.table.outcome
        if refuses is None and outcome["status"] != "ok":
            raise ScenarioError(f"{self}的答案 {ans} 被退回：{outcome.get('error')}")
        if refuses is not None:
            if outcome["status"] != "retry":
                raise ScenarioError(f"{self}的答案 {ans} 應該被退回，卻是 {outcome}")
            if not re.search(refuses, outcome["error"]):
                raise ScenarioError(f"退回的原因應該有「{refuses}」，卻是「{outcome['error']}」")

    def actions(self, name: str | None = None, kind: str | None = None) -> list[dict]:
        """現在列出來的動作（不含讓過）。"""
        return [a for a in self._question("priority")["actions"] if a["id"] != "pass"
                and (name is None or a["name"] == name) and (kind is None or a["kind"] == kind)]

    def cast_for_opponent_targets(self, name: str) -> None:
        """打出目標由對手選的牌（例如 Evangelize）：施放到一半會停下來問對手，接著用對手的 trigger() 選目標。"""
        found = self.actions(name)
        if len(found) != 1 or not found[0].get("targets_chosen_by_opponent"):
            raise ScenarioError(f"{name} 要剛好有一個「目標由對手選」的動作：{found}")
        self._answer({"action": found[0]["id"]}, None)

    def play(self, name: str, *, kind: str | None = None, text: str | None = None, x: int | None = None,
             modes: list[int] | None = None, targets: list | None = None, pay: list[str] | None = None,
             mana: list[str] | None = None, refuses: str | None = None) -> None:
        """打牌或起動異能。牌有 X、模式、目標就都要寫，沒有的不能寫。targets 每組一項：名稱、名稱的清單，或分配時的
        {名稱: 點數}。pay 是費用要犧牲或棄掉的牌，有得選時才要寫。做完後停在自己的下一個優先權，咒語還在堆疊上，
        用 table.resolve() 結算。"""
        found = [a for a in self.actions(name, kind) if text is None or re.search(text, a["text"] + " " + a.get("cost", ""))]
        if len(found) != 1:
            raise ScenarioError(f"{name} 要剛好有一個動作，有 {len(found)} 個：{found or self.actions()}")
        a = found[0]
        if a.get("forge_decides_details"):
            raise ScenarioError(f"{name} 的細節由 Forge 決定，不能用在情境裡")
        for what, offered, given in (("X", a.get("x"), x), ("模式", a.get("modes"), modes)):
            if (offered is None) != (given is None):
                raise ScenarioError(f"{name} 的{what}：清單是 {offered}，情境寫 {given}")
        ans: dict = {"action": a["id"], **self._details(name, a, modes, targets)}
        ans |= {} if x is None else {"x": x}
        ans |= {} if mana is None else {"pay": self._mana(mana)}
        before = self.table.board
        self._answer(ans, refuses)
        if refuses is not None:
            return
        if pay is not None:
            self.choose(*pay)
        played, after = self.table.played, self.table.board
        if played is None or played["problem"]:
            raise ScenarioError(f"{name} 沒有真的執行：{played and played['problem']}")
        if a["kind"] == "land":
            done = len(after.names(self.index)) == len(before.names(self.index)) + 1
        else:
            done = len(after.stack) > len(before.stack) and name in after.stack
        if not done:
            raise ScenarioError(f"{name} 執行後不在該在的地方：堆疊 {after.stack}，戰場 {after.names(self.index)}")

    def make_mana(self, name: str, mana: list[str] | None = None) -> None:
        """起動列成動作的法術力異能（過濾地、Springleaf Drum）：不進堆疊，法術力進池裡。接著可能會問橫置哪張、選哪色。"""
        found = [a for a in self.actions(name) if "法術力異能" in a["text"]]
        if len(found) != 1:
            raise ScenarioError(f"{name} 要剛好有一個法術力異能的動作：{found or self.actions()}")
        self._answer({"action": found[0]["id"], "pay": self._mana(mana or [])}, None)

    def _mana(self, mana: list[str]) -> list[str]:
        """付款明細用牌名寫：「Forest:G」「Grizzly Bears:G」（同名的依序用不同張）、「pool:U」「life」。"""
        left = [c for c in self.table.board.raw["players"][self.index]["battlefield"] if not c["tapped"]]
        out = []
        for item in mana:
            name, _, color = item.rpartition(":")
            if item == "life" or name == "pool":
                out.append(item)
                continue
            card = next((c for c in left if c["name"] == name), None)
            if card is None:
                raise ScenarioError(f"付款明細的 {name} 不在我方戰場（或已經用過）：{self.battlefield}")
            left.remove(card)
            out.append(f"{card['id']}:{color}")
        return out

    def _details(self, name: str, a: dict, modes: list[int] | None, targets: list | None) -> dict:
        options = {o["mode"]: o for o in a["modes"]["options"]} if modes is not None else {}
        if missing := [m for m in modes or [] if m not in options]:
            raise ScenarioError(f"{name} 沒有模式 {missing}，有 {[(m, o['text']) for m, o in options.items()]}")
        slots = a.get("targets", []) if modes is None else [s for m in modes for s in options[m].get("targets", [])]
        targets = targets or []
        if len(slots) != len(targets):
            raise ScenarioError(f"{name} 有 {len(slots)} 組目標，情境寫了 {len(targets)} 組")
        return {"targets": [self._refs(s, t) for s, t in zip(slots, targets)]} | ({} if modes is None else {"modes": modes})

    # ------------------------------------------------------------------ 優先權以外的選擇

    def trigger(self, name: str, *, modes: list[int] | None = None, targets: list | None = None,
                x: int | None = None, mana: list[str] | None = None, refuses: str | None = None) -> None:
        """觸發進堆疊前選模式和目標（trigger_choices），寫法跟 play 一樣。觸發要付法術力時 mana 寫明細，
        可以付任意次的 x 寫次數。"""
        q = self._question("trigger_choices")
        if q.get("source") != name:
            raise ScenarioError(f"現在問的是 {q.get('source')} 的觸發，不是 {name}")
        if (q.get("modes") is None) != (modes is None):
            raise ScenarioError(f"{name} 的模式：清單是 {q.get('modes')}，情境寫 {modes}")
        ans = self._details(name, q, modes, targets)
        ans |= {} if x is None else {"x": x}
        ans |= {} if mana is None else {"pay": self._mana(mana)}
        self._answer(ans, refuses)

    def accept(self, yes: bool, *, refuses: str | None = None) -> None:
        """「你可以……」（trigger）：接受或拒絕。"""
        self._question("trigger")
        self._answer({"accept": yes}, refuses)

    def _cards(self, q: dict, names: tuple[str, ...], left: list[dict] | None = None) -> list[int]:
        left = list(q["candidates"]) if left is None else left
        ids = []
        for n in names:
            c = next((c for c in left if c["name"] == n), None)
            if c is None:
                raise ScenarioError(f"{n} 不在候選裡：{[c['name'] for c in left]}")
            left.remove(c)
            ids.append(c["id"])
        return ids

    def candidates(self) -> list[str]:
        """現在選牌題的候選牌名。"""
        return [c["name"] for c in self.table.question.get("candidates", [])]

    def choose(self, *names: str, kind: str | None = None, refuses: str | None = None) -> None:
        """從候選選牌：搜尋（search）、棄牌（discard）、犧牲（sacrifice）、效果選牌（effect）、排序（order）。
        同名牌寫幾次就選幾張；排序照寫的順序。kind 不寫就不檢查是哪一種。"""
        kinds = (kind,) if kind else ("search", "discard", "sacrifice", "effect", "order", "tuck")
        q = self._question(*kinds)
        self._answer({"cards": self._cards(q, names)}, refuses)

    def arrange(self, top: tuple[str, ...] = (), other: tuple[str, ...] = (), *, refuses: str | None = None) -> None:
        """占卜（other 是放牌庫底的）或刺探（other 是進墳墓場的）。各自照順序寫。"""
        q = self._question("scry", "surveil")
        left = list(q["candidates"])
        ans = {"cards": self._cards(q, top, left),
               "bottom" if q["kind"] == "scry" else "graveyard": self._cards(q, other, left)}
        self._answer(ans, refuses)

    def options(self) -> list[str]:
        """現在問的編號選項（effect_options、trigger_order）的文字。"""
        return [o["text"] for o in self._question("effect_options", "trigger_order")["modes"]["options"]]

    def pick(self, *texts: str, mana: list[str] | None = None, refuses: str | None = None) -> None:
        """從編號選項選（effect_options）；排序題（trigger_order）照順序全部寫出來。每項寫選項文字的一段，
        要剛好對到一個選項。要付法術力的（例如「除非支付」選支付）用 mana 寫付款明細，寫法同 play()。"""
        q = self._question("effect_options", "trigger_order")
        opts = q["modes"]["options"]
        modes = []
        for s in texts:
            hits = [o["mode"] for o in opts if o["text"] == s] or [o["mode"] for o in opts if s in o["text"]]
            if len(hits) != 1:
                raise ScenarioError(f"「{s}」要剛好對到一個選項：{[o['text'] for o in opts]}")
            modes.append(hits[0])
        self._answer({"modes": modes} | ({} if mana is None else {"pay": self._mana(mana)}), refuses)

    def number(self, n: int, *, refuses: str | None = None) -> None:
        """選一個數字（number）。"""
        self._question("number")
        self._answer({"x": n}, refuses)

    def name(self, card: str, *, refuses: str | None = None) -> None:
        """說出一個牌名（name），寫英文完整牌名。"""
        self._question("name")
        self._answer({"action": card}, refuses)

    def damage(self, *amounts: int, refuses: str | None = None) -> None:
        """戰鬥傷害分配（combat_damage）：照 recipients 的順序寫每個對象分到幾點，最後一個可能是防禦者。"""
        self._question("combat_damage")
        self._answer({"damage": list(amounts)}, refuses)

    def _refs(self, slot: dict, want) -> list:
        want = {want: None} if isinstance(want, str) else want if isinstance(want, dict) else dict.fromkeys(want)
        if want and ("divide" in slot) != all(v is not None for v in want.values()):
            raise ScenarioError(f"目標 {want}：這組{'要' if 'divide' in slot else '不用'}寫分配的點數")
        out = []
        for name, n in want.items():
            ref = self.table.ref(name)
            if ref not in [str(c["ref"]) for c in slot["candidates"]]:
                raise ScenarioError(f"{name}（{ref}）不在候選目標裡：{[c['text'] for c in slot['candidates']]}")
            out += [ref] * (1 if n is None else n)
        return out

    def pass_(self) -> None:
        self._question("priority")
        self._answer({"action": "pass"}, None)

    def attack(self, *names: str, refuses: str | None = None) -> None:
        """攻擊對手；不寫名稱就是不攻擊。"""
        q = self._question("attack")
        foe = f"p{1 - self.index}"
        attacks = []
        for n in names:
            c = self.card(n)
            if not any(a["id"] == c["id"] and foe in a["can_attack"] for a in q["attackers"]):
                raise ScenarioError(f"{n} 不在可以攻擊的清單裡：{[a['name'] for a in q['attackers']]}")
            attacks.append({"attacker": c["id"], "defender": foe})
        self._answer({"attacks": attacks}, refuses)

    def block(self, *pairs: tuple[str, str], refuses: str | None = None) -> None:
        """每一對是（阻擋者, 攻擊者）；不寫就是不阻擋。"""
        q = self._question("block")
        blocks = []
        for blocker, attacker in pairs:
            b, a = self.card(blocker), self.table.seats[1 - self.index].card(attacker)
            if not any(x["id"] == b["id"] and a["id"] in x["can_block"] for x in q["blockers"]):
                raise ScenarioError(f"{blocker} 擋不了 {attacker}：{q['blockers']}")
            blocks.append({"blocker": b["id"], "attacker": a["id"]})
        self._answer({"blocks": blocks}, refuses)


class Human(Seat):
    """網頁「自己打」的座位（WebGui 接 Forge 的真人控制器）：跟玩家一樣點牌、按按鈕、回答跳出來的問題。"""

    def prompt(self, text: str) -> dict:
        """現在的提示要符合 text（正規表達式，Forge 的英文提示）。"""
        if self.table.waiting != "input" or not re.search(text, self.table.prompt["prompt"]):
            raise ScenarioError(f"提示應該有「{text}」：{self.table.describe()}")
        return self.table.prompt

    def _press(self, button: str, text: str) -> None:
        if not self.prompt(text)[f"{button}_on"]:
            raise ScenarioError(f"按鈕不能按：{self.table.describe()}")
        self.table.do({"type": button})

    def ok(self, text: str) -> None:
        self._press("ok", text)

    def cancel(self, text: str) -> None:
        self._press("cancel", text)

    def click(self, name: str, zone: str = "battlefield", *, seat: Seat | None = None) -> None:
        self.prompt("")
        self.table.do({"type": "card", "id": (seat or self).card(name, zone)["id"]})
        if self.table.rejected:
            raise ScenarioError(f"點 {name} 沒有作用：{self.table.describe()}")

    def why(self, name: str) -> list[dict] | None:
        """輪到自己時，這張手牌為什麼不能用（WhyNot 的代碼）；None 是能用或不知道原因。"""
        return self.prompt("^Priority")["why"].get(str(self.card(name, "hand")["id"]))

    def refused(self, name: str, zone: str = "battlefield", *, seat: Seat | None = None) -> dict:
        """選目標時點一張不能選的牌：應該被拒絕、盤面和提示都不變，回傳原因。"""
        before, board = self.prompt("")["prompt"], self.table.board.raw
        self.table.do({"type": "card", "id": (seat or self).card(name, zone)["id"]})
        if not self.table.rejected or self.table.board.raw != board or self.table.prompt["prompt"] != before:
            raise ScenarioError(f"點 {name} 應該被拒絕，其他都不變：{self.table.describe()}")
        return self.table.reason

    def click_player(self, seat: Seat) -> None:
        self.prompt("")
        self.table.do({"type": "player", "ref": f"p{seat.index}"})

    def asked(self, title: str, kind: str) -> dict:
        ask = self.table.ask
        if self.table.waiting != "ask" or ask["kind"] != kind or not re.search(title, ask["title"]):
            raise ScenarioError(f"應該跳出「{title}」（{kind}）：{self.table.describe()}")
        return ask

    def options(self, title: str, kind: str = "choose") -> list[str]:
        """跳出來的問題有哪些選項：牌名、me／opp，或文字。"""
        return [self.table.option_name(o) for o in self.asked(title, kind)["options"]]

    def choose(self, title: str, *picks: str) -> None:
        names = self.options(title)
        if bad := [p for p in picks if names.count(p) != 1]:
            raise ScenarioError(f"「{title}」的選項是 {names}，選不到 {bad}")
        ask = self.table.ask["id"]
        self.table.do({"type": "answer", "id": ask, "picks": [names.index(p) for p in picks]})
        if self.table.waiting == "ask" and self.table.ask["title"] == title:
            raise ScenarioError(f"「{title}」選 {picks} 沒有被接受")

    def divide(self, title: str, amounts: dict[str, int], *, refuses: bool = False) -> None:
        """分配點數，每個對象都要寫（0 也要）。refuses：這樣分不合法，應該再問一次而且什麼都沒發生。"""
        names = self.options(title, "amounts")
        if sorted(names) != sorted(amounts):
            raise ScenarioError(f"「{title}」可以分給 {names}，情境寫 {list(amounts)}")
        ask, before = self.table.ask, self.table.board.raw
        self.table.do({"type": "answer", "id": ask["id"], "amounts": [amounts[n] for n in names]})
        again = self.table.waiting == "ask" and self.table.ask["title"] == ask["title"] and self.table.board.raw == before
        if refuses != again:
            raise ScenarioError(f"「{title}」分 {amounts} 應該{'被退回' if refuses else '被接受'}：{self.table.describe()}")


class Table:
    """一個情境。me 在 0 號位、先行動；human=True 時 me 是網頁的「自己打」，不然兩邊都由情境當駕駛。"""

    def __init__(self, forge: Forge, me: dict, opp: dict, *, human: bool = False, forge_may: tuple[str, ...] = ()):
        self.forge, self.forge_may = forge, set(forge_may)
        self.me: Human | Pilot = Human(self, 0) if human else Pilot(self, 0)
        self.opp = Pilot(self, 1)
        self.seats = [self.me, self.opp]
        self.waiting, self.prompt, self.ask = "", {}, {}
        self.question: dict = {}
        self.outcome: dict | None = None
        self.played: dict | None = None
        self.rejected = False
        self.reason: dict | None = None  # 被拒絕時附的原因
        self.n = 0
        lines = ["turn=3", "activeplayer=p0", "activephase=MAIN1"]
        for i, side in enumerate((me, opp)):
            side = {"life": 20, "library": ["Plains"] * 10, **side}
            if extra := set(side) - {"life", "speed", *ZONES}:
                raise ScenarioError(f"盤面不認得 {extra}")
            lines += [f"p{i}speed={side['speed']}"] if "speed" in side else []
            lines += [f"p{i}life={side['life']}"] + [f"p{i}{z}={';'.join(re.sub(r"#\d+", "", c) for c in side.get(z, []))}" for z in ZONES]
        self.do({"type": "start", "human": human, "state": lines})
        self._check_setup((me, opp))

    def _check_setup(self, sides: tuple[dict, dict]) -> None:
        """Forge 找不到牌名時只印一行就繼續，所以擺完要核對。"""
        for seat, side in zip(self.seats, sides):
            for z in ZONES:
                want = sorted(re.split(r"[|#]", c)[0] for c in side.get(z, [] if z != "library" else ["Plains"] * 10))
                if self.board.names(seat.index, z) != want:
                    raise ScenarioError(f"{seat}的 {z} 擺出來是 {self.board.names(seat.index, z)}，應該是 {want}")
            if seat.life != side.get("life", 20):
                raise ScenarioError(f"{seat}的生命擺成 {seat.life}")
        if self.board.phase != "MAIN1" or self.board.active != 0 or self.board.stack:
            raise ScenarioError(f"開始的時點不對：{self.describe()}")

    # ------------------------------------------------------------------ 動作

    def do(self, m: dict) -> None:
        """送出一個動作，等 Forge 停在下一個要人決定的地方。"""
        self.outcome = self.played = self.reason = None
        self.rejected = False
        self.n += 1
        self.forge.send(m)
        self.forge.send({"type": "settle", "n": self.n})
        chose = []
        picked = m.get("modes")
        for r in self.forge.receive("settled", self.n):
            match r["type"]:
                case "decide":
                    self.question = r
                case "outcome" if self.outcome is None:
                    self.outcome = r
                case "played":
                    self.played = r
                case "forge_chose":
                    if r["method"] == "chooseModeForAbility" and picked and r["modes"] == sorted(picked):
                        continue  # 駕駛選的模式，原樣交給 Forge
                    chose.append(r)
                case "input":
                    self.prompt = r
                case "ask":
                    self.ask = r
                case "note" if r["kind"] == "bad":
                    self.rejected, self.reason = True, r.get("why")
        self.waiting = r["waiting"]
        if r["error"] or self.waiting == "busy":
            raise ScenarioError(f"對局{'出錯：' + r['error'] if r['error'] else '沒有停下來'}（看 {self.forge.log}）")
        self.board = Board(r["board"])
        if self.waiting == "pilot" and "state" in self.question:
            self._check_state(self.question["state"], self.question["seat"])
        if bad := [c for c in chose if c["method"] not in self.forge_may]:
            raise ScenarioError("Forge AI 代做了選擇，情境要自己選或用 forge_may 放行："
                                + "；".join(f"{self.seats[c['seat']]} {c['method']} → {c['result']}" for c in bad))

    def _check_state(self, state: dict, seat: int) -> None:
        """StateBuilder 給駕駛看的盤面要跟 Forge 的一樣，而且沒有多給對手的手牌。每一題都檢查。"""
        raw = self.board.raw
        sides = (("you", raw["players"][seat]), ("opponent", raw["players"][1 - seat]))
        told, real = [], []
        for who, p in sides:
            told += [state[who]["life"], state[who]["library"], [c.get("name") for c in state[who]["graveyard"]],
                     [(c["id"], c.get("name"), c.get("tapped", False), c.get("damage", 0), c.get("power"), c.get("toughness"),
                       c.get("attached_to"), c.get("counters", {})) for c in state["battlefield"][who]]]
            real += [p["life"], len(p["library"]), [c["name"] for c in p["graveyard"]],
                     [(c["id"], c["name"], c["tapped"], c["damage"], c.get("power"), c.get("toughness"), c["attached_to"], c["counters"])
                      for c in p["battlefield"]]]
        told += [[c.get("name") for c in state["you"]["hand"]], state["opponent"]["hand_count"], state["opponent"].get("revealed_hand"),
                 state["phase"], state["active"], [s["name"] for s in state["stack"]]]
        real += [[c["name"] for c in sides[0][1]["hand"]], len(sides[1][1]["hand"]), None,
                 raw["phase"], "you" if raw["active"] == seat else "opponent", [s["name"] for s in raw["stack"]]]
        if told != real:
            raise ScenarioError(f"給{self.seats[seat]}駕駛看的盤面跟 Forge 的不一樣：\n" + "\n".join(
                f"  {a}\n  應該是 {b}" for a, b in zip(told, real) if a != b))

    def answer(self, ans: dict) -> None:
        self.do({"type": "pilot", "id": self.question["id"], **ans})

    def pass_until(self, kind: str) -> None:
        """駕駛座位都讓過，直到有人被問 kind（attack、block、input、ask）或階段到了 kind（例如 MAIN2）。
        中途問到別的就失敗；網頁座位的讓過要自己按。"""
        for _ in range(40):
            asking = self.question["kind"] if self.waiting == "pilot" else self.waiting
            if asking == kind or self.board.phase == kind:
                return
            if asking != "priority":
                break
            self.seats[self.question["seat"]].pass_()
        raise ScenarioError(f"等不到 {kind}：{self.describe()}")

    def resolve(self) -> None:
        """駕駛座位都讓過，直到堆疊最上面的那個結算，或結算到一半要駕駛做選擇（選牌、「你可以」、選項……）。"""
        size = len(self.board.stack)
        if not size:
            raise ScenarioError("堆疊是空的")
        passed = False
        while len(self.board.stack) >= size:
            if passed and self.waiting == "pilot" and self.question["kind"] not in ("priority", "attack", "block"):
                return
            if self.waiting != "pilot" or self.question["kind"] != "priority":
                raise ScenarioError(f"還不能結算：{self.describe()}")
            self.seats[self.question["seat"]].pass_()
            passed = True

    # ------------------------------------------------------------------ 查詢

    def ref(self, name: str) -> str:
        """情境裡的名稱 → 代號：me、opp、「stack:牌名」（堆疊上的）、「opp:牌名」（對手的），其他先找自己的戰場再找對手的。"""
        if name in ("me", "opp"):
            return f"p{('me', 'opp').index(name)}"
        if name.startswith("stack:"):
            if self.board.stack.count(name[6:]) != 1:
                raise ScenarioError(f"堆疊上要剛好有一個 {name[6:]}：{self.board.stack}")
            return f"s{self.board.stack.index(name[6:]) + 1}"
        if name.startswith("graveyard:"):  # 自己墳墓場裡的牌
            found = [c for c in self.board.raw["players"][0]["graveyard"] if c["name"] == name[10:]]
            if len(found) != 1:
                raise ScenarioError(f"墳墓場裡要剛好有一張 {name[10:]}")
            return str(found[0]["id"])
        owner, _, rest = name.rpartition(":")
        seats = {"me": [0], "opp": [1], "": [0, 1]}[owner]
        base = rest.partition("#")[0]
        owners = [i for i in seats if base in self.board.names(i)]
        if len(owners) != 1:
            raise ScenarioError(f"戰場上找不到，或兩邊都有 {rest}（用 me: 或 opp: 指明）")
        return str(self.board.card(owners[0], rest)["id"])

    def option_name(self, o: dict) -> str:
        if "player" in o:
            return ("me", "opp")[int(o["player"][1:])]
        return self.board.find(o["card"]) if "card" in o else o["text"]

    def describe(self) -> str:
        where = f"第 {self.board.raw['turn']} 回合 {self.board.phase}，堆疊 {self.board.stack}"
        match self.waiting:
            case "pilot":
                q = self.question
                return f"{where}，正在問{self.seats[q['seat']]} {q['kind']} {[a['text'] for a in q.get('actions', [])]}"
            case "input":
                p = self.prompt
                return f"{where}，提示「{p['prompt']}」按鈕 {p['ok']}／{p['cancel']}"
            case "ask":
                return f"{where}，跳出「{self.ask['title']}」{[self.option_name(o) for o in self.ask.get('options', [])]}"
        return f"{where}，對局結束"

    def close(self) -> None:
        self.forge.send({"type": "stop"})


def jvm_command(env, classes: Path) -> list[str]:
    """跟錄製器一樣的 JVM 參數。"""
    from deckanvil.forge import _ENCODING_ARGS
    from deckanvil.viewer.recorder import REPEATABLE_JVM_ARGS

    cp = os.pathsep.join([str(env.jar.resolve()), str(classes.resolve())])
    return [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(), *REPEATABLE_JVM_ARGS, "-cp", cp, "ScenarioRunner"]


def scenario(*basis: str):
    """標在每個情境上：預期結果的依據。「CR 702.19b」是完整規則的條號，其他寫清楚出處和日期。"""
    if not basis:
        raise ValueError("情境要寫依據")

    def mark(fn):
        fn.basis = basis
        return fn
    return mark
