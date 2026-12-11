import json
from pathlib import Path

import pytest

from deckanvil.analyze import (
    analyze_results,
    find_game,
    idle_turns,
    is_flood,
    is_screw,
    life_by_round,
    write_outputs,
)
from deckanvil.forgelog import condensed_game, parse_log

# 牌組名稱故意帶 $ 和括號；A 的牌編號 1–6，B 的牌 7–12，衍生物從 100 起
A = "$5 Red (test)"
B = "Blue Wall (test)"
P1 = f"Ai(1)-{A}"
P2 = f"Ai(2)-{B}"

DECK_A = f"""[metadata]
Name={A}
[Main]
3 Mountain
2 Shock
1 Never Cast
"""
DECK_B = f"""[metadata]
Name={B}
[Main]
3 Island
2 Counterspell
1 Cycling Land
"""

GAME1 = f"""Mulligan: {P1} has mulliganed down to 6 cards.
Mulligan: {P1} has kept a hand of 6 cards
Mulligan: {P2} has kept a hand of 7 cards
Turn: Turn 1 ({P1})
Phase: {P1}'s Main phase, precombat
Land: {P1} played Mountain (1)
Turn: Turn 2 ({P2})
Land: {P2} played Island (7)
Discard: {P2} discards Cycling Land (12).
Turn: Turn 3 ({P1})
Land: {P1} played Mountain (2)
Mana: Mountain (1) - {{T}}: Add {{R}}.
Add To Stack: {P1} cast Shock targeting [{P2}]
Mana: Island (7) - {{T}}: Add {{U}}.
Add To Stack: {P2} cast Counterspell targeting [Shock - Shock deals 2 damage to any target. by {P1} (4)]
Resolve Stack: Counterspell (10) - Counter Shock (4).
Turn: Turn 4 ({P2})
Combat: {P2} assigned Drake Token (100) to attack {P1}.
Combat: {P1} didn't block Drake Token (100).
Damage: Drake Token (100) deals 4 combat damage to {P1}.
Life: Life: {P1} 20 > 16
Turn: Turn 5 ({P1})
Add To Stack: {P1} cast Shock targeting [{P2}]
Damage: Shock (5) deals 2 non-combat damage to {P2}.
Life: Life: {P2} 20 > 18
Phase: {P1}'s Cleanup step
Discard: {P1} discards Mountain (3).
Turn: Turn 6 ({P2})
Damage: Drake Token (100) deals 16 combat damage to {P1}.
Life: Life: {P1} 16 > 0
Game Outcome: Turn 3
Game Outcome: {P1} has lost because life total reached 0
Game Outcome: {P2} has won because all opponents have lost
Match Result: {P1}: 0 {P2}: 1

Game Result: Game 1 ended in 1200 ms. {P2} has won!
"""

GAME2 = f"""Mulligan: {P1} has kept a hand of 7 cards
Mulligan: {P2} has kept a hand of 7 cards
Turn: Turn 1 ({P1})
Land: {P1} played Mountain (1)
Turn: Turn 2 ({P2})
Land: {P2} played Island (7)
Turn: Turn 3 ({P1})
Land: {P1} played Mountain (2)
Add To Stack: {P1} cast Shock targeting [{P2}]
Damage: Shock (4) deals 20 non-combat damage to {P2}.
Life: Life: {P2} 20 > 0
Game Outcome: Turn 2
Game Outcome: {P2} has lost because life total reached 0
Game Result: Game 2 ended in 800 ms. {P1} has won!
"""


def make_log(tmp: Path, games: str = GAME1 + GAME2) -> Path:
    results = tmp / "forge-test"
    (results / "logs").mkdir(parents=True)
    user = tmp / "forge-user" / "decks" / "constructed"
    user.mkdir(parents=True)
    (user / "deckanvil_a.dck").write_text(DECK_A, encoding="utf-8")
    (user / "deckanvil_b.dck").write_text(DECK_B, encoding="utf-8")
    header = (f"$ java -jar forge.jar sim -d deckanvil_a.dck deckanvil_b.dck -n 2 -f Constructed\n\n"
              f"Simulation mode\n{P1} vs {P2} - two games of Constructed\n")
    log = results / "logs" / "deckanvil_a__vs__deckanvil_b__000.log"
    log.write_text(header + games + "\n\n===== stderr（exit code 0）=====\n", encoding="utf-8")
    return log


