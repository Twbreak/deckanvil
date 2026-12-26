"""把 Java 端送來的決策請求轉成給模型看的文字。"""

from __future__ import annotations

import re

import json
from typing import Any

from .. import schemas
from .errors import explain
from .protocol import ARRANGE, arrange_problem, arrange_schema, candidate_ids, from_engine, model_fields

# prompt 格式版本，記在每一局的駕駛設定裡（Backend.config）。這個檔案組出的文字或 ANSWER_SCHEMA 只要改了，
# 就要升版（schemas.PROMPT），不然舊紀錄重組出來的不是模型當時看到的文字，也沒人會發現。
# tests/test_prompt_version.py 拿每一版的範例輸出（tests/golden/prompt-N.txt）比對，忘了升版會失敗。
VERSION = schemas.PROMPT
# 2026-12-12 以前的紀錄沒有版本欄位；從開始存訓練檔到加上版本，prompt 沒有改過，所以都是第 1 版
FIRST_VERSION = "deckanvil-prompt/1"

PHASES = {
    "UNTAP": "重置步驟",
    "UPKEEP": "維持步驟",
    "DRAW": "抓牌步驟",
    "MAIN1": "戰鬥前主要階段",
    "COMBAT_BEGIN": "戰鬥開始步驟",
    "COMBAT_DECLARE_ATTACKERS": "宣告攻擊者步驟",
    "COMBAT_DECLARE_BLOCKERS": "宣告阻擋者步驟",
    "COMBAT_FIRST_STRIKE_DAMAGE": "先攻傷害步驟",
    "COMBAT_DAMAGE": "戰鬥傷害步驟",
    "COMBAT_END": "戰鬥結束步驟",
    "MAIN2": "戰鬥後主要階段",
    "END_OF_TURN": "結束步驟",
    "CLEANUP": "清除步驟",
}

KINDS = {
    "mulligan": "調度：要不要留這手牌",
    "search": "檢索或移動牌",
    "discard": "棄牌",
    "sacrifice": "犧牲永久物",
    "scry": "占卜",
    "trigger_order": "同時觸發的入堆疊順序",
    "combat_damage": "戰鬥傷害分配",
    "surveil": "刺探",
    "trigger_choices": "指定模式、目標與 X（觸發異能，或從效果施放的咒語）",
    "effect": "效果選牌",
    "effect_options": "選擇效果選項",
    "order": "排列卡牌",
    "trigger": "可選觸發或效果確認",
    "number": "選一個數字",
    "name": "說出一個牌名",
    "tuck": "調度：選要放到牌庫底的牌",
    "priority": "你有優先權：選一個動作，或讓過",
    "attack": "宣告攻擊",
    "block": "宣告阻擋",
}

SYSTEM_PROMPT = """\
你是一位很強的萬智牌（Magic: The Gathering）玩家，正在 Forge 規則引擎裡駕駛一副牌。
你決定打法與法術力來源，引擎檢查規則、支付並結算。

每次決策你會看到：
- 目前盤面（只有你看得到的資訊：對手手牌只有張數）
- 上次決策之後發生的事
- 你上次留給自己的筆記
- 這次可以做的合法動作清單

規則：
- 只能從清單裡選。卡牌用方括號裡的數字 id 指定，玩家用 p0、p1 指定。
- 一次只做一個動作。做完之後如果你還有優先權，會再問你一次，所以想連續打好幾張牌就一張一張選。
- 「讓過」代表這個時點不做事：堆疊上有東西時會讓它結算，堆疊是空的就進入下一個步驟。
- 動作要選模式、X 值或目標時，清單會列出能選的，都由你選。標示「目標由對手選」的動作，打出後由對手替它選目標。只有標示「Forge 決定細節」的少數動作（隨機或由對手選模式）由引擎替你選，引擎覺得不適合時會拒絕執行。
- 先想好本回合後續動作和要留的反制費用。每次支付都要重新指定來源或保留顏色。法術力來源只列現在付得出來的，仍須符合費用與使用限制；標「法術力異能」的動作（過濾地、Springleaf Drum）要先起動，法術力進池後再用 pool 付。
- 有召喚失調的生物不能攻擊，也不能起動需要橫置的異能。
- 回答被引擎退回時，題目會附「錯誤」：code 是錯誤種類，field 是要改的欄位，missing 是還欠的費用，missing_ids、duplicate_ids、unknown_ids 是漏掉、重複、不在候選裡的編號；retryable 是 false 表示這個動作現在做不到，要換別的動作或讓過。
- 「當〜進入戰場時」這類觸發只在那一刻觸發一次；已經在戰場上的永久物，只有敘述寫「每當」的才會對之後的事件觸發。看牌的效果要照規則敘述讀，不要憑印象。

打牌原則：
- 先想清楚雙方的時鐘：誰在追誰、還剩幾回合。
- 法術力效率：盡量用完每回合的法術力，但也要考慮保留瞬間或反制的價值。
- 想想對手手牌可能有什麼（例如對手留著未橫置的地不動作，可能有瞬間或反制）。
- 攻擊前算清楚對手可能的阻擋和交換；阻擋時算清楚自己會不會被打死。

回答格式（JSON）：每題只填題目最後「這次要填的欄位」列出的欄位，每個都要有；用不到的給空值（字串給 ""、陣列給 []、x 給 0）。各欄位的意思：
- reason：用繁體中文一兩句說明為什麼這樣選。
- notes：留給下次決策的自己的筆記（最多 300 字），例如對手已經秀出的牌、你的計畫。沒有新東西就沿用上次的筆記。
- action：priority 決策選的動作 id（例如 "a2" 或 "pass"）。
- pay：選的動作（或 effect_options 選「支付」）要付法術力時，寫出怎麼付，引擎照你寫的付，不會替你挑。每一項是一個字串：
  - "牌的 id:顏色"：橫置（或啟動）這個法術力來源，產生這個顏色，例如 "12:U"。顏色用 W/U/B/R/G/C（白/藍/黑/紅/綠/無色）。每個來源只能寫一次；旁邊寫「一次產 N 點」的，寫一次就是 N 點，沒用完的留在法術力池。
  - "pool:顏色"：用法術力池裡已有的一點這個顏色。
  - "life"：用 2 點生命付一個非瑞克西亞法術力。
  - 召集、即興、水馭：寫要橫置的生物或神器，例如 "45:G"（綠色生物付 {G}）、"46:C"（付無色）。
  要剛好付清：少了或多列了都會被退回。沒寫進 pay 的來源都不會被動到，想留給對手回合的地就不要寫。不用付法術力（上地、讓過、免費）就給 []。
- modes：選的動作有列出「模式」時，填要選的模式編號，例如 [0] 或 [0, 2]；沒有就給 []。
- x：選的動作有列出「X」時，填 X 的值。法術力越多 X 可以越大，選 0 通常等於白打。
- targets：選的動作沒有目標組就給 []；有目標組時，每組一個陣列，依目標組的順序，元素是候選清單裡等號左邊的代號（字串），例如 [["p1"]]、[["45"]]，堆疊上的咒語或異能是 [["s1"]]。
  - 有模式的動作：只寫你選的模式的目標組，照 modes 的順序接起來。例如 modes 是 [0, 2]，兩個模式各有一組目標，就寫 [["45"], ["p1"]]。
  - 標示「分配 N 點」的目標組：同一個目標寫幾次就是分到幾點，總共寫 N 個。例如 3 點分成 2 和 1，寫 [["p1", "p1", "45"]]。
- keep：mulligan 決策，true 代表留下這手牌。
- cards：tuck 放到底的牌；search、discard、sacrifice 填所選卡牌 id。只從候選選，不能重複。允許不選時可給 []。優先保留計畫要用的牌。
- arrange：scry、surveil、order、trigger_order 共用。題目列的每個候選都要剛好列一項，不能漏、不能重複，陣列順序就是順序。id 是這一題候選清單每行開頭方括號裡的數字，不要填手牌、戰場或說明文字裡的編號。
  - scry：每項寫 id 和 to。to 是 "top" 留在牌庫頂，先列的先抽到；"bottom" 放到牌庫底，從上到下。例如看到 71、72，想先抽 72、把 71 放到底，寫 [{"id": 72, "to": "top"}, {"id": 71, "to": "bottom"}]。
  - surveil：寫法一樣，to 是 "top" 留在牌庫頂，或 "graveyard" 放進墳墓場。
  - order：每項只寫 id，依題目要的順序，例如 [{"id": 72}, {"id": 71}]。
  - trigger_order：每項只寫 id，從 0 開始編號，不是牌的編號。從堆疊底到頂，最後列的最先結算。
- combat_damage：damage 依對象順序填非負整數，沒分到填 0，合計必須等於總傷害。標示須先致命的對象要等前面全部分到致命傷害才能分到。
- trigger_choices：觸發異能或從效果施放的咒語，填 modes、targets、x，規則同出牌。這時只選模式、目標和 X，不決定是否接受或施放。效果要你付法術力時（題目有「要付」），pay 寫怎麼付；可以付任意次的，x 寫付幾次，pay 寫全部次數加起來的付法。
- effect：用 cards 選候選卡牌 id。effect_options 用 modes 填本題選項編號。
- accept：trigger 決策用 true 接受、false 拒絕，依照效果和長期計畫判斷。
- number：x 填範圍內的整數。
- name：action 填英文完整牌名，任何符合條件的牌都可以，不限這局看過的。
- attacks：attack 決策，例如 [{"attacker": 12, "defender": "p1"}]。不攻擊就給 []。
- blocks：block 決策，例如 [{"blocker": 30, "attacker": 12}]。不阻擋就給 []。
"""

