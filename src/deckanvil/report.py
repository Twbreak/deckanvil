"""AI 分析報告：把對局分析的統計和關鍵局交給 LLM（本機 Ollama、OpenAI 相容伺服器，或 Claude、ChatGPT、Gemini 的 API），寫成牌組分析與換牌建議。

基本數據分析（analyze.py）由程式算，這裡只負責「詮釋」。用哪一組 LLM、用什麼 prompt 存在
data/report-settings.json；prompt 沒改過就用 DEFAULT_PROMPT。

對局分析每副牌各一份視角（analyze.py），AI 報告也是每副牌一份：寫到 <結果>/analysis/ai-report--<slug>.md。
舊版只有一份 ai-report.md（Ai(1) 的視角），讀取時當成第一副牌的報告。

送給模型的內容（build_input）：那副牌的統計報告 report--<slug>.md、它和對手的牌表與卡牌內容（Scryfall 快取）、
它的關鍵局精簡紀錄。模型的 context 有限，依長度預算由前往後放，放不下的關鍵局會截斷或略過。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from .deck import Deck, parse_deck
from .fileio import write_atomic
from .pilot.platforms import CLOUD

DEFAULT_PROMPT = """你是 Magic: The Gathering 的牌組分析師。使用者用 Forge 的 AI（或 LLM）讓自己的牌組和對手對打了很多局，程式已經算好統計，接在後面給你。請根據這些資料寫一份牌組分析報告和換牌建議。

原則：
- 統計是程式算的，你負責詮釋。每個結論都要指得出是哪個數字或哪一局支持它；資料裡沒有的事不要編。
- 用繁體中文、台灣用語。MTG 術語用：橫置、召喚失調、墳墓場、法術力、咒語、反擊、先手／後手、調度、卡地／爆地。牌名保留英文。
- 卡牌效果以資料裡附的卡牌內容為準，不要憑記憶。
- 局數少、信賴區間寬時要直說「樣本不夠，結論只是方向」。

報告結構（用 Markdown 標題）：
1. 一句話結論：這副牌對這些對手的表現，以及最該改的一件事。
2. 勝率與信心：每組對局的勝率和 95% 信賴區間，樣本夠不夠。
3. 怎麼贏、怎麼輸：主要的贏法和輸法，各附數字和至少一局關鍵局的具體經過。
4. 每張牌的評價：表現好的、拖後腿的、從沒用到的。區分「牌本身弱」「這個對局不適合」「AI 不會用」。
5. 換牌建議：具體張數（例如「−4 A、+4 B」），每項寫出理由與對應的數據。優先從備牌裡找換入的牌。主牌調整和針對特定對手的備牌計畫分開寫。
6. 怎麼驗證：建議用同一組對手、A/B 兩個版本各跑足夠局數比較（要分辨 5% 勝率差每個版本約需 1,500 局，10% 約需 400 局）。
7. 限制：駕駛方（Forge AI 或 LLM）的打法失誤、樣本數、看不到手牌、先後手由上一局輸家選造成的偏誤，以及這次資料特有的問題。

解讀陷阱：
- 「使用局勝率」有偏誤：長局會用到更多種牌，貴的牌和反應式咒語在常輸長局的牌組裡勝率會偏低，要搭配平均首次回合和對局長度一起看。
- 爆地跡象和長局高度相關。
- 先後手勝率有選擇偏誤（上一局輸家選先手）。
- 少於 30 局的子群組不要下結論；信賴區間大量重疊時寫「看不出差異」。
- 明顯的駕駛失誤（該攻擊沒攻擊、反擊用在無關緊要的咒語上）是駕駛問題，不是牌組問題，要分開講。

