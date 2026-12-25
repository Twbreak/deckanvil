"""假的 Forge jar：只有 deckanvil 會讀的兩個類別檔（ApiType、SpellApiToAi），用來測「AI 沒有邏輯的效果」。

類別檔只做到 deckanvil 讀的部分：檔頭、常數池，後面接一段像位元組碼的資料
（getstatic ApiType.X 接 ldc_w 某個 AI 類別）。Java 載不了它，也不需要。
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

API = "forge/game/ability/ApiType"
CONVERTER = "forge/ai/SpellApiToAi"


class _Pool:
    def __init__(self) -> None:
        self.items: list[bytes] = []
        self.slots = 1  # 常數池從 1 開始編號

    def _add(self, data: bytes, slots: int = 1) -> int:
        index = self.slots
        self.items.append(data)
        self.slots += slots
        return index

    def utf8(self, text: str) -> int:
        raw = text.encode("utf-8")
        return self._add(b"\x01" + len(raw).to_bytes(2, "big") + raw)

    def cls(self, name: str) -> int:
        return self._add(b"\x07" + self.utf8(name).to_bytes(2, "big"))

    def field(self, owner: str, name: str, kind: str) -> int:
        owner_index = self.cls(owner)
        pair = self._add(b"\x0c" + self.utf8(name).to_bytes(2, "big") + self.utf8(kind).to_bytes(2, "big"))
        return self._add(b"\x09" + owner_index.to_bytes(2, "big") + pair.to_bytes(2, "big"))

    def long(self) -> int:
        return self._add(b"\x05" + (7).to_bytes(8, "big"), slots=2)  # 佔兩格，讀的人要跳對

    def build(self, code: bytes = b"") -> bytes:
        return b"\xca\xfe\xba\xbe" + bytes(4) + self.slots.to_bytes(2, "big") + b"".join(self.items) + code


def fake_forge_jar(apis: list[str], unlisted: list[str] = (), cannot: list[str] = ()) -> bytes:
    """apis：這版 Forge 的所有效果。unlisted：對照表裡沒列的。cannot：對照表裡明寫「不能用」的。其他的都有 AI。"""
    api_type = _Pool()
    api_type.long()
    for name in apis:
        api_type.field(API, name, f"L{API};")
    api_type.field(API, "$VALUES", f"[L{API};")
    converter = _Pool()
    converter.utf8("No AI assigned for API: ")
    converter.long()
    normal, never = converter.cls("forge/ai/ability/DrawAi"), converter.cls("forge/ai/ability/CannotPlayAi")
    code = b""
    for name in apis:
        if name not in unlisted:
            ref = converter.field(API, name, f"L{API};")
            code += b"\xb2" + ref.to_bytes(2, "big") + b"\x13" + (never if name in cannot else normal).to_bytes(2, "big") + b"\xb9"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(API + ".class", api_type.build())
        z.writestr(CONVERTER + ".class", converter.build(code))
    return out.getvalue()


def install_fake_forge(folder: Path, cards: dict[str, str], jar: bytes, version: str = "2.0.16") -> None:
    """在 folder 放一個假的 Forge：jar 和 res/cardsfolder/cardsfolder.zip（卡名 → 卡片腳本裡 Name 以外的行）。"""
    (folder / "res" / "cardsfolder").mkdir(parents=True, exist_ok=True)
    (folder / f"forge-gui-desktop-{version}-jar-with-dependencies.jar").write_bytes(jar)
    with zipfile.ZipFile(folder / "res" / "cardsfolder" / "cardsfolder.zip", "w") as z:
        for name, extra in cards.items():
            z.writestr(f"{name[0].lower()}/{name.lower().replace(' ', '_')}.txt", f"Name:{name}\n{extra}")
