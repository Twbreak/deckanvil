"""prompt 格式版本（B6）：改了 prompt 文字卻沒升版，這裡會失敗。

拿固定的範例開局和請求組出系統提示和 prompt，加上答案格式，跟 tests/golden/prompt-N.txt（N 是版本）逐字比對。
改 prompt.py 的文字時：

1. schemas.PROMPT 的版本號加一，docs/formats.md 的變更紀錄加一列（test_schemas.py 會檢查）；
2. 執行 ``uv run python tests/test_prompt_version.py``，寫出新版的標準輸出。

舊版的標準輸出留著，不要改：它就是那一版模型看到的文字。加了新的文字（例如新的決策種類）時，這裡的範例也要
加一題，test_samples_cover_every_text 會檢查。
"""

from __future__ import annotations

import ast
import copy
import json
import warnings
from pathlib import Path

import pytest

from deckanvil import schemas
from deckanvil.pilot import prompt, records
from deckanvil.pilot.errors import classify
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from featuremark import feature

GOLDEN = Path(__file__).parent / "golden"


def golden_path(version: str = prompt.VERSION) -> Path:
    return GOLDEN / f"prompt-{version.rsplit('/', 1)[1]}.txt"


# ------------------------------------------------------------------ 範例：要用到 prompt.py 的每一段文字


# 每種錯誤代碼一則（Java 實際的訊息）
ERROR_SAMPLES = [
    ("pay 不夠付：還欠 {1}{R}", "priority"), ("已經付清了，pay 多列了 12:R", "priority"),
    ("pay：戰場上沒有你的 99 號牌", "priority"), ("沒有這個動作 id：a9", "priority"),
    ("這個動作的細節由 Forge 決定，但 Forge 判斷現在無法執行：沒有目標", "priority"),
    ("第 2 組目標 p9 不在候選清單裡", "priority"), ("模式 3 不在可以選的清單裡", "priority"),
    ("X 不能是 9", "priority"), ("卡牌 id 重複或不在清單裡：[7]", "scry"),
    ("[30] Wall 已經在擋 [12] Bear，不能再擋 [13] Elf：一隻生物只能擋一個攻擊者", "block"),
    ("必須分配全部 5 點傷害", "combat_damage"), ("推演步驟與當前決策不符", "priority"),
    ("keep 要是 true 或 false", "mulligan"),
]


def _hellos() -> list[tuple[str, dict]]:
    both_llm = copy.deepcopy(SAMPLE_HELLO)
    both_llm["seat"] = 1
    both_llm["players"][1].update(name="Pilot(2)-Azorius Control", pilot="agent")
    # 沒寫座位（找 agent 那一方）；基本地排最後，不照名稱；缺欄位的牌
    no_seat = copy.deepcopy(SAMPLE_HELLO)
    del no_seat["seat"]
    no_seat["players"].reverse()
    no_seat["deck"] += [{"name": "Zurgo Bellstriker", "count": 2, "cost": "{R}", "type": "Legendary Creature", "text": "Dash"},
                        {"name": "Unknown Card", "count": 1}]
    return [("對手是 Forge AI", SAMPLE_HELLO), ("雙方都是 LLM，坐座位 1", both_llm), ("沒寫座位", no_seat)]


