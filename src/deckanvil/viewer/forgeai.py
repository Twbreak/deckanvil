"""Forge AI 的難度和風格，兩個可以任意搭配。

- 風格：Forge 的 AI 設定檔（res/ai/*.ai），決定進攻、換生物、反擊、留招這些傾向。
- 難度：出手前先試算（Flat Monte Carlo）多少，由 DeckAnvil 定義（LEVELS）。「快速」不試算。

Forge 把兩種設定寫在同一個 .ai 檔，所以會試算的組合要先合併成一份設定檔（profile_dir），
錄製器用 --ai-dir 請 Forge 改從那個資料夾載入，不動 Forge 自己的檔案。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..forge import ForgeEnv
from .runs import FORGE_AI

DEFAULT_STYLE = "Default"
FAST = "Fast"

# 風格的中文名稱，也是選單的順序；不在這裡的照檔名排在後面
STYLE_LABELS = {"Default": "預設", "Cautious": "謹慎", "Reckless": "莽撞", "Experimental": "實驗"}
# Forge 的這兩個檔跟 Default 幾乎只差試算的量，是難度不是風格，不列進風格選單
LEVEL_FILES = {"Hard", "Hardest"}

# 會試算的難度都打開：往後看對手一回合、試更多種打法、攻擊也試算。Forge 的「max」本來就會強制打開，
# 一般模式照設定檔，而 Default.ai 沒開：那樣試算比不試算還弱（同牌內戰 1000 局，對快速只贏 46.3%）
DEEP: dict[str, int | str] = {
    "FLAT_MC_OPPONENT_LOOKAHEAD": 50, "FLAT_MC_BROAD_DISCOVERY": "true", "FLAT_MC_ATTACK": "true",
}
# 算得多深：一定照難度。其他的鍵（風險、保留法術力…）風格自己有主張時照風格
AMOUNT_KEYS = {
    *DEEP,
    "FLAT_MC_MAX_CANDIDATES", "FLAT_MC_ROLLOUTS_PER_CANDIDATE", "FLAT_MC_MAX_PLAYOUT_PLAYS",
    "FLAT_MC_COMBO_PLAYOUT_PLAYS", "FLAT_MC_DECISION_BUDGET_MS", "FLAT_MC_TURN_BUDGET_MS", "FLAT_MC_EXTRA_ROUNDS",
}


@dataclass(frozen=True)
class Level:
    label: str
    search: str | None = None  # None 不試算；"on" 照設定檔的量試算；"max" 用 Forge 最強的設定
    seconds: tuple[int, int] = (0, 0)  # 每有一方用這個難度，一局多花幾秒
    props: dict[str, int | str] = field(default_factory=dict)  # 合併進設定檔的鍵（見 merge）


# 2026-12-23 實測（Forge 2.0.16、M4、同牌內戰換邊、對手是快速）：普通 186/300 = 62%、困難 202/300 = 67%、
# 最難 77/120 = 64%。都比快速強，彼此的差別在誤差範圍內。seconds 是三副牌各自的平均多花的時間，取整數
LEVELS: dict[str, Level] = {
    FAST: Level("快速"),
    "Normal": Level("普通", "on", (2, 10), {
        **DEEP,
        "FLAT_MC_MAX_CANDIDATES": 5, "FLAT_MC_ROLLOUTS_PER_CANDIDATE": 4, "FLAT_MC_EXTRA_ROUNDS": 2,
        "FLAT_MC_MAX_PLAYOUT_PLAYS": 6, "FLAT_MC_COMBO_PLAYOUT_PLAYS": 14,
        "FLAT_MC_DECISION_BUDGET_MS": 450, "FLAT_MC_TURN_BUDGET_MS": 2000,
    }),
    # 下面兩個的數字（DEEP 以外）是 Forge 2.0.16 的 Hard.ai、Hardest.ai 跟 Default.ai 不一樣的地方
    "Hard": Level("困難", "on", (3, 15), {
        **DEEP,
        "FLAT_MC_MAX_CANDIDATES": 6, "FLAT_MC_ROLLOUTS_PER_CANDIDATE": 5, "FLAT_MC_EXTRA_ROUNDS": 3,
        "FLAT_MC_MAX_PLAYOUT_PLAYS": 8, "FLAT_MC_COMBO_PLAYOUT_PLAYS": 16,
        "FLAT_MC_DECISION_BUDGET_MS": 800, "FLAT_MC_TURN_BUDGET_MS": 3500,
        "FLAT_MC_HEURISTIC_BONUS": 70, "FLAT_MC_HOLD_MANA_WEIGHT": 110, "FLAT_MC_RISK_WEIGHT": 120,
        "AI_IN_DANGER_THRESHOLD": 5, "AI_IN_DANGER_MAX_THRESHOLD": 5,
    }),
    "Hardest": Level("最難", "max", (5, 20), {
        **DEEP,
        "FLAT_MC_MAX_CANDIDATES": 7, "FLAT_MC_ROLLOUTS_PER_CANDIDATE": 6, "FLAT_MC_EXTRA_ROUNDS": 4,
        "FLAT_MC_MAX_PLAYOUT_PLAYS": 10, "FLAT_MC_COMBO_PLAYOUT_PLAYS": 20,
        "FLAT_MC_DECISION_BUDGET_MS": 1500, "FLAT_MC_TURN_BUDGET_MS": 6000,
        "FLAT_MC_HEURISTIC_BONUS": 60, "FLAT_MC_HOLD_MANA_WEIGHT": 120, "FLAT_MC_RISK_WEIGHT": 140,
        "AI_IN_DANGER_THRESHOLD": 6, "AI_IN_DANGER_MAX_THRESHOLD": 6,
    }),
}


@dataclass(frozen=True)
class ForgeAi:
    """一個座位的 Forge AI 怎麼打。預設（快速、預設風格）就是原本的 Forge AI。"""

    level: str = FAST
    style: str = DEFAULT_STYLE

    @property
    def search(self) -> str | None:
        return LEVELS[self.level].search

    @property
    def profile(self) -> str:
        """Forge 要用的設定檔名稱：不試算時就是風格本身，會試算的是合併好的那一份。"""
        return f"{self.style}@{self.level}" if self.search else self.style

    @property
    def label(self) -> str:
        """run.json 的駕駛名稱：「Forge AI」「Forge AI・最難」「Forge AI・快速・莽撞」。

        只選風格時也寫出「快速」：以前的「Forge AI・莽撞」是有試算的。"""
        if self == PLAIN:
            return FORGE_AI
        style = [] if self.style == DEFAULT_STYLE else [style_label(self.style)]
        return "・".join([FORGE_AI, LEVELS[self.level].label, *style])


PLAIN = ForgeAi()


def parse(text: str) -> ForgeAi:
    """任務檔的寫法：「難度」或「難度:風格」，例如 Hardest、Hard:Reckless。

    只寫風格的是難度和風格分開之前的寫法，那時選哪一個都用最強的試算，照舊。不檢查有沒有這個難度和風格（見 problem）。"""
    level, _, style = text.partition(":")
    if not style and level not in LEVELS and level in STYLE_LABELS:
        return ForgeAi("Hardest", level)
    return ForgeAi(level, style or DEFAULT_STYLE)


def style_label(style: str) -> str:
    return STYLE_LABELS.get(style, style)


def _files(env: ForgeEnv) -> dict[str, Path]:
    try:
        return {p.stem: p for p in sorted((env.forge_dir / "res" / "ai").glob("*.ai")) if p.is_file()}
    except OSError:
        return {}


def styles(env: ForgeEnv) -> list[str]:
    """Forge 有哪些風格。找不到 Forge 時只有預設。"""
    names = set(_files(env)) - LEVEL_FILES
    if not names:
        return [DEFAULT_STYLE]
    known = [n for n in STYLE_LABELS if n in names]
    return known + sorted(names - set(known))


def options(env: ForgeEnv) -> dict:
    """對打頁和店家賽的難度、風格選單。"""
    return {"levels": [{"id": k, "label": v.label, "seconds": list(v.seconds)} for k, v in LEVELS.items()],
            "styles": [{"id": s, "label": style_label(s)} for s in styles(env)]}


# 試算有時間上限，電腦忙的時候同一局重打會算得比較淺、選得不一樣。重打分歧時改用時間放寬 RELAX 倍的設定檔再試一次
RELAX = 10
RELAXED = "+"  # 放寬的設定檔名稱：原本的名稱加這個字
TIME_KEYS = ("FLAT_MC_DECISION_BUDGET_MS", "FLAT_MC_TURN_BUDGET_MS")


def problem(env: ForgeEnv, ai: ForgeAi) -> str | None:
    """這個組合不能用的原因；可以用是 None。"""
    if ai.level not in LEVELS:
        return f"沒有「{ai.level}」這個難度"
    if ai.style not in styles(env):
        return f"Forge 沒有「{ai.style}」這個風格"
    return None


def read_props(text: str) -> dict[str, str]:
    """.ai 檔的內容：一行一個「鍵=值」，# 開頭是註解。"""
    pairs = (line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))
    return {k.strip(): v.strip() for k, v in pairs}


