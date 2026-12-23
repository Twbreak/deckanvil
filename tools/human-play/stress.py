"""自己打（對打頁的「我自己」）的實測：機器人在無頭瀏覽器裡用真的網頁跟真的 Forge 打，檢查會不會卡住、
網頁有沒有錯誤或整頁捲動、有沒有送出玩家看不到的牌、被擋住的攻擊者有沒有打到玩家、打完的回放打不打得開。改了 src/deckanvil/java/human-play 或升級 Forge 之後跑。

uv run python tools/human-play/stress.py [--port 8800] [--level Hardest] [--style Reckless] [我的牌組.txt:對手.txt[:種子] …]

牌組是 decks/ 裡的檔名（或完整路徑），不給就用內建的幾組。用臨時的專案資料夾，不會動到 results/；牌組會照一般對打裝進 forge-user/
（--forge-dir、--user-dir 可以換）。--level、--style：對手的難度（Fast、Normal、Hard、Hardest）和風格
（forge/res/ai 的檔名），不給就是快速、預設。
"""

import argparse
import collections
import gzip
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import Browser, sync_playwright

from deckanvil.deck import parse_deck

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PUBLIC = ("battlefield", "graveyard", "exile", "command")
SIZES = [(1280, 800), (900, 640), (1440, 900), (600, 800)]
DEFAULT = ["example-azorius-control.txt:example-mono-red.txt:1", "example-mono-red.txt:example-azorius-control.txt:2"]
GAME_LIMIT = 420  # 秒


def leaks(replay_file: Path, views: list[dict], mine: Path, opp: Path) -> list[str]:
    """對手整局都沒公開過的牌，名稱和 id 都不該出現在送給網頁的任何東西裡。"""
    replay = json.loads(gzip.open(replay_file).read())
    hidden, shown, names = {}, set(), set()
    for st in replay["steps"]:
        for p in st["state"]["players"]:
            for z, cards in p["zones"].items():
                for c in cards or []:
                    if z in PUBLIC or p["seat"] == 0:
                        shown.add(c["id"])
                        names.add(c["name"])
                    else:
                        hidden[c["id"]] = c["name"]
        names.update(s["name"] for s in st["state"]["stack"])
    for v in views:  # 效果讓玩家看對手的牌（看手牌、展示）：看過的不算洩漏
        a = v["ask"]
        if a and a["kind"] == "choose" and re.search(r"Looking at|[Rr]eveal", a["title"]):
            shown.update(o["card"] for o in a["options"] if "card" in o)
            names.update(re.sub(r" \(\d+\)$", "", o["text"]) for o in a["options"])
    own = {e.name for e in parse_deck(mine).main}
    secret = {e.name for e in parse_deck(opp).main} - own - {n for n in names if n}
    wire = json.dumps(views, ensure_ascii=False)
    # 堆疊項目自己的 id 跟牌的 id 是兩套編號，會剛好同號，不比（那張牌是 source，有比）
    def board(st: dict | None) -> dict:
        return {**st, "stack": [{k: x for k, x in s.items() if k != "id"} for s in st["stack"]]} if st else {}

    boards = json.dumps([[v["input"], [board(f["state"]) for f in v["frames"]]] for v in views])
    sent = {int(x) for x in re.findall(r'"(?:id|card|source|attacker|attached_to)": (\d+)', boards)}
    return ([f"名稱 {n}" for n in secret if f'"{n}"' in wire or f"{n} (" in wire]
            + [f"id {i} {hidden[i]}" for i in set(hidden) - shown if i in sent])


def blocked_hits(replay_file: Path, texts: dict) -> list[str]:
    """被擋住、牌上又沒寫踐踏的攻擊者，不該對玩家造成戰鬥傷害（臨時得到踐踏的會誤報，要自己看）。"""
    out = []
    for s in json.loads(gzip.open(replay_file).read())["steps"]:
        if s["kind"] != "DAMAGE":
            continue
        st = s["state"]
        blocked = {a["attacker"] for a in st.get("combat") or [] if a["blockers"]}
        names = {c["id"]: c["name"] for p in st["players"] for c in p["zones"]["battlefield"]}
        players = [p["name"] for p in st["players"]] if "name" in st["players"][0] else []
        for line in s["text"].split("\n"):
            m = re.match(r".+ \((\d+)\) deals \d+ combat damage to (.+?)\.?$", line)
            if m and int(m[1]) in blocked and not re.search(r"\(\d+\)$", m[2]) and (not players or m[2] in players):
                text = (texts.get(names.get(int(m[1]), "")) or {}).get("text") or ""
                if "trample" not in text.lower():
                    out.append(line)
    return out


