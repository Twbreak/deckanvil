"""匯出分析檔：把一批對局整理成一份 Markdown，讓使用者帶去任何 AI（ChatGPT、Gemini、claude.ai…）分析。

內容：開頭的分析指示、雙方牌表、勝負總表，再來是每一局逐回合發生的事（雙方生命、手牌、上地、施放、
攻擊、傷害），有 LLM 駕駛時穿插每個決策的選擇與理由。資料來源是 viewer 的回放（錄製器的完整盤面，
或 forge-sim 文字 log 的近似重建），所以兩種結果資料夾都能匯出。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .deck import Deck, parse_deck
from .viewer.runs import _safe, is_forge_pilot, load_decisions, load_replay, read_run, run_deck_paths

SKIP_KINDS = {"PHASE", "MANA"}
SIDE = ["我方", "對手"]
KIND_LABELS = {"priority": "動作", "mulligan": "調度", "tuck": "放牌庫底", "attack": "攻擊", "block": "阻擋", "search": "檢索", "discard": "棄牌", "sacrifice": "犧牲", "scry": "占卜", "trigger": "可選效果", "surveil": "刺探", "trigger_choices": "觸發模式與目標", "effect": "效果選牌", "order": "排序", "effect_options": "效果選項", "trigger_order": "觸發排序", "combat_damage": "戰鬥傷害", "number": "選數字", "name": "說牌名"}
DEFAULT_MAX_GAMES = 10  # 沒指定局數時最多附幾局細節（先挑輸的）
_CARD_ID = re.compile(r" \(\d+\)")


def _deck_text(deck: Deck) -> str:
    lines = ["About", f"Name {deck.name}", "", "Deck"] + [f"{e.count} {e.name}" for e in deck.main]
    if deck.sideboard:
        lines += ["", "Sideboard"] + [f"{e.count} {e.name}" for e in deck.sideboard]
    return "\n".join(lines)


def _intro(has_llm: bool, approximate: bool) -> str:
    lines = [
        "# 萬智牌對局分析資料",
        "",
        "> **給 AI 的指示**：以下是用 Forge 規則引擎跑的萬智牌對局紀錄。請用繁體中文分析：",
        "> 1. 我方牌組這幾局為什麼贏、為什麼輸（卡地／爆地、曲線、關鍵牌有沒有抽到、對手的哪些牌最難處理）。",
        "> 2. 找出明顯的打法錯誤：哪一回合、做了什麼、應該怎麼做比較好，並說明理由。",
    ]
    if has_llm:
        lines.append("> 3. 標記「LLM 決策」的地方是語言模型駕駛時的選擇和它自己寫的理由，請特別檢查理由裡有沒有讀錯牌的規則或算錯傷害。")
    lines += [
        f"> {4 if has_llm else 3}. 牌組調整建議：要換掉哪些牌、換成什麼，各寫一句理由。只建議同一個賽制合法、而且確實存在的牌。",
        "> 牌的規則以 Oracle 為準；資料裡沒寫到的事（例如對手手牌）不要假設。",
        "",
        "說明：",
        "- 「回合」是雙方合計的回合數（第 1 回合是先手方、第 2 回合是後手方）。",
        "- 「我方」是牌表第一副牌，「對手」是第二副。駕駛是 Forge AI（內建 AI）、LLM，或「我自己」（真人）。",
    ]
    if approximate:
        lines.append("- 有些局來自文字 log 的近似重建：看不到手牌，部分離場紀錄可能缺漏。")
    else:
        lines.append("- 每回合開始時列出雙方手牌（錄製器記錄的完整資訊，分析用，實際對局中雙方看不到對方手牌）。")
    return "\n".join(lines)


def _player_names(replay: dict) -> dict[str, str]:
    names = {}
    for p in replay.get("players", []):
        if p.get("name") and p.get("seat") in (0, 1):
            names[p["name"]] = SIDE[p["seat"]]
    return names


def _clean(text: str, names: dict[str, str]) -> str:
    text = text.split(" [Card:")[0]  # 觸發的附加資訊太長，只留能力敘述
    for full, short in sorted(names.items(), key=lambda kv: -len(kv[0])):
        text = text.replace(full, short)
    return _CARD_ID.sub("", text).strip()


def _hand(p: dict) -> str:
    hand = (p.get("zones") or {}).get("hand")
    if hand is None:
        return "（看不到）"
    if not hand:
        return "0 張"
    return f"{len(hand)} 張：" + "、".join(c.get("name") or "（面朝下）" for c in hand)


def _board(p: dict, type_of) -> str:
    bf = (p.get("zones") or {}).get("battlefield") or []
    if not bf:
        return "空"
    lands, others = [], []
    for c in bf:
        name = c.get("name") or "（面朝下）"
        t = type_of(c["name"]) if c.get("name") else None
        if t and "Land" in t and "Creature" not in t:
            lands.append(name)
        else:
            if "power" in c:
                name += f" {c['power']}/{c['toughness']}"
            if c.get("tapped"):
                name += "（橫置）"
            others.append(name)

    def grouped(names: list[str]) -> str:
        counts: dict[str, int] = {}
        for n in names:
            counts[n] = counts.get(n, 0) + 1
        return "、".join(n if k == 1 else f"{n}×{k}" for n, k in counts.items())

    parts = []
    if lands:
        parts.append(f"{len(lands)} 地")
    if others:
        parts.append(grouped(others))
    return "，".join(parts)


def _decision_line(d: dict, pilots: list[str]) -> str:
    side = SIDE[d["seat"]] if d.get("seat") in (0, 1) else "?"
    kind = KIND_LABELS.get(d.get("kind"), d.get("kind"))
    s = f"- ▶ **{side} LLM 決策（{kind}）**：{d.get('choice')}"
    if d.get("reason"):
        s += f"｜理由：{d['reason']}"
    if d.get("status") in ("retry", "fallback"):
        s += f"｜（引擎拒絕：{d.get('engine_error') or ''}{'，改由 Forge AI 決定' if d['status'] == 'fallback' else '，重問'}）"
    return s


def _game_md(replay: dict, decisions: list[dict], pilots: list[str], title: str, type_of) -> str:
    names = _player_names(replay)
    res = replay.get("result") or {}
    winner = res.get("winner")
    outcome = "平手" if winner is None else f"{SIDE[winner]}獲勝"
    lines = [f"## {title}：{outcome}，{res.get('turns', '?')} 回合"]
    if res.get("timedOut"):
        lines.append("（逾時判和）")
    if res.get("error"):
        lines.append(f"（對局中出錯：{res['error']}）")
    by_index: dict[int, list[dict]] = {}
    for d in decisions:
        by_index.setdefault(int(d.get("log_index") or 0), []).append(d)
    steps = replay.get("steps", [])
    for st in steps:
        i = st.get("i", 0)
        for d in by_index.pop(i, []):
            lines.append(_decision_line(d, pilots))
        kind, text = st.get("kind"), st.get("text") or ""
        if kind in SKIP_KINDS:
            continue
        state = st.get("state") or {}
        if kind == "TURN":
            players = sorted(state.get("players", []), key=lambda p: p.get("seat", 0))
            active = state.get("active")
            who = SIDE[active] if active in (0, 1) else _clean(text, names)
            lines += ["", f"### 第 {state.get('turn') or '?'} 回合（{who}的回合）"]
            if len(players) == 2:
                lines.append(f"- 生命：我方 {players[0].get('life')}，對手 {players[1].get('life')}")
                lines.append(f"- 我方手牌 {_hand(players[0])}")
                lines.append(f"- 對手手牌 {_hand(players[1])}")
                lines.append(f"- 戰場：我方 {_board(players[0], type_of)}；對手 {_board(players[1], type_of)}")
            continue
        if kind == "MATCH_RESULTS":
            continue
        lines.append(f"- {_clean(text, names)}")
    for rest in by_index.values():
        for d in rest:
            lines.append(_decision_line(d, pilots))
    return "\n".join(lines)


def _pick_games(run: dict, games: list[str] | None, max_games: int) -> list[dict]:
    all_games = run.get("games", [])
    if games:
        wanted = set(games)
        return [g for g in all_games if g["id"] in wanted]
    if len(all_games) <= max_games:
        return all_games
    losses = [g for g in all_games if g.get("winner") == 1]
    rest = [g for g in all_games if g.get("winner") != 1]
    return (losses + rest)[:max_games]


def export_markdown(results: Path, run_id: str, games: list[str] | None = None,
                    max_games: int = DEFAULT_MAX_GAMES, type_of=lambda name: None) -> tuple[str, str]:
    """回傳 (檔名, Markdown 內容)。找不到結果時丟 FileNotFoundError。"""
    run_dir = _safe(results, run_id)
    run = read_run(results, run_id)
    meta = {}
    if (run_dir / "run.json").exists():
        meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    pilots = run.get("pilots") or ["Forge AI", "Forge AI"]
    players = run.get("players") or ["?", "?"]
    picked = _pick_games(run, games, max_games)
    replays = []
    for g in picked:
        try:
            replays.append((g, load_replay(results, run_id, g["id"], type_of=type_of)))
        except FileNotFoundError:
            continue
    has_llm = any(p != "我自己" and not is_forge_pilot(p) for p in pilots)
    approximate = any(r.get("approximate") for _, r in replays)

    out = [_intro(has_llm, approximate), "", "## 對局設定", ""]
    out.append(f"- 結果資料夾：`{run_id}`" + (f"，亂數種子 {meta['seed']}" if meta.get("seed") is not None else ""))
    for seat in (0, 1):
        out.append(f"- {SIDE[seat]}：{players[seat] or '?'}（駕駛：{pilots[seat]}）")
    for seat, path in enumerate(run_deck_paths(run_dir, meta) if meta else []):
        if path is None:
            continue
        try:
            deck = parse_deck(path)
        except (OSError, ValueError):
            continue
        out += ["", f"### {SIDE[seat]}牌表", "", "```", _deck_text(deck), "```"]

    all_games = run.get("games", [])
    wins = sum(1 for g in all_games if g.get("winner") == 0)
    losses = sum(1 for g in all_games if g.get("winner") == 1)
    draws = len(all_games) - wins - losses
    out += ["", "## 勝負總表", "", f"共 {len(all_games)} 局：我方 {wins} 勝、對手 {losses} 勝" + (f"、平手 {draws}" if draws else "") + "。", ""]
    out += ["| 局 | 勝方 | 回合 |", "|---|---|---|"]
    for n, g in enumerate(all_games, start=1):
        w = g.get("winner")
        out.append(f"| {n} | {'平手' if w is None else SIDE[w]} | {g.get('turns') or '?'} |")
    if len(replays) < len(all_games):
        out.append("")
        out.append(f"下面只附 {len(replays)} 局的細節（優先附我方輸掉的局）。")

    stats = meta.get("pilot_stats") or {}
    if has_llm and stats:
        out += ["", "LLM 決策統計："]
        for seat, st in sorted(stats.items()):
            out.append(f"- {SIDE[int(seat)]}：{st.get('decisions', 0)} 次決策，被引擎拒絕重問 {st.get('retries', 0)} 次，"
                       f"格式不對重問 {st.get('reasked', 0)} 次，"
                       f"交給 Forge AI {st.get('fallbacks', 0) + st.get('delegated', 0)} 次，"
                       f"平均每次 {st.get('seconds', 0) / max(1, st.get('decisions', 0)):.1f} 秒")

    for g, replay in replays:
        number = all_games.index(g) + 1 if g in all_games else "?"
        decisions = []
        if g["id"].startswith("game-") and g["id"][5:].isdigit():
            decisions = load_decisions(run_dir, int(g["id"][5:]))
        out += ["", _game_md(replay, decisions, pilots, f"第 {number} 局", type_of)]

    name = f"deckanvil-{run_id}" + (f"-{picked[0]['id']}" if games and len(picked) == 1 else "") + ".md"
    return name, "\n".join(out).rstrip() + "\n"
