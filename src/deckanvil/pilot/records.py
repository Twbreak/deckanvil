"""LLM 駕駛的訓練檔：每局一個 games/game-XXX.pilot.jsonl.gz，存重組 prompt 需要的原始資料。

decisions.jsonl 是給人看的摘要（選項、答案、理由），網頁回放和匯出用它，格式不動。訓練檔另外存
Java 送來的請求原文和當時的記憶，訓練專案換 prompt 格式時，只靠紀錄就能重組新的訓練輸入。

格式（deckanvil-pilot/1），一行一個 JSON：

- 第一行 ``{"type": "header", "schema": "deckanvil-pilot/1", "game": 局號}``
- 每個 LLM 座位一行 ``{"type": "start", "game", "seat", "hello": Java 送來的 hello 原文,
  "pilot": 駕駛設定（後端、模型、effort、額外指示、停點、prompt 格式版本…）}``
- 每個決策一行 ``{"type": "decision", "game", "seat", "id", "attempt", "obs": Java 送來的請求原文,
  "memory": {"notes": 決策前的筆記, "known_cards": 對手到這一題為止秀過的牌}, "response": 模型的原始回應, "answer": 送回 Java 的答案,
  "error": 後端錯誤, "status": 引擎的結果（ok／retry／fallback／delegated）, "engine_error"}``
- 打開「存送出的 prompt」時（駕駛設定的 keep_prompts、CLI 的 --keep-prompts），start 多一個 ``"system"``
  （系統提示全文），decision 多一個 ``"prompt"``（那一題送給模型的訊息全文）

``obs`` 只有那個座位看得到的東西（Java 組盤面時已經過濾隱藏資訊）。``id`` 跟 decisions.jsonl 的 ``id``
一樣，可以對起來。一局打完才一次寫出，所以檔案只會是整局，或者沒有。

prompt 格式版本：``rebuild_prompt``、``rebuild_system`` 用的是現在的 prompt.py。紀錄的版本不同時會發出
``PromptVersionWarning``，重組出來的不是模型當時看到的文字；要原文就用存下來的 ``system``、``prompt``。

訓練時只想學模型自己的決定：``training_view(…, own_decisions=True)`` 去掉沒照模型的答案打、和細節由 Forge 代選的題目
（規則在 ``skip_reason``）。

資訊邊界：訓練用 ``training_view``（只有那個座位看得到的東西）；回放（games/game-XXX.json.gz）有雙方手牌，
是全知資訊，只給教練復盤用。``find_leaks`` 拿回放對照每個 ``obs``，檢查對手沒公開的手牌有沒有漏進去。
"""

from __future__ import annotations

import gzip
import json
import warnings
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from .. import schemas
from ..fileio import read_gzip, write_atomic
from . import prompt
from .prompt import deck_block, format_retry, opponent_name, render_request, system_prompt

SCHEMA = schemas.PILOT
SUFFIX = ".pilot.jsonl.gz"


def record_path(run_dir: Path, game: int) -> Path:
    return run_dir / "games" / f"game-{game:03d}{SUFFIX}"


def write_game(path: Path, lines: list[dict]) -> None:
    text = "".join(json.dumps(x, ensure_ascii=False, default=str) + "\n" for x in lines)
    write_atomic(path, gzip.compress(text.encode("utf-8"), compresslevel=6))


def read_game(path: Path) -> dict:
    """讀一局的訓練檔：{"game", "starts": {座位: 開局資料}, "decisions": [決策…]}。"""
    lines = [json.loads(x) for x in read_gzip(path).decode("utf-8").split("\n") if x.strip()]
    if not lines or lines[0].get("type") != "header":
        raise ValueError(f"{path.name} 不是 LLM 駕駛的訓練檔")
    head = lines[0]
    if head.get("schema") != SCHEMA:
        raise ValueError(f"{path.name} 的格式是 {head.get('schema')}，這版 DeckAnvil 讀的是 {SCHEMA}")
    return {
        "game": head.get("game"),
        "starts": {x["seat"]: x for x in lines if x.get("type") == "start"},
        "decisions": [x for x in lines if x.get("type") == "decision"],
    }


def read_start(path: Path, seat: int) -> dict | None:
    """一局的訓練檔裡，那個座位的開局資料；沒有就是 None。找到就停，不用讀完整局的決策。"""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            if line.strip() and (x := json.loads(line)).get("type") == "start" and x.get("seat") == seat:
                return x
    return None


def iter_decisions(run_dir: Path) -> Iterator[dict]:
    """一批結果裡的每個決策，依局號、決策順序；每筆多一個 start（那個座位那一局的開局資料）。"""
    for path in sorted((run_dir / "games").glob(f"game-*{SUFFIX}")):
        game = read_game(path)
        for d in game["decisions"]:
            yield dict(d, start=game["starts"].get(d["seat"]))


