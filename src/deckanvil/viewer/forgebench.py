"""實測這台電腦同時開幾個 Forge 最快（設定 → 對打的「依這台電腦的配置設定…」勾了實測才跑）。

用內建的兩副測試牌組，同時 1、2、3、4、6、8 個 Forge（不超過記憶體和邏輯處理器的上限）各打一小段，
比每秒打完的步數；每多開一個 Forge，速度至少要多出「一個 Forge 單獨跑」的兩成，不到就停，建議值是之前最快的那一級。

- 比的是步數（回放的 steps）不是局數：每一級打的局不一樣多，長局短局的比例不同，照局數算會被局的長短帶著跑。
- 每個 Forge 各自從它的第一局打完算到最後一局打完（不含開 Forge、載入卡牌的時間），再把每個 Forge 的速度加起來：
  有一個 Forge 比較晚開起來時，整批的頭尾時間會把速度算低。
- 正式測之前先開一個 Forge 打幾局暖機、不算成績：剛開機或很久沒開 Forge 時，第一次要從硬碟讀 Forge 的檔案，
  實測慢三成，會讓「1 個」這一級偏慢、後面的倍數偏高。
- 某一級沒有變快時再測一次、取比較快的那次，兩次都沒有變快才停：每一級只打二十幾秒，
  剛好碰到別的程式在用 CPU 或硬碟就會偏慢（量到過 2 個比 1 個慢）。
- 測試牌組只用每個 Forge 版本都有的舊牌，不看使用者的牌組，也不用查卡牌資料。
- 回放寫在暫存資料夾，測完就刪；不會出現在結果列表。
"""

from __future__ import annotations

import datetime as dt
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..deck import parse_deck, to_dck_text
from ..forge import ForgeEnv, check_deck, forge_card_index, prepare_card_loading
from . import recorder

LEVELS = (1, 2, 3, 4, 6, 8)
GAMES_PER_FORGE = 15  # 每個 Forge 打幾局（要不少於 recorder.MIN_GAMES_PER_PROCESS，不然不會真的開那麼多個）
# 每多開一個 Forge，速度至少要多出「一個 Forge 單獨跑」的這麼多倍才算值得（3 → 4 個要多 0.2 倍，4 → 6 個要多 0.4 倍）。
# 每一級只打二十幾秒，同一台電腦重測會差一點。Ryzen 5 5600X 上以 1 個的速度當 1 倍：3 → 4 個量到多 0.3～0.6 倍，
# 4 → 6 個多 0.15～0.3 倍（每個 0.07～0.15 倍）；門檻放在這兩群中間，重測才不會一下 4 個一下 6 個。
MIN_GAIN_PER_FORGE = 0.2
SEED = 20261223  # 固定種子：每次實測打的是同樣的局

RED = """About
Name DeckAnvil 測試（紅）

Deck
4 Goblin Guide
4 Monastery Swiftspear
4 Jackal Pup
4 Raging Goblin
4 Keldon Marauders
4 Hill Giant
4 Lightning Bolt
4 Shock
4 Lava Spike
4 Volcanic Hammer
20 Mountain
"""

GREEN = """About
Name DeckAnvil 測試（綠）

Deck
4 Llanowar Elves
4 Elvish Mystic
4 Grizzly Bears
4 Kalonian Tusker
4 Garruk's Companion
4 Centaur Courser
4 Leatherback Baloth
4 Giant Growth
4 Rancor
2 Craw Wurm
22 Forest
"""
DECKS = (("deckanvil_bench_red", RED), ("deckanvil_bench_green", GREEN))


@dataclass
class Level:
    n: int  # 同時幾個 Forge
    games: int
    seconds: float  # 第一局打完到最後一局打完
    games_s: float  # 這段時間每秒打完幾局
    steps_s: float  # 這段時間每秒打完幾步（比快慢用這個）


@dataclass
class BenchJob:
    id: str
    cap: int  # 最多測到幾個
    status: str = "running"  # running／done／stopped／error
    message: str = "準備測試牌組、編譯錄製器…"
    levels: list[dict] = field(default_factory=list)
    recommended: int | None = None
    reasons: list[str] = field(default_factory=list)
    time: str = ""

    def to_json(self) -> dict:
        return asdict(self)


def levels_to_test(cap: int) -> list[int]:
    cap = max(1, cap)
    return sorted({n for n in LEVELS if n <= cap} | {cap})


def measure(n: int, games: list[tuple[float, int, int]]) -> Level:
    """games：每一局（打完的時間, 局號, 步數）。局號除以 n 的餘數是第幾個 Forge（見 recorder.split_games）。"""
    games_s = steps_s = 0.0
    for k in range(n):
        mine = sorted(g for g in games if g[1] % n == k)
        if len(mine) < 2 or mine[-1][0] <= mine[0][0]:
            raise RuntimeError(f"同時 {n} 個 Forge，第 {k + 1} 個只打完 {len(mine)} 局，量不出速度")
        seconds = mine[-1][0] - mine[0][0]
        games_s += (len(mine) - 1) / seconds
        steps_s += sum(steps for _, _, steps in mine[1:]) / seconds
    times = [t for t, _, _ in games]
    return Level(n, len(games), round(max(times) - min(times), 1), round(games_s, 2), round(steps_s, 1))


def needed(lv: Level, best: Level) -> float:
    """lv 至少要比 best 多幾倍（以 1 個 Forge 的速度當 1 倍）才算值得。"""
    return MIN_GAIN_PER_FORGE * (lv.n - best.n)


