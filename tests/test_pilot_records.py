"""LLM 駕駛的訓練檔（B1）和 CLI 改走錄製器（B2）。

訓練檔每局存請求原文、記憶、模型原始回應，只靠紀錄能重組當時的 prompt。用假的 Java 端（直接連 bridge 的
TCP）和真的 OpenAI 相容後端（只把 HTTP 換掉），不開 Forge、不連 LLM。
"""

from __future__ import annotations

import copy
import gzip
import json
import queue
import socket
import threading
from pathlib import Path

import pytest

from deckanvil import cli, schemas
from deckanvil.pilot import openai_compat, records, settings
from deckanvil.pilot.runner import duration
from deckanvil.pilot.backends import Backend, ClaudeBackend, Decision, ForgeBackend, OpenAICompatBackend
from deckanvil.pilot.bridge import PilotBridge
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from deckanvil.viewer import recorder
from deckanvil.viewer.runs import list_runs, load_decisions
from featuremark import feature
from test_viewer_server import _replay

# 模型每次的回答：第一題留筆記，第二題回了壞掉的 JSON（交給 Forge AI），第三題正常
REPLIES = [
    ('{"reason": "打臉", "notes": "對手只剩 3 點", "action": "a1", "targets": [["p1"]]}', "先算傷害"),
    ("{壞掉", "想太久了"),
    ("{壞掉", None),  # 格式不對會附原因再問一次，這次還是壞的
    ('{"reason": "先下生物", "notes": "第二則筆記", "action": "a2", "targets": []}', None),
]


@pytest.fixture
def fake_server(monkeypatch):
    """OpenAI 相容伺服器：依序回 REPLIES，記下每次收到的請求。"""
    return fake_server_setup(monkeypatch, REPLIES)


