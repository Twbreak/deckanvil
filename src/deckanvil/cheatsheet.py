"""開局前的小抄 deckanvil cheatsheet：駕駛模型讀自己的牌表，整理「這副牌的牌和牌之間怎麼串」。說明見 docs/cheatsheet.md。

小抄寫四件事：主軸、每張牌的角色、誰帶動誰（附牌面原文）、不要做的事。不是「擺好這個盤面、照這幾步打」。

流程：問模型 → 靜態檢查（牌在不在牌表裡、引用的原文是不是牌面上的字）→ 每一條串聯在 Forge 裡驗證 A 會不會帶動 B
（synergy.Checker，由程式操作，不靠模型打牌）→ 引用不對和 Forge 沒看到反應的，連同原因請模型重讀一次。
Forge 沒看到反應不代表串聯是錯的，所以重讀後模型還是認為對的會留著，另外列成「還沒驗證」。
"""

from __future__ import annotations

import difflib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import combo, schemas, synergy
from .deck import parse_deck
from .fileio import write_atomic
from .forge import ForgeEnv, deck_tokens
from .pilot.backends import Backend
from .pilot.prompt import estimate_tokens, fit_text
from .rollout import JobError
from .viewer import recorder

MAX_LINKS = 12
MAX_ROLES, MAX_AVOID = 6, 5
MIN_ANSWER = 2048  # 思考加回答至少要留這麼多 token；留不出來就不問，問了也只會被截斷
PROMPT_MARGIN = 512  # prompt 的 token 數是估的（estimate_tokens），對話格式也佔一點，多留這些才不會超過 context
QUOTE_LIKE = 0.8  # 引用跟牌面某一句像到這個程度，就當成抄錯幾個字，換成牌面的原文

SYSTEM = """\
你是萬智牌牌手，正在開局前研究自己的牌組。請整理出這副牌的牌和牌之間怎麼互相帶動，讓你對局時看到其中一張就知道要配哪一張。
不要寫固定的盤面和一步一步的打法，也不要重述單張牌的功能。

只輸出一個 JSON 物件，不要有其他文字：
{
  "plan": "一兩句話：這副牌靠什麼贏、整副牌繞著哪件事轉",
  "roles": [{"role": "角色名稱", "does": "這個角色做什麼", "cards": ["牌名", "…"]}],
  "links": [{"card": "在等某件事的牌", "waits_quote": "它牌面上寫著在等什麼的那一句，照抄英文原文",
             "fed_by": [{"card": "能讓那件事發生的另一張牌", "quote": "那張牌面上造成這件事的那一句，照抄英文原文",
                         "effect": "一句話：這張牌做了什麼，所以前面那張得到什麼"}]}],
  "avoid": [{"card": "牌名", "text": "一句話：不要做什麼、為什麼", "quote": "牌面上的根據，照抄英文原文"}]
}

規則：
- links 的想法：先找「在等某件事」的牌（Whenever、When、As long as、額外費用、要犧牲或指定自己的東西），
  再一張一張看牌表裡的其他牌，哪些會讓那件事發生（做出衍生物、讓東西死掉、放指示物、把牌送進墳墓場、下地…），全部列進 fed_by。
- roles：做同一件事、可以互相代替的牌放在同一個角色。一張牌可以有好幾個角色。最多 %(roles)d 個。
- fed_by 只寫別的牌，不寫它自己；衍生物寫做出它的那張牌。只是顏色相同、都很強、都能打傷害的不算。
  所有 fed_by 加起來最多 %(links)d 張，最重要、最常用到的寫前面。
- avoid：自己的牌互相妨礙、容易浪費的用法，最多 %(avoid)d 條，沒有就給 []。
- 牌名要跟牌表完全一樣。引用只抄一句，不要改寫、不要翻譯。
- 只根據牌面寫，沒有把握的就不要寫。"""

