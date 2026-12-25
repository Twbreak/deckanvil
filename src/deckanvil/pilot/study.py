"""同模型、種子、座位與停點的三組配對評測。"""
import argparse
import json
import math
import os
from pathlib import Path

from ..forge import ForgeEnv
from ..scryfall import CardDB, norm
from .backends import OllamaBackend, OpenAICompatBackend
from .opponent import COSTS
from .runner import run_pilot
from .settings import stop_points

ARMS = ("off", "mcp", "risk")


def load_factors(path):
    factors = json.loads(path.read_text(encoding="utf-8"))["factors"]
    if set(factors) != set(COSTS) or any(type(x) not in (float, int) or not math.isfinite(x) or x <= 0
                                         for x in factors.values()):
        raise ValueError("校準係數不完整或無效")
    return factors


class StudyPilot(OllamaBackend):
    def config(self):
        return dict(super().config(), risk=self.risk, temperature=0, sample_seed=self.sample_seed,
                    calibration=self.calibration)

    def _post(self, path, body, timeout=None):
        if path == "/api/chat":
            body["options"].update(temperature=0, seed=self.sample_seed)
        return super()._post(path, body, timeout)


class LocalStudyPilot(OpenAICompatBackend):
    """本機 vLLM。把呼叫次數與實際回傳分開，不替模型挑選路線。"""

    def config(self):
        return dict(super().config(), risk=self.risk, sample_seed=self.sampling["seed"],
                    calibration=self.calibration, strict_pilot=True)

    def decide_with_tools(self, req, rpc):
        calls = []

        def counted(method, params):
            if method == "tools/call" and params.get("name") == "forge_simulate":
                calls.append(len(params["arguments"]["lines"]))
            return rpc(method, params)

        decision = super().decide_with_tools(req, counted)
        if decision.response is not None:
            decision.response["simulation_calls"] = calls
        return decision


def run_local(args, env, db):
    from concurrent.futures import ThreadPoolExecutor
    from ..forge import _install_deck, forge_card_index, prepare_card_loading
    from ..viewer.recorder import build_recorder, record_games
    from .runner import pilot_label

    if not args.model or args.games < 1 or args.jobs < 1:
        raise ValueError("必須指定模型，局數與平行數至少為 1")
    factors = load_factors(args.calibration) if "risk" in args.arms else None
    tasks = [(arm, seat) for arm in args.arms for seat in args.seats]
    if len(set(tasks)) != len(tasks) or any((args.out / f"{a}-{s}").exists() for a, s in tasks):
        raise ValueError("評測組別重複或輸出已存在")
    build_recorder(env)
    index = forge_card_index(env, Path("data/cache"))
    used = set()
    decks = [args.deck, args.opponent]
    installed = [_install_deck(deck, env, "Constructed", db, used, index) for deck in decks]
    prepare_card_loading(env, [env.deck_dir("Constructed") / file for _, file in installed])

    def play(task):
        arm, seat = task
        folder = args.out / f"{arm}-{seat}"
        pilot = LocalStudyPilot(
            args.model, base_url=args.base_url, instructions="請用單行緊湊 JSON，不要換行或縮排。理由與筆記各用一句短句。",
            sampling={"temperature": 0, "seed": args.seed, "max_tokens": 2048, "repetition_penalty": 1.08,
                      "chat_template_kwargs": {"enable_thinking": False}},
        )
        pilot.hide_opponent = True
        pilot.tactics = arm != "off"
        pilot.risk = arm == "risk"
        pilot.calibration = factors if pilot.risk else None
        pilot.stops = stop_points("minimal")
        print("start", arm, seat, flush=True)
        order = [seat, 1 - seat]
        run = record_games(env, *(decks[i] for i in order), games=args.games, db=db, seed=args.seed,
                           agents={seat: pilot}, pilots={seat: pilot_label(pilot), 1-seat: "Forge AI"},
                           forge_decks=tuple(installed[i] for i in order), out_dir=folder, timeout=1800,
                           on_game=lambda g: print(arm, seat, g.index, g.winner, g.turns, flush=True))
        if run.warning or len(run.games) != args.games:
            raise RuntimeError(f"{folder} 評測未完成 {run.warning}")
        print("done", arm, seat, flush=True)

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(play, tasks))


def run(args):
    env = ForgeEnv(args.forge.resolve(), args.user.resolve())
    db = CardDB(Path("data/cache/cards.json"))
    for name in ("Lightning Bolt", "Shock"):
        db.cards.setdefault(norm(name), {"name": name})
    if args.vllm:
        return run_local(args, env, db)
    for arm in args.arms:
        for seat in args.seats:
            folder = args.out / f"{arm}-{seat}"
            if folder.exists():
                raise ValueError(f"已存在 {folder}")
            pilot = StudyPilot(model=args.model, host=args.host, effort="low", num_ctx=16384)
            pilot.think = False
            pilot.unload = False
            pilot.sample_seed = args.seed
            pilot.hide_opponent = True
            pilot.tactics = arm != "off"
            pilot.risk = arm == "risk"
            pilot.stops = stop_points("minimal")
            if pilot.risk:
                pilot.calibration = load_factors(args.calibration)
            decks = [args.deck, args.opponent]
            if seat:
                decks.reverse()
            print(arm, seat, flush=True)
            run_pilot(env, *decks, pilot, games=args.games, seed=args.seed, seat=seat, db=db,
                      out_dir=folder, timeout=1800)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("forge", "user", "out"):
        p.add_argument("--" + k, type=Path, required=True)
    p.add_argument("--deck", type=Path, default=Path("decks/example-mono-red.txt"))
    p.add_argument("--opponent", type=Path, default=Path("benches/risk-burn.txt"))
    p.add_argument("--calibration", type=Path)
    p.add_argument("--model")
    p.add_argument("--host", default="http://127.0.0.1:11434")
    p.add_argument("--games", type=int, default=1)
    p.add_argument("--seed", type=int, default=20261218)
    p.add_argument("--arms", nargs="+", choices=ARMS, default=ARMS)
    p.add_argument("--vllm", action="store_true", help="用 OpenAI 相容伺服器（vLLM、llama-server…），位址看 --base-url")
    p.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--seats", nargs="+", type=int, choices=(0, 1), default=(0, 1))
    args = p.parse_args()
    args.model = args.model or ("gemma-4-12b" if args.vllm else "gemma4:e4b")
    if args.vllm:
        os.environ["DECKANVIL_STRICT_PILOT"] = "1"
    if "risk" in args.arms and not args.calibration:
        p.error("risk 需要 --calibration")
    run(args)


if __name__ == "__main__":
    main()
