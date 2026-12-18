"""對手公開資訊的啟發式模型。只接受玩家看得到的決策資料，沒有 Forge 或牌表介面。"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from math import comb

from .tactics import RESPONSES

# 單一顏色的瞬間。數字是總費用，字串是必需的有色符號。
COSTS = {
    "Counterspell": (2, "UU"), "Negate": (2, "U"), "Essence Scatter": (2, "U"),
    "Lightning Bolt": (1, "R"), "Shock": (1, "R"), "Doom Blade": (2, "B"),
    "Murder": (3, "BB"), "Swords to Plowshares": (1, "W"),
    "Giant Growth": (1, "G"), "Titanic Growth": (2, "G"), "Disfigure": (1, "B"),
}
BASICS = dict(Plains="W", Island="U", Swamp="B", Mountain="R", Forest="G", Wastes="C")
STYLES = ("控制", "節奏", "快攻", "中速")
# 每種風格在顏色相符時採用該類單張的先驗，並非從對手或賽事資料取得。
INCLUSION = {
    "反擊": (.65, .50, .08, .15),
    "移除": (.45, .30, .15, .50),
    "直傷": (.25, .45, .65, .30),
    "戰鬥詭計": (.03, .25, .45, .15),
}
SIGNALS = {
    "控制": {"Wrath of God", "Supreme Verdict", "Memory Deluge", "Divination", "Day of Judgment"},
    "節奏": {"Delver of Secrets", "Spell Pierce", "Unsummon", "Ponder", "Consider"},
    "快攻": {"Monastery Swiftspear", "Goblin Guide", "Lava Spike", "Lightning Strike", "Memnite"},
    "中速": {"Tarmogoyf", "Thoughtseize", "Siege Rhino", "Bloodbraid Elf", "Llanowar Elves"},
}
EVIDENCE = {
    "反擊": (3, 2, 0, 0), "移除": (1, 0, 0, 2),
    "直傷": (0, 1, 2, 0), "戰鬥詭計": (0, 1, 2, 1),
}


def _family(name, group):
    if name in ("Lightning Bolt", "Shock"):
        return "直傷"
    return "移除" if name == "Disfigure" else group


@dataclass(frozen=True)
class Risk:
    name: str
    probability: float
    revealed: bool
    spent: int
    mana: bool
    relevant: bool


def holding(pool: int, slots: int, spent: int, inclusion: float, seen: bool) -> float:
    """在手牌未知格與牌庫中均勻分配剩餘複本。先驗為 0 張或等可能的 1–4 張。"""
    if slots <= 0 or spent >= 4:
        return 0.0
    weights = []
    for copies in range(5):
        left = copies - spent
        if not 0 <= left <= pool or (seen and not copies):
            continue
        prior = inclusion / 4 if copies else 1 - inclusion
        # 看到 spent 個不同實體時，按抽到這些複本的組合數更新相對權重。
        weight = prior * comb(copies, spent)
        chance = 1 - comb(pool - slots, left) / comb(pool, left)
        weights.append((weight, chance))
    total = sum(w for w, _ in weights)
    return sum(w * p for w, p in weights) / total if total else 0.0


def _sources(name, info):
    colors = {color for land, color in BASICS.items()
              if name in (land, "Snow-Covered " + land) or land in info.get("type", "").split()}
    for ability in re.findall(r"\badd ([^.;\n]+)", info.get("text", ""), re.I):
        colors.update(re.findall(r"\{([WUBRGC])\}", ability))
        if "any color" in ability.lower():
            colors.update("WUBRG")
    return colors


def adjust(p, factor):
    if p in (0, 1):
        return p
    return min(.999, p * factor)


def estimate(req: dict, seen: list[str], factors=None):
    state = req["state"]
    opp = state.get("opponent", {})
    board = state.get("battlefield", {})
    theirs = board.get("opponent", [])
    texts = req.get("card_texts", {})
    revealed = [c for c in opp.get("revealed_hand", []) if c.get("name")]
    slots = max(0, opp.get("hand_count", 0) - len(revealed))
    pool = slots + opp.get("library", 0)
    outside = [c for c in theirs if c.get("owner") != "you"]
    outside += [c for c in board.get("you", []) if c.get("owner") == "opponent"]
    outside += opp.get("graveyard", []) + opp.get("exile", [])
    # 不把堆疊上的起動或觸發異能當作另一張牌。
    spent = Counter({c["id"]: c["name"] for c in outside
                     if c.get("name") and not c.get("token") and not c.get("face_down")}.values())
    known = {c["name"] for c in revealed}
    names = set(seen) | set(spent) | known
    scores = dict.fromkeys(STYLES, 1)
    colors = set()
    for name in sorted(names):
        info = texts.get(name, {})
        colors.update(_sources(name, info))
        colors.update(re.findall(r"[WUBRG]", info.get("cost", "")))
        if name in COSTS:
            colors.update(COSTS[name][1])
        for style, examples in SIGNALS.items():
            if name in examples:
                scores[style] += 3
                break
        else:
            if name not in COSTS:
                # 只查看已公開牌的牌面。文字提示比具名指標弱。
                text = info.get("text", "").lower()
                if "counter target" in text or "destroy all creatures" in text:
                    scores["控制"] += 2
                elif "return target" in text and "hand" in text:
                    scores["節奏"] += 1
                elif "Creature" in info.get("type", ""):
                    if "haste" in text or "prowess" in text:
                        scores["快攻"] += 1
                    elif "draw a card" in text or "destroy target" in text:
                        scores["中速"] += 1
        for group, cards in RESPONSES.items():
            if name in cards:
                for style, points in zip(STYLES, EVIDENCE[_family(name, group)], strict=True):
                    scores[style] += points

    sources = [_sources(c["name"], texts.get(c["name"], {})) for c in theirs
               if c.get("name") and not c.get("tapped") and not (c.get("sick") and "power" in c)]
    spells = [texts.get(a.get("name"), {}).get("type", "") for a in req.get("actions", [])
              if a.get("kind") == "spell"]
    creatures = any("power" in c for c in board.get("you", []) + theirs)
    risks = []
    for group, cards in RESPONSES.items():
        for name in cards:
            cost, pips = COSTS[name]
            mana = sum(bool(s) for s in sources) >= cost and sum(pips[0] in s for s in sources) >= len(pips)
            family = _family(name, group)
            priors = INCLUSION[family]
            inclusion = sum(w * p for w, p in zip(scores.values(), priors, strict=True)) / sum(scores.values())
            if pips[0] not in colors:
                inclusion *= .25
            chance = 1.0 if name in known else holding(pool, slots, spent[name], inclusion, name in names)
            if group == "反擊":
                relevant = any(not t or name == "Counterspell" or
                               (("Creature" in t) == (name == "Essence Scatter")) for t in spells)
            elif family == "戰鬥詭計":
                relevant = creatures and (bool(state.get("combat")) or bool(spells))
            else:
                relevant = creatures or family == "直傷"
            risks.append(Risk(name, adjust(chance, (factors or {}).get(name, 1)), name in known, spent[name], mana, relevant))
    return scores, sorted(risks, key=lambda r: (r.relevant and r.mana, r.probability), reverse=True)


def advice(req, seen, factors=None):
    scores, risks = estimate(req, seen, factors)
    ranked = sorted(scores, key=scores.get, reverse=True)
    style = "線索不足" if scores[ranked[0]] == 1 else "、".join(
        f"{s} {scores[s] - 1} 分" for s in ranked if scores[s] > 1)
    lines = [f"牌型線索：{style}（分數只表示相對支持度）。",
             "持有至少一張的粗估，採人工先驗與均勻抽樣，未經校準。各牌機率不能相加。"]
    if factors:
        lines[1] = '依歷史對局校準的持牌粗估，牌組分布可能不同。各牌機率不能相加。'
    candidates = []
    for r in risks:
        if not r.probability:
            continue
        label = "已展示在手" if r.revealed else f"約 {r.probability:.1%}"
        if r.spent:
            label += f"，手外已見 {r.spent} 張"
        if not r.mana:
            label += "，未見足夠來源"
        elif not r.relevant:
            label += "，目前較不相關"
        else:
            candidates.append(r.name)
        lines.append(f"{r.name}（{label}）")
    if not any(r.probability for r in risks):
        lines.append("目前沒有可推估的未知手牌或已展示的回應。")
    lines.append("優先比較：" + ("、".join(candidates[:3]) or "未見明顯風險") +
                 "。只粗看公開來源與目標，施放仍由 Forge 驗證。請權衡失去關鍵牌或致命傷害的代價，自行決定是否推演。")
    return "\n".join(lines)
