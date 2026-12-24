"""假的 BranchRunner（Java）：從 stdin 讀工作、照同樣的格式回答。勝負只由（候選的答案、發牌種子）決定。

參數是一個 JSON：{"crash": ["題目|候選|發牌"…], "timeout": […], "diverge": {"<局>": 第幾筆}, "log": 記下收到的工作}
crash_once 在 log 資料夾留記號，只當掉一次。
"""

import hashlib
import json
import os
import sys
from pathlib import Path

opts = json.loads(sys.argv[1])
log = Path(opts["log"])
# 每個行程寫自己的檔案：好幾個行程同時接在同一個檔案後面，Windows 上會互相蓋到
mine = log.with_name(f"{log.stem}-{os.getpid()}.jsonl")


def emit(**m):
    sys.stdout.buffer.write(("DECKANVIL " + json.dumps(m, ensure_ascii=False) + "\n").encode())
    sys.stdout.buffer.flush()


print("Forge 的其他輸出")
emit(type="ready")
for line in sys.stdin.buffer:
    job = json.loads(line)
    with mine.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"pid": os.getpid(), **job}, ensure_ascii=False) + "\n")
    if "target" not in job:
        at = opts.get("diverge", {}).get(job["id"])
        if at is None:
            emit(type="check", id=job["id"], status="ok", reason=None, winner=0, turns=9, ms=5)
        else:
            emit(type="check", id=job["id"], status="diverged", reason="請求跟紀錄不一樣", at=at, ms=5)
        emit(type="done", id=job["id"])
        continue
    for t in job["tasks"]:
        me = f"{job['id']}|{t['candidate']}|{t['deal']}"
        if me in opts.get("crash", []):
            os._exit(1)
        if me in opts.get("crash_once", []) and not (mark := log.with_suffix(f".{t['candidate']}{t['deal']}")).exists():
            mark.touch()
            os._exit(1)
        base = dict(type="playout", id=job["id"], candidate=t["candidate"], deal=t["deal"], ms=7, replay_ms=2,
                    kept=[{"seat": 1, "zone": "hand", "slot": 0, "id": 70, "name": "Island"}],
                    warnings=["opponent_face_down_kept"], deal_id=f"{t['seed']:x}")
        if me in opts.get("timeout", []):
            emit(**base, status="timeout", reason="超過秒數")
            os._exit(4)
        if t["answer"].get("action") == "a99":
            emit(**base, status="illegal", reason="沒有這個動作")
            continue
        h = hashlib.sha256((json.dumps(t["answer"], sort_keys=True) + str(t["seed"])).encode()).digest()
        emit(**base, status="ok", reason=None, winner=h[0] % 2, turns=5 + h[1] % 9, end="AllOpponentsLost",
             losses=[None, "LifeReachedZero"], life=[h[2] % 20, 0])
    emit(type="done", id=job["id"])
