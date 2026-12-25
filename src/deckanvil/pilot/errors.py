"""決策協議的錯誤物件：把引擎退回答案的原因分成固定的代碼。

實戰重問、推演結果、MCP 工具錯誤、外部策略伺服器都用同一種物件：

    {"code": "INSUFFICIENT_MANA", "field": "pay", "retryable": true, "missing": "{1}"}

- code：下面 CODES 其中一個。認不得的原因歸 INVALID_ANSWER。
- field：要改哪個回答欄位（pay、action、targets、modes、x、cards、blocks…）。
- retryable：false 表示這個動作現在做不到，要換別的動作或讓過；true 表示改欄位就有機會通過。
- 其他鍵是細節，只放用正規式從訊息抽出的費用符號或整數，不放引擎原文，推演時才不會把盤面以外的
  東西帶給模型。選牌、排列和阻擋的錯誤另外用題目的候選和上一次的答案對照，指出是哪些編號：missing_ids（漏掉）、
  duplicate_ids（重複）、unknown_ids（不在候選裡），見 explain。

引擎的原因是這個 repo 的 Java（PlayerControllerAgent、ActionDetails、ManaPayment、ManaPlan）和
prompt.answer_problem 寫的中文訊息，這裡照訊息的固定開頭分類，Java 不用改，舊紀錄也能重算。
改了 RULES 會改變模型看到的重問文字，要跟 prompt.py 一樣升 prompt 版本（golden 範例會抓到）。
"""

from __future__ import annotations

import re
from typing import Any

from .protocol import choice_ids, model_field

CODES = {
    "INSUFFICIENT_MANA": "付的法術力不夠",
    "OVERPAID": "pay 多列了用不到的來源",
    "INVALID_PAYMENT": "pay 的來源、顏色或格式不對",
    "INVALID_ACTION": "沒有這個動作",
    "ACTION_UNAVAILABLE": "這個動作現在做不到，要換動作或讓過",
    "INVALID_TARGET": "目標不對",
    "INVALID_MODE": "模式或選項不對",
    "INVALID_X": "X 或次數不對",
    "INVALID_CHOICE": "選的牌或回答值不對",
    "DUPLICATE_ASSIGNMENT": "同一個生物指派了兩次",
    "INVALID_ASSIGNMENT": "攻擊、阻擋或傷害分配不對",
    "INVALID_PLAN_FORMAT": "推演路線格式不對",
    "INVALID_ANSWER": "回答格式不對",
}

_COST = r"((?:\{[0-9WUBRGCSXP/]+\})+)"

# (正規式, 代碼, 欄位, 細節) — 照順序比對，先比較特定的。欄位是整數時取那個正規式群組（例如「缺少陣列 cards」），
# None 時由決策種類決定（見 _field）。細節：名稱 → 正規式群組編號，值是整數或費用符號。
RULES: list[tuple[re.Pattern, str, str | int | None, dict[str, int]]] = [(re.compile(p), c, f, d) for p, c, f, d in [
    # 型別或格式不對（prompt.answer_problem 和 Java 都有）：欄位名稱寫在開頭
    (r"^([a-z_]+) 要是", "INVALID_ANSWER", 1, {}),
    (r"^缺少陣列 (\S+)", "INVALID_ANSWER", 1, {}),
    (r"^需要 (keep)", "INVALID_ANSWER", 1, {}),
    (r"^卡牌 id 要是整數", "INVALID_ANSWER", None, {}),
    (r"^選項編號要是整數", "INVALID_ANSWER", "modes", {}),
    (r"^傷害必須是整數", "INVALID_ANSWER", "damage", {}),
    # 付款
    (r"pay 不夠付：還欠 " + _COST, "INSUFFICIENT_MANA", "pay", {"missing": 1}),
    (r"^付不起：", "INSUFFICIENT_MANA", "pay", {}),
    (r"^已經付清了，pay 多列了", "OVERPAID", "pay", {}),
    (r"^x 是 0（不付）時 pay", "INVALID_PAYMENT", "pay", {}),
    (r"^(pay[ ：的裡]|pay_from|不用付法術力|不支付時 pay|無法支付這筆費用|付款途中|法術力池裡沒有|無法在指定支付來源以外保留|額外費用未付清)",
     "INVALID_PAYMENT", "pay", {}),
    # 動作
    (r"^(缺少 action|沒有這個動作 id)", "INVALID_ACTION", "action", {}),
    (r"^(評測不允許委派細節|這個動作的細節由 Forge 決定)|沒有成功執行，Forge 已退回費用$", "ACTION_UNAVAILABLE", "action", {}),
    # 目標（「你選的模式總共有 N 組目標，targets 必須是 N 個陣列」也是 targets 的問題，要排在模式前面）
    (r"targets 必須是 (\d+) 個陣列", "INVALID_TARGET", "targets", {"slots": 1}),
    (r"^第 (\d+) 組", "INVALID_TARGET", "targets", {"slot": 1}),
    (r"^(這組目標不合法|場上有效果規定一定要指定某個目標)", "INVALID_TARGET", "targets", {}),
    # X 與次數
    (r"^(這個動作要選 X|X 不能是|x 要|x 不能是|這題只要寫 x)", "INVALID_X", "x", {}),
    # 模式與選項
    (r"^(這個動作要選模式|模式 \d+ |選的模式總共要|這個觸發沒有模式|modes 要選一個|選項不存在|缺少 modes|選項重複或不存在)",
     "INVALID_MODE", "modes", {}),
    # 攻擊、阻擋、戰鬥傷害
    (r"已經在擋 .*一隻生物只能擋一個攻擊者", "DUPLICATE_ASSIGNMENT", "blocks", {}),
    (r"^(阻擋 .* 裡的生物不在清單裡|阻擋不合法)| 不能阻擋 ", "INVALID_ASSIGNMENT", "blocks", {}),
    (r"^(生物 \S+ 不能攻擊|攻擊宣告不符合規則)| 不能攻擊 ", "INVALID_ASSIGNMENT", "attacks", {}),
    (r"^必須分配全部 (\d+) 點傷害", "INVALID_ASSIGNMENT", "damage", {"total": 1}),
    (r"^(damage 必須|傷害不能是負數|必須先對前面所有對象分配致命傷害)", "INVALID_ASSIGNMENT", "damage", {}),
    # 選牌與其他回答值
    (r"^(卡牌 .* 不在手上|必須剛好選 \d+ 張|卡牌 id 重複|要選 \d+～\d+ [張個]|選的\S+只有 \d+，至少要 \d+|每張牌都要分配恰好一次)", "INVALID_CHOICE", None, {}),
    (r"^(action 要寫英文完整牌名|找不到叫做「)| 不符合這次的條件$", "INVALID_CHOICE", "action", {}),
    # 推演
    (r"^推演步驟與當前決策不符", "INVALID_PLAN_FORMAT", "simulate", {}),
]]

