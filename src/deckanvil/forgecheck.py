"""Forge 健康檢查（deckanvil forge-check）：這份 Forge 跟 DeckAnvil 搭不搭得起來，壞了該找誰修。

forge-update 換上新版之前會跑同一套檢查（全部通過才換）；平常也可以隨時跑。每次都寫一份報告到
data/forge-check/，失敗時報告裡有出錯的那一步、錯誤輸出，以及該找誰修：

- 環境（env）：Java／JDK、網路、檔案被鎖住……這台電腦自己能修。
- Forge（forge）：Forge 本身打不起來或卡牌資料不完整，先換回舊版，再向 Forge 回報。
- DeckAnvil（deckanvil）：Forge 改了內部 API 或 log 格式，錄製器、LLM 駕駛、log 解析要跟著改。

每一步都是真的跑一次（不是看版本號猜），所以要一兩分鐘：每個 Forge 行程光啟動就要 10 秒以上。
"""

from __future__ import annotations

import datetime as dt
import json
import platform
import re
import subprocess
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .programs import command
from .forge import (ForgeEnv, _install_deck, check_deck, custom_card_index, forge_card_index, forge_fingerprint,
                    prepare_card_loading, run_chunk, unsupported_cards)
from .home import EXAMPLES
from .scryfall import CardDB

Log = Callable[[str], None]
REPORT_DIR = Path("data/forge-check")
MIN_CARDS = 10_000  # 正式版有 3 萬多張；少於這個數字就是卡片腳本沒解壓縮完整
FORGE_ISSUES = "https://github.com/Card-Forge/forge/issues"
# 延遲載入卡片腳本出問題時的暫時解法（見 forge.prepare_card_loading）
LAZY_HINT = "這次是只載入用到的卡片腳本；可以加 --no-lazy-cards 改回完整載入再試一次，那樣能過就是延遲載入的問題"
# 用套件裡的範例牌組：使用者刪掉 decks/ 裡的範例也照樣能試打
SMOKE_DECKS = (EXAMPLES / "example-mono-red.txt", EXAMPLES / "example-azorius-control.txt")

BLAME = {
    "env": "這台電腦的環境",
    "forge": "Forge 本身",
    "deckanvil": "DeckAnvil（要跟著新版 Forge 修改）",
}


class CheckFailed(Exception):
    """某一步失敗：blame 是該找誰修，log 是要附在報告裡的輸出。"""

    def __init__(self, message: str, blame: str, log: str = ""):
        super().__init__(message)
        self.blame = blame
        self.log = log


class Skipped(Exception):
    pass


@dataclass
class Step:
    key: str
    title: str
    status: str = "pending"  # ok／fail／skip
    seconds: float = 0.0
    detail: str = ""
    blame: str | None = None
    log: str = ""


@dataclass
class CheckReport:
    forge_dir: str
    started: str
    forge_version: str = ""
    channel: str = ""
    slim: bool | None = None  # 精簡版（forgeupdate.SLIM_SKIP）；不是用 forge-update 裝的不知道
    fingerprint: str = ""
    java: str = ""
    javac: str = ""
    system: str = ""
    deckanvil: str = ""
    staging: bool = False  # forge-update 換上去之前檢查的新版（還沒換上去）
    steps: list[Step] = field(default_factory=list)
    path: Path | None = None  # 寫出去的報告

    @property
    def ok(self) -> bool:
        return all(s.status != "fail" for s in self.steps)

    @property
    def failed(self) -> list[Step]:
        return [s for s in self.steps if s.status == "fail"]

    def to_json(self) -> dict:
        d = asdict(self)
        d["path"] = str(self.path) if self.path else None
        d["ok"] = self.ok
        return d

    def markdown(self) -> str:
        mark = {"ok": "✅ 通過", "fail": "❌ 失敗", "skip": "⏭ 略過", "pending": "… 沒跑到"}
        lines = [
            f"# Forge 健康檢查：{'全部通過' if self.ok else '有問題'}",
            "",
            f"- 時間：{self.started}",
            f"- Forge：{self.forge_version or '（讀不到）'}（{self.channel or '?'}{'，精簡版' if self.slim else ''}），{self.forge_dir}"
            + ("（forge-update 下載的新版，還沒換上去）" if self.staging else ""),
            f"- Forge 指紋：{self.fingerprint or '（讀不到）'}",
            f"- Java：{self.java or '（找不到）'}",
            f"- javac：{self.javac or '（找不到）'}",
            f"- 系統：{self.system}",
            f"- DeckAnvil：{self.deckanvil or '（不是 git checkout）'}",
            "",
            "| 步驟 | 結果 | 秒數 | 說明 |",
            "|---|---|---:|---|",
        ]
        for s in self.steps:
            detail = s.detail.replace("\n", " ").replace("|", "\\|")
            lines.append(f"| {s.title} | {mark.get(s.status, s.status)} | {s.seconds:.1f} | {detail} |")
        if self.failed:
            lines += ["", "## 該找誰修", ""]
            blames = dict.fromkeys(s.blame or "deckanvil" for s in self.failed)
            for b in blames:
                lines.append(f"- **{BLAME[b]}**：" + advice(b, self.channel, self.staging))
            lines += ["", "## 錯誤輸出", ""]
            for s in self.failed:
                lines += [f"### {s.title}", "", s.detail, ""]
                if s.log:
                    lines += ["```", s.log.rstrip(), "```", ""]
        return "\n".join(lines).rstrip() + "\n"