def opponent_cards(obs: dict) -> list[str]:
    """這一題的盤面上看得到的對手的牌（名稱，不重複）：戰場、墳墓場、放逐區、秀出來的手牌、堆疊。衍生物不算。

    bridge 把一局裡每一題的結果累積起來，存進 memory.known_cards；沒有這個欄位的舊紀錄，依序對每個 obs 呼叫就能補算。
    只看盤面：兩題之間出現又回到手牌或牌庫的牌不會算到；複製別人的牌顯示的是它現在的名稱。"""
    state = obs.get("state") or {}
    opp, field = state.get("opponent") or {}, state.get("battlefield") or {}
    mine, theirs = field.get("you") or [], field.get("opponent") or []
    # 戰場按操控者分，owner 只有跟操控者不同時才有
    cards = [c for c in theirs if c.get("owner") != "you"] + [c for c in mine if c.get("owner") == "opponent"]
    for zone in ("graveyard", "exile", "revealed_hand"):
        cards += opp.get(zone) or []
    not_theirs = {c.get("id") for c in mine + theirs} - {c.get("id") for c in cards if not c.get("token")}
    # 堆疊上的異能來源可能是衍生物，或對手操控的我方的牌
    cards += [x for x in state.get("stack") or [] if x.get("controller") == "opponent" and x.get("source") not in not_theirs]
    return list(dict.fromkeys(c["name"] for c in cards if c.get("name") and not c.get("token")))


def known_cards(start: dict) -> set[str]:
    """這個座位自己牌組裡的牌（prompt 不重複列出這些牌的規則敘述）。"""
    return {c["name"] for c in start["hello"].get("deck", [])}


class PromptVersionWarning(UserWarning):
    """紀錄的 prompt 格式版本跟現在的 prompt.py 不同。要當成錯誤處理時：
    ``warnings.simplefilter("error", PromptVersionWarning)``。"""


def is_external(start: dict) -> bool:
    """這一局的駕駛是不是外部策略伺服器（模型看到什麼由伺服器決定，沒有用 prompt.py）。"""
    return (start.get("pilot") or {}).get("backend") == "http"


def prompt_version(start: dict) -> str | None:
    """這一局的 prompt 是哪一版 prompt.py 組的；外部策略是 None。"""
    return None if is_external(start) else prompt.recorded_version(start.get("pilot"))


def _hides_opponent(start: dict) -> bool:
    """這一局的駕駛有沒有打開 hide_opponent（見 Backend.hide_opponent）。"""
    return bool((start.get("pilot") or {}).get("hide_opponent"))


def _check_version(start: dict) -> None:
    if is_external(start):
        raise ValueError("這一局的駕駛是外部策略伺服器，prompt 不是 prompt.py 組的，沒辦法重組；"
                         "伺服器當時收到的東西是紀錄裡的 hello、obs、memory")
    old = prompt_version(start)
    if old != prompt.VERSION:
        warnings.warn(f"紀錄的 prompt 格式是 {old}，現在的 prompt.py 是 {prompt.VERSION}：重組出來的文字不是模型當時看到的。"
                      "要原文請用紀錄裡存的 system、prompt（有開 keep_prompts 才有），或切回當時的 DeckAnvil",
                      PromptVersionWarning, stacklevel=3)


def rebuild_prompt(decision: dict, start: dict | None = None) -> str:
    """只用紀錄，照 prompt.py 重組當時送給模型的那一則訊息（跟 --keep-prompts 存的一樣）。
    紀錄的 prompt 格式版本跟現在不同時發出 PromptVersionWarning。"""
    start = start or decision["start"]
    _check_version(start)
    hidden = opponent_name(start["hello"]) if _hides_opponent(start) else None
    base = render_request(decision["obs"], (decision.get("memory") or {}).get("notes") or "", known_cards(start), hidden)
    # 答案不符合格式、又問了一次的，最後送出的那則多一段原因
    again = format_retry(decision["reasked"]) if decision.get("reasked") else ""
    return base + (decision.get("response") or {}).get("tactical_prompt", "") + again


def _game_results(run_dir: Path) -> dict[int, dict]:
    """run.json 裡每局的勝負和回合數（一局結束時公開的資訊）。"""
    try:
        meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {g["index"]: g for g in meta.get("games") or [] if isinstance(g, dict) and "index" in g}


# 訓練用的決策欄位：都是那個座位當時看得到、或是它自己產生的東西
VIEW_FIELDS = ("id", "attempt", "obs", "memory", "prompt", "response", "answer", "error", "reasked", "first_response",
               "status", "engine_error", "pay_fixed")


