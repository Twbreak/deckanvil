"""店家賽的規則：MTR 輪數表、瑞士制配對、計分和同分排序、決賽圈、很多屆的彙整。"""

from __future__ import annotations

import random
from collections import Counter

import pytest

from deckanvil.tournament import (FLOOR, Pairing, Result, Tournament, _pair_players, bracket_order,
                                  expected_matches, recommended_structure, structure_problem, summarize)


def play(t: Tournament, decide) -> list[Pairing]:
    """一直排下一輪、回報結果到整屆打完。decide(pairing) 回傳 Result。回傳依序打過的比賽。"""
    played = []
    while not t.finished:
        batch = t.advance()
        assert batch or t.finished, "沒有比賽可以打，整屆卻還沒結束"
        for p in batch:
            t.report(p.id, decide(p), run=f"run-{p.id}")
            played.append(p)
    return played


def random_results(seed: int):
    rng = random.Random(seed)

    def decide(p: Pairing) -> Result:
        roll = rng.random()
        if p.stage == "swiss" and roll < 0.08:
            return Result((1, 1), 1)
        return rng.choice([Result((2, 0)), Result((2, 1)), Result((0, 2)), Result((1, 2))])

    return decide


@pytest.mark.parametrize("players,expected", [
    (5, (0, 5)), (8, (0, 8)), (9, (5, 4)), (16, (5, 4)), (17, (5, 8)), (32, (5, 8)), (33, (6, 8)), (64, (6, 8)),
])
def test_mtr_table(players, expected):
    assert recommended_structure(players) == expected
    assert structure_problem(players, *expected) is None


def test_structure_problems():
    assert "5～64" in structure_problem(4, 0, 4)
    assert "5～64" in structure_problem(65, 6, 8)
    assert structure_problem(9, 0, 9)  # 不打瑞士最多 8 人
    assert structure_problem(8, 0, 4)  # 不打瑞士就全部人進單淘汰
    assert structure_problem(12, 4, 2)  # 決賽圈只能 0、4、8
    assert structure_problem(6, 3, 8)  # 決賽圈比人數多
    assert structure_problem(12, 4, 0) is None  # 只打瑞士、不打決賽圈也可以


def test_bracket_order_meets_top_seeds_last():
    assert bracket_order(4) == [1, 4, 2, 3]
    assert bracket_order(8) == [1, 8, 4, 5, 2, 7, 3, 6]


def test_pairing_backtracks_to_avoid_rematches():
    played = {0: {1}, 1: {0}, 2: set(), 3: set()}
    assert _pair_players([0, 1, 2, 3], played) == [(0, 2), (1, 3)]
    played = {0: {1, 2}, 1: {0}, 2: {0}, 3: set()}
    assert _pair_players([0, 1, 2, 3], played) == [(0, 3), (1, 2)]
    # 怎麼配都會重複（大家都對過）：照順序配，不會卡住
    everyone = {i: {j for j in range(4) if j != i} for i in range(4)}
    assert _pair_players([0, 1, 2, 3], everyone) == [(0, 1), (2, 3)]


def _swiss(t: Tournament, rounds: list[list[tuple]]) -> None:
    """手動放進瑞士輪的結果：(a, b, 勝, 勝, 平)；b 是 None 就是輪空。"""
    for r, matches in enumerate(rounds, 1):
        t.swiss.append([Pairing(f"r{r}-m{k}", "swiss", r, [m[0], m[1]],
                                result=Result((2, 0)) if m[1] is None else Result((m[2], m[3]), m[4]))
                        for k, m in enumerate(matches)])


def test_points_and_tiebreakers_follow_mtr():
    t = Tournament(1, 5, 2, 0, seed=1)
    _swiss(t, [[(0, 1, 2, 0, 0), (2, 3, 2, 1, 0), (4, None)],
               [(0, 2, 1, 1, 1), (4, 1, 2, 1, 0), (3, None)]])
    st = {s.player: s for s in t.standings()}
    assert [s.player for s in t.standings()] == [4, 2, 0, 3, 1]  # 0 和 2 同分，2 的 OMW% 比較高
    assert (st[4].points, st[4].byes, st[4].wins) == (6, 1, 2)
    assert (st[0].points, st[0].draws) == (4, 1)
    assert st[1].mwp == pytest.approx(FLOOR)  # 0 分也算 1/3
    assert st[1].gwp == pytest.approx(FLOOR)  # 1 勝 4 敗＝0.2，算 1/3
    assert st[0].gwp == pytest.approx(10 / 15)  # 3 勝 1 敗 1 平
    assert st[0].omw == pytest.approx((FLOOR + 4 / 6) / 2)
    assert st[2].omw == pytest.approx((3 / 6 + 4 / 6) / 2)  # 3 號輪空那輪算進他自己的勝率
    assert st[4].omw == pytest.approx(FLOOR)  # 對手只有 1 號（輪空不算對手）
    assert st[2].ogw == pytest.approx((9 / 15 + 10 / 15) / 2)