REWRITE = """\
下面這幾條串聯有問題（from 是餵的牌，to 是在等的牌）。請重新讀這兩張牌的牌面，再決定每一條要改、要換成別的，還是拿掉：
- 引用不對的：照抄牌面上的那一句。
- 遊戲引擎沒看到反應的：先確認 to 真的會因為 from 做的事而有反應（類別對不對、是你的還是對手的、是不是每次都觸發）。
  讀完還是確定成立（例如要跨回合才看得到）就照原樣再寫一次。
輸出格式一樣，但 plan 給空字串，roles、avoid 給 []，links 只寫這幾條，fed_by 加起來最多 %(max)d 張。

%(failed)s"""

# 回答讀不出來、再問一次時接在同一題後面
RETRY = '請重新回答：只輸出一個 JSON 物件 {"plan", "roles", "links", "avoid"}，前後不要加說明。'
RETRY_SHORTER = '上一次還沒寫完就到了長度上限。這次想短一點、links 只寫最重要的四五張牌，把 JSON 完整寫出來。'

_TEXT = {"type": "string"}


def _object(**fields: dict) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _list(item: dict) -> dict:
    return {"type": "array", "items": item}


def notes_schema(names: list[str]) -> dict:
    """回答的格式（用它限制輸出，一定是合法的 JSON）。牌名只能從 names 選，拼不錯。每個欄位都必填、不准多填，
    嚴格模式的服務也收。內容對不對由 check_* 檢查。"""
    card = {"type": "string", "enum": names}
    return _object(plan=_TEXT, roles=_list(_object(role=_TEXT, does=_TEXT, cards=_list(card))),
                   links=_list(_object(card=card, waits_quote=_TEXT, fed_by=_list(_object(card=card, quote=_TEXT, effect=_TEXT)))),
                   avoid=_list(_object(card=card, text=_TEXT, quote=_TEXT)))


class SheetError(RuntimeError):
    """小抄寫不出來：模型沒有回應、回的不是 JSON…"""


Ask = Callable[[str, str, dict], dict]  # （系統提示, 問題, 回答的 JSON schema）→ {"text", "usage", "cost", "seconds", …}


def _context(profile: dict) -> int:
    """這組設定的模型 context 有多長。OpenAI 相容伺服器有說（vLLM）就用它的，不然用設定裡填的，跟打牌時一樣。"""
    from . import report
    from .pilot import openai_compat

    if profile["backend"] != "openai":
        return report.num_ctx(profile)
    served = openai_compat.list_models(profile["base_url"]).get("models") or [] if profile.get("base_url") else []
    known = next((m.get("max_model_len") for m in served if m["id"] == profile.get("model")), None)
    return int(known or profile.get("num_ctx") or 16384)


def profile_ask(profile: dict) -> Ask:
    """用駕駛設定裡的模型回答一個自由的問題（跟 AI 分析報告同一套呼叫方式）。"""
    from . import report

    quiet = lambda text, status: None  # noqa: E731
    context: list[int] = []  # 問第一題時才查，查一次就好

    def room(system: str, user: str) -> int:
        """這一題的 prompt 之外，context 還剩多少給思考和回答。prompt 加回答超過 context 時，vLLM 會直接回 400。"""
        if not context:
            context.append(_context(profile))
        prompt = estimate_tokens(system) + estimate_tokens(user)
        left = context[0] - prompt - PROMPT_MARGIN
        if left < MIN_ANSWER:
            raise SheetError(f"牌表和說明約 {prompt:,} token，回答至少要留 {MIN_ANSWER:,}，這個模型的 context（{context[0]:,}）放不下。"
                             "請調大 context 長度，或換 context 比較大的模型")
        return left

    runners = {"ollama": lambda s, u, f: report._run_ollama(profile, s, u, quiet, max_tokens=room(s, u), schema=f),
               "openai": lambda s, u, f: report._run_openai(profile, s, u, quiet, max_tokens=room(s, u), schema=f),
               "claude": lambda s, u, f: report._run_claude(profile, s, u, quiet, schema=f),
               **{p: lambda s, u, f: report._run_platform(profile, s, u, quiet, schema=f) for p in ("chatgpt", "gemini")}}
    if profile.get("backend") not in runners:
        raise JobError("寫小抄的駕駛要是本機模型（Ollama）、OpenAI 相容伺服器，或 Claude、ChatGPT、Gemini 的 API")

    def ask(system: str, user: str, schema: dict) -> dict:
        try:
            return runners[profile["backend"]](system, user, schema)
        except report.ReportError as e:
            raise SheetError(str(e)) from None
    return ask