# skip_reason 的結果
NOT_PLAYED = "not_played"        # 模型的答案沒有照著打：被退回（retry、fallback），或交給 Forge AI（delegated）
FORGE_DETAILS = "forge_details"  # 選項裡有細節由 Forge 決定的動作
PAY_FIXED = "pay_fixed"          # 付款重問後還是寫錯，由程式補成付得清的


def skip_reason(decision: dict) -> str | None:
    """這一題不能當成「模型自己的決定」來學的原因；可以用時是 None。

    有 ``forge_decides_details`` 的動作就整題不用，不管模型選了什麼。prompt 第 2 版以前，要選模式、X 值、堆疊目標的牌
    都是這種動作，Forge AI 覺得不值得打就退回（docs/training-interface.md 的 A5）。只去掉被退回的題目，
    留下的就都是「手上有這張牌卻沒打」，模型會學成不打這些牌。"""
    if decision.get("status") != "ok":
        return NOT_PLAYED
    if decision.get("pay_fixed"):
        return PAY_FIXED
    if any(a.get("forge_decides_details") for a in decision["obs"].get("actions") or []):
        return FORGE_DETAILS
    return None


def training_view(run_dir: Path, seat: int, own_decisions: bool = False) -> Iterator[dict]:
    """一個座位在每一局看得到的東西，給訓練用；不讀回放，所以不會混進雙方手牌、牌庫順序這些全知資訊。

    每局一筆：{"game", "seat", "hello"（開局訊息：雙方玩家、自己的牌表）, "pilot"（駕駛設定）,
    "system"（送出的系統提示全文，沒開 keep_prompts 時是 None；決策裡的 prompt 也一樣）,
    "decisions"（每個決策的 VIEW_FIELDS）, "result"（{"outcome": win／loss／draw, "turns"}，沒有 run.json 時是 None）}。
    這個座位不是 LLM 駕駛的局會略過。

    own_decisions＝True：只留模型自己決定、而且照著打出來的題目（見 skip_reason），每局多一個
    "skipped"（{原因: 去掉幾題}）。整局都去掉時仍然有這一筆，decisions 是空的。"""
    results = _game_results(run_dir)
    for path in sorted((run_dir / "games").glob(f"game-*{SUFFIX}")):
        game = read_game(path)
        start = game["starts"].get(seat)
        if start is None:
            continue
        r = results.get(game["game"])
        result = None
        if r is not None:
            winner = r.get("winner")
            result = {"outcome": "draw" if winner is None else "win" if winner == seat else "loss", "turns": r.get("turns")}
        mine = [d for d in game["decisions"] if d["seat"] == seat]
        skipped = Counter(r for d in mine if (r := skip_reason(d))) if own_decisions else {}
        if own_decisions:
            mine = [d for d in mine if skip_reason(d) is None]
        yield {
            "game": game["game"], "seat": seat, "hello": start["hello"], "pilot": start["pilot"],
            "system": start.get("system"),
            "decisions": [{k: d.get(k) for k in VIEW_FIELDS} for d in mine],
            "result": result,
            **({"skipped": dict(skipped)} if own_decisions else {}),
        }


# obs 裡放卡牌 id 的欄位（Forge card id，跟回放的 Card.id 一樣）。候選目標的 ref 是牌時是整數，是玩家時是 "p0"。
_CARD_ID_KEYS = {"id", "card", "source", "attacker", "blocker", "defender", "attached_to", "ref"}
# 請求最外層的這些欄位不是卡牌（id 是決策編號）
_REQUEST_META = {"type", "id", "seat", "kind", "attempt", "log_index", "error"}
# 重問時附上的上一次回答（previous）是 bridge 的回答訊息：type、id（決策編號）是訊息本身的欄位，不是卡牌
_ANSWER_META = {"type", "id"}


def _card_ids(x, path: str) -> Iterator[tuple[int, str]]:
    """obs 裡出現的每個卡牌 id 和它的位置。"""
    if isinstance(x, dict):
        for k, v in x.items():
            p = f"{path}.{k}"
            if k in _CARD_ID_KEYS and isinstance(v, int) and not isinstance(v, bool):
                yield v, p
            elif k in ("blockers", "cards") and isinstance(v, list):
                for i, b in enumerate(v):
                    if isinstance(b, int) and not isinstance(b, bool):
                        yield b, f"{p}[{i}]"
                    else:
                        yield from _card_ids(b, f"{p}[{i}]")
            else:
                yield from _card_ids(v, p)
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from _card_ids(v, f"{path}[{i}]")


def _named_cards(x) -> Iterator[dict]:
    """obs 裡每個有名稱的卡牌物件（這個座位看得到的牌）。"""
    if isinstance(x, dict):
        if "name" in x and ("id" in x or "source" in x) and x.get("name"):
            yield x
        for v in x.values():
            yield from _named_cards(v)
    elif isinstance(x, list):
        for v in x:
            yield from _named_cards(v)


