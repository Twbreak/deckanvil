"""決策規格檢查：拿同一批固定題目問一個模型，看它能不能照規格交出合法答案。不開 Forge，也不評打得好不好。

換模型之前先跑這個：協議、提示和決策程式都不用改，只換 --model 和 --base-url。

    uv run python -m deckanvil.pilot.conformance --base-url http://127.0.0.1:8000/v1 --model 模型名稱 --out 輸出.json

每一題先問一次，不合法就照實戰的方式附上原因重問一次。輸出各題型的第一次合法率、重問後修正率、原封不動
重送的次數，以及每一題的原始回應。

合不合法只看請求裡列出的候選、數量和分配規則（local_problem，訊息跟 Java 退回時一樣）。付款對不對、攻擊有沒有
違反卡牌的限制，要 Forge 才知道，所以出牌題只檢查動作編號。實際對局用 deckanvil.pilot.study。

題目檔（benches/protocol-questions.json）是 {"hellos": [...], "questions": [{"id", "hello", "source", "notes", "request"}]}，
從本專案自己的對局紀錄挑出來；source 是 synthetic 的是改自實際題目的合成題。
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

QUESTIONS = Path("benches/protocol-questions.json")
# 每個候選剛好用到一次的題目
ARRANGED = ("scry", "surveil", "order", "trigger_order")


def _picked(answer: dict, field: str, ids: list[int], used: list[int]) -> str | None:
    """跟 Java 的 readCards 一樣：逐個檢查，用過的不能再用。"""
    if not isinstance(answer.get(field), list):
        return f"缺少陣列 {field}"
    for i in answer[field]:
        if i not in ids or i in used:
            return f"卡牌 id 重複或不在清單裡：{i}"
        used.append(i)
    return None


def local_problem(req: dict, answer: dict[str, Any]) -> str | None:
    """這個答案（引擎的欄位）合不合法；不合法時傳回跟 Java 一樣的原因。"""
    kind = req["kind"]
    if answer.get("delegate"):
        return "模型未提交合法回答，請重新依格式決定"
    if kind in ("scry", "surveil"):
        ids, used = [c["id"] for c in req["candidates"]], []
        problem = _picked(answer, "cards", ids, used) or _picked(answer, "bottom" if kind == "scry" else "graveyard", ids, used)
        return problem or (None if len(used) == len(ids) else "每張牌都要分配恰好一次")
    if kind in ("search", "discard", "sacrifice", "effect", "order"):
        ids, used = [c["id"] for c in req["candidates"]], []
        if problem := _picked(answer, "cards", ids, used):
            return problem
        if req.get("optional") and not used or len(used) == 1 and used[0] in (req.get("instead_one") or []):
            return None
        return None if req["min"] <= len(used) <= req["max"] else f"要選 {req['min']}～{req['max']} 張"
    if kind == "tuck":
        cards = answer.get("cards") or []
        if missing := [i for i in cards if i not in [c["id"] for c in req["hand"]]]:
            return f"卡牌 {missing[0]} 不在手上"
        return None if len(set(cards)) == len(cards) == req["count"] else f"必須剛好選 {req['count']} 張"
    if kind in ("trigger_order", "effect_options"):
        modes, picked = req["modes"], answer.get("modes")
        if not isinstance(picked, list):
            return "缺少 modes"
        if len(set(picked)) != len(picked) or set(picked) - {o["mode"] for o in modes["options"]}:
            return "選項重複或不存在"
        return None if modes["min"] <= len(picked) <= modes["max"] else f"要選 {modes['min']}～{modes['max']} 個"
    if kind == "trigger_choices":
        x = answer.get("x")
        return None if req.get("x") is None or x in req["x"] else f"x 不能是 {x}，可以是 {json.dumps(req['x'])}"
    if kind == "number":
        return None if req["min"] <= answer["x"] <= req["max"] else f"x 要在 {req['min']}～{req['max']} 之間"
    if kind == "combat_damage":
        damage, recipients = answer.get("damage") or [], req["recipients"]
        if len(damage) != len(recipients):
            return "damage 必須依序列出每個對象的傷害，沒分到填 0"
        lethal = True
        for amount, to in zip(damage, recipients):
            if amount and not lethal and to.get("requires_lethal"):
                return "必須先對前面所有對象分配致命傷害"
            lethal = lethal and amount >= to.get("lethal", 0)
        return None if min(damage) >= 0 and sum(damage) == req["total"] else f"必須分配全部 {req['total']} 點傷害"
    if kind == "attack":
        can = {c["id"]: [str(d) for d in c["can_attack"]] for c in req["attackers"]}
        for a in answer.get("attacks") or []:
            if a["attacker"] not in can:
                return f"生物 {a['attacker']} 不能攻擊"
            if str(a.get("defender")) not in can[a["attacker"]]:
                return f"生物 {a['attacker']} 不能攻擊 {a.get('defender')}"
        return None
    if kind == "block":
        can = {c["id"]: c for c in req["blockers"]}
        names = {c["id"]: c["name"] for c in [*req["blockers"], *req["attackers"]]}
        done: dict[int, int] = {}
        for b in answer.get("blocks") or []:
            blocker, attacker = b["blocker"], b["attacker"]
            if blocker not in can or attacker not in names:
                return f"阻擋 {json.dumps(b)} 裡的生物不在清單裡"
            if blocker in done:  # 請求沒有寫哪些生物能多擋，題目檔裡也沒有這種生物
                return (f"[{blocker}] {names[blocker]} 已經在擋 [{done[blocker]}] {names[done[blocker]]}，不能再擋 "
                        f"[{attacker}] {names[attacker]}：一隻生物只能擋一個攻擊者，要擋哪一個只能選一個")
            if attacker not in can[blocker]["can_block"]:
                return f"{names[blocker]} 不能阻擋 {names[attacker]}"
            done[blocker] = attacker
        return None
    if kind == "priority":
        action = answer.get("action")
        return None if action in [a["id"] for a in req["actions"]] else f"沒有這個動作 id：{action}"
    return None  # mulligan、trigger、name：型別對就合法


def ask(backend, question: dict, hello: dict) -> dict[str, Any]:
    """問一題，不合法就附原因重問一次。"""
    req = question["request"]
    out: dict[str, Any] = {"id": question["id"], "kind": req["kind"], "source": question["source"], "attempts": []}
    for _ in range(2):
        backend.start_game(hello)
        backend.notes = question.get("notes") or ""
        d = backend.decide(req)
        problem = local_problem(req, d.answer)
        out["attempts"].append({"answer": d.answer, "reason": d.reason, "problem": problem, "error": d.error,
                                "seconds": round(d.seconds, 2), "usage": d.usage, "response": d.response})
        if problem is None:
            break
        previous = {} if d.answer.get("delegate") else d.answer
        req = {**req, "attempt": 2, "error": problem, "previous": previous}
    return out


def summarize(rows: list[dict]) -> dict[str, dict[str, Any]]:
    """各題型的統計，加上排列類（arranged）、合成題（synthetic）和全部（total）的小計。"""
    groups: dict[str, Counter] = {}
    for row in rows:
        tries = row["attempts"]
        first = tries[0]["problem"] is None
        names = [row["kind"], "total"] + (["arranged"] if row["kind"] in ARRANGED else []) + (
            ["synthetic"] if row["source"] == "synthetic" else [])
        for name in names:
            c = groups.setdefault(name, Counter())
            c["questions"] += 1
            c["first_legal"] += first
            c["legal"] += tries[-1]["problem"] is None
            c["no_answer"] += any(t["answer"].get("delegate") is True for t in tries)
            c["repeated"] += len(tries) > 1 and tries[0]["answer"] == tries[1]["answer"]
    return {name: {**c, "first_legal_rate": c["first_legal"] / c["questions"], "legal_rate": c["legal"] / c["questions"]}
            for name, c in sorted(groups.items())}


def load(path: Path, kinds: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["hellos"], [q for q in data["questions"] if not kinds or q["request"]["kind"] in kinds]


def check(make, hellos: list[dict], questions: list[dict], jobs: int = 1) -> list[dict]:
    """make() 給一個後端。每題用自己的後端，筆記和題目狀態才不會互相影響。"""
    def one(q):
        return ask(make(), q, hellos[q["hello"]])

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(one, questions))


def table(summary: dict[str, dict]) -> str:
    lines = ["| 題型 | 題數 | 第一次合法 | 重問後合法 | 沒交出答案 | 原封不動重送 |", "|---|---:|---:|---:|---:|---:|"]
    for name, c in summary.items():
        lines.append(f"| {name} | {c['questions']} | {c['first_legal']}（{c['first_legal_rate']:.0%}） | "
                     f"{c['legal']}（{c['legal_rate']:.0%}） | {c['no_answer']} | {c['repeated']} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from .backends import OllamaBackend, OpenAICompatBackend

    p = argparse.ArgumentParser(description="用固定題目檢查一個模型能不能照決策規格作答")
    p.add_argument("--model", required=True)
    p.add_argument("--base-url", help="OpenAI 相容伺服器；不給就用 Ollama")
    p.add_argument("--host", default="http://127.0.0.1:11434", help="Ollama 位址")
    p.add_argument("--questions", type=Path, default=QUESTIONS)
    p.add_argument("--kinds", nargs="+", help="只問這些題型")
    p.add_argument("--schema", choices=("question", "kind"), default="question",
                   help="排列類的 schema：question 依每一題的候選收緊，kind 同一種題型都一樣")
    p.add_argument("--instructions", default="", help="加進系統提示的額外指示，要跟實際對局一樣時用")
    p.add_argument("--sampling", type=json.loads, default={"temperature": 0, "seed": 20261218, "max_tokens": 2048},
                   help="取樣參數（JSON），原樣放進請求")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args(argv)

    def make():
        if args.base_url:
            b = OpenAICompatBackend(args.model, base_url=args.base_url, effort="low", sampling=args.sampling,
                                    instructions=args.instructions)
        else:
            b = OllamaBackend(args.model, host=args.host, effort="low", instructions=args.instructions)
        b.hide_opponent = True
        b.question_schema = args.schema == "question"
        return b

    hellos, questions = load(args.questions, args.kinds)
    config = make().config()
    start = time.perf_counter()
    rows = check(make, hellos, questions, args.jobs)
    summary = summarize(rows)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"config": config, "schema": args.schema, "seconds": round(time.perf_counter() - start, 1),
                                    "summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(table(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
