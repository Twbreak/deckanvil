"""決策協議的錯誤物件（errors.py）：引擎退回答案的原因 → 代碼、要改的欄位、能不能改了再試。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from deckanvil.pilot import errors, prompt
from deckanvil.pilot.errors import classify
from deckanvil.pilot.sample import SAMPLE_REQUEST
from deckanvil.pilot.tactics import PlanError, dispatch
from featuremark import feature

JAVA = Path(errors.__file__).parent.parent / "java" / "agent-pilot" / "deckanvil" / "pilot"

# Java（或 prompt.answer_problem）實際送出的訊息 → 期望的錯誤物件（只列要檢查的鍵）
EXAMPLES = [
    ("pay 不夠付：還欠 {1}{R}（這個動作要付 {2}{R}，pay 列了 1 個法術力來源；每一點通用 {1} 也要再列一個來源）", "priority",
     dict(code="INSUFFICIENT_MANA", field="pay", retryable=True, missing="{1}{R}")),
    ("付不起：指定的來源或保留的顏色讓剩餘法術力不足", "priority", dict(code="INSUFFICIENT_MANA", field="pay")),
    ("已經付清了，pay 多列了 12:R", "priority", dict(code="OVERPAID", field="pay")),
    ("pay：戰場上沒有你的 99 號牌", "priority", dict(code="INVALID_PAYMENT", field="pay")),
    ("pay_from 來源不存在或重複：[3]", "priority", dict(code="INVALID_PAYMENT", field="pay")),
    ("上一個動作（Shock）沒有成功執行，Forge 已退回費用：付款途中又要付法術力（例如過濾地），目前不支援", "priority",
     dict(code="INVALID_PAYMENT", field="pay")),
    ("上一個動作（Shock）沒有成功執行，Forge 已退回費用", "priority",
     dict(code="ACTION_UNAVAILABLE", field="action", retryable=False)),
    ("缺少 action", "priority", dict(code="INVALID_ACTION", field="action")),
    ("沒有這個動作 id：a9", "priority", dict(code="INVALID_ACTION", field="action", retryable=True)),
    ("評測不允許委派細節，請自行選擇其他動作", "priority", dict(code="ACTION_UNAVAILABLE", retryable=False)),
    ("這個動作的細節由 Forge 決定，但 Forge 判斷現在無法執行：沒有目標", "priority",
     dict(code="ACTION_UNAVAILABLE", field="action", retryable=False)),
    ("第 2 組目標 p9 不在候選清單裡", "priority", dict(code="INVALID_TARGET", field="targets", slot=2)),
    ("第 1 組要選 1 個目標，選了 0 個", "trigger_choices", dict(code="INVALID_TARGET", field="targets", slot=1)),
    ("這個動作有 1 組目標，targets 必須是 1 個陣列", "priority", dict(code="INVALID_TARGET", slots=1)),
    ("你選的模式總共有 2 組目標，targets 必須是 2 個陣列", "priority", dict(code="INVALID_TARGET", slots=2)),
    ("這組目標不合法", "priority", dict(code="INVALID_TARGET", field="targets")),
    ("這個動作要選模式：modes 要剛好 1 個，選了 2 個", "priority", dict(code="INVALID_MODE", field="modes")),
    ("模式 3 不在可以選的清單裡", "priority", dict(code="INVALID_MODE", field="modes")),
    ("要選 1～2 個", "effect_options", dict(code="INVALID_CHOICE", field="modes")),
    ("這個動作要選 X：x 可以是 1～3", "priority", dict(code="INVALID_X", field="x")),
    ("x 要在 0～5 之間", "number", dict(code="INVALID_X", field="x")),
    ("卡牌 id 重複或不在清單裡：[7]", "scry", dict(code="INVALID_CHOICE", field="cards")),
    ("必須剛好選 1 張，選了 2 張", "tuck", dict(code="INVALID_CHOICE", field="cards")),
    ("找不到叫做「Bolt」的牌", "name", dict(code="INVALID_CHOICE", field="action")),
    ("[30] Wall 已經在擋 [12] Bear，不能再擋 [13] Elf：一隻生物只能擋一個攻擊者，要擋哪一個只能選一個", "block",
     dict(code="DUPLICATE_ASSIGNMENT", field="blocks")),
    ("Wall 不能阻擋 Dragon", "block", dict(code="INVALID_ASSIGNMENT", field="blocks")),
    ("Bear 不能攻擊 45", "attack", dict(code="INVALID_ASSIGNMENT", field="attacks")),
    ("必須分配全部 5 點傷害", "combat_damage", dict(code="INVALID_ASSIGNMENT", field="damage", total=5)),
    ("推演步驟與當前決策不符", "priority", dict(code="INVALID_PLAN_FORMAT", field="simulate")),
    ("keep 要是 true 或 false", "mulligan", dict(code="INVALID_ANSWER", field="keep")),
    ("缺少陣列 bottom", "scry", dict(code="INVALID_ANSWER", field="bottom")),
    ("回答格式錯誤：JsonSyntaxException", "priority", dict(code="INVALID_ANSWER", retryable=True)),
]


@feature("pilot.errors")
@pytest.mark.parametrize("text, kind, expected", EXAMPLES, ids=[e[0][:16] for e in EXAMPLES])
def test_engine_reasons_become_error_objects(text, kind, expected):
    info = classify(text, kind)
    assert {k: info.get(k) for k in expected} == expected
    assert set(info) <= {"code", "field", "retryable", "missing", "slot", "slots", "total"}


@feature("pilot.errors")
def test_every_code_has_an_example():
    used = {e[2]["code"] for e in EXAMPLES}
    assert used == set(errors.CODES)
    assert classify(None) is None and classify("") is None


# ------------------------------------------------------------------ Java 原始碼裡的每一則錯誤訊息都要分得出代碼

_RETURN = re.compile(r'\breturn\b((?:[^;"]|"(?:[^"\\]|\\.)*")*);')
_LITERAL = re.compile(r'"((?:[^"\\]|\\.)*)"')
# 不是錯誤訊息的 return（顏色名稱、牌堆說明、決策種類），和開頭是變數、整句另外分類的訊息
_NOT_ERRORS = {
    "白（W）", "藍（U）", "黑（B）", "紅（R）", "綠（G）", "無色（C）", "空牌堆", "trigger_choices", "order",
    "7——要不要支付 7？", "牌面朝下，共 7 張",
    "7，選了 7 個",  # ActionDetails：開頭是「這個動作要選模式：…」（EXAMPLES 有整句）
    "7（這個動作只要付 7，pay 列了 7 個法術力來源）",
    "7（這個動作要付 7，pay 列了 7 個法術力來源；每一點通用 {1} 也要再列一個來源）",  # ManaPayment.precheck：前面接付款錯誤
}


def _top_level(expr: str) -> list[tuple[str, str]]:
    """把 return 的運算式切成最外層的片段：（"lit", 字串內容）或（"code", 其他程式碼）。括號裡的字串不算。"""
    parts, depth, i, code = [], 0, 0, ""
    while i < len(expr):
        m = _LITERAL.match(expr, i)
        if m:
            if depth == 0:
                parts += [("code", code)] if code.strip() else []
                parts.append(("lit", m[1]))
                code = ""
            i = m.end()
            continue
        depth += expr[i] in "([" and 1 or -(expr[i] in ")]")
        code += expr[i] if depth == 0 or expr[i] in "([" else ""
        i += 1
    return parts + ([("code", code)] if code.strip() else [])


def java_messages() -> list[tuple[str, int, str]]:
    """Java 驗證程式 return 的中文訊息，變數換成 7，例如「卡牌 7 不在手上」。"""
    out = []
    for name in ("PlayerControllerAgent.java", "ActionDetails.java", "ManaPayment.java", "ManaPlan.java"):
        src = (JAVA / name).read_text(encoding="utf-8")
        for m in _RETURN.finditer(src):
            parts = _top_level(m[1])
            if not any(kind == "lit" and re.search(r"[\u4e00-\u9fff]", text) for kind, text in parts):
                continue
            first = next(i for i, (kind, _) in enumerate(parts) if kind == "lit")
            # 三元運算子：從「?」或「:」後面的字串開始，到下一個不是「+」接起來的片段為止
            text = "7" if first and parts[first - 1][1].rstrip().endswith("+") else ""
            for kind, piece in parts[first:]:
                if kind == "lit":
                    text += piece
                elif piece.strip().startswith("+"):
                    text += "7"
                else:
                    break
            out.append((name, src[:m.start()].count("\n") + 1, text))
    return out


@feature("pilot.errors")
def test_every_java_error_message_has_a_code():
    messages = java_messages()
    assert len(messages) > 60
    unknown = [f"{name}:{line} {text}" for name, line, text in messages
               if text not in _NOT_ERRORS and classify(text) == errors.error("INVALID_ANSWER")]
    assert classify("選的力量合計只有 0，至少要 1")["code"] == "INVALID_CHOICE"  # AgentCosts 組出來的，上面抓不到
    assert not unknown, f"errors.RULES 認不得這些 Java 訊息，請加規則：{unknown}"


@feature("pilot.errors")
def test_answer_problem_messages_name_their_field():
    """Python 端先擋下的格式錯誤（backends 交給 Java 當 payment_error），也要指出是哪個欄位。"""
    cases = [("mulligan", {"keep": 1}), ("scry", {"cards": "x", "bottom": []}), ("trigger", {"accept": 1}),
             ("number", {"x": "a"}), ("name", {"action": 3}), ("combat_damage", {"damage": [-1]}),
             ("priority", {"action": 3}), ("priority", {"action": "a1", "pay": ["?"]}),
             ("priority", {"action": "a1", "modes": "0"}), ("priority", {"action": "a1", "targets": "p1"}),
             ("attack", {"attacks": 3}), ("block", {"blocks": 3})]
    for kind, answer in cases:
        problem = prompt.answer_problem(kind, answer)
        assert problem, (kind, answer)
        info = classify(problem, kind)
        assert info.get("field"), (problem, info)


@feature("pilot.errors")
def test_retry_prompt_shows_the_error_object_but_not_hidden_names():
    req = dict(SAMPLE_REQUEST, attempt=2, error="pay 不夠付：還欠 {1}", previous={"action": "a1", "pay": []})
    text = prompt.render_request(req, "", set())
    line = next(x for x in text.splitlines() if x.startswith("錯誤："))
    assert json.loads(line.removeprefix("錯誤：")) == {"code": "INSUFFICIENT_MANA", "field": "pay",
                                                        "retryable": True, "missing": "{1}"}
    assert text.index("錯誤：") < text.index("原因：")
    assert "錯誤：" not in prompt.render_request(SAMPLE_REQUEST, "", set())


@feature("pilot.errors")
def test_plan_errors_carry_code_and_field():
    info = PlanError("最多四條路線").info
    assert info == {"code": "INVALID_PLAN_FORMAT", "field": "simulate", "retryable": True, "message": "最多四條路線"}

    class Broken:
        def run(self, lines):
            raise PlanError("路線 1 只能填 resume 和 cards", "resume")

    out = dispatch(Broken(), {"id": 1, "method": "tools/call", "params": {"name": "forge_simulate",
                                                                        "arguments": {"lines": []}}})["result"]
    assert out["isError"] and out["structuredContent"]["error"]["field"] == "resume"
    with pytest.raises(ValueError):
        errors.error("NOT_A_CODE")
