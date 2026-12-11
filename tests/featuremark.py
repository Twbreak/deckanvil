"""把測試對到功能清單（docs/features.md）的代號。

    @feature("decks.cover.set")
    def test_set_cover(page): ...

一個測試可以涵蓋好幾個代號。test_feature_list.py 會檢查：清單上標「自動」的每個代號都有測試、
測試用到的代號都在清單上。這樣改版時拿掉或弄壞功能，測試會失敗，不會沒人發現。
"""

from __future__ import annotations


def feature(*ids: str):
    def mark(fn):
        fn.features = (*getattr(fn, "features", ()), *ids)
        return fn

    return mark