def _busy_state() -> dict:
    """什麼都有的盤面：毒性、法術力池、放逐區、公開的手牌、堆疊、戰鬥，以及牌的每一種狀態。"""
    return {
        "turn": 9, "active": "opponent", "phase": "COMBAT_DECLARE_BLOCKERS",
        "spells_cast_this_turn": 3, "day": False,
        "you": {"ref": "p0", "life": 5, "poison": 3, "speed": 4, "counters": {"Energy": 2}, "marks": ["citys_blessing"], "land_plays": 2,
                "emblems": [{"name": "Emblem — Chandra", "text": "Whenever you cast a spell,\nit deals 5 damage."}], "library": 30, "lands_played_this_turn": 0, "mana_pool": 2, "mana_pool_colors": "RR",
                "hand": [], "graveyard": [{"id": 21, "name": "Shock"}], "exile": [{"id": 22, "name": "Opt"}]},
        "opponent": {"ref": "p1", "life": 8, "poison": 2, "speed": 1, "hand_count": 2, "library": 31,
                     "revealed_hand": [{"id": 61, "name": "Counterspell"}],
                     "graveyard": [{"id": 62, "name": "Memory Deluge"}], "exile": [{"id": 63, "name": "Plains"}]},
        "battlefield": {
            "you": [{"id": 11, "name": "Goblin", "power": 1, "toughness": 1, "token": True, "sick": True, "tapped": True},
                    {"id": 12, "name": "Monastery Swiftspear", "power": 3, "toughness": 4, "damage": 2,
                     "counters": {"P1P1": 2, "SHIELD": 1}},
                    {"id": 13, "name": "Chandra", "loyalty": 4, "owner": "opponent"},
                    {"id": 15, "name": "Superior Spider-Man", "power": 4, "toughness": 4, "gained": ["Flying", "Ward {2}"], "lost": ["Haste"],
                     "text_as": "Superior Spider-Man [15]", "status": ["monstrous", "goaded"]},
                    {"id": 16, "name": "Artist's Talent", "class_level": 2}, {"id": 17, "name": "Pithing Needle", "chosen": ["Shock"]}],
            "opponent": [{"id": 41, "face_down": True, "power": 2, "toughness": 2},
                         {"id": 42, "name": "Den Protector", "face_down": True, "owner": "you"},
                         {"id": 43, "name": "Pacifism", "attached_to": 12}],
        },
        "stack": [{"source": 31, "name": "Lightning Strike", "controller": "you", "text": "3 damage"},
                  {"source": 44, "name": None, "controller": "opponent", "text": "觸發"}],
        "combat": [{"attacker": 41, "defender": "p0", "blockers": [11, 12], "blocked": True}, {"attacker": 42, "defender": "p0"},
                   {"attacker": 44, "defender": "p0", "blockers": [], "blocked": True},
                   {"attacker": 45, "defender": "p0", "blockers": [], "blocked": None}],
    }


def _choice_actions() -> list[dict]:
    """要選模式、X、分配點數、堆疊目標的動作，內容照 Java 端實際送來的樣子。"""
    p1, spell = {"ref": "p1", "text": "對手"}, {"ref": "s1", "text": "Absorb（對手的咒語，堆疊第 1 個）"}
    bear = {"ref": 41, "text": "Bear 2/2（對手的，Battlefield）"}
    one = {"slot": 0, "min": 1, "max": 1}
    return [
        {"id": "a1", "kind": "spell", "card": 35, "name": "Cryptic Command", "cost": "{1}{U}{U}{U}", "from": "Hand",
         "text": "Choose two", "modes": {"min": 2, "max": 2, "options": [
             {"mode": 0, "text": "Counter target spell.", "targets": [{**one, "candidates": [spell]}]},
             {"mode": 3, "text": "Draw a card."}]}},
        {"id": "a2", "kind": "spell", "card": 36, "name": "Collective Brutality", "cost": "{1}{B}", "from": "Hand",
         "text": "Escalate", "modes": {"min": 1, "max": 3, "repeat": True, "options": [
             {"mode": 2, "text": "Drain 2.", "cost": "{1}", "targets": [{**one, "candidates": [p1]}]}]}},
        {"id": "a3", "kind": "spell", "card": 37, "name": "Season of the Burrow", "cost": "{3}{W}{W}", "from": "Hand",
         "text": "Choose up to five {P}", "modes": {"min": 0, "max": 5, "repeat": True, "options": [
             {"mode": 0, "text": "Create a Rabbit.", "pawprints": 1}]}},
        {"id": "a4", "kind": "spell", "card": 38, "name": "Rolling Thunder", "cost": "{X}{R}{R}", "from": "Hand",
         "text": "X damage divided", "x": [0, 1, 2, 3],
         "targets": [{"slot": 0, "min": 0, "max": 2, "divide": 3, "depends_on_x": True, "candidates": [p1, bear]}]},
        {"id": "a5", "kind": "spell", "card": 39, "name": "Repeal", "cost": "{X}{U}", "from": "Hand", "text": "Bounce",
         "x": [0, 2], "targets": [{**one, "candidates": [{**bear, "x": [2]}]}]},
        {"id": "pass", "text": "讓過"},
    ]


