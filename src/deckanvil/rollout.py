"""deckanvil rollout：照任務檔（deckanvil-job/1）跑一批對局，給訓練專案用（docs/training-interface.md 的 A2）。

任務檔（JSON；// 後面是說明，實際檔案不能有註解）：

    {
      "schema": "deckanvil-job/1",
      "seed": 12345,          // 可省略：第一次跑時隨機挑一個，記在 rollout.json，續跑沿用
      "games": 20,            // 每一組（配對 × 座位順序）幾局
      "swap_seats": true,     // 每組配對雙方各坐一次（預設 true）
      "parallel": 4,          // 最多同時開幾個 Forge（預設 1）
      "stops": "minimal",     // 可省略：所有 LLM 座位的停點等級，蓋過各自設定裡的
      "timeout": 120,         // 可省略：每局幾秒算逾時（有 LLM 的組預設 7200，Forge AI 對打 120）
      "record": "full",       // 目前只有 full（完整回放）；summary（只留勝負）見 D1
      "out": "results/rollout-xxx",  // 可省略：預設 results/rollout-<任務檔名>
      "pairings": [{"decks": ["decks/a.txt", "decks/b.txt"], "pilots": ["policy:student", "forge"]}],
      "policies": {"student": {"backend": "openai", "base_url": "http://127.0.0.1:8000/v1", "model": "gemma-4-12b"}}
    }

牌組和 out 的相對路徑從目前的資料夾（DeckAnvil 專案）算起，跟其他指令一樣。

駕駛：
- forge：Forge AI（快速，出手前不試算）。
- forge:<難度> 或 forge:<難度>:<風格>：跟對打頁的難度、風格一樣，例如 forge:Hardest 是最難、forge:Hard:Reckless 是困難加莽撞。
  慢很多；試算有時間上限，所以同一個種子重跑不保證一樣。
- policy:<名稱>：任務檔 policies 裡的設定，欄位跟網頁「設定」分頁的 LLM 設定一樣（backend、model、effort、
  base_url、ollama_host、num_ctx、timeout、instructions、stops），另外可以加 keep_prompts（把送出的 prompt
  原文存進訓練檔）、cheatsheet（賽前筆記，不寫是有就用，false 不用，true 找不到會提醒）、hide_opponent（讓模型看不到對手的牌組名稱、身分、玩家名稱）；openai 後端還可以加取樣參數（settings.SAMPLING）。backend 也可以是 forge：走 LLM 駕駛的流程，
  但每題都交給 Forge AI，不花錢，測流程用；或是 pass：什麼都不做（一律讓過、不攻擊、不阻擋），
  評測時當「一定比較弱」的對照組。{"type": "http", "url": …} 是外部策略伺服器（pilot/http_policy.py，docs/policy-server.md）：
  每個決策都轉給它回答，另外可以寫 timeout、stops、model。
- profile:<id>：網頁「設定」分頁存的 LLM 設定（data/pilot-settings.json）。

輸出（results/rollout-<任務檔名>/）：
    rollout.json        任務檔副本、種子、執行環境、每一組的進度（deckanvil-rollout/1）
    matches/m01/        第 1 組配對，座位照任務檔；格式跟對打頁錄的回放一樣（run.json、games/、decisions.jsonl…）
    matches/m01-swap/   同一組配對換邊
每一組的結果 id 是「rollout-…~m01」，網頁的結果列表會列出來、可以回放（見 viewer.runs）。

再跑同一個任務檔會接著跑：已經打完的局跳過，沒打完的局重打。種子、配對、駕駛設定、牌表內容、prompt 版本改過就拒絕，
避免一批結果混了兩種設定；局數、平行數量、逾時可以改（局數加大就是多打幾局）。
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import hashlib
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import schemas
from .environment import environment
from .fileio import write_atomic
from .forge import ForgeEnv, _install_deck, forge_card_index, prepare_card_loading
from .pilot import http_policy, prompt, settings
from .pilot.backends import Backend, ForgeBackend, PassBackend
from .pilot.bridge import GameResult
from .scryfall import CardDB
from .viewer import forgeai, recorder
from .viewer.forgeai import ForgeAi
from .viewer.recorder import RecordedGame, finished_games, new_seed, prune_unfinished

LLM_TIMEOUT = 7200  # 有 LLM 駕駛的組，每局上限秒數（跟 deckanvil pilot 一樣）
FORGE_TIMEOUT = 120  # 雙方 Forge AI
FORGE_LEVEL = "forge:"  # 「forge:難度」或「forge:難度:風格」
_JOB_KEYS = {"schema", "seed", "games", "swap_seats", "parallel", "stops", "timeout", "record", "out", "pairings",
             "policies"}


class JobError(ValueError):
    """任務檔有問題，或跟上次跑的不一樣不能續跑。訊息是給人看的中文。"""


@dataclass
class Group:
    """一組：一個配對的一種座位順序。座位 0 是 decks[0]。"""

    id: str
    pairing: int  # 第幾組配對（從 1 開始）
    swapped: bool
    decks: tuple[Path, Path]
    pilots: tuple[str, str]  # 任務檔裡寫的駕駛
    profiles: dict[int, dict] = field(default_factory=dict)  # LLM 座位 → 駕駛設定（Forge AI 的座位不在裡面）

    @property
    def folder(self) -> str:
        return f"matches/{self.id}"

    @property
    def forge_ai(self) -> dict[int, ForgeAi]:
        """選了難度或風格的 Forge AI 座位，跟 record_games 的 forge_ai 一樣。"""
        return {s: forgeai.parse(x.removeprefix(FORGE_LEVEL)) for s, x in enumerate(self.pilots) if x.startswith(FORGE_LEVEL)}

    def pilot_name(self, seat: int) -> str:
        ai = self.forge_ai.get(seat)
        return ai.label if ai else pilot_name(self.profiles.get(seat))


@dataclass
class Job:
    path: Path
    raw: dict
    seed: int | None
    games: int
    swap_seats: bool
    parallel: int
    stops: str | None
    timeout: int | None
    out: Path
    groups: list[Group]
    # 跟上次跑的不一樣、不能續跑時，最後告訴使用者怎麼辦
    resume_hint: str = "要用新的設定請改任務檔的 out（或刪掉那個資料夾）"


def _sha1(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def _int(raw: dict, key: str, default: int | None, lo: int) -> int | None:
    v = raw.get(key, default)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < lo:
        raise JobError(f"任務檔的 {key} 要是 {lo} 以上的整數（現在是 {v!r}）")
    return v


def _profile(spec: str, policies: dict, stops: str | None, root: Path) -> dict | None:
    """駕駛字串 → 駕駛設定；Forge AI 回傳 None。"""
    if spec == "forge" or (spec.startswith(FORGE_LEVEL) and spec != FORGE_LEVEL):
        return None
    kind, _, name = spec.partition(":")
    if kind == "policy" and name:
        raw = policies.get(name)
        if not isinstance(raw, dict):
            raise JobError(f"駕駛 {spec}：任務檔的 policies 裡沒有「{name}」")
        if http_policy.is_http(raw):
            try:
                return http_policy.normalize(raw, name, stops)
            except settings.SettingsError as e:
                raise JobError(f"駕駛 {spec}：{e}") from None
        if raw.get("backend") in ("forge", "pass"):  # 不呼叫 LLM 的兩種，只在任務檔用，網頁設定沒有
            level = stops or raw.get("stops") or settings.DEFAULT_STOPS
            if level not in settings.STOP_LEVEL_IDS:
                raise JobError(f"駕駛 {spec}：停點等級 {level} 不正確（可用 {'、'.join(settings.STOP_LEVEL_IDS)}）")
            try:
                on = settings.switches(raw, name)
            except settings.SettingsError as e:
                raise JobError(f"駕駛 {spec}：{e}") from None
            on = on if raw["backend"] == "forge" else {}  # pass 不組 prompt
            return {"id": name, "name": name, "backend": raw["backend"], "stops": level, **on}
        try:
            profile = settings.normalize({"id": name, "name": name, **raw})
        except settings.SettingsError as e:
            raise JobError(f"駕駛 {spec}：{e}") from None
    elif kind == "profile" and name:
        try:
            profile = settings.find_profile(root, name)
        except settings.SettingsError as e:
            raise JobError(f"駕駛 {spec}：{e}") from None
    else:
        raise JobError(f"不認得的駕駛 {spec!r}（可用 forge、forge:<難度>、forge:<難度>:<風格>、policy:<名稱>、profile:<網頁設定的 id>）")
    return dict(profile, stops=stops) if stops else profile


def make_backend(profile: dict) -> Backend:
    if profile["backend"] in ("forge", "pass"):
        b: Backend = (ForgeBackend(keep_prompts=bool(profile.get("keep_prompts")))
                      if profile["backend"] == "forge" else PassBackend())
        b.prompts_in_decisions = False
        b.hide_opponent = bool(profile.get("hide_opponent"))
        b.stops = settings.stop_points(profile["stops"])
        return b
    if profile["backend"] == "http":
        b = http_policy.HttpPolicyBackend(profile["url"], float(profile["timeout"]), profile.get("model"))
        b.stops = settings.stop_points(profile["stops"])
        return b
    return settings.make_backend(profile)


def pilot_name(profile: dict | None) -> str:
    """給 run.json 和網頁看的駕駛名稱。"""
    if profile is None:
        return "Forge AI"
    if profile["backend"] == "forge":
        return f"{profile['name']}（全部交給 Forge AI）"
    if profile["backend"] == "pass":
        return f"{profile['name']}（什麼都不做）"
    if profile["backend"] == "http":
        model = profile.get("model")
        return f"{profile['name']}（外部策略{'：' + model if model else ''}）"
    return f"{profile['name']}：{profile['model']}"


def _safe_name(stem: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-.") or "job"


def read_json(path: Path, what: str) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise JobError(f"讀不到{what} {path}：{e}") from None
    except ValueError as e:
        raise JobError(f"{what} {path} 不是正確的 JSON：{e}") from None
    if not isinstance(raw, dict):
        raise JobError(f"{what}要是 JSON 物件")
    return raw


def load_job(path: Path, root: Path = Path(".")) -> Job:
    """讀任務檔並檢查。root 是 DeckAnvil 專案（牌組的相對路徑、網頁的 LLM 設定從這裡找）。"""
    return parse_job(read_json(path, "任務檔"), path, root)


def parse_job(raw: dict, path: Path, root: Path = Path(".")) -> Job:
    """檢查任務檔的內容（評測組也是組好任務檔內容再交給這裡）。path 只用來決定預設的 out 和記在 rollout.json。"""
    if not isinstance(raw, dict):
        raise JobError("任務檔要是 JSON 物件")
    if raw.get("schema") != schemas.JOB:
        raise JobError(f"任務檔的 schema 要是 {schemas.JOB}（現在是 {raw.get('schema')!r}）")
    unknown = sorted(set(raw) - _JOB_KEYS)
    if unknown:
        raise JobError(f"任務檔有不認得的欄位：{'、'.join(unknown)}")
    record = raw.get("record", "full")
    if record != "full":
        raise JobError(f"record 目前只支援 full（完整回放）；{record!r} 還沒做（需求 D1）")
    stops = raw.get("stops")
    if stops is not None and stops not in settings.STOP_LEVEL_IDS:
        raise JobError(f"stops 要是 {'、'.join(settings.STOP_LEVEL_IDS)} 其中一個（現在是 {stops!r}）")
    swap = raw.get("swap_seats", True)
    if not isinstance(swap, bool):
        raise JobError("swap_seats 要是 true 或 false")
    policies = raw.get("policies") or {}
    if not isinstance(policies, dict):
        raise JobError("policies 要是 JSON 物件（名稱 → 駕駛設定）")
    pairings = raw.get("pairings")
    if not isinstance(pairings, list) or not pairings:
        raise JobError("任務檔至少要有一組配對（pairings）")
    groups: list[Group] = []
    for i, p in enumerate(pairings, 1):
        decks = p.get("decks") if isinstance(p, dict) else None
        if not isinstance(decks, list) or len(decks) != 2 or not all(isinstance(d, str) for d in decks):
            raise JobError(f"第 {i} 組配對的 decks 要是兩個牌表路徑")
        pilots = p.get("pilots", ["forge", "forge"])
        if not isinstance(pilots, list) or len(pilots) != 2 or not all(isinstance(x, str) for x in pilots):
            raise JobError(f"第 {i} 組配對的 pilots 要是兩個駕駛（例如 [\"policy:student\", \"forge\"]）")
        paths = tuple(root / d for d in decks)
        for d, full in zip(decks, paths):
            if not full.is_file():
                raise JobError(f"第 {i} 組配對：找不到牌表 {d}")
        profiles = {s: prof for s, x in enumerate(pilots) if (prof := _profile(x, policies, stops, root)) is not None}
        groups.append(Group(f"m{i:02d}", i, False, (paths[0], paths[1]), (pilots[0], pilots[1]), profiles))
        if swap:
            groups.append(Group(f"m{i:02d}-swap", i, True, (paths[1], paths[0]), (pilots[1], pilots[0]),
                                {1 - s: prof for s, prof in profiles.items()}))
    out = root / raw["out"] if raw.get("out") else root / "results" / f"rollout-{_safe_name(path.stem)}"
    return Job(path=path, raw=raw, seed=_int(raw, "seed", None, 0), games=_int(raw, "games", None, 1) or 0,
               swap_seats=swap, parallel=_int(raw, "parallel", 1, 1) or 1, stops=stops,
               timeout=_int(raw, "timeout", None, 10), out=out, groups=groups)


def _group_identity(g: Group, root: Path) -> dict:
    """續跑時要一樣的部分：牌表（路徑和內容）、駕駛設定。"""
    return {"id": g.id, "decks": [_rel(d, root) for d in g.decks], "deck_sha1": [_sha1(d) for d in g.decks],
            "pilots": list(g.pilots), "profiles": {str(s): p for s, p in sorted(g.profiles.items())}}


def _rel(p: Path, root: Path) -> str:
    try:
        return p.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return p.resolve().as_posix()


def check_resume(prev: dict, job: Job, root: Path) -> int:
    """上次的 rollout.json 跟這次的任務檔能不能接著跑；能的話回傳要用的種子，不能就丟 JobError 說明哪裡不一樣。"""
    if prev.get("schema") != schemas.ROLLOUT:
        raise JobError(f"{job.out} 不是批次指令的結果資料夾（rollout.json 的 schema 不對），請換一個 out")
    seed = prev.get("seed")
    if job.seed is not None and job.seed != seed:
        raise JobError(f"種子跟上次不一樣（上次 {seed}，這次 {job.seed}）")
    old = {g["id"]: g for g in prev.get("groups") or []}
    new = [_group_identity(g, root) for g in job.groups]
    problems = []
    if [g["id"] for g in new] != list(old):
        problems.append("配對的數量或換邊設定（swap_seats）改了")
    for g in new:
        o = old.get(g["id"])
        if o is None:
            continue
        if o.get("decks") != g["decks"]:
            problems.append(f"{g['id']} 的牌表改了（上次 {'、'.join(o.get('decks') or [])}）")
        elif o.get("deck_sha1") != g["deck_sha1"]:
            changed = [d for d, a, b in zip(g["decks"], o.get("deck_sha1") or [], g["deck_sha1"]) if a != b]
            problems.append(f"{g['id']} 的牌表內容改過了：{'、'.join(changed)}")
        if o.get("pilots") != g["pilots"]:
            problems.append(f"{g['id']} 的駕駛改了（上次 {'、'.join(o.get('pilots') or [])}）")
        elif o.get("profiles") != g["profiles"]:
            problems.append(f"{g['id']} 的駕駛設定改了（模型、停點、提示詞等）")
    if problems:
        raise JobError(f"任務檔跟 {job.out} 上次跑的不一樣，不能接著跑：" + "；".join(dict.fromkeys(problems))
                       + f"。{job.resume_hint}")
    return int(seed)


def batch_prompt_version(prev: dict | None, job: Job) -> str:
    """這一批的 prompt 格式版本，記在 rollout.json。上次打到一半、之後 prompt.py 升了版，就不能接著跑：
    一批結果會混了兩種 prompt。全部打完的可以再跑（評測只重算 eval.json），版本維持當時的。"""
    old = prompt.recorded_version(prev) if prev else prompt.VERSION
    if old == prompt.VERSION:
        return old
    # 不用 prompt.py 的駕駛（forge、pass、外部策略）跟 prompt 版本無關
    done = [len([x for x in finished_games(job.out / g.folder) if x.index < job.games]) for g in job.groups
            if any(p["backend"] not in ("forge", "pass", "http") or p.get("keep_prompts") for p in g.profiles.values())]
    if not any(done):
        return prompt.VERSION
    if min(done) >= job.games:
        return old
    raise JobError(f"{job.out} 上次用的 prompt 版本是 {old}，現在的是 {prompt.VERSION}，不能接著跑："
                   f"一批結果會混了兩種 prompt。{job.resume_hint}")


def parallel_used(state: dict) -> list[int]:
    """打這一批的局時用過的平行數，照先後；中途改過才會有好幾個。不能看 job.parallel：那是最後一次執行時寫的，
    全部打完後再跑一次（評測只重算 eval.json）就會被蓋掉。舊的 rollout.json 沒有記，只能用它。"""
    used = state.get("parallel_used")
    return list(used) if isinstance(used, list) else [int((state.get("job") or {}).get("parallel") or 1)]


@dataclass
class GroupState:
    group: Group
    games: list[RecordedGame] = field(default_factory=list)  # 已經寫進這一組 run.json 的局，續跑時跳過的就是這些
    error: str | None = None
    warning: str | None = None
    names: tuple[str, str] = ("", "")


def _tally(games: list[RecordedGame]) -> dict:
    w0 = sum(g.winner == 0 for g in games)
    w1 = sum(g.winner == 1 for g in games)
    return {"done": len(games), "wins": [w0, w1], "draws": len(games) - w0 - w1}


def run_rollout(job: Job, env: ForgeEnv, *, db: CardDB, cache_dir: Path = recorder.DEFAULT_CACHE,
                root: Path = Path("."), javac: str | None = None, log: Callable[[str], None] = print,
                cancel: threading.Event | None = None,
                on_pilot_game: Callable[[Group, GameResult, tuple[str, str]], None] | None = None) -> dict:
    """跑任務檔，回傳最後的 rollout.json 內容。cancel 被 set 時停下（打完的局保留，再跑會接著跑）。

    on_pilot_game：有 LLM 座位的局一打完就呼叫，收到（哪一組、那一局的決策統計、雙方牌組名稱），這時那一局的
    decisions.jsonl 和訓練檔都寫好了。好幾組平行時會從不同的執行緒同時呼叫。"""
    for ai in dict.fromkeys(ai for g in job.groups for ai in g.forge_ai.values()):
        if problem := forgeai.problem(env, ai):
            raise JobError(f"{problem}（難度可用 {'、'.join(FORGE_LEVEL + x for x in forgeai.LEVELS)}，"
                           f"後面可以再接風格 {'、'.join(':' + x for x in forgeai.styles(env))}）")
    out = job.out
    state_path = out / "rollout.json"
    prev = None
    if state_path.exists():
        try:
            prev = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise JobError(f"讀不到上次的 {state_path}：{e}") from None
    elif out.exists() and any(out.iterdir()):
        raise JobError(f"{out} 已經有別的東西，請換一個 out")
    seed = check_resume(prev, job, root) if prev else (job.seed if job.seed is not None else new_seed())
    prompt_version = batch_prompt_version(prev, job)
    cancel = cancel or threading.Event()
    created = (prev or {}).get("created") or dt.datetime.now().isoformat(timespec="seconds")
    env_info = environment(env)
    states = {g.id: GroupState(g) for g in job.groups}
    lock = threading.Lock()

    def timeout_for(g: Group) -> int:
        return job.timeout or (LLM_TIMEOUT if g.profiles else recorder.LEVEL_TIMEOUT if any(ai.search for ai in g.forge_ai.values()) else FORGE_TIMEOUT)

    def save(status: str) -> dict:
        groups = []
        for g in job.groups:
            st = states[g.id]
            groups.append({**_group_identity(g, root), "pairing": g.pairing, "swapped": g.swapped,
                           "dir": g.folder, "names": list(st.names), "games": job.games, **_tally(st.games),
                           "error": st.error, "warning": st.warning})
        data = {"schema": schemas.ROLLOUT, "created": created,
                "updated": dt.datetime.now().isoformat(timespec="seconds"), "status": status,
                "job_file": str(job.path), "job": job.raw, "seed": seed, "environment": env_info,
                "prompt_version": prompt_version, "parallel_used": parallels,
                "games_total": job.games * len(job.groups),
                "games_done": sum(min(len(states[g.id].games), job.games) for g in job.groups), "groups": groups}
        write_atomic(state_path, json.dumps(data, ensure_ascii=False, indent=2))
        return data

    out.mkdir(parents=True, exist_ok=True)
    # 先把每一組上次打完的局讀進來、清掉沒打完的局留下的東西
    for g in job.groups:
        gdir = out / g.folder
        done = finished_games(gdir)
        if gdir.exists():
            prune_unfinished(gdir, {x.index for x in done})
        states[g.id].games = done
    parallels = parallel_used(prev) if prev and any(st.games for st in states.values()) else []
    save("running")

    todo = {g.id: [i for i in range(job.games) if i not in {x.index for x in states[g.id].games}] for g in job.groups}
    total_left = sum(len(v) for v in todo.values())
    if not total_left:
        log(f"{out}：{len(job.groups)} 組都已經打完（每組 {job.games} 局）")
        return save("done")
    done_before = job.games * len(job.groups) - total_left
    log(f"{len(job.groups)} 組 × 每組 {job.games} 局，種子 {seed}"
        + (f"；上次已經打完 {done_before} 局，這次打剩下的 {total_left} 局" if done_before else ""))

    # 準備一次：寫 Forge 設定、編譯錄製器、裝牌組、決定卡片載入方式。好幾組同時錄，不能讓每一組各自做
    env.ensure_profile()
    env.deck_dir("Constructed").mkdir(parents=True, exist_ok=True)
    if javac:
        recorder.build_recorder(env, cache_dir / "forge-events", javac)
    else:
        recorder.build_recorder(env, cache_dir / "forge-events")
    index = forge_card_index(env, cache_dir)
    used: set[str] = set()
    installed: dict[Path, tuple[str, str]] = {}
    for g in job.groups:
        for d in g.decks:
            key = d.resolve()
            if key not in installed:
                installed[key] = _install_deck(d, env, "Constructed", db, used, index)
    prepare_card_loading(env, [env.deck_dir("Constructed") / f for _, f in installed.values()], log=log)
    for g in job.groups:
        states[g.id].names = (installed[g.decks[0].resolve()][0], installed[g.decks[1].resolve()][0])
    # 先建一次每個 LLM 座位的駕駛：設定有問題在開 Forge 之前就知道（不呼叫 close：Ollama 的 close 會卸載模型）
    for g in job.groups:
        for p in g.profiles.values():
            make_backend(p)

    done_count = done_before
    grand_total = job.games * len(job.groups)

    def on_game(g: Group, rg: RecordedGame) -> None:
        nonlocal done_count
        with lock:
            done_count += 1
            names = states[g.id].names
            who = "平手" if rg.winner is None else f"{names[rg.winner]} 勝"
            log(f"[{g.id}] 第 {rg.index + 1} 局：{who}（{rg.turns} 回合）  {done_count}／{grand_total}")

    def on_saved(g: Group, games: list[RecordedGame]) -> None:
        """這一組的 run.json 剛寫好（錄製器每組最多每 2 秒寫一次）。rollout.json 跟著它更新，不自己數：
        程式被強制關掉時，兩邊的局數才對得起來。"""
        with lock:
            if len(games) > len(states[g.id].games) and job.parallel not in parallels:
                parallels.append(job.parallel)
            states[g.id].games = games
            try:
                save("running")
            except OSError:
                pass  # 進度寫不進去不影響對局，下次會再寫

    def pilot_game(g: Group, r: GameResult) -> None:
        try:
            on_pilot_game(g, r, states[g.id].names)
        except Exception as e:  # noqa: BLE001 — 在 bridge 的執行緒裡，往上丟會斷掉連線、停掉後面的局
            with lock:
                log(f"[{g.id}] 檢查第 {r.game + 1} 局的決策時出錯：{type(e).__name__}: {e}")

    def run_group(g: Group, games: list[int], procs: int) -> None:
        st = states[g.id]
        previous = [x for x in st.games]
        factory = (lambda: {s: make_backend(p) for s, p in g.profiles.items()}) if g.profiles else None
        try:
            run = recorder.record_games(
                env, g.decks[0], g.decks[1], games=len(games), db=db, out_dir=out / g.folder, seed=seed,
                timeout=timeout_for(g), cache_dir=cache_dir, on_game=lambda rg: on_game(g, rg),
                on_saved=lambda saved: on_saved(g, saved),
                on_pilot_game=(lambda r: pilot_game(g, r)) if on_pilot_game else None,
                pilots={s: g.pilot_name(s) for s in range(2)}, forge_ai=g.forge_ai or None, javac=javac, cancel=cancel,
                parallel=procs, only=games, previous=previous, agent_factory=factory,
                forge_decks=(installed[g.decks[0].resolve()], installed[g.decks[1].resolve()]))
        except Exception as e:  # noqa: BLE001 — 一組失敗不影響其他組，記下原因
            with lock:
                st.error = f"{type(e).__name__}: {e}"
                log(f"[{g.id}] 失敗：{st.error}")
            return
        with lock:
            st.warning = run.warning
            st.error = None
            if run.warning:
                log(f"[{g.id}] 注意：{run.warning}")

    def run_pass(work: dict[str, list[int]]) -> None:
        items = [(g, work[g.id]) for g in job.groups if work.get(g.id)]
        if not items:
            return
        workers = min(job.parallel, len(items))
        procs = max(1, job.parallel // workers)  # 組數比平行數量少時，每一組可以開好幾個 Forge
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rollout") as ex:
            futures = [ex.submit(run_group, g, games, procs) for g, games in items]
            try:
                while not all(f.done() for f in futures):
                    concurrent.futures.wait(futures, timeout=0.5)  # 有逾時，Windows 上按 Ctrl+C 才收得到
            except BaseException:
                cancel.set()
                for f in futures:
                    f.cancel()
                raise

    def missing() -> dict[str, list[int]]:
        return {g.id: [i for i in range(job.games) if i not in {x.index for x in states[g.id].games}]
                for g in job.groups}

    try:
        run_pass(todo)
        left = {k: v for k, v in missing().items() if v}
        if left and not cancel.is_set():
            # 單局出錯（Forge 異常結束、LLM 連線中斷）時，那個行程後面的局也沒打到；沒打到的再跑一次
            n = sum(len(v) for v in left.values())
            log(f"還有 {n} 局沒打完，再試一次")
            done_count = grand_total - n
            for gid in left:
                st = states[gid]
                st.error = None
                # 打到一半的局已經寫了一些決策，重打前要清掉，不然 decisions.jsonl 會有兩份
                prune_unfinished(out / st.group.folder, {x.index for x in st.games})
            run_pass(left)
    except BaseException:
        cancel.set()
        save("cancelled")
        raise
    left_n = sum(len(v) for v in missing().values())
    status = "cancelled" if cancel.is_set() else "done" if not left_n else "incomplete"
    return save(status)