def gained(lv: Level, best: Level, base: Level) -> bool:
    """base：同時 1 個 Forge 那一級。"""
    return lv.steps_s - best.steps_s >= needed(lv, best) * base.steps_s


def pick(levels: list[Level], todo: list[int]) -> tuple[int, list[str]]:
    """建議值和理由。levels 是測完的每一級（照順序，第一級是 1 個），todo 是原本打算測的每一級。"""
    base = best = levels[0]
    reasons = []
    for lv in levels[1:]:
        if gained(lv, best, base):
            best = lv
            continue
        if lv.steps_s < best.steps_s:
            reasons.append(f"同時 {lv.n} 個比 {best.n} 個慢（{ratio(lv, best)}）")
        else:
            reasons.append(f"同時 {lv.n} 個是 1 個的 {lv.steps_s / base.steps_s:.1f} 倍，{best.n} 個是 "
                           f"{best.steps_s / base.steps_s:.1f} 倍：多開 {lv.n - best.n} 個至少要多 {needed(lv, best):.1f} 倍才划算")
        break
    else:
        if levels[-1].n == todo[-1] and len(levels) > 1:
            reasons.append(f"測到上限 {todo[-1]} 個都還在變快")
    reasons.insert(0, f"同時 {best.n} 個最划算：每秒打完 {best.games_s:g} 局"
                      + (f"，是 1 個的 {best.steps_s / base.steps_s:.1f} 倍" if best.n > 1 else ""))
    return best.n, reasons


def ratio(lv: Level, base: Level) -> str:
    return f"{lv.steps_s / base.steps_s:.2f} 倍"


def install_decks(env: ForgeEnv, cache_dir: Path, work: Path) -> tuple[list[Path], list[tuple[str, str]]]:
    """測試牌組寫成牌表（給 record_games 留副本）和 forge-user 裡的 .dck；回傳（牌表, (名稱, .dck 檔名)）。"""
    index = forge_card_index(env, cache_dir)
    deck_dir = env.deck_dir("Constructed")
    deck_dir.mkdir(parents=True, exist_ok=True)
    lists, installed = [], []
    for stem, text in DECKS:
        path = work / f"{stem}.txt"
        path.write_text(text, encoding="utf-8")
        deck = parse_deck(path)
        missing, _ = check_deck([e.name for e in deck.main], index)
        if missing:
            raise RuntimeError("這個版本的 Forge 沒有測試牌組裡的牌，沒辦法實測：" + "、".join(missing))
        (deck_dir / f"{stem}.dck").write_text(to_dck_text(deck), encoding="utf-8")
        lists.append(path)
        installed.append((deck.name, f"{stem}.dck"))
    prepare_card_loading(env, [deck_dir / f for _, f in installed], log=lambda *a, **k: None)
    return lists, installed


def run_job(job: BenchJob, env: ForgeEnv, *, cache_dir: Path, cancel: threading.Event,
            record=None, games_per_forge: int = GAMES_PER_FORGE) -> None:
    """在背景執行緒跑，進度和結果寫在 job 上。record：代替 recorder.record_games（測試用）。"""
    record = record or recorder.record_games
    work = Path(tempfile.mkdtemp(prefix="deckanvil-bench-"))
    try:
        lists, installed = install_decks(env, cache_dir, work)
        todo = levels_to_test(job.cap)
        done: list[Level] = []

        def play(n: int, games_each: int, tag: str) -> list[tuple[float, int, int]]:
            games: list[tuple[float, int, int]] = []
            out = work / tag
            record(env, lists[0], lists[1], games=n * games_each, db=None, out_dir=out, seed=SEED,
                   cache_dir=cache_dir, parallel=n, cancel=cancel, forge_decks=(installed[0], installed[1]),
                   on_game=lambda g: games.append((time.monotonic(), g.index, g.steps)))
            shutil.rmtree(out, ignore_errors=True)
            return games

        job.message = "暖機：先開一個 Forge 打幾局…"
        play(1, recorder.MIN_GAMES_PER_PROCESS, "warmup")
        for n in todo:
            if cancel.is_set():
                break
            job.message = f"同時 {n} 個 Forge…"
            games = play(n, games_per_forge, f"n{n}")
            if cancel.is_set():
                break
            lv = measure(n, games)
            best = max(done, key=lambda x: x.steps_s) if done else None
            if best and not gained(lv, best, done[0]):  # 可能只是剛好被別的程式拖慢：再測一次，取比較快的
                job.levels.append(asdict(lv))
                job.message = f"同時 {n} 個 Forge（沒有變快，再測一次確認）…"
                games = play(n, games_per_forge, f"n{n}-again")
                if cancel.is_set():
                    break
                lv = max(lv, measure(n, games), key=lambda x: x.steps_s)
                job.levels.pop()
            done.append(lv)
            job.levels.append(asdict(lv))
            if best and not gained(lv, best, done[0]):
                break
        if cancel.is_set():
            job.status, job.message = "stopped", "已停止，沒有改設定"
            return
        job.recommended, job.reasons = pick(done, todo)
        job.time = dt.datetime.now().isoformat(timespec="seconds")
        job.status, job.message = "done", "完成"
    except Exception as e:  # noqa: BLE001 — 錯誤要回報給網頁
        job.status, job.message = "error", str(e) or type(e).__name__
    finally:
        shutil.rmtree(work, ignore_errors=True)
        for stem, _ in DECKS:
            (env.deck_dir("Constructed") / f"{stem}.dck").unlink(missing_ok=True)
