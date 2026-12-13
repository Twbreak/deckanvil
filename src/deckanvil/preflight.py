"""deckanvil eval --check：正式評測開跑前，每一副受測牌組先由受測駕駛打 1 局，逐副看結果能不能用。

LLM 駕駛的正式評測要跑幾十小時，而且照牌組順序打，有問題的那副可能跑了好幾小時才輪到（2026-12-13 的 base 基準：
兩副牌想打的牌一直被 Forge AI 擋掉，31 小時後才確定不能用）。逐副判斷，不看全部的平均：平均會把壞的那副稀釋掉。

一副牌有下面任何一項就是有問題：
- 那一局沒打完，或駕駛一題都沒有被問到；
- 退回 Forge AI 的比例太高（evaluate.too_many_fallbacks）；
- 同一張牌選了卻沒打出來 2 次以上（被退回，或施放失敗）：重問之後模型常改成讓過，退回的比例看不出來；
- 選項裡有「Forge 決定細節」（forge_decides_details）的題目超過 5%：這種牌 Forge AI 覺得不划算就會擋掉，
  這一局沒擋不代表之後不會。

門檻用那次 base 基準的 322 局定的（數字見 docs/eval.md）。打 1 局不會碰到每一張牌，所以正式評測進行中還有 DeckWatch。

結果放在 results/check-<評測組>-<駕駛>-<時間>/，每次都是新的資料夾：改好程式重新檢查時一定會重打，也不會碰到正式評測的結果。
"""

from __future__ import annotations

import datetime as dt
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .evaluate import (FALLBACK_LIMIT, Bench, Pilot, _points, _read_lines, decision_metrics, make_job,
                       too_many_fallbacks)
from .forge import ForgeEnv
from .pilot import records
from .pilot.bridge import GameResult
from .rollout import Group, Job, JobError, _safe_name, run_rollout
from .scryfall import CardDB
from .tables import pct
from .viewer import recorder

UNPLAYED_LIMIT = 2      # 同一張牌選了沒打出來幾次算有問題
DETAILS_LIMIT = 0.05    # 有「Forge 決定細節」的題目超過幾成算有問題
# 動作通過檢查、施放時卻失敗，Java 端會在下一題的 recent 加一行「（系統）上一個動作（…）沒有成功執行…」
# （PlayerControllerAgent.java 的 lastFailure）；那一題的 status 仍然是 ok
FAILED_CAST = "沒有成功執行"


@dataclass
class DeckCheck:
    """一副受測牌組檢查的結果。metrics 是 evaluate.decision_metrics 的內容。"""

    deck: str
    opponent: str
    metrics: dict
    forge_details: int  # 選項裡有「Forge 決定細節」的題數
    unplayed: Counter = field(default_factory=Counter)  # 模型選了但沒打出來的牌 → 幾次
    problems: list[str] = field(default_factory=list)


def check_job(bench: Bench, pilot: Pilot, root: Path = Path("."), parallel: int = 1,
              results: Path | None = None) -> Job:
    """每副受測牌組一組，坐座位 0 打第 0 局。對手有同一副牌時打內戰：有問題的多半是控制牌，內戰打得久、出過的牌多
    （那次 base 基準單看一局，抓到 Four-Color Control 的機率是 83%，對快攻只有 22%）；沒有就輪流挑。"""
    if not pilot.decides:
        raise JobError("--check 只檢查 LLM 駕駛和外部策略：這個駕駛每一步都是 Forge AI 決定的，沒有東西可以檢查")
    name = f"check-{_safe_name(bench.name)}-{_safe_name(pilot.name)}-{dt.datetime.now():%Y%m%d-%H%M%S}"
    out = (results or root / "results") / name
    pairs = [(d, d if d in bench.opponents else bench.opponents[i % len(bench.opponents)])
             for i, d in enumerate(bench.decks)]
    return make_job(bench, pilot, root, out, pairs, games=1, swap_seats=False, parallel=parallel)