def merge(style: dict[str, str], level: Level, default: dict[str, str], known: set[str]) -> dict[str, str]:
    """風格加上難度的設定。

    算得多深照難度；兩邊都管的鍵（風險、保留法術力、生命危險的門檻），風格跟 Forge 的預設不一樣時照風格。
    known 是這一版 Forge 認得的鍵：寫了不認得的，Forge 會整個開不起來。"""
    out = dict(style)
    for key, value in level.props.items():
        if key in known and (key in AMOUNT_KEYS or style.get(key) == default.get(key)):
            out[key] = str(value)
    return out


def profile_dir(env: ForgeEnv, cache_dir: Path) -> Path:
    """合併好的設定檔資料夾，給錄製器的 --ai-dir。

    裡面有 Forge 原本的每一個設定檔（--ai-dir 會取代整個 res/ai），加上每種風格 × 每個會試算的難度。
    內容只跟 Forge 的檔案和 LEVELS 有關，資料夾名稱是它們的雜湊，所以做好就能一直用。"""
    texts = {name: p.read_text(encoding="utf-8", errors="replace") for name, p in _files(env).items()}
    levels = {k: v for k, v in LEVELS.items() if v.search}
    key = json.dumps([texts, {k: v.props for k, v in levels.items()}, sorted(AMOUNT_KEYS), RELAX], sort_keys=True)
    out = cache_dir / "forge-ai" / hashlib.sha1(key.encode()).hexdigest()[:12]
    if out.is_dir():
        return out
    props = {name: read_props(text) for name, text in texts.items()}
    known = {k for p in props.values() for k in p}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="tmp-", dir=out.parent))
    try:
        for name, text in texts.items():
            (tmp / f"{name}.ai").write_text(text, encoding="utf-8")
        for style in styles(env):
            for level_id, level in levels.items():
                merged = merge(props.get(style, {}), level, props.get(DEFAULT_STYLE, {}), known)
                relaxed = {**merged, **{k: str(int(merged[k]) * RELAX) for k in TIME_KEYS if k in merged}}
                for suffix, props_out in (("", merged), (RELAXED, relaxed)):
                    (tmp / f"{ForgeAi(level_id, style).profile}{suffix}.ai").write_text(
                        "".join(f"{k}={v}\n" for k, v in props_out.items()), encoding="utf-8")
        os.replace(tmp, out)
        for old in out.parent.iterdir():  # 換了 Forge 版本，以前合併的用不到了
            if old != out and not old.name.startswith("tmp-"):
                shutil.rmtree(old, ignore_errors=True)
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
        if not out.is_dir():  # 別的執行緒剛好先做好就用它的
            raise
    return out


