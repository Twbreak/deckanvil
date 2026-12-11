"""模仿 ReplayRecorder --serve 的小程式：測 tourneyrun.ForgePool 的協定、當掉重打、啟動失敗，不用開 Java。

每場比賽座位 0 連贏兩局。環境變數：
- FAKE_SERVE_DIE=1：還沒印 ready 就結束（啟動失敗）。
- FAKE_SERVE_CRASH=<標記檔>：標記檔還不存在時，第一場打完一局就結束行程（並建立標記檔），之後正常。
"""

import gzip
import json
import os
import sys
from pathlib import Path


def say(msg: dict) -> None:
    print("DECKANVIL " + json.dumps(msg, ensure_ascii=False), flush=True)


def main() -> None:
    print("Read cards: 864 files", flush=True)
    if os.environ.get("FAKE_SERVE_DIE"):
        print("Exception in thread main: boom", flush=True)
        sys.exit(1)
    say({"type": "ready"})
    crash = os.environ.get("FAKE_SERVE_CRASH")
    for line in sys.stdin:
        if not line.strip():
            continue
        job = json.loads(line)
        out = Path(job["out"])
        out.mkdir(parents=True, exist_ok=True)
        for g in range(2):
            name = f"game-{g:03d}.json.gz"
            with gzip.open(out / name, "wt", encoding="utf-8") as f:
                json.dump({"schema": "deckanvil-replay/1", "game": g, "players": [], "steps": [],
                           "result": {"winner": 0}}, f)
            say({"type": "game", "id": job["id"], "index": g, "file": name, "winner": 0, "turns": 5, "ms": 10,
                 "steps": 1, "sideboard": [[], []]})
            if crash and not Path(crash).exists():
                Path(crash).write_text(job["id"], encoding="utf-8")
                print("java.lang.OutOfMemoryError: fake", flush=True)
                sys.exit(1)
        say({"type": "match", "id": job["id"], "wins": [2, 0], "draws": 0, "error": None})


if __name__ == "__main__":
    main()