def advice(blame: str, channel: str, staging: bool = False) -> str:
    # forge-update 檢查沒過就不會換上去：目前的 Forge 照常可以用，不用換回舊版
    back = "新版沒有換上去，目前的 Forge 照常可以用。" if staging else "先用 deckanvil forge-update --rollback 換回上一版。"
    if blame == "env":
        return "照錯誤訊息修好這台電腦的設定（例如安裝 JDK 17 以上、連上網路、關掉正在跑的對打）後再跑一次 deckanvil forge-check。"
    if blame == "forge":
        extra = "每日快照本來就可能有問題，可以等明天的快照，或用 deckanvil forge-update --force 換回正式版。" \
            if channel == "snapshot" else ""
        return (back + extra
                + f"確定是 Forge 的問題的話，到 {FORGE_ISSUES} 回報，附上下面的錯誤輸出和 Forge 版本。")
    return ("新版 Forge 改了 DeckAnvil 用到的東西。" + back
            + "把這份報告交給 Claude Code（或開發者），說「forge-check 失敗，請修」，"
            "需要改的通常是 src/deckanvil/java/forge-events/ReplayRecorder.java、src/deckanvil/java/agent-pilot/ 或 src/deckanvil/forgelog.py。")


def _tail(text: str, n: int = 4000) -> str:
    return text if len(text) <= n else "…（前面省略）\n" + text[-n:]


