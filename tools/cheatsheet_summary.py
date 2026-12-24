"""彙總好幾次 deckanvil cheatsheet 的結果：每次的耗時、提案數、靜態檢查和 Forge 試打通過數、沒過的原因。

用法：uv run python tools/cheatsheet_summary.py <放各次結果的資料夾> [--out summary.md]
每個子資料夾是一次的結果（有 cheatsheet.json；寫不出小抄的只有 asks.json，也會列出來）。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def one(run: Path) -> dict:
    sheet, asks = run / "cheatsheet.json", run / "asks.json"
    if not sheet.is_file():
        n = len(json.loads(asks.read_text(encoding="utf-8"))) if asks.is_file() else 0
        return {"run": run.name, "ok": False, "asks": n}
    d = json.loads(sheet.read_text(encoding="utf-8"))
    rej, ok = d["rejected"], d["combos"]
    static = sum(1 for r in rej if r["stage"] == "static")
    return {"run": run.name, "ok": True, "deck": d["deck"]["name"], "seconds": d["seconds"], "asks": len(d["asks"]),
            "ask_seconds": round(sum(a["seconds"] for a in d["asks"])),
            "truncated": sum(1 for a in d["asks"] if a["truncated"]),
            "proposals": len(rej) + len(ok), "static_ok": len(rej) + len(ok) - static, "forge_ok": len(ok),
            "round2_ok": sum(1 for e in ok if e["round"] == 2), "noted": sum(1 for e in ok if e.get("forge_chose")),
            "reasons": dict(Counter(r["reason"] for r in rej)),
            "passed": [{"name": e["name"], "cards": sorted(set(e["start"].get("hand", []) + [
                c for c in e["start"].get("battlefield", []) if c not in BASICS])),
                "result": [(c["type"], c.get("name"), c["observed"]) for c in e["claims"]]} for e in ok]}


BASICS = {"Mountain", "Swamp", "Island", "Forest", "Plains"}


def table(rows: list[dict]) -> str:
    out = ["| 次 | 牌組 | 秒 | 問模型（秒） | 提案 | 靜態通過 | Forge 通過 | 其中重寫後 | 有代選註 | 沒過的原因 |", "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if not r["ok"]:
            out.append(f"| {r['run']} | — | — | {r['asks']} 次 | 寫不出小抄 | | | | | |")
            continue
        reasons = "、".join(f"{k} {v}" for k, v in sorted(r["reasons"].items())) or "—"
        out.append(f"| {r['run']} | {r['deck']} | {r['seconds']:.0f} | {r['asks']} 次（{r['ask_seconds']}） | {r['proposals']} | "
                   f"{r['static_ok']} | {r['forge_ok']} | {r['round2_ok']} | {r['noted']} | {reasons} |")
    done = [r for r in rows if r["ok"]]
    if done:
        p, s, f = (sum(r[k] for r in done) for k in ("proposals", "static_ok", "forge_ok"))
        out.append(f"| 合計 {len(done)}／{len(rows)} 次有小抄檔 | | {sum(r['seconds'] for r in done):.0f} | | {p} | {s} | {f} | "
                   f"{sum(r['round2_ok'] for r in done)} | {sum(r['noted'] for r in done)} | "
                   f"有通過的 {sum(1 for r in done if r['forge_ok'])} 次 |")
    out += ["", "通過的每一條（用到的非基本地的牌 → Forge 看到的結果）：", ""]
    for r in done:
        for e in r["passed"]:
            result = "、".join(f"{t}{'(' + n + ')' if n else ''}={v}" for t, n, v in e["result"])
            out.append(f"- {r['run']}｜{e['name']}｜{' + '.join(e['cards'])} → {result}")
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