def play(browser: Browser, url: str, project: Path, spec: str, size: tuple[int, int], seen: dict, level: str, style: str) -> bool:
    mine, opp, *seed = spec.split(":")
    for f in (Path(mine), Path(opp)):  # 也可以給別處的牌組檔
        if f.is_absolute():
            shutil.copy(f, project / "decks" / f.name)
    mine, opp = Path(mine).name, Path(opp).name
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.set_default_timeout(60_000)
    errors, views = [], []

    def on_response(r) -> None:
        if r.status >= 400:
            errors.append(f"HTTP {r.status} {r.url}")

    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", on_response)
    page.on("dialog", lambda d: d.accept())
    page.goto(url)
    page.evaluate("([m, o]) => { localStorage.setItem('deckanvil.mine', 'decks/' + m); localStorage.setItem('deckanvil.opp', 'decks/' + o); }",
                  [mine, opp])
    # 網頁收到的每一份畫面都留一份，打完查洩漏
    page.add_init_script("""window.__views = [];
      const get = window.fetch;
      window.fetch = async (...a) => { const r = await get(...a); if (String(a[0]).includes('/play?')) r.clone().text().then((t) => r.ok && __views.push(t)); return r; };""")
    page.reload()
    page.click('[data-tab="battle"]')
    page.wait_for_selector("#bt-mine-deck .bt-name")
    page.select_option("#battle-mine-pilot", "human")
    page.select_option("#battle-opp-level", level)
    page.select_option("#battle-opp-style", style)
    page.click("#bt-adv-toggle")
    page.fill("#battle-seed", seed[0] if seed else "1")
    page.click("#battle-start")
    page.wait_for_selector("#play-ok:not([hidden])")
    page.evaluate((HERE / "bot.js").read_text(encoding="utf-8"))
    start = time.time()
    while not page.evaluate("__bot.done") and time.time() - start < GAME_LIMIT:
        time.sleep(1)
    bot = page.evaluate("__bot")
    for k in ("asks", "says", "english"):
        seen[k].update(bot[k])
    result, replay, leaked = bot.get("result"), "", []
    if result:
        page.click("#play-replay")
        page.wait_for_selector("#log li[data-i]")
        replay = page.inner_text("#step-label")
        views = [json.loads(t) for t in page.evaluate("__views")]
        newest = max((project / "results").iterdir(), key=lambda p: p.stat().st_mtime)
        leaked = leaks(newest / "games" / "game-000.json.gz", views, project / "decks" / mine, project / "decks" / opp)
        through = blocked_hits(newest / "games" / "game-000.json.gz", {k: t for v in views for k, t in v["texts"].items()})
        errors += [f"被擋住還打到玩家：{x}" for x in through]
        if leaked:
            (newest / "views.json").write_text(json.dumps(views, ensure_ascii=False), encoding="utf-8")
            leaked.append(f"原始畫面在 {newest / 'views.json'}")
    else:
        shot = project / f"stuck-{len(list(project.glob('stuck-*')))}.png"
        page.screenshot(path=str(shot))
        errors.append(f"沒打完：{bot['stuck'] or '超過時間'}（{shot}）")
        for j in page.request.get(url + "api/jobs").json():
            if j["status"] == "running":
                page.request.post(f"{url}api/jobs/{j['id']}/cancel")
        time.sleep(3)
    bad = errors + [f"洩漏 {x}" for x in leaked]
    bad += [f"整頁可以捲 {bot['pageScroll']}px"] if bot["pageScroll"] > 0 else []
    bad += ["手牌跑出畫面"] if bot["handHidden"] else []
    bad += [f"阻擋：{x}" for x in bot["blockBad"]]
    print(f"{'✗' if bad else '✓'} {size[0]}×{size[1]} {mine} 對 {opp}：{result}，{bot['steps']} 步、{time.time() - start:.0f} 秒，"
          f"檢查 {len(views)} 份畫面，回放 {replay}，阻擋 {bot['blocks']}", *bad, sep="\n    ", flush=True)
    page.close()
    return not bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8800)
    ap.add_argument("--level", default="Fast")
    ap.add_argument("--style", default="Default")
    ap.add_argument("--forge-dir", type=Path, default=REPO / "forge")
    ap.add_argument("--user-dir", type=Path, default=REPO / "forge-user")
    ap.add_argument("games", nargs="*")
    args = ap.parse_args()
    project = Path(tempfile.mkdtemp(prefix="deckanvil-play-"))
    shutil.copytree(REPO / "decks", project / "decks")
    (project / "data" / "cache").mkdir(parents=True)
    for f in (REPO / "data" / "cache").glob("*.json"):
        shutil.copy(f, project / "data" / "cache")
    url = f"http://127.0.0.1:{args.port}/"
    log = open(project / "viewer.log", "w")
    server = subprocess.Popen([sys.executable, "-c", "import sys; from deckanvil.cli import main; sys.exit(main())", "viewer", "--port", str(args.port), "--no-browser",
                               "--forge-dir", str(args.forge_dir.resolve()), "--user-dir", str(args.user_dir.resolve())],
                              cwd=project, stdout=log, stderr=subprocess.STDOUT)
    seen = {"asks": collections.Counter(), "says": collections.Counter(), "english": collections.Counter()}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome")
            for _ in range(60):
                try:
                    browser.new_page().goto(url)
                    break
                except Exception:
                    time.sleep(0.5)
            ok = [play(browser, url, project, spec, SIZES[n % len(SIZES)], seen, args.level, args.style) for n, spec in enumerate(args.games or DEFAULT)]
            browser.close()
    finally:
        server.terminate()
    print("\n問過的問題：", *(f"{n:4} {t}" for t, n in seen["asks"].most_common()), sep="\n  ")
    print("\n還是英文的提示：", *seen["english"], sep="\n  ")
    print(f"\n{sum(ok)}/{len(ok)} 局沒有問題。紀錄在 {project}")
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
