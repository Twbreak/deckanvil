"""產生獨立於實戰評測的五組合成對局，覆蓋回應目錄。"""
import argparse
from pathlib import Path

from ..forge import ForgeEnv
from ..scryfall import CardDB, norm
from ..viewer.recorder import record_games


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("forge", "user", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    env = ForgeEnv(args.forge.resolve(), args.user.resolve())
    db = CardDB(Path("data/cache/cards.json"))
    root = args.out
    root.mkdir(parents=True)
    decks = []
    colors = [
        ("Mountain", "Lightning Bolt|Shock|Goblin Guide|Lightning Strike"),
        ("Island", "Counterspell|Negate|Essence Scatter|Air Elemental"),
        ("Swamp", "Disfigure|Doom Blade|Murder|Black Knight"),
        ("Forest", "Giant Growth|Titanic Growth|Llanowar Elves|Grizzly Bears"),
        ("Plains", "Swords to Plowshares|White Knight|Savannah Lions|Serra Angel"),
    ]
    for i, (land, names) in enumerate(colors):
        cards = names.split("|") + ["Ornithopter", "Memnite", "Steel Overseer", "Signal Pest",
                                    "Vault Skirge", "Gingerbrute"]
        for name in cards + [land]:
            db.cards.setdefault(norm(name), {"name": name})
        path = root / f"{i}.txt"
        path.write_text(f"About\nName Pool {i}\n\nDeck\n20 {land}\n" + "".join(f"4 {n}\n" for n in cards))
        decks.append(path)
    for i, deck in enumerate(decks):
        record_games(env, deck, decks[(i + 1) % len(decks)], games=24, db=db,
                     out_dir=root / str(i), seed=38000 + i * 100, timeout=600)


if __name__ == "__main__":
    main()