def _state_before(steps: list[dict], log_index) -> dict | None:
    """決策當下的盤面：log_index 是當時 GameLog 的筆數，最後一筆紀錄是 steps[log_index - 1]。"""
    if not steps:
        return None
    if not isinstance(log_index, int):
        return None
    before = [s for s in steps if s.get("i", 0) < log_index]
    return (before[-1] if before else steps[0]).get("state")


def _public_names(state: dict) -> set[str]:
    """回放盤面上公開區域（戰場、墳墓場、放逐區、指揮區、堆疊）的牌名。"""
    names = set()
    for p in state.get("players") or []:
        for zone in ("battlefield", "graveyard", "exile", "command"):
            names.update(c.get("name") for c in (p.get("zones") or {}).get(zone) or [] if c.get("name"))
    names.update(x.get("name") for x in state.get("stack") or [] if x.get("name"))
    return names


def decision_leaks(obs: dict, state: dict, seat: int, own_deck: set[str]) -> list[dict]:
    """對照回放的全知盤面，找出 obs 裡不該看到的對手手牌。

    - 對手手牌（沒有出現在 obs 的 revealed_hand 裡）的 id 出現在 obs 任何地方；
    - 對手手牌的名稱出現在 card_texts 或候選目標的說明，但那個名稱不是公開的牌、也不在自己的牌表裡。"""
    opp = next((p for p in state.get("players") or [] if p.get("seat") == 1 - seat), None)
    hand = [c for c in ((opp or {}).get("zones") or {}).get("hand") or [] if isinstance(c, dict)]
    if not hand:
        return []
    revealed = {c.get("id") for c in ((obs.get("state") or {}).get("opponent") or {}).get("revealed_hand") or []}
    hidden = {c["id"]: c.get("name") for c in hand if c.get("id") is not None and c.get("id") not in revealed}
    if not hidden:
        return []
    body = {k: v for k, v in obs.items() if k not in _REQUEST_META}
    if isinstance(body.get("previous"), dict):
        body["previous"] = {k: v for k, v in body["previous"].items() if k not in _ANSWER_META}
    leaks = [{"card": hidden[cid], "card_id": cid, "where": path.lstrip(".")}
             for cid, path in _card_ids(body, "") if cid in hidden]
    # 名稱：obs 裡看得到的牌、公開區域、最近的公開 log、自己的牌表都可以合法提到這個名稱
    seen = {c["name"] for c in _named_cards(body)} | _public_names(state) | own_deck
    recent = "\n".join(str(x) for x in obs.get("recent") or [])
    texts = set((obs.get("card_texts") or {}).keys())
    targets = [str(c.get("text", "")) for a in obs.get("actions") or []
               for x in (a, *((a.get("modes") or {}).get("options") or [])) for t in x.get("targets") or []
               for c in t.get("candidates") or []]
    for name in {n for n in hidden.values() if n} - seen:
        if name in recent:
            continue
        if name in texts:
            leaks.append({"card": name, "card_id": None, "where": f"card_texts.{name}"})
        if any(name in t for t in targets):
            leaks.append({"card": name, "card_id": None, "where": "actions[].targets[].candidates[].text"})
    return leaks


def find_leaks(run_dir: Path) -> list[dict]:
    """拿回放（全知）對照訓練檔的每個 obs，回傳洩漏清單（空的就是沒有）：
    [{"game", "seat", "id"（決策編號）, "card", "card_id", "where"}]。沒有回放的局略過。"""
    out = []
    for path in sorted((run_dir / "games").glob(f"game-*{SUFFIX}")):
        game = read_game(path)
        replay = path.with_name(path.name.removesuffix(SUFFIX) + ".json.gz")
        if not replay.exists():
            continue
        steps = json.loads(read_gzip(replay)).get("steps") or []
        decks = {seat: known_cards(st) for seat, st in game["starts"].items()}
        for d in game["decisions"]:
            state = _state_before(steps, d["obs"].get("log_index"))
            if state is None:
                continue
            for leak in decision_leaks(d["obs"], state, d["seat"], decks.get(d["seat"], set())):
                out.append({"game": game["game"], "seat": d["seat"], "id": d["id"], **leak})
    return out


def rebuild_system(start: dict) -> str:
    """重組系統提示：固定的說明、額外指示、賽前筆記、雙方牌表。Claude 後端是同樣的兩段分開送（後一段當快取前綴）。
    紀錄的 prompt 格式版本跟現在不同時發出 PromptVersionWarning。"""
    _check_version(start)
    return system_prompt(start["pilot"].get("instructions") or "", start["pilot"].get("cheatsheet_text") or "") + "\n\n" + deck_block(start["hello"], _hides_opponent(start))
