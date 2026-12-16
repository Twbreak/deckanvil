"""把 Scryfall 資料轉成模擬用的卡牌模型。"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .deck import Deck
from .mana import COLORS, Cost, parse_cost
from .scryfall import CardDB, is_token, norm

_SPELL_TYPES = ("Instant", "Sorcery")
# 「{T}: Add …」或「{T}, Pay 1 life: Add …」這種能重複使用的法術力異能；
# Burning-Tree Emissary 這種進場加一次法術力的不算
_TAP_FOR_MANA = re.compile(r"\{T\}[^.:]*:\s*Add\b", re.IGNORECASE)
# 地的「免費」法術力異能：只要 {T}（或 {T}, Pay N life）就能產。
# Capital City 的「{1}, {T}: Add one mana of any color」要多付法術力，不算它能產該色。
_FREE_LAND_MANA = re.compile(r"^\{T\}(?:, Pay \d+ life)?: Add (.+)", re.IGNORECASE)


def _free_land_colors(text: str) -> frozenset[str]:
    colors: set[str] = set()
    for line in text.splitlines():
        m = _FREE_LAND_MANA.match(line.lstrip("("))
        if not m:
            continue
        body = m.group(1)
        if "any color" in body:
            colors |= set(COLORS)
        colors |= set(re.findall(r"\{([WUBRGC])\}", body))
    return frozenset(colors)


@dataclass(frozen=True, eq=False)
class SimCard:
    name: str
    cost_text: str = ""
    is_land: bool = False
    land_colors: frozenset[str] = frozenset()  # 當地用時能產的顏色（"C" 是無色）
    spell_costs: tuple[Cost, ...] = ()  # 可以施放的每一面（分割牌、冒險牌、雙面牌）
    mv: int = 0
    mana_source: frozenset[str] | None = None  # 非地的法術力來源（法術力生物／神器）
    mdfc_land: bool = False  # 正面是咒語、背面是地的模組化雙面牌

    @property
    def key(self) -> str:
        return norm(self.name)


@dataclass
class SimDeck:
    name: str
    cards: list[SimCard]
    counts: list[int]
    commander: list[SimCard]
    colors: frozenset[str]

    @property
    def size(self) -> int:
        return sum(self.counts)


def forge_name(data: dict) -> str:
    """Forge 的卡名：分割牌用全名（A // B），其他雙面／冒險牌用正面名稱。"""
    if data.get("layout") in ("split", "aftermath"):
        return data["name"]
    faces = data.get("card_faces")
    return faces[0]["name"] if faces else data["name"]


def build_card(data: dict, deck_colors: frozenset[str]) -> SimCard:
    layout = data.get("layout", "normal")
    faces = data.get("card_faces") or [data]
    front = faces[0]
    front_type = front.get("type_line") or data.get("type_line", "")
    produced = frozenset(data.get("produced_mana") or ())
    name = data["name"]

    if "Land" in front_type:
        # 擷取地、Evolving Wilds 之類不直接產法術力的地：當作能產牌組裡任何顏色
        free = _free_land_colors(front.get("oracle_text") or data.get("oracle_text") or "")
        return SimCard(name=name, is_land=True, land_colors=free or produced or deck_colors or frozenset("C"))

    castable = [front]
    mdfc_land = False
    if layout in ("split", "aftermath", "adventure"):
        castable = list(faces)
    elif layout == "modal_dfc" and len(faces) > 1:
        if "Land" in (faces[1].get("type_line") or ""):
            mdfc_land = True
        else:
            castable = list(faces)

    with_cost = [f for f in castable if f.get("mana_cost")]
    costs = tuple(parse_cost(f["mana_cost"]) for f in with_cost)
    mv = int(data.get("cmc") or 0)
    if layout in ("split", "aftermath") and costs:
        mv = min(c.total for c in costs)  # Scryfall 的 cmc 是兩半加總，這裡用便宜那半
    permanent = not any(t in front_type for t in _SPELL_TYPES)
    taps_for_mana = bool(_TAP_FOR_MANA.search(front.get("oracle_text") or data.get("oracle_text") or ""))
    return SimCard(
        name=name,
        cost_text=" // ".join(f["mana_cost"] for f in with_cost),
        spell_costs=costs,
        mv=mv,
        mana_source=produced if produced and permanent and taps_for_mana and not mdfc_land else None,
        mdfc_land=mdfc_land,
        land_colors=(produced or deck_colors) if mdfc_land else frozenset(),
    )


def without_tokens(deck: Deck, db: CardDB) -> tuple[Deck, list[str]]:
    """拿掉牌表裡的衍生物，回傳（剩下的牌組, 拿掉的名字）。快取裡沒有資料的牌照留。

    衍生物留在牌表裡，Forge 會說找不到牌，而且整個改用完整載入卡片腳本，每次啟動多約 9 秒。"""
    def token(e) -> bool:
        return e.name in db and is_token(db.get(e.name))

    dropped = list(dict.fromkeys(e.name for e in deck.main + deck.sideboard + deck.commander if token(e)))
    keep = {k: [e for e in getattr(deck, k) if not token(e)] for k in ("main", "sideboard", "commander")}
    return (replace(deck, **keep) if dropped else deck), dropped


def load_sim_deck(deck: Deck, db: CardDB) -> SimDeck:
    entries = deck.main + deck.commander
    db.ensure(e.name for e in entries)
    deck, _ = without_tokens(deck, db)

    # 先建非地牌，算出牌組顏色，再建地（擷取地要知道牌組有哪些顏色）
    def merged(items):
        out: dict[str, tuple[dict, int]] = {}
        for e in items:
            data = db.get(e.name)
            prev = out.get(data["name"])
            out[data["name"]] = (data, (prev[1] if prev else 0) + e.count)
        return out

    main = merged(deck.main)
    commander = merged(deck.commander)
    # 牌組顏色：單色符號一定算；混血符號只有在它的顏色都沒出現過時才算（{R/G} 在紅單裡不算綠）
    mono: set[str] = set()
    hybrids: list[frozenset[str]] = []
    for data, _ in [*main.values(), *commander.values()]:
        for cost in build_card(data, frozenset()).spell_costs:
            for pip in cost.pips:
                colored = pip & frozenset(COLORS)
                if len(colored) == 1:
                    mono |= colored
                elif colored:
                    hybrids.append(colored)
    colors = set(mono)
    for pip in hybrids:
        if not pip & mono:
            colors |= pip
    deck_colors = frozenset(colors)

    cards, counts = [], []
    for data, n in main.values():
        cards.append(build_card(data, deck_colors))
        counts.append(n)
    cmd = [build_card(data, deck_colors) for data, n in commander.values() for _ in range(n)]
    return SimDeck(deck.name, cards, counts, cmd, deck_colors)