def test_parse_game_events(tmp_path):
    log = make_log(tmp_path)
    lf = parse_log(log, [tmp_path / "forge-user"])
    assert lf.players == [A, B]
    assert lf.owner_mode == "deck-size"
    g1, g2 = lf.games
    assert (g1.winner, g1.loser_reason, g1.on_play, g1.hands, g1.rounds, g1.ms) == (
        2, "life total reached 0", 1, [6, 7], 3, 1200)
    assert g1.lands == [[1, 1, 0], [1, 0, 0]]
    assert g1.mana == [[0, 1, 0], [1, 0, 0]]
    assert [(c.player, c.card, c.turn) for c in g1.casts] == [(1, "Shock", 2), (2, "Counterspell", 1), (1, "Shock", 3)]
    assert g1.counters == [{"round": 2, "by": "Counterspell", "by_owner": 2, "card": "Shock", "card_owner": 1}]
    # 指定堆疊上的咒語：名稱後面的說明要去掉
    assert g1.targeted == [{"round": 2, "player": 2, "card": "Counterspell", "target": "Shock", "target_owner": 1}]
    # 衍生物靠攻擊宣告判斷歸屬；非戰鬥傷害也要抓到
    dmg = [(e.source, e.source_owner, e.amount, e.combat, e.target) for e in g1.damage]
    assert dmg == [("Drake Token", 2, 4, True, "P1"), ("Shock", 1, 2, False, "P2"), ("Drake Token", 2, 16, True, "P1")]
    # 循環（不是清除步驟）的棄牌不算手牌超過上限
    assert [(d["player"], d["card"], d["cleanup"], d["land"]) for d in g1.discards] == [
        (2, "Cycling Land", False, False), (1, "Mountain", True, True)]
    assert life_by_round(g1, 1) == [20, 16, 0]
    assert g1.final_life(2) == 18
    assert g2.winner == 1 and g2.on_play == 1


def test_token_owner_is_per_game(tmp_path):
    # 編號每局重新分配：第 1 局 P2 的 Drake Token (100)，第 2 局換成 P1 的 Goblin Token (100)
    game2 = f"""Mulligan: {P1} has kept a hand of 7 cards
Mulligan: {P2} has kept a hand of 7 cards
Turn: Turn 1 ({P1})
Land: {P1} played Mountain (1)
Turn: Turn 2 ({P2})
Turn: Turn 3 ({P1})
Combat: {P1} assigned Goblin Token (100) to attack {P2}.
Combat: {P2} didn't block Goblin Token (100).
Damage: Goblin Token (100) deals 20 combat damage to {P2}.
Life: Life: {P2} 20 > 0
Game Outcome: Turn 2
Game Outcome: {P2} has lost because life total reached 0
Game Result: Game 2 ended in 800 ms. {P1} has won!
"""
    lf = parse_log(make_log(tmp_path, GAME1 + game2), [tmp_path / "forge-user"])
    g1, g2 = lf.games
    assert [(e.source, e.source_owner) for e in g1.damage if "Token" in e.source] == [("Drake Token", 2)] * 2
    assert [(e.source, e.source_owner) for e in g2.damage] == [("Goblin Token", 1)]


def test_screw_and_flood():
    from deckanvil.forgelog import Cast, Game

    g = Game("x.log", 1, [A, B])
    g.lands = [[1, 1, 0, 1, 1, 1], [1, 1, 1]]
    g.casts = [Cast(1, "Shock", 2, 2), Cast(1, "Shock", 5, 5)]
    assert is_screw(g)  # 第 3 回合只有 2 張地
    assert idle_turns(g) == 2  # 第 4、6 回合有上地但沒施放
    assert is_flood(g)
    g.casts.append(Cast(1, "Shock", 6, 6))
    assert not is_flood(g)


