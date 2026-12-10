from deckanvil.viewer.textlog import replay_from_text, split_games

A = "Ai(1)-Mono Red (test)"
B = "Ai(2)-UW Control (test)"

LOG = f"""$ java ... sim -d a.dck b.dck -n 2
Simulation mode
{A} vs {B} - two games of Constructed
Mulligan: {A} has kept a hand of 7 cards
Mulligan: {B} has kept a hand of 7 cards
Turn: Turn 1 ({A})
Phase: {A}'s Untap step
Phase: {A}'s Main phase, precombat
Land: {A} played Mountain (5)
Mana: Mountain (5) - {{T}}: Add {{R}}.
Add To Stack: {A} cast Soul-Scar Mage
Resolve Stack: Soul-Scar Mage - Creature 1 / 2
Turn: Turn 2 ({B})
Phase: {B}'s Untap step
Land: {B} played Plains (77)
Castle Vantress Did not have activator set in SpellAbility_Condition.checkConditions()
Turn: Turn 3 ({A})
Phase: {A}'s Untap step
Phase: {A}'s Declare Attackers Step
Combat: {A} assigned Soul-Scar Mage (48) to attack {B}.
Phase: {A}'s Declare Blockers Step
Combat: {B} assigned Human Token (199) to block Soul-Scar Mage (48).
Damage: Soul-Scar Mage (48) deals 1 damage to Human Token (199).
Zone Change: Human Token (199) was put into Graveyard from Battlefield.
Phase: {A}'s End of Combat Step
Add To Stack: {A} cast Lightning Strike targeting [{B}]
Add To Stack: {B} cast Absorb targeting [Lightning Strike]
Resolve Stack: Absorb (69) - Counter target spell. You gain 3 life.
Zone Change: Send countered spell to Graveyard
Life: Life: {B} 20 > 23
Turn: Turn 4 ({B})
Add To Stack: {B} cast Supreme Verdict
Resolve Stack: Supreme Verdict (81) - Destroy all creatures.
Game Outcome: Turn 4
Match Result: {A}: 0 {B}: 1

Game Result: Game 1 ended in 4878 ms. {B} has won!

Mulligan: {A} has kept a hand of 7 cards
Game Result: Game 2 ended in a Draw! Took 120000 ms.
"""


def _bf(state, seat):
    return state["players"][seat]["zones"]["battlefield"]


def test_split_games_players_and_results():
    games = split_games(LOG)
    assert len(games) == 2
    assert games[0].players == [A, B]
    assert games[0].winner == 1 and games[0].ms == 4878
    assert games[1].winner is None and games[1].ms == 120000
    # Forge 夾在 stdout 裡的除錯訊息不算 log 行
    assert not any("activator" in text for _, text in games[0].lines)


def test_replay_reconstructs_board():
    replay = replay_from_text(split_games(LOG)[0])
    assert replay["schema"] == "deckanvil-replay/1"
    assert replay["approximate"] is True
    assert [p["deck"] for p in replay["players"]] == ["Mono Red (test)", "UW Control (test)"]
    steps = {s["text"]: s["state"] for s in replay["steps"]}

    after_mana = steps["Mountain (5) - {T}: Add {R}."]
    assert _bf(after_mana, 0) == [{"id": 5, "name": "Mountain", "tapped": True}]
    assert after_mana["players"][0]["zones"]["hand"] is None  # 文字 log 看不到手牌

    resolved = steps["Soul-Scar Mage - Creature 1 / 2"]
    mage = _bf(resolved, 0)[1]
    assert mage["name"] == "Soul-Scar Mage" and (mage["power"], mage["toughness"]) == (1, 2)

    # 第 3 回合重置步驟：地重置；攻擊時暫時 id 換成真正的 48
    attack = steps[f"{A} assigned Soul-Scar Mage (48) to attack {B}."]
    assert attack["turn"] == 3 and attack["active"] == 0
    assert {c["id"]: c.get("tapped", False) for c in _bf(attack, 0)} == {5: False, 48: True}
    assert attack["combat"] == [{"attacker": 48, "defender": "p1", "blockers": []}]

    block = steps[f"{B} assigned Human Token (199) to block Soul-Scar Mage (48)."]
    assert block["combat"][0]["blockers"] == [199]
    assert any(c["id"] == 199 and c["token"] for c in _bf(block, 1))

    died = steps["Human Token (199) was put into Graveyard from Battlefield."]
    assert all(c["id"] != 199 for c in _bf(died, 1))  # 衍生物離場就消失
    assert died["players"][1]["zones"]["graveyard"] == []


def test_counter_and_wrath():
    replay = replay_from_text(split_games(LOG)[0])
    steps = {s["text"]: s["state"] for s in replay["steps"]}
    countered = steps["Send countered spell to Graveyard"]
    assert countered["stack"] == []
    gy0 = [c["name"] for c in countered["players"][0]["zones"]["graveyard"]]
    gy1 = [c["name"] for c in countered["players"][1]["zones"]["graveyard"]]
    assert gy0 == ["Lightning Strike"] and gy1 == ["Absorb"]
    assert steps[f"Life: {B} 20 > 23"]["players"][1]["life"] == 23

    wrath = steps["Supreme Verdict (81) - Destroy all creatures."]
    assert [c["name"] for c in _bf(wrath, 0)] == ["Mountain"]
    assert "Soul-Scar Mage" in [c["name"] for c in wrath["players"][0]["zones"]["graveyard"]]
    assert replay["result"] == {"winner": 1, "turns": 4, "ms": 4878, "timedOut": False, "error": None}


def test_phase_names_map_to_enum():
    replay = replay_from_text(split_games(LOG)[0])
    phases = {s["state"]["phase"] for s in replay["steps"] if s["kind"] == "PHASE"}
    assert phases == {"UNTAP", "MAIN1", "COMBAT_DECLARE_ATTACKERS", "COMBAT_DECLARE_BLOCKERS", "COMBAT_END"}


def test_player_names_with_dash_come_from_mulligan_lines():
    # 標題行用「 - 」分隔，牌組名稱裡也有「 - 」時，標題行切不出完整名稱
    a, b = "Ai(1)-Mono Red - Pioneer", "Ai(2)-Azorius - Control"
    log = LOG.replace(A, a).replace(B, b)
    games = split_games(log)
    assert games[0].players == [a, b] and games[1].players == [a, b]
    assert games[0].winner == 1
    replay = replay_from_text(games[0])
    assert [p["deck"] for p in replay["players"]] == ["Mono Red - Pioneer", "Azorius - Control"]
    steps = {s["text"]: s["state"] for s in replay["steps"]}
    # 對手打出的地要在對手的戰場上（以前名稱被切短，整行都對不上）
    assert any(c["name"] == "Plains" for c in _bf(steps[f"{b} played Plains (77)"], 1))
