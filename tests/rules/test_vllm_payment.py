"""選用測試。只對本機模型送出合成盤面，付款不經測試工具補填。"""
import os

import pytest
from featuremark import feature
from rulestable import scenario

from deckanvil.pilot.backends import OpenAICompatBackend
from deckanvil.pilot.sample import SAMPLE_HELLO


def decide(question, goal):
    pilot = OpenAICompatBackend(
        os.environ["DECKANVIL_TEST_VLLM_MODEL"], base_url="http://127.0.0.1:8000/v1",
        instructions=goal + "請用單行緊湊 JSON，不要換行或縮排。", timeout=90,
        sampling={"temperature": 0, "max_tokens": 2048, "repetition_penalty": 1.08,
                  "chat_template_kwargs": {"enable_thinking": False}},
    )
    pilot.hide_opponent = True
    pilot.start_game(dict(SAMPLE_HELLO, deck=[]))
    result = pilot.decide(question)
    assert not result.error, result.error
    print(question["kind"], result.answer)
    return result.answer


@pytest.mark.skipif(not os.getenv("DECKANVIL_TEST_VLLM_MODEL"), reason="未指定本機 vLLM 測試模型")
@scenario("CR 118", "Bloodthirsty Adversary 的規則敘述")
@feature("pilot.mana")
def test_local_payment_and_retry(table):
    t = table(me={"battlefield": ["Mountain"] * 6, "hand": ["Bloodthirsty Adversary"],
                  "graveyard": ["Shock"]}, opp={})
    t.answer(decide(t.question, "這一題請施放 Bloodthirsty Adversary，保留後續觸發可用的法術力。"))
    assert t.played and not t.played["problem"] and len(t.me.tapped) == 2
    t.resolve()
    t.me.accept(True)
    # 注入一份多列來源的回答，驗證模型能讀取 Forge 退回的原因並修正。
    t.me.trigger("Bloodthirsty Adversary", x=1, mana=["Mountain:R"] * 4, refuses="多列")
    assert len(t.me.tapped) == 2
    t.answer(decide(t.question, "這次請支付一次 Bloodthirsty Adversary 的觸發費用，修正先前的錯誤。"))
    assert t.outcome["status"] == "ok" and len(t.me.tapped) == 5