PAY_ITEM = re.compile(r"(\d+|pool):[WUBRGC]|life")

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "notes": {"type": "string"},
        "action": {"type": "string"},
        "pay": {"type": "array", "items": {"type": "string", "pattern": r"^(([0-9]+|pool):[WUBRGC]|life)$"}},
        "modes": {"type": "array", "items": {"type": "integer"}},
        "x": {"type": "integer"},
        "targets": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "damage": {"type": "array", "items": {"type": "integer"}},
        "graveyard": {"type": "array", "items": {"type": "integer"}},
        "bottom": {"type": "array", "items": {"type": "integer"}},
        "accept": {"type": "boolean"},
        "keep": {"type": "boolean"},
        "cards": {"type": "array", "items": {"type": "integer"}},
        "attacks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"attacker": {"type": "integer"}, "defender": {"type": "string"}},
                "required": ["attacker", "defender"],
                "additionalProperties": False,
            },
        },
        "blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"blocker": {"type": "integer"}, "attacker": {"type": "integer"}},
                "required": ["blocker", "attacker"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["reason", "notes", "action", "pay", "modes", "x", "targets", "keep", "cards", "bottom", "graveyard", "damage", "accept", "attacks", "blocks"],
    "additionalProperties": False,
}

# 每種決策要送回 Java 的欄位。模型填的欄位見 answer_fields（排列類的題目是 arrange）
ANSWER_FIELDS = {
    "mulligan": ("keep",),
    "tuck": ("cards",),
    "search": ("cards",),
    "discard": ("cards",),
    "sacrifice": ("cards",),
    "scry": ("cards", "bottom"),
    "trigger_order": ("modes",),
    "combat_damage": ("damage",),
    "surveil": ("cards", "graveyard"),
    "trigger_choices": ("modes", "targets", "x", "pay"),
    "effect": ("cards",),
    "effect_options": ("modes", "pay"),
    "order": ("cards",),
    "trigger": ("accept",),
    "number": ("x",),
    "name": ("action",),
    "priority": ("action", "pay", "modes", "x", "targets"),
    "attack": ("attacks",),
    "block": ("blocks",),
}
# 舊策略可以省略。模式、X、付款明細在動作需要時由 Java 檢查：該付卻沒寫 pay 會被退回。
OPTIONAL_FIELDS = ("modes", "x", "pay")