def _requests() -> list[tuple[str, dict, str]]:
    """（標題, 請求, 筆記）"""
    opening = {"you": {"ref": "p0", "life": 20, "library": 53}}
    hand = [{"id": 31, "name": "Lightning Strike"}, {"id": 32, "name": "Monastery Swiftspear", "pt": "1/2"}]
    creatures = [{"id": 11, "name": "Goblin", "pt": "1/1"}, {"id": 12, "name": "Monastery Swiftspear", "pt": "3/4"}]
    actions = [
        {"id": "a1", "kind": "land", "card": 33, "name": "Mountain", "from": "Hand", "text": "Mountain"},
        {"id": "a2", "kind": "spell", "card": 34, "name": "Fireblast", "cost": "{4}{R}{R}", "from": "Graveyard",
         "text": "X damage", "forge_decides_details": True},
        {"id": "a4", "kind": "spell", "card": 35, "name": "Evangelize", "cost": "{4}{W}", "from": "Hand",
         "text": "Gain control of target creature of an opponent's choice they control.", "targets_chosen_by_opponent": True},
        {"id": "a3", "kind": "ability", "card": 13, "name": "Chandra", "cost": "{0}", "from": "Battlefield",
         "text": "Deal damage",
         "targets": [{"slot": 0, "min": 1, "max": 1, "for": "CARDNAME 的第一個目標",
                      "candidates": [{"ref": "p1", "text": "對手"}, {"ref": 41, "text": "面朝下的牌"}]},
                     {"slot": 1, "min": 0, "max": 2, "for": "", "candidates": [{"ref": 42, "text": "Den Protector"}]}]},
        {"id": "pass", "text": "讓過"},
    ]
    retry = dict(SAMPLE_REQUEST, attempt=2, error="pay 不夠付：還欠 {1}", previous={"action": "a2", "targets": [], "pay": []})
    out = [
        ("主要階段", SAMPLE_REQUEST, ""),
        ("觸發", {"kind": "trigger_choices", "state": opening, "source": "Example", "prompt": "Choose",
                  "modes": _choice_actions()[0]["modes"]}, ""),
        ("觸發的費用", {"kind": "trigger_choices", "state": opening, "source": "Bloodthirsty Adversary",
                        "prompt": "When it enters, you may pay {2}{R} any number of times.\n（付 {2}{R} 任意次：x 寫付幾次）",
                        "pay_cost": "{2}{R}", "x": [0, 1, 2],
                        "mana_sources": [{"id": 11, "name": "Mountain", "colors": "R", "tapped": False}]}, ""),
        ("觸發排序", {"kind": "trigger_order", "state": opening, "prompt": "Stack order",
                      "modes": {"min": 2, "max": 2, "options": [{"mode": 0, "text": "[71] A (71)"}, {"mode": 1, "text": "B"}]}}, ""),
        ("戰鬥傷害", {"kind": "combat_damage", "state": opening, "source": "Rhino", "total": 5,
                      "recipients": [{"ref": 1, "text": "Cat", "lethal": 2},
                                     {"ref": "p1", "text": "Opponent", "defender": True, "requires_lethal": True}]}, ""),
        ("選數字", {"kind": "number", "state": opening, "source": "Example", "prompt": "Pay any amount of life",
                    "min": 0, "max": 20}, ""),
        ("說牌名", {"kind": "name", "state": opening, "source": "Pithing Needle", "prompt": "Choose a card name",
                    "seen": ["Prodigal Sorcerer", "Shock"]}, ""),
        ("效果選項", {"kind": "effect_options", "state": opening, "prompt": "Choose",
                      "modes": {"min": 1, "max": 1, "options": [{"mode": 0, "text": "Top"}]}}, ""),
        ("除非支付", {"kind": "effect_options", "state": opening, "source": "Mana Leak",
                      "prompt": "Counter target spell unless its controller pays {3}——要不要支付 {3}？",
                      "modes": {"min": 1, "max": 1, "options": [{"mode": 0, "text": "支付"}, {"mode": 1, "text": "不支付"}]},
                      "pay_cost": "{3}", "mana_sources": [{"id": 11, "name": "Forest", "colors": "G", "tapped": False}]}, ""),
        *[(kind, {"kind": kind, "state": opening, "min": 1, "max": 2, "candidates": hand, "optional": True}, "")
          for kind in ("surveil", "effect", "order")],
        *[(kind, {"kind": kind, "state": opening, "source": "Example", "prompt": "Choose", "min": 1,
                  "max": 2, "candidates": hand, "instead_one": [31] if kind == "discard" else []}, "")
          for kind in ("search", "discard", "sacrifice", "scry", "trigger")],
        ("支付", dict(SAMPLE_REQUEST, mana_sources=[
            {"id": 11, "name": "Mountain", "colors": "R", "tapped": False},
            {"id": 12, "name": "Island", "colors": "U", "tapped": True},
            {"id": 13, "name": "Secluded Courtyard", "colors": "CR", "tapped": False, "limit": {
                "colors": "R", "chosen": "Goblin", "text": "Spend this mana only to cast a creature spell of the chosen type."}},
            {"id": 14, "name": "Mishra's Workshop", "colors": "C", "tapped": False, "limit": {
                "colors": "C", "text": "Spend this mana only to cast artifact spells."}},
            {"id": 15, "name": "Howlsquad Heavy", "colors": "R", "tapped": False, "amounts": {"R": 5}},
            {"id": 16, "name": "Simic Growth Chamber", "colors": "UG", "tapped": False, "together": "GU"},
            {"id": 17, "name": "Tablet of Discovery", "colors": "R", "tapped": False, "bonus": {
                "color": "R", "amount": 2, "text": "Spend this mana only to cast instant and sorcery spells."}}]), ""),
        ("重問", retry, "對手只剩 3 點"),
        ("重問，占卜漏了一張", {"kind": "scry", "state": opening, "prompt": "占卜", "min": 0, "max": 2, "candidates": hand,
                                "attempt": 2, "error": "每張牌都要分配恰好一次",
                                "previous": {"cards": [31], "bottom": [], "type": "answer", "id": 9}}, ""),
        ("重問，觸發排序重複", {"kind": "trigger_order", "state": opening, "prompt": "Stack order", "attempt": 2,
                                "modes": {"min": 2, "max": 2, "options": [{"mode": 0, "text": "A"}, {"mode": 1, "text": "B"}]},
                                "error": "選項重複或不存在", "previous": {"modes": [0, 0, 7]}}, ""),
        ("複雜的盤面", {"kind": "priority", "state": _busy_state(), "actions": actions, "recent": [],
                        "card_texts": {"Opt": {"cost": "{U}", "type": "Instant", "text": "Scry 1.\nDraw a card."},
                                       "Den Protector": {"type": "Creature", "pt": "2/1", "text": "Megamorph"},
                                       "Unknown Card": {},
                                       "Lightning Strike": {"text": "自己牌組裡的牌，不重複列"}}}, "留著燒傷"),
        ("牌和玩家的其他狀態", {"kind": "priority", "actions": [{"id": "pass", "text": "讓過"}], "state": {
            "day": True, "you": {"ref": "p0", "life": 20, "library": 50, "marks": ["monarch", "initiative"]},
            "opponent": {"ref": "p1", "life": 20, "library": 50, "hand_count": 7, "emblems": [{"name": "The Ring", "text": "Legendary"}]},
            "battlefield": {"you": [{"id": 11, "name": "Goblin", "power": 1, "toughness": 1, "status": [
                "renowned", "saddled", "suspected", "solved", "prepared", "detained", "ring_bearer"]}]}}}, ""),
        ("要選模式、X、分配點數", {"kind": "priority", "state": _busy_state(), "actions": _choice_actions()}, ""),
        ("調度，先手", {"kind": "mulligan", "state": opening, "hand": hand, "on_play": True}, ""),
        ("調度，後手、重洗過", {"kind": "mulligan", "state": opening, "hand": hand, "cards_to_bottom_if_keep": 1}, ""),
        ("放到牌庫底", {"kind": "tuck", "state": opening, "hand": hand, "count": 1}, ""),
        ("攻擊", {"kind": "attack", "state": _busy_state(), "defenders": [{"ref": "p1", "text": "對手"},
                                                                                 {"ref": "45", "text": "Jace"}],
                  "attackers": [dict(c, can_attack=["p1", "45"], must_attack=c["id"] == 12) for c in creatures]}, ""),
        ("阻擋", {"kind": "block", "state": _busy_state(), "attackers": [dict(c, attacking="p0") for c in creatures],
                  "blockers": [{"id": 14, "name": "Wall", "pt": "0/4", "can_block": [11, 12]}]}, ""),
    ]
    for phase in [*prompt.PHASES, "UNKNOWN"]:
        state = {"turn": 2, "active": "you", "phase": phase, "you": {"ref": "p0", "life": 20, "library": 50}}
        out.append((f"階段 {phase}", {"kind": "priority", "state": state, "actions": [{"id": "pass", "text": "讓過"}]}, ""))
    return out


