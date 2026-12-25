"""開局前的小抄 deckanvil cheatsheet：駕駛模型自己看牌表提出組合技，每一條都要在 Forge 裡自己打成一次，
通過的才寫進小抄。說明見 docs/cheatsheet.md。

流程：問模型（提案）→ 靜態檢查（牌在不在牌表裡、張數、宣稱的結果查不查得出來）→ 逐條試打（combo.run_trial，
同一個模型當駕駛）→ 沒過的連同原因一起回給模型重寫一次 → 再檢查、再試打，還是沒過就丟掉。

小抄上寫的打法和結果都是 Forge 看到的，不是模型說的。
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import combo, schemas
from .combo import Combo
from .deck import parse_deck
from .fileio import write_atomic
from .forge import ForgeEnv, deck_tokens
from .pilot import records
from .pilot.backends import Backend
from .pilot.prompt import estimate_tokens, fit_text
from .rollout import JobError
from .viewer import recorder

MAX_COMBOS = 5
MAX_HAND, MAX_BATTLEFIELD = 7, 10
# 對手是空場，所以只收看自己這邊和對手生命、牌庫的宣稱
CLAIM_TYPES = ("opp_life_lost", "life_gained", "opp_library_lost", "win", "on_battlefield", "power", "counters")
START_ZONES = ("hand", "battlefield", "graveyard")

SYSTEM = """\
你是萬智牌牌手，正在開局前研究自己的牌組。請找出這副牌裡「一個回合內打得出來」的組合（兩三張牌一起用，效果比分開用好），
之後每一條都會讓你在遊戲引擎裡實際打一次：對手是空場、不做任何事，從你的第一主階段開始，場上的牌沒有召喚失調。
引擎看到宣稱的結果真的發生，這一條才算數；打不出來的會被丟掉。所以只寫你確定打得出來的，寧可少不要錯。

只輸出一個 JSON 物件，不要有其他文字：
{"combos": [{
  "name": "短名稱",
  "hand": ["手上要有的牌", "…"],
  "battlefield": ["場上要有的牌（包含需要的地，一張寫一次）", "…"],
  "graveyard": [],
  "how": "一句話：照什麼順序打、指定什麼",
  "claims": [{"type": "opp_life_lost", "at_least": 5}]
}]}

規則：
- 牌名要跟牌表完全一樣，每張牌用的張數不能超過牌表上的張數。手牌最多 %(hand)d 張，場上最多 %(battlefield)d 張。
- 場上可以放這副牌做得出來的衍生物（牌表後面有列），一個寫一次，名稱照抄。手牌和墳墓場不行。
- 法術力要夠：battlefield 裡的地要付得起這個回合要打的每一張牌。
- claims 至少一項，type 只能是：
  - opp_life_lost：對手少幾點生命（at_least）
  - life_gained：自己多幾點生命（at_least）
  - opp_library_lost：對手的牌庫少幾張（at_least）
  - win：這個回合內獲勝
  - on_battlefield：自己戰場上有幾張這個名稱的牌，衍生物也算（name、at_least）
  - power：自己這個名稱的生物力量至少多少（name、at_least）
  - counters：自己這個名稱的牌上有幾個某種指示物（name、counter、at_least）
- 最多 %(max)d 條。不要重述牌的規則敘述。"""

REWRITE = """\
下面這幾條沒有通過。請照原因修改後重寫（改起手條件、改宣稱的結果，或換成別的組合），確定不成立的就不要再寫。
輸出格式跟之前一樣，只輸出一個 JSON 物件，最多 %(max)d 條。

