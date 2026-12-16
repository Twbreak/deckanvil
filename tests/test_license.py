"""授權：專案、安裝檔和網頁上看到的是同一份 GPL-3.0。"""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_license_is_the_same_everywhere():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "GNU GENERAL PUBLIC LICENSE" in text and "Version 3, 29 June 2007" in text
    # 網頁「設定 → 聲明」打開的全文；打包的 exe 也靠這份附上授權
    assert (ROOT / "src/deckanvil/viewer/static/license.txt").read_text(encoding="utf-8") == text
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "GPL-3.0-only" and project["license-files"] == ["LICENSE"]