# ---------------------------------------------------------------------- 讀回答和靜態檢查

def deck_listing(cards: list[dict], tokens: dict[str, str] | None = None) -> str:
    lines = ["我的主牌（張數、名稱、費用、類別、規則敘述）："]
    for c in sorted(cards, key=lambda c: (str(c.get("type", "")).startswith("Basic"), c["name"])):
        text = (c.get("text") or "").replace("\n", " / ")
        lines.append(f"- {c['count']} {c['name']} {c.get('cost', '')} — {c.get('type', '')} — {text}")
    if tokens:
        lines.append(f"這副牌做得出來的衍生物：{'、'.join(sorted(tokens))}")
    return "\n".join(lines)


def parse_notes(text: str) -> dict:
    """模型的回答 → {"plan", "roles", "links", "avoid"}（還沒檢查內容）。前後有多餘的文字或 ``` 也收，缺的欄位當成空的。

    links 攤平成一條一條：{"from": 餵的牌, "to": 在等的牌, "effect", "from_quote", "to_quote"}。寫自己餵自己的不算一條。"""
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if start >= 0 else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("links"), list):
        raise SheetError(f"模型的回答不是有 links 的 JSON：{text[:200]!r}")
    plan = data.get("plan")
    items = {k: [x for x in data.get(k) or [] if isinstance(x, dict)] if isinstance(data.get(k) or [], list) else []
             for k in ("roles", "links", "avoid")}
    items["links"] = [{"from": f.get("card"), "to": x.get("card"), "effect": f.get("effect"), "from_quote": f.get("quote"),
                       "to_quote": x.get("waits_quote")}
                      for x in items["links"] if isinstance(x.get("fed_by"), list)
                      for f in x["fed_by"] if isinstance(f, dict) and f.get("card") != x.get("card")]
    return {"plan": plan if isinstance(plan, str) else "", **items}


def _same(text: str) -> str:
    """比對用：不分大小寫、引號和破折號的寫法、空白。"""
    for a, b in (("\u2019", "'"), ("\u2018", "'"), ("\u201c", '"'), ("\u201d", '"'), ("\u2014", "-"), ("\u2013", "-"), ("\u2212", "-")):
        text = text.replace(a, b)
    return re.sub(r"\s+", " ", text).strip().strip('"').casefold()


