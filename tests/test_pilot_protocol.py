"""決策協議的通用格式（pilot/protocol.py）和規格檢查工具（pilot/conformance.py）。"""

import copy
import json
import re
from pathlib import Path

import pytest

from deckanvil.pilot import conformance, prompt, protocol
from deckanvil.pilot.backends import Backend, ClaudeBackend, Decision, OllamaBackend, OpenAICompatBackend, parse_answer
from deckanvil.pilot.errors import explain
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from featuremark import feature
from test_openai_compat import _claude_rejects, server  # noqa: F401（fixture）

CARDS = [{"id": 51, "name": "Shock"}, {"id": 52, "name": "Mountain"}, {"id": 53, "name": "Opt"}]
OPTIONS = {"min": 3, "max": 3, "options": [{"mode": i, "text": t} for i, t in enumerate("ABC")]}


def _req(kind: str, **kw) -> dict:
    choices = {"modes": OPTIONS} if kind == "trigger_order" else {"candidates": CARDS}
    return {"kind": kind, "state": {}, "min": 3, "max": 3, **choices, **kw}


# 模型的寫法 ↔ 引擎的欄位
PAIRS = [
    ("scry", [(52, "top"), (51, "top"), (53, "bottom")], {"cards": [52, 51], "bottom": [53]}),
    ("surveil", [(53, "top"), (51, "graveyard"), (52, "graveyard")], {"cards": [53], "graveyard": [51, 52]}),
    ("order", [(53, None), (51, None), (52, None)], {"cards": [53, 51, 52]}),
    ("trigger_order", [(2, None), (0, None), (1, None)], {"modes": [2, 0, 1]}),
]


def _arrange(pairs) -> list[dict]:
    return [{"id": i, **({"to": to} if to else {})} for i, to in pairs]


@feature("pilot.protocol")
@pytest.mark.parametrize("kind,pairs,engine", PAIRS)
def test_arrange_converts_both_ways(kind, pairs, engine):
    arrange = _arrange(pairs)
    answer, data, problem = parse_answer(json.dumps({"reason": "r", "notes": "", "arrange": arrange}), kind, model=True)
    assert answer == engine and data["arrange"] == arrange and problem is None
    assert protocol.from_engine(kind, engine) == {"arrange": arrange}
    # 外部策略伺服器照舊用引擎的欄位
    assert parse_answer(json.dumps(engine), kind)[0] == engine
    assert prompt.answer_fields(kind) == ("arrange",) and set(engine) == set(prompt.ANSWER_FIELDS[kind])


@feature("pilot.protocol")
@pytest.mark.parametrize("kind,pairs,engine", PAIRS)
def test_mistakes_reach_the_engine_untouched(kind, pairs, engine):
    """漏掉、重複、不存在的編號照樣轉給引擎退回，不替模型補或刪。"""
    first, second, third = _arrange(pairs)
    stranger = {**third, "id": 999}
    for arrange, ids in [([first, second], {"missing_ids": [third["id"]]}),
                         ([first, first, third], {"missing_ids": [second["id"]], "duplicate_ids": [first["id"]]}),
                         ([first, second, stranger], {"missing_ids": [third["id"]], "unknown_ids": [999]}),
                         ([], {"missing_ids": protocol.candidate_ids(_req(kind))})]:
        answer, _, problem = parse_answer(json.dumps({"arrange": arrange}), kind, model=True)
        assert problem is None
        assert sorted(i for f in answer.values() for i in f) == sorted(i["id"] for i in arrange)
        assert conformance.local_problem(_req(kind), answer)
        assert protocol.choice_ids(_req(kind), answer) == ids
    assert protocol.choice_ids(_req(kind), engine) == {} and conformance.local_problem(_req(kind), engine) is None


@feature("pilot.protocol")
@pytest.mark.parametrize("kind", protocol.ARRANGE)
def test_wrong_shapes_are_rejected(kind):
    for bad in [None, {}, "51", [51], [{"id": "51", "to": "top"}], [{"id": True, "to": "top"}], [{"to": "top"}]]:
        answer, _, problem = parse_answer(json.dumps({"arrange": bad}), kind, model=True)
        assert answer is None and "arrange 要是陣列" in problem
    assert parse_answer('{"cards": [51], "bottom": []}', kind, model=True)[0] is None  # 舊寫法不算
    if [p for p in protocol.ARRANGE[kind] if p]:
        assert parse_answer('{"arrange": [{"id": 51, "to": "hand"}]}', kind, model=True)[0] is None