def _named_request() -> dict:
    """對手的玩家名稱會出現的每個地方，文字照 Java 端實際送來的樣子：事件、目標候選、堆疊、錯誤訊息。"""
    me, opp = (p["name"] for p in SAMPLE_HELLO["players"])
    req = copy.deepcopy(SAMPLE_REQUEST)
    req.update(attempt=2, error=f"目標 {opp} 不合法", previous={"action": "a1", "targets": [["p1"]]})
    req["recent"] = [f"{opp} has kept a hand of 7 cards", f"{me} cast Shock (21) targeting {opp}", f"Turn 2 ({opp})"]
    req["state"]["opponent"]["name"] = opp
    req["state"]["stack"] = [{"source": 44, "name": "Absorb", "controller": "opponent",
                              "text": f"Absorb (44) - Counter Shock (21). {opp} gains 3 life."}]
    return req


def _named_attack() -> dict:
    opp = SAMPLE_HELLO["players"][1]["name"]
    return {"kind": "attack", "state": SAMPLE_REQUEST["state"], "attackers": [{"id": 11, "name": "Goblin", "can_attack": ["p1"]}],
            "defenders": [{"ref": "p1", "text": f"對手（{opp}，生命 3）"}]}


def render_samples() -> str:
    """prompt.py 會送給模型的東西：系統提示、牌組段落、每種請求、答案格式（JSON schema 會限制模型的輸出）。"""
    parts = [("系統提示", prompt.system_prompt()), ("系統提示，有附加指示", prompt.system_prompt("優先打臉"))]
    parts.append(("系統提示，有賽前筆記", prompt.system_prompt("優先打臉", "主軸：一直打臉")))
    parts.append(("打牌指示太長", prompt.fit_text("第一段\n第二段\n" + "很長的一段" * 60, 60)))
    parts += [(f"格式不對：{why}", prompt.format_retry(why)) for why in (
        "回答不是 JSON：好的，我選 a1", f"{prompt.TRUNCATED}（num_ctx 8192 不夠），回答不是 JSON：{{")]
    parts += [(f"牌組段落：{title}", prompt.deck_block(hello)) for title, hello in _hellos()]
    known = {c["name"] for c in SAMPLE_HELLO["deck"]}
    parts += [(f"請求：{title}", prompt.render_request(req, notes, known)) for title, req, notes in _requests()]
    # 隱藏對手資訊（hide_opponent）
    parts += [(f"牌組段落，隱藏對手資訊：{title}", prompt.deck_block(hello, True)) for title, hello in _hellos()]
    hidden = prompt.opponent_name(SAMPLE_HELLO)
    for title, req in (("有對手名稱的請求", _named_request()), ("有對手名稱的攻擊", _named_attack())):
        parts.append((title, prompt.render_request(req, f"{hidden} 可能有反制", known)))
        parts.append((f"{title}，隱藏對手資訊", prompt.render_request(req, f"{hidden} 可能有反制", known, hidden)))
    parts.append(("推演", prompt.TACTICAL_RULES + prompt.budget_line(2, 1) + prompt.TACTICAL_PROBLEMS
                  + prompt.TACTICAL_RESULT + prompt.TACTICAL_FINAL))
    parts.append(("只推演", prompt.response_context(SAMPLE_REQUEST, [], risk=False)))
    parts.append(("校準", prompt.response_context(SAMPLE_REQUEST, [], factors={"Shock": 2})))
    parts.append(("對手假設", prompt.response_context(SAMPLE_REQUEST, ["Island", "Negate"])))
    parts.append(("推演費用", prompt.preview_options({"actions": [{"id": "a2", "cost": "{1}{R}"}]})))
    followup = prompt.followup_schema(prompt.TACTICAL_SCHEMA, [
        {"status": "needs_choice", "kind": "scry"},
        {"status": "illegal", "line": [{"kind": "priority", "action": "a2"}], "error": classify("pay 不夠付：還欠 {1}")}],
        {1: {"kind": "scry", "candidates": [{"id": 31, "name": "Shock"}]}})
    parts.append(("推演補選", prompt.FOLLOWUP_RULES + json.dumps(
        followup["properties"]["simulate"]["anyOf"][0]["items"]["anyOf"], ensure_ascii=False, indent=2)))
    parts.append(("推演格式", json.dumps(prompt.TACTICAL_SCHEMA, ensure_ascii=False, indent=2)))
    parts.append(("答案格式", json.dumps(prompt.ANSWER_SCHEMA, ensure_ascii=False, indent=2)))
    parts.append(("每題的答案格式", json.dumps(prompt.ANSWER_SCHEMAS, ensure_ascii=False, indent=2)))
    requests = {req["kind"]: req for _, req, _ in _requests()}
    parts.append(("依題目收緊的答案格式", json.dumps({k: prompt.answer_schema(k, requests[k]) for k in prompt.ARRANGE},
                                              ensure_ascii=False, indent=2)))
    # 錯誤物件會出現在重問和推演結果裡：errors.RULES 改了，模型看到的就變了
    parts.append(("錯誤物件", "\n".join(f"{text} → {json.dumps(classify(text, kind), ensure_ascii=False)}"
                                         for text, kind in ERROR_SAMPLES)))
    return "".join(f"======== {title}\n{text}\n\n" for title, text in parts)