def _line(raw: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", raw).strip()[:limit] if isinstance(raw, str) else ""


class Cards:
    """牌表：認牌名、對牌面原文。"""

    def __init__(self, cards: list[dict]):
        self.info = {c["name"]: c for c in cards}
        self.names = {_same(n): n for n in self.info} | {_same(n.split(" // ")[0]): n for n in self.info}

    def name(self, raw: Any) -> str | None:
        return self.names.get(_same(raw)) if isinstance(raw, str) else None

    def quote(self, name: str, raw: Any) -> str | None:
        """引用的那一句在牌面上的整段原文（只抄半句的補完整）；牌面上沒有這句話是 None。抄錯幾個字的換成牌面上最像的那一句。"""
        text = str(self.info[name].get("text") or "").replace(" / ", "\n")
        want = _same(raw) if isinstance(raw, str) else ""
        if len(want) < 3 or not text:
            return None
        whole = next((line.strip() for line in text.splitlines() if want in _same(line)), "")
        if whole:
            return whole if len(whole) <= 300 else _line(raw, 300).strip('"')
        if want in _same(text):  # 跨行抄的
            return _line(raw, 300).strip('"')
        parts = [s.strip() for line in text.splitlines() for s in (line, *re.split(r"(?<=[.)]) ", line)) if s.strip()]
        best = max(parts, key=lambda s: difflib.SequenceMatcher(None, want, _same(s)).ratio())
        return best if difflib.SequenceMatcher(None, want, _same(best)).ratio() >= QUOTE_LIKE else None


def check_link(raw: dict, cards: Cards) -> tuple[dict | None, str | None]:
    """靜態檢查一條串聯（不開 Forge）。回傳（整理好的串聯, None）或（None, 原因）。"""
    names = {}
    for side in ("from", "to"):
        names[side] = cards.name(raw.get(side))
        if names[side] is None:
            return None, f"牌表裡沒有：{raw.get(side)!r}（衍生物要寫做出它的那張牌）"
    if names["from"] == names["to"]:
        return None, "from 和 to 要是兩張不同的牌"
    if not (effect := _line(raw.get("effect"), 200)):
        return None, "沒有 effect"
    quotes = {}
    for side in ("from", "to"):
        quotes[side] = cards.quote(names[side], raw.get(f"{side}_quote"))
        if quotes[side] is None:
            return None, f"{names[side]} 的牌面上沒有這句話：{raw.get(f'{side}_quote')!r}"
    return {**names, "effect": effect, "from_quote": quotes["from"], "to_quote": quotes["to"]}, None


def check_roles(raw: list[dict], cards: Cards) -> tuple[list[dict], list[dict]]:
    """角色：不在牌表裡的牌拿掉，沒剩牌的整個拿掉。回傳（留下的, 拿掉的和原因）。"""
    kept, dropped = [], []
    for r in raw[:MAX_ROLES]:
        listed = r.get("cards") if isinstance(r.get("cards"), list) else []
        found = list(dict.fromkeys(n for c in listed if (n := cards.name(c))))
        if bad := [str(c) for c in listed if not cards.name(c)]:
            dropped.append({"kind": "role", "detail": f"牌表裡沒有：{'、'.join(bad)}", "proposal": r})
        if found and (role := _line(r.get("role"), 40)):
            kept.append({"role": role, "does": _line(r.get("does"), 120), "cards": found})
    return kept, dropped


def check_avoid(raw: list[dict], cards: Cards) -> tuple[list[dict], list[dict]]:
    """不要做的事：要有牌面上的根據，引用不對的拿掉。"""
    kept, dropped = [], []
    for a in raw[:MAX_AVOID]:
        name = cards.name(a.get("card"))
        quote = cards.quote(name, a.get("quote")) if name else None
        text = _line(a.get("text"), 200)
        if name and quote and text:
            kept.append({"card": name, "text": text, "quote": quote})
        else:
            why = f"牌表裡沒有：{a.get('card')!r}" if not name else "沒有 text" if not text else f"{name} 的牌面上沒有這句話：{a.get('quote')!r}"
            dropped.append({"kind": "avoid", "detail": why, "proposal": a})
    return kept, dropped


# ---------------------------------------------------------------------- 小抄的文字

def fit(notes: dict, tokens: int | None) -> tuple[str, str]:
    """依模型的打牌指示放得下多少 token（Backend.room，None 是不限制）決定寫法，回傳（文字, "full"／"short"／"cut"）。

    放得下就附牌面原文；放不下就不附；還是放不下先拿掉還沒驗證的，再從後面一條一條拿掉串聯，註明少了幾條。"""
    text = render(notes)
    if tokens is None or estimate_tokens(text) <= tokens:
        return text, "full"
    text = render(notes, short=True)
    if estimate_tokens(text) <= tokens:
        return text, "short"
    links = [x for x in notes["links"] if x["verified"]] + [x for x in notes["links"] if not x["verified"]]
    for n in range(len(links) - 1, -1, -1):
        text = render({**notes, "links": links[:n]}, short=True) + f"\n（還有 {len(links) - n} 條串聯，這個模型的 context 放不下，略過）"
        if estimate_tokens(text) <= tokens:
            return text, "cut"
    return fit_text(text, tokens), "cut"


def render(notes: dict, *, short: bool = False) -> str:
    """給駕駛看的小抄文字。什麼都沒有時是空字串。short：不附牌面原文。"""
    links = notes["links"]
    if not (notes["plan"] or notes["roles"] or links or notes["avoid"]):
        return ""
    lines = ["這副牌的牌怎麼互相帶動（開局前你自己讀牌表整理的）："]
    if notes["plan"]:
        lines.append(f"主軸：{notes['plan']}")
    if notes["roles"]:
        lines.append("角色（同一個角色的牌可以互相代替）：")
        lines += [f"- {r['role']}{'（' + r['does'] + '）' if r['does'] else ''}：{'、'.join(r['cards'])}" for r in notes["roles"]]
    for title, some in (("誰帶動誰（遊戲引擎裡確認過會有反應）：", [x for x in links if x["verified"]]),
                        ("可能也有帶動，但引擎裡沒試出來，用之前再讀一次牌面：", [x for x in links if not x["verified"]])):
        if some:
            lines.append(title)
        for x in some:
            lines.append(f"- {x['from']} → {x['to']}：{x['effect']}")
            if not short and x["by"] == "model":  # 引擎自己看到的那幾條，effect 就是看到的內容
                lines.append(f"  {x['from']}：「{x['from_quote']}」；{x['to']}：「{x['to_quote']}」")
                if x["verified"] and x["evidence"]["kind"] != "trigger":  # 觸發的那一句就是上面的引用，不用再寫一次
                    lines.append(f"  引擎看到：{x['seen']}")
    if notes["avoid"]:
        lines.append("不要做的事：")
        lines += [f"- {a['card']}：{a['text']}" + ("" if short else f"「{a['quote']}」") for a in notes["avoid"]]
    return "\n".join(lines)


# ---------------------------------------------------------------------- 整條流程

def make_sheet(deck: Path, env: ForgeEnv, ask: Ask, make_backend: Callable[[], Backend], out: Path, *,
               max_links: int = MAX_LINKS, cache_dir: Path = recorder.DEFAULT_CACHE, javac: str | None = None,
               log: Callable[[str], None] = print) -> dict:
    """寫一副牌的小抄，存成 out/cheatsheet.json，回傳它的內容。ask 問模型；make_backend 是對局時要用小抄的駕駛，
    只拿它的設定和算打牌指示放得下多少，不會請它打牌。"""
    t0 = time.monotonic()
    parsed = parse_deck(deck)
    entries = [{"name": e.name, "count": e.count} for e in parsed.main]
    out.mkdir(parents=True, exist_ok=True)
    names = [c["name"] for c in entries] + [synergy.BEAR, *synergy.BASICS.values()]
    forge = combo.Forge(lambda: combo.open_runner(env, names, out, cache_dir=cache_dir, javac=javac), out / "forge.log")
    asks: list[dict] = []
    rejected: list[dict] = []

    def save_asks() -> None:
        write_atomic(out / "asks.json", json.dumps(asks, ensure_ascii=False, indent=1))

    def question(system: str, user: str) -> dict:
        """問模型一次；回答讀不出來（不是 JSON、被截斷、空的）就附上原因再問一次。每次的原文都存在 asks.json。"""
        text = user
        for attempt in (1, 2):
            t1 = time.monotonic()
            got = ask(system, text, schema)
            asks.append({"user": text, "response": got.get("text", ""), "usage": got.get("usage") or {},
                         "cost": got.get("cost") or 0.0, "truncated": bool(got.get("truncated")),
                         "seconds": round(time.monotonic() - t1, 1)})
            save_asks()
            try:
                if not (got.get("text") or "").strip():
                    raise SheetError("模型沒有寫出任何內容")
                return parse_notes(got["text"])
            except SheetError as e:
                why = f"{e}{'（輸出被截斷）' if got.get('truncated') else ''}"
                if attempt == 2:
                    raise SheetError(f"{why}。原文在 {out / 'asks.json'}") from None
                log(f"回答讀不出來，附上原因再問一次：{why[:120]}")
                how = RETRY_SHORTER if got.get("truncated") else RETRY
                text = f"{user}\n\n上一次的回答讀不出來：{why}\n{how}"
        raise AssertionError

    links: list[dict] = []
    checked: dict[tuple, dict] = {}  # 同一條（連引用都一樣）只驗證一次

    def add(link: dict) -> None:
        """同樣兩張牌、同一句反應只留一條，有確認過的就留確認過的。"""
        same = next((x for x in links if all(x[k] == link[k] for k in ("from", "to", "to_quote"))), None)
        if same is None:
            links.append(link)
        elif link["verified"] and not same["verified"]:
            links[links.index(same)] = link

    def check(link: dict) -> dict:
        """在 Forge 裡驗證一條。Forge 沒回應或結束時回傳 {"error"}，下一條再重開 Forge 接著驗。"""
        try:
            checker.runner = forge.get()
            return checker.check(link["from"], link["to"], (link["from_quote"], link["to_quote"]))
        except combo.TrialError as e:
            forge.drop()
            return {"verified": False, "error": str(e)}

    def unverified(link: dict, round_: int, **more: Any) -> None:
        add({**link, "verified": False, "by": "model", "flipped": False, "seen": None, "evidence": None, "round": round_, **more})

    def review(raw_links: list[dict], round_: int) -> list[dict]:
        """檢查並驗證一批串聯，通過的加進 links。回傳有問題的（原文、原因；引擎沒看到反應的附整理好的 link）。"""
        failed = []
        for raw in raw_links:
            label = f"{raw.get('from')} → {raw.get('to')}"
            link, problem = check_link(raw, cards)
            if link is None:
                log(f"{label}：靜態檢查沒過（{problem}）")
                failed.append({"kind": "link", "round": round_, "stage": "static", "detail": problem, "proposal": raw})
                continue
            key = tuple(link[k] for k in ("from", "to", "from_quote", "to_quote"))
            again = key in checked
            result = checked[key] = checked.get(key) or check(link)
            if "error" in result:  # 不是模型的錯，不請它重讀：留著，列在還沒驗證的那一段
                log(f"{label}：沒有驗證到（{result['error']}），留著當還沒驗證")
                unverified(link, round_, error=result["error"])
                continue
            if result["verified"]:
                if result["flipped"]:  # 模型把方向寫反了：照 Forge 看到的方向寫
                    link |= {"from": link["to"], "to": link["from"], "from_quote": link["to_quote"], "to_quote": link["from_quote"]}
                seen = synergy.describe(result["evidence"], link["from"], link["to"])
                log(f"{link['from']} → {link['to']}：確認了{'（方向反過來）' if result['flipped'] else ''}。{seen}")
                add({**link, "verified": True, "by": "model", "flipped": result["flipped"], "seen": seen,
                     "evidence": result["evidence"], "round": round_})
                continue
            detail = f"遊戲引擎裡把兩張牌放在一起試了好幾種擺法，沒看到 {link['to']} 因為 {link['from']} 而發生引用的那件事"
            for o in result["others"]:  # 有反應，但不是模型說的那件事：不替模型的說法背書，另外記一條
                a, b, evidence = o["from"], o["to"], o["evidence"]
                seen = synergy.describe(evidence, a, b)
                detail += f"；看到的是別的：{seen}"
                add({"from": a, "to": b, "effect": seen, "from_quote": "", "verified": True, "by": "forge", "flipped": False,
                     "to_quote": (cards.quote(b, evidence["text"]) or evidence["text"]) if evidence["kind"] == "trigger" else "",
                     "seen": seen, "evidence": evidence, "round": round_})
            log(f"{label}：" + ("跟上次一樣，Forge 裡沒看到" if again else f"Forge 裡沒看到引用的反應（試了 {result['runs']} 次）")
                + "".join(f"；另外看到 {synergy.describe(o['evidence'], o['from'], o['to'])}" for o in result["others"] if not again))
            failed.append({"kind": "link", "round": round_, "stage": "forge", "proposal": raw, "link": link, "detail": detail})
        return failed

    try:
        hello = combo.forge_deck(forge.get(), entries)
        if missing := hello.get("missing"):
            raise JobError(f"Forge 沒有牌表裡的這些牌：{'、'.join(missing)}")
        forge_cards = hello["deck"]
        backend = make_backend()
        backend.cheatsheet = False  # 算的是放得下多少，不要把舊的筆記算進去
        try:
            backend.start_game(hello)
            pilot = {k: v for k, v in backend.config().items() if k != "instructions"}
            room = backend.room  # 這個模型的打牌指示放得下多少 token
        finally:
            backend.close()
        cards = Cards(forge_cards)
        tokens = deck_tokens(env, [c["name"] for c in forge_cards])
        checker = synergy.Checker(forge.get(), forge_cards, tokens)
        deck_text = deck_listing(forge_cards, tokens)
        schema = notes_schema([c["name"] for c in forge_cards if not str(c.get("type", "")).startswith("Basic")])
        system = SYSTEM % {"links": max_links, "roles": MAX_ROLES, "avoid": MAX_AVOID}
        log("問模型：這副牌的牌怎麼互相帶動…")
        notes = question(system, deck_text)
        roles, bad = check_roles(notes["roles"], cards)
        avoid, bad_avoid = check_avoid(notes["avoid"], cards)
        rejected += bad + bad_avoid
        failed = review(notes["links"][:max_links], 1)
        if failed:
            log(f"{len(failed)} 條有問題，請模型重讀一次…")
            listing = "\n\n".join(f"{json.dumps(f['proposal'], ensure_ascii=False)}\n問題：{f['detail']}" for f in failed)
            user = deck_text + "\n\n" + REWRITE % {"max": len(failed), "failed": listing}
            try:
                again = review(question(system, user)["links"][:len(failed)], 2)
                rejected += [{k: v for k, v in f.items() if k != "link"} for f in failed]
            except SheetError as e:  # 重讀失敗不影響已經確認的；沒看到反應的照第一次的留著
                log(f"重讀沒有成功：{e}")
                again = failed
            for f in again:
                if f["stage"] == "forge":
                    unverified(f["link"], f["round"])
                else:
                    rejected.append(f)
    finally:
        forge.drop()
    links.sort(key=lambda x: not x["verified"])  # 確認過的在前面，其他照模型寫的順序
    notes = {"plan": _line(notes["plan"], 300), "roles": roles, "links": links, "avoid": avoid}
    text, length = fit(notes, room)
    if length != "full":
        log(f"完整的小抄放不進這個模型的 context（約能放 {room:,} token），不附牌面原文" + ("" if length == "short" else "，只留前面幾條"))
    state = {"schema": schemas.CHEATSHEET, "deck": {"name": parsed.name, "file": deck.name, "cards": forge_cards},
             "pilot": pilot, "environment": combo._environment(env), "max_links": max_links, **notes,
             "rejected": rejected, "text": text, "length": length, "room": room, "full_text": render(notes),
             "system": system, "asks": asks, "forge_runs": checker.runs, "seconds": round(time.monotonic() - t0, 1)}
    write_atomic(out / "cheatsheet.json", json.dumps(state, ensure_ascii=False, indent=1))
    write_atomic(out / "cheatsheet.txt", text + ("\n" if text else ""))
    return state


def _card_names(cards: list[dict]) -> set[str]:
    return {c["name"] for c in cards if not str(c.get("type", "")).startswith("Basic")}


def find_sheet(results: Path, deck: list[dict], model: str | None = None) -> tuple[Path, dict] | None:
    """這副牌的小抄：results/cheatsheet-*/cheatsheet.json 裡，牌名（不看張數和基本地）完全一樣的。
    同一個模型寫的優先，再來是最新的。讀不出來、舊格式的略過。回傳（檔案, 內容）。"""
    want, found = _card_names(deck), []
    for path in results.glob("cheatsheet-*/cheatsheet.json"):
        try:
            data = read_sheet(path)
            if want and _card_names(data["deck"]["cards"]) == want:
                same = (data.get("pilot") or {}).get("model") == model
                found.append((same, path.stat().st_mtime, str(path), path, data))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return max(found, key=lambda x: x[:3])[3:] if found else None


def read_sheet(path: Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != schemas.CHEATSHEET:
        raise ValueError(f"{path} 不是小抄（{schemas.CHEATSHEET}）")
    return data
