"""DeckAnvil 命令列：抽牌模擬、牌表轉換、Forge 批次對打。"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
import time
from pathlib import Path

from .programs import command
from . import goldfish, home
from .cards import SimDeck, forge_name, load_sim_deck
from .deck import parse_deck, to_dck_text
from .forge import ForgeEnv, run_gauntlet, write_summary
from .scryfall import CardDB, CardNotFound
from .stats import wilson
from .tables import pct, render

DECK_SUFFIXES = {".dck", ".txt", ".dec"}


def _deck_files(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.suffix.lower() in DECK_SUFFIXES)
        elif p.exists():
            out.append(p)
        else:
            raise FileNotFoundError(f"找不到牌組：{p}")
    if not out:
        raise FileNotFoundError("沒有找到任何牌組檔（.dck / .txt / .dec）：" + "、".join(map(str, paths)))
    return out


# ---------------------------------------------------------------- goldfish


def _print_deck_summary(sd: SimDeck) -> None:
    st = goldfish.deck_stats(sd)
    extra = f"，指揮官 {st['commander']} 張" if st["commander"] else ""
    print(f"牌組：{st['name']}（主牌 {st['size']} 張{extra}）")
    if st["size_warning"]:
        print(f"  注意：主牌 {st['size']} 張，請確認牌表格式（沒有段落標題的純文字牌表，空行之後會被當成備牌）")
    print(f"  地 {st['lands']} 張" + (f"，另有 {st['mdfc_lands']} 張背面是地的雙面牌" if st["mdfc_lands"] else ""))
    print("  法術力曲線（非地）：")
    for mv, n in enumerate(st["curve"]):
        label = "7+" if mv == 7 else str(mv)
        print(f"    {label:>2} | {n:>2} {'#' * n}".rstrip())
    print("  顏色來源（能產該色的地，含雙面地）：" + "  ".join(f"{x['color']} {x['count']}" for x in st["sources"]))
    if st["rocks"]:
        print("  非地法術力來源：" + "、".join(f"{x['count']}x {x['name']}" for x in st["rocks"]))


def _resolve_needs(exprs: list[str], db: CardDB, sd: SimDeck) -> tuple[goldfish.Need, ...]:
    """把條件裡的卡名對到 Scryfall 正式名稱（雙面牌只打正面名稱也認得）。"""
    needs, notes = goldfish.resolve_needs(exprs, lambda n: db.get(n)["name"] if n in db else None, sd)
    for note in notes:
        print(f"  注意：{note}")
    return needs


def _print_goldfish(results: list[goldfish.Result], labels: list[str], sd: SimDeck) -> None:
    rep = goldfish.report(results, labels, sd)
    T = rep["turns"]
    turn_headers = ["", *[f"T{t}" for t in range(1, T + 1)]]

    print("\n【調度】")
    print(render(["", *labels], [[m["label"], *map(pct, m["rates"])] for m in rep["mulligan"]]))
    print("\n起手 7 張的地數分布（調度前）")
    print(render(["地數", *map(str, range(8))], [["比例", *map(pct, rep["opening_lands"])]]))

    print("\n【上地】第 t 回合時場上有 t 張地的機率")
    print(render(turn_headers, [[lb, *map(pct, rates)] for rates, lb in zip(rep["land_drop"], labels)]))
    rows = []
    if rep["screw"]:
        rows.append([f"卡地：第 {rep['screw']['turn']} 回合地只有 2 張以下", *map(pct, rep["screw"]["rates"])])
    if rep["flood"]:
        rows.append([f"爆地：第 {rep['flood']['turn']} 回合手上多 2 張以上用不到的地", *map(pct, rep["flood"]["rates"])])
    if rows:
        print()
        print(render(["", *labels], rows))

    print("\n【法術力使用】每回合用法術力值高的先放（貪婪法）")
    for m, lb in zip(rep["mana"], labels):
        print(f"（{lb}）")
        print(render(turn_headers, [
            ["平均用掉法術力", *[f"{x:.2f}" for x in m["spent"]]],
            ["有施放咒語", *map(pct, m["cast_any"])],
            ["法術力全用光", *map(pct, m["used_all"])],
        ]))
    upto = rep["spent_upto"]
    print(f"前 {upto['turns']} 回合累計用掉的法術力：" + "　".join(
        f"{lb} {v:.2f}" for v, lb in zip(upto["values"], labels)))

    print("\n【顏色到位率】地數夠的前提下，第 MV 回合只靠地能不能付出這張牌的顏色（低於 90% 標 !）")
    colors = rep["colors"]
    rows = [["!" if c["low"] else "", c["name"], c["mv"], c["cost"], *["-" if x is None else pct(x) for x in c["rates"]]]
            for c in colors["rows"]]
    if rows:
        print(render(["", "卡名", "MV", "費用", *labels], rows, align="llrl" + "r" * len(labels)))
    print(f"其餘 {colors['perfect']} 張牌顏色 100% 到位" if rows else f"全部 {colors['perfect']} 張牌顏色都 100% 到位")

    if rep["needs"]:
        print("\n【湊齊條件】到第 t 回合為止（含起手）已經抓到的機率")
        for need in rep["needs"]:
            print(f"條件：{need['label']}")
            print(render(turn_headers, [[lb, *map(pct, rates)] for rates, lb in zip(need["rates"], labels)]))


def cmd_goldfish(args: argparse.Namespace) -> int:
    db = CardDB()
    sd = load_sim_deck(parse_deck(args.deck), db)
    _print_deck_summary(sd)
    needs = _resolve_needs(args.need, db, sd)
    lo, _, hi = args.keep.partition("-")
    keep = (int(lo), int(hi or lo))
    sides = {"play": [True], "draw": [False], "both": [True, False]}[args.on]
    labels = ["先手" if s else "後手" for s in sides]
    start = time.perf_counter()
    results = [
        goldfish.run(sd, goldfish.Config(games=args.games, turns=args.turns, on_play=s,
                                         keep7=keep, needs=needs, seed=args.seed))
        for s in sides
    ]
    print(f"\n模擬 {args.games:,} 局 × {len(sides)}（{'／'.join(labels)}），{args.turns} 回合，"
          f"7 張起手留 {keep[0]}～{keep[1]} 張地，耗時 {time.perf_counter() - start:.1f} 秒")
    _print_goldfish(results, labels, sd)
    return 0


# ---------------------------------------------------------------- convert / forge


def cmd_convert(args: argparse.Namespace) -> int:
    deck = parse_deck(args.deck)
    db = CardDB()
    db.ensure(e.name for e in deck.main + deck.sideboard + deck.commander)
    out = args.output or args.deck.with_suffix(".dck")
    if out.resolve() == args.deck.resolve():
        out = args.deck.with_name(args.deck.stem + "_forge.dck")
    out.write_text(to_dck_text(deck, rename=lambda n: forge_name(db.get(n))), encoding="utf-8")
    print(f"已寫入 {out}（主牌 {deck.main_count} 張）")
    return 0


def _env(args: argparse.Namespace) -> ForgeEnv:
    return ForgeEnv(args.forge_dir, args.user_dir, getattr(args, "java", "java"), getattr(args, "xmx", "3g"),
                    lazy_cards=not getattr(args, "no_lazy_cards", False))


def cmd_forge_setup(args: argparse.Namespace) -> int:
    env = _env(args)
    jar = env.jar
    profile = env.write_profile()
    print(f"Forge：{jar.name}")
    print(f"已寫入 {profile}")
    print(f"Forge 使用者資料：{env.user_dir.resolve()}")
    try:
        proc = subprocess.run(command([env.java, "-version"]), capture_output=True, text=True)
        print("Java：" + (proc.stderr or proc.stdout).splitlines()[0])
    except OSError:
        print(f"找不到 Java（{env.java}），Forge 需要 Java 17 以上")
        return 1
    return 0


def cmd_forge_update(args: argparse.Namespace) -> int:
    from . import forgeupdate

    env = _env(args)
    try:
        if args.rollback:
            before, after = forgeupdate.rollback(env.forge_dir)
            print(f"已換回：Forge {forgeupdate.describe(after)}（剛剛的 {forgeupdate.describe(before)} "
                  f"留在 {forgeupdate.backup_dir(env.forge_dir)}，再執行一次 --rollback 會換回來）")
            return 0
        forgeupdate.update(env, channel="snapshot" if args.dev else "release", force=args.force,
                           check_only=args.check, full=args.full, test=not args.no_test,
                           keep_download=args.keep_download)
    except RuntimeError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 1
    return 0


def cmd_forge_check(args: argparse.Namespace) -> int:
    from .forgecheck import BLAME, advice, run_checks

    report = run_checks(_env(args), games=not args.quick)
    print()
    if report.ok:
        print("全部通過：這份 Forge 跟 DeckAnvil 搭得起來" + (f"。報告：{report.path}" if report.path else ""))
        return 0
    print("有問題，該找誰修：", file=sys.stderr)
    for blame in dict.fromkeys(s.blame or "deckanvil" for s in report.failed):
        print(f"- {BLAME[blame]}：{advice(blame, report.channel)}", file=sys.stderr)
    if report.path:
        print(f"報告（報修時附上這份）：{report.path}", file=sys.stderr)
    return 1


def _legacy_gauntlet_notice() -> None:
    """以前對手牌組放在 gauntlet/，現在合併進 decks/。git pull 只會搬有進版控的檔案，自己放的不會，要提醒。"""
    old = Path("gauntlet")
    left = sorted(f.name for f in old.iterdir() if f.suffix.lower() in DECK_SUFFIXES) if old.is_dir() else []
    if left:
        print(f"注意：舊的 gauntlet/ 裡還有 {len(left)} 副牌組（{'、'.join(left[:5])}{'…' if len(left) > 5 else ''}），"
              "現在對打和網頁都只從 decks/ 挑牌組，要用的話請搬到 decks/")


def _default_opponents(mine: list[Path]) -> list[Path]:
    """沒給 --vs：對手是 decks/ 裡其他所有牌組（不含這次要測的）。"""
    folder = Path("decks")
    testing = {p.resolve() for p in mine}
    others = [p for p in (_deck_files([folder]) if folder.is_dir() else []) if p.resolve() not in testing]
    if not others:
        raise ValueError("decks/ 裡沒有其他牌組可以當對手，請用 --vs 指定對手牌組")
    return others


def cmd_rollout(args: argparse.Namespace) -> int:
    from .rollout import JobError, load_job, run_rollout

    try:
        job = load_job(args.job)
        env = _env(args)
        _ = env.jar
        # 每行都 flush：輸出接到管線時（例如訓練專案用 subprocess 讀進度），進度要即時出來
        state = run_rollout(job, env, db=CardDB(), javac=args.javac, log=lambda s: print(s, flush=True))
    except JobError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(f"\n中斷了。打完的局都留著，再執行一次同一個任務檔會接著跑：deckanvil rollout {args.job}")
        return 130
    rows = []
    for g in state["groups"]:
        w0, w1 = g["wins"]
        decided = w0 + w1
        lo, hi = wilson(w0, decided)
        rows.append([g["id"], f"{g['names'][0]}（{g['pilots'][0]}）", f"{g['names'][1]}（{g['pilots'][1]}）",
                     f"{g['done']}／{g['games']}", w0, w1, g["draws"],
                     pct(w0 / decided) if decided else "-", f"{pct(lo)}～{pct(hi)}" if decided else "-"])
    print()
    print(render(["組", "座位 0", "座位 1", "局數", "座位 0 勝", "座位 1 勝", "平", "座位 0 勝率", "95% 信賴區間"],
                 rows, align="lllrrrrrr"))
    for g in state["groups"]:
        if g.get("error"):
            print(f"{g['id']} 失敗：{g['error']}")
    out = job.out
    print(f"結果：{out}（rollout.json；每一組在 matches/ 底下，用 deckanvil viewer 的結果列表回放）")
    if state["status"] == "incomplete":
        print(f"還有 {state['games_total'] - state['games_done']} 局沒打完，再執行一次同一個任務檔會補打")
        return 1
    return 0


def cmd_branch(args: argparse.Namespace) -> int:
    from .branch import load_job, run_branch
    from .rollout import JobError

    try:
        job = load_job(args.job, seed=args.seed, deals=args.deals, parallel=args.parallel, out=args.out)
        env = _env(args)
        _ = env.jar
        state = run_branch(job, env, db=CardDB(), javac=args.javac, log=lambda s: print(s, flush=True))
    except JobError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(f"\n中斷了。打完的都留著，再執行一次同樣的指令會接著跑：deckanvil branch {args.job}")
        return 130
    bad = [q for q in state["questions"] if q["status"] != "ok"]
    for q in bad:
        print(f"不能用：{q['key']}（{q['reason']}）{q['detail']}")
    print(f"可以用的題目 {len(state['questions']) - len(bad)}／{len(state['questions'])}；"
          f"打完 {state['playouts_done']} 次：" + "、".join(f"{k} {n}" for k, n in state["playout_status"].items()))
    if state["timing"]:
        t = state["timing"][-1]
        print(f"平行 {t['parallel']} 個，平均每次 {t['seconds_per_playout']} 秒（{t['playouts']} 次，{t['wall_seconds']} 秒）")
    print(f"結果：{job.out}（branch.json、playouts.jsonl）")
    return 0


def cmd_combo_check(args: argparse.Namespace) -> int:
    from .combo import ScriptBackend, TrialError, check_combos, load_job
    from .rollout import JobError, make_backend

    try:
        job = load_job(args.job, out=args.out)
        if args.pilot == "script":
            if missing := [c.name for c in job.combos if c.steps is None]:
                raise JobError(f"用步驟試打（--pilot script）時每個組合技都要寫 steps：{'、'.join(missing)} 沒有")
            make = lambda combo: ScriptBackend(combo.steps)  # noqa: E731
        else:
            from .evaluate import load_pilot
            pilot = load_pilot(args.pilot)
            if pilot.profile is None:
                raise JobError("--pilot 要是 script、profile:<網頁設定的 id>，或駕駛設定 JSON 檔")
            make = lambda combo: make_backend(pilot.profile)  # noqa: E731
        env = _env(args)
        _ = env.jar
        state = check_combos(job, env, make, javac=args.javac, log=lambda s: print(s, flush=True))
    except JobError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 2
    except TrialError as e:
        print(f"錯誤：試打沒辦法進行：{e}", file=sys.stderr)
        return 1
    print(f"通過 {state['passed']}／{state['total']}。結果：{job.out}（combo.json；每次試打的紀錄在 trials/）")
    return 0 if state["passed"] == state["total"] else 1


def cmd_cheatsheet(args: argparse.Namespace) -> int:
    import re

    from .cheatsheet import SheetError, make_sheet, profile_ask
    from .combo import TrialError
    from .evaluate import load_pilot
    from .rollout import JobError, make_backend

    try:
        pilot = load_pilot(args.pilot)
        if pilot.profile is None:
            raise JobError("--pilot 要是 profile:<網頁設定的 id>，或駕駛設定 JSON 檔")
        ask = profile_ask(pilot.profile)
        if not args.deck.is_file():
            raise JobError(f"找不到牌表 {args.deck}")
        out = Path(args.out) if args.out else Path("results") / (
            f"cheatsheet-{args.deck.stem}-" + re.sub(r"[^\w.-]+", "-", pilot.name))
        env = _env(args)
        _ = env.jar
        state = make_sheet(args.deck, env, ask, lambda: make_backend(pilot.profile), out, max_links=args.max_links,
                           javac=args.javac, log=lambda s: print(s, flush=True))
    except JobError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 2
    except (SheetError, TrialError) as e:
        print(f"錯誤：小抄寫不出來：{e}", file=sys.stderr)
        return 1
    print()
    print(state["text"] or "（模型沒有整理出任何內容，小抄是空的）")
    ok = sum(x["verified"] for x in state["links"])
    print(f"\n串聯：Forge 確認 {ok} 條，還沒驗證 {len(state['links']) - ok} 條，拿掉 {len(state['rejected'])} 項，{state['seconds']} 秒。"
          f"結果：{out}（cheatsheet.json、cheatsheet.txt）")
    return 0


def _rate_ci(r: dict) -> tuple[str, str]:
    if r["win_rate"] is None:
        return "-", "-"
    lo, hi = r["ci95"]
    return pct(r["win_rate"]), f"{pct(lo)}～{pct(hi)}"


def _parallel(used: list[int] | None) -> str:
    return f"平行 {'、'.join(map(str, used))} 局" if used else "平行數沒有記錄"


def _share(x: float | None) -> str:
    return "-" if x is None else pct(x)


def _print_check(decks: list, out: Path) -> int:
    """印出 --check 的結果（preflight.DeckCheck 的清單），回傳結束代碼：有任何一副有問題就是 1。"""
    rows = []
    for c in decks:
        m = c.metrics
        rows.append([c.deck, c.opponent, m["points"], _share(m["legal_rate"]), _share(m["retry_rate"]),
                     _share(m["fallback_rate"]), c.forge_details, c.unplayed.total(), "有問題" if c.problems else "正常"])
    print()
    print(render(["受測牌組", "對手（Forge AI）", "決策", "合法率", "重問率", "退回 Forge AI", "Forge 決定細節", "選了沒打出來", "結果"],
                 rows, align="llrrrrrrl"))
    for c in decks:
        if c.unplayed:
            print(f"{c.deck} 選了卻沒打出來的牌：" + "、".join(f"{card} {k} 次" for card, k in c.unplayed.most_common()))
    print(f"每一局的回放和決策在 {out}，可以用 deckanvil viewer 的結果列表回放")
    bad = [c for c in decks if c.problems]
    for c in bad:
        print(f"警告：{c.deck}：{'；'.join(c.problems)}")
    if bad:
        print(f"{len(decks)} 副裡有 {len(bad)} 副有問題，先處理再開始正式評測：{'、'.join(c.deck for c in bad)}")
        return 1
    print(f"{len(decks)} 副都正常，可以開始正式評測（拿掉 --check）。每副只打了 1 局，沒抽到的牌檢查不到，正式評測中還是會逐副警告")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from .evaluate import deck_warnings, load_bench, load_pilot, out_dir, run_eval
    from .preflight import check_job, run_check
    from .rollout import JobError

    try:
        bench = load_bench(args.bench)
        pilot = load_pilot(args.pilot, name=args.name)
        check = check_job(bench, pilot, parallel=args.parallel, results=args.results_dir) if args.check else None
        env = _env(args)
        _ = env.jar
        print(f"評測組 {bench.name}，受測駕駛 {pilot.name}（{pilot.spec}）"
              + ("：開跑前檢查，每副受測牌組打 1 局" if check else ""), flush=True)
        run = {"db": CardDB(), "javac": args.javac, "log": lambda s: print(s, flush=True)}
        if check:
            return _print_check(run_check(check, env, **run), check.out)
        data = run_eval(bench, pilot, env, parallel=args.parallel, results=args.results_dir, **run)
    except JobError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        if args.check:
            print("\n檢查中斷了，還不知道是不是每副牌都正常。再執行一次會從頭檢查")
            return 130
        print(f"\n中斷了。打完的局都留著（也算進了 eval.json），再執行一次同樣的指令會接著跑："
              f"deckanvil eval {args.bench} --pilot {args.pilot}" + (f" --name {args.name}" if args.name else "")
              + (f' --results-dir "{args.results_dir}"' if args.results_dir else ""))
        return 130
    rows = []
    for p in data["pairings"]:
        rate, ci = _rate_ci(p)
        rows.append([p["deck_name"] or p["deck"], p["opponent_name"] or p["opponent"], p["games"], p["wins"],
                     p["losses"], p["draws"], rate, ci])
    total = data["result"]
    rate, ci = _rate_ci(total)
    rows.append(["合計", "", total["games"], total["wins"], total["losses"], total["draws"], rate, ci])
    print()
    print(render(["受測牌組", "對手（Forge AI）", "局數", "勝", "敗", "平", "勝率", "95% 信賴區間"], rows,
                 align="llrrrrrr"))
    if len(data["by_seat"]) > 1:
        print("受測方坐座位 0／1：" + "；".join(f"座位 {s} {r['wins']} 勝 {r['losses']} 敗，勝率 {_rate_ci(r)[0]}"
                                          for s, r in data["by_seat"].items()))
    d = data["decisions"]
    if d:
        sec, cost = d["seconds"], d["cost"]
        print(f"決策：{d['points']} 個決策點（每局 {d['per_game']}），合法率 {_share(d['legal_rate'])}，"
              f"重問率 {_share(d['retry_rate'])}，格式不對重問 {d.get('reasked', 0)} 題，退回 Forge AI {_share(d['fallback_rate'])}"
              f"（重問後還是不合法 {d['fallbacks']['illegal']}、模型或連線放棄 {d['fallbacks']['gave_up']}）")
        print(f"速度（{_parallel(data['parallel'])}，含等伺服器排隊的時間）："
              f"每個決策平均 {sec['mean']} 秒、中位數 {sec['median']} 秒、P90 {sec['p90']} 秒；"
              f"費用：共 ${cost['total']}，每局 ${cost['per_game']}")
    if len(data["pilot"]["server_models"]) > 1:
        print("注意：中途換過伺服器上的模型或它的設定，這份結果混了好幾種（見 eval.json 的 pilot.server_models）")
    for w in deck_warnings(data):
        print(f"警告：{w}")
    for e in data["errors"]:
        print(f"失敗：{e}")
    out = out_dir(bench, pilot, results=args.results_dir)
    print(f"結果：{out / 'eval.json'}（每一組的回放在 {out / 'matches'}"
          + ("）" if args.results_dir else "，可以用 deckanvil viewer 的結果列表回放）"))
    if data["status"] == "incomplete":
        print(f"還有 {data['games_total'] - data['games_done']} 局沒打完，再執行一次同樣的指令會補打")
        return 1
    return 0


def _signed(x: float | None, digits: int = 3) -> str:
    return "-" if x is None else f"{x:+.{digits}f}"


def _verdict(c: dict) -> str:
    p = c["sign_test"]["p"]
    if c["verdict"] == "a":
        return f"A 比較強（p = {p:.3f} < 0.05）"
    if c["verdict"] == "b":
        return f"B 比較強（p = {p:.3f} < 0.05）"
    return f"看不出差異（p = {p:.3f}，要小於 0.05 才算）"


def _who(side: dict) -> str:
    """駕駛名稱：label 已經含名稱時（例如「base：gemma-4-12b」）只印 label。"""
    name, label = side.get("name") or "", side.get("label") or ""
    return label if label.startswith(name) else f"{name}（{label}）"


_SETTING_NAMES = {"backend": "後端", "model": "模型", "effort": "思考強度（effort）", "stops": "停點",
                  "instructions": "額外指示", "cheatsheet": "賽前筆記", "hide_opponent": "隱藏對手資訊", "timeout": "逾時秒數", "prompt_version": "prompt 版本",
                  "base_url": "伺服器位址", "url": "策略伺服器位址", "ollama_host": "Ollama 位址", "num_ctx": "context 長度（num_ctx）",
                  "server_models": "伺服器的模型資訊", "server_model.model": "策略伺服器的模型", "server_model.root": "伺服器載入的模型（root）",
                  "server_model.max_model_len": "伺服器的 context 長度（max_model_len）",
                  "server_model.slots": "伺服器同時處理幾個請求（slots）"}


def _setting(field: str, v: object) -> str:
    import json

    from .pilot.settings import SAMPLING

    if field == "hide_opponent":
        return "有開" if v else "沒開"
    if field == "cheatsheet":  # 預設開：沒寫是有筆記就用
        return "沒開" if v is False else "有開"
    if v is None:
        return "沒設定（用伺服器的預設）" if field in SAMPLING else "沒有記錄"
    if v == "":
        return "（空白）"
    text = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= 120 else text[:120] + "…"


def _speed_note(a: dict, b: dict) -> str | None:
    """兩邊的平行數不同（或沒有記錄）時，每個決策的秒數不能直接比。"""
    if not (a["decisions"] and b["decisions"]):
        return None
    pa, pb = a["parallel"], b["parallel"]
    if pa and pa == pb and len(pa) == 1:
        return None
    why = "有一邊沒有記錄平行數" if not (pa and pb) else "平行數不同" if pa != pb else "中途改過平行數"
    return (f"注意：{why}（A {_parallel(pa)}、B {_parallel(pb)}），每個決策的秒數不能直接比："
            "秒數包含等伺服器排隊的時間，同時跑越多局越久")


def cmd_compare(args: argparse.Namespace) -> int:
    import json

    from .compare import CompareError, compare_all
    from .fileio import write_atomic

    if len(args.results) < 2:
        print("錯誤：至少要兩份評測結果：deckanvil compare <新的結果> <基準1> [基準2 …]", file=sys.stderr)
        return 2
    try:
        data = compare_all(args.results[0], args.results[1:], args.without_deck)
    except CompareError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 2
    for c in data["comparisons"]:
        a, b, s, st = c["a"], c["b"], c["score"], c["sign_test"]
        un = c["unpaired"]
        same = _who(a) == _who(b)  # 標籤一樣時分不出是哪一份，加上路徑
        print("  對上  ".join(f"{k}：{_who(x)}" + (f"（{x['path']}）" if same else "") for k, x in (("A", a), ("B", b))))
        if c["settings_diff"]:
            print("兩邊的駕駛設定不同：")
            for d in c["settings_diff"]:
                f = d["field"]
                print(f"  {_SETTING_NAMES.get(f, f)}：A {_setting(f, d['a'])}；B {_setting(f, d['b'])}")
        print(f"評測組 {c['bench']['name']}（種子 {c['bench']['seed']}），配對 {c['paired']} 局"
              + (f"（沒配到：只有 A 有 {un['a_only']} 局、只有 B 有 {un['b_only']} 局、牌表改過 {un['decks_changed']} 局）"
                 if any(un.values()) else ""))
        if c["excluded"]:
            print(f"排除受測牌組：{'、'.join(d['name'] or d['path'] for d in c['excluded']['decks'])}（{c['excluded']['games']} 局）")
        for side in ("a", "b"):
            if c[side]["status"] != "done":
                print(f"注意：{side.upper()} 還沒打完（{c[side]['status']}），只比已經打完的局")
        rows = []
        for side, label in (("a", "A"), ("b", "B")):
            r = c["result"][side]
            rate, ci = _rate_ci(r)
            rows.append([f"{label} {c[side]['name']}", r["wins"], r["losses"], r["draws"], rate, ci,
                         f"{s[side]:.3f}"])
        print(render(["", "勝", "敗", "平", "勝率", "95% 信賴區間", "平均得分"], rows, align="lrrrrrr"))
        ci = s["ci95"]
        print(f"得分差（A − B，贏 1、平 0.5、輸 0）：{_signed(s['diff'])}"
              + (f"（95% 信賴區間 {_signed(ci[0])}～{_signed(ci[1])}）" if ci else ""))
        print(f"結果不同的局：A 比較好 {st['a_better']} 局、B 比較好 {st['b_better']} 局、一樣 {st['same']} 局 → "
              + _verdict(c))
        if len(c["pairings"]) > 1:
            rows = [[p["deck_name"] or p["deck"], p["opponent_name"] or p["opponent"], p["paired"],
                     f"{p['score']['a']:.3f}", f"{p['score']['b']:.3f}", _signed(p["score"]["diff"]),
                     p["sign_test"]["a_better"], p["sign_test"]["b_better"], f"{p['sign_test']['p']:.3f}"]
                    for p in c["pairings"]]
            print(render(["受測牌組", "對手", "局數", "A 得分", "B 得分", "差", "A 好", "B 好", "p"], rows,
                         align="llrrrrrrr"))
        if len(c["by_seat"]) > 1:
            print("座位：" + "；".join(f"座位 {k} 得分差 {_signed(v['score']['diff'])}（p = {v['sign_test']['p']:.3f}）"
                                     for k, v in c["by_seat"].items()))
        for side, label in (("a", "A"), ("b", "B")):
            d = c[side]["decisions"]
            if d:
                print(f"{label} 的決策：合法率 {_share(d['legal_rate'])}、重問率 {_share(d['retry_rate'])}、"
                      f"退回 Forge AI {_share(d['fallback_rate'])}、每個決策 {d['seconds_mean']} 秒、費用 ${d['cost_total']}")
        if c["excluded"] and (a["decisions"] or b["decisions"]):
            print("（合法率、秒數和費用是整份評測的，包含排除的牌組）")
        if note := _speed_note(a, b):
            print(note)
        print()
    if args.json:
        write_atomic(args.json, json.dumps(data, ensure_ascii=False, indent=2))
        print(f"比較結果另存在 {args.json}")
    return 0


def cmd_forge_sim(args: argparse.Namespace) -> int:
    env = _env(args)
    _ = env.jar
    env.ensure_profile()
    mine = _deck_files(args.decks)
    if args.vs:
        opponents = _deck_files(args.vs)
    else:
        _legacy_gauntlet_notice()
        opponents = _default_opponents(mine)
        print(f"沒有指定 --vs，對手是 decks/ 裡其他 {len(opponents)} 副牌組：" + "、".join(p.stem for p in opponents))
    out_dir = Path("results") / f"forge-{dt.datetime.now():%Y%m%d-%H%M%S}"
    start = time.perf_counter()
    results = run_gauntlet(env, mine, opponents, games=args.games, chunk=args.chunk,
                           parallel=args.parallel, fmt=args.format, quiet=args.quiet,
                           timeout=args.timeout, out_dir=out_dir, db=CardDB(),
                           skip_bad_opponents=not args.vs)  # 自動挑的對手有一副壞掉不該讓整批停下
    from .environment import environment

    write_summary(results, out_dir, environment=environment(env))

    rows = []
    for mu in results:
        t = mu.tally
        lo, hi = wilson(t.wins, t.decided)
        rows.append([mu.deck, mu.opponent, t.decided + t.draws, t.wins, t.losses, t.draws,
                     pct(mu.winrate), f"{pct(lo)}～{pct(hi)}"])
    print(f"\n完成，耗時 {(time.perf_counter() - start) / 60:.1f} 分鐘")
    print(render(["牌組", "對手", "局數", "勝", "敗", "平", "勝率", "95% 信賴區間"], rows, align="llrrrrrr"))
    by_deck: dict[str, list[float]] = {}
    for mu in results:
        if mu.tally.decided:
            by_deck.setdefault(mu.deck, []).append(mu.winrate)
    for deck, rates in by_deck.items():
        if len(rates) > 1:
            print(f"{deck}：對 {len(rates)} 副對手的平均勝率 {pct(sum(rates) / len(rates))}")
    missing = sum(mu.tally.missing for mu in results)
    if missing:
        print(f"注意：有 {missing} 局沒有拿到結果（逾時或 Forge 出錯），請看 logs/")
    print(f"結果：{out_dir}（summary.csv、summary.json、logs/）")
    if not args.quiet:  # 打完自動跑基本數據分析（--quiet 沒有逐局紀錄，不能分析）
        from .analyze import cached_analysis

        try:
            cached_analysis(out_dir, user_dir=env.user_dir, forge_dir=env.forge_dir,
                            cards_cache=Path("data") / "cache" / "cards.json")
            print(f"分析：{out_dir / 'analysis' / 'report.md'}（網頁「結果」頁點進這批、切到「分析」也看得到）")
        except Exception as e:  # noqa: BLE001 — 對打已經跑完、結果也存了，分析失敗只提示，不噴 traceback
            print(f"沒有產生分析：{e if isinstance(e, (FileNotFoundError, ValueError)) else f'{type(e).__name__}: {e}'}")
            print(f"可以之後再用 deckanvil analyze {out_dir} 重跑")
    return 0

# ---------------------------------------------------------------- analyze


def cmd_analyze(args: argparse.Namespace) -> int:
    from .analyze import analyze_results, find_game, write_outputs

    results = args.results
    if results is None:
        runs = sorted(Path("results").glob("forge-*"))
        if not runs:
            raise FileNotFoundError("results/ 裡沒有 forge-* 結果，請指定資料夾")
        results = runs[-1]
    if args.show_game:
        print(find_game(results, args.show_game, args.user_dir), end="")
        return 0
    reports, files = analyze_results(results, user_dir=args.user_dir, forge_dir=args.forge_dir,
                                     cards_cache=args.cards_cache, top=args.top)
    out_dir = args.output or results / "analysis"
    report = write_outputs(results, out_dir, reports, files, args.min_games)
    rows = []
    for rep in reports:
        for m in rep.matchups:
            lo, hi = m["ci"]
            rows.append([rep.name, m["opponent"], m["games"], m["wins"], m["decided"] - m["wins"],
                         pct(m["winrate"] or 0), f"{pct(lo)}～{pct(hi)}"])
    print(render(["牌組", "對手", "局數", "勝", "敗", "勝率", "95% 信賴區間"], rows, align="llrrrrr"))
    for rep in reports:
        if rep.stats["never_used"]:
            print(f"{rep.name}：整批對局從沒施放／打出過：" + "、".join(rep.stats["never_used"]))
        if rep.ai_weak:
            print(f"{rep.name}：Forge AI 不會用的牌（Forge 標記的，或效果沒有 AI 邏輯）：" + "、".join(rep.ai_weak))
    print(f"報告：{report}")
    print(f"資料：{out_dir / 'analysis.json'}、{out_dir / 'games.jsonl'}、{out_dir / 'key-games'}/")
    return 0


# ---------------------------------------------------------------- viewer / forge-record


def cmd_viewer(args: argparse.Namespace) -> int:
    from .viewer.server import serve

    _legacy_gauntlet_notice()
    serve(Path("."), _env(args), host=args.host, port=args.port, open_browser=not args.no_browser,
          window=args.app)
    return 0


def cmd_forge_record(args: argparse.Namespace) -> int:
    from .viewer.recorder import record_games

    run = record_games(_env(args), args.deck, args.vs, games=args.games, db=CardDB(), seed=args.seed,
                       timeout=args.timeout,
                       on_game=lambda g: print(f"第 {g.index + 1} 局："
                                               + ("平手" if g.winner is None else ("我方勝" if g.winner == 0 else "對手勝"))
                                               + f"，{g.turns} 回合，{g.steps} 步", flush=True))
    print(f"回放：{run.out_dir}（用 deckanvil viewer 觀看）")
    print(f"亂數種子：{run.seed}（加上 --seed {run.seed} 可以重跑出一模一樣的結果）")
    return 0


def cmd_pilot(args: argparse.Namespace) -> int:
    from .pilot.backends import make_backend
    from .pilot.runner import run_pilot
    from .pilot.settings import stop_points

    env = _env(args)
    _ = env.jar
    env.ensure_profile()
    # 在建駕駛之前檢查：本機模型光載入就要等一陣子
    if args.out and args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
        raise ValueError(f"{args.out} 已經有別的東西，兩次的對局會混在一起，請換一個 --out")
    try:
        backend = make_backend(args.pilot, args.model, args.effort, keep_prompts=args.keep_prompts,
                               ollama_host=args.ollama_host, base_url=args.base_url)
    except RuntimeError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 1
    backend.tactics = args.tactics and args.pilot != "forge"
    backend.cheatsheet = None if args.cheatsheet else False
    backend.stops = stop_points(args.stops)
    run_pilot(env, args.deck, args.opponent, backend, games=args.games, seed=args.seed,
              seat=args.seat, timeout=args.timeout, out_dir=args.out, javac=args.javac)
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    from .export import export_markdown

    results = args.run.parent if args.run.parent != Path("") else Path("results")
    db = CardDB()
    name, text = export_markdown(results, args.run.name, games=args.game or None, max_games=args.max_games,
                                 type_of=lambda n: db.get(n).get("type_line") if n in db else None)
    out = args.output or (args.run.parent / args.run.name / name if args.run.parent != Path("") else results / args.run.name / name)
    out.write_text(text, encoding="utf-8")
    print(f"分析檔：{out}（{len(text):,} 字），可以上傳或貼到任何 AI 請它分析")
    return 0


# ---------------------------------------------------------------- main


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="deckanvil", description="MTG 牌組驗證：抽牌模擬 + Forge AI 批次對打")
    parser.add_argument("--home", type=Path, metavar="資料夾",
                        help="牌組、結果、Forge 放在哪個資料夾（要寫在指令名稱前面）。預設：在 DeckAnvil 專案資料夾裡執行就用那裡，"
                             f"其他地方用 ~/DeckAnvil；也可以設環境變數 {home.ENV_VAR}")
    sub = parser.add_subparsers(dest="cmd", required=True, metavar="指令", title="指令",
                                description="一般使用：viewer、goldfish、convert、forge-update、forge-check、forge-sim、analyze、export；"
                                            "其他是進階指令，標著（進階）")

    g = sub.add_parser("goldfish", help="抽牌模擬：調度、上地、顏色、法術力曲線")
    g.add_argument("deck", type=Path)
    g.add_argument("-n", "--games", type=int, default=20000, help="模擬局數（預設 20000）")
    g.add_argument("--turns", type=int, default=7, help="模擬到第幾回合（預設 7）")
    g.add_argument("--on", choices=["play", "draw", "both"], default="both", help="先手／後手／兩者")
    g.add_argument("--keep", default="2-5", help="7 張起手要留的地數範圍（預設 2-5）")
    g.add_argument("--need", action="append", default=[], metavar="條件",
                   help="到第幾回合湊齊特定牌，+ 分隔每一組、| 表示任一張，例如 "
                        "\"Thassa's Oracle+Demonic Consultation|Tainted Pact\"；可重複指定")
    g.add_argument("--seed", type=int, help="亂數種子（要重現結果時用）")
    g.set_defaults(func=cmd_goldfish)

    c = sub.add_parser("convert", help="把 Arena／MTGO／純文字牌表轉成 Forge .dck")
    c.add_argument("deck", type=Path)
    c.add_argument("-o", "--output", type=Path)
    c.set_defaults(func=cmd_convert)

    def forge_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--forge-dir", type=Path, default=Path("forge"), help="Forge 安裝資料夾（預設 forge/）")
        p.add_argument("--user-dir", type=Path, default=Path("forge-user"), help="Forge 使用者資料（預設 forge-user/）")
        p.add_argument("--java", default="java", help="java 執行檔")
        p.add_argument("--no-lazy-cards", action="store_true",
                       help="每次開 Forge 都完整載入全部卡片腳本（多約 9 秒）；預設只載入牌組用到的牌")

    s = sub.add_parser("forge-setup", help="（進階）設定 Forge，把使用者資料放在專案內")
    forge_args(s)
    s.set_defaults(func=cmd_forge_setup)

    u = sub.add_parser("forge-update", help="安裝或升級 Forge：預設最新正式版，--dev（開發人員模式）改裝每日快照")
    u.add_argument("--dev", "--snapshot", dest="dev", action="store_true",
                   help="開發人員模式：改裝每日快照。新系列的牌最早出現在這裡，但比較不穩定")
    u.add_argument("--check", action="store_true", help="只查有沒有新版，不下載")
    u.add_argument("--force", action="store_true", help="已經是最新版也重新安裝；從每日快照換回正式版也要加這個")
    u.add_argument("--full", action=argparse.BooleanOptionalAction, default=None,
                   help="保留完整的 Forge；預設不解壓縮用不到的檔案（冒險模式、開發工具、卡名翻譯和說明文件）。"
                        "選過之後的更新都照這次的選擇，--no-full 改回精簡版")
    u.add_argument("--rollback", action="store_true", help="換回上一版（<Forge 資料夾>.previous），再執行一次就換回來")
    u.add_argument("--no-test", action="store_true",
                   help="換上去之前不試打（還是會檢查卡牌索引、編譯錄製器和 LLM 駕駛）")
    u.add_argument("--keep-download", action="store_true", help="裝好後保留下載的壓縮檔（data/cache/forge-download/）")
    forge_args(u)
    u.set_defaults(func=cmd_forge_update)

    k = sub.add_parser("forge-check", help="檢查目前的 Forge 跟 DeckAnvil 搭不搭得起來，寫一份報修用的報告")
    k.add_argument("--quick", action="store_true", help="不試打，只檢查安裝、卡牌索引和編譯（幾秒就好）")
    forge_args(k)
    k.set_defaults(func=cmd_forge_check)

    f = sub.add_parser("forge-sim", help="用 Forge AI 批次對打，統計勝率")
    f.add_argument("decks", nargs="+", type=Path, help="要測的牌組（檔案或資料夾）")
    f.add_argument("--vs", nargs="+", type=Path, help="對手牌組（檔案或資料夾；預設是 decks/ 裡其他所有牌組）")
    f.add_argument("-n", "--games", type=int, default=100, help="每組對局的局數（預設 100）")
    f.add_argument("--chunk", type=int, default=25, help="每個 Forge 行程跑幾局（預設 25）")
    f.add_argument("--parallel", type=int, default=3, help="同時跑幾個 Forge（預設 3，每個約吃 1～3 GB 記憶體）")
    f.add_argument("--format", default="Constructed", help="Forge 賽制：Constructed、Commander…")
    f.add_argument("--xmx", default="3g", help="每個 Forge 的 Java 記憶體上限（預設 3g）")
    f.add_argument("--timeout", type=int, default=3600, help="每批的逾時秒數（預設 3600）")
    f.add_argument("--quiet", action="store_true", help="不保留完整對局紀錄（只留結果）")
    forge_args(f)
    f.set_defaults(func=cmd_forge_sim)

    ex = sub.add_parser("export", help="把一批對局匯出成給 AI 分析的 Markdown（含牌表、逐回合紀錄、LLM 決策理由）")
    ex.add_argument("run", type=Path, help="結果資料夾，例如 results/replay-20261211-000126-xxxx 或 results/forge-…")
    ex.add_argument("--game", action="append", help="只匯出指定的局（例如 game-000，可重複）")
    ex.add_argument("--max-games", type=int, default=10, help="沒指定時最多附幾局細節，優先附輸掉的局（預設 10）")
    ex.add_argument("-o", "--output", type=Path, help="輸出檔（預設放在結果資料夾裡）")
    ex.set_defaults(func=cmd_export)

    pl = sub.add_parser("pilot", help="（進階）讓 LLM 駕駛一方，對 Forge AI 打，錄下完整回放和訓練檔（見 docs/agent-pilot.md）")
    pl.add_argument("deck", type=Path, help="LLM 駕駛的牌組")
    pl.add_argument("opponent", type=Path, help="Forge AI 駕駛的對手牌組")
    pl.add_argument("--pilot", choices=["claude", "chatgpt", "gemini", "ollama", "openai", "forge"], default="claude",
                    help="決策後端：claude（Claude API）、chatgpt、gemini（官方 API，要先在網頁的設定頁貼 API key）、ollama（本機模型）、openai（OpenAI 相容伺服器，例如 LM Studio、"
                         "llama-server）或 forge（全部交給 Forge AI，測流程用）")
    pl.add_argument("--model", help="模型名稱（claude 預設 claude-sonnet-5-5，chatgpt 預設 gpt-6.2-sol，gemini 預設 gemini-helium，ollama 預設 gemma4:26b，openai 一定要指定）")
    pl.add_argument("--ollama-host", default="http://127.0.0.1:11434", help="Ollama 位址（預設本機 11434）")
    pl.add_argument("--base-url", default="http://127.0.0.1:1234/v1",
                    help="OpenAI 相容伺服器的位址，要包含 /v1（預設 LM Studio 的 http://127.0.0.1:1234/v1；"
                         "llama-server 是 http://127.0.0.1:8080/v1）")
    pl.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], default="medium",
                    help="思考深度（預設 medium）")
    pl.add_argument("--stops", choices=["minimal", "standard", "full"], default="minimal",
                    help="停點：什麼時候拿到優先權要問 LLM。minimal 精簡（預設）、standard 加強（多問戰鬥前後）、"
                         "full 完整（每次都問）；說明見 docs/agent-pilot.md 第 4 節")
    pl.add_argument("-n", "--games", type=int, default=1, help="局數（預設 1）")
    pl.add_argument("--seed", type=int, help="亂數種子")
    pl.add_argument("--out", type=Path, help="結果資料夾，要是空的或還不存在（預設 results/pilot-<日期時間>）；"
                                             "直接放在 results/ 底下，網頁的結果列表才看得到")
    pl.add_argument("--seat", type=int, choices=[0, 1], default=0, help="LLM 駕駛的座位（預設 0）")
    pl.add_argument("--timeout", type=int, default=7200, help="每局上限秒數（預設 7200）")
    pl.add_argument("--xmx", default="3g", help="Java 記憶體上限（預設 3g）")
    pl.add_argument("--javac", help="javac 執行檔（需要 JDK 17 以上；預設先找 java 旁邊的，再找 PATH）")
    pl.add_argument("--tactics", action="store_true", help="沙盤推演：允許 LLM 用 MCP 比較出牌路線，每個優先權決策最多推演兩輪")
    pl.add_argument("--no-cheatsheet", dest="cheatsheet", action="store_false",
                    help="不給 LLM 賽前筆記（預設：results/ 裡有這副牌的筆記就用，用 deckanvil cheatsheet 產生）")
    pl.add_argument("--keep-prompts", action="store_true",
                    help="把每次送給模型的完整 prompt 寫進 decisions.jsonl 和訓練檔（訓練檔另外存系統提示；"
                         "請求原文和筆記不管有沒有加都會存）")
    forge_args(pl)
    pl.set_defaults(func=cmd_pilot)
    ro = sub.add_parser("rollout", help="（進階）照任務檔跑一批對局（好幾組配對、雙方各坐一次、平行好幾個 Forge），"
                                        "中斷後再跑同一個任務檔會接著跑；給訓練專案用")
    ro.add_argument("job", type=Path, help="任務檔（deckanvil-job/1 的 JSON，格式見 docs/rollout.md）")
    ro.add_argument("--xmx", default="3g", help="每個 Java 的記憶體上限（預設 3g）")
    ro.add_argument("--javac", help="javac 執行檔（需要 JDK 17 以上；預設先找 java 旁邊的，再找 PATH）")
    forge_args(ro)
    ro.set_defaults(func=cmd_rollout)
    br = sub.add_parser("branch", help="（進階）從錄好的對局中途分支：每種打法重新發牌各打完很多次，回報每一次的勝負；給訓練專案用")
    br.add_argument("job", type=Path, help="任務檔（deckanvil-branch-job/1 的 JSON，格式見 docs/branch.md）")
    br.add_argument("-n", "--deals", type=int, help="每個候選重新發牌幾次（蓋過任務檔的 deals）")
    br.add_argument("--seed", type=int, help="亂數種子（蓋過任務檔的 seed）；換種子就是全新的發牌")
    br.add_argument("-p", "--parallel", type=int, help="最多同時開幾個 Forge（蓋過任務檔的 parallel）")
    br.add_argument("--out", help="結果資料夾（預設 results/branch-<任務檔名>-s<種子>）")
    br.add_argument("--xmx", default="3g", help="每個 Java 的記憶體上限（預設 3g）")
    br.add_argument("--javac", help="javac 執行檔（需要 JDK 17 以上；預設先找 java 旁邊的，再找 PATH）")
    forge_args(br)
    br.set_defaults(func=cmd_branch)
    cc = sub.add_parser("combo-check", help="（進階）組合技試打：擺指定的盤面，讓駕駛在 Forge 裡把組合技打出來，"
                                            "由 Forge 的盤面檢查宣稱的結果有沒有發生")
    cc.add_argument("job", type=Path, help="任務檔（deckanvil-combo-job/1 的 JSON，格式見 docs/combo-check.md）")
    cc.add_argument("--pilot", default="script",
                    help="誰來打：script（照任務檔每個組合技的 steps，預設）、profile:<網頁設定的 id>，或駕駛設定 JSON 檔")
    cc.add_argument("--out", help="結果資料夾（預設 results/combo-<任務檔名>）")
    cc.add_argument("--xmx", default="3g", help="Java 的記憶體上限（預設 3g）")
    cc.add_argument("--javac", help="javac 執行檔（需要 JDK 17 以上；預設先找 java 旁邊的，再找 PATH）")
    forge_args(cc)
    cc.set_defaults(func=cmd_combo_check)
    cs = sub.add_parser("cheatsheet", help="（進階）開局前的小抄：駕駛模型讀牌表整理牌和牌怎麼互相帶動，"
                                           "每一條串聯由 Forge 驗證")
    cs.add_argument("deck", type=Path, help="牌表")
    cs.add_argument("--pilot", required=True, help="寫小抄的駕駛：profile:<網頁設定的 id>，或駕駛設定 JSON 檔")
    cs.add_argument("--max-links", type=int, default=12, help="最多寫幾條串聯（預設 12）")
    cs.add_argument("--out", help="結果資料夾（預設 results/cheatsheet-<牌表檔名>-<駕駛名稱>）")
    cs.add_argument("--xmx", default="3g", help="Java 的記憶體上限（預設 3g）")
    cs.add_argument("--javac", help="javac 執行檔（需要 JDK 17 以上；預設先找 java 旁邊的，再找 PATH）")
    forge_args(cs)
    cs.set_defaults(func=cmd_cheatsheet)
    ev = sub.add_parser("eval", help="（進階）用固定的評測組評測一個駕駛：勝率、合法率、重問率、退回 Forge AI 的比例、"
                                     "秒數和費用；換不同駕駛跑，輸出格式一樣，可以直接比較")
    ev.add_argument("bench", type=Path, help="評測組（deckanvil-bench/1 的 JSON，格式見 docs/eval.md）")
    ev.add_argument("--pilot", required=True,
                    help="受測駕駛：forge（Forge AI）、profile:<網頁設定的 id>，或駕駛設定 JSON 檔")
    ev.add_argument("--name", help="這次評測的名字，決定結果資料夾 results/eval-<評測組>-<名字>"
                                   "（預設是模型名稱；同一個模型換設定比較時要取不同的名字）")
    ev.add_argument("--results-dir", type=Path, metavar="資料夾",
                    help="結果放在哪個資料夾底下（預設是執行資料夾的 results/）；例如訓練專案的 D:/code/mtg-llm/results")
    ev.add_argument("--check", action="store_true",
                    help="開跑前檢查：每副受測牌組只打 1 局，逐副列出退回 Forge AI 的比例和選了卻沒打出來的牌，有問題時結束代碼是 1；"
                         "結果另外放在 results/check-…，不影響正式評測")
    ev.add_argument("-p", "--parallel", type=int, default=1, help="最多同時開幾個 Forge（預設 1）")
    ev.add_argument("--xmx", default="3g", help="每個 Java 的記憶體上限（預設 3g）")
    ev.add_argument("--javac", help="javac 執行檔（需要 JDK 17 以上；預設先找 java 旁邊的，再找 PATH）")
    forge_args(ev)
    ev.set_defaults(func=cmd_eval)
    cp = sub.add_parser("compare", help="（進階）拿兩次評測逐局配對比較（同一份評測組）：得分差和信賴區間、配對檢定；"
                                        "可以一次跟好幾個基準比")
    cp.add_argument("results", type=Path, nargs="+",
                    help="評測結果資料夾（results/eval-…）或 eval.json：第一個是要比的（例如新模型），後面每一個都跟它比")
    cp.add_argument("--without-deck", action="append", default=[], metavar="牌組",
                    help="不比這副受測牌組，給牌組名稱或檔名，可以寫很多次（它當對手的局還是會比）")
    cp.add_argument("--json", type=Path, help="比較結果另存成 JSON（deckanvil-compare/1，格式見 docs/eval.md）")
    cp.set_defaults(func=cmd_compare)
    r = sub.add_parser("forge-record", help="（進階）用 Forge AI 對打少量局數，錄製可逐步回放的完整盤面")
    r.add_argument("deck", type=Path, help="我方牌組")
    r.add_argument("--vs", type=Path, required=True, help="對手牌組")
    r.add_argument("-n", "--games", type=int, default=3, help="局數（預設 3）")
    r.add_argument("--seed", type=int, help="亂數種子")
    r.add_argument("--timeout", type=int, default=120, help="每局逾時秒數（預設 120）")
    r.add_argument("--xmx", default="3g", help="Java 記憶體上限（預設 3g）")
    forge_args(r)
    r.set_defaults(func=cmd_forge_record)

    v = sub.add_parser("viewer", help="開啟本機網頁：牌組輸入、對打、逐步回放")
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--no-browser", action="store_true", help="不要自動開瀏覽器")
    v.add_argument("--app", action="store_true",
                   help="像一般程式一樣用：開獨立視窗（要有 Chrome 或 Edge），視窗關掉後自動結束。雙擊 DeckAnvil.exe 就是這樣")
    v.add_argument("--xmx", default="3g", help="對打時 Java 記憶體上限（預設 3g）")
    forge_args(v)
    v.set_defaults(func=cmd_viewer)
    a = sub.add_parser("analyze", help="分析 Forge 對局 log：每張牌、法術力、輸局模式")
    a.add_argument("results", nargs="?", type=Path, help="forge-sim 的結果資料夾（預設 results/ 裡最新的一個）")
    a.add_argument("-o", "--output", type=Path, help="輸出資料夾（預設 <結果資料夾>/analysis）")
    a.add_argument("--top", type=int, default=10, help="排行榜列幾名（預設 10）")
    a.add_argument("--min-games", type=int, default=5, help="使用局數少於這個數字的牌不列勝率（預設 5）")
    a.add_argument("--show-game", metavar="LOG#局號", help="只印出單局的精簡紀錄，例如 xxx__000.log#3")
    a.add_argument("--cards-cache", type=Path, default=Path("data/cache/cards.json"),
                   help="Scryfall 快取，用來把雙面牌背面等名稱對回牌表（預設 data/cache/cards.json）")
    forge_args(a)
    a.set_defaults(func=cmd_analyze)
    return parser


# 訓練、研究用的指令：任務檔和結果常放在別的專案（例如訓練專案），沒有指定 --home 時照舊用目前資料夾
CWD_COMMANDS = {"rollout", "branch", "eval", "compare", "combo-check", "cheatsheet"}
PATH_DEFAULTS = {"forge_dir": Path("forge"), "user_dir": Path("forge-user"), "cards_cache": Path("data/cache/cards.json")}


def _enter_home(args: argparse.Namespace) -> None:
    """換到放資料的資料夾（見 home.py）。在專案資料夾裡執行，或自己指定了 Forge 的位置時，什麼都不做。"""
    cwd = Path.cwd()
    if args.home is None and (args.cmd in CWD_COMMANDS or any(
            getattr(args, k, PATH_DEFAULTS[k]) != PATH_DEFAULTS[k] for k in ("forge_dir", "user_dir"))):
        return
    target = home.find_home(args.home, cwd)
    if target == cwd:
        return
    home.anchor_paths(args, cwd, PATH_DEFAULTS)
    home.prepare(target)
    os.chdir(target)
    print(f"資料夾：{target}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except AttributeError:
            pass
    args = build_parser().parse_args(argv)
    try:
        _enter_home(args)
        if getattr(args, "forge_dir", None) == PATH_DEFAULTS["forge_dir"]:  # 沒有指定 --forge-dir：用在網頁上選的位置
            args.forge_dir = home.saved_forge_dir(Path.cwd()) or args.forge_dir
        return args.func(args) or 0
    except (CardNotFound, FileNotFoundError, ValueError) as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 1