# ------------------------------------------------------------------ 測試


@feature("pilot.prompt_version")
def test_prompt_text_matches_its_version():
    path = golden_path()
    assert path.exists(), f"{prompt.VERSION} 還沒有標準輸出：執行 uv run python tests/test_prompt_version.py"
    assert render_samples() == path.read_text(encoding="utf-8"), (
        f"prompt.py 組出的文字跟 {prompt.VERSION} 不一樣。模型看到的東西變了就要升版：schemas.PROMPT 加一、"
        f"docs/formats.md 加一列，再執行 uv run python tests/test_prompt_version.py 寫出新版的標準輸出；"
        f"不要改 {path.name}")


def test_every_version_keeps_its_golden_output():
    current = int(schemas.PROMPT.rsplit("/", 1)[1])
    assert sorted(p.name for p in GOLDEN.glob("prompt-*.txt")) == sorted(f"prompt-{n}.txt" for n in range(1, current + 1))


def _texts() -> list[str]:
    """prompt.py 裡會送給模型的文字：有中文或全形符號的字串。略過說明文字，和只寫進錯誤紀錄的 answer_problem。"""
    tree = ast.parse(Path(prompt.__file__).read_text(encoding="utf-8"))
    skip = {id(x) for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == "answer_problem"
            for x in ast.walk(f)}
    skip |= {id(x.value) for x in ast.walk(tree) if isinstance(x, ast.Expr)}
    return [x.value for x in ast.walk(tree) if isinstance(x, ast.Constant) and isinstance(x.value, str)
            and not x.value.isascii() and id(x) not in skip]