@pytest.mark.parametrize("players", [5, 6, 7, 8, 9, 10, 13, 16, 17, 24, 31, 32, 33, 47, 64])
def test_whole_events_are_consistent(players):
    rounds, cut = recommended_structure(players)
    for seed in range(3):
        t = Tournament(1, players, rounds, cut, seed=seed)
        played = play(t, random_results(seed))
        assert len(played) == expected_matches(players, rounds, cut)
        assert len(t.swiss) == rounds
        for rnd in t.swiss:  # 每輪每個人剛好出現一次
            seats = [p for pr in rnd for p in pr.players if p is not None]
            assert sorted(seats) == list(range(players))
        byes = [pr.players[0] for rnd in t.swiss for pr in rnd if pr.bye]
        assert len(byes) == len(set(byes))  # 同一個人不會輪空兩次
        meetings = Counter(frozenset(pr.players) for rnd in t.swiss for pr in rnd if not pr.bye)
        assert max(meetings.values(), default=1) == 1  # 瑞士輪不會碰到同一個對手兩次
        order = t.final_order()
        assert sorted(order) == list(range(players))
        final = t.playoff[-1][0]
        assert len(t.playoff[-1]) == 1 and order[0] == final.advancer()
        assert order[1] in final.players and order[1] != order[0]


def test_top8_is_seeded_from_swiss_standings():
    t = Tournament(1, 17, 5, 8, seed=3)
    decide = random_results(3)
    while not t.playoff:
        for p in t.advance():
            t.report(p.id, decide(p))
    standings = [s.player for s in t.standings()]
    first = t.playoff[0]
    assert t.cut == standings[:8]
    assert [p.seeds for p in first] == [[1, 8], [4, 5], [2, 7], [3, 6]]
    assert [p.players for p in first] == [[standings[a - 1], standings[b - 1]] for a, b in ([1, 8], [4, 5], [2, 7], [3, 6])]


def test_playoff_rounds_and_final_placement():
    t = Tournament(1, 9, 5, 4, seed=5)
    decide = random_results(5)
    while not t.playoff:
        for p in t.advance():
            t.report(p.id, decide(p))
    seeds = t.cut
    semis = t.playoff[0]
    assert [p.seeds for p in semis] == [[1, 4], [2, 3]]
    t.report(semis[0].id, Result((0, 2)))  # 4 號種子爆冷
    t.report(semis[1].id, Result((0, 0), 5))  # 5 局都逾時：高種子（2 號）晉級
    final = t.advance()
    assert len(final) == 1 and final[0].players == [seeds[1], seeds[3]]  # 高種子坐座位 0（第一局先手）
    assert final[0].seeds == [2, 4]
    t.report(final[0].id, Result((1, 2)))
    assert t.advance() == [] and t.finished
    order = t.final_order()
    assert order[:4] == [seeds[3], seeds[1], seeds[0], seeds[2]]  # 冠軍、亞軍、四強依種子
    swiss_rest = [s.player for s in t.standings() if s.player not in seeds]
    assert order[4:] == swiss_rest


def test_small_event_is_single_elimination_with_byes():
    t = Tournament(1, 5, 0, 5, seed=2)
    first = t.advance()
    assert len(first) == 1 and first[0].seeds == [4, 5]  # 1～3 號種子輪空
    assert sum(p.bye for p in t.playoff[0]) == 3
    assert t.advance() == []  # 這輪還沒打完
    assert [p.id for p in t.pending()] == [first[0].id]
    t.report(first[0].id, Result((2, 1)))
    play(t, random_results(2))
    assert sum(1 for p in t.pairings() if not p.bye) == 4
    assert len(t.playoff) == 3


def test_seeded_runs_repeat_and_survive_saving():
    def run(save_midway: bool) -> list:
        t = Tournament(4, 20, 5, 8, seed=99)
        decide = random_results(7)
        for step in range(100):
            if t.finished:
                break
            if save_midway and step == 3:
                t = Tournament.from_json(t.to_json())
            for p in t.advance():
                t.report(p.id, decide(p))
        return [t.final_order(), [p.to_json() for p in t.pairings()], t.match_seed("r2-m03")]

    assert run(False) == run(True)
    assert Tournament(1, 9, 5, 4, seed=1).match_seed("r1-m01") != Tournament(1, 9, 5, 4, seed=2).match_seed("r1-m01")


def test_summary_over_many_events():
    decks = [{"name": "Strong"}, {"name": "Weak"}, {"name": "Middle"}]
    entrants = ([{"name": "我", "deck": 2, "me": True}] + [{"name": f"S{i}", "deck": 0} for i in range(4)]
                + [{"name": f"W{i}", "deck": 1} for i in range(4)] + [{"name": "M1", "deck": 2}])
    power = {0: 3, 2: 2, 1: 1}

    def decide(p: Pairing) -> Result:  # 牌組強的一定贏；一樣強就座位 0 贏
        a, b = (power[entrants[x]["deck"]] for x in p.players)
        return Result((2, 0)) if a >= b else Result((0, 2))

    events = []
    for n in range(6):
        t = Tournament(n + 1, len(entrants), 5, 4, seed=n)
        play(t, decide)
        events.append(t)
    events.append(Tournament(7, len(entrants), 5, 4, seed=9))  # 沒打完的不算
    s = summarize(entrants, decks, events)
    assert s["events"] == 6
    me = s["me"]
    assert me["deck_name"] == "Middle" and me["events"] == 6
    assert sum(b["count"] for b in me["places"]) == 6
    assert me["champion"] == 0  # 比 Strong 弱，不可能奪冠
    vs = {r["name"]: r for r in me["vs"]}
    assert vs["Weak"]["losses"] == 0 and vs["Strong"]["wins"] == 0
    rows = {r["name"]: r for r in s["decks"]}
    assert rows["Strong"]["rate"] == 1 and rows["Weak"]["rate"] == 0  # 同一副互打不算
    assert rows["Strong"]["champions"] == 6
    assert rows["Strong"]["top_cut"] > rows["Weak"]["top_cut"]
    assert [r["name"] for r in s["decks"]][0] == "Strong"  # 依平均名次排
    assert summarize(entrants, decks, [])["me"] is None