# 決策種類 → 選牌題的主要欄位
_CHOICE_FIELD = {"mulligan": "keep", "trigger": "accept", "name": "action", "number": "x",
                 "effect_options": "modes", "trigger_order": "modes", "combat_damage": "damage",
                 "attack": "attacks", "block": "blocks"}


def _field(field, kind: str | None, match: re.Match) -> str:
    if isinstance(field, int):
        return match[field]
    return field or _CHOICE_FIELD.get(kind or "", "cards")


def error(code: str, field: str | None = None, retryable: bool | None = None, **detail: Any) -> dict[str, Any]:
    """組一個錯誤物件。retryable 沒給時，只有 ACTION_UNAVAILABLE 是 false。"""
    if code not in CODES:
        raise ValueError(f"未知的錯誤代碼：{code}")
    out: dict[str, Any] = {"code": code}
    if field:
        out["field"] = field
    out["retryable"] = code != "ACTION_UNAVAILABLE" if retryable is None else retryable
    out.update(detail)
    return out


def classify(text: str | None, kind: str | None = None) -> dict[str, Any] | None:
    """引擎退回答案的原因 → 錯誤物件；沒有原因時是 None。

    「上一個動作沒有成功執行，Forge 已退回費用：原因」只看冒號後面的原因。"""
    if not text:
        return None
    text = text.split("Forge 已退回費用：", 1)[-1].strip()
    for pattern, code, field, detail in RULES:
        m = pattern.search(text)
        if m:
            values = {}
            for name, group in detail.items():
                value = m[group]
                values[name] = int(value) if value.isdigit() else value
            return error(code, _field(field, kind, m), **values)
    return error("INVALID_ANSWER")


# 可以用編號說明的錯誤：選牌、選項、重複指派
_ID_CODES = ("INVALID_CHOICE", "INVALID_MODE", "DUPLICATE_ASSIGNMENT")


def with_ids(info: dict[str, Any], req: dict, answer: Any, *, model: bool = True) -> dict[str, Any]:
    """在錯誤物件加上錯的是哪些編號。answer 是引擎的欄位。model 是 True 時 field 換成模型看到的欄位名稱。"""
    out = dict(info)
    if model and "field" in out:
        out["field"] = model_field(req.get("kind"), out["field"])
    if out["code"] in _ID_CODES:
        ids = choice_ids(req, answer)
        if req.get("kind") == "block" and out["code"] != "DUPLICATE_ASSIGNMENT":
            ids.pop("duplicate_ids", None)  # 有些生物可以擋不只一個，引擎說重複才是重複
        out.update(ids)
    return out


def explain(req: dict, *, model: bool = True) -> dict[str, Any] | None:
    """重問的請求（有 error、previous）→ 錯誤物件，連同錯的編號。外部策略伺服器用引擎的欄位名稱（model=False）。"""
    info = classify(req.get("error"), req.get("kind"))
    return with_ids(info, req, req.get("previous"), model=model) if info else None