def test_samples_cover_every_text():
    """範例沒用到的文字，改了也不會被發現，所以每一段都要出現在範例輸出裡。"""
    texts, out = _texts(), render_samples()
    assert len(texts) > 80
    missing = [t for t in texts if t not in out]
    assert not missing, f"tests/test_prompt_version.py 的範例沒有用到這些文字，請加一題：{missing}"


@feature("pilot.hide_opponent")
def test_hidden_opponent_leaves_nothing_behind():
    """A7 完成條件：打開 hide_opponent 時，系統提示和每題的 prompt 都不含對手的牌組名稱、身分、玩家名稱。"""
    for title, hello in _hellos():
        me, opp = prompt._players(hello)
        swap = {SAMPLE_HELLO["players"][1]["name"]: opp["name"]}
        req = json.loads(json.dumps(_named_request(), ensure_ascii=False).replace(*next(iter(swap.items()))))
        known = {c["name"] for c in hello["deck"]}

        def texts(hide: bool) -> str:
            system = prompt.system_prompt() + prompt.deck_block(hello, hide)
            return system + prompt.render_request(req, f"{opp['name']} 有反制", known, prompt.opponent_name(hello) if hide else None)

        identity = ("Forge 內建 AI", "AI agent", "Ai(", "Pilot(2)" if opp["name"].startswith("Pilot(2)") else "Ai(2)")
        shown, hidden = texts(False), texts(True)
        assert opp["name"] in shown and opp["deck"] in shown and any(w in shown for w in identity[:2]), title
        for word in (opp["name"], opp["deck"], *identity):
            assert word not in hidden, (title, word)
        assert me["name"] in hidden and f"對手是 {opp['ref']}" in hidden  # 自己的名稱、對手的代號還在
        assert "對手（生命 3）" in hidden and "對手 has kept a hand of 7 cards" in hidden


