"""決策協議的通用答案格式，跟用哪個模型、哪個後端無關。

「每個候選剛好用到一次」的題目（占卜、刺探、排序、觸發排序）共用一個欄位 arrange：

    {"arrange": [{"id": 52, "to": "top"}, {"id": 51, "to": "bottom"}]}

- 每個候選一項，陣列順序就是順序；有不同去處的題目多一個 to。分組和排序寫在同一個陣列，不會互相矛盾。
- 模型看到的是這個格式。引擎、紀錄的 answer、外部策略伺服器和 MCP 工具用的仍是原本的欄位（cards、bottom、
  graveyard、modes），to_engine／from_engine 只做機械轉換：漏掉或重複的照樣轉過去，由引擎退回，不替模型補。

schema 有兩種鬆緊，形狀相同，後端用 Backend.question_schema 宣告用哪一種：

- 依題型（arrange_schema(kind)）：同一種題目每次都一樣。有些服務每換一份 schema 就要重新編譯，用這種。
- 依題目（arrange_schema(kind, ids)）：候選編號寫成 enum，長度固定為候選數。

這裡不寫任何模型的名稱，也不替個別模型開特例（tests/test_pilot_protocol.py 會檢查）。
改了這裡會改變模型看到的 schema，要跟 prompt.py 一樣升 prompt 版本。
"""

from __future__ import annotations

from typing import Any

# 決策種類 → {去處: 引擎的欄位}。只有一個去處（鍵是空字串）的題目只問順序，不寫 to
ARRANGE: dict[str, dict[str, str]] = {
    "scry": {"top": "cards", "bottom": "bottom"},
    "surveil": {"top": "cards", "graveyard": "graveyard"},
    "order": {"": "cards"},
    "trigger_order": {"": "modes"},
}
# 從候選選幾個、不能重複的題目 → 引擎的欄位（格式沒有改，只用來指出錯在哪個編號）
PICK = {"tuck": "cards", "search": "cards", "discard": "cards", "sacrifice": "cards", "effect": "cards",
        "effect_options": "modes"}


def _int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def model_fields(kind: str, engine_fields: tuple[str, ...]) -> tuple[str, ...]:
    """模型要填的欄位：排列類是 arrange，其他題目跟引擎的欄位一樣。"""
    return ("arrange",) if kind in ARRANGE else engine_fields


def model_field(kind: str | None, field: str | None) -> str | None:
    """引擎的欄位名稱 → 模型看到的欄位名稱（錯誤物件的 field 用）。"""
    return "arrange" if field in ARRANGE.get(kind or "", {}).values() else field


def candidate_ids(req: dict) -> list[int]:
    """這一題可以選的編號，照題目列的順序：選牌題是牌的 id，選項題是選項編號。"""
    if req.get("kind") in ("trigger_order", "effect_options"):
        return [o["mode"] for o in (req.get("modes") or {}).get("options") or []]
    return [c["id"] for c in req.get("candidates") or req.get("hand") or []]


def arrange_schema(kind: str, ids: list[int] | None = None) -> dict[str, Any]:
    """arrange 欄位的 JSON schema。給 ids 時收緊成這一題的候選和張數。"""
    item: dict[str, Any] = {"id": {"type": "integer", **({"enum": ids} if ids else {})}}
    places = [p for p in ARRANGE[kind] if p]
    if places:
        item["to"] = {"type": "string", "enum": places}
    size = {"minItems": len(ids), "maxItems": len(ids)} if ids else {"minItems": 1}
    return {"type": "array", **size, "items": {"type": "object", "properties": item, "required": list(item),
                                               "additionalProperties": False}}


def arrange_problem(kind: str, value: Any) -> str | None:
    """arrange 的型別檢查；沒問題回傳 None。漏掉、重複、不在候選裡不在這裡檢查，那是引擎的規則。"""
    places = [p for p in ARRANGE[kind] if p]
    if isinstance(value, list) and all(isinstance(i, dict) and _int(i.get("id")) and (not places or i.get("to") in places)
                                       for i in value):
        return None
    to = f'，to 是 {" 或 ".join(places)}' if places else ""
    return f"arrange 要是陣列，每項有整數 id{to}"


def to_engine(kind: str, answer: dict[str, Any]) -> dict[str, Any]:
    """模型的答案 → 引擎的欄位。只搬位置，不補漏掉的、不刪重複的。其他欄位照留。"""
    if kind not in ARRANGE or "arrange" not in answer:
        return answer
    places = ARRANGE[kind]
    out = {k: v for k, v in answer.items() if k != "arrange"}
    out.update({field: [i["id"] for i in answer["arrange"] if i.get("to", "") == place or not place]
                for place, field in places.items()})
    return out


def from_engine(kind: str, answer: dict[str, Any]) -> dict[str, Any]:
    """引擎的欄位 → 模型的答案格式。欄位不齊（例如沒有交出答案的空物件）就原樣傳回。"""
    places = ARRANGE.get(kind)
    if not places or not all(isinstance(answer.get(field), list) for field in places.values()):
        return answer
    out = {k: v for k, v in answer.items() if k not in places.values()}
    out["arrange"] = [{"id": i, **({"to": place} if place else {})} for place, field in places.items() for i in answer[field]]
    return out


def choice_ids(req: dict, answer: Any) -> dict[str, list[int]]:
    """這個答案（引擎的欄位）錯在哪些編號：漏掉的、重複的、不在候選裡的。沒有的鍵不列。

    只用這一題列給模型看的候選和模型自己的答案，不會帶出別的資訊。"""
    kind = req.get("kind")
    if not isinstance(answer, dict):
        return {}
    if kind == "block":
        blocks = answer.get("blocks")
        given = [b.get("blocker") for b in blocks if isinstance(b, dict)] if isinstance(blocks, list) else []
        ids = [b["id"] for b in req.get("blockers") or []]
        must = False
    else:
        fields = list(ARRANGE[kind].values()) if kind in ARRANGE else [PICK[kind]] if kind in PICK else []
        given = [i for f in fields if isinstance(answer.get(f), list) for i in answer[f]]
        ids = candidate_ids(req)
        must = kind in ARRANGE
        if not fields:
            return {}
    given = [i for i in given if _int(i)]
    found = {"missing_ids": [i for i in ids if i not in given] if must else [],
             "duplicate_ids": list(dict.fromkeys(i for i in given if given.count(i) > 1)),
             "unknown_ids": list(dict.fromkeys(i for i in given if i not in ids))}
    return {k: v for k, v in found.items() if v}
