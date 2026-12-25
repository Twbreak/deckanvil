"""執行 Forge 的命令列模擬（sim 模式），統計勝率。

Forge 的使用者資料（牌組、設定、快取）透過 forge.profile.properties 指到專案內的
forge-user/，不會寫進 %APPDATA%。
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .programs import command
from . import schemas
from .cards import forge_name, without_tokens
from .deck import Deck, ascii_hash, parse_deck, to_dck_text
from .fileio import write_atomic
from .scryfall import CardDB, norm
from .stats import wilson

_GAME_WIN = re.compile(r"Game (\d+) ended in (\d+) ms\. (.+?) has won!")
_GAME_DRAW = re.compile(r"Game (\d+) ended in a Draw")
_AI_INDEX = re.compile(r"Ai\((\d+)\)")

# 從 forge.sh 讀不到 JVM 參數時用這組（Java 17+ 需要 --add-opens）
_FALLBACK_JVM_ARGS = [
    "-Dio.netty.tryReflectionSetAccessible=true",
    *[
        x
        for mod in (
            "java.desktop/java.beans",
            "java.desktop/javax.swing.border",
            "java.desktop/javax.swing.event",
            "java.desktop/sun.swing",
            "java.desktop/java.awt.image",
            "java.desktop/java.awt.color",
            "java.desktop/sun.awt.image",
            "java.desktop/javax.swing",
            "java.desktop/java.awt",
            "java.desktop/java.awt.font",
            "java.base/java.util",
            "java.base/java.lang",
            "java.base/java.lang.reflect",
            "java.base/java.text",
            "java.base/jdk.internal.misc",
            "java.base/sun.nio.ch",
            "java.base/java.nio",
            "java.base/java.math",
            "java.base/java.util.concurrent",
            "java.base/java.net",
        )
        for x in ("--add-opens", f"{mod}=ALL-UNNAMED")
    ],
]
_ENCODING_ARGS = ["-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8", "-Dsun.stdout.encoding=UTF-8"]


@dataclass
class ForgeEnv:
    forge_dir: Path
    user_dir: Path
    java: str = "java"
    xmx: str = "3g"
    lazy_cards: bool = True  # 只載入用到的卡片腳本（Forge 啟動快約 9 秒），見 prepare_card_loading

    @property
    def jar(self) -> Path:
        jars = sorted(self.forge_dir.glob("forge-gui-desktop-*-jar-with-dependencies.jar"))
        if not jars:
            raise FileNotFoundError(
                f"{self.forge_dir} 裡找不到 forge-gui-desktop-*-jar-with-dependencies.jar，"
                "請確認 Forge 已解壓縮到這個資料夾"
            )
        return jars[-1]

    def deck_dir(self, fmt: str) -> Path:
        sub = "commander" if fmt.lower() == "commander" else "constructed"
        return self.user_dir / "decks" / sub

    def jvm_args(self) -> list[str]:
        """沿用 Forge 自帶 forge.sh 的 JVM 參數（不同版本需要的 --add-opens 不一樣）。"""
        script = self.forge_dir / "forge.sh"
        if script.exists():
            for line in script.read_text(encoding="utf-8", errors="ignore").splitlines():
                if "-jar" not in line or "java" not in line:
                    continue
                try:
                    tokens = shlex.split(line)
                except ValueError:
                    continue
                starts = [i for i, t in enumerate(tokens) if t.rsplit("/", 1)[-1] in ("java", "java.exe")]
                if starts and "-jar" in tokens:
                    args = tokens[starts[0] + 1 : tokens.index("-jar")]
                    return [a for a in args if "$" not in a and not a.startswith(("-Xmx", "-Dfile.encoding"))]
        return list(_FALLBACK_JVM_ARGS)

    def ensure_profile(self) -> bool:
        """每次啟動 Forge 前呼叫：讓設定檔指到現在的 forge-user，有改才寫，回傳有沒有寫。

        設定檔裡是絕對路徑。專案改名、搬家，或同一份 Forge 換別的 --user-dir 用過之後，舊路徑會讓 Forge
        在原來的位置另外建一個空的資料夾，讀不到牌組和偏好設定，也不會報錯。
        只改這兩個路徑，使用者自己加的其他設定、另外指定的 cacheDir 都留著。"""
        path = self.forge_dir / "forge.profile.properties"
        if not path.exists():
            self.write_profile()
            return True
        user = self.user_dir.resolve().as_posix().rstrip("/") + "/"
        lines = path.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
        now = {k.strip(): v.strip() for k, sep, v in (x.partition("=") for x in lines) if sep}
        want = {"userDir": user}
        if now.get("cacheDir") in (None, now.get("userDir", "").rstrip("/") + "/cache/"):
            want["cacheDir"] = user + "cache/"
        if all(now.get(k) == v for k, v in want.items()):
            return False
        kept = [x for x in lines if x.partition("=")[0].strip() not in want]
        text = "\n".join([*kept, *(f"{k}={v}" for k, v in want.items())]) + "\n"
        write_atomic(path, text.encode("utf-8", errors="surrogateescape"))  # 別的 Forge 可能正要讀
        return True

    def write_profile(self) -> Path:
        user = self.user_dir.resolve().as_posix().rstrip("/") + "/"
        text = (
            # Java 用 ISO-8859-1 讀 .properties，這裡只寫 ASCII
            "# Generated by deckanvil forge-setup: keep Forge user data inside the project\n"
            f"userDir={user}\n"
            f"cacheDir={user}cache/\n"
        )
        path = self.forge_dir / "forge.profile.properties"
        path.write_text(text, encoding="utf-8")
        for sub in ("constructed", "commander"):
            (self.user_dir / "decks" / sub).mkdir(parents=True, exist_ok=True)
        return path


NO_AI = "NoAI:"  # 卡牌索引裡的標記：這張牌只能當咒語施放，而效果鏈裡有 Forge AI 沒有邏輯的效果（後面接效果名稱）
_API_CLASS = "forge/game/ability/ApiType"
_SPELL_API = re.compile(r"\bSP\$\s*(\w+)")
_SUB_ABILITY = re.compile(r"\bSubAbility\$\s*(\w+)")
_ANY_API = re.compile(r"\b(?:SP|AB|DB)\$\s*(\w+)")
_no_ai: dict[tuple[str, str], frozenset[str]] = {}
_no_ai_lock = threading.Lock()


def _class_constants(data: bytes) -> tuple[dict[int, tuple[str, str, str]], dict[int, str]]:
    """Java 類別檔的常數池：{編號: (類別, 欄位名, 型別)}（欄位參照）和 {編號: 類別名}。"""
    if data[:4] != b"\xca\xfe\xba\xbe":
        raise ValueError("不是 Java 類別檔")
    count = int.from_bytes(data[8:10], "big")
    utf8: dict[int, str] = {}
    cls: dict[int, int] = {}
    nat: dict[int, tuple[int, int]] = {}
    refs: dict[int, tuple[int, int]] = {}
    pos, i = 10, 1
    while i < count:
        tag = data[pos]
        if tag == 1:
            size = int.from_bytes(data[pos + 1:pos + 3], "big")
            utf8[i] = data[pos + 3:pos + 3 + size].decode("utf-8", "replace")
            pos += 3 + size
        elif tag in (5, 6):  # long、double 佔兩格
            pos += 9
            i += 1
        elif tag in (3, 4, 9, 10, 11, 12, 17, 18):
            a, b = int.from_bytes(data[pos + 1:pos + 3], "big"), int.from_bytes(data[pos + 3:pos + 5], "big")
            if tag == 9:
                refs[i] = (a, b)
            elif tag == 12:
                nat[i] = (a, b)
            pos += 5
        elif tag in (7, 8, 16, 19, 20):
            if tag == 7:
                cls[i] = int.from_bytes(data[pos + 1:pos + 3], "big")
            pos += 3
        elif tag == 15:
            pos += 4
        else:
            raise ValueError(f"看不懂的常數池項目 {tag}")
        i += 1
    classes = {i: utf8[n] for i, n in cls.items()}
    fields = {i: (classes[c], utf8[nat[n][0]], utf8[nat[n][1]]) for i, (c, n) in refs.items()}
    return fields, classes


def _no_ai_from_classes(api_type: bytes, converter: bytes) -> frozenset[str]:
    """從 ApiType（所有效果）和 SpellApiToAi（效果 → AI 邏輯的對照表）兩個類別檔，找出沒有 AI 邏輯的效果：
    對照表裡沒列的（Forge 會印 No AI assigned for API 然後當成不能用），和明寫對到 CannotPlayAi 的。"""
    every = {name for owner, name, kind in _class_constants(api_type)[0].values()
             if owner == _API_CLASS and kind == f"L{_API_CLASS};"}
    fields, classes = _class_constants(converter)
    api_refs = {i: name for i, (owner, name, _) in fields.items() if owner == _API_CLASS}
    mapped = set(api_refs.values())
    if not every or len(mapped & every) < len(every) / 2:
        return frozenset()  # 對照表不是預期的樣子（Forge 改寫了），寧可不標也不要亂標
    cannot = {i for i, name in classes.items() if name == "forge/ai/ability/CannotPlayAi"}
    explicit = set()
    for at in range(len(converter) - 5):  # 位元組碼：getstatic ApiType.X 緊接著 ldc(_w) CannotPlayAi.class
        if converter[at] != 0xB2:
            continue
        api = api_refs.get(int.from_bytes(converter[at + 1:at + 3], "big"))
        if api and ((converter[at + 3] == 0x13 and int.from_bytes(converter[at + 4:at + 6], "big") in cannot)
                    or (converter[at + 3] == 0x12 and converter[at + 4] in cannot)):
            explicit.add(api)
    return frozenset((every - mapped) | explicit)


def no_ai_apis(env: ForgeEnv) -> frozenset[str]:
    """這版 Forge 裡 AI 沒有邏輯的效果（例如 Empower）。AI 遇到效果鏈裡有這種效果的咒語一律不施放。
    從 jar 讀，依 Forge 安裝記在記憶體；讀不出來就當作沒有。"""
    key = (os.path.normcase(str(env.forge_dir.resolve())), forge_fingerprint(env))
    with _no_ai_lock:
        if key not in _no_ai:
            try:
                with zipfile.ZipFile(env.jar) as z:
                    _no_ai[key] = _no_ai_from_classes(z.read(_API_CLASS + ".class"), z.read("forge/ai/SpellApiToAi.class"))
            except (OSError, KeyError, ValueError, IndexError, zipfile.BadZipFile):
                _no_ai[key] = frozenset()
        return _no_ai[key]


def _uncastable_by_ai(text: str, no_ai: frozenset[str]) -> list[str]:
    """這張牌的每一種施放方式都卡在 AI 沒有邏輯的效果時，回傳那些效果；AI 還有別的辦法打出來就回傳空的。

    只看咒語本身（A:SP$）順著 SubAbility$ 接下去的效果：Forge 的 AI 要整串都願意才會施放。
    永久物不算（施放永久物不看它的異能），模式咒語的各個選項也不算（AI 可以選別的模式）。"""
    lines = text.splitlines()
    types = [x[6:] for x in lines if x.startswith("Types:")]
    if not types or not all(re.search(r"\b(Instant|Sorcery)\b", t) for t in types):
        return []
    svars = {}
    for x in lines:
        if x.startswith("SVar:"):
            key, _, value = x[5:].partition(":")
            svars.setdefault(key, value)
    spells = [x for x in lines if x.startswith("A:") and _SPELL_API.search(x)]
    blocked: set[str] = set()
    for spell in spells:
        found, line, seen = set(), spell, set()
        while line:
            api = _ANY_API.search(line)
            if api and api.group(1) in no_ai:
                found.add(api.group(1))
            sub = _SUB_ABILITY.search(line)
            key = sub.group(1) if sub else None
            line = svars.get(key) if key and key not in seen else None
            seen.add(key)
        if not found:
            return []
        blocked |= found
    return sorted(blocked)


def _parse_card_script(text: str, no_ai: frozenset[str] = frozenset()) -> tuple[str | None, list[str]]:
    name, flags = None, set()
    for line in text.splitlines():
        if line.startswith("Name:") and name is None:
            name = line[5:].strip()
        elif line.startswith("AI:RemoveDeck:"):
            flags.add(line[len("AI:RemoveDeck:"):].strip())
    if no_ai:
        flags.update(NO_AI + api for api in _uncastable_by_ai(text, no_ai))
    return name, sorted(flags)


def deck_tokens(env: ForgeEnv, names: Iterable[str]) -> dict[str, str]:
    """這些牌的卡片腳本會做出的衍生物：名稱（例如 Treasure Token）→ res/tokenscripts/ 的腳本名稱。

    只看腳本裡寫明的 TokenScript$；關鍵字做出來的（例如調查的線索）不會列。讀不到檔案就少列，不算錯。"""
    slug = lambda s: re.sub(r"[^a-z0-9]+", "_", s.lower().replace("'", "").replace(",", "")).strip("_")  # noqa: E731
    wanted = {slug(n.split(" // ")[0]): n.split(" // ")[0] for n in names}
    texts: list[str] = []

    def is_wanted(filename: str, read: Callable[[], str]) -> None:
        stem = filename.rsplit("/", 1)[-1].removesuffix(".txt")
        # 雙面牌的檔名是兩面的名稱接起來，所以比開頭，再看第一行的名稱
        parts = stem.split("_")
        for i in range(len(parts), 0, -1):
            if (name := wanted.get("_".join(parts[:i]))) is not None:
                if _parse_card_script(text := read())[0] == name:
                    texts.append(text)
                return

    folder = env.forge_dir / "res" / "cardsfolder"
    for zp in folder.glob("*.zip"):
        with zipfile.ZipFile(zp) as z:
            for n in z.namelist():
                if n.endswith(".txt"):
                    is_wanted(n, lambda n=n: z.read(n).decode("utf-8", "replace"))
    for p in [*folder.rglob("*.txt"), *custom_cards_dir(env).rglob("*.txt")]:
        is_wanted(p.name, lambda p=p: p.read_text(encoding="utf-8", errors="replace"))
    out: dict[str, str] = {}
    for text in texts:
        for scripts in re.findall(r"TokenScript\$ ([\w,]+)", text):
            for script in scripts.split(","):
                try:
                    name = _parse_card_script((env.forge_dir / "res" / "tokenscripts" / f"{script}.txt")
                                              .read_text(encoding="utf-8", errors="replace"))[0]
                except OSError:
                    continue
                if name:
                    out.setdefault(name, script)
    return out


def no_ai_effects(flags: list[str]) -> list[str]:
    """卡牌索引的標記裡，AI 沒有邏輯、害這張牌不會被施放的效果名稱。"""
    return [f[len(NO_AI):] for f in flags if f.startswith(NO_AI)]


def _stat_parts(path: Path) -> list[object]:
    st = path.stat()
    return [path.name, st.st_size, int(st.st_mtime)]


def forge_fingerprint(env: ForgeEnv) -> str:
    """這份 Forge 安裝的指紋：jar 和卡片腳本 zip 的檔名、大小、修改時間。

    每日快照的 jar 每一版都叫 forge-gui-desktop-<下一版>-SNAPSHOT-jar-with-dependencies.jar，
    只看檔名分不出新舊；換了快照卻沿用舊的卡牌索引，新牌會一直被當成「Forge 沒有」。
    解壓縮會保留壓縮檔裡的修改時間，所以同一版重新安裝指紋不變，資料夾改名也不變。"""
    parts = _stat_parts(env.jar)
    for zp in sorted((env.forge_dir / "res" / "cardsfolder").glob("*.zip")):
        parts += _stat_parts(zp)
    return hashlib.sha1("|".join(map(str, parts)).encode("utf-8")).hexdigest()[:10]


def index_cache_path(env: ForgeEnv, cache_dir: Path = Path("data/cache")) -> Path:
    """這份 Forge 的卡牌索引快取檔（設定頁「快取」用 forge_cards_*.json 找所有版本）。"""
    # 結尾的數字是索引內容的版本：2 起多了 NoAI 標記，舊檔不能沿用
    return cache_dir / f"forge_cards_{env.jar.stem}-{forge_fingerprint(env)}-2.json"


def custom_cards_dir(env: ForgeEnv) -> Path:
    """自己寫的卡片腳本：Forge 會讀 <使用者資料>/custom/cards/，放在 forge-user/ 裡，升級 Forge 不會被刪掉。"""
    return env.user_dir / "custom" / "cards"


def custom_card_index(env: ForgeEnv) -> dict[str, list[str]]:
    """custom/cards/ 裡的卡片腳本（通常只有幾張，每次都重讀，改了馬上生效）。"""
    index: dict[str, list[str]] = {}
    folder = custom_cards_dir(env)
    no_ai = no_ai_apis(env) if folder.is_dir() else frozenset()
    for p in sorted(folder.rglob("*.txt")) if folder.is_dir() else []:
        try:
            name, flags = _parse_card_script(p.read_text(encoding="utf-8", errors="replace"), no_ai)
        except OSError:
            continue
        if name:
            index[norm(name)] = flags
    return index


_base_index: dict[str, dict[str, list[str]]] = {}  # 快取檔路徑 → 索引：同一個行程不用每次重讀 800 KB 的 JSON
_base_index_lock = threading.Lock()


def builtin_card_index(env: ForgeEnv, cache_dir: Path = Path("data/cache")) -> dict[str, list[str]]:
    """只有 Forge 內建的卡片腳本（不含 custom/cards/）。回傳的是記憶體裡共用的那份，不要改它。"""
    cache = index_cache_path(env, cache_dir)
    key = os.path.normcase(str(cache.resolve()))
    with _base_index_lock:
        if key in _base_index:
            return _base_index[key]
        if cache.exists():
            index = json.loads(cache.read_text(encoding="utf-8"))
        else:
            print("建立 Forge 卡牌索引（換 Forge 版本後第一次需要）…", flush=True)
            index = {}
            folder = env.forge_dir / "res" / "cardsfolder"
            scripts: list[str] = []
            for zp in folder.glob("*.zip"):
                with zipfile.ZipFile(zp) as z:
                    scripts += [z.read(i).decode("utf-8", "replace") for i in z.infolist()
                                if i.filename.endswith(".txt")]
            scripts += [p.read_text(encoding="utf-8", errors="replace") for p in folder.rglob("*.txt")]
            no_ai = no_ai_apis(env)
            for text in scripts:
                name, flags = _parse_card_script(text, no_ai)
                if name:
                    index[norm(name)] = flags
            if not index:
                raise FileNotFoundError(f"{folder} 裡沒有卡片腳本，Forge 可能沒有解壓縮完整")
            write_atomic(cache, json.dumps(index, ensure_ascii=False))
        _base_index[key] = index
        return index


def forge_card_index(env: ForgeEnv, cache_dir: Path = Path("data/cache")) -> dict[str, list[str]]:
    """Forge 卡牌資料庫：卡名（小寫）-> AI:RemoveDeck 標記（All＝AI 不會用、Random＝不適合隨機牌組），
    加上 NoAI:<效果>（AI 沒有這個效果的邏輯，這張咒語不會被施放，見 no_ai_apis）。

    Forge 內建的卡片腳本（res/cardsfolder）依 Forge 版本快取，第一次約需數秒；
    再加上 forge-user/custom/cards/ 裡自己寫的腳本（同名時以 Forge 內建的為準）。
    回傳新的 dict，呼叫端可以自己改。
    """
    return {**custom_card_index(env), **builtin_card_index(env, cache_dir)}


# ---------------------------------------------------------------- 延遲載入卡片腳本
#
# Forge 預設每次啟動都把 res/cardsfolder 裡三萬多個卡片腳本全部解析一遍（約 9 秒）。偏好設定
# LOAD_CARD_SCRIPTS_LAZILY=true 改成用到哪張才讀哪張，啟動只要約 2 秒，對局結果一樣。
# 例外：延遲載入時 Forge 是從版本資料（res/editions）找卡名，沒列在任何版本裡的牌（多半是 Arena 限定的
# Alchemy 平衡版「A-…」和新手牌組）找不到，Forge 只在 stderr 印一行就把那張牌從牌組拿掉繼續打。
# 所以開 Forge 前先檢查牌組，用到這種牌時那一次改回完整載入；打完再掃輸出（unsupported_cards）當第二道防線。

LAZY_PREF = "LOAD_CARD_SCRIPTS_LAZILY"
# 版本資料的一行：[收藏編號] [稀有度] 卡名 [@畫家] [$…] 或 卡名|系列
_EDITION_LINE = re.compile(r"^(?:(\S*\d\S*)\s+)?(?:[SCURML]\s+)?(.+?)(?:\s+@.*|\s+\$.*|\|.*)?$")
_UNSUPPORTED = re.compile(r'An unsupported card was requested: "([^"]+)"')
_edition_names: dict[tuple[str, str], frozenset[str]] = {}
_edition_lock = threading.Lock()
_prefs_lock = threading.Lock()


def preferences_path(env: ForgeEnv) -> Path:
    """Forge 的偏好設定檔（Forge 介面改設定也是寫這個檔）。"""
    return env.user_dir / "preferences" / "forge.preferences"


def edition_card_names(env: ForgeEnv) -> frozenset[str]:
    """Forge 版本資料（res/editions/*.txt）列出的卡名，norm 過；分割牌、房間牌的全名和每一半都算。

    延遲載入卡片腳本時 Forge 只找得到這些牌。依 Forge 安裝（forge_fingerprint）記在記憶體。"""
    key = (os.path.normcase(str(env.forge_dir.resolve())), forge_fingerprint(env))
    with _edition_lock:
        if key in _edition_names:
            return _edition_names[key]
        names: set[str] = set()
        for f in sorted((env.forge_dir / "res" / "editions").glob("*.txt")):
            section = None
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1].strip().lower()
                    continue
                if section in (None, "metadata", "tokens", "other"):
                    continue
                m = _EDITION_LINE.match(line)
                if m:
                    name = m.group(2).strip()
                    names.add(norm(name))
                    if " // " in name:
                        names.update(norm(half) for half in name.split(" // "))
        _edition_names[key] = frozenset(names)
        return _edition_names[key]


def dck_card_names(path: Path) -> list[str]:
    """.dck 牌組裡的卡名（不含 [metadata]；去掉「|系列」）。"""
    names, section = [], ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].lower()
            continue
        m = re.match(r"(\d+)\s+(.+)$", line)
        if m and section != "metadata":
            names.append(m.group(2).split("|")[0].strip())
    return names


def lazy_unsafe_cards(env: ForgeEnv, names: list[str]) -> list[str]:
    """延遲載入時 Forge 會找不到的牌：沒列在任何版本資料裡、也不是 custom/cards/ 的自訂牌。"""
    known = edition_card_names(env)
    custom = custom_card_index(env)  # 自訂牌 Forge 一律完整載入，延遲載入也找得到
    return sorted({n for n in names if norm(n) not in known and norm(n) not in custom})


def write_card_loading(env: ForgeEnv, lazy: bool) -> None:
    """把 LOAD_CARD_SCRIPTS_LAZILY 寫進 Forge 的偏好設定檔；其他設定原封不動，已經是這個值就不寫。"""
    path = preferences_path(env)
    want = f"{LAZY_PREF}={'true' if lazy else 'false'}".encode("ascii")
    with _prefs_lock:
        old = path.read_bytes() if path.exists() else b""
        lines = old.splitlines()
        out, found = [], False
        for line in lines:
            if line.split(b"=", 1)[0].strip() == LAZY_PREF.encode("ascii"):
                if not found:
                    out.append(want)
                    found = True
                continue
            out.append(line)
        if not found:
            out.append(want)
        if out == lines:
            return
        newline = b"\r\n" if b"\r\n" in old else b"\n"
        write_atomic(path, newline.join(out) + newline)


def prepare_card_loading(env: ForgeEnv, dck_files: list[Path], log=print) -> bool:
    """開 Forge 之前呼叫：決定這次要不要延遲載入卡片腳本，寫進偏好設定檔。回傳是否延遲載入。

    同一次對打（可能平行開好幾個 Forge）用到的 .dck 要一起傳進來，大家用同一個設定。"""
    if not env.lazy_cards:
        write_card_loading(env, False)
        return False
    names: list[str] = []
    for p in dck_files:
        try:
            names += dck_card_names(p)
        except OSError:  # 牌組檔讀不到的話 Forge 也讀不到，那邊會報錯
            pass
    try:
        unsafe = lazy_unsafe_cards(env, names)
    except OSError as e:
        unsafe = [f"（讀不到 Forge 版本資料：{e}）"]
    if unsafe:
        shown = "、".join(unsafe[:5]) + (f" 等 {len(unsafe)} 張" if len(unsafe) > 5 else "")
        log(f"這次改用完整載入卡片腳本（Forge 啟動多約 9 秒）：{shown} 沒有列在 Forge 的版本資料裡，"
            "只載入用到的牌時 Forge 會找不到")
        write_card_loading(env, False)
        return False
    write_card_loading(env, True)
    return True


def unsupported_cards(text: str) -> list[str]:
    """Forge 輸出裡「找不到這張牌」的卡名：牌組少了這些牌在打，結果不能信。"""
    return sorted(set(_UNSUPPORTED.findall(text)))


def check_deck(names: list[str], index: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """回傳（Forge 沒有的牌, Forge AI 不會用的牌）。分割牌在 Forge 腳本裡以第一半命名。

    AI 不會用＝Forge 自己標記的（AI:RemoveDeck:All），或咒語的效果沒有 AI 邏輯、AI 不會施放的（NoAI）。"""
    missing, ai_weak = [], []
    for name in dict.fromkeys(names):
        key = norm(name.split(" // ")[0])
        if key not in index:
            missing.append(name)
        elif "All" in index[key] or no_ai_effects(index[key]):
            ai_weak.append(name)
    return missing, ai_weak


def ai_never_casts(names: list[str], index: dict[str, list[str]]) -> dict[str, list[str]]:
    """牌組裡 AI 一定不會施放的咒語：卡名 -> 害它不會被施放的效果（AI 沒有那個效果的邏輯）。是 check_deck 第二項的子集。"""
    found = {name: no_ai_effects(index.get(norm(name.split(" // ")[0]), [])) for name in dict.fromkeys(names)}
    return {name: apis for name, apis in found.items() if apis}


MIN_DECK_SIZE = 40  # 構築 60 張、限制賽 40 張；低於 40 張一定是牌表沒貼好


def deck_size_problem(deck: Deck) -> str | None:
    """主牌（含指揮官）張數不合理時回傳原因；空牌組會讓 Forge 開局就判負，勝率全部失真。"""
    total = deck.main_count + sum(e.count for e in deck.commander)
    if total == 0:
        return "沒有任何主牌（檔案是空的，或牌表沒有 Deck 段落）"
    if total < MIN_DECK_SIZE:
        return f"主牌只有 {total} 張（至少要 {MIN_DECK_SIZE} 張）"
    return None


@dataclass
class Tally:
    wins: int = 0
    losses: int = 0
    draws: int = 0
    missing: int = 0  # 預期要跑但沒拿到結果的局數（逾時、錯誤）
    ms: int = 0
    interrupted: bool = field(default=False, repr=False)  # 這批的 Forge 是被 Ctrl+C 結束的

    @property
    def decided(self) -> int:
        return self.wins + self.losses

    def add(self, other: Tally) -> None:
        self.wins += other.wins
        self.losses += other.losses
        self.draws += other.draws
        self.missing += other.missing
        self.ms += other.ms


def parse_output(text: str, name_a: str, name_b: str) -> Tally:
    """解析 Forge sim 的輸出；Ai(1) 是第一副牌組（我方），Ai(2) 是對手。"""
    t = Tally()
    for m in _GAME_WIN.finditer(text):
        t.ms += int(m.group(2))
        winner = m.group(3)
        idx = _AI_INDEX.search(winner)
        if idx:
            first = idx.group(1) == "1"
        elif winner.endswith(name_a) != winner.endswith(name_b):
            first = winner.endswith(name_a)
        else:
            t.missing += 1
            continue
        if first:
            t.wins += 1
        else:
            t.losses += 1
    t.draws = len(_GAME_DRAW.findall(text))
    return t


# Java 收到 Ctrl+C 會以 128+2 結束；Windows 預設的 Ctrl+C 處理是 STATUS_CONTROL_C_EXIT；POSIX 被訊號殺掉是負數
_CTRL_C_EXIT = {130, 0xC000013A, -signal.SIGINT}


def run_chunk(env: ForgeEnv, file_a: str, file_b: str, names: tuple[str, str], games: int,
              fmt: str, quiet: bool, log_path: Path, timeout: int) -> Tally:
    cmd = [env.java, f"-Xmx{env.xmx}", *_ENCODING_ARGS, *env.jvm_args(), "-jar", str(env.jar.resolve()),
           "sim", "-d", file_a, file_b, "-n", str(games), "-f", fmt]
    if quiet:
        cmd.append("-q")
    interrupted = False
    try:
        proc = subprocess.run(command(cmd), cwd=env.forge_dir, capture_output=True, timeout=timeout)
        out, err = proc.stdout, proc.stderr
        note = f"exit code {proc.returncode}"
        interrupted = proc.returncode in _CTRL_C_EXIT
    except subprocess.TimeoutExpired as e:
        out, err = e.stdout or b"", e.stderr or b""
        note = f"逾時（{timeout} 秒），只統計已完成的局"
    text = out.decode("utf-8", "replace")
    missing_cards = unsupported_cards(text + err.decode("utf-8", "replace"))
    if missing_cards:
        print(f"警告：Forge 找不到 {'、'.join(missing_cards)}，{names[0]} 對 {names[1]} 這 {games} 局是少了這些牌打的，"
              f"結果不能信（{log_path}）", flush=True)
    log_path.write_text(
        "$ " + " ".join(cmd) + "\n\n" + text + f"\n\n===== stderr（{note}）=====\n"
        + err.decode("utf-8", "replace"),
        encoding="utf-8",
    )
    t = parse_output(text, *names)
    t.missing += max(0, games - t.decided - t.draws - t.missing)
    t.interrupted = interrupted
    return t


@dataclass
class Matchup:
    deck: str
    opponent: str
    tally: Tally = field(default_factory=Tally)

    @property
    def winrate(self) -> float:
        return self.tally.wins / self.tally.decided if self.tally.decided else 0.0


def _install_deck(path: Path, env: ForgeEnv, fmt: str, db: CardDB, used: set[str],
                  index: dict[str, list[str]]) -> tuple[str, str]:
    """把牌表轉成 Forge 認得的卡名，寫進 forge-user/decks/；回傳（顯示名稱, 檔名）。"""
    deck = parse_deck(path)
    problem = deck_size_problem(deck)
    if not problem:
        db.ensure(e.name for e in deck.main + deck.sideboard + deck.commander)
        deck, tokens = without_tokens(deck, db)
        if tokens:
            print(f"{path.name}：略過衍生物 {'、'.join(tokens)}（對局中會自己產生，不用放進牌表）")
            problem = deck_size_problem(deck)
    if problem:
        raise ValueError(f"{path.name}：{problem}")
    missing, ai_weak = check_deck([forge_name(db.get(e.name)) for e in deck.main + deck.commander], index)
    if missing:
        raise ValueError(f"{path.name}：這個版本的 Forge 沒有這些牌，對打結果會失真：" + "、".join(missing))
    if ai_weak:
        print(f"注意：{path.name} 有 Forge AI 不會用的牌（Forge 標記的，或效果沒有 AI 邏輯、AI 不會施放），勝率會偏低："
              + "、".join(ai_weak))
    filename = dck_filename(path.stem, used)
    text = to_dck_text(deck, rename=lambda name: forge_name(db.get(name)))
    (env.deck_dir(fmt) / filename).write_text(text, encoding="utf-8")
    return deck.name, filename


def dck_filename(stem: str, used: set[str]) -> str:
    """牌表檔名 → forge-user 裡的 .dck 檔名（只用英數字），並記進 used 避免同一次對打撞名。"""
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_") or "deck"
    if not stem.isascii():  # 中文檔名整段會被換掉，加雜湊區分（不然每副都叫 deckanvil_deck.dck，跨次對打互相覆蓋）
        slug = f"{slug}_{ascii_hash(stem)}"
    filename, n = f"deckanvil_{slug}.dck", 2
    while filename in used:
        filename, n = f"deckanvil_{slug}_{n}.dck", n + 1
    used.add(filename)
    return filename


def run_gauntlet(env: ForgeEnv, mine: list[Path], opponents: list[Path], *, games: int, chunk: int,
                 parallel: int, fmt: str, quiet: bool, timeout: int, out_dir: Path,
                 db: CardDB, skip_bad_opponents: bool = False) -> list[Matchup]:
    """skip_bad_opponents：對手牌組有問題（張數不夠、Forge 沒有的牌）時略過那副並印出原因，不整批停下。
    用在沒給 --vs、對手是 decks/ 裡所有其他牌組的時候；我方牌組和明確指定的對手有問題還是直接報錯。"""
    env.deck_dir(fmt).mkdir(parents=True, exist_ok=True)
    (out_dir / "logs").mkdir(parents=True, exist_ok=True)
    used: set[str] = set()
    index = forge_card_index(env)
    testing = {p.resolve() for p in mine}
    installed: dict[Path, tuple[str, str]] = {}
    for p in dict.fromkeys([*mine, *opponents]):
        try:
            installed[p] = _install_deck(p, env, fmt, db, used, index)
        except (OSError, ValueError) as e:
            if not skip_bad_opponents or p.resolve() in testing:
                raise
            print(f"略過對手牌組 {e}", flush=True)
    opponents = [o for o in opponents if o in installed]
    if not opponents:
        raise ValueError("沒有可以用的對手牌組（上面列出了各自的問題）")
    prepare_card_loading(env, [env.deck_dir(fmt) / f for _, f in installed.values()])
    # 留一份這次用的 .dck 在結果資料夾：forge-user 裡的檔案下次對打會被改寫，分析舊結果時要用當時的牌表
    (out_dir / "decks").mkdir(parents=True, exist_ok=True)
    for _, filename in installed.values():
        shutil.copyfile(env.deck_dir(fmt) / filename, out_dir / "decks" / filename)
    # 不同檔案但牌組名稱相同時，summary 和終端機的表格加上檔名才分得出來
    names = Counter(name for name, _ in installed.values())
    labels = {p: (f"{name}（{p.stem}）" if names[name] > 1 else name) for p, (name, _) in installed.items()}

    matchups: dict[tuple[Path, Path], Matchup] = {}
    tasks = []
    for m in mine:
        for o in opponents:
            if m.resolve() == o.resolve():
                continue
            mu = matchups[(m, o)] = Matchup(labels[m], labels[o])
            done = 0
            while done < games:
                size = min(chunk, games - done)
                tasks.append((m, o, len(tasks), size))
                done += size
    if not tasks:
        raise ValueError("沒有可以跑的對局（我方和對手是同一副牌？）")

    total = sum(t[3] for t in tasks)
    print(f"共 {len(matchups)} 組對局、{total} 局，分成 {len(tasks)} 批，同時跑 {parallel} 個 Forge", flush=True)
    finished = 0
    # 按 Ctrl+C 或某一批出錯時，排隊中的批次不能再開 Java（以前 with ThreadPoolExecutor 會等它們全部跑完）。
    # Windows 上主執行緒在無限期等待時收不到 Ctrl+C，要等某一批結束；所以由跑批次的執行緒看 exit code
    # 發現 Forge 是被 Ctrl+C 結束的，就設 stop，下一批開跑前會檢查。
    stop = threading.Event()

    def job(*args):
        if stop.is_set():
            return None
        t = run_chunk(*args)
        if t.interrupted:
            stop.set()
        return t

    pool = ThreadPoolExecutor(max_workers=parallel)
    futures = {}
    for m, o, i, size in tasks:
        (name_m, file_m), (name_o, file_o) = installed[m], installed[o]
        log = out_dir / "logs" / f"{Path(file_m).stem}__vs__{Path(file_o).stem}__{i:03d}.log"
        fut = pool.submit(job, env, file_m, file_o, (name_m, name_o), size, fmt, quiet, log, timeout)
        futures[fut] = (m, o, size)
    pending = set(futures)
    try:
        while pending:
            done, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)  # 有逾時才收得到 Ctrl+C
            for fut in done:
                m, o, size = futures[fut]
                mu = matchups[(m, o)]
                try:
                    result = fut.result()
                except Exception as e:  # noqa: BLE001 — 一批失敗只算這批沒結果，其他批照跑、summary 照寫
                    mu.tally.missing += size
                    print(f"錯誤：{mu.deck} vs {mu.opponent} 有一批（{size} 局）失敗：{type(e).__name__}: {e}",
                          flush=True)
                else:
                    if result is None:  # 已經中斷，這批沒有跑
                        continue
                    mu.tally.add(result)
                finished += size
                t = mu.tally
                print(f"[{finished}/{total}] {mu.deck} vs {mu.opponent}："
                      f"{t.wins} 勝 {t.losses} 敗 {t.draws} 平"
                      + (f"（{t.missing} 局沒結果）" if t.missing else ""), flush=True)
    except KeyboardInterrupt:
        stop.set()
    # 中斷時不等：跑到一半的 Forge 跟我們在同一個主控台，也收到了 Ctrl+C，會自己結束
    pool.shutdown(wait=not stop.is_set(), cancel_futures=True)
    for mu in matchups.values():  # 沒跑到的批次也算沒結果
        t = mu.tally
        t.missing += max(0, games - t.decided - t.draws - t.missing)
    if stop.is_set():
        print(f"\n已中斷：保留已經完成的 {finished} 局，其餘算沒結果", flush=True)
    return list(matchups.values())


def write_summary(results: list[Matchup], out_dir: Path, environment: dict | None = None) -> None:
    """summary.csv 和 summary.json（勝率表）。environment 是執行環境（environment.environment），
    forge-sim 沒有 run.json，記在這裡；錄製器和店家賽記在 run.json。"""
    rows = []
    for mu in results:
        lo, hi = wilson(mu.tally.wins, mu.tally.decided)
        rows.append({
            "deck": mu.deck,
            "opponent": mu.opponent,
            **asdict(mu.tally),
            "winrate": round(mu.winrate, 4),
            "ci_low": round(lo, 4),
            "ci_high": round(hi, 4),
        })
    with (out_dir / "summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (out_dir / "summary.json").write_text(
        json.dumps({"schema": schemas.SUMMARY, "created": dt.datetime.now().isoformat(timespec="seconds"),
                    **({"environment": environment} if environment else {}), "matchups": rows},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