def java_args(env: ForgeEnv, cache_dir: Path, seats: dict[int, ForgeAi] | None) -> list[str]:
    """錄製器、人機對打的參數。沒有列到的座位是原本的 Forge AI，指令跟以前一樣。"""
    seats = seats or {}
    out = dir_args(env, cache_dir) if any(ai.search for ai in seats.values()) else []
    for seat, ai in sorted(seats.items()):
        out += ["--ai", f"{seat}={ai.profile}"]
        if ai.search:
            out += ["--search", f"{seat}={ai.search}"]
    return out


def replay_job(env: ForgeEnv, cache_dir: Path, seats: dict[int, ForgeAi] | None) -> dict | None:
    """重打一局時給 BranchRunner 的 ai 欄位，內容跟 java_args 一樣。都是原本的 Forge AI 時是 None。

    retry_profiles 是分歧後再試一次要換上的設定檔（見 RELAX），BranchRunner 不讀這一欄。"""
    seats = dict(sorted((seats or {}).items()))
    if not seats:
        return None
    search = {str(s): ai.search for s, ai in seats.items() if ai.search}
    return {**({"dir": str(profile_dir(env, cache_dir).resolve())} if search else {}),
            "profiles": {str(s): ai.profile for s, ai in seats.items()}, "search": search,
            "retry_profiles": {str(s): ai.profile + (RELAXED if ai.search else "") for s, ai in seats.items()}}


def dir_args(env: ForgeEnv, cache_dir: Path) -> list[str]:
    return ["--ai-dir", str(profile_dir(env, cache_dir).resolve())]


def run_meta(seats: dict[int, ForgeAi] | None) -> dict:
    """run.json 的 forge_levels（會試算的座位 → 難度）和 forge_styles（選了難度或風格的座位 → 風格）。"""
    seats = dict(sorted((seats or {}).items()))
    return {"forge_levels": {str(s): ai.level for s, ai in seats.items() if ai.search} or None,
            "forge_styles": {str(s): ai.style for s, ai in seats.items()} or None}
