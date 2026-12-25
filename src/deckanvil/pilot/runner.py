"""CLI 的 deckanvil pilot：讓 LLM 駕駛打 Forge 對局。

跟網頁對打走同一條路（viewer.recorder.record_games 加 agents）：每局有完整回放 games/game-XXX.json.gz、
訓練檔 games/game-XXX.pilot.jsonl.gz、逐局的亂數種子，結果也會出現在網頁的結果列表。
這裡只負責在終端機印出每個決策和每局的統計。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from ..deck import parse_deck
from ..forge import ForgeEnv
from ..scryfall import CardDB
from ..viewer.recorder import RecordRun, record_games
from .backends import Backend
from .bridge import DecisionEvent, GameResult


def _summary_line(ev: DecisionEvent, multi: bool) -> str:
    head = f"T{ev.turn} {ev.phase or '-'} {ev.kind}"
    if multi:
        head = f"[座位 {ev.seat}] " + head
    extra = f"  ${ev.cost:.4f} {ev.seconds:.1f}s" if ev.cost or ev.seconds > 0.5 else ""
    reason = f"｜{ev.reason}" if ev.reason and ev.choice != "交給 Forge AI" else ""
    err = f"｜錯誤：{ev.error}" if ev.error else ""
    return f"  {head} → {ev.choice}{extra}{reason}{err}"


def duration(ms: int) -> str:
    """一局花的時間；不到 1 分鐘時印秒數，不然會變成「0.0 分鐘」。"""
    return f"{ms / 1000:.1f} 秒" if ms < 60_000 else f"{ms / 60_000:.1f} 分鐘"


def pilot_label(b: Backend | None) -> str:
    if b is None:
        return "Forge AI"
    return b.name + (f"：{b.model}" if b.model else "")


def run_pilot(env: ForgeEnv, deck: Path, opponent: Path, backend: Backend | dict[int, Backend], *,
              games: int = 1, seed: int | None = None, seat: int = 0, timeout: int = 7200,
              out_dir: Path | None = None, javac: str | None = None, db: CardDB | None = None,
              cache_dir: Path | None = None, verbose: bool = True) -> RecordRun:
    """跑 LLM 駕駛的對局。backend 可以是單一後端（駕駛 seat 那一方）或 {座位: 後端}（例如雙方都是 LLM）。"""
    backends = backend if isinstance(backend, dict) else {seat: backend}
    out_dir = out_dir or Path("results") / f"pilot-{dt.datetime.now():%Y%m%d-%H%M%S}"
    names = [parse_deck(p).name for p in (deck, opponent)]
    labels = {i: pilot_label(backends.get(i)) for i in range(2)}
    multi = len(backends) > 1
    finished: list[GameResult] = []

    def on_decision(ev: DecisionEvent) -> None:
        if verbose and (backends[ev.seat].name != "forge" or ev.kind != "priority"):
            print(_summary_line(ev, multi), flush=True)

    def on_outcome(ev: DecisionEvent) -> None:
        if verbose and ev.status in ("retry", "fallback"):
            print(f"    引擎拒絕（{ev.status}）：{ev.error}", flush=True)

    def on_pilot_game(r: GameResult) -> None:
        finished.append(r)
        if not verbose:
            return
        who = "和局" if r.winner is None else f"{names[r.winner]}（{labels[r.winner]}）獲勝"
        parts = []
        for s, st in r.seats.items():
            parts.append(f"{'座位 ' + str(s) + ' ' if multi else ''}LLM 決策 {st['decisions']} 次，"
                         f"重問 {st['retries']}，格式不對重問 {st.get('reasked', 0)}，退回 Forge AI {st['fallbacks'] + st['delegated']}，費用 ${st['cost']:.3f}")
        print(f"第 {r.game + 1} 局結束：{who}，{r.turns} 回合，{duration(r.ms)}，" + "；".join(parts)
              + (f"，錯誤：{r.error}" if r.error else ""), flush=True)

    if verbose:
        print(" vs ".join(f"{names[i]}（{labels[i]}）" for i in range(2)) + f"，{games} 局", flush=True)
    extra = {"cache_dir": cache_dir} if cache_dir else {}
    run = record_games(env, deck, opponent, games=games, db=db or CardDB(), out_dir=out_dir, seed=seed,
                       timeout=timeout, agents=backends, pilots=labels, on_decision=on_decision,
                       on_outcome=on_outcome, on_pilot_game=on_pilot_game, javac=javac, **extra)
    if run.warning:
        print(f"注意：{run.warning}", flush=True)
    if verbose:
        print(f"\n結果：{run.out_dir}（回放、decisions.jsonl、每局的訓練檔 games/*.pilot.jsonl.gz；"
              "用 deckanvil viewer 觀看）")
        print(f"亂數種子：{run.seed}（加上 --seed {run.seed} 用同樣的亂數重跑；LLM 的決策不一定一樣）")
        if not multi and finished:
            st = [r.seats.get(seat, {}) for r in finished]
            wins = sum(1 for r in finished if r.winner == seat)
            print(f"LLM 駕駛 {wins}／{len(finished)} 勝，決策 {sum(s.get('decisions', 0) for s in st)} 次，"
                  f"退回 Forge AI {sum(s.get('fallbacks', 0) + s.get('delegated', 0) for s in st)} 次，"
                  f"總費用 ${sum(s.get('cost', 0) for s in st):.3f}")
    return run
