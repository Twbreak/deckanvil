"""衍生物（token）的資料和卡圖：向 Scryfall 查同名的衍生物，再挑出這一局的那一種。

Forge 給的名字是「Hero Token」，Scryfall 上叫「Hero」。同名的衍生物常有好幾種（Hero 有 1/1 無色的，也有 3/2 白色
警戒的），Scryfall 的 all_parts 寫了每一種是哪些牌產生的，所以用這一局出現過的牌來挑。挑不出來就不給，不亂猜。
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ..fileio import write_atomic
from ..scryfall import API, HEADERS, fetch, norm

SUFFIX = " Token"


def _request(name: str) -> list[dict]:
    query = urllib.parse.urlencode({"q": f'!"{name}" t:token', "unique": "cards"})
    req = urllib.request.Request(f"{API}/cards/search?{query}", headers=HEADERS)
    try:
        return json.loads(fetch(req).decode("utf-8")).get("data", [])
    except urllib.error.HTTPError as e:
        if e.code == 404:  # 沒有這種衍生物
            return []
        raise


def _slim(card: dict) -> dict:
    makers = {p["name"] for p in card.get("all_parts") or [] if p.get("id") != card["id"]}
    return {
        "id": card["id"], "name": card["name"], "type_line": card.get("type_line", ""),
        "oracle_text": card.get("oracle_text", ""), "colors": card.get("colors") or [],
        "images": {k: card["image_uris"][k] for k in ("normal", "art_crop") if k in card["image_uris"]},
        # 雙面牌寫成「A // B」，盤面上只有其中一面的名字
        "makers": sorted({norm(side) for m in makers for side in m.split(" // ")}),
    }


class TokenDB:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        try:
            self.tokens: dict[str, list[dict]] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.tokens = {}

    def variants(self, name: str) -> list[dict]:
        """這個名字的所有衍生物；查過的讀快取。連不上 Scryfall 時是空的，而且不記下來，下次再查。"""
        key = norm(name)
        with self.lock:
            if key not in self.tokens:
                try:
                    found = _request(name.replace('"', ""))
                except (OSError, ValueError):
                    return []
                self.tokens[key] = [_slim(c) for c in found if norm(c["name"]) == key and c.get("image_uris")]
                self.path.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(self.path, json.dumps(self.tokens, ensure_ascii=False).encode("utf-8"))
            return self.tokens[key]

    def pick(self, forge_name: str, cards: set[str]) -> dict | None:
        """forge_name（例如 Hero Token）在這一局是哪一種；cards 是這一局出現過的牌名（norm 過）。"""
        if not forge_name.endswith(SUFFIX):
            return None
        variants = self.variants(forge_name.removesuffix(SUFFIX))
        if len(variants) == 1:
            return variants[0]
        best = max(variants, key=lambda t: len(cards.intersection(t["makers"])), default=None)
        return best if best and cards.intersection(best["makers"]) else None

    def image(self, token_id: str, version: str) -> str | None:
        with self.lock:
            return next((t["images"].get(version) for ts in self.tokens.values() for t in ts if t["id"] == token_id), None)


def token_info(forge_name: str, token: dict) -> dict:
    """跟 server.card_info 一樣的欄位，多了 token_id（卡圖用）和 colors（衍生物沒有費用，顏色要另外給）。"""
    return {"name": forge_name, "mana_cost": "", "type_line": token["type_line"], "oracle_text": token["oracle_text"],
            "cmc": 0, "faces": [], "dfc": False, "land_colors": "", "token_id": token["id"],
            "colors": "".join(c for c in "WUBRG" if c in token["colors"])}