@feature("pilot.hide_opponent")
def test_opponent_identity_is_only_in_the_deck_block():
    """LLM 對 LLM 時，以前系統提示說對手是 Forge AI、牌組段落說是另一個 AI agent，互相矛盾。"""
    (_, forge), (_, llm), _ = _hellos()
    assert "對手由" not in prompt.system_prompt() and "內建 AI" not in prompt.system_prompt()
    assert "由Forge 內建 AI操作" in prompt.deck_block(forge)
    both = prompt.system_prompt() + prompt.deck_block(llm)
    assert "由另一個 AI agent操作" in both and "內建 AI" not in both


def _record(version: str | None) -> tuple[dict, dict]:
    pilot = {"backend": "openai", "instructions": ""}
    if version:
        pilot["prompt_version"] = version
    start = {"seat": 0, "hello": SAMPLE_HELLO, "pilot": pilot}
    return start, {"obs": SAMPLE_REQUEST, "memory": {"notes": ""}, "start": start}


@feature("pilot.prompt_version")
def test_rebuild_warns_when_the_prompt_changed(monkeypatch):
    start, decision = _record("deckanvil-prompt/1")
    monkeypatch.setattr(prompt, "VERSION", "deckanvil-prompt/2")
    with pytest.warns(records.PromptVersionWarning, match=r"deckanvil-prompt/1.*deckanvil-prompt/2") as caught:
        records.rebuild_prompt(decision)
    assert caught[0].filename == __file__  # 指到呼叫的地方：同一個地方重組幾千題也只印一次
    with pytest.warns(records.PromptVersionWarning):
        records.rebuild_system(start)


@feature("pilot.prompt_version")
@pytest.mark.parametrize("version", ["deckanvil-prompt/1", None], ids=["recorded", "before-versions"])
def test_first_version_covers_records_without_a_version(version, monkeypatch):
    """2026-12-12 以前的紀錄沒有版本，當時的文字就是第 1 版。"""
    start, decision = _record(version)
    assert records.prompt_version(start) == "deckanvil-prompt/1"
    monkeypatch.setattr(prompt, "VERSION", "deckanvil-prompt/1")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        records.rebuild_prompt(decision)
        records.rebuild_system(start)


if __name__ == "__main__":
    target = golden_path()
    if target.exists():
        raise SystemExit(f"{target.name} 已經有了，不覆蓋。prompt 改了請先升 schemas.PROMPT 的版本")
    GOLDEN.mkdir(exist_ok=True)
    target.write_text(render_samples(), encoding="utf-8", newline="\n")
    print(f"寫好 {target}")