@feature("pilot.protocol")
@pytest.mark.parametrize("kind", protocol.ARRANGE)
def test_both_schemas_have_the_same_shape(kind):
    """依題型和依題目的 schema 只差候選和張數；依題型的版本符合限制較多的服務（Claude）的規則。"""
    loose = prompt.answer_schema(kind)
    tight = prompt.answer_schema(kind, _req(kind))
    assert loose["required"] == tight["required"] == ["reason", "notes", "arrange"]
    ids = protocol.candidate_ids(_req(kind))
    a, b = copy.deepcopy(loose["properties"]["arrange"]), copy.deepcopy(tight["properties"]["arrange"])
    assert (b.pop("minItems"), b.pop("maxItems"), b["items"]["properties"]["id"].pop("enum")) == (3, 3, ids)
    assert a.pop("minItems") == 1 and a == b
    assert _claude_rejects(loose) == []
    assert prompt.answer_schema(kind, _req(kind)) != prompt.answer_schema(kind, _req(kind, candidates=CARDS[:1], modes={
        "min": 1, "max": 1, "options": OPTIONS["options"][:1]}))


@feature("pilot.protocol")
@pytest.mark.parametrize("kind", protocol.ARRANGE)
def test_brackets_hold_only_the_ids_to_answer(kind):
    """清單裡的方括號只放這一題的 id，每個一行。說明文字裡的牌號換個寫法，不然模型會把牌號填成 id。"""
    req = _req(kind)
    if kind == "trigger_order":
        req["modes"] = {"min": 2, "max": 2, "options": [
            {"mode": 0, "text": "[71] Monastery Swiftspear (71): Prowess [Card: Shock (80)]"},
            {"mode": 1, "text": "[109] Soul-Scar Mage (109): Prowess"}]}
    lines = prompt.render_actions(req)
    assert [int(i) for i in re.findall(r"\[(\d+)\]", "\n".join(lines))] == protocol.candidate_ids(req)
    assert sum(line.startswith("  - [") for line in lines) == len(protocol.candidate_ids(req))
    if kind == "trigger_order":
        assert "  - [0] 牌 71 Monastery Swiftspear (71): Prowess [Card: Shock (80)]" in lines


@feature("pilot.protocol")
def test_backend_declares_how_tight_the_schema_is():
    for cls, tight in [(Backend, True), (OllamaBackend, True), (OpenAICompatBackend, True), (ClaudeBackend, False)]:
        be = cls.__new__(cls)
        arrange = be._schema_for(_req("scry"))["properties"]["arrange"]
        assert ("maxItems" in arrange) == tight, cls.__name__
        assert be._schema_for(dict(SAMPLE_REQUEST)) == prompt.answer_schema("priority")


@feature("pilot.protocol")
def test_protocol_never_mentions_a_model():
    """換模型不用改決策程式：協議、提示、錯誤、推演、橋接裡都不能出現模型名稱。"""
    folder = Path(protocol.__file__).parent
    names = re.compile(r"gemma|ministral|mistral|llama-?\d|gpt|qwen|claude-|opus|sonnet|haiku", re.I)
    for file in ("protocol.py", "prompt.py", "errors.py", "tactics.py", "bridge.py", "conformance.py"):
        found = names.findall((folder / file).read_text(encoding="utf-8"))
        assert not found, (file, found)


@feature("pilot.errors")
def test_retry_prompt_names_ids_in_the_models_own_words():
    req = _req("scry", error="每張牌都要分配恰好一次",
               previous={"cards": [51], "bottom": [], "type": "answer", "id": 9})
    text = prompt.render_request(req, "", set())
    assert '{"code": "INVALID_CHOICE", "field": "arrange", "retryable": true, "missing_ids": [52, 53]}' in text
    assert '上一次的回答：{"arrange": [{"id": 51, "to": "top"}]}' in text  # 沒有橋接訊息的 type、id
    assert "這次要填的欄位：reason、notes、arrange。" in text
    # 外部策略伺服器收到的是引擎的欄位名稱
    assert explain(req, model=False) == {"code": "INVALID_CHOICE", "field": "cards", "retryable": True, "missing_ids": [52, 53]}


@feature("pilot.errors")
@pytest.mark.parametrize("req,answer,ids", [
    ({"kind": "discard", "candidates": CARDS}, {"cards": [51, 51, 7]}, {"duplicate_ids": [51], "unknown_ids": [7]}),
    ({"kind": "tuck", "hand": CARDS}, {"cards": [8]}, {"unknown_ids": [8]}),
    ({"kind": "effect_options", "modes": OPTIONS}, {"modes": [0, 9]}, {"unknown_ids": [9]}),
    ({"kind": "block", "blockers": CARDS[:1]}, {"blocks": [{"blocker": 51, "attacker": 1}, {"blocker": 51, "attacker": 2}]},
     {"duplicate_ids": [51]}),
    ({"kind": "priority", "actions": []}, {"action": "a9"}, {}),
    ({"kind": "discard", "candidates": CARDS}, None, {}),
    ({"kind": "discard", "candidates": CARDS}, {"cards": "x"}, {}),
])
def test_wrong_ids_are_listed_for_other_choices(req, answer, ids):
    assert protocol.choice_ids(req, answer) == ids


