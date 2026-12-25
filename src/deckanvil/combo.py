"""組合技試打 deckanvil combo-check：擺一個指定的盤面，讓駕駛在 Forge 裡把組合技打出來，再由 Forge 的盤面檢查
宣稱的結果有沒有發生。說明和格式見 docs/combo-check.md。

Forge 是裁判：駕駛只能從 Forge 列的合法動作裡選，結果只看盤面，不看駕駛怎麼說。Forge AI 替駕駛做了任何選擇，
這次試打就算「步驟不完整」，不算通過。

駕駛可以是任何後端（跟正式對局同一套決策流程和 prompt），也可以是任務檔裡寫好的步驟（ScriptBackend）。
Forge 端是 java/scenario/ScenarioRunner，跟規則情境測試（tests/rules）共用。
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import socket
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import schemas
from .deck import parse_deck
from .fileio import write_atomic
from .forge import ForgeEnv, _ENCODING_ARGS, lazy_unsafe_cards, write_card_loading
from .pilot import records
from .pilot.backends import Backend, Decision
from .pilot.manapay import autopay
from .pilot.bridge import describe_choice, with_fixed_pay
from .programs import command
from .rollout import JobError
from .viewer import recorder

RUNNER_SOURCE = recorder.JAVA_ROOT / "scenario" / "ScenarioRunner.java"
RUNNER_CLASS = "ScenarioRunner"
ZONES = ("battlefield", "hand", "graveyard", "exile", "library")
WAIT = 90  # 秒：等 Forge 停下來問下一題的上限（駕駛思考的時間不算在內）
MAX_DECISIONS = 60
DEFAULT_LIBRARY = ["Plains"] * 10

# 宣稱的結果：種類 → （一定要有的欄位, 可以有的欄位）。每一種都能從盤面算出一個數字，跟 at_least 比（預設 1）。
CLAIMS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "opp_life_lost": ((), ()),               # 對手比開始時少幾點生命
    "life_gained": ((), ()),                 # 自己比開始時多幾點生命
    "opp_library_lost": ((), ()),            # 對手的牌庫比開始時少幾張
    "win": ((), ()),                         # 這個回合內贏了
    "on_battlefield": (("name",), ("side",)),    # 戰場上有幾張這個名稱的牌（衍生物也算）
    "left_battlefield": (("name",), ("side",)),  # 這個名稱的牌比開始時少幾張
    "power": (("name",), ("side",)),             # 這個名稱的生物最大的力量
    "counters": (("name", "counter"), ("side",)),  # 這個名稱的牌上最多有幾個這種指示物
}


class TrialError(RuntimeError):
    """試打沒辦法進行（Forge 沒回應、行程結束…），跟組合技成不成立無關。"""


# ---------------------------------------------------------------------- 任務檔

@dataclass
class Combo:
    name: str
    me: dict
    opp: dict
    claims: list[dict]
    steps: list[dict] | None = None
    goal: str | None = None


@dataclass
class ComboJob:
    combos: list[Combo]
    out: Path
    deck: Path | None = None
    max_decisions: int = MAX_DECISIONS
    strict: bool = True
    raw: dict = field(default_factory=dict)


def _side(raw: Any, what: str) -> dict:
    if not isinstance(raw, dict):
        raise JobError(f"{what} 要是物件，例如 {{\"hand\": [\"Lightning Bolt\"], \"battlefield\": [\"Mountain\"]}}")
    if extra := set(raw) - {"life", *ZONES}:
        raise JobError(f"{what} 不認得 {'、'.join(sorted(extra))}（可以寫 life、{'、'.join(ZONES)}）")
    life = raw.get("life", 20)
    if isinstance(life, bool) or not isinstance(life, int) or life < 1:
        raise JobError(f"{what} 的 life 要是 1 以上的整數")
    for z in ZONES:
        cards = raw.get(z, [])
        if not isinstance(cards, list) or not all(isinstance(c, str) and c.strip() for c in cards):
            raise JobError(f"{what} 的 {z} 要是牌名的陣列")
        if bad := [c for c in cards if ";" in c or "\n" in c]:
            raise JobError(f"{what} 的 {z} 裡的牌名不能有分號或換行：{bad[0]!r}")
    return raw


def _claim(raw: Any, what: str) -> dict:
    if not isinstance(raw, dict) or raw.get("type") not in CLAIMS:
        raise JobError(f"{what} 的 type 要是 {'、'.join(CLAIMS)} 其中一個")
    need, may = CLAIMS[raw["type"]]
    if missing := [k for k in need if not isinstance(raw.get(k), str) or not raw[k].strip()]:
        raise JobError(f"{what}（{raw['type']}）要寫 {'、'.join(missing)}")
    if extra := set(raw) - {"type", "at_least", *need, *may}:
        raise JobError(f"{what}（{raw['type']}）不認得 {'、'.join(sorted(extra))}")
    if raw.get("side", "me") not in ("me", "opp"):
        raise JobError(f"{what} 的 side 要是 me 或 opp")
    n = raw.get("at_least", 1)
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise JobError(f"{what} 的 at_least 要是 1 以上的整數")
    return raw


def _step(raw: Any, what: str) -> dict:
    if not isinstance(raw, dict) or len(set(raw) & {"play", "attack"}) != 1:
        raise JobError(f"{what} 要有 play（牌名）或 attack（攻擊的生物名稱陣列）其中一個")
    if extra := set(raw) - {"play", "attack", "targets", "x", "modes", "text", "optional", "choose"}:
        raise JobError(f"{what} 不認得 {'、'.join(sorted(extra))}")
    if "play" in raw and not isinstance(raw["play"], str):
        raise JobError(f"{what} 的 play 要是牌名")
    if not isinstance(raw.get("optional", ""), str):
        raise JobError(f"{what} 的 optional 要是可選費用的文字，例如 \"Bargain\"")
    if not (isinstance(c := raw.get("choose", []), list) and all(isinstance(x, (str, list, dict)) for x in c)):
        raise JobError(f"{what} 的 choose 要是陣列，依序回答付費和觸發時的選擇，例如 [\"Grizzly Bears\", \"yes\"]")
    if "attack" in raw and not (isinstance(raw["attack"], list) and all(isinstance(n, str) for n in raw["attack"])):
        raise JobError(f"{what} 的 attack 要是生物名稱的陣列")
    return raw


def parse_job(raw: Any, root: Path = Path("."), *, name: str = "job", out: str | Path | None = None) -> ComboJob:
    """任務檔的內容 → ComboJob。相對路徑從 root 算。"""
    if not isinstance(raw, dict) or raw.get("schema") != schemas.COMBO_JOB:
        raise JobError(f"任務檔的 schema 要是 {schemas.COMBO_JOB}")
    if extra := set(raw) - {"schema", "out", "deck", "max_decisions", "strict", "combos"}:
        raise JobError(f"任務檔不認得 {'、'.join(sorted(extra))}")
    limit = raw.get("max_decisions", MAX_DECISIONS)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise JobError("max_decisions 要是 1 以上的整數")
    items = raw.get("combos")
    if not isinstance(items, list) or not items:
        raise JobError("任務檔要有 combos（至少一個）")
    combos = []
    for i, c in enumerate(items):
        what = f"combos[{i}]"
        if not isinstance(c, dict) or not isinstance(c.get("name"), str) or not c["name"].strip():
            raise JobError(f"{what} 要有 name")
        what = f"組合技「{c['name']}」"
        if extra := set(c) - {"name", "me", "opp", "claims", "steps", "goal"}:
            raise JobError(f"{what}不認得 {'、'.join(sorted(extra))}")
        claims = c.get("claims")
        if not isinstance(claims, list) or not claims:
            raise JobError(f"{what}要有 claims（宣稱的結果，至少一個）")
        steps = c.get("steps")
        if steps is not None and not isinstance(steps, list):
            raise JobError(f"{what}的 steps 要是陣列")
        goal = c.get("goal")
        if goal is not None and not isinstance(goal, str):
            raise JobError(f"{what}的 goal 要是文字")
        combos.append(Combo(c["name"].strip(), _side(c.get("me"), f"{what}的 me"), _side(c.get("opp", {}), f"{what}的 opp"),
                            [_claim(x, f"{what}的 claims[{j}]") for j, x in enumerate(claims)],
                            None if steps is None else [_step(s, f"{what}的 steps[{j}]") for j, s in enumerate(steps)],
                            goal))
    if dup := [n for n, k in Counter(c.name for c in combos).items() if k > 1]:
        raise JobError(f"組合技的 name 不能重複：{'、'.join(dup)}")
    deck = raw.get("deck")
    if deck is not None:
        if not isinstance(deck, str):
            raise JobError("deck 要是牌表檔案的路徑")
        deck = Path(deck) if Path(deck).is_absolute() else root / deck
        if not deck.is_file():
            raise JobError(f"找不到牌表 {deck}")
    where = out or raw.get("out") or Path("results") / f"combo-{name}"
    where = Path(where)
    strict = raw.get("strict", True)
    if not isinstance(strict, bool):
        raise JobError("strict 要是 true 或 false")
    return ComboJob(combos, where if where.is_absolute() else root / where, deck, limit, strict, raw)


def load_job(path: Path, root: Path = Path("."), *, out: str | Path | None = None) -> ComboJob:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise JobError(f"讀不到任務檔 {path}：{e}") from None
    except ValueError as e:
        raise JobError(f"任務檔 {path} 不是合法的 JSON：{e}") from None
    return parse_job(raw, root, name=Path(path).stem, out=out)


# ---------------------------------------------------------------------- 照步驟打的駕駛

TOKEN = "T:"  # 盤面裡的衍生物寫 Forge 的腳本名稱，例如 T:c_a_treasure_sac（res/tokenscripts/）


def _bare(card: str) -> str:
    """盤面寫法裡的牌名：去掉 Forge 的標記（|Tapped…）和第幾張（#2）。衍生物是 T:腳本名稱。"""
    return re.split(r"[|#]", card)[0].strip()


