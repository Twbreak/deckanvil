"""deckanvil compare：拿兩次評測（eval.json）逐局配對比較，給訓練專案判斷新模型有沒有變強
（docs/training-interface.md 的 E2，格式見 docs/eval.md）。

同一份評測組種子固定，同一個（受測牌組、對手、座位、局號）的牌序一樣：抽到爛牌的局兩邊通常都輸，
逐局對照比只比總勝率更快看出真正的差距。

- 每局得分：贏 1、平 0.5、輸 0。平均得分差（A − B）附 95% 信賴區間（配對 t 區間）。
- 配對檢定：只看兩邊結果不一樣的局，數 A 比較好、B 比較好各幾局，用二項分布算雙尾 p 值
  （McNemar 精確檢定，也叫符號檢定）。p < 0.05 才判定有差異。
- 種子不同就拒絕；牌表內容（雜湊）不同、或只有一邊有的局不配對，列在「沒配到」。
- 可以排除幾副受測牌組（without），例如某個舊版問題只影響那幾副牌時。只能整副排除：一題被影響，後面整局都不一樣，
  挑掉「有出問題的局」會留下比較順的局，勝率就不準。
- 兩邊都是 LLM 駕駛時，列出設定差在哪裡（settings_diff）：只差思考開關或 temperature 的兩次評測，標籤可能一模一樣。
"""

from __future__ import annotations

import datetime as dt
import json
import math
import statistics
from pathlib import Path

from . import schemas
from .evaluate import _result
from .pilot import prompt
from .pilot.settings import SAMPLING

SCORE = {"win": 1.0, "draw": 0.5, "loss": 0.0}
ALPHA = 0.05
# t 分布雙尾 95% 臨界值，自由度 1～30；超過 30 用近似公式
_T95 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
        2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042)


# 比較駕駛設定時看哪些欄位。每組設定都有全部後端的欄位（例如 openai 也有 num_ctx），只列那個後端真的會用的；
# keep_prompts 只影響存檔，不影響怎麼打，不列
_FIELDS = ("backend", "model", "effort", "stops", "instructions", "cheatsheet", "hide_opponent", "timeout", "prompt_version")
_BACKEND_FIELDS = {"openai": ("base_url", *SAMPLING), "ollama": ("ollama_host", "num_ctx"),
                   "forge": (), "pass": (), "claude": (), "chatgpt": (), "gemini": (), "http": ("url",)}
# 外部策略伺服器沒有這些欄位（由伺服器自己決定），有一邊是它時不列
_PROMPT_FIELDS = ("effort", "instructions", "cheatsheet", "hide_opponent", "prompt_version")


class CompareError(ValueError):
    """比不起來（不是評測結果、種子不同、一局都配不到）。訊息是給人看的中文。"""


def t95(df: int) -> float:
    if df <= len(_T95):
        return _T95[df - 1]
    return 1.96 + 2.372 / df  # z + (z³ + z) / (4·df)，自由度 40 時 2.019、60 時 2.000，跟查表差不到 0.001


def sign_test(better: int, worse: int) -> float:
    """雙尾精確二項檢定（p = 0.5）：better 局 A 比較好、worse 局 B 比較好，差距是運氣的機率。"""
    m = better + worse
    if m == 0:
        return 1.0
    k = min(better, worse)
    tail = sum(math.comb(m, i) for i in range(k + 1)) / 2 ** m
    return min(1.0, 2 * tail)


def load_eval(path: Path) -> dict:
    """評測結果資料夾（results/eval-…）或 eval.json。"""
    file = path / "eval.json" if path.is_dir() else path
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except OSError:
        raise CompareError(f"讀不到 {file}：要給評測結果資料夾（results/eval-…）或 eval.json") from None
    except ValueError as e:
        raise CompareError(f"{file} 不是正確的 JSON：{e}") from None
    if not isinstance(data, dict) or data.get("schema") != schemas.EVAL:
        raise CompareError(f"{file} 不是評測結果（schema 要是 {schemas.EVAL}）")
    data["_path"] = str(path)
    return data


