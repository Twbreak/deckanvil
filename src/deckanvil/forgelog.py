"""解析 Forge sim 模式的完整對局紀錄（logs/*.log），逐局抽出結構化資料。

Forge 的 log 是依時間排列的逐行文字。每張牌有一個實體編號，例如 `Mountain (32)`。
編號依牌組順序分配：先是 Ai(1) 的主牌加備牌，接著是 Ai(2)，衍生物的編號在最後。
所以只要知道兩副牌各有幾張，就能從編號判斷這張牌是誰的。

log 裡沒有抽牌紀錄，看不到手牌；只看得到打出、施放、起動、棄牌、離場、傷害、生命變化。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .deck import Deck, parse_deck

# ---------------------------------------------------------------- 正規表示式

_CMD_DECKS = re.compile(r"\bsim\b.*?\s-d\s+(\S+\.dck)\s+(\S+\.dck)")
_MULLIGAN = re.compile(r"^Mulligan: Ai\(([12])\)-(.+?) has (?:kept a hand of|mulliganed down to) (\d+) cards")
_KEPT = re.compile(r"^Mulligan: (P[12]) has kept a hand of (\d+) cards")
_TURN = re.compile(r"^Turn: Turn (\d+) \((P[12])\)")
_LAND = re.compile(r"^Land: (P[12]) played (.+) \((\d+)\)\s*$")
_STACK = re.compile(r"^Add To Stack: (P[12]) (cast|activated) (.+?)(?: targeting \[(.*)\])?\s*$")
_REF = re.compile(r"(.+?) \((\d+)\)")  # 只用在整段比對；找出一行裡的每一張牌用 card_refs
_REF_ID = re.compile(r" \((\d+)\)")
MAX_LINE = 4000  # 實際的 log 一行最多幾百字。log 可能是別人給的，特製的超長行會讓正規表示式跑上好幾分鐘
_COUNTER = re.compile(r"^Resolve Stack: (.+?) \((\d+)\) - Counter (.+?) \((\d+)\)")
_DAMAGE = re.compile(r"^Damage: (.+?)(?: \((\d+)\))? deals (\d+) (combat |non-combat )?damage to (.+?)\.?\s*$")
_LIFE = re.compile(r"^Life: Life: (P[12]) (-?\d+) > (-?\d+)")
_ZONE = re.compile(r"^Zone Change: (.+?) \((\d+)\) was put into (\w+) from Battlefield\.")
_ASSIGN = re.compile(r"^(P[12]) assigned (.+?) to (?:attack|block) ")
_NOBLOCK = re.compile(r"^(P[12]) didn't block (.+?) \((\d+)\)")
_DISCARD = re.compile(r"^Discard: (P[12]) discards (.+?) \((\d+)\)\.")
_MANA = re.compile(r"^Mana: (.+?) \((\d+)\) - ")
_LOST = re.compile(r"^Game Outcome: (P[12]) has lost because (.+?)\s*$")
_ROUNDS = re.compile(r"^Game Outcome: Turn (\d+)")
_RESULT = re.compile(r"^Game Result: Game (\d+) ended in (\d+) ms\. (?:(P[12])|.+?) has won!")
_DRAW = re.compile(r"^Game Result: Game (\d+) ended in a Draw")

PREFIXES = (
    "Mulligan:", "Turn:", "Phase:", "Land:", "Add To Stack:", "Resolve Stack:", "Damage:", "Life:",
    "Zone Change:", "Discard:", "Mana:", "Combat:", "Game Outcome:", "Game Result:", "Match Result:",
    "Replacement Effect:", "Player Control:",
)


# ---------------------------------------------------------------- 資料結構


@dataclass
class Cast:
    player: int
    card: str
    turn: int  # 施放者自己的第幾個回合（後手在對手第 1 回合施放算 0）
    round: int  # 第幾輪（Forge Game Outcome 的 Turn）
    kind: str = "cast"  # cast｜activated


@dataclass
class DamageEvent:
    round: int
    source: str
    source_owner: int | None
    amount: int
    combat: bool
    target: str  # "P1"／"P2" 或牌名
    target_owner: int | None


@dataclass
class Game:
    source: str
    number: int
    players: list[str]  # [Ai(1) 牌組名稱, Ai(2) 牌組名稱]
    winner: int | None = None  # 1、2；平手或沒有結果為 None
    loser_reason: str | None = None
    on_play: int | None = None
    hands: list[int] = field(default_factory=lambda: [7, 7])  # 最後留下的手牌數
    rounds: int = 0
    ms: int = 0
    # 每個玩家自己的第 k 回合（索引 k-1）打出幾張地／橫置了幾次法術力來源
    lands: list[list[int]] = field(default_factory=lambda: [[], []])
    mana: list[list[int]] = field(default_factory=lambda: [[], []])
    casts: list[Cast] = field(default_factory=list)
    damage: list[DamageEvent] = field(default_factory=list)
    life: list[tuple[int, int, int]] = field(default_factory=list)  # (round, player, 之後的生命)
    counters: list[dict] = field(default_factory=list)  # {round, by, by_owner, card, card_owner}
    targeted: list[dict] = field(default_factory=list)  # {round, player, card, target, target_owner}
    left_battlefield: list[dict] = field(default_factory=list)  # {round, card, owner, zone}
    discards: list[dict] = field(default_factory=list)  # {round, player, card, land, cleanup}
    land_plays: list[dict] = field(default_factory=list)  # {player, card, turn}
    land_names: list[set[str]] = field(default_factory=lambda: [set(), set()])
    start_line: int = 0
    end_line: int = 0
    # 1：照 log 的座位（Ai(1) 是 1 號）；2：換邊過的複本（swapped()），1 號變成原本的 Ai(2)
    seat: int = 1

    @property
    def id(self) -> str:
        return f"{self.source}#{self.number}"

    def swapped(self) -> Game:
        """換邊的複本：原本的 Ai(2) 變成 1 號（分析的「我方」），所有座位編號跟著對調。"""
        def flip(p: int | None) -> int | None:
            return 3 - p if p in (1, 2) else p

        def flip_keys(d: dict, *keys: str) -> dict:
            return {**d, **{k: flip(d.get(k)) for k in keys if k in d}}

        return Game(
            source=self.source, number=self.number, players=self.players[::-1],
            winner=flip(self.winner), loser_reason=self.loser_reason, on_play=flip(self.on_play),
            hands=self.hands[::-1], rounds=self.rounds, ms=self.ms,
            lands=self.lands[::-1], mana=self.mana[::-1],
            casts=[Cast(flip(c.player), c.card, c.turn, c.round, c.kind) for c in self.casts],
            damage=[DamageEvent(e.round, e.source, flip(e.source_owner), e.amount, e.combat,
                                {"P1": "P2", "P2": "P1"}.get(e.target, e.target), flip(e.target_owner))
                    for e in self.damage],
            life=[(r, flip(p), lf) for r, p, lf in self.life],
            counters=[flip_keys(c, "by_owner", "card_owner") for c in self.counters],
            targeted=[flip_keys(t, "player", "target_owner") for t in self.targeted],
            left_battlefield=[flip_keys(x, "owner") for x in self.left_battlefield],
            discards=[flip_keys(d, "player") for d in self.discards],
            land_plays=[flip_keys(lp, "player") for lp in self.land_plays],
            land_names=self.land_names[::-1],
            start_line=self.start_line, end_line=self.end_line, seat=3 - self.seat,
        )

    def turns(self, player: int) -> int:
        return len(self.lands[player - 1])

    def final_life(self, player: int) -> int:
        for _, p, life in reversed(self.life):
            if p == player:
                return life
        return 20

    def to_dict(self) -> dict:
        d = asdict(self)
        d["land_names"] = [sorted(s) for s in self.land_names]
        d["id"] = self.id
        del d["seat"]  # games.jsonl 只寫照 log 座位的局
        return d


@dataclass
class LogFile:
    path: Path
    players: list[str]
    dck_files: list[str]
    games: list[Game]
    owner_mode: str  # "deck-size"（用牌組張數判斷編號歸屬）或 "evidence"（只靠 log 內的線索）
    quiet: bool = False  # 用 --quiet 跑的：只有勝負，沒有逐局紀錄


# ---------------------------------------------------------------- 編號歸屬


class Owners:
    """判斷牌的實體編號屬於哪個玩家。"""

    def __init__(self, sizes: tuple[int, int] | None, evidence: dict[int, int], names: dict[str, set[int]],
                 control: dict[int, int] | None = None):
        self.sizes = sizes
        self.evidence = evidence  # 打出地、棄牌：確定是誰的牌
        self.names = names  # 牌名 -> 施放過它的玩家
        self.control = control or {}  # 攻擊、阻擋：誰控制這個生物（用來判斷衍生物）

    def __call__(self, card_id: int | None, name: str | None = None) -> int | None:
        if card_id is not None:
            if card_id in self.evidence:
                return self.evidence[card_id]
            if self.sizes:
                a, b = self.sizes
                if card_id <= a:
                    return 1
                if card_id <= a + b:
                    return 2
            if card_id in self.control:  # 衍生物或遊戲中產生的牌
                return self.control[card_id]
        if name:
            owners = self.names.get(name, set())
            if len(owners) == 1:
                return next(iter(owners))
        return None


def _deck_size(deck: Deck) -> int:
    return sum(e.count for e in deck.main + deck.sideboard + deck.commander)


def _combat_control(line: str, control: dict[int, int]) -> None:
    """攻擊、阻擋宣告裡的生物由宣告的玩家控制；沒被阻擋的生物屬於另一方。"""
    line = line.removeprefix("Combat: ")
    if m := _ASSIGN.match(line):
        for _, cid in card_refs(m.group(2)):
            control[cid] = int(m.group(1)[1])
    elif m := _NOBLOCK.match(line):
        control[int(m.group(3))] = 3 - int(m.group(1)[1])


def _game_controls(lines: list[str]) -> list[dict[int, int]]:
    """每一局各自的「編號 → 控制者」（從攻擊、阻擋宣告看出來）。

    實體編號每局重新分配，衍生物的編號在不同局會撞號（第 1 局 P1 的 Goblin Token (130)、
    第 2 局 P2 的 Soldier Token (130)），所以不能整個檔案共用一張表。局的切法跟 parse_log 一樣：
    沒在局內時遇到 Mulligan: 就開新的一局，遇到 Game Result 就結束。
    """
    controls: list[dict[int, int]] = []
    cur: dict[int, int] | None = None
    for line in lines:
        if cur is None:
            if line.startswith("Mulligan:"):
                cur = {}
                controls.append(cur)
            continue
        if line.startswith(("Combat: ", "P1 ", "P2 ")):
            _combat_control(line, cur)
        elif _RESULT.match(line) or _DRAW.match(line):
            cur = None
    return controls


def _build_owners(lines: list[str], decks: list[Deck | None]) -> tuple[Owners, str]:
    """整個檔案共用的線索：牌組裡的牌每局拿到的編號都一樣，所以打出地、棄牌、施放可以跨局累積。
    衍生物的控制者每局不同，由 parse_log 在每局開始時換上 _game_controls 的那一局。"""
    evidence: dict[int, int] = {}
    names: dict[str, set[int]] = {}
    for line in lines:
        if m := _LAND.match(line):
            evidence[int(m.group(3))] = int(m.group(1)[1])
            names.setdefault(m.group(2), set()).add(int(m.group(1)[1]))
        elif m := _DISCARD.match(line):
            evidence[int(m.group(3))] = int(m.group(1)[1])
        elif m := _STACK.match(line):
            names.setdefault(m.group(3), set()).add(int(m.group(1)[1]))
    sizes = None
    if all(decks):
        a, b = _deck_size(decks[0]), _deck_size(decks[1])
        # 用 log 裡確定歸屬的牌驗證；對不上就不用張數判斷
        if all((cid <= a) == (p == 1) and cid <= a + b for cid, p in evidence.items()):
            sizes = (a, b)
    return Owners(sizes, evidence, names), ("deck-size" if sizes else "evidence")


# ---------------------------------------------------------------- 解析


def log_lines(text: str) -> list[str]:
    """log 的每一行；長得不正常的當成空行（行號不變）。"""
    return [x if len(x) <= MAX_LINE else "" for x in text.splitlines()]


def card_refs(text: str) -> list[tuple[str, int]]:
    """「Goblin Guide (12), Bear (34) and Wall (56)」→ 每張牌的（前面的文字, 編號）。"""
    out, start = [], 0
    for m in _REF_ID.finditer(text):
        if m.start() > start:
            out.append((text[start:m.start()], int(m.group(1))))
            start = m.end()
    return out


def find_dck(name: str, search: list[Path]) -> Path | None:
    """name 來自 log 的第一行，log 可能是別人給的：只收檔名。帶路徑的話會讀到別的地方，
    Windows 上 \\\\主機\\分享 這種路徑光是檢查存不存在就會連過去（可能送出登入用的雜湊）。"""
    if any(c in name for c in "/\\:"):
        return None
    for d in search:
        for sub in ("", "decks/constructed", "decks/commander"):
            p = d / sub / name
            if p.exists():
                return p
    return None


def parse_log(path: Path, deck_search: list[Path] | None = None) -> LogFile:
    raw = log_lines(path.read_text(encoding="utf-8", errors="replace"))
    dck_files: list[str] = []
    for line in raw[:5]:
        if m := _CMD_DECKS.search(line):
            dck_files = [m.group(1), m.group(2)]
            break
    players = ["", ""]
    for line in raw:
        if m := _MULLIGAN.match(line):
            players[int(m.group(1)) - 1] = m.group(2)
            if all(players):
                break

    decks: list[Deck | None] = [None, None]
    for i, name in enumerate(dck_files):
        found = find_dck(name, deck_search or [])
        if found:
            decks[i] = parse_deck(found)

    if not all(players):
        quiet = any(_RESULT.match(x) or x.startswith("Game Result:") for x in raw)
        return LogFile(path, players, dck_files, [], "evidence", quiet=quiet)

    tokens = {f"Ai(1)-{players[0]}": "P1", f"Ai(2)-{players[1]}": "P2"}

    def normalize(line: str) -> str:
        for full, tok in tokens.items():
            line = line.replace(full, tok)
        return line

    lines = [normalize(x) for x in raw]
    owners, mode = _build_owners(lines, decks)
    controls = _game_controls(lines)
    games: list[Game] = []
    g: Game | None = None
    active = 0
    own = [0, 0]
    rnd = 0
    cleanup = False

    for idx, line in enumerate(lines):
        if not line.startswith(PREFIXES):
            continue
        if g is None:
            if not line.startswith("Mulligan:"):
                continue
            g = Game(path.name, len(games) + 1, list(players), start_line=idx + 1)
            active, own, rnd = 0, [0, 0], 0
            owners.control = controls[len(games)] if len(games) < len(controls) else {}

        if line.startswith("Phase:"):
            cleanup = line.endswith("Cleanup step")
            continue
        if m := _KEPT.match(line):
            g.hands[int(m.group(1)[1]) - 1] = int(m.group(2))
        elif m := _TURN.match(line):
            active = int(m.group(2)[1])
            rnd = (int(m.group(1)) + 1) // 2
            if g.on_play is None:
                g.on_play = active
            own[active - 1] += 1
            g.lands[active - 1].append(0)
            g.mana[active - 1].append(0)
        elif m := _LAND.match(line):
            p = int(m.group(1)[1])
            if g.lands[p - 1]:
                g.lands[p - 1][-1] += 1
            g.land_names[p - 1].add(m.group(2))
            g.land_plays.append({"player": p, "card": m.group(2), "turn": own[p - 1]})
        elif m := _STACK.match(line):
            p = int(m.group(1)[1])
            g.casts.append(Cast(p, m.group(3), own[p - 1], rnd, m.group(2)))
            if m.group(2) == "cast" and m.group(4):
                for ref, tid in card_refs(m.group(4)):
                    # 指定堆疊上的咒語時，名稱後面會接說明文字，例如 "Soul-Scar Mage - Creature 1 / 2 by …"
                    tname = re.split(r" - | deals | by ", ref.strip(" ,[]").removeprefix("and ").strip())[0]
                    towner = owners(tid, tname)
                    if towner and towner != p:
                        g.targeted.append({"round": rnd, "player": p, "card": m.group(3),
                                           "target": tname, "target_owner": towner})
        elif m := _COUNTER.match(line):
            g.counters.append({
                "round": rnd, "by": m.group(1), "by_owner": owners(int(m.group(2)), m.group(1)),
                "card": m.group(3), "card_owner": owners(int(m.group(4)), m.group(3)),
            })
        elif m := _DAMAGE.match(line):
            sid = int(m.group(2)) if m.group(2) else None
            target = m.group(5)
            tref = _REF.fullmatch(target)
            if target in ("P1", "P2"):
                towner = int(target[1])
            elif tref:
                target, towner = tref.group(1), owners(int(tref.group(2)), tref.group(1))
            else:
                towner = None
            g.damage.append(DamageEvent(rnd, m.group(1), owners(sid, m.group(1)), int(m.group(3)),
                                        m.group(4) == "combat ", target, towner))
        elif m := _LIFE.match(line):
            g.life.append((rnd, int(m.group(1)[1]), int(m.group(3))))
        elif m := _ZONE.match(line):
            name = m.group(1)
            if "Token" not in name:
                g.left_battlefield.append({"round": rnd, "card": name,
                                           "owner": owners(int(m.group(2)), name), "zone": m.group(3)})
        elif m := _DISCARD.match(line):
            p = int(m.group(1)[1])
            g.discards.append({"round": rnd, "player": p, "card": m.group(2), "land": False,
                               "cleanup": cleanup})
        elif m := _MANA.match(line):
            p = owners(int(m.group(2)), m.group(1))
            if p and g.mana[p - 1]:
                g.mana[p - 1][-1] += 1
        elif m := _LOST.match(line):
            g.loser_reason = m.group(2)
        elif m := _ROUNDS.match(line):
            g.rounds = int(m.group(1))
        elif (m := _RESULT.match(line)) or _DRAW.match(line):
            if m:
                g.ms = int(m.group(2))
                if m.group(3):
                    g.winner = int(m.group(3)[1])
            g.rounds = g.rounds or rnd
            g.end_line = idx + 1
            games.append(g)
            g = None

    land_names = [set().union(*(x.land_names[i] for x in games)) for i in range(2)]
    for x in games:
        for d in x.discards:
            d["land"] = d["card"] in land_names[d["player"] - 1]
    return LogFile(path, players, dck_files, games, mode)


# ---------------------------------------------------------------- 精簡版對局紀錄（給人或 LLM 讀）

_DROP = ("Phase:", "Mana:", "Player Control:", "Match Result:", "Replacement Effect:")


def condensed_game(path: Path, game: Game, labels: tuple[str, str] = ("我方", "對手")) -> str:
    """取出單局的 log，去掉階段、法術力等雜訊行，玩家名稱換成「我方／對手」。

    換邊過的局（game.seat == 2）：log 裡的 Ai(2) 才是 1 號，[我方] 仍然是分析的那一方。"""
    raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    names, tags = (game.players, labels) if game.seat == 1 else (game.players[::-1], labels[::-1])
    tokens = {f"Ai(1)-{names[0]}": f"[{tags[0]}]", f"Ai(2)-{names[1]}": f"[{tags[1]}]"}
    out = []
    for line in raw[game.start_line - 1 : game.end_line]:
        if not line.strip() or line.startswith(_DROP):
            continue
        if not line.startswith(PREFIXES) and not line.startswith("Ai("):
            continue
        for full, tok in tokens.items():
            line = line.replace(full, tok)
        if line.startswith("Turn:"):
            out.append("")
        out.append(line)
    return "\n".join(out).strip() + "\n"
