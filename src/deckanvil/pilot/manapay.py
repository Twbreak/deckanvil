"""簡單的付款明細：替測試和腳本駕駛（deckanvil combo-check --pilot script）寫出 pay，省得每一步自己算。

駕駛的規則是「法術力怎麼付由模型寫在 pay 裡，Forge 只照著付」。模型駕駛不走這裡；腳本不是模型，所以用貪婪法寫一份：
先付有顏色的，挑能產的顏色最少的來源；再用剩下的來源付無色和 X。只處理常見的費用，算不出來就回傳 None。
"""

from __future__ import annotations

import re

COLORS = "WUBRGC"


def shards(cost: str, x: int = 0) -> list[str] | None:
    out: list[str] = []
    for s in re.findall(r"\{([^}]+)\}", cost or ""):
        if s.isdigit():
            out += ["1"] * int(s)
        elif s == "X":
            out += ["1"] * x
        elif s in COLORS or "/" in s:
            out.append(s)
        elif s in ("T", "Q", "E"):
            continue
        else:
            return None
    return out


def tappers(req: dict, action: dict) -> list[dict]:
    """召集、即興、水馭能橫置的牌：自己戰場上未橫置、不是法術力來源的生物和神器。生物的顏色看費用。"""
    texts = req.get("card_texts") or {}
    mana = {s["id"] for s in req.get("mana_sources") or []}
    out = []
    for c in ((req.get("state") or {}).get("battlefield") or {}).get("you") or []:
        info = texts.get(c.get("name"), {})
        kind = info.get("type", "")
        if c.get("tapped") or c["id"] in mana or c["id"] == action.get("card") or not any(k in kind for k in ("Creature", "Artifact")):
            continue
        colors = "".join(ch for ch in "WUBRG" if "Creature" in kind and ch in info.get("cost", ""))
        out.append({"id": c["id"], "colors": colors + "C"})
    return out


def autopay(req: dict, action: dict, x: int | None = None, convoke: bool = False) -> list[str] | None:
    """依 priority 請求和選的動作寫出 pay；不用付就是 []。convoke：地不夠時再加上能橫置的生物和神器。"""
    need = shards(action.get("cost", ""), x or 0)
    if need is None:
        return None
    taps_self = "{T}" in (action.get("cost") or "")
    sources = [s for s in req.get("mana_sources") or [] if not s.get("tapped")
               and not (taps_self and s["id"] == action.get("card"))]
    if convoke:
        sources += tappers(req, action)
    pool = list(((req.get("state") or {}).get("you") or {}).get("mana_pool_colors") or "")
    pay: list[str] = []
    extra: list[str] = []  # 一次產好幾點的來源多出來的，後面的費用先用它，不用再寫一項

    def take(colors: str) -> bool:
        for c in colors:
            if c in extra:
                extra.remove(c)
                return True
        for c in colors:
            if c in pool:
                pool.remove(c)
                pay.append(f"pool:{c}")
                return True
        fits = [s for s in sources if any(c in (s.get("colors") or "") and (s.get("amounts") or {}).get(c, 1) for c in colors)]
        if not fits:
            return False
        s = min(fits, key=lambda s: len(s.get("colors") or ""))
        sources.remove(s)
        color = next(c for c in colors if c in s["colors"] and (s.get("amounts") or {}).get(c, 1))
        pay.append(f"{s['id']}:{color}")
        if together := s.get("together"):  # 「加 {G}{U}」的地：寫哪一色都一起產
            extra.extend(together.replace(color, "", 1))
        else:
            extra.extend(color * ((s.get("amounts") or {}).get(color, 1) - 1))
        return True

    for s in sorted(need, key=lambda s: s == "1"):
        if s == "1":
            if not take(COLORS):
                return None
        elif s.endswith("/P"):
            if not take(s[0]):
                pay.append("life")
        elif "/" in s:
            if not take(s.replace("/", "").replace("2", "")):
                return None
        elif not take(s):
            return None
    return pay


def with_pay(req: dict, answer: dict) -> dict:
    """priority 的答案沒寫 pay 時補上；讓過、上地、算不出來的照原樣。"""
    if req.get("kind") != "priority" or "pay" in answer or answer.get("action") in (None, "pass"):
        return answer
    action = next((a for a in req.get("actions") or [] if a.get("id") == answer["action"]), None)
    if not action or action.get("kind") == "land":
        return answer
    pay = autopay(req, action, answer.get("x"))
    if pay is None:
        pay = autopay(req, action, answer.get("x"), convoke=True)
    return answer if pay is None else {**answer, "pay": pay}
