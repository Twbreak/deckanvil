"""設定 → 顯示的「下載牌組卡圖」的 API：卡片語言是繁中時抓官方繁中版，沒有繁中版的抓英文版。
畫面上的操作（進度、停止、完成訊息）在 tests/e2e/test_e2e_settings.py。"""

import io
import time
import urllib.request
from pathlib import Path

from fastapi.testclient import TestClient

from test_viewer_language import zht  # noqa: F401 — pytest fixture
from test_viewer_server import client, project  # noqa: F401 — pytest fixtures


def _wait(client: TestClient) -> dict:
    for _ in range(500):
        job = client.get("/api/card-images/prefetch").json()
        if job["status"] != "running":
            return job
        time.sleep(0.01)
    raise AssertionError("下載沒有跑完")


def test_prefetch_uses_official_chinese_images(client: TestClient, project: Path, zht, monkeypatch):  # noqa: F811
    calls = []

    def urlopen(req, timeout=0):
        calls.append(req.full_url)
        return io.BytesIO(b'{"data": []}' if req.full_url.endswith("/cards/collection") else b"jpg")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert client.get("/api/card-images/prefetch").json() == {"status": "idle"}
    assert client.post("/api/card-images/prefetch", params={"lang": "xx"}).status_code == 400
    assert client.post("/api/card-images/prefetch", params={"lang": "zht"}).json()["status"] == "running"
    job = _wait(client)
    # 牌組裡 3 張牌，各有完整卡圖和牌桌插畫
    assert {k: job[k] for k in ("status", "total", "downloaded", "existing", "missing", "failed")} == \
        {"status": "done", "total": 6, "downloaded": 6, "existing": 0, "missing": 0, "failed": 0}
    images = [u for u in calls if not u.endswith("/cards/collection")]
    # Lightning Strike 有繁中版：抓繁中卡圖；其他牌沒有繁中版：抓英文版
    assert sorted(u for u in images if "cards.example" in u) == ["https://cards.example/strike-a.jpg",
                                                                 "https://cards.example/strike-n.jpg"]
    assert len([u for u in images if "/cards/named?" in u]) == 4
    assert len(list((project / "data" / "cache" / "images" / "zht").rglob("*.jpg"))) == 2
    # 網頁要卡圖時直接用已經下載好的
    calls.clear()
    r = client.get("/api/card-image", params={"name": "Lightning Strike", "lang": "zht"})
    assert r.status_code == 200 and r.content == b"jpg" and calls == []
