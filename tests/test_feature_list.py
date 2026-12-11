"""功能清單（docs/features.md）和測試要對得上。

- 清單上標「自動」的代號，tests/ 裡要有測試標 @feature("代號")。
- 測試用到的代號要在清單上（打錯字、功能拿掉了但測試還在，都會抓到）。
- 標「手動」的要寫出步驟。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEATURES = ROOT / "docs" / "features.md"
ROW = re.compile(r"^\|\s*`([^`]+)`\s*\|(.+)\|\s*$")
ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")


def feature_rows() -> list[tuple[str, list[str]]]:
    rows = []
    for line in FEATURES.read_text(encoding="utf-8").splitlines():
        if m := ROW.match(line):
            rows.append((m.group(1), [c.strip() for c in m.group(2).split("|")]))
    return rows


def features_in_tests() -> dict[str, list[str]]:
    """tests/ 底下每個 @feature(...) 用到的代號 → 哪些測試。"""
    out: dict[str, list[str]] = {}
    for path in sorted(ROOT.joinpath("tests").rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            for deco in node.decorator_list:
                if isinstance(deco, ast.Call) and getattr(deco.func, "id", None) == "feature":
                    for arg in deco.args:
                        assert isinstance(arg, ast.Constant) and isinstance(arg.value, str), \
                            f"{path.name}:{deco.lineno} @feature 只能放字串"
                        out.setdefault(arg.value, []).append(f"{path.relative_to(ROOT)}::{node.name}")
    return out


def test_feature_list_is_well_formed():
    rows = feature_rows()
    assert len(rows) > 50, "清單讀不到幾列，格式是不是改了？"
    ids = [fid for fid, _ in rows]
    assert len(ids) == len(set(ids)), f"代號重複：{sorted({i for i in ids if ids.count(i) > 1})}"
    for fid, cells in rows:
        assert ID.match(fid), f"代號格式不對：{fid}"
        assert len(cells) == 3, f"{fid}：要有「功能｜怎樣算正常｜驗證」三欄"
        how = cells[2]
        assert how == "自動" or how.startswith("手動（"), f"{fid}：驗證欄只能是「自動」或「手動（原因）：步驟」"
        if how.startswith("手動"):
            assert "：" in how and len(how.split("：", 1)[1]) >= 10, f"{fid}：手動驗證要寫出步驟"


def test_every_automatic_feature_has_a_test():
    tested = features_in_tests()
    missing = [fid for fid, cells in feature_rows() if cells[2] == "自動" and fid not in tested]
    assert not missing, "這些功能標「自動」，但沒有測試標上 @feature：\n" + "\n".join(missing)


def test_tests_only_use_listed_features():
    listed = {fid for fid, _ in feature_rows()}
    unknown = {fid: where for fid, where in features_in_tests().items() if fid not in listed}
    assert not unknown, "測試用了清單上沒有的代號（打錯字，或功能拿掉了要一起改）：\n" + \
        "\n".join(f"{fid}：{', '.join(where)}" for fid, where in unknown.items())


def test_manual_features_are_not_marked_tested():
    """標手動的功能如果已經有自動測試，就改成「自動」，不然清單會說謊。"""
    tested = features_in_tests()
    both = [fid for fid, cells in feature_rows() if cells[2].startswith("手動") and fid in tested]
    assert not both, "這些功能有自動測試，清單卻標手動：\n" + "\n".join(both)