def test_analyze_results_and_outputs(tmp_path):
    make_log(tmp_path)
    results = tmp_path / "forge-test"
    reports, files = analyze_results(results, user_dir=tmp_path / "forge-user")
    assert [r.name for r in reports] == [A, B]  # 雙方各一份，先排坐 Ai(1) 的
    rep = reports[0]
    s = rep.stats
    assert s["overall"]["wins"] == 1 and s["overall"]["decided"] == 2
    assert s["never_used"] == ["Never Cast"]
    cards = {c["card"]: c for c in s["cards"]}
    assert cards["Shock"]["games_used"] == 2 and cards["Shock"]["total"] == 3
    assert cards["Shock"]["avg_first_turn"] == 2.0
    assert cards["Mountain"]["land"] and cards["Mountain"]["total"] == 4
    assert s["tempo"]["loser_on_play"] == 1.0
    assert s["losses"]["damage_sources"][0]["source"] == "Drake Token"
    assert s["losses"]["countered"] == [("Shock", 1)]
    assert s["opponent_cards"][0]["card"] == "Counterspell"
    assert s["mana"]["cleanup_discards"]["lands"] == 1
    assert s["damage_dealt"][0] == {"source": "Shock", "amount": 22, "share": 1.0, "combat_share": 0.0,
                                    "per_game": 11.0, "games": 2}

    out = tmp_path / "analysis"
    report = write_outputs(results, out, reports, files, min_games=1)
    text = report.read_text(encoding="utf-8")
    assert "## $5 Red (test)" in text and "Never Cast" in text and "先看限制" in text
    data = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
    assert [d["deck"] for d in data["decks"]] == [A, B]
    assert [(d["slug"], d["seats"], d["log_name"]) for d in data["decks"]] == [
        ("5-red-test", [1], A), ("blue-wall-test", [2], B)]
    assert data["perspective"] == "each-deck"
    # 每局只寫一次（換邊的複本不寫）
    assert len((out / "games.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    # 每副牌自己的統計報告：只有那一節
    own = (out / "report--blue-wall-test.md").read_text(encoding="utf-8")
    assert f"## {B}" in own and f"## {A}" not in own and "共 2 局" in own
    assert "共 2 局" in text  # 合併版的局數不會重複算
    kg = sorted(p.name for p in (out / "key-games").iterdir())
    assert any("fastest-loss" in n for n in kg) and any("fastest-win" in n for n in kg)


def test_condensed_and_find_game(tmp_path):
    log = make_log(tmp_path)
    g1 = parse_log(log).games[0]
    text = condensed_game(log, g1)
    assert "Phase:" not in text and "Mana:" not in text
    assert "[我方] played Mountain (1)" in text and "[對手]" in text
    assert "Game 2" not in text
    shown = find_game(tmp_path / "forge-test", f"{log.name}#2")
    assert "Game 2 ended" in shown
    with pytest.raises(ValueError):
        find_game(tmp_path / "forge-test", f"{log.name}#9")


def test_without_deck_files_falls_back_to_evidence(tmp_path):
    log = make_log(tmp_path)
    lf = parse_log(log, [])  # 找不到 .dck
    assert lf.owner_mode == "evidence"
    g1 = lf.games[0]
    # 沒有張數也能從施放紀錄判斷反擊的是誰的牌
    assert g1.counters[0]["card_owner"] == 1


def test_quiet_logs_raise(tmp_path):
    results = tmp_path / "forge-q"
    (results / "logs").mkdir(parents=True)
    (results / "logs" / "a.log").write_text(
        f"Game Result: Game 1 ended in 100 ms. {P1} has won!\n", encoding="utf-8")
    with pytest.raises(ValueError, match="--quiet"):
        analyze_results(results)


def test_same_name_decks_from_different_files_stay_separate(tmp_path):
    # 同一副牌的兩個版本都叫 Blue Wall (test)，分別在兩個 log 檔：分析時要分成兩組對手
    log = make_log(tmp_path)
    text = log.read_text(encoding="utf-8")
    (tmp_path / "forge-user" / "decks" / "constructed" / "deckanvil_b2.dck").write_text(DECK_B, encoding="utf-8")
    log.with_name("deckanvil_a__vs__deckanvil_b2__001.log").write_text(
        text.replace("deckanvil_b.dck", "deckanvil_b2.dck"), encoding="utf-8")
    reports, _ = analyze_results(tmp_path / "forge-test", user_dir=tmp_path / "forge-user")
    assert reports[0].name == A
    assert {r.name for r in reports[1:]} == {f"{B}（deckanvil_b）", f"{B}（deckanvil_b2）"}  # 兩個版本各一份
    opps = {m["opponent"] for m in reports[0].matchups}
    assert opps == {f"{B}（deckanvil_b）", f"{B}（deckanvil_b2）"}
    assert all(m["games"] == 2 for m in reports[0].matchups)


def test_results_copy_of_dck_wins_over_forge_user(tmp_path):
    # forge-user 裡的 .dck 之後被改成新版（多了一張牌）；結果資料夾裡留的是當時的版本
    make_log(tmp_path)
    results = tmp_path / "forge-test"
    (results / "decks").mkdir()
    (results / "decks" / "deckanvil_a.dck").write_text(DECK_A, encoding="utf-8")
    (tmp_path / "forge-user" / "decks" / "constructed" / "deckanvil_a.dck").write_text(
        DECK_A.replace("1 Never Cast", "1 Never Cast\n1 New Card"), encoding="utf-8")
    reports, _ = analyze_results(results, user_dir=tmp_path / "forge-user")
    assert "New Card" not in [e.name for e in reports[0].deck.main]


def test_non_ascii_names_get_distinct_file_names():
    from deckanvil.analyze import _slug
    from deckanvil.forge import dck_filename

    used: set[str] = set()
    a, b = dck_filename("單藍城鎮", used), dck_filename("紅單快攻", used)
    assert a != b and a.startswith("deckanvil_deck_") and a.isascii()
    assert dck_filename("單藍城鎮", set()) == a  # 每次對打都是同一個檔名
    assert dck_filename("example-mono-red", set()) == "deckanvil_example-mono-red.dck"  # 英數字檔名不變
    assert _slug("單藍城鎮") != _slug("紅單快攻") and _slug("Mono Red") == "mono-red"


def test_second_seat_gets_its_own_perspective(tmp_path):
    """B（坐 Ai(2)）的分析：所有數字都從 B 的角度算，跟 A 的分析互為鏡像。"""
    make_log(tmp_path)
    results = tmp_path / "forge-test"
    rep_a, rep_b = analyze_results(results, user_dir=tmp_path / "forge-user")[0]
    a, b = rep_a.stats, rep_b.stats
    assert rep_b.deck.name == B and rep_b.seats == [2]
    assert b["overall"]["wins"] == a["overall"]["decided"] - a["overall"]["wins"] == 1
    assert rep_b.matchups[0]["opponent"] == A and rep_b.matchups[0]["on_play_rate"] == 0.0
    cards = {c["card"]: c for c in b["cards"]}
    assert set(cards) == {"Island", "Counterspell", "Cycling Land"}  # B 的牌，不是 A 的
    assert cards["Counterspell"]["games_used"] == 1 and cards["Counterspell"]["wr_used"]["wins"] == 1
    assert b["never_used"] == ["Cycling Land"]  # 循環棄掉不算使用
    assert b["tempo"]["play"]["games"] == 0 and b["tempo"]["draw"]["games"] == 2
    assert b["tempo"]["hands"]["7"]["games"] == 2
    # 輸局（第 2 局）是被 A 的 Shock 打死的；贏局的傷害來源是 B 的 Drake Token
    assert b["losses"]["losses"] == 1 and b["losses"]["damage_sources"][0]["source"] == "Shock"
    assert b["losses"]["damage_sources"][0]["owner"] == "對手"
    assert b["damage_dealt"][0]["source"] == "Drake Token" and b["damage_dealt"][0]["amount"] == 20
    assert b["losses"]["counter_spells"] == []  # A 沒有反擊 B
    assert b["opponent_cards"][0]["card"] == "Shock"
    assert b["mana"]["by_turn"][0]["avg_lands"] == 1.0

    out = tmp_path / "analysis"
    write_outputs(results, out, [rep_a, rep_b], analyze_results(results, user_dir=tmp_path / "forge-user")[1], 1)
    kg = (out / "key-games" / "blue-wall-test--fastest-loss.txt").read_text(encoding="utf-8")
    assert kg.startswith(f"# {B} vs {A}")
    assert "[我方] played Island (7)" in kg and "[對手] played Mountain (1)" in kg  # [我方] 是 B
    assert "我方留 7 張、對手留 7 張" in kg


def test_swapped_twice_is_identity(tmp_path):
    g = parse_log(make_log(tmp_path), [tmp_path / "forge-user"]).games[0]
    assert g.swapped().swapped() == g
    s = g.swapped()
    assert s.seat == 2 and s.players == [B, A] and s.winner == 1 and s.on_play == 2 and s.hands == [7, 6]
    assert [e.target for e in s.damage] == ["P2", "P1", "P2"]
    assert s.final_life(2) == 0 and s.final_life(1) == 18


def test_mirror_match_splits_by_seat(tmp_path):
    """鏡像對局（雙方同名）分成兩個座位各一份，同一局不會在同一份裡被算成一勝一敗。"""
    log = make_log(tmp_path)
    text = log.read_text(encoding="utf-8").replace(B, A).replace("deckanvil_b.dck", "deckanvil_a.dck")
    log.write_text(text, encoding="utf-8")
    reports, _ = analyze_results(tmp_path / "forge-test", user_dir=tmp_path / "forge-user")
    assert [r.name for r in reports] == [f"{A}（座位 1）", f"{A}（座位 2）"]
    assert [(r.stats["overall"]["wins"], r.stats["overall"]["decided"]) for r in reports] == [(1, 2), (1, 2)]
    assert [r.matchups[0]["opponent"] for r in reports] == [f"{A}（座位 2）", f"{A}（座位 1）"]
    assert [r.log_name for r in reports] == [A, A]
    assert len({r.slug for r in reports}) == 2
