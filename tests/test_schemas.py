"""B4：每種輸出檔都帶 schema，而且每個版本在 docs/formats.md 的變更紀錄裡都有一列。

輸出檔真的帶著 schema 的檢查放在各自的測試：decisions.jsonl、run.json、summary.json、訓練檔在
test_pilot_records.py（CLI 的 deckanvil pilot），tournament.json 和店家賽每一場在 test_tournament_run.py。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from deckanvil import schemas
from deckanvil.forge import Matchup, write_summary
from deckanvil.pilot import records

ROOT = Path(__file__).resolve().parents[1]


def changelog() -> dict[str, str]:
    """docs/formats.md 變更紀錄表：版本 → 那一列的說明。"""
    text = (ROOT / "docs" / "formats.md").read_text(encoding="utf-8")
    section = text.split("## 變更紀錄", 1)[1]
    return {m.group(1): m.group(2) for m in re.finditer(r"^\| `([\w-]+/\d+)` \| [^|]+ \| (.+) \|$", section, re.M)}


def test_every_schema_version_is_in_the_changelog():
    log = changelog()
    missing = [s for s in schemas.ALL if s not in log]
    assert not missing, "schemas.py 的這些版本在 docs/formats.md 的變更紀錄沒有一列：" + "、".join(missing)
    # 升版時舊版本的紀錄要留著：同一個格式的版本號要從 1 連續到目前的版本
    for s in schemas.ALL:
        name, version = s.rsplit("/", 1)
        assert all(f"{name}/{v}" in log for v in range(1, int(version) + 1)), f"{name} 的變更紀錄少了舊版本"


def test_every_format_is_listed():
    text = (ROOT / "docs" / "formats.md").read_text(encoding="utf-8")
    for s in schemas.ALL:
        assert f"| `{s.rsplit('/', 1)[0]}` |" in text, f"docs/formats.md 的格式一覽沒有 {s}"


def test_java_recorder_writes_the_replay_schema():
    java = (ROOT / "src" / "deckanvil" / "java" / "forge-events" / "ReplayRecorder.java").read_text(encoding="utf-8")
    assert f'"schema", "{schemas.REPLAY}"' in java


def test_training_file_uses_the_pilot_schema():
    assert records.SCHEMA == schemas.PILOT


def test_summary_json_has_schema(tmp_path: Path):
    """forge-sim、錄製器、店家賽每一場都用 write_summary 寫 summary.json；forge-sim 另外記執行環境。"""
    write_summary([Matchup("A", "B")], tmp_path)
    data = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert data["schema"] == schemas.SUMMARY and data["matchups"][0]["deck"] == "A" and "environment" not in data
    write_summary([Matchup("A", "B")], tmp_path, environment={"forge": {"version": "2.0.16"}})
    data = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert data["environment"] == {"forge": {"version": "2.0.16"}}