篇幅約 1,500～2,500 字。"""

# 每個 token 大約幾個字元（資料是中英混合、英文 log 為主，抓保守一點）
CHARS_PER_TOKEN = 2.2
OUTPUT_TOKENS = 4096
TRUNCATED_NOTE = "⚠ 模型寫到輸出長度上限被截斷，這份報告不完整。可以換 context 比較大的模型、縮短 prompt 再產生一次。"
MIN_GAME_CHARS = 2000  # 一局關鍵局至少送這麼多字，再少就看不出經過，不如略過


class ReportError(RuntimeError):
    pass


# ---------------------------------------------------------------- 設定


def settings_path(root: Path) -> Path:
    return root / "data" / "report-settings.json"


def load_settings(root: Path) -> dict:
    """{"profile": LLM 設定的 id 或 None, "prompt": 自訂 prompt 或 None（None＝用預設）}"""
    try:
        data = json.loads(settings_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    prompt = data.get("prompt")
    return {"profile": data.get("profile") or None,
            "prompt": prompt if isinstance(prompt, str) and prompt.strip() else None}


def save_settings(root: Path, profile: str | None, prompt: str | None) -> dict:
    prompt = (prompt or "").strip()
    data = {"profile": profile or None,
            # 跟預設一樣就存 None，之後預設 prompt 改進時會自動跟著更新
            "prompt": None if not prompt or prompt == DEFAULT_PROMPT.strip() else prompt[:20000]}
    write_atomic(settings_path(root), json.dumps(data, ensure_ascii=False, indent=2))
    return data


# ---------------------------------------------------------------- 送給模型的資料


def _deck_files(results: Path) -> list[Path]:
    src = results / "analysis" / "source"  # 對打頁的回放轉出的牌表
    return [*sorted(src.glob("deck*.dck")), *sorted((results / "decks").glob("*.dck"))]


def _find_deck(results: Path, name: str) -> Deck | None:
    for p in _deck_files(results):
        try:
            d = parse_deck(p)
        except (OSError, ValueError):
            continue
        if d.name == name:
            return d
    return None


def valid_slug(slug: object) -> bool:
    """牌組代號會拿來組檔名，而 analysis.json 可能是別人給的：只收 analyze._slug 會產生的樣子。"""
    return isinstance(slug, str) and re.fullmatch(r"[a-z0-9_-]+", slug) is not None


def report_path(results: Path, deck: str | None = None) -> Path:
    """deck 是 analysis.json 裡牌組的 slug；None 是舊版整個結果一份的 ai-report.md。"""
    if deck and not valid_slug(deck):
        raise ReportError("牌組代號不能用")
    return results / "analysis" / (f"ai-report--{deck}.md" if deck else "ai-report.md")


def _card_text(cards: dict, name: str) -> str | None:
    c = cards.get(name.lower())
    if not c:
        return None
    faces = c.get("card_faces") or [c]
    parts = []
    for f in faces:
        bits = [f.get("name", name), f.get("mana_cost") or "", f.get("type_line") or "", (f.get("oracle_text") or "").replace("\n", " ")]
        parts.append(" ｜ ".join(b for b in bits if b))
    return " // ".join(parts)


def _deck_block(results: Path, deck_name: str, main: list[dict], cards: dict, log_name: str | None = None) -> str:
    deck = _find_deck(results, log_name or deck_name)  # 鏡像時 deck_name 帶「（座位 N）」，牌表檔裡的名稱沒有
    side = [{"count": e.count, "name": e.name} for e in deck.sideboard] if deck else []
    lines = [f"### {deck_name}", "主牌："]
    lines += [f"- {e['count']} {e['name']}" for e in main]
    if side:
        lines.append("備牌：")
        lines += [f"- {e['count']} {e['name']}" for e in side]
    else:
        lines.append("備牌：（沒有資料）")
    texts = [t for t in (_card_text(cards, n) for n in dict.fromkeys(e["name"] for e in main + side)) if t]
    if texts:
        lines.append("卡牌內容：")
        lines += [f"- {t}" for t in texts]
    return "\n".join(lines)


def build_input(results: Path, budget_chars: int, cards_cache: Path | None = None,
                deck: str | None = None) -> tuple[str, list[str]]:
    """組出送給模型的資料。回傳 (文字, 截斷或略過的說明)。

    deck：只送這副牌（slug）的視角：它自己的統計、它和對手的牌表、它的關鍵局。None 是整個結果全部送。"""
    an = results / "analysis"
    report = an / "report.md"
    if not report.exists():
        raise ReportError("這個結果還沒有基本數據分析（analysis/report.md）")
    data = json.loads((an / "analysis.json").read_text(encoding="utf-8"))
    decks = data.get("decks", [])
    key_files = None
    if deck:
        if not valid_slug(deck):
            raise ReportError("牌組代號不能用")
        me = next((d for d in decks if d.get("slug") == deck), None)
        if me is None:
            raise ReportError(f"分析裡沒有這副牌：{deck}")
        own = an / f"report--{deck}.md"
        report = own if own.exists() else report
        opps = [m.get("opponent") for m in me.get("matchups", [])]
        decks = [me, *(d for d in decks if d.get("deck") in opps and d is not me)]
        key_files = {k["file"] for k in me.get("key_games", [])}
    try:
        cards = json.loads(cards_cache.read_text(encoding="utf-8")) if cards_cache and cards_cache.exists() else {}
    except (OSError, ValueError):
        cards = {}
    stats = report.read_text(encoding="utf-8").strip()
    for local in {str(results), str(results.resolve())}:  # 舊的 report.md 記著本機絕對路徑（含 Windows 使用者名稱），不要送出去
        stats = stats.replace(local, results.name)
    parts = ["# 統計報告（程式算的）", stats, "", "# 牌表與卡牌內容"]
    for d in decks:
        parts.append(_deck_block(results, d.get("deck", ""), d.get("deck_list") or [], cards, d.get("log_name")))
    head = "\n\n".join(parts)
    notes = []
    if len(head) > budget_chars:
        notes.append(f"統計和牌表就超過長度預算，只送出前 {budget_chars} 字")
        return head[:budget_chars], notes
    out = [head, "", "# 關鍵局的精簡紀錄", "（[我方] 是分析的牌組，[對手] 是對手；Turn N 是雙方合計的回合數）"]
    used = len("\n\n".join(out))
    # 輸局排前面。先算放得下幾局（每局至少 MIN_GAME_CHARS 字），放不下的從排在後面的略過，
    # 再把長度平均分給要放的局；短的局用不完的長度留給後面的局。
    # （以前是平均分給所有局、分不到就略過，結果排在前面的輸局全被略過，長度都留給最後一局勝局）
    files = sorted((f for f in (an / "key-games").glob("*.txt") if key_files is None or f.name in key_files),
                   key=lambda f: ("loss" not in f.stem, f.stem))
    fit = max(0, (budget_chars - used - 200) // (MIN_GAME_CHARS + 50))  # 50：標題和截斷說明
    for f in files[fit:]:
        notes.append(f"長度不夠，略過關鍵局 {f.stem}")
    files = files[:fit]
    for i, f in enumerate(files):
        text = f.read_text(encoding="utf-8").strip()
        room = max(MIN_GAME_CHARS, (budget_chars - used - 200) // (len(files) - i))
        if len(text) > room:  # 留開頭（調度、前幾回合）和結尾（怎麼輸的），略過中間
            head = text[:room // 2].rsplit("\n", 1)[0]
            tail = text[-(room - len(head)):].split("\n", 1)[-1]
            text = head + "\n…（中間略過）…\n" + tail
            notes.append(f"關鍵局 {f.stem} 太長，只送出開頭和結尾共 {len(head) + len(tail)} 字")
        out += ["", f"## {f.stem}", text]
        used += len(text) + len(f.stem) + 10
    return "\n".join(out), notes


def budget_for(profile: dict) -> int:
    if profile["backend"] in CLOUD:
        return 300_000  # 約 12 萬 token，這幾個平台的 context 綽綽有餘
    return int((num_ctx(profile) - OUTPUT_TOKENS - 1500) * CHARS_PER_TOKEN)


def num_ctx(profile: dict) -> int:
    # 報告的資料比打牌一步的 prompt 大很多，至少用 16384
    return max(int(profile.get("num_ctx") or 16384), 16384)


# ---------------------------------------------------------------- 呼叫模型


def _ollama_think(profile: dict) -> bool | str | None:
    from .pilot.settings import ollama_models

    info = ollama_models(profile["ollama_host"])
    m = next((x for x in info.get("models", []) if x["id"] == profile["model"]), None)
    if not info.get("ok"):
        raise ReportError(info.get("error") or "連不到 Ollama")
    if m is None:
        raise ReportError(f"Ollama 沒有模型 {profile['model']}（用 ollama pull {profile['model']} 下載）")
    if not m.get("thinking"):
        return None
    if profile["model"].startswith("gpt-oss"):
        return {"xhigh": "high", "max": "high"}.get(profile["effort"], profile["effort"])
    return profile["effort"] != "low"


def _run_ollama(profile: dict, system: str, user: str, on_progress: Callable[[str, str], None], *,
                max_tokens: int = OUTPUT_TOKENS * 2, schema: dict | None = None) -> dict:
    """schema：回答要符合的 JSON schema（Ollama 的 format）。max_tokens 包含思考。"""
    body = {"model": profile["model"], "stream": True,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"num_ctx": num_ctx(profile), "num_predict": max_tokens}}
    if schema is not None:
        body["format"] = schema
    think = _ollama_think(profile)
    if think is not None:
        body["think"] = think
    req = urllib.request.Request(profile["ollama_host"].rstrip("/") + "/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    text, thinking, usage, truncated = [], 0, {}, False
    timeout = max(float(profile.get("timeout") or 300), 300)
    try:
        # 逾時是「多久沒收到任何資料」，不是整份報告的時間
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for line in r:
                if not line.strip():
                    continue
                msg = json.loads(line)
                if msg.get("error"):
                    raise ReportError(f"Ollama：{msg['error']}")
                m = msg.get("message") or {}
                if m.get("thinking"):
                    thinking += len(m["thinking"])
                    on_progress("".join(text), f"思考中…（{thinking} 字）")
                if m.get("content"):
                    text.append(m["content"])
                    on_progress("".join(text), "撰寫中…")
                if msg.get("done"):
                    usage = {"input_tokens": msg.get("prompt_eval_count", 0), "output_tokens": msg.get("eval_count", 0)}
                    truncated = msg.get("done_reason") == "length"  # 寫到 num_predict 上限被切掉
    except urllib.error.HTTPError as e:
        raise ReportError(f"Ollama 回應 {e.code}：{e.read().decode('utf-8', 'replace')[:300]}") from e
    except urllib.error.URLError as e:
        raise ReportError(f"連不到 Ollama（{profile['ollama_host']}）：{e.reason}") from e
    except TimeoutError as e:  # 連上之後讀資料逾時不是 URLError，要另外接，不然網頁只看到 timed out
        raise ReportError(f"Ollama 超過 {timeout:.0f} 秒沒有回應（模型太大或電腦太忙），"
                          "可以在「設定 → LLM 駕駛」調長逾時或換小一點的模型") from e
    finally:
        try:  # 寫完就卸載模型，把顯示卡記憶體還回去
            urllib.request.urlopen(urllib.request.Request(
                profile["ollama_host"].rstrip("/") + "/api/generate",
                data=json.dumps({"model": profile["model"], "keep_alive": 0}).encode("utf-8"),
                headers={"Content-Type": "application/json"}), timeout=30).close()
        except (urllib.error.URLError, OSError):
            pass
    return {"text": "".join(text), "usage": usage, "cost": 0.0, "truncated": truncated}


def _run_openai(profile: dict, system: str, user: str, on_progress: Callable[[str, str], None], *,
                max_tokens: int = OUTPUT_TOKENS * 2, schema: dict | None = None) -> dict:
    """OpenAI 相容伺服器（LM Studio、llama-server…），用串流邊寫邊顯示。schema：回答要符合的 JSON schema（嚴格模式的寫法）。"""
    from .pilot import openai_compat as oc

    base = profile["base_url"]
    if oc.detect_ollama(base):
        raise ReportError(oc.OLLAMA_HINT)
    body = {"model": profile["model"], "stream": True, "stream_options": {"include_usage": True},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": max_tokens, "reasoning_effort": oc.reasoning_effort(profile.get("effort") or "medium")}
    if schema is not None:
        body["response_format"] = oc.response_format(schema)
    timeout = max(float(profile.get("timeout") or 300), 300)
    try:
        # 逾時是「多久沒收到任何資料」，不是整份報告的時間
        resp, _ = oc.open_chat(base, body, timeout)
        text, u, truncated = _read_stream(resp, on_progress)
    except oc.CompatError as e:
        raise ReportError(f"OpenAI 相容伺服器：{e}") from e
    except TimeoutError as e:
        raise ReportError(f"伺服器超過 {timeout:.0f} 秒沒有回應（模型太大或電腦太忙），"
                          "可以在「設定 → LLM 駕駛」調長逾時或換小一點的模型") from e
    except OSError as e:
        raise ReportError(f"連不到 {base}：{e}") from e
    usage = {"input_tokens": u.get("prompt_tokens", 0), "output_tokens": u.get("completion_tokens", 0)} if u else {}
    return {"text": text, "usage": usage, "cost": 0.0, "truncated": truncated}


def _run_platform(profile: dict, system: str, user: str, on_progress: Callable[[str, str], None], *,
                  schema: dict | None = None) -> dict:
    """ChatGPT、Gemini 的官方 API（金鑰從系統的密碼庫讀，見 pilot/platforms.py）。"""
    from .pilot import platforms
    from .pilot.backends import price

    platform, name = profile["backend"], platforms.label(profile["backend"])
    body = platforms.request_body(platform, profile["model"], system, user, profile.get("effort") or "medium", schema)
    body.update(stream=True, stream_options={"include_usage": True})
    timeout = max(float(profile.get("timeout") or 180), 600)  # 思考時不會送資料過來，要等久一點
    try:
        resp, _ = platforms.open_chat(platform, platforms.saved_key(platform), body, timeout)
        text, u, truncated = _read_stream(resp, on_progress)
    except platforms.openai_compat.CompatError as e:  # 訊息開頭已經有平台的名稱；串流中途的錯誤還沒遮過金鑰
        raise ReportError(platforms.scrub(e)) from None
    except TimeoutError:
        raise ReportError(f"{name} 超過 {timeout:.0f} 秒沒有回應") from None
    except OSError as e:
        raise ReportError(f"{name} 的連線中斷：{platforms.scrub(e)}") from None
    usage = platforms.usage_of(u)
    return {"text": text, "usage": usage, "cost": price(profile["model"], usage), "truncated": truncated}


def _read_stream(resp, on_progress: Callable[[str, str], None]) -> tuple[str, dict, bool]:
    """讀完 Chat Completions 的串流，邊讀邊回報進度。回傳（全文, 伺服器給的 usage, 有沒有被截斷）。"""
    from .pilot import openai_compat as oc

    text, thinking, usage, truncated = [], 0, {}, False
    with resp:
        for event in oc.stream_events(resp):
            if event.get("usage"):
                usage = event["usage"]
            for choice in event.get("choices") or []:
                delta = choice.get("delta") or {}
                # 思考內容：llama-server／LM Studio 放 reasoning_content，有些伺服器叫 reasoning
                think = delta.get("reasoning_content") or delta.get("reasoning")
                if think:
                    thinking += len(think)
                    on_progress("".join(text), f"思考中…（{thinking} 字）")
                if delta.get("content"):
                    text.append(delta["content"])
                    on_progress("".join(text), "撰寫中…")
                if choice.get("finish_reason") == "length":
                    truncated = True
    return "".join(text), usage, truncated


def _run_claude(profile: dict, system: str, user: str, on_progress: Callable[[str, str], None], *,
                schema: dict | None = None) -> dict:
    """schema：回答要符合的 JSON schema（嚴格模式的寫法）。"""
    import anthropic

    from .pilot.apikeys import claude_client, scrub
    from .pilot.backends import claude_schema, price

    client = claude_client(max(float(profile.get("timeout") or 120), 600))
    text = []
    output: dict = {"effort": profile.get("effort") or "medium"}
    if schema is not None:
        output["format"] = {"type": "json_schema", "schema": claude_schema(schema)}
    try:
        with client.messages.stream(model=profile["model"], max_tokens=16000, system=system,
                                    messages=[{"role": "user", "content": user}],
                                    output_config=output) as s:
            for chunk in s.text_stream:
                text.append(chunk)
                on_progress("".join(text), "撰寫中…")
            final = s.get_final_message()
    except anthropic.APIError as e:
        raise ReportError(scrub(f"Claude API：{e}")) from None
    u = final.usage
    usage = {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
             "cache_read_input_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
             "cache_creation_input_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0}
    return {"text": "".join(text), "usage": usage, "cost": price(profile["model"], usage),
            "truncated": final.stop_reason == "max_tokens"}


def generate(results: Path, profile: dict, prompt: str | None = None, *, cards_cache: Path | None = None,
             on_progress: Callable[[str, str], None] = lambda text, status: None,
             deck: str | None = None, legacy: bool = False) -> dict:
    """產生 AI 分析報告，寫到 report_path(results, deck)。回傳 {path, text, seconds, usage, cost, notes}。

    deck：哪副牌的視角（slug）。legacy：這副牌是第一副牌，寫好後刪掉舊版的 ai-report.md，不然讀到的會是舊的。"""
    runners = {"ollama": _run_ollama, "openai": _run_openai, "claude": _run_claude,
               "chatgpt": _run_platform, "gemini": _run_platform}
    if profile["backend"] not in runners:
        raise ReportError(f"不支援的後端：{profile['backend']}（只能用本機模型、OpenAI 相容伺服器，或 Claude、ChatGPT、Gemini 的 API）")
    system = (prompt or "").strip() or DEFAULT_PROMPT
    user, notes = build_input(results, budget_for(profile), cards_cache, deck)
    on_progress("", "送出資料，等模型回應…" + ("" if profile["backend"] in CLOUD else "（第一次要把模型載入顯示卡）"))
    t0 = time.perf_counter()
    out = runners[profile["backend"]](profile, system, user, on_progress)
    seconds = time.perf_counter() - t0
    text = out["text"].strip()
    if not text:
        raise ReportError("模型沒有寫出任何內容（可能是 context 不夠或輸出被截斷），可以換一個模型或調大 Context 長度再試")
    truncated = bool(out.get("truncated"))
    if truncated:  # 存起來的報告也看得出不完整，不會被當成完整的
        text += "\n\n> " + TRUNCATED_NOTE
    meta = (f"<!-- DeckAnvil AI 分析報告｜{profile['name']}（{profile['model']}）｜"
            f"{dt.datetime.now():%Y-%m-%d %H:%M}｜{seconds:.0f} 秒"
            + (f"｜${out['cost']:.3f}" if out["cost"] else "") + ("｜輸出被截斷" if truncated else "") + " -->")
    path = report_path(results, deck)
    write_atomic(path, meta + "\n\n" + text + "\n")
    if deck and legacy:
        report_path(results).unlink(missing_ok=True)
    return {"path": str(path), "text": text, "seconds": round(seconds, 1), "usage": out["usage"],
            "cost": round(out["cost"], 4), "notes": notes, "model": profile["model"], "profile": profile["name"],
            "truncated": truncated}


def read_report(results: Path, deck: str | None = None, legacy: bool = False) -> dict | None:
    """讀那副牌的 AI 報告；開頭的註解行拆成 meta。legacy：第一副牌，沒有自己的報告時讀舊版的 ai-report.md。"""
    path = report_path(results, deck)
    if not path.exists() and deck and legacy:
        path = report_path(results)
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    meta = ""
    if text.startswith("<!--"):
        end = text.find("-->")
        if end > 0:
            meta, text = text[4:end].strip(), text[end + 3:].lstrip()
    return {"text": text, "meta": meta}