def _decks(e: dict) -> list[dict]:
    bench = e.get("bench") or {}
    return (bench.get("decks") or []) + (bench.get("opponents") or [])


def _stats(pairs: list[tuple[dict, dict]]) -> dict:
    """一群配對好的局 → 兩邊的勝負、得分差和信賴區間、配對檢定。"""
    n = len(pairs)
    diffs = [SCORE[a["result"]] - SCORE[b["result"]] for a, b in pairs]
    better = sum(d > 0 for d in diffs)
    worse = sum(d < 0 for d in diffs)
    p = sign_test(better, worse)
    mean = statistics.fmean(diffs) if diffs else None
    ci = None
    if n >= 2:
        half = t95(n - 1) * statistics.stdev(diffs) / math.sqrt(n)
        ci = [round(max(-1.0, mean - half), 4), round(min(1.0, mean + half), 4)]  # 得分差只可能在 -1～1
    verdict = None
    if p < ALPHA:
        verdict = "a" if better > worse else "b"
    return {
        "paired": n,
        "result": {"a": _result([a for a, _ in pairs]), "b": _result([b for _, b in pairs])},
        "score": {"a": round(statistics.fmean(SCORE[a["result"]] for a, _ in pairs), 4) if pairs else None,
                  "b": round(statistics.fmean(SCORE[b["result"]] for _, b in pairs), 4) if pairs else None,
                  "diff": round(mean, 4) if mean is not None else None, "ci95": ci},
        "sign_test": {"a_better": better, "b_better": worse, "same": n - better - worse, "p": round(p, 4)},
        "verdict": verdict,
    }


def settings_diff(a: dict, b: dict) -> list[dict] | None:
    """兩份評測的 LLM 駕駛設定差在哪裡：[{"field", "a", "b"}]，沒填的是 None。有一邊是 Forge AI 時沒得比，回傳 None。"""
    pa, pb = a.get("pilot") or {}, b.get("pilot") or {}
    ca, cb = pa.get("config"), pb.get("config")
    if not ca or not cb:
        return None
    # 舊的 eval.json 沒有 prompt_version，等於第 1 版
    ca, cb = (dict(c, prompt_version=prompt.recorded_version(c)) for c in (ca, cb))
    own = [_BACKEND_FIELDS.get(c.get("backend"), ()) for c in (ca, cb)]
    external = any(c.get("backend") == "http" for c in (ca, cb))
    fields = [*(f for f in _FIELDS if not (external and f in _PROMPT_FIELDS)), *(f for f in own[0] if f in own[1])]
    out = [{"field": f, "a": ca.get(f), "b": cb.get(f)} for f in fields if ca.get(f) != cb.get(f)]
    # 伺服器回報的模型資訊：同一個名稱可能是不同的模型檔。有一邊沒記（舊的結果、LM Studio）就看不出來，不列
    ma, mb = pa.get("server_models") or [], pb.get("server_models") or []
    if len(ma) == len(mb) == 1:
        out += [{"field": f"server_model.{k}", "a": ma[0].get(k), "b": mb[0].get(k)}
                for k in sorted(set(ma[0]) | set(mb[0])) if ma[0].get(k) != mb[0].get(k)]
    elif ma and mb and ma != mb:
        out.append({"field": "server_models", "a": ma, "b": mb})
    return out


def find_decks(e: dict, names: list[str]) -> list[dict]:
    """使用者給的牌組（牌組名稱、檔名、路徑都可以，不分大小寫）→ 評測組裡的受測牌組。"""
    decks = (e.get("bench") or {}).get("decks") or []
    out = []
    for name in names:
        want = name.strip().replace("\\", "/").lower()
        found = [d for d in decks if want in {str(d.get("name") or "").lower(), d["path"].lower(), Path(d["path"]).name.lower(),
                                              Path(d["path"]).stem.lower()}]
        if not found:
            known = "、".join(d.get("name") or d["path"] for d in decks)
            raise CompareError(f"{e['_path']} 的受測牌組沒有「{name}」，有的是：{known}")
        out += [d for d in found if d not in out]
    return out