TACTICAL_RULES = """
reason 用一句話分析哪個結算差異會改變你的選擇。intent 選 compare（填 simulate 比較不同路線）或 play（simulate 留空陣列，直接行動）。
若只是安全上地、唯一合理行動或結果一眼可知，直接填 []。若有兩種合理打法且不確定哪種較好，例如解生物或打臉、現在施放或留費，宜先用工具並排驗證，再根據結果決定。是否推演完全由你判斷。
可選的 MCP 工具 forge_simulate：出牌前可填 simulate 比較 1～4 條路線，每條最多 12 步。每題最多推演 2 次，接著補選或修正付款另外算，最多 4 次；請求格式不對會退回並說明原因，不算推演次數，但最多退回 2 次。
一般比較用扁平陣列，每項是獨立的首步，工具會自行結算，不用加 pass。只有想測連續步驟或特定對手反應才用進階格式：每條路線一個內層陣列，第一步 kind=priority，後續依序填 kind 和該題欄位。兩種格式不可混用。中間會問什麼不用全部猜中：下一步跟引擎問的不同時，路線停在那裡回 needs_choice，stopped 寫明第幾步、現在要決定什麼，你再接著補選。
想看戰鬥結果就寫 attack，例如 [[{"kind":"priority","action":"pass","pay":[]},{"kind":"attack","attacks":[{"attacker":45,"defender":"p1"}]}]]。攻擊前後沒寫到的時機自動讓過，一直打到戰鬥傷害結算。
推演和實戰一樣，每一步都要自己填 pay，免費填 []。不能省略付款讓引擎代付。推演時外層的 action、notes 不會生效。預設雙方讓過堆疊上的回應，對手的阻擋、犧牲等選擇由 Forge AI 代選，實戰不一定一樣。未知手牌和牌庫重新假設，不能當作實戰資訊。
收到結果後，在 reason 比較成功路線的生命、場面與剩餘資源，說明哪個差異影響選擇。resolved 表示到達下一個空堆疊優先權。needs_choice 表示尚待你補選。下一次可以只補缺少的選擇，不要重跑已成功路線。simulate 的 resume 填路線的 line_id 和該題欄位，例如 [{"resume":2,"arrange":[{"id":31,"to":"top"}]}] 表示路線 2 占卜留頂。illegal、not_played 會附 error：code 是錯誤種類，field 是要改的欄位，missing 是還欠的費用，step 是路線的第幾步。只有一步而且 field 是 pay 的路線，可用 [{"repair":1,"pay":["37:R","5:R"]}] 重新指定路線 1 全部來源。請用本題結果裡的 line_id。其他未完成狀態不能當作成功。
不需推演或已決定時，simulate 填 []，依原題的合法動作回答。推演後的動作編號只適用於該步。
"""


def response_context(req: dict, seen: list[str], *, risk=True, factors=None) -> str:
    from .opponent import advice
    from .tactics import RESPONSES

    state = req["state"]
    opp = state.get("opponent", {})
    untapped = [c.get("name") or "未知" for c in state.get("battlefield", {}).get("opponent", []) if not c.get("tapped")]
    catalog = "；".join(f"{group}：{'、'.join(cards)}" for group, cards in RESPONSES.items())
    return f"""
先從公開資訊推估回應風險，再決定要不要用 simulate 比較。對手手牌 {opp.get('hand_count', '未知')} 張。
對手曾公開的牌（不表示還在手上）：{'、'.join(seen) or '無'}。未橫置的永久物（不一定能產費）：{'、'.join(untapped) or '無'}。
{advice(req, seen, factors) if risk else ''}
根據可用顏色、費用、戰鬥和目標，挑合理的假設。重要動作可同時測對手讓過、回應，以及另一種打法。理由中區分證據和猜測，不要虛構機率。
在 priority 後面緊接一步 kind=response，action 填下列英文牌名，pay 寫對手如何付款（只用公開的對手戰場牌 id 和顏色，例如 ["42:U","43:U"]），targets 填一組一個目標。反擊堆疊頂用 [["s1"]]，移除或強化生物填戰場 id。對手在下一個優先權嘗試，之後雙方讓過。
可假設的牌（工具清單，不代表對手持有）：{catalog}。
response_unavailable 表示假設在該時機無法施放，no_slot 表示沒有未知手牌位置。成功或失敗都不能推論對手實際持牌。推演中出現的牌不要當成實戰觀察寫進筆記。
Lightning Bolt 不能反擊咒語，不可指向 s1。若只比較自己的打法，直接列出不同首步即可。
{{1}}{{R}} 要付兩份法術力，{{R}} 只付一份。範例的編號是假設值，依目前可用來源逐項填寫，不能重複同一塊地。
現在選 intent，先評估兩種打法的機會成本。例：
上地無爭議 → {{"intent":"play","reason":"上地後能展開，沒有順序風險","simulate":[],"notes":"保留紅色來源","action":"a3","pay":[],"modes":[],"x":0,"targets":[]}}
燒掉阻擋者或打臉可能改變斬殺 → {{"intent":"compare","reason":"比較解場與直傷後的生命差","simulate":[{{"action":"a2","pay":["11:R"],"modes":[],"x":0,"targets":[["70"]]}},{{"action":"a2","pay":["11:R"],"modes":[],"x":0,"targets":[["p1"]]}}],"notes":"","action":"pass","pay":[],"modes":[],"x":0,"targets":[]}}
以當前盤面與合法編號為準。若已看到推演結果，請用 play 提交你比較後的選擇，除非還有關鍵問題值得再測。
"""


TACTICAL_FINAL = "推演或格式修正的次數已用完。現在只回答原本的實戰決策。"
TACTICAL_PROBLEMS = "以下推演請求沒有執行，請依 code、field、message 修正："
TACTICAL_RESULT = "以下為假設推演，請比較各條路線，不要將假設當成已發生的事。"
# 每題的額度（見 Backend.decide_with_tools）：送新路線去 Forge 推演的次數、格式不對沒有執行就退回的次數、接續路線的次數。
# 改了要一起改 TACTICAL_RULES 的文字（測試會檢查）
MAX_SIMULATIONS = 2
MAX_FORMAT_FIXES = 2
MAX_CONTINUATIONS = 4  # 只有 resume／repair 的請求：接著走已經推演過的路線，不佔 MAX_SIMULATIONS


def budget_line(simulations: int, fixes: int, continuations: int = MAX_CONTINUATIONS) -> str:
    return f"\n本題推演還剩 {simulations} 次，格式修正還剩 {fixes} 次，補選或修正付款還剩 {continuations} 次。"