@feature("pilot.errors")
def test_block_duplicates_only_when_the_engine_says_so():
    """有些生物可以擋不只一個：引擎用別的原因退回時，不能說重複是錯的。"""
    req = {"kind": "block", "blockers": CARDS[:1], "previous": {"blocks": [{"blocker": 51, "attacker": 1},
                                                                         {"blocker": 51, "attacker": 2}]}}
    twice = "[51] Wall 已經在擋 [1] Bear，不能再擋 [2] Elf：一隻生物只能擋一個攻擊者，要擋哪一個只能選一個"
    assert explain({**req, "error": twice})["duplicate_ids"] == [51]
    assert "duplicate_ids" not in explain({**req, "error": "阻擋不合法：至少要兩隻"})


# ------------------------------------------------------------------ 規格檢查工具


def _questions() -> tuple[list[dict], list[dict]]:
    return conformance.load(Path(__file__).parents[1] / conformance.QUESTIONS)


@feature("pilot.conformance")
def test_question_file_covers_the_arranged_kinds():
    hellos, questions = _questions()
    count = {}
    for q in questions:
        kind = q["request"]["kind"]
        count[kind] = count.get(kind, 0) + 1
        assert q["hello"] < len(hellos) and "error" not in q["request"]
        assert not re.search(r'"(library_cards|opponent_hand)"', json.dumps(q["request"]))
    assert set(conformance.ARRANGED) == set(protocol.ARRANGE) <= set(count)
    made = [q for q in questions if q["source"] == "synthetic"]
    assert len(made) == 20 and {len(q["request"]["candidates"]) for q in made} == {2, 3}
    for q in made:
        ids = protocol.candidate_ids(q["request"])
        assert len(set(ids)) == len(ids) == q["request"]["max"]


@feature("pilot.conformance")
def test_retry_carries_the_reason_and_counts_repeats(tmp_path):
    """第一題改對、第二題原封不動重送、第三題第一次就對、第四題沒交出答案。"""
    asked = []

    class Scripted(Backend):
        def start_game(self, hello):
            self._open_game(hello)

        def decide(self, req):
            asked.append(req)
            again = req.get("attempt") == 2
            return Decision({"q1": {"cards": [51], "bottom": []} if again else {"cards": [], "bottom": []},
                             "q2": {"cards": [51, 51]}, "q3": {"keep": True},
                             "q4": {"delegate": True, "reason": "x"}}[req["tag"]])

    one = {"min": 0, "max": 1, "candidates": CARDS[:1], "state": {}, "attempt": 1}
    rows = conformance.check(Scripted, [SAMPLE_HELLO], [
        {"id": tag, "hello": 0, "source": src, "notes": "筆記", "request": {**one, "kind": kind, "tag": tag}}
        for tag, kind, src in [("q1", "scry", "game"), ("q2", "order", "synthetic"), ("q3", "mulligan", "game"), ("q4", "scry", "game")]])
    assert [r["attempts"][0]["problem"] is None for r in rows] == [False, False, True, False]
    retry = next(r for r in asked if r["tag"] == "q1" and r["attempt"] == 2)
    assert retry["error"] == "每張牌都要分配恰好一次" and retry["previous"] == {"cards": [], "bottom": []}
    s = conformance.summarize(rows)
    assert (s["total"]["questions"], s["total"]["first_legal"], s["total"]["legal"]) == (4, 1, 2)
    assert (s["arranged"]["questions"], s["arranged"]["legal"], s["arranged"]["repeated"], s["arranged"]["no_answer"]) == (3, 1, 2, 1)
    assert s["synthetic"]["questions"] == 1
    assert "| arranged | 3 | 0（0%） | 1（33%） | 1 | 2 |" in conformance.table(s)


@feature("pilot.conformance")
def test_command_line_asks_an_openai_server(tmp_path, capsys, server):  # noqa: F811
    """命令列：--schema kind 用依題型的 schema，結果檔有設定、統計和原始回應。"""
    question = {"id": "q000", "hello": 0, "source": "game", "notes": "", "request": _req("scry", attempt=1, id=1)}
    path = tmp_path / "q.json"
    path.write_text(json.dumps({"hellos": [SAMPLE_HELLO], "questions": [question]}), encoding="utf-8")
    good = json.dumps({"reason": "r", "notes": "", "arrange": _arrange(PAIRS[0][1])})
    s = server(content=good)
    for schema, tight in (("question", True), ("kind", False)):
        out = tmp_path / f"{schema}.json"
        note = f"額外指示 {schema}"
        assert conformance.main(["--model", "m1", "--base-url", s.base_url, "--questions", str(path),
                                 "--schema", schema, "--instructions", note, "--out", str(out)]) == 0
        assert note in s.requests[-1]["messages"][0]["content"]
        sent = s.requests[-1]["response_format"]["json_schema"]["schema"]["properties"]["arrange"]
        assert ("maxItems" in sent) == tight
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["summary"]["scry"]["first_legal"] == 1 and data["schema"] == schema
        assert data["rows"][0]["attempts"][0]["response"]["content"] == good and data["config"]["model"] == "m1"
    assert "| scry | 1 | 1（100%）" in capsys.readouterr().out
