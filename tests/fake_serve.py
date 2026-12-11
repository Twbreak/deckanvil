"""模仿 ReplayRecorder --serve 的小程式：測 tourneyrun.ForgePool 的協定、當掉重打、啟動失敗，不用開 Java。

每場比賽座位 0 連贏兩局。比賽有 "bridge"／"agents"（LLM 座位）時，跟 Java 的 AgentSeats 一樣連上 bridge，
每局每個 LLM 座位送 hello、問一題範例決策、回報 outcome，局末送 game_over，整場打完送 bye。環境變數：
- FAKE_SERVE_DIE=1：還沒印 ready 就結束（啟動失敗）。
- FAKE_SERVE_CRASH=<標記檔>：標記檔還不存在時，第一場打完一局就結束行程（並建立標記檔），之後正常。
- FAKE_SERVE_AGENT_GAMES=N：LLM 座位只有前 N 局經過 bridge（模擬座位清單沒跟著換局的錯誤）。
"""

import gzip
import json
import os
import socket
import sys
from pathlib import Path

from deckanvil.pilot.sample import SAMPLE_REQUEST


def say(msg: dict) -> None:
    print("DECKANVIL " + json.dumps(msg, ensure_ascii=False), flush=True)


class Agents:
    """假的 AgentSeats：一場比賽一條連線。"""

    def __init__(self, job: dict):
        host, port = job["bridge"].rsplit(":", 1)
        self.sock = socket.create_connection((host, int(port)))
        self.f = self.sock.makefile("rw", encoding="utf-8", newline="\n")
        self.seats = [a["seat"] for a in job["agents"]]
        self.next_id = 1
        self.limit = int(os.environ.get("FAKE_SERVE_AGENT_GAMES", "99"))

    def send(self, msg: dict) -> None:
        self.f.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.f.flush()

    def game(self, g: int) -> None:
        if g >= self.limit:
            return
        for seat in self.seats:
            self.send({"type": "hello", "game": g, "seat": seat, "players": [], "deck": []})
        for seat in self.seats:
            self.send(dict(SAMPLE_REQUEST, id=self.next_id, seat=seat))
            ans = json.loads(self.f.readline())
            self.send({"type": "outcome", "id": self.next_id, "status": "delegated" if ans.get("delegate") else "ok"})
            self.next_id += 1
        self.send({"type": "game_over", "game": g, "winner": 0, "draw": False, "turns": 5, "ms": 10})

    def close(self) -> None:
        self.send({"type": "bye"})
        self.sock.close()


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
        agents = Agents(job) if job.get("bridge") else None
        names = ["Pilot(1)-A" if agents and 0 in agents.seats else "Ai(1)-A",
                 "Pilot(2)-B" if agents and 1 in agents.seats else "Ai(2)-B"]
        for g in range(2):
            if agents:
                agents.game(g)
            name = f"game-{g:03d}.json.gz"
            with gzip.open(out / name, "wt", encoding="utf-8") as f:
                json.dump({"schema": "deckanvil-replay/1", "game": g, "players": [{"seat": s, "name": n}
                                                                                  for s, n in enumerate(names)],
                           "steps": [], "result": {"winner": 0}}, f)
            say({"type": "game", "id": job["id"], "index": g, "file": name, "winner": 0, "turns": 5, "ms": 10,
                 "steps": 1, "sideboard": [[], []]})
            if crash and not Path(crash).exists():
                Path(crash).write_text(job["id"], encoding="utf-8")
                print("java.lang.OutOfMemoryError: fake", flush=True)
                sys.exit(1)
        if agents:
            agents.close()
        say({"type": "match", "id": job["id"], "wins": [2, 0], "draws": 0, "error": None})


if __name__ == "__main__":
    main()