def _side(e: dict) -> dict:
    pilot = e.get("pilot") or {}
    d = e.get("decisions")
    keep = ("points", "legal_rate", "retry_rate", "fallback_rate")
    return {"path": e["_path"], "name": pilot.get("name"), "label": pilot.get("label"),
            "status": e.get("status"), "games_done": e.get("games_done"),
            "parallel": e.get("parallel"),  # 打這些局時的平行數；舊的 eval.json 沒有記，是 None
            "decisions": ({k: d.get(k) for k in keep} | {"seconds_mean": (d.get("seconds") or {}).get("mean"),
                                                         "cost_total": (d.get("cost") or {}).get("total")})
            if d else None}


def compare(a: dict, b: dict, without: list[str] = ()) -> dict:
    """兩份 eval.json 的內容 → 比較結果。without：不比這幾副受測牌組（它們當對手的局還是會比）。"""
    ba, bb = a.get("bench") or {}, b.get("bench") or {}
    if ba.get("seed") != bb.get("seed"):
        raise CompareError(f"兩份評測的種子不同（{a['_path']} 是 {ba.get('seed')}，{b['_path']} 是 {bb.get('seed')}），"
                           "牌局對不起來；要用同一份評測組跑的結果比")
    sa = {d["path"]: d.get("sha1") for d in _decks(a)}
    sb = {d["path"]: d.get("sha1") for d in _decks(b)}
    names = {d["path"]: d.get("name") for d in _decks(a)}
    key = lambda g: (g["deck"], g["opponent"], g["seat"], g["game"])  # noqa: E731
    ga = {key(g): g for g in a.get("games") or []}
    gb = {key(g): g for g in b.get("games") or []}
    out = find_decks(a, without) if without else []
    skip = {d["path"] for d in out}
    dropped = sum(k[0] in skip for k in set(ga) | set(gb))
    ga, gb = ({k: g for k, g in x.items() if k[0] not in skip} for x in (ga, gb))
    pairs, changed = [], 0
    for k in sorted(set(ga) & set(gb), key=lambda k: (k[0], k[1], k[2], k[3])):
        deck, opp = k[0], k[1]
        if sa.get(deck) != sb.get(deck) or sa.get(opp) != sb.get(opp):
            changed += 1
            continue
        pairs.append((ga[k], gb[k]))
    if not pairs:
        raise CompareError(f"{a['_path']} 和 {b['_path']} 一局都配不起來（受測牌組、對手、座位、局號要一樣，牌表內容也要一樣）"
                           + (f"；已經排除 {'、'.join(d.get('name') or d['path'] for d in out)}" if out else ""))
    groups: dict[tuple[str, str], list] = {}
    seats: dict[int, list] = {}
    for p in pairs:
        groups.setdefault((p[0]["deck"], p[0]["opponent"]), []).append(p)
        seats.setdefault(p[0]["seat"], []).append(p)
    return {
        "bench": {"name": ba.get("name"), "seed": ba.get("seed"), "b_name": bb.get("name")},
        "a": _side(a), "b": _side(b),
        "settings_diff": settings_diff(a, b),
        "excluded": {"decks": [{"path": d["path"], "name": d.get("name")} for d in out], "games": dropped} if out else None,
        "unpaired": {"a_only": len(set(ga) - set(gb)), "b_only": len(set(gb) - set(ga)), "decks_changed": changed},
        **_stats(pairs),
        "pairings": [{"deck": d, "deck_name": names.get(d), "opponent": o, "opponent_name": names.get(o), **_stats(ps)}
                     for (d, o), ps in groups.items()],
        "by_seat": {str(s): _stats(ps) for s, ps in sorted(seats.items())},
    }


def compare_all(subject: Path, others: list[Path], without: list[str] = ()) -> dict:
    """新的結果跟後面每一個比（例如新模型跟三個基準）。"""
    a = load_eval(subject)
    return {"schema": schemas.COMPARE, "created": dt.datetime.now().isoformat(timespec="seconds"),
            "subject": str(subject), "comparisons": [compare(a, load_eval(p), without) for p in others]}