class ScriptBackend(Backend):
    """照任務檔寫好的步驟打，不呼叫模型。輪到下一步能做的時候就做，還不能做就讓過（例如等堆疊結算）；
    步驟沒寫到的選擇不會有人代選。目標寫 me、opp、牌名（先找自己的戰場），或 opp:牌名、me:牌名。"""

    name = "script"

    def __init__(self, steps: list[dict]):
        self.steps = list(steps)
        self.at = 0
        self.answers: list = []  # 已經做的步驟寫好的選擇（choose），還沒問到的
        self._before = (0, [])  # 答上一題之前的 at、answers

    def remaining(self) -> list[dict]:
        return self.steps[self.at:]

    def decide(self, req: dict) -> Decision:
        if req.get("error"):  # 上一題的答案被退回、又問了一次：那一步還沒做，照同一步再答
            self.at, self.answers = self._before[0], list(self._before[1])
        self._before = (self.at, list(self.answers))
        step = self.steps[self.at] if self.at < len(self.steps) else None
        kind = req.get("kind")
        if kind == "attack":
            if step is None or "attack" not in step:
                return Decision({"attacks": []}, reason="腳本：這一步不是攻擊")
            self.at += 1
            foe = f"p{1 - req.get('seat', 0)}"
            return Decision({"attacks": [{"attacker": self._card(req, n, mine=True), "defender": foe}
                                         for n in step["attack"]]}, reason="腳本")
        if kind == "block":
            return Decision({"blocks": []}, reason="腳本：不阻擋")
        if kind != "priority" and self.answers:
            if (ans := self._answer(req, self.answers[0])) is not None:
                self.answers.pop(0)
                return Decision(ans, reason="腳本")
        if kind != "priority":
            return Decision({"delegate": True, "reason": f"腳本沒有寫 {kind} 怎麼選"}, error=f"腳本沒有寫 {kind} 怎麼選")
        if step is None or "play" not in step:
            return Decision({"action": "pass"}, reason="腳本：沒有要打的牌")
        found = [a for a in req.get("actions", []) if a.get("name") == step["play"]
                 and ("text" not in step or re.search(step["text"], f"{a.get('text', '')} {a.get('cost', '')}"))]
        if not found:
            return Decision({"action": "pass"}, reason=f"腳本：現在還不能打 {step['play']}")
        # 有可選費用的牌，不付和付各是一個動作（付的在文字裡標「選付」）：步驟沒寫 optional 就是不付
        found = [a for a in found if ("（選付：" in a.get("text", "")) == bool(step.get("optional"))
                 and re.search(step.get("optional", ""), f"{a.get('text', '')} {a.get('cost', '')}")]
        if not found:
            return Decision({"action": "pass"}, reason=f"腳本：現在還不能這樣付 {step['play']}")
        if len({(a.get("text"), a.get("cost"), a.get("from")) for a in found}) == 1:
            found = found[:1]  # 同名的好幾張，打哪一張都一樣
        if len(found) > 1:
            raise ValueError(f"{step['play']} 有 {len(found)} 種打法，步驟要用 text 指定：{[a.get('text') for a in found]}")
        a = found[0]
        modes = step.get("modes")
        options = {o["mode"]: o for o in (a.get("modes") or {}).get("options", [])}
        slots = a.get("targets", []) if modes is None else [s for m in modes for s in options[m].get("targets", [])]
        targets = step.get("targets", [])
        if len(slots) != len(targets):
            raise ValueError(f"{step['play']} 有 {len(slots)} 組目標，步驟寫了 {len(targets)} 組")
        ans: dict[str, Any] = {"action": a["id"],
                               "targets": [self._refs(req, slot, want) for slot, want in zip(slots, targets)]}
        if "x" in step:
            ans["x"] = step["x"]
        if modes is not None:
            ans["modes"] = modes
        if (pay := autopay(req, a, step.get("x")) or autopay(req, a, step.get("x"), convoke=True)) is not None:
            ans["pay"] = pay
        self.at += 1
        self.answers += step.get("choose", [])
        return Decision(ans, reason="腳本")

    def _answer(self, req: dict, want) -> dict | None:
        """優先權以外的題目：把步驟的 choose 裡的一項換成這種題目的答案格式；這種題目不會寫的回傳 None。"""
        kind, words = req["kind"], want if isinstance(want, list) else [want]
        if kind == "trigger" and want in ("yes", "no"):
            return {"accept": want == "yes"}
        if kind in ("discard", "sacrifice", "search", "effect"):
            left = list(req["candidates"])
            out = []
            for w in words:
                c = next((c for c in left if c["name"] == w), None)
                if c is None:
                    raise ValueError(f"{w} 不在候選裡：{[c['name'] for c in req['candidates']]}")
                left.remove(c)
                out.append(c["id"])
            return {"cards": out}
        if kind == "effect_options":
            options = req["modes"]["options"]
            modes = [next((o["mode"] for o in options if o["text"].startswith(w)), None) for w in words]
            if None in modes:
                raise ValueError(f"{want} 不在選項裡：{[o['text'] for o in options]}")
            ans: dict[str, Any] = {"modes": modes}
            if req.get("pay_cost"):
                ans["pay"] = autopay(req, {"cost": req["pay_cost"]}) or [] if modes == [0] else []
            return ans
        if kind == "number" and isinstance(want, str) and want.isdigit():
            return {"x": int(want)}
        if kind == "trigger_choices":
            if req.get("pay_cost"):  # 結算時付法術力：可以付任意次的寫次數，付一次的寫 yes
                n = int(want) if req.get("x") else 1
                return {**({"x": n} if req.get("x") else {}), "pay": autopay(req, {"cost": req["pay_cost"] * n}) or []}
            step = want if isinstance(want, dict) else {"targets": words}
            options = {o["mode"]: o for o in (req.get("modes") or {}).get("options", [])}
            slots = [t for m in step["modes"] for t in options[m].get("targets", [])] if "modes" in step else req.get("targets", [])
            targets = step.get("targets", [])
            if len(slots) != len(targets):
                raise ValueError(f"{req.get('source')} 有 {len(slots)} 組目標，步驟寫了 {len(targets)} 組")
            return {**{k: step[k] for k in ("modes", "x") if k in step},
                    "targets": [self._refs(req, slot, w) for slot, w in zip(slots, targets)]}
        return None

    def _refs(self, req: dict, slot: dict, want) -> list:
        """一組目標：名稱、名稱的陣列，或分配點數時的 {名稱: 點數}。"""
        want = {want: 1} if isinstance(want, str) else want if isinstance(want, dict) else dict.fromkeys(want, 1)
        out = []
        for name, n in want.items():
            ref = self._ref(req, name)
            if str(ref) not in [str(c["ref"]) for c in slot["candidates"]]:
                raise ValueError(f"{name} 不在候選目標裡：{[c.get('text') for c in slot['candidates']]}")
            out += [ref] * n
        return out

    def _ref(self, req: dict, name: str):
        seat = req.get("seat", 0)
        if name in ("me", "opp"):
            return f"p{seat if name == 'me' else 1 - seat}"
        owner, _, rest = name.rpartition(":")
        if owner not in ("", "me", "opp"):
            raise ValueError(f"目標 {name} 的寫法不對（me:牌名 或 opp:牌名）")
        for who in (("you", "opponent") if owner == "" else ("you",) if owner == "me" else ("opponent",)):
            if (ref := self._card(req, rest, who=who, missing=None)) is not None:
                return ref
        raise ValueError(f"戰場上找不到 {name}")

    @staticmethod
    def _card(req: dict, name: str, *, mine: bool = False, who: str = "you", missing: Any = ...):
        base, _, nth = name.partition("#")
        cards = [c for c in req["state"]["battlefield"]["you" if mine else who] if c.get("name") == base]
        if len(cards) < int(nth or 1):
            if missing is None:
                return None
            raise ValueError(f"戰場上找不到 {name}")
        return cards[int(nth or 1) - 1]["id"]


