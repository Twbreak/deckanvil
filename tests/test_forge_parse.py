import pytest

from deckanvil.cli import _default_opponents
from deckanvil.forge import parse_output

SAMPLE = """
Game 1 ended in 5123 ms. Ai(1)-Mono Red has won!

Game 2 ended in 8000 ms. Ai(2)-UW Control has won!

Game 3 ended in a Draw! Took 3000 ms.
"""


def test_parse_by_ai_index():
    t = parse_output(SAMPLE, "Mono Red", "UW Control")
    assert (t.wins, t.losses, t.draws) == (1, 1, 1)
    assert t.ms == 13123


def test_parse_falls_back_to_deck_name():
    t = parse_output("Game 1 ended in 10 ms. UW Control has won!", "Mono Red", "UW Control")
    assert (t.wins, t.losses) == (0, 1)


def test_card_script_and_deck_check():
    from deckanvil.forge import _parse_card_script, check_deck

    name, flags = _parse_card_script("Name:Some Combo Piece\nManaCost:2 U\nAI:RemoveDeck:All\nAI:RemoveDeck:Random\n")
    assert name == "Some Combo Piece" and flags == ["All", "Random"]
    index = {"some combo piece": ["All"], "fire": [], "island": []}
    missing, weak = check_deck(["Island", "Fire // Ice", "Some Combo Piece", "Brand New Card"], index)
    assert missing == ["Brand New Card"]
    assert weak == ["Some Combo Piece"]


def test_deck_size_problem_and_install_rejects_empty(tmp_path):
    import pytest

    from deckanvil.deck import parse_deck_text
    from deckanvil.forge import ForgeEnv, _install_deck, deck_size_problem

    assert "沒有任何主牌" in deck_size_problem(parse_deck_text(""))
    assert "沒有任何主牌" in deck_size_problem(parse_deck_text("About\nName X\n\nSideboard\n2 Island\n"))
    assert deck_size_problem(parse_deck_text("Deck\n30 Island\n")) == "主牌只有 30 張（至少要 40 張）"
    assert deck_size_problem(parse_deck_text("Deck\n40 Island\n")) is None
    assert deck_size_problem(parse_deck_text("Commander\n1 Atraxa\nDeck\n99 Island\n")) is None

    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")
    env = ForgeEnv(tmp_path / "forge", tmp_path / "user")
    with pytest.raises(ValueError, match="empty.txt：沒有任何主牌"):
        _install_deck(empty, env, "Constructed", db=None, used=set(), index={})


def _fake_gauntlet(tmp_path, monkeypatch, chunk_result):
    """run_gauntlet 但不開 Forge：安裝牌組和 run_chunk 都換成假的。"""
    from deckanvil import forge

    env = forge.ForgeEnv(tmp_path / "forge", tmp_path / "user")
    decks = []
    for name in ("mine", "opp"):
        p = tmp_path / f"{name}.txt"
        p.write_text("Deck\n40 Island\n", encoding="utf-8")
        decks.append(p)

    def install(path, env, fmt, db, used, index):
        filename = f"deckanvil_{path.stem}.dck"
        env.deck_dir(fmt).mkdir(parents=True, exist_ok=True)
        (env.deck_dir(fmt) / filename).write_text("[metadata]\n", encoding="utf-8")
        return path.stem, filename

    calls = []

    def run_chunk(env, file_a, file_b, names, games, fmt, quiet, log_path, timeout):
        calls.append(log_path.name)
        return chunk_result(len(calls), games)

    monkeypatch.setattr(forge, "forge_card_index", lambda env: {})
    monkeypatch.setattr(forge, "_install_deck", install)
    monkeypatch.setattr(forge, "run_chunk", run_chunk)
    results = forge.run_gauntlet(env, [decks[0]], [decks[1]], games=10, chunk=2, parallel=1,
                                 fmt="Constructed", quiet=True, timeout=10, out_dir=tmp_path / "out", db=None)
    return results, calls