def _step_schema(fields: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _fields(names) -> dict[str, Any]:
    return {k: ANSWER_SCHEMA["properties"][k] for k in names}


def answer_fields(kind: str) -> tuple[str, ...]:
    """模型在這種決策要填的欄位（protocol.py）。引擎收到的欄位是 ANSWER_FIELDS。"""
    return model_fields(kind, ANSWER_FIELDS.get(kind, ()))


def _answer_part(kind: str, req: dict | None = None) -> dict[str, Any]:
    """這種決策的欄位 schema。給 req 時，排列類收緊成這一題的候選和張數。"""
    if kind in ARRANGE:
        return {"arrange": arrange_schema(kind, candidate_ids(req) if req else None)}
    return _fields(ANSWER_FIELDS[kind])


# 每一題的最小答案格式：reason、notes 加上這種決策的欄位，全部必填
ANSWER_SCHEMAS = {kind: _step_schema({**_fields(("reason", "notes")), **_answer_part(kind)}) for kind in ANSWER_FIELDS}


def answer_schema(kind: str, req: dict | None = None) -> dict[str, Any]:
    """這一題的答案格式。不認得的題型用完整的 ANSWER_SCHEMA。

    給 req 時依這一題的候選收緊，不給就是同一種題型都一樣的版本（見 protocol.py）。"""
    if req and kind in ARRANGE:
        return _step_schema({**_fields(("reason", "notes")), **_answer_part(kind, req)})
    return ANSWER_SCHEMAS.get(kind, ANSWER_SCHEMA)


def _kind_step(kind: str, fields: dict[str, Any]) -> dict[str, Any]:
    return _step_schema({"kind": {"type": "string", "enum": [kind]}, **fields})


# 進階格式的每一步依 kind 分開，只帶那種決策的欄位。調度不會出現在推演裡。假設回應是 action、targets、pay。
_STEP = {"anyOf": [_kind_step(kind, _answer_part(kind)) for kind in ANSWER_FIELDS if kind not in ("mulligan", "tuck")]
         + [_kind_step("response", _fields(("action", "targets", "pay")))]}
_MULTISTEP = {"type": "array", "items": {"type": "array", "items": _STEP}}
_OPENING = _step_schema(_fields(ANSWER_FIELDS["priority"]))
_SIMULATE = {"anyOf": [{"type": "array", "items": _OPENING}, _MULTISTEP]}
_TACTICAL_FIELDS = {"intent": {"type": "string", "enum": ["play", "compare"]},
                    "reason": {"type": "string", "minLength": 1, "maxLength": 120},
                    "simulate": _SIMULATE, "notes": {"type": "string", "maxLength": 160},
                    **{k: ANSWER_SCHEMA["properties"][k] for k in ANSWER_FIELDS["priority"]}}
TACTICAL_SCHEMA = _step_schema(_TACTICAL_FIELDS)


def preview_options(req: dict) -> str:
    """只列公開的首步資料，不替模型指定打法或來源。"""
    lines = []
    for action in req.get("actions", []):
        cost = action.get("cost") or ""
        if re.fullmatch(r"(?:\{(?:[0-9]+|[WUBRGC])\})+", cost):
            amount = sum(int(x) if x.isdigit() else 1 for x in re.findall(r"\{([^}]+)\}", cost))
            lines.append(f"{action['id']} {cost} 共 {amount} 點")
    return ("\n推演首步基礎費用（每個來源只產一點時要列足，實際增減以引擎為準）：" +
            "、".join(lines)) if lines else ""


def continuation(row: dict) -> tuple[str, tuple]:
    """推演結果可以怎麼接續：待補選的接 resume，只有一步而且是付款錯誤的用 repair 重填 pay。

    第 22 版以前的結果用 payment 字串表示付款錯誤，第 23 版起是 error 物件（errors.py），兩種都認得。"""
    if row.get("status") == "needs_choice" and row.get("kind") in ANSWER_FIELDS:
        return "resume", answer_fields(row["kind"])
    error = row.get("error")
    payment = row.get("payment") or (isinstance(error, dict) and error.get("field") == "pay"
                                     and len(row.get("line") or ()) == 1)
    if row.get("status") in ("illegal", "not_played") and payment:
        return "repair", ("pay",)
    return "", ()


FOLLOWUP_RULES = "\n補選或修正付款：直接 play 或選 compare。若要補完，simulate 每項第一個欄位使用 resume 或 repair，數值為要延續的 line_id。新的打法則用巢狀陣列。禁止把未結算的結果當作成功。"


def followup_schema(base: dict, history: list, pending: dict[int, dict] | None = None, new_lines: bool = True) -> dict:
    """有路線待補選或付款錯誤時的 schema。pending 是路線編號 → 待補選的那一題，給了就依那一題的候選收緊。

    new_lines 是 False 時推演次數已用完，只能接續原有的路線。"""
    variants = []
    for number, row in enumerate(history, 1):
        key, _ = continuation(row)
        if key:
            part = _answer_part(row["kind"], (pending or {}).get(number)) if key == "resume" else _fields(("pay",))
            variants.append(_step_schema({key: {"type": "integer", "enum": [number]}, **part}))
    if not variants:
        return base
    _, nested = base["properties"]["simulate"]["anyOf"]
    choices = {"anyOf": variants}
    more = {"type": "array", "items": choices}
    return _step_schema({**base["properties"], "simulate": {"anyOf": [more, nested]} if new_lines else more})


def tactical_schema(req: dict) -> dict:
    """只約束當前首步。後續盤面或假設回應有不同的來源與行動。"""
    sources = req.get("mana_sources") or []
    if not sources or any(not m.get("colors") for m in sources):
        return TACTICAL_SCHEMA
    choices = [f"{m['id']}:{c}" for m in sources for c in m["colors"]]
    you = req.get("state", {}).get("you", {})
    pool = you.get("mana_pool_colors") or ("WUBRGC" if you.get("mana_pool") else "")
    # 保留生命與池內支付，費用是否正確由 Forge 驗證。
    choices.extend(f"pool:{c}" for c in pool)
    pay = {"type": "array", "items": {"type": "string", "enum": list(dict.fromkeys([*choices, "life"]))}}
    opening = _step_schema({**_OPENING["properties"], "pay": pay})
    simulate = {"anyOf": [{"type": "array", "items": opening}, _MULTISTEP]}
    return _step_schema({**_TACTICAL_FIELDS, "simulate": simulate})



def recorded_version(data: dict | None) -> str:
    """紀錄（駕駛設定、rollout.json）裡的 prompt 格式版本；沒有這個欄位的舊紀錄是第 1 版。"""
    return (data or {}).get("prompt_version") or FIRST_VERSION


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def answer_problem(kind: str, data: dict) -> str | None:
    """檢查回答欄位的型別（跟 ANSWER_SCHEMA 一致）；沒問題回傳 None。

    Claude／Ollama 有 JSON schema 擋著，但輸出被截斷或模型不照 schema 時還是可能型別錯：型別錯的答案
    會讓 Java 端解析失敗，或讓 Gson 把 keep: 1 讀成 false。
    """
    if kind in ARRANGE and "arrange" in data:
        return arrange_problem(kind, data["arrange"])
    if kind == "mulligan":
        if not isinstance(data.get("keep"), bool):
            return "keep 要是 true 或 false"
    elif kind in ("tuck", "search", "discard", "sacrifice", "scry", "surveil", "effect", "order"):
        for field in ANSWER_FIELDS[kind]:
            cards = data.get(field)
            if not isinstance(cards, list) or not all(_is_int(c) for c in cards):
                return f"{field} 要是整數陣列，例如 [12, 15]"
    elif kind == "trigger":
        if not isinstance(data.get("accept"), bool):
            return "accept 要是 true 或 false"
    elif kind == "number":
        if not _is_int(data.get("x")):
            return "x 要是整數"
    elif kind == "name":
        if not isinstance(data.get("action"), str) or not data["action"].strip():
            return "action 要寫英文完整牌名"
    elif kind == "combat_damage":
        damage = data.get("damage")
        if not isinstance(damage, list) or not all(_is_int(i) and i >= 0 for i in damage):
            return "damage 要是非負整數陣列"
    elif kind in ("priority", "trigger_choices", "effect_options", "trigger_order"):
        if kind == "priority" and not isinstance(data.get("action"), str):
            return "action 要是字串，例如 \"a1\" 或 \"pass\""
        pay = data.get("pay", [])
        if not (isinstance(pay, list) and all(isinstance(i, str) and PAY_ITEM.fullmatch(i.strip()) for i in pay)):
            return "pay 的每一項要寫成「牌的 id:顏色」「pool:顏色」或「life」，例如 [\"12:U\", \"13:R\"]"
        modes = data.get("modes")
        if kind in ("effect_options", "trigger_order") and modes is None:
            return "缺少 modes"
        if modes is not None and not (isinstance(modes, list) and all(_is_int(m) for m in modes)):
            return "modes 要是整數陣列（模式的編號），例如 [0] 或 []"
        if data.get("x") is not None and not _is_int(data["x"]):
            return "x 要是整數"
        targets = data.get("targets")
        ref = lambda r: isinstance(r, str) or _is_int(r)  # noqa: E731
        # Java 端會把單一值的欄位包成陣列，所以 [45] 跟 [[45]] 都收
        if targets is not None and not (
                isinstance(targets, list)
                and all(ref(slot) or isinstance(slot, list) and all(ref(r) for r in slot) for slot in targets)):
            return "targets 要是陣列的陣列（每個目標欄位一個陣列），例如 [[\"45\"]] 或 []"
    elif kind == "attack":
        attacks = data.get("attacks")
        if not isinstance(attacks, list) or not all(
                isinstance(a, dict) and _is_int(a.get("attacker"))
                # 攻擊鵬洛客時 can_attack 給的是整數 id，Java 端整數和字串都收
                and (isinstance(a.get("defender", ""), str) or _is_int(a["defender"])) for a in attacks):
            return "attacks 要是陣列，每項像 {\"attacker\": 12, \"defender\": \"p1\"}"
    elif kind == "block":
        blocks = data.get("blocks")
        if not isinstance(blocks, list) or not all(
                isinstance(b, dict) and _is_int(b.get("blocker")) and _is_int(b.get("attacker")) for b in blocks):
            return "blocks 要是陣列，每項像 {\"blocker\": 20, \"attacker\": 12}"
    return None


# 輸出被截斷時，後端回報的原因都用這個開頭（format_retry 靠它換說法）
TRUNCATED = "輸出被截斷"


def format_retry(problem: str) -> str:
    """答案不符合格式、沒有送進引擎時，接在同一題後面的說明。只看 problem 組得出來，重組 prompt 時用得到。"""
    how = ("上一次還沒寫完就到了長度上限。這次想短一點、reason 只寫一句，把 JSON 完整寫出來。" if problem.startswith(TRUNCATED)
           else "請重新回答這一題：只輸出一個 JSON 物件，「這次要填的欄位」每個都要有，型別要對。")
    return f"\n上一次的回答格式不對，沒有送進引擎：{problem}\n{how}"


# 中日文大約一個字 0.75 token，英文和數字大約 3.2 個字元一個 token（拿實際的小抄、系統提示、牌表量過，差 7% 以內）
def _tokens(text: str) -> float:
    ascii_ = sum(ord(c) < 128 for c in text)
    return (len(text) - ascii_) * 0.75 + ascii_ / 3.2


def estimate_tokens(text: str) -> int:
    return round(_tokens(text))


def fit_text(text: str, tokens: int) -> str:
    """太長時從後面整行刪到放得下，最後註明略過幾個字；放得下就原樣回傳。"""
    text = (text or "").strip()
    if estimate_tokens(text) <= tokens:
        return text

    def note(n: int) -> str:
        return f"（後面還有 {n} 個字，這個模型的 context 放不下，略過）"

    room = tokens - estimate_tokens(note(len(text)))
    kept, used = [], 0.0
    for line in text.split("\n"):
        cost = _tokens(line + "\n")
        if used + cost > room:
            if not kept:  # 第一行就放不下（整段沒換行）：只能從中間切
                n = len(line)
                while n > 0 and estimate_tokens(line[:n]) > room:
                    n = int(n * 0.9)
                kept = [line[:n]]
            break
        kept.append(line)
        used += cost
    body = "\n".join(kept).rstrip()
    return f"{body}\n{note(len(text) - len(body))}".strip()


def system_prompt(instructions: str = "", notes: str = "") -> str:
    """固定的系統提示，加上使用者在設定頁填的附加打牌指示、這副牌的賽前筆記（小抄，見 cheatsheet.py）。"""
    text = SYSTEM_PROMPT
    if extra := (instructions or "").strip():
        text += "\n\n使用者給你的附加打牌指示（跟上面的回答格式衝突時，以回答格式為準）：\n" + extra
    if notes := (notes or "").strip():
        text += "\n\n你的賽前筆記（只是參考，不是固定打法；能不能做、划不划算，以每一題的盤面和合法動作為準）：\n" + notes
    return text


def _players(hello: dict) -> tuple[dict, dict | None]:
    """開局訊息裡的（自己, 對手）。"""
    players = hello["players"]
    seat = hello.get("seat")
    if seat is None:
        seat = next(i for i, p in enumerate(players) if p["pilot"] == "agent")
    return players[seat], next((p for i, p in enumerate(players) if i != seat), None)


def opponent_name(hello: dict) -> str | None:
    """對手的玩家名稱，例如「Ai(2)-Azorius Control」：前面是誰在操作、後面是牌組名稱，所以藏對手資訊時要整個換掉。"""
    opp = _players(hello)[1]
    return opp["name"] if opp else None


def hide_name(text: str, name: str) -> str:
    """把對手的玩家名稱換成「對手」。事件紀錄、目標候選、堆疊敘述都是 Java 組好的文字，裡面會有這個名稱；
    目標候選原本是「對手（名稱，生命 20）」，換成「對手（生命 20）」。"""
    return text.replace(f"對手（{name}，", "對手（").replace(name, "對手")


def deck_block(hello: dict, hide_opponent: bool = False) -> str:
    """雙方是誰、自己的牌表。對手的身分（Forge AI 還是另一個 LLM）只寫在這裡。"""
    me, opp = _players(hello)
    lines = [f"你是 {me['ref']}（{me['name']}），牌組：{me['deck']}。"]
    if opp and hide_opponent:
        lines.append(f"對手是 {opp['ref']}，牌組未知。")
    elif opp:
        who = "另一個 AI agent" if opp.get("pilot") == "agent" else "Forge 內建 AI"
        lines.append(f"對手是 {opp['ref']}（{opp['name']}，由{who}操作），牌組名稱：{opp['deck']}（內容未知）。")
    lines.append("")
    lines.append("你的主牌（張數、名稱、費用、類別、規則敘述）：")
    for c in sorted(hello.get("deck", []), key=lambda c: (c.get("type", "").startswith("Basic"), c["name"])):
        text = (c.get("text") or "").replace("\n", " / ")
        lines.append(f"- {c['count']} {c['name']} {c.get('cost', '')} — {c.get('type', '')} — {text}")
    return "\n".join(lines)


_STATUS = {"monstrous": "已成巨", "renowned": "已揚名", "saddled": "已備鞍", "suspected": "有嫌疑", "solved": "已破案",
           "prepared": "已備妥", "goaded": "被激將", "detained": "被扣留", "ring_bearer": "持戒人"}
_MARKS = {"citys_blessing": "有城市祝福", "monarch": "是君主", "initiative": "有先機"}


def _card(c: dict) -> str:
    if c.get("face_down") and not c.get("name"):
        s = f"[{c['id']}] （面朝下的牌）"
    else:
        s = f"[{c['id']}] {c.get('name')}"
        if c.get("face_down"):
            s += "（面朝下）"
    if "power" in c:
        s += f" {c['power']}/{c['toughness']}"
    tags = []
    if c.get("tapped"):
        tags.append("橫置")
    if c.get("sick"):
        tags.append("召喚失調")
    if c.get("damage"):
        tags.append(f"已受 {c['damage']} 點傷害")
    if "loyalty" in c:
        tags.append(f"忠誠 {c['loyalty']}")
    if c.get("token"):
        tags.append("衍生物")
    if c.get("counters"):
        tags.append("指示物 " + "、".join(f"{k}×{v}" for k, v in c["counters"].items()))
    if c.get("class_level"):
        tags.append(f"職業等級 {c['class_level']}")
    if c.get("gained"):
        tags.append("現在還有 " + "、".join(c["gained"]))
    if c.get("lost"):
        tags.append("失去了 " + "、".join(c["lost"]))
    if c.get("chosen"):
        tags.append("選了 " + "、".join(c["chosen"]))
    tags += [_STATUS.get(s, s) for s in c.get("status") or []]
    if c.get("text_as"):
        tags.append(f"規則敘述跟同名牌不同，看「{c['text_as']}」")
    if c.get("attached_to") is not None:
        tags.append(f"貼附於 [{c['attached_to']}]")
    if c.get("owner"):
        tags.append("擁有者是對手" if c["owner"] == "opponent" else "擁有者是你")
    if tags:
        s += "（" + "，".join(tags) + "）"
    return s


def _cards(title: str, cards: list[dict], empty: str = "無") -> list[str]:
    if not cards:
        return [f"{title}：{empty}"]
    return [f"{title}："] + [f"  - {_card(c)}" for c in cards]


def _speed(p: dict) -> str:
    """速度（Start your engines!）：1～4，沒有就不寫。"""
    n = p.get("speed")
    return f"，速度 {n}{'（最高）' if n >= 4 else ''}" if n else ""


def _extras(p: dict) -> str:
    """玩家身上的指示物（能量等）和城市祝福、君主、先機，沒有就不寫。"""
    counters = "".join(f"，{k} 指示物 {n} 個" for k, n in (p.get("counters") or {}).items())
    return counters + "".join(f"，{_MARKS.get(m, m)}" for m in p.get("marks") or [])


def _emblems(title: str, p: dict) -> list[str]:
    return [f"{title}：{e['name']} — " + e["text"].replace("\n", " / ") for e in p.get("emblems") or []]


def _blockers(a: dict) -> str:
    """攻擊者被誰擋。阻擋者死了它還是被阻擋；blocked 是 None 表示還沒宣告阻擋。舊紀錄沒有 blocked，照舊只看清單。"""
    if a.get("blockers"):
        return "、".join(f"[{b}]" for b in a["blockers"])
    if a.get("blocked"):
        return "已不在戰鬥中，但仍算被阻擋（沒有踐踏就打不到攻擊對象）"
    return "還沒宣告" if a.get("blocked", False) is None else "沒有被阻擋"


def render_state(state: dict) -> list[str]:
    out: list[str] = []
    you, opp = state.get("you", {}), state.get("opponent", {})
    out.append(f"你（{you.get('ref')}）：生命 {you.get('life')}"
               + (f"，毒性 {you['poison']}" if you.get("poison") else "") + _speed(you) + _extras(you)
               + f"，牌庫 {you.get('library')} 張，本回合已上地 {you.get('lands_played_this_turn', 0)} 次"
               + (f"（最多 {you['land_plays']} 次）" if "land_plays" in you else "")
               + (f"，法術力池 {you.get('mana_pool_colors') or you['mana_pool']}" if you.get("mana_pool") else ""))
    out += _emblems("你的徽記", you)
    out += _cards("你的手牌", you.get("hand", []))
    out += _cards("你的戰場", state.get("battlefield", {}).get("you", []))
    out += _cards("你的墳墓場", you.get("graveyard", []))
    if you.get("exile"):
        out += _cards("你的放逐區", you["exile"])
    out.append("")
    if opp:
        out.append(f"對手（{opp.get('ref')}）：生命 {opp.get('life')}"
                   + (f"，毒性 {opp['poison']}" if opp.get("poison") else "") + _speed(opp) + _extras(opp)
                   + f"，手牌 {opp.get('hand_count')} 張，牌庫 {opp.get('library')} 張")
        out += _emblems("對手的徽記", opp)
        if opp.get("revealed_hand"):
            out += _cards("對手已公開的手牌", opp["revealed_hand"])
        out += _cards("對手的戰場", state.get("battlefield", {}).get("opponent", []))
        out += _cards("對手的墳墓場", opp.get("graveyard", []))
        if opp.get("exile"):
            out += _cards("對手的放逐區", opp["exile"])
        out.append("")
    if state.get("spells_cast_this_turn"):
        out.append(f"這回合雙方一共施放了 {state['spells_cast_this_turn']} 個咒語")
    if "day" in state:
        out.append("現在是白天" if state["day"] else "現在是黑夜")
    stack = state.get("stack", [])
    if stack:
        out.append("堆疊（第一個最先結算）：")
        for s in stack:
            who = "你" if s.get("controller") == "you" else "對手"
            out.append(f"  - [{s.get('source')}] {s.get('name') or '?'}（{who}）：{s.get('text')}")
    else:
        out.append("堆疊：空")
    if state.get("combat"):
        out.append("戰鬥：")
        for a in state["combat"]:
            out.append(f"  - [{a['attacker']}] 攻擊 {a.get('defender')}，阻擋者：{_blockers(a)}")
    return out


def _mana_sources(req: dict) -> list[str]:
    if not req.get("mana_sources"):
        return []
    sources = []
    for m in req["mana_sources"]:
        items = " 或 ".join(f'"{m["id"]}:{c}"' for c in m["colors"] or "")
        if together := m.get("together"):
            items += f"（一次同時產 {''.join(f'{{{c}}}' for c in together)}，寫哪一色都一樣，只寫一次）"
        if amounts := m.get("amounts"):
            items += "（" + "、".join(f"{c} 一次產 {n} 點" for c, n in amounts.items()) + "，只寫一次）"
        if bonus := m.get("bonus"):
            items += f"（用在符合限制的地方時 {bonus['color']} 一次最多產 {bonus['amount']} 點，照樣只寫一次：{bonus['text']}）"
        limit = m.get("limit")
        if limit:
            chosen = f"，選的類別是 {limit['chosen']}" if limit.get("chosen") else ""
            items += f"（{'、'.join(limit['colors'])} 有限制{chosen}：{limit['text']}）"
        sources.append(f"{m['name']} {items or '?'}" + ("（已橫置）" if m["tapped"] else ""))
    pool = req.get("state", {}).get("you", {}).get("mana_pool_colors")
    return ["法術力來源（pay 每個來源只選一項，直接複製 id:顏色，不加方括號）：" + "、".join(sources),
            "池內已有：" + ("、".join(f"pool:{c}" for c in pool) if pool else "空，不能使用 pool")]


def _span(low: int, high: int) -> str:
    return f"{low}" if low == high else f"{low}～{high}"


def _values(xs: list[int]) -> str:
    """X 可以選的值：連續的寫成範圍，有跳過的一個一個列。"""
    return _span(xs[0], xs[-1]) if xs[-1] - xs[0] == len(xs) - 1 else "、".join(map(str, xs))


def _targets(targets: list[dict], name: str, text: str, indent: str) -> list[str]:
    """一個動作（或一個模式）的每組目標。"""
    out = []
    for t in targets:
        rule = f"選 {_span(t['min'], t['max'])} 個"
        if t.get("divide"):
            rule += f"，分配 {t['divide']} 點"
        if t.get("depends_on_x"):
            rule += "，X 選小一點時會變少"
        purpose = (t.get("for") or "").replace("CARDNAME", name)
        if len(targets) > 1 and purpose and purpose not in text:
            rule += f"，{purpose}"
        cands = "；".join(f"{c['ref']} = {c['text']}" + (f"（X 要選 {_values(c['x'])}）" if c.get("x") else "")
                         for c in t["candidates"])
        out.append(f"{indent}目標組 {t['slot']}（{rule}）：{cands}")
    return out


def _modes(modes: dict, name: str) -> list[str]:
    options = modes["options"]
    if any(o.get("pawprints") for o in options):
        rule = f"{{P}} 總共最多 {modes['max']} 個"
    else:
        rule = f"選 {_span(modes['min'], modes['max'])} 個"
    out = [f"    模式（{rule}{'，同一個可以重複選' if modes.get('repeat') else ''}）："]
    for o in options:
        cost = f"（加付 {o['cost']}）" if o.get("cost") else f"（{{P}} {o['pawprints']} 個）" if o.get("pawprints") else ""
        out.append(f"    - 模式 {o['mode']}{cost}：{o['text']}")
        out += _targets(o.get("targets", []), name, o["text"], "        ")
    return out


def render_actions(req: dict) -> list[str]:
    kind = req["kind"]
    out: list[str] = []
    if kind == "priority":
        out += _mana_sources(req)
        for a in req.get("actions", []):
            if a["id"] == "pass":
                out.append(f"- pass：{a['text']}")
                continue
            kinds = {"land": "上地", "spell": "施放", "ability": "起動"}
            s = f"- {a['id']}：{kinds.get(a['kind'], a['kind'])} [{a['card']}] {a['name']}"
            if a.get("cost"):
                s += f"，費用 {a['cost']}"
            if a.get("from") and a["from"] not in ("Hand", "Battlefield"):
                s += f"（從 {a['from']}）"
            s += f" — {a['text']}"
            if a.get("forge_decides_details"):
                s += "（Forge 決定細節）"
            if a.get("targets_chosen_by_opponent"):
                s += "（目標由對手選）"
            out.append(s)
            if a.get("x") is not None:
                out.append(f"    X 可以選：{_values(a['x'])}")
            if a.get("modes"):
                out += _modes(a["modes"], a["name"])
            out += _targets(a.get("targets", []), a["name"], a["text"], "    ")
    elif kind == "combat_damage":
        out.append(f"{req['source']} 共 {req['total']} 點，依下列順序回答 damage。")
        for c in req["recipients"]:
            rule = "防守方" if c.get("defender") else f"致命 {c['lethal']}"
            if c.get("requires_lethal"):
                rule += "，前面須先致命"
            out.append(f"  - [{c['ref']}] {c['text']}（{rule}）")
    elif kind == "trigger_order":
        out += [req.get("prompt") or "",
                f"共 {len(candidate_ids(req))} 個，arrange 依入堆疊的順序每個列一項，最後列的最先結算。"]
        # 方括號只留給這一題的編號，說明文字裡的牌換個寫法，才不會有兩種 id
        out += [f"  - [{o['mode']}] " + re.sub(r"\[(\d+)\]", lambda m: f"牌 {m[1]}", o["text"]) for o in req["modes"]["options"]]
    elif kind in ("trigger_choices", "effect_options"):
        source = req.get("source") or ""
        text = req.get("prompt") or ""
        out.append(f"{source} {text}".strip())
        if req.get("x") is not None:
            out.append(f"    X 可以選：{_values(req['x'])}")
        if req.get("modes"):
            out += _modes(req["modes"], source)
        out += _targets(req.get("targets", []), source, text, "    ")
        if req.get("pay_cost"):
            out += _mana_sources(req)
            if kind == "effect_options":
                out.append(f"選「支付」就在 pay 寫怎麼付 {req['pay_cost']}，寫法跟出牌一樣。")
            else:
                each = "每次" if req.get("x") is not None else ""
                out.append(f"{each}要付 {req['pay_cost']}：在 pay 寫怎麼付，寫法跟出牌一樣。")
    elif kind in ("search", "discard", "sacrifice", "scry", "trigger", "surveil", "effect", "order"):
        if req.get("source"):
            out.append(f"來源：{req['source']}")
        if req.get("prompt"):
            out.append(req["prompt"])
        if kind == "trigger":
            out.append("是否接受？回答 accept。")
        elif kind == "surveil":
            out.append(f"共 {len(candidate_ids(req))} 張，arrange 每張列一項：to 填 top 留在牌庫頂（先列的先抽到），填 graveyard 放進墳墓場。")
        elif kind == "order":
            out.append(f"共 {len(candidate_ids(req))} 張，arrange 按順序每張列一項。")
        elif kind == "scry":
            out.append(f"共 {len(candidate_ids(req))} 張，arrange 每張列一項：to 填 top 留在牌庫頂（先列的先抽到），填 bottom 放到牌庫底（從上到下）。")
        else:
            out.append(f"從候選選 {req['min']}～{req['max']} 張，回答 cards。")
            if req.get("optional"):
                out.append("也可以取消，回答空陣列。")
            if req.get("instead_one"):
                out.append(f"也可以只選其中一張：{req['instead_one']}")
        out += [f"  - {_brief(c)}" for c in req.get("candidates", [])]
    elif kind == "number":
        out.append(f"{req.get('source') or ''} {req.get('prompt') or ''}".strip())
        out.append(f"回答 x：{_span(req['min'], req['max'])} 的整數。")
    elif kind == "name":
        out.append(f"{req.get('source') or ''} {req.get('prompt') or ''}".strip())
        if req.get("seen"):
            out.append("這局看過、符合條件的牌：" + "、".join(req["seen"]))
        out.append("回答 action：英文完整牌名，不限上面列的。")
    elif kind == "mulligan":
        play = "先手" if req.get("on_play") else "後手"
        out.append(f"你是{play}。手牌：")
        out += [f"  - {_brief(c)}" for c in req.get("hand", [])]
        n = req.get("cards_to_bottom_if_keep", 0)
        if n:
            out.append(f"如果留下，之後要選 {n} 張放到牌庫底。")
        out.append("回答 keep：true（留下）或 false（重洗）。")
    elif kind == "tuck":
        out.append(f"從手牌選剛好 {req['count']} 張放到牌庫底：")
        out += [f"  - {_brief(c)}" for c in req.get("hand", [])]
    elif kind == "attack":
        out.append("可以攻擊的生物（can_attack 是可攻擊的對象）：")
        for c in req.get("attackers", []):
            out.append(f"  - {_brief(c)}，可攻擊：{', '.join(str(d) for d in c.get('can_attack', []))}")
        out.append("可攻擊的對象：" + "；".join(f"{d['ref']} = {d['text']}" for d in req.get("defenders", [])))
    elif kind == "block":
        out.append("攻擊中的生物：")
        for c in req.get("attackers", []):
            out.append(f"  - {_brief(c)}，攻擊 {c.get('attacking')}")
        out.append("可以阻擋的生物（can_block 是可以擋的攻擊者）：")
        for c in req.get("blockers", []):
            out.append(f"  - {_brief(c)}，可擋：{', '.join(f'[{a}]' for a in c.get('can_block', []))}")
    return out


def _brief(c: dict) -> str:
    s = f"[{c['id']}] {c['name']}"
    if c.get("pt"):
        s += f" {c['pt']}"
    if c.get("must_attack"):
        s += "（必須攻擊）"
    return s


def render_card_texts(texts: dict[str, dict], known: set[str]) -> list[str]:
    extra = {n: t for n, t in texts.items() if n not in known}
    if not extra:
        return []
    out = ["其他牌的規則敘述（不在你牌組裡的牌）："]
    for name, t in extra.items():
        text = re.sub(r"\s*\n\s*", " / ", t.get("text") or "")
        pt = f" {t['pt']}" if t.get("pt") else ""
        out.append(f"- {name} {t.get('cost', '')} — {t.get('type', '')}{pt} — {text}")
    return out


def render_request(req: dict, notes: str, known: set[str], hidden_name: str | None = None) -> str:
    """一題的 prompt。hidden_name 是要藏起來的對手玩家名稱（見 hide_name）；對整段文字換，筆記和錯誤訊息裡的也蓋得到。"""
    state = req.get("state", {})
    phase = PHASES.get(state.get("phase") or "", state.get("phase") or "")
    if not state.get("turn"):
        when = "開局（還沒開始第 1 回合）"
    else:
        active = "你的回合" if state.get("active") == "you" else "對手的回合"
        when = f"第 {state.get('turn')} 回合（{active}），{phase}"
    lines = [f"# 決策：{KINDS.get(req['kind'], req['kind'])}", when, ""]
    if req.get("error"):
        # type、id 是橋接訊息的欄位（id 是題號），不是模型填的
        previous = {k: v for k, v in (req.get("previous") or {}).items() if k not in ("type", "id")}
        lines += ["## 你上一次的回答被引擎拒絕",
                  f"錯誤：{json.dumps(explain(req), ensure_ascii=False)}",
                  f"原因：{req['error']}",
                  f"上一次的回答：{json.dumps(from_engine(req['kind'], previous), ensure_ascii=False)}",
                  "請改正後重新回答。", ""]
    lines += ["## 你的筆記", notes or "（沒有）", ""]
    recent = req.get("recent") or []
    if recent:
        lines += ["## 上次決策之後發生的事"] + [f"- {r}" for r in recent] + [""]
    lines += ["## 盤面"] + render_state(state) + [""]
    texts = render_card_texts(req.get("card_texts") or {}, known)
    if texts:
        lines += texts + [""]
    lines += ["## 這次的選項"] + render_actions(req) + [""]
    fields = "、".join(answer_fields(req["kind"]))
    lines.append(f"這次要填的欄位：reason、notes、{fields}。")
    text = "\n".join(lines)
    return hide_name(text, hidden_name) if hidden_name else text