# ---------------------------------------------------------------------- Forge 行程

def build_runner(env: ForgeEnv, build_root: Path = recorder.DEFAULT_CACHE / "forge-scenario",
                 javac: str | None = None) -> Path:
    """編譯 ScenarioRunner（連同錄製器、LLM 駕駛、網頁座位），回傳 class 資料夾。"""
    if not RUNNER_SOURCE.exists():
        raise FileNotFoundError(f"找不到試打的原始碼：{RUNNER_SOURCE}")
    play = sorted(recorder.PLAY_SOURCES.rglob("*.java"))
    h = hashlib.sha1(recorder.recorder_key(env).encode() + RUNNER_SOURCE.read_bytes())
    for f in play:
        h.update(f.read_bytes())
    return recorder._compile(env, build_root / h.hexdigest()[:12], RUNNER_CLASS, [*play, RUNNER_SOURCE], javac,
                             "組合技試打（java/scenario）")


def _command(env: ForgeEnv, classes: Path) -> list[str]:
    cp = os.pathsep.join([str(env.jar.resolve()), str(classes.resolve())])
    return [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(), *recorder.REPEATABLE_JVM_ARGS,
            "-cp", cp, RUNNER_CLASS]


class Runner:
    """開著的 Forge 行程（ScenarioRunner），一個接一個試打。"""

    def __init__(self, cmd: list[str], cwd: Path, log: Path):
        self.log = log
        self.inbox: queue.Queue = queue.Queue()
        log.parent.mkdir(parents=True, exist_ok=True)
        with socket.create_server(("127.0.0.1", 0)) as server:
            server.settimeout(180)
            self._out = open(log, "a", encoding="utf-8")  # 中途重開時，前一個行程的輸出留著
            self.proc = subprocess.Popen(command([*cmd, "--link", f"127.0.0.1:{server.getsockname()[1]}"]), cwd=cwd,
                                         stdout=self._out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            try:
                self.conn, _ = server.accept()
            except TimeoutError:
                self.proc.kill()
                self._out.close()
                raise TrialError(f"Forge 沒有連回來，看 {log}") from None
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self.receive("ready", wait=180)
        except TrialError:
            self.close()
            raise

    def _read(self) -> None:
        try:
            for line in self.conn.makefile(encoding="utf-8"):
                self.inbox.put(json.loads(line))
        except (OSError, ValueError):
            pass
        self.inbox.put({"type": "closed"})

    def send(self, m: dict) -> None:
        try:
            self.conn.sendall((json.dumps(m, ensure_ascii=False, default=str) + "\n").encode())
        except OSError as e:
            raise TrialError(f"Forge 行程結束了，看 {self.log}：{e}") from None

    def receive(self, until: str, n: int | None = None, wait: float | None = None) -> list[dict]:
        """讀到這種訊息為止，回傳讀到的全部。"""
        out, limit = [], time.monotonic() + (WAIT if wait is None else wait)
        while True:
            try:
                m = self.inbox.get(timeout=max(0.1, limit - time.monotonic()))
            except queue.Empty:
                raise TrialError(f"Forge 沒有回應，看 {self.log}") from None
            if m["type"] == "closed":
                raise TrialError(f"Forge 行程結束了，看 {self.log}")
            out.append(m)
            if m["type"] == until and m.get("n") == n:
                return out

    def close(self) -> None:
        try:
            self.conn.close()
        except OSError:
            pass
        self.proc.kill()
        self.proc.wait()
        self._out.close()


def open_runner(env: ForgeEnv, cards: list[str], out: Path, *, cache_dir: Path = recorder.DEFAULT_CACHE,
                javac: str | None = None) -> Runner:
    """編譯並開一個 Forge。cards 是會用到的牌名：有 Forge 版本資料沒列的牌時改成完整載入卡片腳本。"""
    env.ensure_profile()
    classes = build_runner(env, cache_dir / "forge-scenario", javac)
    write_card_loading(env, env.lazy_cards and not lazy_unsafe_cards(env, cards))
    return Runner(_command(env, classes), env.forge_dir, out / "forge.log")


class Forge:
    """一批試打共用的 Forge。出錯（TrialError）之後呼叫 drop() 關掉，下次 get() 再開一個新的接著打。
    重開失敗一次就不再試：之後每次 get() 都直接丟同一個 TrialError。第一次就開不起來時，建立物件就會丟出來。"""

    def __init__(self, open_: Callable[[], Runner], log: Path):
        log.unlink(missing_ok=True)  # 上一批的輸出
        self._open = open_
        self.runner: Runner | None = open_()
        self.dead: str | None = None

    def get(self) -> Runner:
        if self.dead:
            raise TrialError(self.dead)
        if self.runner is None:
            try:
                self.runner = self._open()
            except (TrialError, OSError) as e:
                self.dead = f"Forge 重開失敗，沒有試打：{e}"
                raise TrialError(self.dead) from None
        return self.runner

    def drop(self) -> None:
        if self.runner is not None:
            self.runner.close()
            self.runner = None


# ---------------------------------------------------------------------- 一次試打

def _lines(me: dict, opp: dict) -> list[str]:
    """盤面 → Forge 的 GameState 寫法。我方的第一主階段開始。"""
    lines = ["turn=3", "activeplayer=p0", "activephase=MAIN1"]
    for i, side in enumerate((me, opp)):
        side = {"life": 20, "library": DEFAULT_LIBRARY, **side}
        lines.append(f"p{i}life={side['life']}")
        lines += [f"p{i}{z}={';'.join(re.sub(r'#\d+', '', c) for c in side.get(z, []))}" for z in ZONES]
    return lines


def _snapshot(board: dict) -> dict:
    """留在結果裡的盤面：牌庫只記張數。"""
    return {"turn": board["turn"], "phase": board["phase"], "over": board["over"], "winner": board.get("winner"),
            "stack": [s["name"] for s in board["stack"]],
            "players": [{"life": p["life"], "library": len(p["library"]),
                         **{z: p[z] if z == "battlefield" else [c["name"] for c in p[z]] for z in ZONES[:4]}}
                        for p in board["players"]]}


def observe(claim: dict, start: dict, now: dict) -> int:
    """這個宣稱在現在的盤面上是多少（跟 at_least 比）。start 是擺好時的盤面。"""
    seat = 1 if claim.get("side", "me") == "opp" else 0

    def named(board: dict) -> list[dict]:
        return [c for c in board["players"][seat]["battlefield"] if c["name"] == claim["name"]]

    match claim["type"]:
        case "opp_life_lost":
            return start["players"][1]["life"] - now["players"][1]["life"]
        case "life_gained":
            return now["players"][0]["life"] - start["players"][0]["life"]
        case "opp_library_lost":
            return len(start["players"][1]["library"]) - len(now["players"][1]["library"])
        case "win":
            return int(bool(now["over"]) and now.get("winner") == 0)
        case "on_battlefield":
            return len(named(now))
        case "left_battlefield":
            return len(named(start)) - len(named(now))
        case "power":
            return max((c["power"] for c in named(now) if "power" in c), default=0)
        case "counters":
            return max((c["counters"].get(claim["counter"], 0) for c in named(now)), default=0)
    raise ValueError(f"不認得的宣稱：{claim['type']}")


def forge_deck(runner: Runner, cards: list[dict]) -> dict:
    """這些牌在 Forge 裡的資料：跟正式對局開局時給駕駛的 hello 一樣。deck 是牌表（名稱、張數、費用、類別、規則敘述），
    missing 是 Forge 沒有的牌。"""
    runner.send({"type": "start", "human": False, "state": _lines({}, {}), "deck": cards})
    runner.send({"type": "settle", "n": 0})
    hello = next((m for m in runner.receive("settled", 0) if m["type"] == "hello"), None)
    runner.send({"type": "stop"})
    if hello is None:
        raise TrialError(f"Forge 沒有回報牌表（看 {runner.log}）")
    return hello


def _idle(q: dict) -> dict:
    """不用問駕駛的題目：對手什麼都不做；自己只能讓過的時點。"""
    fixed = {"attack": {"attacks": []}, "block": {"blocks": []}, "priority": {"action": "pass"}, "trigger": {"accept": False}}
    return fixed.get(q["kind"], {"delegate": True})


def run_trial(runner: Runner, combo: Combo, backend: Backend, *, deck: list[dict] | None = None,
              max_decisions: int = MAX_DECISIONS, record: Path | None = None, strict: bool = True,
              on_step: Callable[[dict], None] | None = None, on_board: Callable[[dict], None] | None = None) -> dict:
    """試打一個組合技，回傳結果（combo.json 的 combos 裡的一項）。backend 的停點照它自己的設定（沒設定就每次都問）。

    只打我方這一個回合：輪到對手的回合、對局結束、或出了下面任何一種狀況就停。
    status：pass 通過、fail 沒通過（reason 是原因的代號，detail 是給人看的說明）。
    strict：Forge AI 替駕駛做了選擇（駕駛在正式對局也不能選的：占卜、可選的觸發、觸發式異能的目標…）就算沒通過。
    關掉時放行，選了什麼記在結果的 forge_chose。
    backend.hands_off 是 True 時（synergy.Probe），不會答的題目交給 Forge AI、答案被退回也繼續打，不算失敗。
    on_board 收到每一步之後的完整盤面（含堆疊）。"""
    t0 = time.monotonic()
    n = [0]
    last: dict[str, Any] = {}

    def do(m: dict) -> None:
        n[0] += 1
        runner.send(m)
        runner.send({"type": "settle", "n": n[0]})
        got: dict[str, Any] = {"outcome": None, "played": None, "chose": [], "hello": last.get("hello"), "question": last.get("question")}
        picked = m.get("modes")
        for r in runner.receive("settled", n[0]):
            match r["type"]:
                case "hello":
                    got["hello"] = r
                case "decide":
                    got["question"] = r
                case "outcome" if got["outcome"] is None:
                    got["outcome"] = r
                case "played" if r.get("problem"):  # 有 id 的那一則內容一樣，不重複看
                    got["played"] = r["problem"]
                case "forge_chose" if r["seat"] == 0:
                    if r["method"] == "chooseModeForAbility" and picked and r.get("modes") == sorted(picked):
                        continue  # 駕駛選的模式，原樣交給 Forge
                    got["chose"].append(r)
        if r["error"] or r["waiting"] == "busy":
            raise TrialError(f"對局{'出錯：' + r['error'] if r['error'] else '沒有停下來'}（看 {runner.log}）")
        got["waiting"], got["board"] = r["waiting"], r["board"]
        if on_board:
            on_board(r["board"])
        last.clear()
        last.update(got)

    hands_off = getattr(backend, "hands_off", False)
    steps: list[dict] = []
    chosen: list[dict] = []  # Forge AI 替駕駛做的選擇
    lines: list[dict] = [{"type": "header", "schema": records.SCHEMA, "game": 0}]

    def done(status: str, reason: str | None, detail: str, claims: list[dict] | None = None) -> dict:
        try:
            runner.send({"type": "stop"})
        except TrialError:
            pass
        if record is not None and len(lines) > 1:
            records.write_game(record, lines)
        return {"name": combo.name, "status": status, "reason": reason, "detail": detail, "claims": claims or [],
                "forge_chose": chosen,
                "decisions": sum(1 for s in steps if not s["auto"]), "seconds": round(time.monotonic() - t0, 1),
                "steps": steps, **({"record": record.name} if record is not None and len(lines) > 1 else {})}

    wanted = Counter(b for z in ZONES for c in combo.me.get(z, []) if not (b := _bare(c)).startswith(TOKEN))
    cards = deck or [{"name": k, "count": v} for k, v in sorted(wanted.items())]
    stops = ",".join(backend.stops) if backend.stops else "all"
    do({"type": "start", "human": False, "state": _lines(combo.me, combo.opp), "stops": stops, "deck": cards})
    start = last["board"]
    hello = last["hello"] or {}
    for seat, side in enumerate((combo.me, combo.opp)):
        for z in ZONES:
            want = sorted(TOKEN if (b := _bare(c)).startswith(TOKEN) else b
                          for c in side.get(z, DEFAULT_LIBRARY if z == "library" else []))
            # 衍生物的寫法是腳本名稱，跟盤面上的名稱不同，所以只核對數量
            have = sorted(TOKEN if c.get("token") else c["name"] for c in start["players"][seat][z])
            if have != want:
                lost = sorted((Counter(want) - Counter(have)).elements())
                return done("fail", "setup", f"{('我方', '對手')[seat]}的 {z} 擺不出來，Forge 沒有這些牌、寫法不對，或一擺上去就離場："
                                             f"{'、'.join(lost) or have}")
    if hello.get("missing"):
        return done("fail", "setup", f"Forge 沒有這些牌：{'、'.join(hello['missing'])}")
    if start["phase"] != "MAIN1" or start["active"] != 0 or start["stack"]:
        raise TrialError(f"開始的時點不對：第 {start['turn']} 回合 {start['phase']}（看 {runner.log}）")

    backend.start_game(hello)
    if combo.goal:
        backend.notes = combo.goal  # 駕駛每一題都看得到自己的筆記：用它告訴駕駛這次要示範什麼
    lines.append({"type": "start", "game": 0, "seat": 0, "hello": hello, "pilot": backend.config(),
                  "trial": {"combo": combo.name, "goal": combo.goal}})
    boards = [start]
    asked = 0
    # 筆記跟正式對局一樣（見 pilot/bridge.py）：Forge 接受、真的打出來才採用
    before_play = backend.notes
    answered: set[str] = set()  # 駕駛自己選過目標的觸發（來源牌名）
    problem: tuple[str, str] | None = None
    while problem is None and last["waiting"] != "over":
        if last["waiting"] != "pilot":
            raise TrialError(f"對局停在不認得的地方（{last['waiting']}），看 {runner.log}")
        q = last["question"]
        if last["board"]["active"] != 0:
            break  # 我方的回合結束了
        auto = q["seat"] != 0 or (q["kind"] == "priority" and all(a["id"] == "pass" for a in q.get("actions", [])))
        d: Decision | None = None
        memory = None
        if auto:
            ans = _idle(q)
        else:
            if asked >= max_decisions:
                problem = ("too_long", f"問了 {max_decisions} 題還沒打完")
                break
            asked += 1
            memory = backend.memory()
            notes = backend.notes
            if q["kind"] == "priority":
                before_play = notes
            elif q["kind"] == "trigger_choices":
                answered.add(q.get("source"))
            t1 = time.perf_counter()
            try:
                d = backend.ask(q)
            except Exception as e:  # noqa: BLE001 — 後端出錯算這次試打失敗，不讓整批停下來
                d = Decision({"delegate": True}, error=f"{type(e).__name__}: {e}")
            d.seconds = d.seconds or time.perf_counter() - t1
            if d.answer.get("delegate") and not hands_off:
                problem = ("delegated", f"駕駛沒有答這一題：{d.error or d.answer.get('reason') or '交給 Forge AI'}")
            ans = {k: v for k, v in d.answer.items() if k != "delegate" or hands_off}
        if problem is None:
            do({"type": "pilot", "id": q["id"], **ans})
            boards.append(last["board"])
        outcome = (last["outcome"] or {}) if problem is None else {}  # 沒送出去的答案沒有 Forge 的判定
        state = q.get("state", {})
        failed = last["played"]  # 選的動作合法，但施放時失敗（例如付款明細付不了），Forge 已經退回
        if d is not None and (failed or outcome.get("status") not in (None, "ok")):
            backend.notes = before_play if failed else notes
        fixed = outcome.get("pay_fixed")  # 付款重問後還是寫錯，Forge 端的程式補成付得清的
        step = {"i": len(steps), "seat": q["seat"], "auto": auto, "kind": q["kind"], "phase": state.get("phase"),
                "choice": describe_choice(q, with_fixed_pay(d, fixed)) if d else "（自動）" + ("讓過" if q["kind"] == "priority" else "不動作"),
                "reason": d.reason if d else "", "seconds": round(d.seconds, 1) if d else 0.0,
                "status": outcome.get("status"), "error": (d.error if d else None) or outcome.get("error") or failed,
                "board": _snapshot(last["board"])}
        if fixed:
            step["pay_fixed"] = fixed
        if d is not None and d.reasked:
            step["reasked"] = d.reasked
        steps.append(step)
        if d is not None:
            line = {"type": "decision", "game": 0, "seat": 0, "id": q["id"], "attempt": q.get("attempt", 1), "obs": q,
                    "memory": memory, "response": d.response, "answer": d.answer, "error": d.error,
                    "status": outcome.get("status")}
            if outcome.get("error") or failed:
                line["engine_error"] = outcome.get("error") or failed
            line |= {k: v for k, v in (("pay_fixed", fixed), ("reasked", d.reasked), ("first_response", d.first_response),
                                       ("prompt", d.prompt)) if v}
            lines.append(line)
        if on_step and not auto:
            on_step(step)
        if problem is None and not auto and outcome.get("status") == "fallback" and not hands_off:
            problem = ("rejected", f"答案被 Forge 退回兩次：{outcome.get('error')}")
        new = [{"method": c["method"], "result": c["result"]} for c in last["chose"]]
        # 少數觸發式異能的目標 Forge AI 直接選，不經過控制器，上面攔不到：從堆疊看。駕駛選過的、只有一個目標可以選的不算
        new += [c for s in last["board"]["stack"] if s["seat"] == 0 and s.get("trigger") and s["name"] not in answered
                and 0 < s.get("targets", 0) < s.get("candidates", 0)
                and (c := {"method": "triggerTargets", "result": s["text"]}) not in chosen]  # 還在堆疊上的不重複記
        chosen += new
        if problem is None and strict and new:
            problem = ("incomplete", "步驟不完整，Forge AI 替駕駛做了選擇：" + "；".join(
                ("觸發式異能的目標（" + c["result"] + "）") if c["method"] == "triggerTargets"
                else f"{c['method']} → {c['result']}" for c in new))
    if problem is None and (left := getattr(backend, "remaining", lambda: [])()):
        problem = ("script", f"還有 {len(left)} 個步驟沒有機會做，第一個是 {json.dumps(left[0], ensure_ascii=False)}")

    claims = []
    for c in combo.claims:
        seen = [observe(c, start, b) for b in boards]
        best = max(seen)
        claims.append({**c, "observed": best, "ok": best >= c.get("at_least", 1)})
    if problem:
        return done("fail", problem[0], problem[1], claims)
    if bad := [c for c in claims if not c["ok"]]:
        return done("fail", "claims", "宣稱的結果沒有發生：" + "；".join(
            f"{c['type']}{'（' + c['name'] + '）' if 'name' in c else ''} 要至少 {c.get('at_least', 1)}，實際 {c['observed']}"
            for c in bad), claims)
    return done("pass", None, "", claims)


# ---------------------------------------------------------------------- 整個任務

def deck_cards(path: Path) -> list[dict]:
    return [{"name": e.name, "count": e.count} for e in parse_deck(path).main]


def check_combos(job: ComboJob, env: ForgeEnv, make_backend: Callable[[Combo], Backend], *,
                 cache_dir: Path = recorder.DEFAULT_CACHE, javac: str | None = None,
                 log: Callable[[str], None] = print) -> dict:
    """試打任務檔裡的每個組合技，寫 combo.json，回傳它的內容。make_backend 每個組合技給一個新的駕駛。

    每打完一個就寫一次檔。Forge 中途沒回應或結束時，正在打的那一個記成失敗（reason 是 error），重開 Forge 接著打下一個。"""
    job.out.mkdir(parents=True, exist_ok=True)
    deck = deck_cards(job.deck) if job.deck else None
    names = sorted({_bare(c) for combo in job.combos for side in (combo.me, combo.opp) for z in ZONES
                    for c in side.get(z, []) if not c.startswith(TOKEN)} | set(DEFAULT_LIBRARY) | {c["name"] for c in deck or []})
    forge = Forge(lambda: open_runner(env, names, job.out, cache_dir=cache_dir, javac=javac), job.out / "forge.log")
    results: list[dict] = []
    pilot: dict | None = None
    environment = _environment(env)
    state: dict = {}
    try:
        for i, combo in enumerate(job.combos):
            backend = make_backend(combo)
            pilot = pilot or {k: v for k, v in backend.config().items() if k != "instructions"}
            steps: list[dict] = []  # 問過駕駛的，Forge 出錯時留著看打到哪裡

            def on_step(s: dict, steps: list[dict] = steps) -> None:
                steps.append(s)
                log(f"  {s['phase'] or '-'} {s['kind']} → {s['choice']}" + (f"｜{s['error']}" if s["error"] else ""))

            t0 = time.monotonic()
            try:
                r = run_trial(forge.get(), combo, backend, deck=deck, max_decisions=job.max_decisions, strict=job.strict,
                              record=job.out / "trials" / f"trial-{i:03d}{records.SUFFIX}", on_step=on_step)
            except TrialError as e:
                forge.drop()
                r = {"name": combo.name, "status": "fail", "reason": "error", "detail": str(e), "claims": [], "forge_chose": [],
                     "decisions": len(steps), "seconds": round(time.monotonic() - t0, 1), "steps": steps}
            finally:
                backend.close()
            results.append(r)
            state = {"schema": schemas.COMBO, "job": job.raw, "pilot": pilot, "environment": environment,
                     "passed": sum(r["status"] == "pass" for r in results), "total": len(job.combos), "combos": results}
            write_atomic(job.out / "combo.json", json.dumps(state, ensure_ascii=False, indent=1))
            log(f"{combo.name}：{'通過' if r['status'] == 'pass' else '沒通過（' + r['reason'] + '）' + r['detail']}")
    finally:
        forge.drop()
    return state


def _environment(env: ForgeEnv) -> dict | None:
    try:
        from .environment import environment
        return environment(env)
    except Exception:  # noqa: BLE001 — 執行環境只是附帶的紀錄
        return None