def test_failed_chunk_counts_as_missing_and_others_still_count(tmp_path, monkeypatch):
    from deckanvil.forge import Tally

    def result(n, games):
        if n == 2:
            raise OSError("java 不見了")
        return Tally(wins=games)

    (mu,), calls = _fake_gauntlet(tmp_path, monkeypatch, result)
    assert len(calls) == 5
    assert (mu.tally.wins, mu.tally.missing) == (8, 2)


def test_ctrl_c_stops_queued_chunks_and_keeps_finished_games(tmp_path, monkeypatch):
    from deckanvil.forge import Tally

    def result(n, games):
        t = Tally(wins=1, losses=1)
        t.interrupted = n == 3  # 第 3 批的 Forge 被 Ctrl+C 結束（exit code 130）
        return t

    (mu,), calls = _fake_gauntlet(tmp_path, monkeypatch, result)
    assert len(calls) == 3  # 第 4、5 批沒有再開 Forge
    t = mu.tally
    assert (t.wins, t.losses, t.missing) == (3, 3, 4)  # 被中斷那批已完成的局也保留


def test_forge_sim_default_opponents_are_other_decks(tmp_path, monkeypatch):
    # 沒給 --vs：對手是 decks/ 裡其他所有牌組，不含要測的那幾副
    monkeypatch.chdir(tmp_path)
    (tmp_path / "decks").mkdir()
    for name in ("a.txt", "b.txt", "c.dck", "notes.md"):
        (tmp_path / "decks" / name).write_text("Deck\n60 Mountain\n", encoding="utf-8")
    from pathlib import Path
    assert [p.name for p in _default_opponents([Path("decks/a.txt")])] == ["b.txt", "c.dck"]
    with pytest.raises(ValueError, match="--vs"):
        _default_opponents([Path("decks/a.txt"), Path("decks/b.txt"), Path("decks/c.dck")])



def test_default_opponents_skip_broken_decks_but_mine_must_be_valid(tmp_path, monkeypatch):
    # 沒給 --vs 時對手是 decks/ 裡全部牌組：其中一副有問題就略過那副，不讓整批停下
    from deckanvil import forge

    env = forge.ForgeEnv(tmp_path / "forge", tmp_path / "user")
    paths = {}
    for name in ("mine", "good", "short"):
        paths[name] = tmp_path / f"{name}.txt"
        paths[name].write_text("Deck\n40 Island\n", encoding="utf-8")

    def install(path, env, fmt, db, used, index):
        if path.stem == "short":
            raise ValueError(f"{path.name}：主牌只有 30 張（至少要 40 張）")
        return path.stem, f"deckanvil_{path.stem}.dck"

    monkeypatch.setattr(forge, "forge_card_index", lambda env: {})
    monkeypatch.setattr(forge, "_install_deck", install)
    monkeypatch.setattr(forge.shutil, "copyfile", lambda *a: None)
    monkeypatch.setattr(forge, "run_chunk", lambda *a: forge.Tally(wins=a[4]))
    kw = dict(games=2, chunk=2, parallel=1, fmt="Constructed", quiet=True, timeout=10, db=None)

    results = forge.run_gauntlet(env, [paths["mine"]], [paths["good"], paths["short"]],
                                 out_dir=tmp_path / "out1", skip_bad_opponents=True, **kw)
    assert [(m.deck, m.opponent) for m in results] == [("mine", "good")]
    with pytest.raises(ValueError, match="short.txt"):  # 明確用 --vs 指定的對手有問題：照樣報錯
        forge.run_gauntlet(env, [paths["mine"]], [paths["good"], paths["short"]], out_dir=tmp_path / "out2", **kw)
    with pytest.raises(ValueError, match="short.txt"):  # 我方牌組有問題一定報錯
        forge.run_gauntlet(env, [paths["short"]], [paths["good"]], out_dir=tmp_path / "out3",
                           skip_bad_opponents=True, **kw)
    with pytest.raises(ValueError, match="沒有可以用的對手"):
        forge.run_gauntlet(env, [paths["mine"]], [paths["short"]], out_dir=tmp_path / "out4",
                           skip_bad_opponents=True, **kw)
