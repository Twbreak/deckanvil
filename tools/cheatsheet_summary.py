"""彙總好幾次 deckanvil cheatsheet 的結果：每次的耗時、確認和還沒驗證的串聯數、拿掉的數量和原因。

用法：uv run python tools/cheatsheet_summary.py <放各次結果的資料夾> [--out summary.md]
每個子資料夾是一次的結果（有 cheatsheet.json；寫不出小抄的只有 asks.json，也會列出來）。只讀 deckanvil-cheatsheet/2，
舊格式的列出來但不統計。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

SCHEMA = "deckanvil-cheatsheet/2"
REASONS = ("牌表裡沒有", "牌面上沒有這句話")  # rejected 的 detail 前後有牌名和引用，同一種原因算在一起


def why(rejected: dict) -> str:
    if rejected.get("stage") == "forge":
        return "Forge 沒看到引用的反應"
    return next((r for r in REASONS if r in rejected["detail"]), rejected["detail"])


def one(run: Path) -> dict:
    sheet, asks = run / "cheatsheet.json", run / "asks.json"
    if not sheet.is_file():
        n = len(json.loads(asks.read_text(encoding="utf-8"))) if asks.is_file() else 0
        return {"run": run.name, "ok": False, "asks": n, "problem": "寫不出小抄"}
    d = json.loads(sheet.read_text(encoding="utf-8"))
    if d.get("schema") != SCHEMA:
        return {"run": run.name, "ok": False, "asks": len(d.get("asks") or []), "problem": f"舊格式（{d.get('schema')}），要重跑"}
    links, rejected = d["links"], d["rejected"]
    model = [x for x in links if x["by"] == "model"]
    stages = Counter(r.get("stage") for r in rejected)  # 角色、不要做的事沒有 stage
    return {"run": run.name, "ok": True, "deck": d["deck"]["name"], "seconds": d["seconds"], "asks": len(d["asks"]),
            "ask_seconds": round(sum(a["seconds"] for a in d["asks"])),
            "confirmed": sum(x["verified"] for x in model), "seen_by_forge": len(links) - len(model),
            "unverified": sum(not x["verified"] for x in model), "errors": sum("error" in x for x in model),
            "round2": sum(x["round"] == 2 for x in model), "static": stages["static"], "forge": stages["forge"],
            "reasons": dict(Counter(why(r) for r in rejected)),
            "links": [{k: x[k] for k in ("from", "to", "verified", "by", "round", "seen")} for x in links]}


COLUMNS = {"confirmed": "確認", "unverified": "還沒驗證", "errors": "其中 Forge 出錯", "round2": "重讀後留下", "seen_by_forge": "Forge 自己看到",
           "static": "靜態沒過", "forge": "Forge 沒看到"}


def table(rows: list[dict]) -> str:
    out = [f"| 次 | 牌組 | 秒 | 問模型（秒） | {' | '.join(COLUMNS.values())} | 拿掉或重讀的原因 |", "|---" * (len(COLUMNS) + 5) + "|"]
    for r in rows:
        if not r["ok"]:
            out.append(f"| {r['run']} | — | — | {r['asks']} 次 |{' |' * len(COLUMNS)} {r['problem']} |")
            continue
        reasons = "、".join(f"{k} {v}" for k, v in sorted(r["reasons"].items())) or "—"
        out.append(f"| {r['run']} | {r['deck']} | {r['seconds']:.0f} | {r['asks']} 次（{r['ask_seconds']}） | "
                   f"{' | '.join(str(r[k]) for k in COLUMNS)} | {reasons} |")
    done = [r for r in rows if r["ok"]]
    if done:
        out.append(f"| 合計 {len(done)}／{len(rows)} 次有小抄檔 | | {sum(r['seconds'] for r in done):.0f} | | "
                   f"{' | '.join(str(sum(r[k] for r in done)) for k in COLUMNS)} | 有確認過的 {sum(r['confirmed'] > 0 for r in done)} 次 |")
    out += ["", "每一條串聯（Forge 看到的）：", ""]
    for r in done:
        for x in r["links"]:
            by = "，Forge 自己看到的" if x["by"] == "forge" else "，重讀後" if x["round"] == 2 else ""
            out.append(f"- {r['run']}｜{x['from']} → {x['to']}｜{'確認' if x['verified'] else '還沒驗證'}{by}" + (f"｜{x['seen']}" if x["seen"] else ""))
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    rows = [one(p) for p in sorted(args.root.iterdir()) if p.is_dir()]
    text = table(rows)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
