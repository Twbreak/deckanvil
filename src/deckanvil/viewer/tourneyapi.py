"""店家賽分頁的 API：開始／進度／停止、歷史清單、一次店家賽的詳細結果、刪除、Forge 的人格清單。"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ..deck import parse_deck
from ..forge import ForgeEnv, deck_size_problem
from ..pilot import settings as pilot_settings
from ..scryfall import CardDB
from ..tournament import structure_problem
from . import recorder, tourneyrun
from .runs import has_dir, inside, valid_run_id

MAX_EVENTS = 100
MAX_PARALLEL = 8  # 跟 sysinfo.MAX_PARALLEL 一樣


class TourneyPlayer(BaseModel):
    deck: str
    ai: str = tourneyrun.DEFAULT_AI  # Forge 的人格（res/ai/*.ai 的檔名）
    pilot: str = "forge"  # LLM 駕駛的設定 id（設定 → LLM 駕駛）；forge 是用上面的 Forge 人格


class TourneyRequest(BaseModel):
    players: list[TourneyPlayer]  # 每個參賽者一個，第一個是「我」
    swiss_rounds: int
    top_cut: int
    events: int = 10
    sideboard: bool = False
    search: bool = False  # 先試算：用 Forge 人格的參賽者出手前先試打幾次（跟對打頁選程度一樣），比較強也比較慢
    seed: int | None = None
    parallel: int = 3


def register(app: FastAPI, *, root: Path, env: ForgeEnv, db: CardDB, covers, deck_path: Callable[[str], Path],
             trash: Callable[[Path], None], recycle_problem: Callable[[Path], str | None],
             stamp: Callable[[], str], slots=None) -> Callable[[], bool]:
    """掛上店家賽的 API。回傳「有沒有店家賽在跑」的函式（清快取時不能刪掉正在用的錄製器）。

    slots：viewer 共用的 LLM 名額表（跟對打共用，見 pilot/slots.py）。"""
    results = root / "results"
    jobs: dict[str, tourneyrun.TourneyJob] = {}
    cancels: dict[str, threading.Event] = {}
    lock = threading.Lock()

    def running() -> bool:
        with lock:
            return any(j.status == "running" for j in jobs.values())

    def tournament_dir(tid: str) -> Path:
        if not valid_run_id(tid):  # 先看字串再碰檔案系統：\\\\主機\\分享 光是 resolve，Windows 就會連過去
            raise HTTPException(404, "找不到這次店家賽")
        d = (results / tid).resolve()
        if (not tid.startswith(f"{tourneyrun.KIND}-") or d.parent != results.resolve()
                or d.name != tid or not has_dir(results, tid) or tourneyrun.read_tournament(d) is None):
            raise HTTPException(404, "找不到這次店家賽")
        return d

    @app.get("/api/tournament-ai")
    def ai_list() -> list[dict]:
        """Forge 有哪些人格，給參賽者的人格選單用。"""
        return [{"id": n, "label": tourneyrun.AI_LABELS.get(n, n)} for n in tourneyrun.ai_profiles(env)]

    @app.post("/api/tournaments")
    def start(body: TourneyRequest) -> dict:
        if app.state.forge_busy():
            raise HTTPException(409, "Forge 正在安裝或更新，等它完成再開始")
        if app.state.bench_busy():
            raise HTTPException(409, "正在實測同時跑幾個 Forge（設定 → 對打），等它測完再開始")
        if not body.players:
            raise HTTPException(400, "還沒有參賽者")
        if problem := structure_problem(len(body.players), body.swiss_rounds, body.top_cut):
            raise HTTPException(400, problem)
        profiles = set(tourneyrun.ai_profiles(env))
        paths: dict[str, Path] = {}
        players = []
        for k, e in enumerate(body.players):
            who = "我" if k == 0 else f"玩家 {k + 1}"
            if not e.deck:
                raise HTTPException(400, f"{who}：還沒選牌組")
            if e.ai not in profiles:
                raise HTTPException(400, f"{who}：Forge 沒有「{e.ai}」這個人格")
            pilot = None
            if e.pilot != "forge":
                try:
                    pilot = pilot_settings.find_profile(root, e.pilot)
                except pilot_settings.SettingsError:
                    raise HTTPException(400, f"{who}：找不到 LLM 駕駛「{e.pilot}」，請到「設定 → LLM 駕駛」確認") from None
            if e.deck not in paths:
                p = deck_path(e.deck)
                if problem := deck_size_problem(parse_deck(p)):
                    raise HTTPException(400, f"{e.deck}：{problem}，請先到「牌組」頁修正")
                paths[e.deck] = p
            players.append((e.deck, paths[e.deck], e.ai, pilot))
        if not 1 <= body.events <= MAX_EVENTS:
            raise HTTPException(400, f"屆數要在 1～{MAX_EVENTS} 之間")
        if not 1 <= body.parallel <= MAX_PARALLEL:
            raise HTTPException(400, f"同時開的 Forge 要在 1～{MAX_PARALLEL} 個之間")
        if body.seed is not None and not 1 <= body.seed < 2**31 - 1:
            raise HTTPException(400, "亂數種子要是正整數")
        cfg = tourneyrun.TourneyConfig.build(players, body.swiss_rounds, body.top_cut, body.events, body.sideboard,
                                             body.seed if body.seed is not None else recorder.new_seed(), body.parallel,
                                             search=body.search)
        job = tourneyrun.new_job(cfg, uuid.uuid4().hex[:8], stamp())
        cancel = threading.Event()
        with lock:
            if any(j.status == "running" for j in jobs.values()):
                raise HTTPException(409, "已經有一場店家賽在跑，請等它打完或先停止")
            jobs[job.id] = job
            cancels[job.id] = cancel
        runner = tourneyrun.TourneyRunner(env, db, results / job.tournament, cfg, job,
                                          cache_dir=root / "data" / "cache", cancel=cancel, slots=slots)
        job.message = "準備中…"
        threading.Thread(target=tourneyrun.run_job, args=(runner,), daemon=True).start()
        return tourneyrun.job_dict(job)

    @app.get("/api/tournament-jobs")
    def job_list() -> list[dict]:
        """網頁重新整理後用來接回還在跑的店家賽。"""
        with lock:
            items = list(jobs.values())
        return [{"id": j.id, "status": j.status, "tournament": j.tournament, "done": j.done, "total": j.total}
                for j in items]

    @app.get("/api/tournament-jobs/{job_id}")
    def job_status(job_id: str) -> dict:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "找不到這個工作")
        return tourneyrun.job_dict(job)

    @app.post("/api/tournament-jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "找不到這個工作")
        if job.status == "running" and (ev := cancels.get(job_id)) is not None:
            ev.set()
            job.message = "停止中…"
        return tourneyrun.job_dict(job)

    def live() -> set[str]:
        with lock:
            return {j.tournament for j in jobs.values() if j.status == "running"}

    def mark_interrupted(item: dict, running: set[str]) -> dict:
        """存檔寫著還在打、卻沒有工作在跑：沒打完 viewer 就被關掉了。"""
        if item.get("running") and item["id"] not in running:
            item["running"] = False
            item["interrupted"] = True
        return item

    @app.get("/api/tournaments")
    def history() -> list[dict]:
        running = live()
        return [mark_interrupted(x, running) for x in tourneyrun.list_tournaments(results)]

    @app.get("/api/tournaments/{tid}")
    def detail(tid: str) -> dict:
        d = tournament_dir(tid)
        data = mark_interrupted(dict(tourneyrun.read_tournament(d)), live())
        if "themes" not in data:  # 加上主題以前打的店家賽：用資料夾裡的牌表副本現算
            data["themes"] = tourneyrun.deck_themes([inside(d, x.get("snapshot")) for x in data.get("decks", [])],
                                                    [x.get("count", 0) for x in data.get("decks", [])])
        data["decks"] = [dict(x, **covers.get(inside(d, x.get("snapshot")), snapshot=True)) for x in data.get("decks", [])]
        return data

    @app.post("/api/tournaments/{tid}/delete")
    def delete(tid: str) -> dict:
        d = tournament_dir(tid)
        with lock:
            if any(j.tournament == tid and j.status == "running" for j in jobs.values()):
                raise HTTPException(409, "這場店家賽還在打，先停止才能刪除")
        if problem := recycle_problem(d):
            raise HTTPException(400, f"{problem}，刪掉就救不回來，請自己到檔案總管刪除")
        try:
            trash(d)
        except OSError as e:
            raise HTTPException(500, f"移到資源回收筒失敗：{e}") from None
        return {"deleted": tid}

    return running