def _chosen(decision: dict) -> str | None:
    """模型這一次選的牌；讓過、沒回答、選了不在清單裡的動作、不是優先權的題目是 None。"""
    obs, action = decision["obs"], (decision.get("answer") or {}).get("action")
    if obs.get("kind") != "priority" or action == "pass":
        return None
    return next((a.get("name") or a.get("text") for a in obs.get("actions") or [] if a.get("id") == action), None)


def unplayed_cards(decisions: list[dict]) -> Counter:
    """一個座位一局的決策（訓練檔的順序）→ 模型選了但沒打出來的牌，每一題最多算一次。
    重問後打出同一張就不算；重問後改選別的或讓過、或交給 Forge AI，都算。"""
    out: Counter = Counter()
    before = None  # 上一題通過檢查的牌
    for attempts in _points(decisions).values():
        if before and any(FAILED_CAST in str(t) for t in attempts[0]["obs"].get("recent") or []):
            out[before] += 1
        before = _chosen(attempts[-1]) if attempts[-1].get("status") == "ok" else None
        rejected = {_chosen(r) for r in attempts if r.get("status") in ("retry", "fallback")}
        out.update(rejected - {None, before})
    return out


def check_deck(run_dir: Path, deck: str, opponent: str) -> DeckCheck:
    """一副牌打完的那一局（座位 0、第 0 局）→ 檢查結果。"""
    lines = [r for r in _read_lines(run_dir / "decisions.jsonl") if r.get("seat") == 0 and r.get("game") == 0]
    asked = [d for d in records.read_game(records.record_path(run_dir, 0))["decisions"] if d["seat"] == 0]
    m = decision_metrics(lines, 1)
    risky = [names for v in _points(asked).values()
             if (names := [a.get("name") or a.get("text") for a in v[0]["obs"].get("actions") or []
                           if a.get("forge_decides_details")])]
    details = len(risky)
    c = DeckCheck(deck, opponent, m, details, unplayed_cards(asked))
    n, back = m["points"], sum(m["fallbacks"].values())
    if not n:
        c.problems.append("駕駛一題都沒有被問到")
        return c
    if too_many_fallbacks(n, back):
        c.problems.append(f"{n} 個決策裡有 {back} 個退回 Forge AI（{pct(back / n)}，超過 {FALLBACK_LIMIT:.0%}）")
    if again := [f"{card} {k} 次" for card, k in c.unplayed.most_common() if k >= UNPLAYED_LIMIT]:
        c.problems.append(f"選了卻沒打出來：{'、'.join(again)}")
    if details > DETAILS_LIMIT * n:
        cards = dict.fromkeys(name for names in risky for name in names)
        c.problems.append(f"{details} 題的選項有「Forge 決定細節」的牌（{pct(details / n)}，超過 {DETAILS_LIMIT:.0%}），"
                          f"Forge AI 覺得不划算就會擋掉：{'、'.join(cards)}")
    return c


def run_check(job: Job, env: ForgeEnv, *, db: CardDB, cache_dir: Path = recorder.DEFAULT_CACHE,
              root: Path = Path("."), javac: str | None = None, log: Callable[[str], None] = print,
              cancel: threading.Event | None = None) -> list[DeckCheck]:
    """跑 check_job 的任務檔，每副牌一筆結果，照評測組的順序。有問題的那副一打完就先印，不用等全部打完。"""
    def game_over(g: Group, r: GameResult, names: tuple[str, str]) -> None:
        if problems := check_deck(job.out / g.folder, *names).problems:
            log(f"警告：{names[0]}：{'；'.join(problems)}")

    state = run_rollout(job, env, db=db, cache_dir=cache_dir, root=root, javac=javac, log=log, cancel=cancel,
                        on_pilot_game=game_over)
    out = []
    for g in state["groups"]:
        if g["done"]:
            out.append(check_deck(job.out / g["dir"], *g["names"]))
        else:
            out.append(DeckCheck(*g["names"], decision_metrics([], 0), 0,
                                 problems=["這一局沒打完" + (f"：{g['error']}" if g.get("error") else "")]))
    return out
