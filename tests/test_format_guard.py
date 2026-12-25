"""答案不符合格式就擋下來、附原因再問一次；打牌指示的長度跟著模型的 context 走；引擎補的付款要記下來。

不開 Forge、不連模型：後端的回答是寫好的，Java 端用 test_pilot_records.play 假裝。
"""

from __future__ import annotations

import json

import pytest

from deckanvil.pilot import records, settings
from deckanvil.pilot.backends import MIN_INSTRUCTION_TOKENS, Backend, Decision, OllamaBackend, parse_answer
from deckanvil.pilot.bridge import PilotBridge, stats_from_decisions
from deckanvil.pilot.prompt import estimate_tokens, fit_text, format_retry
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from featuremark import feature
from test_pilot_records import play

GOOD = '{"reason": "打臉", "notes": "", "action": "a1", "targets": [["p1"]], "modes": [], "x": 0, "pay": []}'


def ollama(replies: list, num_ctx: int = 16384, instructions: str = "", think=None) -> tuple[OllamaBackend, list[dict]]:
    be = OllamaBackend.__new__(OllamaBackend)  # 不連 Ollama
    be.model, be.effort, be.instructions, be.host = "m", "medium", instructions, "http://x"
    be.num_ctx, be.timeout, be.keep_prompts, be.think, be.system, be.unload = num_ctx, 10, True, think, "", False
    sent, left = [], list(replies)

    def post(path, body, timeout=None):
        sent.append(body)
        r = left.pop(0)
        if isinstance(r, Exception):
            raise r
        text, done = r if isinstance(r, tuple) else (r, "stop")
        return {"message": {"content": text}, "done_reason": done, "prompt_eval_count": 100, "eval_count": 10}
    be._post = post
    return be, sent


@feature("pilot.format_guard")
@pytest.mark.parametrize("bad, why", [
    ("好的，我選 a1", "不是 JSON"), ('{"reason": "沒寫動作"}', "action 要是字串"),
    ('{"action": "a1", "targets": "p1"}', "targets 要是"), (('{"reason": "先', "length"), "輸出被截斷")])
def test_malformed_answer_is_blocked_and_asked_once_more(bad, why):
    be, sent = ollama([bad, GOOD])
    be.start_game(SAMPLE_HELLO)
    d = be.ask(SAMPLE_REQUEST)
    assert d.answer["action"] == "a1" and d.error is None and why in d.reasked
    assert d.usage == {"input_tokens": 200, "output_tokens": 20}  # 兩次都算
    assert d.first_response["content"] == (bad if isinstance(bad, str) else bad[0])
    first, second = (b["messages"][1]["content"] for b in sent)
    assert second == first + format_retry(d.reasked)
    assert be._render(SAMPLE_REQUEST) == first  # 下一題不帶這段


@feature("pilot.format_guard")
def test_only_one_rewrite_and_not_for_connection_errors():
    be, sent = ollama(["壞", "還是壞"])
    be.start_game(SAMPLE_HELLO)
    d = be.ask(SAMPLE_REQUEST)
    assert d.answer["delegate"] and d.reasked and d.error and len(sent) == 2
    be, sent = ollama([TimeoutError("太久")])  # 逾時、連不上不是格式問題，不多等一次
    be.start_game(SAMPLE_HELLO)
    d = be.ask(SAMPLE_REQUEST)
    assert d.answer["delegate"] and d.reasked is None and len(sent) == 1


@feature("pilot.format_guard")
def test_truncated_answer_is_asked_again_without_thinking():
    be, sent = ollama([("{", "length"), GOOD, "壞", GOOD], think=True)
    be.start_game(SAMPLE_HELLO)
    be.ask(SAMPLE_REQUEST)
    be.ask(SAMPLE_REQUEST)
    assert [b["think"] for b in sent] == [True, False, True, True]  # 只有被截斷的那次關掉思考


@feature("pilot.format_guard")
def test_rewrites_are_recorded_and_counted(tmp_path):
    be, sent = ollama(["壞", GOOD, GOOD])
    bridge = PilotBridge({0: be}, tmp_path, accept_timeout=5)
    answers = play(bridge, [[SAMPLE_REQUEST, SAMPLE_REQUEST]])
    assert [a["action"] for a in answers] == ["a1", "a1"]  # Forge 收到的都是合格的
    assert bridge.stats_total()[0]["reasked"] == 1 and bridge.stats_total()[0]["retries"] == 0
    assert stats_from_decisions(tmp_path / "decisions.jsonl", [0])[0]["reasked"] == 1
    one, two = next(records.training_view(tmp_path, 0))["decisions"]
    assert "不是 JSON" in one["reasked"] and one["first_response"]["content"] == "壞" and two["reasked"] is None
    # 只靠紀錄重組得出最後送出的那一則
    ds = list(records.iter_decisions(tmp_path))
    assert [records.rebuild_prompt(d) for d in ds] == [b["messages"][1]["content"] for b in sent[1:]]


# ---------------------------------------------------------------- 打牌指示的長度

