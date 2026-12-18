"""同模型、種子、座位與停點的三組配對評測。"""
import argparse
import json
import math
from pathlib import Path

from ..forge import ForgeEnv
from ..scryfall import CardDB, norm
from .backends import OllamaBackend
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


def run(args):
    env = ForgeEnv(args.forge.resolve(), args.user.resolve())
    db = CardDB(Path("data/cache/cards.json"))
    for name in ("Lightning Bolt", "Shock"):
        db.cards.setdefault(norm(name), {"name": name})
    for arm in args.arms:
        for seat in (0, 1):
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
    p.add_argument("--model", default="gemma4:e4b")
    p.add_argument("--host", default="http://127.0.0.1:11434")
    p.add_argument("--games", type=int, default=1)
    p.add_argument("--seed", type=int, default=20261218)
    p.add_argument("--arms", nargs="+", choices=ARMS, default=ARMS)
    args = p.parse_args()
    if "risk" in args.arms and not args.calibration:
        p.error("risk 需要 --calibration")
    run(args)


if __name__ == "__main__":
    main()
