"""店家賽：瑞士制配對、計分、同分排序、決賽圈，以及很多屆的彙整。

這裡只有規則，不跑 Forge：每場比賽的結果由呼叫的人回報（viewer/tourneyrun.py 用 Forge 打，測試用假的結果）。
規則照 Magic Tournament Rules（MTR）：

- 勝 3 分、平 1 分、負 0 分；輪空算勝（3 分），局數記 2-0。
- 同分依序比 OMW%、GW%、OGW%；每個勝率最低算 1/3；算對手的勝率時不算輪空。還是一樣就隨機。
- 輪數和決賽圈人數照附錄 E 的構築表（recommended_structure）；5～8 人不打瑞士，全部人直接單淘汰。
- 決賽圈單淘汰，依瑞士輪排名排種子（1 對 8、4 對 5、2 對 7、3 對 6），高種子第一局先手；不能平手。

排程（跟 MTR 不同的地方：不用等全場打完才排下一輪）：

- 第 1 輪隨機抽籤分桌，奇數人時最後一個人輪空。
- 分區：第 2 輪每兩桌一區（四個人，配出來就是勝對勝、負對負），之後每輪相鄰兩區併成一區，區數是奇數時最後一區
  併進前一區，併到整場一區為止。一區的人都打完上一輪，就配這一區的下一輪：同分的優先配在一起、不重複碰到
  同一個對手，人數奇數時排名最低、還沒輪空過的人輪空（只有含第一輪輪空那桌的區是奇數，所以每輪只有一個輪空）。
  MTR 是全場同分的人隨機配；第一輪是隨機分桌，所以「同一區裡同分的配」在統計上跟它幾乎一樣。
- 決賽圈：前一輪相鄰兩場都打完，就排下一輪那一場。
- 配對只跟結果有關，跟哪一場先打完無關。進行中的屆，同一輪可能只排了一部分。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from statistics import mean

MIN_PLAYERS = 5
MAX_PLAYERS = 64
MAX_SWISS_ROUNDS = 15
FLOOR = 1 / 3  # MTR：勝率最低算 0.33
PAIRING_BUDGET = 20000  # 配對回溯的步數上限，超過就允許重複對手（人數少、輪數多時才會發生）

# MTR 附錄 E（構築）：(人數上限, 瑞士輪數, 決賽圈人數)。0 輪瑞士＝全部人單淘汰
MTR_TABLE = [(8, 0, 0), (16, 5, 4), (32, 5, 8), (64, 6, 8), (128, 7, 8), (226, 8, 8), (409, 9, 8)]


def recommended_structure(players: int) -> tuple[int, int]:
    """依人數回傳 (瑞士輪數, 決賽圈人數)。5～8 人是 (0, 人數)：不打瑞士，全部人單淘汰。"""
    for limit, rounds, cut in MTR_TABLE:
        if players <= limit:
            return (rounds, cut) if rounds else (0, players)
    return 10, 8


def structure_problem(players: int, swiss_rounds: int, top_cut: int) -> str | None:
    """人數、輪數、決賽圈的組合不合法時回傳原因。"""
    if not MIN_PLAYERS <= players <= MAX_PLAYERS:
        return f"參賽人數要在 {MIN_PLAYERS}～{MAX_PLAYERS} 人之間（現在 {players} 人）"
    if not 0 <= swiss_rounds <= MAX_SWISS_ROUNDS:
        return f"瑞士輪數要在 0～{MAX_SWISS_ROUNDS} 輪之間"
    if swiss_rounds == 0:
        if players > 8:
            return "不打瑞士輪（全部人單淘汰）最多 8 人"
        if top_cut != players:
            return "不打瑞士輪時，全部人都進單淘汰"
        return None
    if top_cut not in (0, 4, 8):
        return "決賽圈只能是無、前 4 名或前 8 名"
    if top_cut > players:
        return f"決賽圈 {top_cut} 人比參賽人數多"
    return None


def expected_matches(players: int, swiss_rounds: int, top_cut: int) -> int:
    """一屆要打幾場（不含輪空）：瑞士每輪 ⌊人數/2⌋ 場；單淘汰不管有沒有輪空，都是人數減一場。"""
    return swiss_rounds * (players // 2) + max(0, top_cut - 1)


def bracket_order(size: int) -> list[int]:
    """單淘汰的種子位置（1 起算）：4 人 [1,4,2,3]、8 人 [1,8,4,5,2,7,3,6]，1、2 號種子決賽才會碰到。"""
    order = [1]
    while len(order) < size:
        n = len(order) * 2
        order = [s for x in order for s in (x, n + 1 - x)]
    return order


@dataclass
class Result:
    """一場比賽的結果：座位 0、1 各贏幾局，平手幾局。"""

    wins: tuple[int, int]
    draws: int = 0
    error: str | None = None

    @property
    def winner(self) -> int | None:
        """贏的座位；贏的局數一樣（含 0-0）就是平手（None）。"""
        a, b = self.wins
        return 0 if a > b else 1 if b > a else None

    def to_json(self) -> dict:
        return {"wins": list(self.wins), "draws": self.draws, "error": self.error}

    @classmethod
    def from_json(cls, d: dict) -> Result:
        return cls((int(d["wins"][0]), int(d["wins"][1])), int(d.get("draws") or 0), d.get("error"))


@dataclass
class Pairing:
    id: str  # r1-m01（瑞士第 1 輪第 1 桌）、p1-m01（決賽圈第 1 輪）
    stage: str  # swiss／playoff
    round: int  # 1 起算
    players: list[int | None]  # 座位 0、1 的參賽者；輪空時座位 1 是 None
    seeds: list[int] | None = None  # 決賽圈的種子
    result: Result | None = None
    run: str | None = None  # 這場的回放（結果 id），輪空沒有

    @property
    def bye(self) -> bool:
        return self.players[1] is None

    @property
    def done(self) -> bool:
        return self.result is not None

    def advancer(self) -> int:
        """決賽圈晉級的參賽者：輪空或贏的那位；平手（例如每局都逾時）時高種子（座位 0）晉級。"""
        if self.bye or self.result is None or self.result.winner is None:
            return self.players[0]
        return self.players[self.result.winner]

    def to_json(self) -> dict:
        return {"id": self.id, "stage": self.stage, "round": self.round, "players": self.players,
                "seeds": self.seeds, "result": self.result.to_json() if self.result else None, "run": self.run}

    @classmethod
    def from_json(cls, d: dict) -> Pairing:
        return cls(d["id"], d["stage"], int(d["round"]), list(d["players"]), d.get("seeds"),
                   Result.from_json(d["result"]) if d.get("result") else None, d.get("run"))


@dataclass
class Standing:
    player: int
    points: int = 0
    wins: int = 0  # 對戰勝場（含輪空）
    losses: int = 0
    draws: int = 0
    byes: int = 0
    game_wins: int = 0
    game_losses: int = 0
    game_draws: int = 0
    opponents: list[int] = field(default_factory=list)
    mwp: float = FLOOR
    gwp: float = FLOOR
    omw: float = FLOOR
    ogw: float = FLOOR

    def to_json(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "opponents"}


def _pair_players(order: list[int], played: dict[int, set[int]]) -> list[tuple[int, int]]:
    """依 order（排名好的在前）兩兩配對，避開已經對過的人：每個人優先配排名最接近的對手，配不下去就回溯。
    步數超過 PAIRING_BUDGET（例如輪數比人數還多）就照順序配，允許重複對手。"""
    steps = 0

    def solve(rest: list[int]) -> list[tuple[int, int]] | None:
        nonlocal steps
        if not rest:
            return []
        p, others = rest[0], rest[1:]
        for i, q in enumerate(others):
            steps += 1
            if steps > PAIRING_BUDGET:
                return None
            if q in played[p]:
                continue
            sub = solve(others[:i] + others[i + 1:])
            if sub is not None:
                return [(p, q), *sub]
        return None

    found = solve(order)
    if found is not None:
        return found
    return [(order[i], order[i + 1]) for i in range(0, len(order) - 1, 2)]


class Tournament:
    """一屆店家賽。advance() 排出現在可以打的比賽，report() 回報結果，打完所有輪就 finished。"""

    def __init__(self, number: int, players: int, swiss_rounds: int, top_cut: int, seed: int) -> None:
        self.number = number
        self.players = players
        self.swiss_rounds = swiss_rounds
        self.top_cut = top_cut
        self.seed = seed
        rng = random.Random(seed)
        self.tiebreak = [rng.random() for _ in range(players)]  # 所有同分條件都一樣時的隨機順序
        self.swiss: list[list[Pairing]] = []
        self.playoff: list[list[Pairing]] = []
        self.cut: list[int] = []  # 進決賽圈的參賽者，依種子
        self.finished = False

    @property
    def bracket_size(self) -> int:
        """決賽圈的籤表大小：進決賽圈的人數往上取 2 的次方（5 人全部單淘汰是 8）。沒有決賽圈是 0。"""
        if not self.top_cut:
            return 0
        size = 1
        while size < self.top_cut:
            size *= 2
        return size

    @property
    def playoff_rounds(self) -> int:
        return self.bracket_size.bit_length() - 1 if self.top_cut else 0

    # ---------------------------------------------------------------- 進行

    def pairings(self) -> list[Pairing]:
        return [p for rnd in (*self.swiss, *self.playoff) for p in rnd]

    def pairing(self, pid: str) -> Pairing:
        for p in self.pairings():
            if p.id == pid:
                return p
        raise KeyError(pid)

    def report(self, pid: str, result: Result, run: str | None = None) -> None:
        p = self.pairing(pid)
        p.result = result
        p.run = run

    def pending(self) -> list[Pairing]:
        """已經排了、還沒有結果的比賽。"""
        return [p for p in self.pairings() if not p.done]

    def _rng(self, what: str) -> random.Random:
        """某一步（第幾輪第幾區的配對、決賽圈種子）專用的亂數：只跟這屆的種子有關，存檔後接著打也一樣。"""
        return random.Random(f"{self.seed}:{what}")

    def match_seed(self, pid: str) -> int:
        """這場比賽的亂數種子：只跟這屆的種子和比賽編號有關，跟打的順序無關。"""
        return self._rng(pid).randrange(1, 2**31 - 1)

    def advance(self) -> list[Pairing]:
        """把現在可以排、還沒排的比賽都排出來（輪空直接記好），回傳要打的比賽；沒有新的可以排就回傳 []。
        每回報一場就可以呼叫一次。全部打完時 finished。"""
        new: list[Pairing] = []
        while not self.finished:
            batch = self._schedule()
            if batch:
                new += batch  # 排了輪空可能又解鎖下一場，再排一次
                continue
            if self._complete():
                self.finished = True
            elif not self.pending():
                raise RuntimeError(f"第 {self.number} 屆排不下去：沒有比賽在打，也排不出新的比賽")
            break
        return [p for p in new if not p.bye]

    def _schedule(self) -> list[Pairing]:
        if self.swiss_rounds and not self.swiss:
            return self._first_swiss()
        new: list[Pairing] = []
        for rnd in range(2, min(len(self.swiss) + 1, self.swiss_rounds) + 1):
            new += self._ready_pods(rnd)
        if new:
            return new
        if self.top_cut and self._swiss_done():
            return self._next_playoff() if self.playoff else self._first_playoff()
        return []

    def _swiss_done(self) -> bool:
        """瑞士輪每一輪都排完、打完了。"""
        if len(self.swiss) < self.swiss_rounds:
            return False
        if not self.swiss_rounds:
            return True
        seated = sum(x is not None for p in self.swiss[-1] for x in p.players)
        return seated == self.players and all(p.done for r in self.swiss for p in r)

    def _complete(self) -> bool:
        if not self._swiss_done():
            return False
        if not self.top_cut:
            return True
        return len(self.playoff) == self.playoff_rounds and bool(self.playoff[-1]) and self.playoff[-1][0].done

    def _first_swiss(self) -> list[Pairing]:
        """第 1 輪：隨機抽籤分桌，奇數人時最後一個人輪空。"""
        order = list(range(self.players))
        self._rng("swiss1").shuffle(order)
        bye = order.pop() if len(order) % 2 else None
        new = [Pairing(f"r1-m{k + 1:02d}", "swiss", 1, [order[i], order[i + 1]])
               for k, i in enumerate(range(0, len(order), 2))]
        if bye is not None:
            new.append(Pairing("r1-bye", "swiss", 1, [bye, None], result=Result((2, 0))))
        self.swiss.append(new)
        return new

    def _pods(self, rnd: int) -> list[list[int]]:
        """第 rnd 輪（2 起）的分區，每區是一串參賽者：第 1 輪的桌次（輪空那桌在最後）兩兩一區，之後每輪
        相鄰兩區併一區，區數是奇數時最後一區併進前一區，併到整場一區為止。"""
        groups = [[x for x in p.players if x is not None] for p in self.swiss[0]]
        for _ in range(rnd - 1):
            if len(groups) == 1:
                break
            merged = [groups[i] + groups[i + 1] for i in range(0, len(groups) - 1, 2)]
            if len(groups) % 2:
                merged[-1] += groups[-1]
            groups = merged
        return groups

    def _ready_pods(self, rnd: int) -> list[Pairing]:
        """第 rnd 輪還沒配、而且區裡每個人都打完上一輪的區，配好回傳。"""
        pods = self._pods(rnd)
        seated = ({x for p in self.swiss[rnd - 1] for x in p.players if x is not None}
                  if len(self.swiss) >= rnd else set())
        finished = {x for p in self.swiss[rnd - 2] if p.done for x in p.players if x is not None}
        new: list[Pairing] = []
        for j, pod in enumerate(pods):
            if pod[0] not in seated and all(x in finished for x in pod):
                new += self._pair_pod(rnd, j, pods)
        return new

    def _pair_pod(self, rnd: int, j: int, pods: list[list[int]]) -> list[Pairing]:
        """配第 rnd 輪第 j 區：同分的人隨機排、優先配同分的，避開對過的人；人數奇數時排名最低、還沒輪空過的人輪空。
        桌號接在前面幾區後面，不管哪一區先配，桌號都一樣。"""
        pod = pods[j]
        played: dict[int, set[int]] = {i: set() for i in range(self.players)}
        byes: set[int] = set()
        for p in (p for r in self.swiss for p in r):
            a, b = p.players
            if b is None:
                byes.add(a)
            else:
                played[a].add(b)
                played[b].add(a)
        points = {s.player: s.points for s in self.standings()}
        rng = self._rng(f"swiss{rnd}-{j}")
        shuffle = {i: rng.random() for i in pod}
        order = sorted(pod, key=lambda i: (-points[i], shuffle[i]))
        bye = None
        if len(order) % 2:
            bye = next((i for i in reversed(order) if i not in byes), order[-1])
            order.remove(bye)
        start = sum(len(pods[i]) // 2 for i in range(j))
        new = [Pairing(f"r{rnd}-m{start + k + 1:02d}", "swiss", rnd, [a, b])
               for k, (a, b) in enumerate(_pair_players(order, played))]
        if bye is not None:
            new.append(Pairing(f"r{rnd}-bye", "swiss", rnd, [bye, None], result=Result((2, 0))))
        while len(self.swiss) < rnd:
            self.swiss.append([])
        self.swiss[rnd - 1] = sorted(self.swiss[rnd - 1] + new, key=lambda p: (p.bye, p.id))
        return new

    def _first_playoff(self) -> list[Pairing]:
        if self.swiss_rounds:
            self.cut = [s.player for s in self.standings()[: self.top_cut]]
        else:  # 不打瑞士：全部人隨機排種子
            self.cut = list(range(self.players))
            self._rng("cut").shuffle(self.cut)
        size = self.bracket_size
        order = bracket_order(size)
        new = []
        for k in range(0, size, 2):
            s1, s2 = sorted(order[k:k + 2])
            a = self.cut[s1 - 1]
            b = self.cut[s2 - 1] if s2 <= len(self.cut) else None  # 種子比人數大＝輪空
            new.append(Pairing(f"p1-m{k // 2 + 1:02d}", "playoff", 1, [a, b], seeds=[s1, s2] if b is not None else [s1],
                               result=Result((2, 0)) if b is None else None))
        self.playoff.append(new)
        return new

    def _next_playoff(self) -> list[Pairing]:
        """決賽圈第 r 輪第 k 場：第 r-1 輪的第 2k-1、2k 場都打完就排，高種子坐座位 0。"""
        seed_of = {p: i + 1 for i, p in enumerate(self.cut)}
        new = []
        for rnd in range(2, self.playoff_rounds + 1):
            if len(self.playoff) < rnd - 1:
                break
            prev = {p.id: p for p in self.playoff[rnd - 2]}
            have = {p.id for p in self.playoff[rnd - 1]} if len(self.playoff) >= rnd else set()
            added = []
            for k in range(self.bracket_size >> rnd):
                pid = f"p{rnd}-m{k + 1:02d}"
                f1, f2 = prev.get(f"p{rnd - 1}-m{2 * k + 1:02d}"), prev.get(f"p{rnd - 1}-m{2 * k + 2:02d}")
                if pid in have or not (f1 and f2 and f1.done and f2.done):
                    continue
                a, b = sorted((f1.advancer(), f2.advancer()), key=lambda x: seed_of[x])
                added.append(Pairing(pid, "playoff", rnd, [a, b], seeds=[seed_of[a], seed_of[b]]))
            if added:
                if len(self.playoff) < rnd:
                    self.playoff.append([])
                self.playoff[rnd - 1] = sorted(self.playoff[rnd - 1] + added, key=lambda p: p.id)
                new += added
        return new

    # ---------------------------------------------------------------- 排名

    def standings(self) -> list[Standing]:
        """瑞士輪的積分榜（只算已經有結果的比賽），依積分、OMW%、GW%、OGW%、隨機排序。"""
        st = {i: Standing(i) for i in range(self.players)}
        for p in (p for r in self.swiss for p in r if p.done):
            a, b = p.players
            if b is None:
                s = st[a]
                s.points += 3
                s.wins += 1
                s.byes += 1
                s.game_wins += 2
                continue
            r = p.result
            for seat, me, opp in ((0, a, b), (1, b, a)):
                s = st[me]
                s.opponents.append(opp)
                s.game_wins += r.wins[seat]
                s.game_losses += r.wins[1 - seat]
                s.game_draws += r.draws
                if r.winner is None:
                    s.points += 1
                    s.draws += 1
                elif r.winner == seat:
                    s.points += 3
                    s.wins += 1
                else:
                    s.losses += 1
        for s in st.values():
            rounds = s.wins + s.losses + s.draws
            games = s.game_wins + s.game_losses + s.game_draws
            s.mwp = max(FLOOR, s.points / (3 * rounds)) if rounds else FLOOR
            s.gwp = max(FLOOR, (3 * s.game_wins + s.game_draws) / (3 * games)) if games else FLOOR
        for s in st.values():
            s.omw = mean(st[o].mwp for o in s.opponents) if s.opponents else FLOOR
            s.ogw = mean(st[o].gwp for o in s.opponents) if s.opponents else FLOOR
        return sorted(st.values(), key=lambda s: (-s.points, -round(s.omw, 9), -round(s.gwp, 9), -round(s.ogw, 9),
                                                  self.tiebreak[s.player]))

    def final_order(self) -> list[int]:
        """最後的名次（第一個是冠軍）。決賽圈依淘汰的輪次排，同一輪淘汰的依種子；沒進決賽圈的依瑞士積分榜。"""
        standings = [s.player for s in self.standings()]
        if not self.playoff:
            return standings
        seed_of = {p: i for i, p in enumerate(self.cut)}
        out_round: dict[int, int] = {}  # 參賽者 → 在第幾輪被淘汰（冠軍是輪數＋1）
        for rnd in self.playoff:
            for p in rnd:
                if p.bye or not p.done:
                    continue
                loser = p.players[1] if p.advancer() == p.players[0] else p.players[0]
                out_round[loser] = p.round
        if self._complete():
            out_round[self.playoff[-1][0].advancer()] = self.playoff_rounds + 1
        cut = sorted(self.cut, key=lambda x: (-out_round.get(x, 0), seed_of[x]))
        return cut + [p for p in standings if p not in seed_of]

    def to_json(self) -> dict:
        return {"number": self.number, "players": self.players, "swiss_rounds": self.swiss_rounds,
                "top_cut": self.top_cut, "seed": self.seed, "tiebreak": self.tiebreak, "cut": self.cut,
                "finished": self.finished,
                "swiss": [[p.to_json() for p in r] for r in self.swiss],
                "playoff": [[p.to_json() for p in r] for r in self.playoff]}

    @classmethod
    def from_json(cls, d: dict) -> Tournament:
        t = cls(int(d["number"]), int(d["players"]), int(d["swiss_rounds"]), int(d["top_cut"]), int(d["seed"]))
        t.tiebreak = list(d["tiebreak"])
        t.cut = list(d.get("cut") or [])
        t.finished = bool(d.get("finished"))
        t.swiss = [[Pairing.from_json(p) for p in r] for r in d.get("swiss", [])]
        t.playoff = [[Pairing.from_json(p) for p in r] for r in d.get("playoff", [])]
        return t


def stage_label(t: Tournament, p: Pairing) -> str:
    """「第 2 輪」「八強」「四強」「決賽」。"""
    if p.stage == "swiss":
        return f"第 {p.round} 輪"
    size = t.bracket_size >> (p.round - 1)  # 看籤表，不看這一輪現在排了幾場（可能只排了一部分）
    return {2: "決賽", 4: "四強", 8: "八強"}.get(size, f"決賽圈第 {p.round} 輪")


# ---------------------------------------------------------------- 很多屆的彙整

PLACE_BUCKETS = [(1, 1, "冠軍"), (2, 2, "亞軍"), (3, 4, "第 3～4 名"), (5, 8, "第 5～8 名"), (9, 16, "第 9～16 名"),
                 (17, 32, "第 17～32 名"), (33, MAX_PLAYERS, "第 33 名以後")]


def _rate(n: int, d: int) -> float | None:
    return n / d if d else None


def _matches_of(t: Tournament):
    """這屆每一場打完的比賽（不含輪空）：(座位 0, 座位 1, 結果)。"""
    for p in t.pairings():
        if p.done and not p.bye:
            yield p.players[0], p.players[1], p.result


def event_rows(t: Tournament, entrants: list[dict]) -> list[dict]:
    """一屆的最終名次表：名次、參賽者（牌組、風格）、瑞士戰績和同分條件、有沒有進決賽圈。"""
    st = {s.player: s for s in t.standings()}
    cut = set(t.cut)
    rows = []
    for place, i in enumerate(t.final_order(), 1):
        s = st[i]
        rows.append({"place": place, "player": i, "name": entrants[i]["name"], "deck": entrants[i]["deck"],
                     "ai": entrants[i].get("ai"), "me": bool(entrants[i].get("me")), "cut": i in cut, **s.to_json()})
    return rows


def summarize(entrants: list[dict], decks: list[dict], events: list[Tournament]) -> dict:
    """打完的每一屆合起來：我的牌組（名次分布、進決賽圈率、奪冠率、對每副牌組的戰績）和每副牌組的表現。

    entrants：[{name, deck（decks 的索引）, me, ai}]；decks：[{name}]。決賽圈的比賽也算進對戰戰績；
    牌組的對戰勝率不算同一副牌組互打（一定一勝一負）。"""
    done = [t for t in events if t.finished]
    out: dict = {"events": len(done), "me": None, "decks": []}
    if not done:
        return out
    has_cut = all(0 < t.top_cut < t.players for t in done)
    places: dict[int, list[int]] = {i: [] for i in range(len(entrants))}
    made_cut = {i: 0 for i in range(len(entrants))}
    champions = {i: 0 for i in range(len(entrants))}
    swiss = {i: [0, 0, 0, 0] for i in range(len(entrants))}  # 積分、勝、負、平
    vs: dict[int, dict[int, list[int]]] = {i: {} for i in range(len(entrants))}  # 參賽者 → 對手牌組 → [勝,負,平]
    for t in done:
        order = t.final_order()
        for place, i in enumerate(order, 1):
            places[i].append(place)
        champions[order[0]] += 1
        for i in t.cut:
            made_cut[i] += 1
        for s in t.standings():
            swiss[s.player][0] += s.points
            swiss[s.player][1] += s.wins
            swiss[s.player][2] += s.losses
            swiss[s.player][3] += s.draws
        for a, b, r in _matches_of(t):
            for seat, me, opp in ((0, a, b), (1, b, a)):
                rec = vs[me].setdefault(entrants[opp]["deck"], [0, 0, 0])
                rec[2 if r.winner is None else 0 if r.winner == seat else 1] += 1

    def vs_rows(records: dict[int, list[int]]) -> list[dict]:
        rows = [{"deck": d, "name": decks[d]["name"], "wins": w, "losses": l, "draws": dr, "matches": w + l + dr,
                 "rate": _rate(w, w + l + dr)} for d, (w, l, dr) in records.items()]
        return sorted(rows, key=lambda r: (-r["matches"], r["name"]))

    me = next((i for i, e in enumerate(entrants) if e.get("me")), None)
    if me is not None:
        n = len(done)
        out["me"] = {
            "player": me, "name": entrants[me]["name"], "deck": entrants[me]["deck"],
            "deck_name": decks[entrants[me]["deck"]]["name"], "events": n,
            "top_cut": _rate(made_cut[me], n) if has_cut else None,
            "champion": _rate(champions[me], n),
            "avg_place": mean(places[me]),
            "places": [{"label": label, "count": sum(lo <= p <= hi for p in places[me])}
                       for lo, hi, label in PLACE_BUCKETS if lo <= max(t.players for t in done)],
            "points": swiss[me][0] / n,
            "record": [swiss[me][1] / n, swiss[me][2] / n, swiss[me][3] / n],
            "vs": vs_rows(vs[me]),
        }
    for d, deck in enumerate(decks):
        members = [i for i, e in enumerate(entrants) if e["deck"] == d]
        if not members:
            continue
        w = l = dr = 0
        for i in members:
            for opp_deck, (a, b, c) in vs[i].items():
                if opp_deck != d:
                    w, l, dr = w + a, l + b, dr + c
        seats = len(members) * len(done)
        out["decks"].append({
            "deck": d, "name": deck["name"], "players": len(members),
            "avg_place": mean(p for i in members for p in places[i]),
            "top_cut": _rate(sum(made_cut[i] for i in members), seats) if has_cut else None,
            "champions": sum(champions[i] for i in members),
            "wins": w, "losses": l, "draws": dr, "rate": _rate(w, w + l + dr),
        })
    out["decks"].sort(key=lambda r: (r["avg_place"], r["name"]))
    return out