@feature("pilot.instructions_fit")
def test_bigger_context_takes_longer_instructions():
    text = "\n".join(f"{i}. 先下地，再看對手有沒有留藍色法術力，最後才打關鍵的牌" for i in range(1200))
    sizes = []
    for ctx in (8192, 16384, 32768, 131072):
        be, _ = ollama([], num_ctx=ctx, instructions=text)
        be.start_game(SAMPLE_HELLO)
        sizes.append(len(be.sent_instructions))
        assert be.sent_instructions in be.system and estimate_tokens(be.sent_instructions) <= be.room
        if be.trimmed:
            assert be.trimmed["from"] == len(text) and "放不下" in be.sent_instructions
            kept = be.sent_instructions.rsplit("\n", 1)[0]
            assert text.startswith(kept + "\n")  # 整行整行刪，不切在句子中間
    assert sizes[0] < sizes[1] < sizes[2] < sizes[3] == len(text)
    be, _ = ollama([], num_ctx=4096, instructions=text)
    be.start_game(SAMPLE_HELLO)
    assert be.room == MIN_INSTRUCTION_TOKENS and be.sent_instructions


@feature("pilot.instructions_fit")
def test_default_context_still_takes_the_old_limit():
    """以前最多收 4,000 字，預設的 context（16384）要照樣放得下。"""
    be, _ = ollama([], instructions="打" * 4000)
    be.start_game(SAMPLE_HELLO)
    assert be.trimmed is None and "instructions_trimmed" not in be.config()


@feature("pilot.instructions_fit")
def test_trimming_is_announced_and_recorded(tmp_path):
    text = "\n".join(["優先打臉"] * 3000)
    be, sent = ollama([GOOD, GOOD], num_ctx=8192, instructions=text)
    bridge = PilotBridge({0: be}, tmp_path, accept_timeout=5)
    play(bridge, [[SAMPLE_REQUEST], [SAMPLE_REQUEST]])
    assert len(bridge.notices) == 1 and "放不下全部的打牌指示" in bridge.notices[0]
    start = next(records.iter_decisions(tmp_path))["start"]
    assert start["pilot"]["instructions_trimmed"]["from"] == len(text)
    assert records.rebuild_system(start) == sent[0]["messages"][0]["content"]  # 紀錄存的是真正送出去的


@feature("pilot.instructions_fit")
def test_too_long_instructions_are_refused_not_cut():
    p = {"backend": "ollama", "name": "x", "model": "m"}
    assert settings.normalize({**p, "instructions": "字" * 8742})["instructions"] == "字" * 8742
    with pytest.raises(settings.SettingsError, match="40,001 個字，最多 40,000"):
        settings.normalize({**p, "instructions": "字" * 40_001})


def test_fit_text_cuts_a_single_long_line():
    text = fit_text("很長" * 1000, 200)
    assert estimate_tokens(text) <= 200 and text.startswith("很長") and "放不下" in text
    assert fit_text("短的", 200) == "短的"


# ---------------------------------------------------------------- 引擎補的付款

class PaysWrong(Backend):
    name = model = "wrong"

    def decide(self, req):
        return Decision(parse_answer('{"action": "a1", "targets": [["p1"]], "pay": ["Mountain"]}', "priority")[0])


@feature("pilot.pay_repair")
def test_repaired_payment_is_recorded(tmp_path):
    """補了付款：紀錄同時有模型寫的、原因、實際付的；給人看的選擇寫實際付的；不算模型自己的決定。"""
    import socket

    bridge = PilotBridge({0: PaysWrong()}, tmp_path, accept_timeout=5)
    bridge.start()
    with socket.create_connection(("127.0.0.1", bridge.port)) as s:
        f = s.makefile("rw", encoding="utf-8", newline="\n")

        def send(m):
            f.write(json.dumps(m, ensure_ascii=False) + "\n")
            f.flush()

        send(dict(SAMPLE_HELLO, game=0, seat=0))
        send(dict(SAMPLE_REQUEST, id=1, seat=0, mana_sources=[{"id": 12, "name": "Mountain", "colors": "R", "tapped": False}]))
        answer = json.loads(f.readline())
        assert answer["action"] == "a1" and answer["payment_error"]  # 選了什麼沒有丟掉
        send({"type": "outcome", "id": 1, "status": "ok", "await_play": True,
              "pay_fixed": {"reason": "pay 的每一項要寫成…", "pay": ["12:R"]}})
        send({"type": "forge_chose", "seat": 0, "method": "payCost", "result": "Exile two cards"})
        send({"type": "played", "id": 1})
        send({"type": "game_over", "game": 0, "winner": 0, "draw": False, "turns": 1, "ms": 1})
        send({"type": "bye"})
    bridge.join(5)
    rec = json.loads((tmp_path / "decisions.jsonl").read_text(encoding="utf-8"))
    assert "付 [12] Mountain R" in rec["choice"] and rec["choice"].endswith("（付款由程式補正）")
    [d] = records.iter_decisions(tmp_path)
    assert d["pay_fixed"]["pay"] == ["12:R"] and d["answer"]["pay"] == ["Mountain"] and d["status"] == "ok"
    assert records.skip_reason(d) == records.PAY_FIXED
    lines = records.read_gzip(tmp_path / "games" / "game-000.pilot.jsonl.gz").decode("utf-8")
    assert '"type": "forge_chose"' in lines and "Exile two cards" in lines