def fake_server_setup(monkeypatch, responses):
    sent: list[dict] = []
    replies = iter(responses)
    monkeypatch.setattr(openai_compat, "list_models", lambda url: {"ok": True, "models": [{"id": "m1"}]})

    def chat(url, body, timeout):
        sent.append(body)
        content, reasoning = next(replies)
        msg = {"role": "assistant", "content": content}
        if reasoning:
            msg["reasoning"] = reasoning
        return {"choices": [{"message": msg, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20}}, False

    monkeypatch.setattr(openai_compat, "chat", chat)
    return sent


def play(bridge: PilotBridge, games: list[list[dict]], *, outcomes=None) -> list[dict]:
    """假的 Java 端：每局送 hello、每個決策送請求並回報 outcome、最後 game_over。回傳收到的答案。"""
    bridge.start()
    answers = []
    with socket.create_connection(("127.0.0.1", bridge.port)) as s:
        f = s.makefile("rw", encoding="utf-8", newline="\n")

        def send(msg):
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")
            f.flush()

        next_id = 1
        for g, reqs in enumerate(games):
            send(dict(SAMPLE_HELLO, game=g, seat=0))
            for req in reqs:
                send(dict(req, id=next_id, seat=0))
                answers.append(json.loads(f.readline()))
                ans = answers[-1]
                status = "delegated" if ans.get("delegate") else "ok"
                if outcomes is not None:
                    status = next(outcomes)
                if status == "paying":
                    pending_id = next_id
                    send({"type": "outcome", "id": next_id, "status": "ok", "await_play": True})
                elif status in ("cost_paid", "cost_failed"):
                    send({"type": "outcome", "id": next_id, "status": "ok"})
                    send({"type": "played", "id": pending_id, "error": "退回費用" if status == "cost_failed" else None})
                elif status in ("played", "failed"):
                    send({"type": "outcome", "id": next_id, "status": "ok", "await_play": True})
                    send({"type": "played", "id": next_id, "error": "退回費用" if status == "failed" else None})
                else:
                    send({"type": "outcome", "id": next_id, "status": status})
                if status != "retry":
                    next_id += 1
            send({"type": "game_over", "game": g, "winner": 0, "draw": False, "turns": 7, "ms": 1000})
        send({"type": "bye"})
    bridge.join(5)
    return answers


def requests() -> list[dict]:
    second = copy.deepcopy(SAMPLE_REQUEST)
    second["recent"] = ["對手施放了 Opt。"]
    second["card_texts"] = {"Opt": {"cost": "{U}", "type": "Instant", "text": "Scry 1. Draw a card."}}
    third = copy.deepcopy(SAMPLE_REQUEST)
    third["attempt"] = 2
    third["error"] = "這個動作現在不能用"
    third["previous"] = {"action": "a9"}
    return [SAMPLE_REQUEST, second, third]


@feature("pilot.records")
def test_training_file_rebuilds_the_exact_prompts(tmp_path: Path, fake_server):
    backend = OpenAICompatBackend("m1", instructions="優先打臉", base_url="http://127.0.0.1:1234/v1",
                                  keep_prompts=True)
    bridge = PilotBridge({0: backend}, tmp_path, accept_timeout=5)
    answers = play(bridge, [requests()])
    assert [a.get("action") for a in answers] == ["a1", None, "a2"] and answers[1]["delegate"]

    path = tmp_path / "games" / "game-000.pilot.jsonl.gz"
    game = records.read_game(path)
    assert game["game"] == 0 and set(game["starts"]) == {0}
    start = game["starts"][0]
    assert start["hello"] == dict(SAMPLE_HELLO, game=0, seat=0)
    assert start["pilot"]["backend"] == "openai" and start["pilot"]["model"] == "m1"
    assert start["pilot"]["instructions"] == "優先打臉" and start["pilot"]["base_url"] == "http://127.0.0.1:1234/v1"

    ds = game["decisions"]
    assert [d["id"] for d in ds] == [1, 2, 3] and [d["attempt"] for d in ds] == [1, 1, 2]
    assert ds[0]["obs"] == dict(SAMPLE_REQUEST, id=1, seat=0)  # 請求原文，一個字都沒少
    assert ds[2]["obs"]["error"] == "這個動作現在不能用" and ds[2]["obs"]["previous"] == {"action": "a9"}
    # 記憶是「決策前」的：第一題還沒有筆記，第二、三題看到第一題留的
    assert [d["memory"]["notes"] for d in ds] == ["", "對手只剩 3 點", "對手只剩 3 點"]
    # 模型的原始回應，包括思考內容；解析失敗的那題也留著
    assert ds[0]["response"] == {"content": REPLIES[0][0], "reasoning": "先算傷害", "finish_reason": "stop"}
    assert ds[1]["response"]["content"] == "{壞掉" and ds[1]["error"] and ds[1]["status"] == "delegated"
    assert ds[1]["first_response"]["content"] == "{壞掉" and "不是 JSON" in ds[1]["reasked"]  # 擋下來又問了一次
    assert ds[0]["answer"] == {"action": "a1", "targets": [["p1"]]} and ds[0]["status"] == "ok"

    # B1 的完成條件：只用紀錄重組的 prompt，跟 --keep-prompts 當時存下的逐字相同
    kept = [json.loads(x) for x in (tmp_path / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [k["id"] for k in kept] == [1, 2, 3]
    for d, k in zip(ds, kept):
        assert records.rebuild_prompt(d, start) == k["prompt"]
    # 系統提示也重組得出來，跟真的送出去的一樣
    assert all(body["messages"][0]["content"] == records.rebuild_system(start) for body in fake_server)
    asked = [body["messages"][1]["content"] for body in fake_server]
    assert len(asked) == 4 and asked[2].startswith(asked[1]) and "上一次的回答格式不對" in asked[2]
    last = [asked[0], *asked[2:]]  # 重問的那題，紀錄存的是最後送出的那一則
    assert last == [k["prompt"] for k in kept]
    # 訓練檔也存了送出的原文（解析失敗那題也有），並記下 prompt 格式版本
    assert start["pilot"]["prompt_version"] == schemas.PROMPT
    assert start["system"] == fake_server[0]["messages"][0]["content"]
    assert [d["prompt"] for d in ds] == last


@feature("pilot.keep_prompts")
def test_prompts_are_stored_only_when_asked(tmp_path: Path, fake_server):
    """沒開就不存（訓練檔大小不變）；駕駛設定的 keep_prompts 只寫訓練檔，decisions.jsonl 維持摘要。"""
    for keep in (False, True):
        out = tmp_path / str(keep)
        backend = OpenAICompatBackend("m1", keep_prompts=keep)
        backend.prompts_in_decisions = False  # settings.make_backend 對駕駛設定這樣設
        play(PilotBridge({0: backend}, out, accept_timeout=5), [[SAMPLE_REQUEST]])
        [d] = records.iter_decisions(out)
        assert ("prompt" in d) is keep and ("system" in d["start"]) is keep
        assert '"prompt"' not in (out / "decisions.jsonl").read_text(encoding="utf-8")
        [game] = records.training_view(out, 0)
        assert game["system"] == (fake_server[-1]["messages"][0]["content"] if keep else None)
        assert game["decisions"][0]["prompt"] == (fake_server[-1]["messages"][1]["content"] if keep else None)


@feature("pilot.hide_opponent")
def test_hidden_opponent_is_what_the_server_gets(tmp_path: Path, fake_server):
    """打開 hide_opponent：伺服器收到的東西沒有對手資訊；訓練檔存的請求仍是原文，只靠紀錄重組出來的跟送出的一樣。"""
    backend = settings.make_backend(settings.normalize(
        {"backend": "openai", "name": "x", "model": "m1", "hide_opponent": True}))
    out = tmp_path / "run"
    play(PilotBridge({0: backend}, out, accept_timeout=5), [requests()])
    opp = SAMPLE_HELLO["players"][1]
    for body in fake_server:
        sent = json.dumps(body, ensure_ascii=False)
        assert opp["name"] not in sent and opp["deck"] not in sent and "內建 AI" not in sent
        assert "對手是 p1，牌組未知。" in sent
    ds = list(records.iter_decisions(out))
    sent = [b["messages"][1]["content"] for b in fake_server]
    assert [records.rebuild_prompt(d) for d in ds] == [sent[0], *sent[2:]]  # 第二題格式不對，問了兩次
    assert records.rebuild_system(ds[0]["start"]) == fake_server[0]["messages"][0]["content"]
    assert ds[0]["start"]["pilot"]["hide_opponent"] is True
    assert ds[0]["obs"] == dict(SAMPLE_REQUEST, id=1, seat=0) and ds[0]["start"]["hello"]["players"][1] == opp


@feature("pilot.hide_opponent")
def test_claude_hides_the_opponent_too():
    backend = ClaudeBackend.__new__(ClaudeBackend)  # 不建 API client
    backend.model, backend.effort, backend.instructions, backend.fallbacks = "m", "medium", "", True
    backend.hide_opponent = True
    backend.start_game(SAMPLE_HELLO)
    text = backend.sent_system() + backend._render(SAMPLE_REQUEST)
    assert "Azorius" not in text and "內建 AI" not in text and "對手（生命 3）" in text
    assert backend.sent_system() == records.rebuild_system({"hello": SAMPLE_HELLO, "pilot": backend.config()})


@feature("pilot.keep_prompts")
def test_claude_system_blocks_are_stored_as_one_text():
    """Claude 的系統提示分兩段送（後一段當快取前綴），存的時候接成一段，跟 rebuild_system 一樣。"""
    backend = ClaudeBackend.__new__(ClaudeBackend)  # 不建 API client
    backend.model, backend.effort, backend.instructions, backend.fallbacks = "m", "medium", "優先打臉", True
    backend.start_game(SAMPLE_HELLO)
    assert len(backend.system) == 2
    assert backend.sent_system() == records.rebuild_system({"hello": SAMPLE_HELLO, "pilot": backend.config()})
    assert ForgeBackend().sent_system() is None


@feature("pilot.records")
def test_one_file_per_game_and_iter_decisions(tmp_path: Path):
    bridge = PilotBridge({0: ForgeBackend(keep_prompts=True)}, tmp_path, accept_timeout=5)
    play(bridge, [[SAMPLE_REQUEST], [SAMPLE_REQUEST, SAMPLE_REQUEST]])
    files = sorted(p.name for p in (tmp_path / "games").iterdir())
    assert files == ["game-000.pilot.jsonl.gz", "game-001.pilot.jsonl.gz"]
    with gzip.open(tmp_path / "games" / files[0], "rt", encoding="utf-8") as f:
        head = json.loads(f.readline())
    assert head == {"type": "header", "schema": "deckanvil-pilot/1", "game": 0}
    ds = list(records.iter_decisions(tmp_path))
    assert [(d["game"], d["id"]) for d in ds] == [(0, 1), (1, 2), (1, 3)]
    assert all(d["start"]["pilot"]["backend"] == "forge" and d["response"] is None for d in ds)
    assert records.rebuild_prompt(ds[0]) == json.loads(
        (tmp_path / "decisions.jsonl").read_text(encoding="utf-8").splitlines()[0])["prompt"]
    # decisions.jsonl 跟以前一樣是給人看的摘要，沒有多出原文
    assert "obs" not in (tmp_path / "decisions.jsonl").read_text(encoding="utf-8")


def test_unfinished_game_writes_no_training_file(tmp_path: Path):
    """打到一半就斷線（沒有 game_over）：不留半局的訓練檔。"""
    bridge = PilotBridge({0: ForgeBackend()}, tmp_path, accept_timeout=5)
    bridge.start()
    with socket.create_connection(("127.0.0.1", bridge.port)) as s:
        f = s.makefile("rw", encoding="utf-8", newline="\n")
        f.write(json.dumps(SAMPLE_HELLO) + "\n")
        f.write(json.dumps(SAMPLE_REQUEST) + "\n")
        f.flush()
        f.readline()
    bridge.join(5)
    assert not (tmp_path / "games").exists() or not list((tmp_path / "games").iterdir())


def test_other_schema_is_refused(tmp_path: Path):
    path = tmp_path / "game-000.pilot.jsonl.gz"
    path.write_bytes(gzip.compress(b'{"type": "header", "schema": "deckanvil-pilot/9", "game": 0}\n'))
    with pytest.raises(ValueError, match="deckanvil-pilot/9"):
        records.read_game(path)


# ------------------------------------------------------------------ CLI 的 deckanvil pilot 走錄製器


class PilotForge:
    """假的錄製器行程（ReplayRecorder --bridge）：像 Java 端一樣連上 bridge，每局 hello、問一個決策、
    回報 outcome、game_over，再寫回放檔、在 stdout 印 REPLAY 進度行。"""

    started: list[list[str]] = []
    meta_at_start: dict | None = None  # 開 Forge 時 run.json 的內容

    def __init__(self, cmd, **kwargs):
        PilotForge.started.append(cmd)
        run_json = Path(cmd[cmd.index("--out") + 1]).parent / "run.json"
        PilotForge.meta_at_start = json.loads(run_json.read_text(encoding="utf-8")) if run_json.exists() else None
        self.cmd = cmd
        self.lines: queue.Queue = queue.Queue()
        self.returncode = None
        self.stdout = self._read()
        self._thread = threading.Thread(target=self._play, daemon=True)
        self._thread.start()

    def _read(self):
        while (line := self.lines.get()) is not None:
            yield line

    def _play(self):
        cmd = self.cmd
        out, games = Path(cmd[cmd.index("--out") + 1]), int(cmd[cmd.index("--games") + 1])
        host, port = cmd[cmd.index("--bridge") + 1].rsplit(":", 1)
        seats = [int(cmd[i + 1]) for i, x in enumerate(cmd) if x == "--agent"]
        try:
            with socket.create_connection((host, int(port))) as s:
                f = s.makefile("rw", encoding="utf-8", newline="\n")

                def send(msg):
                    f.write(json.dumps(msg, ensure_ascii=False) + "\n")
                    f.flush()

                n = 1
                for g in range(games):
                    for seat in seats:
                        send(dict(SAMPLE_HELLO, game=g, seat=seat))
                    for seat in seats:
                        send(dict(SAMPLE_REQUEST, id=n, seat=seat, log_index=0))
                        ans = json.loads(f.readline())
                        send({"type": "outcome", "id": n, "status": "delegated" if ans.get("delegate") else "ok"})
                        n += 1
                    send({"type": "game_over", "game": g, "winner": 0, "draw": False, "turns": 7, "ms": 1000})
                    data = _replay(seat_winner=0)
                    data["game"] = g
                    name = f"game-{g:03d}.json.gz"
                    with gzip.open(out / name, "wt", encoding="utf-8") as z:
                        json.dump(data, z)
                    self.lines.put(f"REPLAY\t{g}\t{name}\t0\t7\t1000\t1\n")
                send({"type": "bye"})
        finally:
            self.returncode = 0
            self.lines.put(None)

    def poll(self):
        return self.returncode

    def wait(self):
        self._thread.join(10)
        return 0

    def kill(self):
        pass


@pytest.fixture
def pilot_proj(tmp_path: Path, monkeypatch) -> Path:
    """可以在裡面執行 deckanvil pilot 的假專案（目前的資料夾），Forge 用 PilotForge 代替。"""
    monkeypatch.chdir(tmp_path)
    forge = tmp_path / "forge"
    forge.mkdir()
    (forge / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    (forge / "forge.profile.properties").write_text("", encoding="utf-8")
    (tmp_path / "decks").mkdir()
    for name in ("red", "blue"):
        (tmp_path / "decks" / f"{name}.txt").write_text(f"About\nName {name.title()}\n\nDeck\n60 Mountain\n",
                                                         encoding="utf-8")
    monkeypatch.setattr(recorder, "build_recorder", lambda env, root: tmp_path / "classes")
    monkeypatch.setattr(recorder, "forge_card_index", lambda env, cache: {})
    monkeypatch.setattr(recorder, "_install_deck",
                        lambda p, env, fmt, db, used, index: (p.stem.title(), f"{p.stem}.dck"))
    monkeypatch.setattr(recorder, "prepare_card_loading", lambda env, files: True)
    monkeypatch.setattr(recorder.subprocess, "Popen", PilotForge)
    PilotForge.started = []
    return tmp_path


@feature("pilot.records")
def test_cli_pilot_records_replays_and_training_files(pilot_proj: Path, capsys):
    """deckanvil pilot 跟網頁對打一樣經過錄製器：每局有回放、訓練檔，結果出現在網頁的結果列表。"""
    tmp_path = pilot_proj
    assert cli.main(["pilot", "decks/red.txt", "decks/blue.txt", "--pilot", "forge", "-n", "2", "--keep-prompts",
                     "--timeout", "900"]) == 0
    out = capsys.readouterr().out
    # forge 後端每個決策都交給 Forge AI：不算 LLM 決策，算退回
    assert "第 2 局結束：Red（forge）獲勝" in out and "LLM 駕駛 2／2 勝，決策 0 次，退回 Forge AI 2 次" in out

    # 第一局打完前，結果列表就看得到雙方牌組和駕駛
    start = PilotForge.meta_at_start
    assert start and start["deck"] == "Red" and start["pilots"]["0"] == "forge" and start["games"] == []
    cmd = PilotForge.started[0]
    assert "--agent" in cmd and cmd[cmd.index("--timeout") + 1] == "900"
    assert "--seed" in cmd  # 錄製器逐局設種子；沒指定時隨機挑一個並記在 run.json
    [run_dir] = list((tmp_path / "results").iterdir())
    assert run_dir.name.startswith("pilot-")
    files = sorted(p.name for p in (run_dir / "games").iterdir())
    assert files == ["game-000.json.gz", "game-000.pilot.jsonl.gz", "game-001.json.gz", "game-001.pilot.jsonl.gz"]
    assert not list(run_dir.glob("game-*.log")) and not (run_dir / "forge-stdout.log").exists()  # 舊的 CLI 格式

    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["schema"] == "deckanvil-run/1"
    assert json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))["schema"] == "deckanvil-summary/1"
    # A3：哪一版 DeckAnvil、哪一版 Forge、駕駛的設定（停點、後端）都記在整批的 run.json
    assert meta["environment"]["deckanvil"]["version"] and meta["environment"]["forge"]["version"] == "2.0.16"
    assert meta["pilot_config"]["0"]["backend"] == "forge" and "own:MAIN1" in meta["pilot_config"]["0"]["stops"]
    assert meta["pilot_config"]["0"]["prompt_version"] == schemas.PROMPT
    assert meta["decisions"] == "decisions.jsonl" and meta["finished"] is True
    assert meta["pilots"] == {"0": "forge", "1": "Forge AI"} and isinstance(meta["seed"], int)
    assert meta["pilot_stats"]["0"]["delegated"] == 2 and [g["index"] for g in meta["games"]] == [0, 1]
    # 決策摘要照網頁對打的格式，log_index 指到回放的步驟
    assert [d["log_index"] for d in load_decisions(run_dir, 1)] == [0]

    ds = list(records.iter_decisions(run_dir))
    assert [(d["game"], d["id"]) for d in ds] == [(0, 1), (1, 2)]
    kept = [json.loads(x) for x in (run_dir / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(k["schema"] == "deckanvil-decisions/1" for k in kept)
    assert [records.rebuild_prompt(d) for d in ds] == [k["prompt"] for k in kept] == [d["prompt"] for d in ds]

    runs = {r["id"]: r for r in list_runs(tmp_path / "results")}
    assert run_dir.name in runs


@feature("cli.pilot_output")
def test_cli_pilot_out_folder(pilot_proj: Path, monkeypatch, capsys):
    """--out 指定結果資料夾；裡面已經有東西時拒絕，不然兩次的決策紀錄和回放會混在一起。"""
    args = ["pilot", "decks/red.txt", "decks/blue.txt", "--pilot", "forge", "--out", "results/my-run"]
    (pilot_proj / "results" / "my-run").mkdir(parents=True)  # 空的可以用
    assert cli.main(args) == 0
    assert "my-run" in capsys.readouterr().out
    run_dir = pilot_proj / "results" / "my-run"
    assert [p.name for p in (pilot_proj / "results").iterdir()] == ["my-run"]
    assert (run_dir / "games" / "game-000.pilot.jsonl.gz").is_file()
    assert [r["id"] for r in list_runs(pilot_proj / "results")] == ["my-run"]

    before = {p: p.read_bytes() for p in run_dir.rglob("*") if p.is_file()}
    PilotForge.started = []
    monkeypatch.setattr("deckanvil.pilot.backends.make_backend", lambda *a, **kw: pytest.fail("不該先載入模型"))
    assert cli.main(args) == 1
    assert "已經有別的東西" in capsys.readouterr().err and PilotForge.started == []
    assert cli.main([*args[:-1], "decks/red.txt"]) == 1  # 是檔案，不是資料夾
    assert "已經有別的東西" in capsys.readouterr().err
    assert before == {p: p.read_bytes() for p in run_dir.rglob("*") if p.is_file()}


@feature("cli.pilot_output")
def test_cli_pilot_prints_seconds_for_short_games(pilot_proj: Path, capsys):
    assert cli.main(["pilot", "decks/red.txt", "decks/blue.txt", "--pilot", "forge"]) == 0
    out = capsys.readouterr().out
    assert "第 1 局結束：Red（forge）獲勝，7 回合，1.0 秒，" in out and "分鐘" not in out
    assert duration(59_900) == "59.9 秒" and duration(60_000) == "1.0 分鐘" and duration(930_000) == "15.5 分鐘"


# ------------------------------------------------------------------ B3：資訊邊界


@feature("pilot.boundary")
def test_training_view_has_only_what_the_seat_saw(tmp_path: Path):
    """training_view 只給那個座位的開局、決策和公開的結果；回放（雙方手牌）不會混進來。"""
    bridge = PilotBridge({0: ForgeBackend()}, tmp_path, accept_timeout=5)
    play(bridge, [[SAMPLE_REQUEST, SAMPLE_REQUEST]])
    (tmp_path / "run.json").write_text(json.dumps({"games": [{"index": 0, "winner": 1, "turns": 7}]}), encoding="utf-8")
    [game] = records.training_view(tmp_path, 0)
    assert game["result"] == {"outcome": "loss", "turns": 7}
    assert game["hello"]["deck"] == SAMPLE_HELLO["deck"] and game["pilot"]["backend"] == "forge"
    assert [d["id"] for d in game["decisions"]] == [1, 2]
    assert set(game["decisions"][0]) == set(records.VIEW_FIELDS)
    assert game["decisions"][0]["obs"]["state"]["opponent"] == SAMPLE_REQUEST["state"]["opponent"]
    assert list(records.training_view(tmp_path, 1)) == []  # 座位 1 是 Forge AI，沒有訓練資料


@feature("pilot.own_decisions")
@pytest.mark.parametrize("status, details, reason", [
    ("ok", False, None),
    ("retry", False, records.NOT_PLAYED), ("fallback", False, records.NOT_PLAYED), ("delegated", False, records.NOT_PLAYED),
    ("ok", True, records.FORGE_DETAILS), ("retry", True, records.NOT_PLAYED),
])
def test_skip_reason(status, details, reason):
    """選項裡有「Forge 決定細節」的動作就整題不用，跟模型有沒有選它無關（這裡選的是讓過）。"""
    obs = copy.deepcopy(SAMPLE_REQUEST)
    if details:
        obs["actions"][0]["forge_decides_details"] = True
    assert records.skip_reason({"status": status, "obs": obs, "answer": {"action": "pass"}}) == reason
    assert records.skip_reason({"status": "ok", "obs": {"kind": "mulligan", "hand": []}, "answer": {"keep": True}}) is None


class _Passing(Backend):
    """每題都讓過，第二題交給 Forge AI。"""
    name = "passing"

    def __init__(self):
        self.asked = 0

    def decide(self, req):
        self.asked += 1
        return Decision({"delegate": True} if self.asked == 2 else {"action": "pass"})


@feature("pilot.own_decisions")
def test_training_view_can_keep_only_the_models_own_decisions(tmp_path: Path):
    details = copy.deepcopy(SAMPLE_REQUEST)
    details["actions"][0]["forge_decides_details"] = True
    play(PilotBridge({0: _Passing()}, tmp_path, accept_timeout=5),
         [[SAMPLE_REQUEST, SAMPLE_REQUEST, details, SAMPLE_REQUEST], [details]])
    [g0, g1] = records.training_view(tmp_path, 0, own_decisions=True)
    everything = list(records.training_view(tmp_path, 0))
    assert [len(g["decisions"]) for g in everything] == [4, 1] and all("skipped" not in g for g in everything)
    kept = [d for d in everything[0]["decisions"] if d["id"] in (1, 4)]
    assert g0["decisions"] == kept and g0["skipped"] == {records.NOT_PLAYED: 1, records.FORGE_DETAILS: 1}
    assert g1["decisions"] == [] and g1["skipped"] == {records.FORGE_DETAILS: 1}  # 整局都去掉也看得到


def _replay_state(opp_hand: list[dict]) -> dict:
    """全知盤面：對手（座位 1）手上有 opp_hand，戰場上有一張 Island。"""
    return {"players": [{"seat": 0, "zones": {"hand": [{"id": 31, "name": "Lightning Strike"}]}},
                        {"seat": 1, "zones": {"hand": opp_hand, "battlefield": [{"id": 42, "name": "Island"}],
                                              "graveyard": [{"id": 50, "name": "Memory Deluge"}]}}],
            "stack": []}


COUNTER = {"id": 77, "name": "Counterspell"}


@feature("pilot.boundary")
@pytest.mark.parametrize("change, leaked", [
    (lambda o: None, []),  # 原本的請求：對手手牌只有張數
    (lambda o: o["state"]["battlefield"]["opponent"].append({"id": 77, "name": "Counterspell"}),
     [(77, "state.battlefield.opponent[4].id")]),
    (lambda o: o["actions"][0]["targets"][0]["candidates"].append({"ref": 77, "text": "Counterspell（對手的，Hand）"}),
     [(77, "actions[0].targets[0].candidates[2].ref"), (None, "actions[].targets[].candidates[].text")]),
    (lambda o: o["actions"][0].update({"modes": {"min": 1, "max": 1, "options": [{"mode": 0, "text": "", "targets": [
        {"slot": 0, "min": 1, "max": 1, "candidates": [{"ref": 77, "text": "Counterspell（對手的，Hand）"}]}]}]}}),
     [(77, "actions[0].modes.options[0].targets[0].candidates[0].ref"), (None, "actions[].targets[].candidates[].text")]),
    (lambda o: o["card_texts"].update({"Counterspell": {"text": "Counter target spell."}}),
     [(None, "card_texts.Counterspell")]),
    # 對手公開過的手牌（revealed_hand）可以出現
    (lambda o: (o["state"]["opponent"].setdefault("revealed_hand", []).append(dict(COUNTER)),
                o["card_texts"].update({"Counterspell": {"text": "Counter target spell."}})), []),
    # 同名的牌已經在公開區域，或在最近的公開 log 裡，提到名稱不算洩漏
    (lambda o: o["card_texts"].update({"Memory Deluge": {"text": "..."}}), []),
    # 重問時附上的上一次回答：id 是決策編號（訊息本身的欄位），剛好等於對手手牌的 id 也不是洩漏
    (lambda o: o.update({"attempt": 2, "error": "不合法", "previous": {"action": "a1", "targets": [], "type": "answer",
                                                                     "id": 77}}), []),
], ids=["clean", "id-on-battlefield", "target-candidate", "mode-target", "card-text", "revealed", "public-name", "retry-answer-id"])
def test_decision_leaks(change, leaked):
    obs = copy.deepcopy(SAMPLE_REQUEST)
    change(obs)
    hand = [dict(COUNTER), {"id": 78, "name": "Memory Deluge"}]
    found = records.decision_leaks(obs, _replay_state(hand), 0, {"Lightning Strike", "Monastery Swiftspear", "Mountain"})
    assert len(found) == len(leaked) and {(x["card_id"], x["where"]) for x in found} == set(leaked)
    assert all(x["card"] in ("Counterspell", "Memory Deluge") for x in found)


@feature("pilot.boundary")
def test_find_leaks_reads_replay_at_decision_time(tmp_path: Path):
    """find_leaks 用決策當下（log_index 之前最後一筆紀錄）的回放盤面；之後才抽到的牌不算。"""
    bridge = PilotBridge({0: ForgeBackend()}, tmp_path, accept_timeout=5)
    leak = copy.deepcopy(SAMPLE_REQUEST)
    leak["log_index"] = 2
    leak["state"]["battlefield"]["opponent"].append({"id": 77, "name": "Counterspell"})
    play(bridge, [[dict(SAMPLE_REQUEST, log_index=1), leak]])
    steps = [{"i": 0, "kind": "TURN", "text": "", "state": _replay_state([])},
             {"i": 1, "kind": "LAND", "text": "", "state": _replay_state([dict(COUNTER)])}]
    with gzip.open(tmp_path / "games" / "game-000.json.gz", "wt", encoding="utf-8") as f:
        json.dump({"schema": "deckanvil-replay/1", "steps": steps}, f)
    # 第一個決策（log_index 1）時對手手上還沒有 Counterspell；第二個（log_index 2）時有，而且被看到了
    assert [(x["id"], x["card"], x["where"]) for x in records.find_leaks(tmp_path)] == [
        (2, "Counterspell", "state.battlefield.opponent[4].id")]


@feature("pilot.records")
def test_notes_follow_execution_not_proposed_action(tmp_path, monkeypatch):
    statuses = ["played", "retry", "fallback", "delegated", "failed", "ok", "played"]
    replies = [(json.dumps({"action": "pass" if status == "ok" else "a2", "notes": str(i)}), None)
               for i, status in enumerate(statuses)]
    sent = fake_server_setup(monkeypatch, replies)
    backend = OpenAICompatBackend("m1", base_url="http://127.0.0.1:1234/v1", keep_prompts=True)
    bridge = PilotBridge({0: backend}, tmp_path, accept_timeout=5)
    reqs = [dict(SAMPLE_REQUEST, attempt=2 if i == 2 else 1) for i in range(len(statuses))]
    play(bridge, [reqs], outcomes=iter(statuses))
    assert not bridge.error
    ds = records.read_game(tmp_path / "games/game-000.pilot.jsonl.gz")["decisions"]
    assert [d["memory"]["notes"] for d in ds] == ["", "0", "0", "0", "0", "0", "5"]
    assert ds[1]["id"] == ds[2]["id"]
    assert ds[4]["engine_error"] == "退回費用"
    assert backend.notes == "6"
    assert len(sent) == len(statuses)


@pytest.mark.parametrize("outcome,expected", [("cost_paid", "已犧牲衍生物"), ("cost_failed", "原計畫")])
def test_payment_choice_uses_provisional_notes(tmp_path, monkeypatch, outcome, expected):
    replies = [{"action": "pass", "notes": "原計畫"}, {"action": "a2", "notes": "留著組合技生物"},
               {"cards": [42], "notes": "已犧牲衍生物"}, {"action": "pass"}]
    fake_server_setup(monkeypatch, [(json.dumps(r), None) for r in replies])
    backend = OpenAICompatBackend("m1", base_url="http://127.0.0.1:1234/v1", keep_prompts=True)
    bridge = PilotBridge({0: backend}, tmp_path)
    cost = dict(SAMPLE_REQUEST, kind="sacrifice", min=1, max=1, candidates=[{"id": 42, "name": "Goblin"}])
    play(bridge, [[SAMPLE_REQUEST, SAMPLE_REQUEST, cost, SAMPLE_REQUEST]],
         outcomes=iter(["ok", "paying", outcome, "ok"]))
    ds = records.read_game(tmp_path / "games/game-000.pilot.jsonl.gz")["decisions"]
    assert [d["memory"]["notes"] for d in ds] == ["", "原計畫", "留著組合技生物", expected]
    assert backend.notes == expected


@feature("pilot.records")
def test_trigger_payment_retry_discards_rejected_notes(tmp_path, monkeypatch):
    replies = [{"action": "pass", "notes": "保留山脈"},
               {"x": 1, "pay": ["1:R", "2:R"], "notes": "多付了"},
               {"x": 1, "pay": ["1:R"], "notes": "已付一點"}, {"action": "pass"}]
    fake_server_setup(monkeypatch, [(json.dumps(r), None) for r in replies])
    backend = OpenAICompatBackend("m1", base_url="http://127.0.0.1:1234/v1", keep_prompts=True)
    bridge = PilotBridge({0: backend}, tmp_path)
    cost = dict(SAMPLE_REQUEST, kind="trigger_choices", pay_cost="{R}", x=[0, 1])
    play(bridge, [[SAMPLE_REQUEST, cost, dict(cost, attempt=2), SAMPLE_REQUEST]],
         outcomes=iter(["ok", "retry", "ok", "ok"]))
    ds = records.read_game(tmp_path / "games/game-000.pilot.jsonl.gz")["decisions"]
    assert [d["memory"]["notes"] for d in ds] == ["", "保留山脈", "保留山脈", "已付一點"]
    assert backend.notes == "已付一點"
