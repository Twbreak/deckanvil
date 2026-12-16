"""從 Forge sim 模式的文字 log 近似重建回放。

文字 log 只有一部分事件：看不到手牌和牌庫，有些牌離場也沒有記錄（例如全場消滅），
所以這裡重建的盤面是「近似」的，回放 JSON 會標 approximate: true。
用錄製器（recorder.py）跑的對局才有完整盤面。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ..forgelog import card_refs, log_lines

SCHEMA = "deckanvil-replay/1"

# GameLogEntryType 的顯示名稱 → 列舉名稱（Forge 2.0.16）
KINDS = {
    "Game Outcome": "GAME_OUTCOME",
    "Match Result": "MATCH_RESULTS",
    "Sideboard": "SIDEBOARD",
    "Turn": "TURN",
    "Mulligan": "MULLIGAN",
    "Ante": "ANTE",
    "Draft": "DRAFT",
    "Zone Change": "ZONE_CHANGE",
    "Player Control": "PLAYER_CONTROL",
    "Damage": "DAMAGE",
    "Life": "LIFE",
    "Land": "LAND",
    "Discard": "DISCARD",
    "Combat": "COMBAT",
    "Information": "INFORMATION",
    "Resolve Stack": "STACK_RESOLVE",
    "Add To Stack": "STACK_ADD",
    "Replacement Effect": "EFFECT_REPLACED",
    "Mana": "MANA",
    "Phase": "PHASE",
}
_LINE = re.compile(r"^(" + "|".join(map(re.escape, KINDS)) + r"): (.*)$")

# log 的階段文字 → PhaseType 列舉名稱
PHASES = {
    "Untap step": "UNTAP",
    "Upkeep step": "UPKEEP",
    "Draw step": "DRAW",
    "Main phase, precombat": "MAIN1",
    "Beginning of Combat Step": "COMBAT_BEGIN",
    "Declare Attackers Step": "COMBAT_DECLARE_ATTACKERS",
    "Declare Blockers Step": "COMBAT_DECLARE_BLOCKERS",
    "First Strike Damage Step": "COMBAT_FIRST_STRIKE_DAMAGE",
    "Combat Damage Step": "COMBAT_DAMAGE",
    "End of Combat Step": "COMBAT_END",
    "Main phase, postcombat": "MAIN2",
    "End step": "END_OF_TURN",
    "Cleanup step": "CLEANUP",
}

# 標題行的名稱可能切錯（牌組名稱裡有「 - 」或「 vs 」），以調度行的完整名稱為準
_MULLIGAN_NAME = re.compile(r"^Mulligan: (Ai\(([12])\)-.+?) has (?:kept a hand of|mulliganed down to) \d+ cards")
_RESULT_WIN = re.compile(r"^Game Result: Game (\d+) ended in (\d+) ms\. (.+?) has won!")
_RESULT_DRAW = re.compile(r"^Game Result: Game (\d+) ended in a Draw! Took (\d+) ms")
_REF_ONE = re.compile(r"(.+?) \((\d+)\)")
_TURN = re.compile(r"^Turn (\d+) \((.+)\)$")
_LIFE = re.compile(r"^Life: (.+) (-?\d+) > (-?\d+)$")
_CREATURE_RESOLVE = re.compile(r"^(.+) - Creature (-?\d+) / (-?\d+)$")
_SPELL_RESOLVE = re.compile(r"^(.+?) \((\d+)\) - ")
_ZONE_MOVE = re.compile(r"^(.+) \((\d+)\) was put into (\w+) from (\w+)\.?$")
_TOKEN_SUFFIX = " Token"


@dataclass
class TextGame:
    """文字 log 裡的一局：原始行（類型, 內容）和結果。"""

    index: int
    players: list[str]
    lines: list[tuple[str, str]] = field(default_factory=list)
    winner: int | None = None
    ms: int = 0


def _header(line: str) -> list[str] | None:
    """標題行「Ai(1)-甲 vs Ai(2)-乙 - 3 games of …」的雙方名稱。
    不用正規表示式：特製的長行會讓它跑上好幾分鐘（log 可能是別人給的）。"""
    if not line.startswith("Ai(1)-"):
        return None
    a = line.find(" vs Ai(2)-", len("Ai(1)-") + 1)
    b = line.find(" - ", a + len(" vs Ai(2)-") + 1) if a > 0 else -1
    if b < 0 or max(line.rfind("game of "), line.rfind("games of ")) < b + 3:
        return None
    return [line[:a], line[a + len(" vs "):b]]


def _refs(text: str) -> list[tuple[str, int]]:
    """一串牌的名稱和編號，去掉中間的「, 」和「 and 」。"""
    out = []
    for name, cid in card_refs(text):
        sep = next((s for s in (", ", " and ") if name.startswith(s) and len(name) > len(s)), "")
        out.append((name[len(sep):], cid))
    return out


def split_games(text: str) -> list[TextGame]:
    """把一個 forge-sim log 檔切成每局。"""
    players: list[str] = []
    named: set[int] = set()  # 已經用調度行確認過名稱的座位
    games: list[TextGame] = []
    current: list[tuple[str, str]] = []
    last_kind = ""
    for raw in log_lines(text):
        line = raw.rstrip()
        if not players:
            players = _header(line) or []
            continue
        if len(named) < 2 and (m := _MULLIGAN_NAME.match(line)):
            # 直接改 players 這個 list：每局的 TextGame 共用它，第 1 局的調度行一定在任何一局結束之前
            seat = int(m.group(2)) - 1
            players[seat] = m.group(1)
            named.add(seat)
        if line.startswith("Game Result:"):
            g = TextGame(len(games), players, current)
            m = _RESULT_WIN.match(line)
            if m:
                g.ms = int(m.group(2))
                g.winner = _seat_of(m.group(3), players)
            else:
                d = _RESULT_DRAW.match(line)
                g.ms = int(d.group(2)) if d else 0
            games.append(g)
            current, last_kind = [], ""
            continue
        m = _LINE.match(line)
        if m:
            last_kind = KINDS[m.group(1)]
            current.append((last_kind, m.group(2)))
        elif last_kind == "COMBAT" and line.startswith("Ai("):
            # 一次宣告多個阻擋時，後面幾行沒有「Combat:」前綴
            current.append((last_kind, line))
    return games


def _seat_of(text: str, players: list[str]) -> int | None:
    for i, name in enumerate(players):
        if text.startswith(name):
            return i
    m = re.match(r"Ai\((\d+)\)", text)
    return int(m.group(1)) - 1 if m else None


@dataclass
class _Card:
    id: int | str
    name: str
    seat: int
    zone: str
    tapped: bool = False
    power: int | None = None
    toughness: int | None = None
    token: bool = False

    def view(self) -> dict:
        d: dict = {"id": self.id, "name": self.name}
        if self.tapped:
            d["tapped"] = True
        if self.token:
            d["token"] = True
        if self.power is not None:
            d["power"], d["toughness"] = self.power, self.toughness
        return d


class _Board:
    def __init__(self, players: list[str], type_of: Callable[[str], str | None]):
        self.players = players
        self.type_of = type_of
        self.life = [20] * len(players)
        self.cards: dict[int | str, _Card] = {}
        self.stack: list[dict] = []
        self.combat: list[dict] = []
        self.turn = 0
        self.active: int | None = None
        self.phase: str | None = None
        self._tmp = 0

    # ---- 卡牌
    def _new_id(self) -> str:
        self._tmp += 1
        return f"x{self._tmp}"

    def card(self, name: str, cid: int, seat: int | None, zone: str = "battlefield") -> _Card:
        """找卡；沒看過的 id 先找同名的暫時 id 綁定，再找不到就新建。"""
        if cid in self.cards:
            return self.cards[cid]
        for key, c in list(self.cards.items()):
            if isinstance(key, str) and c.name == name and (seat is None or c.seat == seat) and c.zone == zone:
                del self.cards[key]
                c.id = cid
                self.cards[cid] = c
                return c
        owner = seat if seat is not None else (self.active or 0)
        c = _Card(cid, name, owner, zone, token=name.endswith(_TOKEN_SUFFIX))
        self.cards[cid] = c
        return c

    def add_unknown(self, name: str, seat: int, zone: str, **kw) -> _Card:
        c = _Card(self._new_id(), name, seat, zone, **kw)
        self.cards[c.id] = c
        return c

    def move(self, c: _Card, zone: str) -> None:
        c.zone = zone
        c.tapped = False
        if c.token and zone != "battlefield":
            del self.cards[c.id]  # 衍生物離場就消失

    # ---- 快照
    def snapshot(self) -> dict:
        players = []
        for seat in range(len(self.players)):
            zones: dict = {"hand": None}
            for z in ("battlefield", "graveyard", "exile"):
                zones[z] = [c.view() for c in self.cards.values() if c.seat == seat and c.zone == z]
            zones["command"] = []
            players.append({"seat": seat, "life": self.life[seat], "poison": 0, "library": None, "zones": zones})
        state = {"turn": self.turn, "active": self.active, "phase": self.phase, "players": players,
                 "stack": [dict(s) for s in self.stack]}
        if self.combat:
            state["combat"] = [dict(a, blockers=list(a["blockers"])) for a in self.combat]
        return state

    # ---- 每一行
    def apply(self, kind: str, text: str) -> None:
        handler = getattr(self, "_" + kind.lower(), None)
        if handler:
            handler(text)

    def _turn(self, text: str) -> None:
        m = _TURN.match(text)
        if m:
            self.turn = int(m.group(1))
            self.active = _seat_of(m.group(2), self.players)
            self.phase = None

    def _phase(self, text: str) -> None:
        seat = _seat_of(text, self.players)
        name = self.players[seat] if seat is not None else ""
        desc = text[len(name):].removeprefix("'s ").strip()
        self.phase = PHASES.get(desc, desc)
        if self.phase == "UNTAP" and seat is not None:
            for c in self.cards.values():
                if c.seat == seat and c.zone == "battlefield":
                    c.tapped = False
        if self.phase in ("COMBAT_END", "MAIN2", "CLEANUP"):
            self.combat = []

    def _life(self, text: str) -> None:
        m = _LIFE.match(text)
        if m:
            seat = _seat_of(m.group(1), self.players)
            if seat is not None:
                self.life[seat] = int(m.group(3))

    def _land(self, text: str) -> None:
        seat = _seat_of(text, self.players)
        rest = text[len(self.players[seat]):] if seat is not None else text
        m = re.match(r"^ played (.+) \((\d+)\)$", rest)
        if m and seat is not None:
            c = self.card(m.group(1), int(m.group(2)), seat)
            c.zone, c.seat = "battlefield", seat

    def _mana(self, text: str) -> None:
        m = re.match(r"^(.+?) \((\d+)\) - ", text)
        if m and "{T}" in text:
            self.card(m.group(1), int(m.group(2)), self.active).tapped = True

    def _stack_add(self, text: str) -> None:
        seat = _seat_of(text, self.players)
        rest = text[len(self.players[seat]):].strip() if seat is not None else text
        verb, _, obj = rest.partition(" ")
        name = obj.split(" targeting ")[0].strip()
        self.stack.append({"source": None, "name": name, "controller": seat, "text": rest, "verb": verb})

    def _pop_stack(self, text: str) -> dict | None:
        for i in range(len(self.stack) - 1, -1, -1):
            if text.startswith(self.stack[i]["name"]):
                return self.stack.pop(i)
        return self.stack.pop() if self.stack else None

    def _stack_resolve(self, text: str) -> None:
        item = self._pop_stack(text)
        if item and item.get("verb") == "cast":
            name, seat = item["name"], item["controller"] or 0
            m = _CREATURE_RESOLVE.match(text)
            sm = _SPELL_RESOLVE.match(text)
            type_line = self.type_of(name) or ""
            if m and m.group(1) == name:
                self.add_unknown(name, seat, "battlefield", power=int(m.group(2)), toughness=int(m.group(3)))
            elif sm and sm.group(1) == name:
                # 「Name (id) - 效果」：瞬間／巫術，結算後進墳墓場
                c = self.card(name, int(sm.group(2)), seat, zone="stack")
                self.move(c, "graveyard")
            elif text == name and ("Instant" in type_line or "Sorcery" in type_line):
                self.add_unknown(name, seat, "graveyard")
            elif text == name:
                self.add_unknown(name, seat, "battlefield")
        # 文字 log 不一定記錄被消滅的牌，常見效果自己補
        if "Destroy all creatures" in text:
            for c in list(self.cards.values()):
                if c.zone == "battlefield" and c.power is not None:
                    self.move(c, "graveyard")
        for m in re.finditer(r"Destroy ([^.()]+?) \((\d+)\)", text):
            cid = int(m.group(2))
            if cid in self.cards and self.cards[cid].zone == "battlefield":
                self.move(self.cards[cid], "graveyard")

    def _zone_change(self, text: str) -> None:
        if text.startswith("Send countered spell to "):
            item = self.stack.pop() if self.stack else None
            if item and item.get("verb") == "cast":
                zone = "exile" if text.endswith("Exile") else "graveyard"
                self.add_unknown(item["name"], item["controller"] or 0, zone)
            return
        m = _ZONE_MOVE.match(text)
        if m:
            name, cid, to, frm = m.group(1), int(m.group(2)), m.group(3).lower(), m.group(4).lower()
            c = self.card(name, cid, None, zone=frm if frm in ("battlefield", "graveyard", "exile") else "battlefield")
            if to in ("battlefield", "graveyard", "exile"):
                self.move(c, to)
            else:
                # 回到手牌或牌庫：文字 log 不追蹤這些區域
                del self.cards[c.id]
            return
        seat = _seat_of(text, self.players)
        if seat is not None and " milled " in text:
            for name, cid in _refs(text.split(" milled ", 1)[1]):
                self.card(name, cid, seat, zone="graveyard").zone = "graveyard"

    def _discard(self, text: str) -> None:
        seat = _seat_of(text, self.players)
        m = re.search(r" discards (.+) \((\d+)\)", text)
        if m and seat is not None:
            c = self.card(m.group(1), int(m.group(2)), seat, zone="graveyard")
            c.zone = "graveyard"

    def _combat(self, text: str) -> None:
        seat = _seat_of(text, self.players)
        if seat is None:
            return
        rest = text[len(self.players[seat]):]
        if " to attack " in rest:
            refs, target = rest.removeprefix(" assigned ").split(" to attack ", 1)
            tseat = _seat_of(target, self.players)
            tm = _REF_ONE.match(target)
            defender = f"p{tseat}" if tseat is not None else (int(tm.group(2)) if tm else None)
            for name, cid in _refs(refs):
                c = self.card(name.strip(), cid, seat)
                c.tapped = True
                self.combat.append({"attacker": c.id, "defender": defender, "blockers": []})
        elif " to block " in rest:
            blocker, attacker = rest.removeprefix(" assigned ").split(" to block ", 1)
            am = _REF_ONE.match(attacker)
            for name, cid in _refs(blocker):
                b = self.card(name.strip(), cid, seat)
                for a in self.combat:
                    if am and a["attacker"] == int(am.group(2)):
                        a["blockers"].append(b.id)


def replay_from_text(game: TextGame, *, deck_names: list[str] | None = None,
                     type_of: Callable[[str], str | None] = lambda name: None) -> dict:
    """把一局文字 log 轉成回放 JSON（schema 見 docs/replay-schema.md）。"""
    board = _Board(game.players, type_of)
    steps = []
    for kind, text in game.lines:
        board.apply(kind, text)
        steps.append({"i": len(steps), "kind": kind, "text": text, "state": board.snapshot()})
    names = deck_names or [re.sub(r"^Ai\(\d+\)-", "", p) for p in game.players]
    return {
        "schema": SCHEMA,
        "source": "forge-log",
        "approximate": True,
        "game": game.index,
        "seed": None,
        "players": [{"seat": i, "name": p, "deck": names[i]} for i, p in enumerate(game.players)],
        "result": {"winner": game.winner, "turns": board.turn, "ms": game.ms, "timedOut": False, "error": None},
        "steps": steps,
    }


def iter_log_games(path: Path) -> Iterator[TextGame]:
    yield from split_games(path.read_text(encoding="utf-8", errors="replace"))
