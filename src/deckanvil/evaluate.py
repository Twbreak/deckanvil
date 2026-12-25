"""deckanvil eval：拿固定的評測組（deckanvil-bench/1）換不同駕駛跑，輸出格式一樣的指標，
給訓練專案比較模型用（docs/training-interface.md 的 E1，格式見 docs/eval.md）。

評測組（JSON；// 後面是說明，實際檔案不能有註解）：

    {
      "schema": "deckanvil-bench/1",
      "name": "trained",                 // 可省略：預設是檔名
      "description": "訓練用過的牌組",    // 可省略
      "decks": ["decks/a.txt"],          // 受測駕駛開的牌組
      "opponents": ["decks/b.txt"],      // 對手牌組，一律由 Forge AI 駕駛；受測牌組和對手兩兩配對
      "games": 20,                       // 每一組（配對 × 座位順序）幾局
      "seed": 20261211,                  // 一定要寫：同一份評測組每次都打一樣的牌局
      "swap_seats": true,                // 可省略：雙方各坐一次（預設 true）
      "stops": "minimal",                // 可省略：受測駕駛的停點等級，蓋過駕駛自己的設定
      "timeout": 7200                    // 可省略：每局幾秒算逾時
    }

受測駕駛（--pilot）：forge（Forge AI，當基準）、profile:<id>（網頁存的 LLM 設定），或駕駛設定 JSON 檔
（欄位跟網頁的 LLM 設定一樣，跟任務檔 policies 裡的一樣）。

實際跑的是批次指令（rollout.py）：評測組加上受測駕駛組成一份任務檔，結果在
results/eval-<評測組名>-<駕駛名>/，結構跟批次指令一樣，另外多一份 eval.json（指標）。
同一份評測組、同一個駕駛名就是同一個資料夾：中斷後再跑會接著跑，跑完再跑只重算 eval.json。

某一副受測牌組退回 Forge AI 的比例太高（too_many_fallbacks），那副牌的成績就有一部分是 Forge AI 打的：評測中途馬上警告
（DeckWatch），結束時再列一次（deck_warnings）。一定逐副看：2026-12-12 的 base 基準跑到一半時，全部平均只有 0.6%，
其中一副最後是 14%。開跑前每副先打一局的檢查（--check）在 preflight.py。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import statistics
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import schemas
from .fileio import write_atomic
from .forge import ForgeEnv
from .pilot import prompt, records, settings
from .pilot.bridge import GameResult
from .rollout import (Group, JobError, Job, _profile, _rel, _safe_name, parallel_used, parse_job, pilot_name, read_json,
                      run_rollout)
from .scryfall import CardDB
from .stats import wilson
from .tables import pct
from .viewer import recorder

_BENCH_KEYS = {"schema", "name", "description", "decks", "opponents", "games", "seed", "swap_seats", "stops", "timeout"}

# 一副牌「退回太多」的門檻：比例超過 2%，而且至少 2 次（逾時、格式錯偶爾一次不算）。用 2026-12-13 的 base 基準（322 局）定的：
# 正常的 5 副最高 0.43%，受擋牌影響的 2 副是 3.85% 和 14.1%。設成 5% 會漏掉前一副
FALLBACK_LIMIT = 0.02
MIN_FALLBACKS = 2


@dataclass
class Bench:
    path: Path
    raw: dict
    name: str
    description: str
    decks: list[str]       # 相對路徑，跟評測組裡寫的一樣
    opponents: list[str]
    games: int
    seed: int
    swap_seats: bool
    stops: str | None
    timeout: int | None


@dataclass
class Pilot:
    """受測駕駛。spec 是 --pilot 寫的；job_pilot 是放進任務檔的寫法（forge、profile:<id>、policy:<評測的名字>）。"""

    spec: str
    name: str
    job_pilot: str
    policies: dict = field(default_factory=dict)
    profile: dict | None = None  # 駕駛設定（Forge AI 是 None）

    @property
    def decides(self) -> bool:
        """有沒有自己做決定。Forge AI、和每題都交給 Forge AI 的 backend forge（測流程用）沒有，看退回的比例沒有意義。"""
        return self.profile is not None and self.profile["backend"] != "forge"


def _deck_list(raw: dict, key: str, root: Path) -> list[str]:
    v = raw.get(key)
    if not isinstance(v, list) or not v or not all(isinstance(x, str) for x in v):
        raise JobError(f"評測組的 {key} 要是至少一個牌表路徑的清單")
    for d in v:
        if not (root / d).is_file():
            raise JobError(f"評測組的 {key}：找不到牌表 {d}")
    if len(set(v)) != len(v):
        raise JobError(f"評測組的 {key} 有重複的牌表")
    return list(v)


def load_bench(path: Path, root: Path = Path(".")) -> Bench:
    raw = read_json(path, "評測組")
    if raw.get("schema") != schemas.BENCH:
        raise JobError(f"評測組的 schema 要是 {schemas.BENCH}（現在是 {raw.get('schema')!r}）")
    unknown = sorted(set(raw) - _BENCH_KEYS)
    if unknown:
        raise JobError(f"評測組有不認得的欄位：{'、'.join(unknown)}")
    seed = raw.get("seed")
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise JobError("評測組一定要寫 seed（0 以上的整數），每次評測才會打一樣的牌局")
    games = raw.get("games")
    if isinstance(games, bool) or not isinstance(games, int) or games < 1:
        raise JobError(f"評測組的 games 要是 1 以上的整數（現在是 {games!r}）")
    name = raw.get("name", path.stem)
    if not isinstance(name, str) or not name.strip():
        raise JobError("評測組的 name 要是文字")
    desc = raw.get("description", "")
    if not isinstance(desc, str):
        raise JobError("評測組的 description 要是文字")
    stops = raw.get("stops")
    if stops is not None and stops not in settings.STOP_LEVEL_IDS:
        raise JobError(f"評測組的 stops 要是 {'、'.join(settings.STOP_LEVEL_IDS)} 其中一個（現在是 {stops!r}）")
    swap = raw.get("swap_seats", True)
    if not isinstance(swap, bool):
        raise JobError("評測組的 swap_seats 要是 true 或 false")
    timeout = raw.get("timeout")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 10):
        raise JobError(f"評測組的 timeout 要是 10 以上的整數（現在是 {timeout!r}）")
    return Bench(path, raw, name.strip(), desc, _deck_list(raw, "decks", root), _deck_list(raw, "opponents", root),
                 games, seed, swap, stops, timeout)


def load_pilot(spec: str, root: Path = Path("."), name: str | None = None) -> Pilot:
    """--pilot 的值 → 受測駕駛。name 沒給時：Forge AI 是 forge，LLM 是模型名稱。"""
    if spec == "forge":
        return Pilot(spec, name or "forge", "forge")
    if spec.startswith("profile:"):
        profile = _profile(spec, {}, None, root)
        return Pilot(spec, name or profile.get("model") or profile["name"], spec, profile=profile)
    path = Path(spec)
    if not path.is_absolute() and not path.exists():
        path = root / spec
    if not path.is_file():
        raise JobError(f"--pilot 要是 forge、profile:<網頁設定的 id>，或駕駛設定 JSON 檔（找不到 {spec}）")
    raw = read_json(path, "駕駛設定")
    raw.pop("id", None)
    raw.pop("name", None)
    # policy 的名稱用評測的名字：網頁的結果列表、run.json 的駕駛名稱會顯示它
    name = name or str(raw.get("model") or "").strip() or f"{raw.get('backend') or raw.get('type')}-backend"
    profile = _profile(f"policy:{name}", {name: raw}, None, root)
    return Pilot(spec, name, f"policy:{name}", {name: raw}, profile)


def out_dir(bench: Bench, pilot: Pilot, root: Path = Path("."), results: Path | None = None) -> Path:
    """results 是放結果的資料夾，沒給是 root 底下的 results/。"""
    return (results or root / "results") / f"eval-{_safe_name(bench.name)}-{_safe_name(pilot.name)}"


def make_job(bench: Bench, pilot: Pilot, root: Path, out: Path, pairs: list[tuple[str, str]], *, games: int,
             swap_seats: bool, parallel: int) -> Job:
    """任務檔：pairs 是（受測牌組, 對手）。種子、駕駛、停點、逾時照評測組。"""
    raw = {"schema": schemas.JOB, "seed": bench.seed, "games": games, "swap_seats": swap_seats,
           "parallel": parallel, "out": _rel(out, root),
           "pairings": [{"decks": [d, o], "pilots": [pilot.job_pilot, "forge"]} for d, o in pairs]}
    if pilot.policies:
        raw["policies"] = pilot.policies
    if bench.stops:
        raw["stops"] = bench.stops
    if bench.timeout:
        raw["timeout"] = bench.timeout
    return parse_job(raw, bench.path, root)


def bench_job(bench: Bench, pilot: Pilot, root: Path = Path("."), parallel: int = 1,
              results: Path | None = None) -> Job:
    """評測組 + 受測駕駛 → 任務檔。第 i 組配對是 decks × opponents 的第 i 個組合，座位 0 是受測方
    （換邊的那一組受測方坐座位 1）。"""
    out = out_dir(bench, pilot, root, results)
    job = make_job(bench, pilot, root, out, [(d, o) for d in bench.decks for o in bench.opponents],
                   games=bench.games, swap_seats=bench.swap_seats, parallel=parallel)
    job.resume_hint = (f"同一份評測組要比較不同的駕駛設定，請用 --name 幫這次取別的名字"
                       f"（結果會放在別的資料夾），或刪掉 {out}")
    return job


# ---- 指標 ----

def _result(games: list[dict]) -> dict:
    """受測方的勝負：勝率只算分出勝負的局（平手另外列），跟 forge-sim 一樣。"""
    w = sum(g["result"] == "win" for g in games)
    lo_ = sum(g["result"] == "loss" for g in games)
    decided = w + lo_
    lo, hi = wilson(w, decided)
    return {"games": len(games), "wins": w, "losses": lo_, "draws": len(games) - decided,
            "win_rate": round(w / decided, 4) if decided else None,
            "ci95": [round(lo, 4), round(hi, 4)] if decided else None,
            "turns_mean": round(statistics.fmean(g["turns"] for g in games), 2) if games else None}


def _quantile(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    i = int(k)
    return xs[i] if i + 1 >= len(xs) else xs[i] + (xs[i + 1] - xs[i]) * (k - i)


def _points(lines: list[dict]) -> dict[tuple, list[dict]]:
    """決策點（同一組同一局同一個請求 id）→ 每次嘗試的紀錄。group 是 build_eval 加上的組別。"""
    points: dict[tuple, list[dict]] = {}
    for r in lines:
        points.setdefault((r.get("group"), r.get("game"), r.get("id")), []).append(r)
    return points


def _final(attempts: list[dict]) -> str | None:
    """決策點最後的結果：最後一次嘗試的 status。"""
    return max(attempts, key=lambda r: r.get("attempt") or 1).get("status")


def decision_metrics(lines: list[dict], games: int) -> dict:
    """受測座位的決策紀錄（decisions.jsonl 的行）→ 合法率、重問率、退回 Forge AI 的比例、秒數、費用。

    一個決策點是同一組同一局同一個請求 id；Forge 判定不合法時會帶著錯誤再問一次（status retry），
    第二次還不合法就交給 Forge AI（fallback）。模型或連線放棄（格式錯、API 錯誤、逾時、拒答）也交給
    Forge AI（delegated）。"""
    points = _points(lines)
    answered = [r for r in lines if not (r.get("answer") or {}).get("delegate")]
    accepted = sum(r.get("status") == "ok" for r in answered)
    finals = {k: _final(v) for k, v in points.items()}
    retried = sum(any(r.get("status") == "retry" for r in v) for v in points.values())
    illegal = sum(s == "fallback" for s in finals.values())
    gave_up = sum(s == "delegated" for s in finals.values())
    n = len(points)
    secs = [float(sum(r.get("seconds") or 0 for r in v)) for v in points.values()]
    cost = float(sum(r.get("cost") or 0 for r in lines))
    tokens: dict[str, int] = {}
    for r in lines:
        for k, v in (r.get("usage") or {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                tokens[k] = tokens.get(k, 0) + int(v)
    by_kind: dict[str, dict] = {}
    for k, v in points.items():
        kind = v[0].get("kind") or "?"
        d = by_kind.setdefault(kind, {"points": 0, "retried": 0, "fallbacks": 0})
        d["points"] += 1
        d["retried"] += any(r.get("status") == "retry" for r in v)
        d["fallbacks"] += finals[k] in ("fallback", "delegated")

    def rate(a: int, b: int) -> float | None:
        return round(a / b, 4) if b else None

    return {
        "points": n, "attempts": len(lines), "answered": len(answered), "accepted": accepted,
        "per_game": round(n / games, 2) if games else None,
        "legal_rate": rate(accepted, len(answered)),
        "retry_rate": rate(retried, n),
        "fallback_rate": rate(illegal + gave_up, n),
        "reasked": sum(bool(r.get("reasked")) for r in lines),
        "fallbacks": {"illegal": illegal, "gave_up": gave_up},
        "seconds": {"total": round(sum(secs), 1),
                    "mean": round(statistics.fmean(secs), 2) if secs else None,
                    "median": round(statistics.median(secs), 2) if secs else None,
                    "p90": round(_quantile(secs, 0.9), 2) if secs else None},
        "cost": {"total": round(cost, 4), "per_game": round(cost / games, 4) if games else None,
                 "per_decision": round(cost / n, 6) if n else None},
        "tokens": tokens,
        "by_kind": {k: {**v, "retry_rate": rate(v["retried"], v["points"]),
                        "fallback_rate": rate(v["fallbacks"], v["points"])} for k, v in sorted(by_kind.items())},
    }


def _read_lines(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _sha1(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def _server_model(run_dir: Path, game: int, seat: int) -> dict | None:
    """打這一局時，伺服器回報的模型資訊（訓練檔的開局資料）。沒有記、或讀不到就是 None。"""
    try:
        start = records.read_start(records.record_path(run_dir, game), seat)
    except (OSError, EOFError, ValueError):
        return None
    return ((start or {}).get("pilot") or {}).get("server_model")


def build_eval(bench: Bench, pilot: Pilot, state: dict, root: Path = Path("."), results: Path | None = None) -> dict:
    """rollout.json 的內容 + 每一組的 run.json、decisions.jsonl → eval.json 的內容。"""
    out = out_dir(bench, pilot, root, results)
    games: list[dict] = []
    lines: list[dict] = []
    pairings = []
    names: dict[str, str] = {}
    server_models: list[dict] = []  # 通常只有一個；中途換過模型檔、改過 context 長度才會有好幾個
    config = None  # 受測駕駛實際用的設定（評測組的 stops 會蓋過駕駛自己的），從 rollout.json 拿
    for g in state["groups"]:
        seat = 1 if g["swapped"] else 0
        config = config or (g.get("profiles") or {}).get(str(seat))
        deck, opp = g["decks"][seat], g["decks"][1 - seat]
        names[deck], names[opp] = g["names"][seat], g["names"][1 - seat]
        gdir = out / g["dir"]
        # 只算評測組現在的局數：games 改小時，之前多打的局不算（局號決定牌局，前 N 局跟之前一樣）
        done = {x.index: x for x in recorder.finished_games(gdir) if x.index < bench.games}
        mine = [dict(r, group=g["id"]) for r in _read_lines(gdir / "decisions.jsonl")
                if r.get("seat") == seat and r.get("game") in done]
        lines += mine
        llm = str(seat) in (g.get("profiles") or {})
        per_game: dict[int, list[dict]] = {}
        for r in mine:
            per_game.setdefault(r["game"], []).append(r)
        for i, x in sorted(done.items()):
            result = "draw" if x.winner is None else "win" if x.winner == seat else "loss"
            dl = per_game.get(i, [])
            row = {"deck": deck, "opponent": opp, "seat": seat, "game": i, "group": g["id"], "result": result,
                   "turns": x.turns, "ms": x.ms, "decisions": None, "fallbacks": None, "seconds": None, "cost": None}
            if llm:  # 受測方是 Forge AI 時這幾個欄位是 null，格式不變
                pts = _points(dl)
                row.update({"decisions": len(pts),
                            "fallbacks": sum(_final(v) in ("fallback", "delegated") for v in pts.values()),
                            "seconds": round(sum(r.get("seconds") or 0 for r in dl), 1),
                            "cost": round(sum(r.get("cost") or 0 for r in dl), 4)})
                info = _server_model(gdir, i, seat)
                if info and info not in server_models:
                    server_models.append(info)
            games.append(row)
    # 打這些局時的 prompt 版本，不是現在的：prompt.py 升版後重算 eval.json 也不會變。外部策略不用 prompt.py
    if config is not None and config.get("backend") != "http":
        config = dict(config, prompt_version=prompt.recorded_version(state))
    for d in bench.decks:
        for o in bench.opponents:
            gs = [x for x in games if x["deck"] == d and x["opponent"] == o]
            pairings.append({"deck": d, "deck_name": names.get(d), "opponent": o, "opponent_name": names.get(o),
                             **_result(gs), "by_seat": {str(s): _result([x for x in gs if x["seat"] == s])
                                                        for s in ((0, 1) if bench.swap_seats else (0,))}})
    errors = [f"{g['id']}：{g['error']}" for g in state["groups"] if g.get("error")]
    return {
        "schema": schemas.EVAL,
        "created": state.get("created"), "updated": dt.datetime.now().isoformat(timespec="seconds"),
        "status": state.get("status"),
        "bench": {"name": bench.name, "file": _rel(bench.path, root), "description": bench.description,
                  "seed": bench.seed, "games": bench.games, "swap_seats": bench.swap_seats, "stops": bench.stops,
                  "decks": [{"path": d, "name": names.get(d), "sha1": _sha1(root / d)} for d in bench.decks],
                  "opponents": [{"path": o, "name": names.get(o), "sha1": _sha1(root / o)} for o in bench.opponents]},
        "pilot": {"name": pilot.name, "spec": pilot.spec, "label": pilot_name(config), "config": config,
                  "server_models": server_models},
        "environment": state.get("environment"),
        "parallel": parallel_used(state),
        "games_total": state.get("games_total"), "games_done": len(games),
        "result": _result(games),
        "by_seat": {str(s): _result([x for x in games if x["seat"] == s])
                    for s in ((0, 1) if bench.swap_seats else (0,))},
        "pairings": pairings,
        "decisions": decision_metrics(lines, len(games)) if config is not None else None,
        "errors": errors,
        "games": games,
    }


# ---- 逐副牌看退回 Forge AI 的比例 ----

def too_many_fallbacks(points: int, fallbacks: int) -> bool:
    return fallbacks >= MIN_FALLBACKS and fallbacks > FALLBACK_LIMIT * points


def _fallback_text(name: str, games: int, points: int, fallbacks: int) -> str:
    return (f"{name} 有 {pct(fallbacks / points)} 的決策退回 Forge AI 決定（{games} 局、{points} 個決策裡 {fallbacks} 個），"
            f"超過 {FALLBACK_LIMIT:.0%}，這副牌的結果可能不能用")


class DeckWatch:
    """評測進行中逐副累計退回 Forge AI 的比例，某一副超過門檻就印一行警告（每副一次），不停止評測。"""

    def __init__(self, bench: Bench, job: Job, log: Callable[[str], None]):
        self.log = log
        self._lock = threading.Lock()
        self._warned: set[Path] = set()
        self._games: dict[Path, dict[tuple[str, int], tuple[int, int]]] = {}  # 牌組 → (組, 局號) → (決策數, 退回數)
        for g in job.groups:  # 續跑：上次打完的局也算
            seat = 1 if g.swapped else 0
            gdir = job.out / g.folder
            done = {x.index for x in recorder.finished_games(gdir) if x.index < bench.games}
            lines = [r for r in _read_lines(gdir / "decisions.jsonl") if r.get("seat") == seat and r.get("game") in done]
            for (_, game, _), attempts in _points(lines).items():
                n, back = self._of(g).get((g.id, game), (0, 0))
                self._of(g)[g.id, game] = n + 1, back + (_final(attempts) in ("fallback", "delegated"))

    def _of(self, g: Group) -> dict[tuple[str, int], tuple[int, int]]:
        return self._games.setdefault(g.decks[1 if g.swapped else 0], {})

    def game_over(self, g: Group, r: GameResult, names: tuple[str, str]) -> None:
        """run_rollout 的 on_pilot_game。"""
        seat = 1 if g.swapped else 0
        s, deck = r.seats[seat], g.decks[seat]
        with self._lock:
            games = self._of(g)
            # decisions 是模型有回答的次數，重問算兩次；放棄的題目不在裡面
            games[g.id, r.game] = s["decisions"] - s["retries"] + s["delegated"], s["fallbacks"] + s["delegated"]
            points, back = (sum(x[i] for x in games.values()) for i in (0, 1))
            if deck in self._warned or not too_many_fallbacks(points, back):
                return
            self._warned.add(deck)
            self.log(f"警告：{_fallback_text(names[seat], len(games), points, back)}。"
                     "評測會繼續跑；要停就按 Ctrl+C，打完的局會留著")


def deck_warnings(data: dict) -> list[str]:
    """eval.json 的內容 → 退回太多的受測牌組，每副一句。"""
    config = data["pilot"]["config"]
    if config is None or config["backend"] == "forge":
        return []
    out = []
    for d in data["bench"]["decks"]:
        gs = [g for g in data["games"] if g["deck"] == d["path"]]
        points, back = sum(g["decisions"] for g in gs), sum(g["fallbacks"] for g in gs)
        if too_many_fallbacks(points, back):
            out.append(_fallback_text(d["name"] or d["path"], len(gs), points, back))
    return out


def write_eval(bench: Bench, pilot: Pilot, root: Path = Path("."), results: Path | None = None) -> dict | None:
    """照資料夾裡現在的 rollout.json 重算 eval.json；還沒有 rollout.json 時回傳 None。"""
    out = out_dir(bench, pilot, root, results)
    try:
        state = json.loads((out / "rollout.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    data = build_eval(bench, pilot, state, root, results)
    write_atomic(out / "eval.json", json.dumps(data, ensure_ascii=False, indent=2))
    return data


def run_eval(bench: Bench, pilot: Pilot, env: ForgeEnv, *, db: CardDB, parallel: int = 1,
             cache_dir: Path = recorder.DEFAULT_CACHE, root: Path = Path("."), javac: str | None = None,
             log: Callable[[str], None] = print, cancel: threading.Event | None = None,
             results: Path | None = None) -> dict:
    """跑評測組，回傳 eval.json 的內容。中途中斷（Ctrl+C）時也先把打完的局算進 eval.json 再往上丟。"""
    job = bench_job(bench, pilot, root, parallel, results)
    watch = DeckWatch(bench, job, log).game_over if pilot.decides else None
    try:
        run_rollout(job, env, db=db, cache_dir=cache_dir, root=root, javac=javac, log=log, cancel=cancel,
                    on_pilot_game=watch)
    except JobError:
        raise
    except BaseException:
        try:
            write_eval(bench, pilot, root, results)
        except Exception:  # noqa: BLE001 — 算不出來就算了，原本的例外比較重要
            pass
        raise
    data = write_eval(bench, pilot, root, results)
    assert data is not None
    return data