def _version_line(cmd: list[str]) -> str:
    try:
        proc = subprocess.run(command(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    out = (proc.stderr or proc.stdout).strip().splitlines()
    return out[0] if out else ""


def _java_major(line: str) -> int | None:
    m = re.search(r'version "(\d+)(?:\.(\d+))?', line) or re.search(r"\b(\d+)(?:\.\d+)+", line)
    if not m:
        return None
    major = int(m.group(1))
    return int(m.group(2)) if major == 1 and m.lastindex and m.group(2) else major  # 1.8 → 8


def _git_rev() -> str:
    try:
        root = Path(__file__).resolve().parents[2]
        proc = subprocess.run(command(["git", "-C", str(root), "log", "-1", "--format=%h %cs %s"]), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=10)
        if proc.returncode != 0:
            return ""
        dirty = subprocess.run(command(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"]),
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        return proc.stdout.strip() + ("（有還沒 commit 的修改）" if dirty.stdout.strip() else "")
    except (OSError, subprocess.TimeoutExpired):
        return ""


def run_checks(env: ForgeEnv, *, cache_dir: Path = Path("data/cache"), db: CardDB | None = None,
               decks: tuple[Path, Path] | None = SMOKE_DECKS, games: bool = True, log: Log = print,
               report_dir: Path | None = REPORT_DIR, label: str = "", staging: bool = False) -> CheckReport:
    """跑完整套檢查。games=False 只檢查安裝、索引和編譯，不試打。report_dir 是 None 就不寫檔。

    失敗的步驟不會讓後面的步驟一起停：彼此不依賴的照跑，報告才看得出是哪一段壞了
    （例如 Forge sim 正常、錄製器失敗 → 是 DeckAnvil 要改；兩個都失敗 → 多半是 Forge 本身）。"""
    from .forgeupdate import installed
    from .viewer import recorder

    report = CheckReport(forge_dir=str(env.forge_dir), started=dt.datetime.now().isoformat(timespec="seconds"),
                         system=f"{platform.platform()}，Python {sys.version.split()[0]}", deckanvil=_git_rev(),
                         staging=staging)
    state: dict = {}

    def step(key: str, title: str, fn: Callable[[Step], str | None], needs: tuple[str, ...] = ()) -> None:
        s = Step(key, title)
        report.steps.append(s)
        blocked = [n for n in needs if state.get(n) is not True]
        if blocked:
            s.status = "skip"
            s.detail = "前面的步驟沒通過，跳過：" + "、".join(next(x.title for x in report.steps if x.key == n)
                                                     for n in blocked)
            log(f"  ⏭ {title}：跳過")
            return
        log(f"  … {title}")
        t0 = time.perf_counter()
        try:
            s.detail = fn(s) or ""
            s.status = "ok"
            state[key] = True
        except Skipped as e:
            s.status, s.detail = "skip", str(e)
        except CheckFailed as e:
            s.status, s.detail, s.blame, s.log = "fail", str(e), e.blame, e.log
        except Exception as e:  # noqa: BLE001 — 沒預料到的錯誤也要寫進報告，不能讓檢查本身當掉
            s.status, s.detail, s.blame = "fail", f"{type(e).__name__}: {e}", "deckanvil"
            s.log = _tail(traceback.format_exc())
        s.seconds = time.perf_counter() - t0
        state.setdefault(key, False)
        icon = {"ok": "✅", "fail": "❌", "skip": "⏭"}[s.status]
        log(f"  {icon} {title}" + (f"：{s.detail}" if s.detail and s.status != "ok" else
                                    f"（{s.detail}）" if s.detail else ""))

    def check_install(s: Step) -> str:
        try:
            jar = env.jar
        except FileNotFoundError as e:
            raise CheckFailed(f"{e}（還沒裝的話執行 deckanvil forge-update）", "env") from None
        inst = installed(env.forge_dir)
        report.forge_version = inst.version if inst else jar.name
        report.channel = inst.channel if inst else ""
        report.slim = inst.slim if inst else None
        report.fingerprint = forge_fingerprint(env)
        # 設定檔已經指到這份 forge-user 就不動它（平常跑 forge-check 不該改到 Forge 資料夾裡的東西）
        try:
            if env.ensure_profile():
                return f"{jar.name}（已寫入 forge.profile.properties）"
        except OSError as e:
            raise CheckFailed(f"寫不進 forge.profile.properties：{e}", "env") from None
        return jar.name

    def check_java(s: Step) -> str:
        report.java = _version_line([env.java, "-version"])
        major = _java_major(report.java)
        if not report.java:
            raise CheckFailed(f"找不到 Java（{env.java}），Forge 需要 Java 17 以上", "env")
        if major is not None and major < 17:
            raise CheckFailed(f"Java 版本太舊（{report.java}），Forge 需要 17 以上", "env")
        try:
            javac = recorder._javac(env)
        except FileNotFoundError:
            state["javac"] = False
            return report.java + "；找不到 javac，錄製器和 LLM 駕駛的檢查會跳過（需要 JDK，只有 JRE 不夠）"
        report.javac = _version_line([javac, "-version"])
        state["javac"] = True
        return report.java

    def check_index(s: Step) -> str:
        try:
            index = forge_card_index(env, cache_dir)
        except FileNotFoundError as e:
            raise CheckFailed(str(e), "forge") from None
        custom = custom_card_index(env)
        if len(index) - len(custom) < MIN_CARDS:
            raise CheckFailed(f"卡牌腳本只有 {len(index):,} 張，Forge 的 res/cardsfolder 可能不完整", "forge")
        state["index_data"] = index
        return f"{len(index):,} 張" + (f"，其中自己寫的 {len(custom)} 張" if custom else "")

    def check_compile(s: Step) -> str:
        if not state.get("javac"):
            raise Skipped("找不到 javac")
        try:
            state["classes"] = recorder.build_recorder(env, cache_dir / "forge-events")
            recorder.build_play(env, cache_dir / "forge-play")
        except RuntimeError as e:
            raise CheckFailed("錄製器（java/forge-events）、LLM 駕駛（java/agent-pilot）或人機對打（java/human-play）編譯不過：Forge 的內部 API 改了",
                              "deckanvil", _tail(str(e))) from None
        return "java/forge-events、java/agent-pilot、java/human-play"

    def check_decks(s: Step) -> str:
        if not decks:
            raise Skipped("沒有指定試打用的牌組")
        missing = [str(p) for p in decks if not p.exists()]
        if missing:
            raise Skipped("找不到試打用的牌組：" + "、".join(missing))
        card_db = db or CardDB(cache_dir / "cards.json")
        state["db"] = card_db
        env.deck_dir("Constructed").mkdir(parents=True, exist_ok=True)  # 設定檔還在但 forge-user 被刪掉
        used: set[str] = set()
        out = []
        for p in decks:
            try:
                out.append(_install_deck(p, env, "Constructed", card_db, used, state["index_data"]))
            except ValueError as e:  # Forge 沒有範例牌組裡的牌
                raise CheckFailed(str(e), "forge") from None
            except OSError as e:
                raise CheckFailed(f"查 Scryfall 卡牌資料失敗（要連網路）：{e}", "env") from None
        state["dck"] = out
        return "、".join(p.name for p in decks)

    def check_sim(s: Step) -> str:
        from .forgelog import parse_log

        (name_a, file_a), (name_b, file_b) = state["dck"]
        lazy = prepare_card_loading(env, [env.deck_dir("Constructed") / f for f in (file_a, file_b)], log=log)
        with tempfile.TemporaryDirectory(prefix="deckanvil-check-") as tmp:
            log_path = Path(tmp) / "sim.log"
            t = run_chunk(env, file_a, file_b, (name_a, name_b), 1, "Constructed", False, log_path, 300)
            text = log_path.read_text(encoding="utf-8", errors="replace")
            if t.decided + t.draws < 1:
                raise CheckFailed("Forge sim 打不完一局（deckanvil forge-sim 用的就是這個）", "forge", _tail(text))
            missing = unsupported_cards(text)
            if missing:  # 試打的牌組都是一般的牌：找不到就是 Forge 讀卡片腳本出了問題
                raise CheckFailed(f"Forge 找不到牌組裡的牌：{'、'.join(missing)}"
                                  + (f"（{LAZY_HINT}）" if lazy else ""), "forge", _tail(text))
            try:  # forge-sim 的對局分析靠解析這份 log：Forge 改了 log 格式就會讀不出東西
                parsed = parse_log(log_path, [env.deck_dir("Constructed")])
            except Exception as e:  # noqa: BLE001
                raise CheckFailed(f"讀不懂 Forge 的對局 log（src/deckanvil/forgelog.py）：{type(e).__name__}: {e}",
                                  "deckanvil", _tail(text)) from None
            games = parsed.games
            if len(games) != 1 or not all(parsed.players) or games[0].rounds < 1:
                raise CheckFailed("讀不懂 Forge 的對局 log（src/deckanvil/forgelog.py）："
                                  f"解析出 {len(games)} 局、玩家 {parsed.players}、"
                                  f"{games[0].rounds if games else 0} 輪", "deckanvil", _tail(text))
        g = games[0]
        return (f"{g.rounds} 輪，" + ("平手" if g.winner is None else f"{parsed.players[g.winner - 1]} 贏")
                + ("；只載入用到的卡片腳本" if lazy else "；完整載入卡片腳本"))

    def _record(agents: dict | None, out: Path) -> recorder.RecordRun:
        mine, opponent = decks
        return recorder.record_games(env, mine, opponent, games=1, db=state["db"], out_dir=out, seed=1, timeout=300,
                                     cache_dir=cache_dir, agents=agents,
                                     pilots={0: "forge-check"} if agents else None)

    def check_record(s: Step) -> str:
        from .replaylog import read_game_text

        with tempfile.TemporaryDirectory(prefix="deckanvil-check-") as tmp:
            out = Path(tmp) / "replay"
            try:
                run = _record(None, out)
            except RuntimeError as e:
                raise CheckFailed(f"錄製器打不完一局：{e}", "deckanvil", _recorder_log(out)) from None
            if len(run.games) != 1:
                raise CheckFailed(f"錄製器應該錄到 1 局，實際 {len(run.games)} 局", "deckanvil", _recorder_log(out))
            if run.missing_cards:
                raise CheckFailed(f"Forge 找不到牌組裡的牌：{'、'.join(run.missing_cards)}"
                                  + (f"（{LAZY_HINT}）" if env.lazy_cards else ""), "forge", _recorder_log(out))
            g = run.games[0]
            text = read_game_text(out / "games" / g.file)
            if g.steps < 10 or text is None:
                raise CheckFailed(f"回放內容不對：{g.steps} 步，文字 log {'讀不出來' if text is None else '正常'}",
                                  "deckanvil", _recorder_log(out))
        return f"{g.turns} 回合、{g.steps} 步"

    def check_pilot(s: Step) -> str:
        from .pilot import records
        from .pilot.backends import ForgeBackend
        from .pilot.settings import stop_points

        backend = ForgeBackend()
        backend.stops = stop_points("full")  # 每次拿到優先權都問：資訊邊界檢查看得到最多盤面
        with tempfile.TemporaryDirectory(prefix="deckanvil-check-") as tmp:
            out = Path(tmp) / "pilot"
            try:
                run = _record({0: backend}, out)
            except RuntimeError as e:
                raise CheckFailed(f"LLM 駕駛的流程打不完一局：{e}", "deckanvil", _recorder_log(out)) from None
            decisions = out / "decisions.jsonl"
            n = sum(1 for _ in decisions.open(encoding="utf-8")) if decisions.exists() else 0
            if len(run.games) != 1 or run.warning or n == 0:
                raise CheckFailed(f"LLM 駕駛的流程不對：{len(run.games)} 局、{n} 個決策"
                                  + (f"、{run.warning}" if run.warning else ""), "deckanvil", _recorder_log(out))
            train = records.record_path(out, run.games[0].index)
            if not train.exists():
                raise CheckFailed(f"LLM 駕駛沒有寫出訓練檔 {train.name}", "deckanvil", _recorder_log(out))
            # 拿回放（全知）對照每個決策看到的盤面：對手沒公開的手牌不能出現（Java 端 StateBuilder 要過濾）
            leaks = records.find_leaks(out)
            if leaks:
                shown = "；".join(f"決策 {x['id']} 的 {x['where']} 有 {x['card']}" for x in leaks[:5])
                raise CheckFailed(f"LLM 駕駛看到了對手沒公開的手牌（{len(leaks)} 處）：{shown}", "deckanvil")
        return f"{n} 個決策（不呼叫 LLM，全部交給 Forge AI），訓練檔沒有洩漏對手的手牌"

    def check_tourney_pilot(s: Step) -> str:
        """店家賽的 --serve 模式：一場三戰兩勝、開換備牌，座位 0 是 LLM 駕駛（不呼叫 LLM）。
        同一組 LobbyPlayer 要連打好幾局，每局都要經過 bridge（AgentSeats 的座位清單、hello、game_over）。"""
        import queue
        import gzip

        from .pilot import records
        from .pilot.backends import ForgeBackend
        from .pilot.bridge import PilotBridge
        from .pilot.settings import stop_points
        from .viewer.tourneyrun import ForgePool, MatchJob

        dck = tuple((env.deck_dir("Constructed") / f).resolve() for _, f in state["dck"])
        prepare_card_loading(env, list(dck), log=log)

        def open_bridge(job: MatchJob) -> PilotBridge:
            backend = ForgeBackend()
            backend.stops = stop_points("standard")
            bridge = PilotBridge({0: backend}, job.out_dir)
            bridge.start()
            return bridge

        with tempfile.TemporaryDirectory(prefix="deckanvil-check-") as tmp:
            out = Path(tmp) / "match"
            (out / "games").mkdir(parents=True)
            profile = {"id": "forge-check", "name": "forge-check", "backend": "forge", "model": None}
            job = MatchJob(0, "r1-m01", "forge-check", dck, out, 1, 3, -1, True, pilots=(profile, None))
            inbox: queue.Queue = queue.Queue()
            pool = ForgePool(env, state["classes"], 1, inbox, 300, open_bridge=open_bridge)
            output: list[str] = []
            games: list[dict] = []
            match = None
            deadline = time.monotonic() + 900
            try:
                pool.submit(job, (0,))
                while match is None and time.monotonic() < deadline:
                    try:
                        kind, _, data = inbox.get(timeout=1)
                    except queue.Empty:
                        if not any(t.is_alive() for t in pool.threads):  # 工作執行緒自己當掉了，不必等到逾時
                            raise CheckFailed("店家賽的 Forge 行程池停了", "deckanvil", _tail("\n".join(output)))
                        continue
                    if kind == "output":
                        output.append(data)
                    elif kind == "game":
                        games.append(data)
                    elif kind == "match":
                        match = data
                        job.handled.set()
                    elif kind in ("fatal", "retry"):
                        raise CheckFailed(f"店家賽的 Forge 行程出錯：{data}", "deckanvil", _tail("\n".join(output)))
            finally:
                pool.close()
            log_text = _tail("\n".join(output))
            if match is None:
                raise CheckFailed("店家賽的 LLM 座位 15 分鐘還打不完一場", "deckanvil", log_text)
            if match.get("error"):
                raise CheckFailed(f"店家賽的 LLM 座位打不完一場：{match['error']}", "deckanvil", log_text)
            decisions = out / "decisions.jsonl"
            lines = [json.loads(x) for x in decisions.open(encoding="utf-8")] if decisions.exists() else []
            played = sorted(g["index"] for g in games)
            asked = sorted({x["game"] for x in lines})
            if len(played) < 2 or asked != played:
                raise CheckFailed(f"店家賽的 LLM 座位不對：打了 {len(played)} 局，有決策的是第 {asked} 局"
                                  "（每一局都要經過 bridge）", "deckanvil", log_text)
            missing = [g for g in played if not records.record_path(out, g).exists()]
            if missing:
                raise CheckFailed(f"店家賽的 LLM 座位沒有寫出第 {missing} 局的訓練檔", "deckanvil", log_text)
            with gzip.open(out / "games" / games[0]["file"], "rt", encoding="utf-8") as f:
                name = json.load(f)["players"][0]["name"]
            if not name.startswith("Pilot("):
                raise CheckFailed(f"座位 0 應該是 LLM 駕駛，回放裡的玩家是 {name}", "deckanvil", log_text)
            if (job.pilot_stats or {}).get("0", {}).get("delegated", 0) < len(lines):
                raise CheckFailed(f"決策統計不對：{job.pilot_stats}", "deckanvil", log_text)
            swaps = sum(len(x) for g in games for x in (g.get("sideboard") or []))
        return (f"三戰兩勝打了 {len(played)} 局、{len(lines)} 個決策都經過 bridge（不呼叫 LLM），"
                f"換備牌 {swaps} 張次")

    log(f"檢查 Forge{f'（{label}）' if label else ''}：{env.forge_dir}")
    step("install", "Forge 安裝與設定檔", check_install)
    step("java", "Java／JDK", check_java)
    step("index", "卡牌索引", check_index, ("install",))
    step("compile", "編譯錄製器與 LLM 駕駛", check_compile, ("install", "java"))
    if games:
        step("decks", "安裝試打用的牌組", check_decks, ("index",))
        step("sim", "Forge sim 試打一局＋解析 log（forge-sim、對局分析）", check_sim, ("decks", "java"))
        step("record", "錄製器試打一局（網頁對打、回放）", check_record, ("decks", "compile"))
        step("pilot", "LLM 駕駛流程試打一局（不呼叫 LLM）", check_pilot, ("decks", "compile"))
        step("tourney_pilot", "店家賽 LLM 座位試打一場（三戰兩勝、換備牌，不呼叫 LLM）", check_tourney_pilot,
             ("decks", "compile"))
    if report_dir is not None:
        report.path = write_report(report, report_dir)
    return report


def _recorder_log(out: Path) -> str:
    try:
        return _tail((out / "recorder.log").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""


def write_report(report: CheckReport, report_dir: Path) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    version = re.sub(r"[^A-Za-z0-9._-]+", "_", report.forge_version or "unknown")
    path = report_dir / f"forge-check-{stamp}-{version}{'' if report.ok else '-FAILED'}.md"
    path.write_text(report.markdown(), encoding="utf-8")
    path.with_suffix(".json").write_text(json.dumps(report.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path