%(failed)s"""

# Forge AI 替駕駛做的選擇，小抄上怎麼稱呼。沒列到的寫 Forge 的方法名稱
FORGE_CHOICES = {"arrangeForScry": "占卜", "arrangeForSurveil": "刺探", "confirmTrigger": "可選的觸發要不要用",
                 "confirmAction": "可選的效果要不要用", "chooseOptionalCosts": "要不要付可選的費用", "triggerTargets": "觸發式異能的目標",
                 "chooseTargetsFor": "異能的目標", "orderSimultaneousSa": "觸發的順序",
                 "orderAndPlaySimultaneousSa": "觸發的順序", "chooseSingleEntityForEffect": "效果要選的牌",
                 "chooseCardsForEffect": "效果要選的牌", "chooseNumber": "數字", "chooseBinary": "二選一",
                 "payManaOptional": "要不要付額外的費用", "payCost": "付費用選的牌", "assignCombatDamage": "戰鬥傷害的分配"}

GOAL = "這是一次試打，不是正式對局。請在這個回合示範這個組合：%(how)s（用到 %(cards)s）。做完就讓過。"


# 回答讀不出來、再問一次時接在同一題後面
RETRY = '請重新回答：只輸出一個 JSON 物件 {"combos": […]}，前後不要加說明。'
RETRY_SHORTER = '上一次還沒寫完就到了長度上限。這次想短一點、只寫最有把握的一兩條，把 JSON 完整寫出來。'

_NAMES = {"type": "array", "items": {"type": "string"}}
# 提案的格式（用它限制輸出，一定是合法的 JSON）。內容對不對由 check_proposal 檢查
PROPOSAL_SCHEMA = {"type": "object", "required": ["combos"], "properties": {"combos": {"type": "array", "items": {
    "type": "object", "required": ["name", "hand", "battlefield", "how", "claims"], "properties": {
        "name": {"type": "string"}, "hand": _NAMES, "battlefield": _NAMES, "graveyard": _NAMES, "how": {"type": "string"},
        "claims": {"type": "array", "items": {"type": "object", "required": ["type"], "properties": {
            "type": {"type": "string", "enum": list(CLAIM_TYPES)}, "at_least": {"type": "integer"},
            "name": {"type": "string"}, "counter": {"type": "string"}}}}}}}}}


def strict_schema(schema: Any) -> Any:
    """改寫成嚴格模式收的樣子（OpenAI 相容伺服器、Claude）：每個欄位都必填、不准多填，原本可以不寫的改成可以填 null。"""
    if not isinstance(schema, dict):
        return schema
    if schema.get("type") == "array":
        return {**schema, "items": strict_schema(schema["items"])}
    if schema.get("type") != "object":
        return schema
    need, props = schema.get("required", []), {}
    for name, s in schema["properties"].items():
        s = strict_schema(s)
        props[name] = s if name in need or s["type"] == "array" else {**s, "type": [s["type"], "null"]}  # 清單沒有就寫 []
    return {**schema, "properties": props, "required": list(props), "additionalProperties": False}


class SheetError(RuntimeError):
    """小抄寫不出來：模型沒有回應、回的不是 JSON…"""


Ask = Callable[[str, str], dict]  # （系統提示, 問題）→ {"text", "usage", "cost", "seconds", …}


def profile_ask(profile: dict) -> Ask:
    """用駕駛設定裡的模型回答一個自由的問題（跟 AI 分析報告同一套呼叫方式）。"""
    from . import report

    quiet = lambda text, status: None  # noqa: E731
    # 思考也算在輸出上限裡：留給思考和答案的空間要夠，不然答案寫到一半被截斷
    room = max(report.num_ctx(profile) - 4096, report.OUTPUT_TOKENS * 2)
    strict = strict_schema(PROPOSAL_SCHEMA)
    runners = {"ollama": lambda s, u: report._run_ollama(profile, s, u, quiet, max_tokens=room, schema=PROPOSAL_SCHEMA),
               "openai": lambda s, u: report._run_openai(profile, s, u, quiet, max_tokens=room, schema=strict),
               "claude": lambda s, u: report._run_claude(profile, s, u, quiet, schema=strict)}
    if profile.get("backend") not in runners:
        raise JobError("寫小抄的駕駛要是本機模型（Ollama）、OpenAI 相容伺服器或 Claude API")

    def ask(system: str, user: str) -> dict:
        try:
            return runners[profile["backend"]](system, user)
        except report.ReportError as e:
            raise SheetError(str(e)) from None
    return ask


# ---------------------------------------------------------------------- 提案和靜態檢查

def deck_listing(cards: list[dict], tokens: dict[str, str] | None = None) -> str:
    lines = ["我的主牌（張數、名稱、費用、類別、規則敘述）："]
    for c in sorted(cards, key=lambda c: (str(c.get("type", "")).startswith("Basic"), c["name"])):
        text = (c.get("text") or "").replace("\n", " / ")
        lines.append(f"- {c['count']} {c['name']} {c.get('cost', '')} — {c.get('type', '')} — {text}")
    if tokens:
        lines.append(f"這副牌做得出來的衍生物：{'、'.join(sorted(tokens))}")
    return "\n".join(lines)


def _token(name: str, tokens: dict[str, str]) -> str | None:
    """模型寫的衍生物名稱（Treasure token、treasure 都收）→ Forge 的名稱；這副牌做不出來是 None。"""
    key = lambda s: re.sub(r"\s+tokens?$", "", s.strip().lower())  # noqa: E731
    return next((t for t in tokens if key(t) == key(name)), None)


def parse_proposals(text: str, limit: int) -> list[dict]:
    """模型的回答 → 提案的清單（還沒檢查）。前後有多餘的文字或 ``` 也收。"""
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if start >= 0 else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("combos"), list):
        raise SheetError(f"模型的回答不是 {{\"combos\": […]}} 的 JSON：{text[:200]!r}")
    return [c for c in data["combos"] if isinstance(c, dict)][:limit]


def check_proposal(raw: dict, deck: dict[str, int], tokens: dict[str, str] | None = None) -> tuple[Combo | None, str | None]:
    """靜態檢查一條提案（不開 Forge）。回傳（可以試打的組合技, None）或（None, 原因）。deck 是牌名 → 張數，
    tokens 是這副牌做得出來的衍生物（名稱 → Forge 的腳本）；場上的衍生物在盤面裡寫成 T:腳本名稱。"""
    tokens = tokens or {}
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, "沒有 name"
    zones: dict[str, list[str]] = {}
    for z in START_ZONES:
        cards = raw.get(z, [])
        if not isinstance(cards, list) or not all(isinstance(c, str) for c in cards):
            return None, f"{z} 要是牌名的陣列"
        # 小模型有時會在牌名之間夾一段中文或日文（「打出的牌」），不是在寫牌，拿掉再看；拼錯的牌名不猜
        zones[z] = [c.strip() for c in cards if c.strip() in deck or re.search(r"[A-Za-z]", c)]
    # 衍生物換成 Forge 的名稱；同名的牌（真的有這張牌）優先
    zones["battlefield"] = [c if c in deck else _token(c, tokens) or c for c in zones["battlefield"]]
    if not zones["hand"] and not zones["battlefield"]:
        return None, "hand 和 battlefield 都是空的"
    used = Counter(c for z in START_ZONES for c in zones[z])
    made = {c for c in zones["battlefield"] if c in tokens and c not in deck}
    used = Counter({c: n for c, n in used.items() if c not in made})
    if moved := sorted(made & {c for z in ("hand", "graveyard") for c in zones[z]}):
        return None, f"衍生物只能在場上：{'、'.join(moved)}"
    if unknown := sorted(c for c in used if c not in deck):
        return None, f"牌表裡沒有：{'、'.join(unknown)}"
    if over := sorted(c for c, n in used.items() if n > deck[c]):
        return None, "用的張數超過牌表：" + "、".join(f"{c}（用 {used[c]} 張，牌表 {deck[c]} 張）" for c in over)
    if len(zones["hand"]) > MAX_HAND or len(zones["battlefield"]) > MAX_BATTLEFIELD:
        return None, f"手牌最多 {MAX_HAND} 張、場上最多 {MAX_BATTLEFIELD} 張"
    claims = raw.get("claims")
    if not isinstance(claims, list) or not claims:
        return None, "claims 至少要一項"
    cleaned = []
    for c in claims:
        if not isinstance(c, dict) or c.get("type") not in CLAIM_TYPES or c.get("side", "me") != "me":
            return None, f"claims 的 type 只能是 {'、'.join(CLAIM_TYPES)}，而且只能看自己這邊"
        # 這個種類用不到的欄位不算錯（輸出格式列了 name、counter，模型常常每一項都填）
        need, _ = combo.CLAIMS[c["type"]]
        c = {k: v for k, v in c.items() if k in ("type", "at_least", *need) and v not in ("", None)}
        if isinstance(c.get("name"), str) and c["name"] not in deck:
            c["name"] = _token(c["name"], tokens) or c["name"]
        cleaned.append(c)
        try:
            combo._claim(c, "claims")
        except JobError as e:
            return None, str(e)
    claims = cleaned
    how = raw.get("how")
    if not isinstance(how, str) or not how.strip():
        return None, "沒有 how"
    how = re.sub(r"\s+", " ", how).strip()[:200]
    cards = "、".join(dict.fromkeys(c for z in ("hand", "battlefield", "graveyard") for c in zones[z]))
    board = {**zones, "battlefield": [combo.TOKEN + tokens[c] if c in made else c for c in zones["battlefield"]]}
    return Combo(name.strip()[:40], {z: board[z] for z in START_ZONES if board[z]}, {}, claims, None,
                 GOAL % {"how": how, "cards": cards}), None


# ---------------------------------------------------------------------- 小抄的文字

def _count(cards: list[str]) -> str:
    return "、".join(f"{c}×{n}" if n > 1 else c for c, n in Counter(cards).items())


def _start(me: dict, tokens: dict[str, str]) -> dict:
    """起始條件，衍生物寫回名稱。"""
    names = {combo.TOKEN + script: name for name, script in tokens.items()}
    return {z: [names.get(c, c) for c in cards] for z, cards in me.items()}


def _result(c: dict) -> str:
    n, name = c["observed"], c.get("name", "")
    return {"opp_life_lost": f"對手少 {n} 點生命", "life_gained": f"自己多 {n} 點生命",
            "opp_library_lost": f"對手的牌庫少 {n} 張", "win": "這個回合獲勝",
            "on_battlefield": f"戰場上有 {n} 張 {name}", "power": f"{name} 的力量到 {n}",
            "counters": f"{name} 上有 {n} 個 {c.get('counter', '')} 指示物"}[c["type"]]


def fit(entries: list[dict], tokens: int | None) -> tuple[str, str]:
    """照模型放得下的長度選寫法：回傳（文字, "full"／"short"／"cut"）。

    放得下就用完整的打法；放不下改用模型寫的一句話打法；還是放不下就從後面整條拿掉，註明少了幾條。"""
    text = render(entries)
    if tokens is None or estimate_tokens(text) <= tokens:
        return text, "full"
    for n in range(len(entries), 0, -1):
        text = render(entries[:n], short=True)
        if n < len(entries):
            text += f"\n（還有 {len(entries) - n} 條，這個模型的 context 放不下，略過）"
        if estimate_tokens(text) <= tokens:
            return text, "short" if n == len(entries) else "cut"
    return fit_text(render(entries[:1], short=True), tokens), "cut"


def render(entries: list[dict], *, short: bool = False) -> str:
    """給駕駛看的小抄文字。沒有通過的組合技時是空字串。short：打法只寫模型的一句話，不列每一步。"""
    if not entries:
        return ""
    lines = ["開局前你自己驗證過的組合（每一條都在遊戲引擎裡實際打成過，對手空場時的結果）："]
    for i, e in enumerate(entries, 1):
        need = "；".join(f"{label} {_count(e['start'][z])}" for z, label in
                        (("hand", "手上"), ("battlefield", "場上"), ("graveyard", "墳墓場")) if e["start"].get(z))
        lines += [f"{i}. {e['name']}", f"   需要：{need}", f"   打法：{e['how'] if short and e.get('how') else ' → '.join(e['played'])}",
                  f"   結果：{'、'.join(_result(c) for c in e['claims'])}"]
        if e.get("forge_chose"):
            kinds = "、".join(dict.fromkeys(FORGE_CHOICES.get(c["method"], c["method"]) for c in e["forge_chose"]))
            lines.append(f"   註：試打時{kinds}是遊戲引擎替你決定的，正式對局也一樣，結果可能因此不同")
    return "\n".join(lines)


def leftover(c: Combo, trial: dict, cards: list[dict]) -> str:
    """試打結束時 Forge 盤面上還剩什麼：哪些起始手牌沒打出來、還有幾塊地沒用。模型靠它分辨是法術力不夠還是算錯結果。

    只說事實，不在試打前用費用總和擋掉提案：減費、替代費用、會產法術力的牌都可能讓看起來不夠的組合成立。"""
    if not trial["steps"]:
        return ""
    me = trial["steps"][-1]["board"]["players"][0]
    info = {x["name"]: x for x in cards}
    unplayed = Counter(me["hand"]) & Counter(c.me.get("hand", []))
    lands = [x for x in me["battlefield"] if "Land" in str(info.get(x["name"], {}).get("type", ""))]
    free = sum(1 for x in lands if not x.get("tapped"))
    hand = ("手上沒打出來的：" + "、".join(f"{n} {info.get(n, {}).get('cost', '')}".strip() for n in unplayed.elements())
            if unplayed else "起始手牌都打出來了")
    mana = f"場上 {len(lands)} 塊地" + ("都用完了，要再付任何費用得多擺地" if lands and not free else f"還有 {free} 塊沒用")
    return f"{hand}；{mana}"


# ---------------------------------------------------------------------- 整條流程

def make_sheet(deck: Path, env: ForgeEnv, ask: Ask, make_backend: Callable[[], Backend], out: Path, *,
               max_combos: int = MAX_COMBOS, max_decisions: int = combo.MAX_DECISIONS,
               cache_dir: Path = recorder.DEFAULT_CACHE, javac: str | None = None,
               log: Callable[[str], None] = print) -> dict:
    """寫一副牌的小抄，存成 out/cheatsheet.json，回傳它的內容。ask 問模型提案，make_backend 給試打用的駕駛。"""
    t0 = time.monotonic()
    parsed = parse_deck(deck)
    cards = [{"name": e.name, "count": e.count} for e in parsed.main]
    out.mkdir(parents=True, exist_ok=True)
    runner = combo.open_runner(env, [c["name"] for c in cards] + combo.DEFAULT_LIBRARY, out, cache_dir=cache_dir, javac=javac)
    asks: list[dict] = []
    entries: list[dict] = []
    rejected: list[dict] = []
    pilot: dict | None = None
    room: int | None = None  # 這個模型的打牌指示放得下多少 token（試打開局時算的）
    trials = 0

    def save_asks() -> None:
        write_atomic(out / "asks.json", json.dumps(asks, ensure_ascii=False, indent=1))

    def question(system: str, user: str) -> list[dict]:
        """問模型一次；回答讀不出來（不是 JSON、被截斷、空的）就附上原因再問一次。每次的原文都存在 asks.json。"""
        text = user
        for attempt in (1, 2):
            t1 = time.monotonic()
            got = ask(system, text)
            asks.append({"user": text, "response": got.get("text", ""), "usage": got.get("usage") or {},
                         "cost": got.get("cost") or 0.0, "truncated": bool(got.get("truncated")),
                         "seconds": round(time.monotonic() - t1, 1)})
            save_asks()
            try:
                if not (got.get("text") or "").strip():
                    raise SheetError("模型沒有寫出任何內容")
                return parse_proposals(got["text"], max_combos)
            except SheetError as e:
                why = f"{e}{'（輸出被截斷）' if got.get('truncated') else ''}"
                if attempt == 2:
                    raise SheetError(f"{why}。原文在 {out / 'asks.json'}") from None
                log(f"回答讀不出來，附上原因再問一次：{why[:120]}")
                how = RETRY_SHORTER if got.get("truncated") else RETRY
                text = f"{user}\n\n上一次的回答讀不出來：{why}\n{how}"
        raise AssertionError

    def attempt(proposals: list[dict], round_: int) -> list[dict]:
        """檢查並試打一批提案；回傳沒過的（提案原文加原因）。"""
        nonlocal pilot, room, trials
        failed = []
        for raw in proposals:
            name = str(raw.get("name") or "（沒有名稱）")[:40]
            c, problem = check_proposal(raw, counts, tokens)
            if c is not None and c.name in {e["name"] for e in entries}:
                c, problem = None, "跟已經通過的組合同名"
            if c is None:
                log(f"{name}：靜態檢查沒過（{problem}）")
                failed.append({"name": name, "round": round_, "stage": "static", "reason": "static", "detail": problem,
                               "proposal": raw})
                continue
            backend = make_backend()
            pilot = pilot or {k: v for k, v in backend.config().items() if k != "instructions"}
            log(f"{c.name}：試打中…")
            try:
                r = combo.run_trial(runner, c, backend, deck=forge_cards, max_decisions=max_decisions,
                                    record=out / "trials" / f"trial-{trials:03d}{records.SUFFIX}", strict=False,
                                    on_step=lambda s: log(f"  {s['phase'] or '-'} {s['kind']} → {s['choice']}"
                                                          + (f"｜{s['error']}" if s["error"] else "")))
            finally:
                backend.close()
            room = backend.room
            trials += 1
            if r["status"] == "pass":
                log(f"{c.name}：通過")
                entries.append({"name": c.name, "start": _start(c.me, tokens), "how": raw.get("how"), "claims": r["claims"],
                                "played": [s["choice"] for s in r["steps"] if not s["auto"] and s["status"] == "ok"
                                           and not s["choice"].startswith(("讓過", "不攻擊", "不阻擋"))],
                                "forge_chose": r["forge_chose"], "round": round_, "decisions": r["decisions"], "seconds": r["seconds"],
                                "record": r.get("record")})
            else:
                log(f"{c.name}：沒通過（{r['reason']}）{r['detail']}")
                failed.append({"name": c.name, "round": round_, "stage": "trial", "reason": r["reason"],
                               "detail": r["detail"], "left": leftover(c, r, forge_cards), "proposal": raw, "record": r.get("record"),
                               "played": [s["choice"] for s in r["steps"] if not s["auto"]]})
        return failed

    try:
        forge_cards, missing = combo.forge_deck(runner, cards)
        if missing:
            raise JobError(f"Forge 沒有牌表裡的這些牌：{'、'.join(missing)}")
        counts = {c["name"]: c["count"] for c in forge_cards}
        tokens = deck_tokens(env, counts)
        deck_text = deck_listing(forge_cards, tokens)
        system = SYSTEM % {"hand": MAX_HAND, "battlefield": MAX_BATTLEFIELD, "max": max_combos}
        log("問模型：這副牌有哪些組合…")
        failed = attempt(question(system, deck_text), 1)
        if failed:
            log(f"{len(failed)} 條沒過，請模型重寫一次…")
            listing = "\n\n".join(f"{json.dumps(f['proposal'], ensure_ascii=False)}\n沒通過的原因：{f['detail']}"
                                  + (f"\n你實際打的：{' → '.join(f['played'])}" if f.get("played") else "")
                                  + (f"\n打完的時候：{f['left']}" if f.get("left") else "")
                                  for f in failed)
            rejected += failed
            user = deck_text + "\n\n" + REWRITE % {"max": len(failed), "failed": listing}
            try:
                rejected += attempt(question(system, user)[:len(failed)], 2)
            except SheetError as e:  # 重寫失敗不影響已經通過的
                log(f"重寫沒有成功：{e}")
    finally:
        runner.close()
    text, length = fit(entries, room)
    if length != "full":
        log(f"完整的小抄放不進這個模型的 context（約能放 {room:,} token），改用" + ("精簡的寫法" if length == "short" else "精簡的寫法，只留前面幾條"))
    state = {"schema": schemas.CHEATSHEET, "deck": {"name": parsed.name, "file": deck.name, "cards": forge_cards},
             "pilot": pilot, "environment": combo._environment(env), "max_combos": max_combos,
             "combos": entries, "rejected": rejected, "text": text, "length": length, "room": room,
             "full_text": render(entries), "system": system, "asks": asks,
             "seconds": round(time.monotonic() - t0, 1)}
    write_atomic(out / "cheatsheet.json", json.dumps(state, ensure_ascii=False, indent=1))
    write_atomic(out / "cheatsheet.txt", text + ("\n" if text else ""))
    return state


def read_sheet(path: Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != schemas.CHEATSHEET:
        raise ValueError(f"{path} 不是小抄（{schemas.CHEATSHEET}）")
    return data
