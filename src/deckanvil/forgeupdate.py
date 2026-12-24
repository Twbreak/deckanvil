"""安裝、升級 Forge（deckanvil forge-update）。

- 正式版（預設）：GitHub 上 Card-Forge/forge 最新的 release，大約每 6～8 週一版。
- 開發人員模式（--dev）：每日快照（daily-snapshots 這個 pre-release）。新系列的牌最早出現在這裡，但比較不穩定。

流程：下載 forge-installer-<版本>.tar.bz2 → 解壓縮到 Forge 資料夾旁邊的 <forge>.staging/ →
跑 forgecheck 的整套檢查（索引、編譯錄製器和 LLM 駕駛、sim／錄製器／LLM 駕駛各試打一局）→ 全部通過才換上去。原本的 Forge 改名成 <forge>.previous/
（只留一份），--rollback 可以換回來。任何一步失敗，原本的 Forge 都不會被動到。

解壓縮時略過 DeckAnvil 用不到的檔案（SLIM_SKIP），裝好後不到完整版的一半大；--full 全部保留。只在安裝和更新時生效，
不會去刪已經裝好的 Forge 裡的檔案。

卡牌索引和錄製器的編譯檔依 Forge 指紋（forge.forge_fingerprint）分開存，換版本後自動重建。
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import os
import posixpath
import re
import shutil
import tarfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from .programs import which
from .forge import ForgeEnv, _parse_card_script, builtin_card_index, check_deck, custom_cards_dir, forge_card_index
from .forgecheck import REPORT_DIR, SMOKE_DECKS, BLAME, run_checks
from .scryfall import CardDB, norm

REPO = "Card-Forge/forge"
API = f"https://api.github.com/repos/{REPO}"
HEADERS = {"Accept": "application/vnd.github+json", "User-Agent": "deckanvil"}  # 不放個人資訊
SNAPSHOT_TAG = "daily-snapshots"
INFO_FILE = "deckanvil-forge.json"  # 寫在 Forge 資料夾裡：用 forge-update 裝的是哪個頻道、哪個檔案
STAGING_MARK = ".deckanvil-staging"  # 有這個檔案的暫存資料夾才可以整個刪掉
CHANNEL_NAMES = {"release": "正式版", "snapshot": "每日快照"}

_INSTALLER = re.compile(r"^forge-installer-(.+)\.tar\.bz2$")
_JAR = re.compile(r"^forge-gui-desktop-(.+)-jar-with-dependencies\.jar$")
_JAR_GLOB = "forge-gui-desktop-*-jar-with-dependencies.jar"

Log = Callable[[str], None]
Opener = Callable[..., object]

# 精簡安裝（預設）不解壓縮的檔案和理由。路徑從 Forge 的根資料夾算起，* 不跨資料夾；寫資料夾就包含底下全部。
# 只列確定用不到的：新版 Forge 多出來或改名的東西對不上這裡，會照常解壓縮。
# 依據是 2.0.16 的 forge-gui-desktop jar（對打、sim、錄製器和 Forge 桌面視窗都用它）：
# - res/skins 不能略過：桌面視窗找不到預設外觀會直接丟例外（FSkin.loadLight 的 Cannot find default skin），開不起來。
# - res/music 也留著：少了只是沒聲音，但桌面視窗預設會放背景音樂。
SLIM_SKIP: tuple[tuple[str, str], ...] = (
    ("forge-gui-mobile-dev-*.jar", "手機版介面和冒險模式的程式；對打和桌面視窗用的是 forge-gui-desktop-*.jar"),
    ("forge-adventure.*", "冒險模式的啟動檔，開的是上面那個 jar"),
    ("res/adventure", "冒險模式的地圖、圖片和音樂，只有上面那個 jar 會讀"),
    ("adventure-editor-*.jar", "冒險模式的地圖編輯器，獨立的程式"),
    ("adventure-editor.*", "冒險模式地圖編輯器的啟動檔"),
    ("gdx-particle-editor.jar", "做粒子特效的工具，獨立的程式"),
    ("res/languages/cardnames-*.txt", "卡名和敘述的翻譯，只有 Forge 介面設成英文以外的語言才會讀；沒有檔案時顯示英文"),
    ("docs", "Forge 的說明文件，程式不會讀；網路上的 Forge wiki 看得到"),
)
SLIM_SUMMARY = "冒險模式、開發工具、卡名翻譯和說明文件"  # 給使用者看的，跟上面的清單一起改


@dataclass
class Release:
    """GitHub 上可以下載的一版 Forge。"""
    channel: str  # release／snapshot
    tag: str
    asset: str  # 檔名，例如 forge-installer-2.0.16.tar.bz2
    url: str
    size: int
    published: str  # ISO 時間（每日快照的 tag 一直沿用，用檔案的上傳時間）
    digest: str | None = None  # "sha256:…"，GitHub 有提供時用來驗證下載

    @property
    def version(self) -> str:
        m = _INSTALLER.match(self.asset)
        return m.group(1) if m else self.asset


@dataclass
class Installed:
    """目前裝的 Forge。asset 只有用 forge-update 裝的才知道（自己解壓縮的只能看 jar 檔名）。"""
    version: str
    channel: str
    asset: str | None = None
    slim: bool | None = None  # True 精簡版、False 用 --full 裝的完整版；None：自己解壓縮，或有精簡版之前裝的
    size: int | None = None  # 裝好後佔多少 bytes
    skipped: int | None = None  # 略過了多少 bytes


@dataclass
class Extracted:
    """解壓縮的結果。"""
    root: Path  # Forge 的根資料夾
    slim: bool
    size: int  # 解出來的檔案在磁碟上佔多少 bytes（_disk_size）
    skipped_files: int = 0
    skipped_bytes: int = 0


def staging_dir(forge_dir: Path) -> Path:
    return forge_dir.with_name(forge_dir.name + ".staging")


def backup_dir(forge_dir: Path) -> Path:
    return forge_dir.with_name(forge_dir.name + ".previous")


def looks_like_forge(folder: Path) -> bool:
    return folder.is_dir() and any(folder.glob(_JAR_GLOB))


# ---------------------------------------------------------------- 查版本


def fetch_release(channel: str = "release", opener: Opener = urllib.request.urlopen) -> Release:
    """查 GitHub 上最新的正式版（releases/latest）或每日快照（daily-snapshots 這個 tag）。"""
    url = f"{API}/releases/latest" if channel == "release" else f"{API}/releases/tags/{SNAPSHOT_TAG}"
    try:
        with opener(urllib.request.Request(url, headers=HEADERS), timeout=30) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"查不到 Forge 的{CHANNEL_NAMES[channel]}（GitHub 回應 {e.code}）") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RuntimeError(f"連不上 GitHub，查不到 Forge 的版本：{e}") from None
    assets = [a for a in data.get("assets", []) if _INSTALLER.match(a.get("name", ""))]
    if not assets:
        raise RuntimeError(f"GitHub 上 Forge 的{CHANNEL_NAMES[channel]}（{data.get('tag_name')}）"
                           "沒有 forge-installer-*.tar.bz2 可以下載")
    a = max(assets, key=lambda a: a.get("updated_at") or "")  # 每日快照偶爾會同時掛好幾天的檔案
    return Release(channel=channel, tag=data.get("tag_name", ""), asset=a["name"], url=a["browser_download_url"],
                   size=int(a.get("size") or 0), published=a.get("updated_at") or data.get("published_at") or "",
                   digest=a.get("digest"))


def installed(forge_dir: Path) -> Installed | None:
    jars = sorted(forge_dir.glob(_JAR_GLOB)) if forge_dir.is_dir() else []
    if not jars:
        return None
    m = _JAR.match(jars[-1].name)
    version = m.group(1) if m else jars[-1].name
    info: dict = {}
    try:
        info = json.loads((forge_dir / INFO_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    channel = info.get("channel") or ("snapshot" if "SNAPSHOT" in version.upper() else "release")
    return Installed(version=info.get("version") or version, channel=channel, asset=info.get("asset"),
                     slim=info.get("slim"), size=info.get("size"), skipped=info.get("skipped_bytes"))


def describe(inst: Installed | None) -> str:
    if inst is None:
        return "還沒有安裝"
    kind = {True: "，精簡", False: "，完整"}.get(inst.slim, "")
    return f"{inst.version}（{CHANNEL_NAMES.get(inst.channel, inst.channel)}{kind}）"


def _mb(size: int) -> str:
    return f"{size / 2**20:,.0f} MB"


def size_note(inst: Installed | None) -> str | None:
    """裝好後佔多少、略過了多少（命令列和網頁共用）；不是用 forge-update 裝的不知道，回傳 None。"""
    if inst is None or inst.size is None:
        return None
    if not inst.skipped:
        return f"佔 {_mb(inst.size)}"
    return f"佔 {_mb(inst.size)}，略過了 {_mb(inst.skipped)} DeckAnvil 用不到的檔案（{SLIM_SUMMARY}）"


def decide(current: Installed | None, latest: Release, force: bool = False) -> tuple[bool, str]:
    """要不要裝 latest：回傳（要裝, 說明）。"""
    name = CHANNEL_NAMES[latest.channel]
    if current is None:
        return True, f"安裝 Forge {latest.version}（{name}）"
    if current.asset:
        same = current.asset == latest.asset
    else:  # 自己解壓縮的：正式版看 jar 上的版本號；每日快照的 jar 每天同名，分不出來，當作要更新
        same = current.channel == latest.channel == "release" and current.version == latest.version
    if same and not force:
        return False, f"已經是最新的{name}，不用更新"
    if current.channel == "snapshot" and latest.channel == "release" and not force:
        return False, ("目前裝的是每日快照（開發人員模式），通常比正式版新，所以不會自動換回正式版。"
                       "要換回正式版請加 --force；要更新快照請加 --dev")
    if same:
        return True, f"重新安裝 Forge {latest.version}（{name}）"
    return True, f"Forge {current.version} → {latest.version}（{name}）"


# ---------------------------------------------------------------- 下載、解壓縮


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _expected_sha256(release: Release) -> str | None:
    d = release.digest or ""
    return d.split(":", 1)[1].lower() if d.lower().startswith("sha256:") else None


def download(release: Release, dest_dir: Path, *, opener: Opener = urllib.request.urlopen,
             progress: Callable[[int, int], None] | None = None) -> Path:
    """下載到 dest_dir/<檔名>；已經下載過（大小、雜湊都對）就直接用。先寫 .part，完整了才改名。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / release.asset
    want = _expected_sha256(release)
    if target.exists() and (not release.size or target.stat().st_size == release.size) \
            and (not want or _sha256(target) == want):
        return target
    part = target.with_name(target.name + ".part")
    h = hashlib.sha256()
    done = 0
    try:
        req = urllib.request.Request(release.url, headers={"User-Agent": HEADERS["User-Agent"]})
        with opener(req, timeout=60) as r, part.open("wb") as f:
            total = release.size or int(getattr(r, "headers", {}).get("Content-Length") or 0)
            while chunk := r.read(1 << 20):
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except (urllib.error.URLError, OSError) as e:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"下載 {release.asset} 失敗：{e}") from None
    if release.size and done != release.size:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"下載 {release.asset} 不完整（{done:,}／{release.size:,} bytes），請再試一次")
    if want and h.hexdigest() != want:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"下載的 {release.asset} 雜湊值不符，檔案可能損毀，請再試一次")
    os.replace(part, target)
    return target


def _clear_staging(staging: Path) -> None:
    if not staging.exists():
        return
    if not (staging / STAGING_MARK).exists():
        raise RuntimeError(f"{staging} 已經存在，但不是 forge-update 建的暫存資料夾，請確認裡面沒有要的東西後自己刪掉")
    shutil.rmtree(staging)


def remove_staging(staging: Path) -> None:
    """只刪 forge-update 自己建的暫存資料夾（有 STAGING_MARK）；別人的同名資料夾不碰。"""
    if (staging / STAGING_MARK).exists():
        shutil.rmtree(staging, ignore_errors=True)


def find_root(folder: Path) -> Path:
    """壓縮檔可能直接是 Forge 的檔案，也可能多包一層資料夾：找有 forge-gui-desktop-*.jar 的那層。"""
    if looks_like_forge(folder):
        return folder
    subs = [p for p in folder.iterdir() if p.is_dir() and looks_like_forge(p)]
    if len(subs) == 1:
        return subs[0]
    raise RuntimeError(f"壓縮檔裡找不到 {_JAR_GLOB}，可能不是 Forge 的桌面版")


def _path_parts(name: str) -> list[str]:
    return [p for p in name.split("/") if p not in ("", ".")]


def skipped_by(parts: list[str]) -> str | None:
    """精簡安裝要略過的話，回傳對到 SLIM_SKIP 的哪一項；parts 是從 Forge 根資料夾算起的路徑。"""
    for pattern, _ in SLIM_SKIP:
        want = pattern.split("/")
        if len(parts) >= len(want) and all(map(fnmatchcase, parts, want)):
            return pattern
    return None


def _maybe_skipped(name: str) -> bool:
    """壓縮檔可能多包一層資料夾（find_root），解到一半還不知道有沒有，所以少一層也算；全部解完再核對一次。"""
    parts = _path_parts(name)
    return bool(skipped_by(parts) or skipped_by(parts[1:]))


def _link_target(member: tarfile.TarInfo) -> str | None:
    """連結指到壓縮檔裡的哪個路徑（符號連結從自己的資料夾算起，硬連結從最上層算起）；不是連結就是 None。"""
    if member.issym():
        return posixpath.normpath(posixpath.join(posixpath.dirname(member.name), member.linkname))
    return posixpath.normpath(member.linkname) if member.islnk() else None


def _put_back(tar: tarfile.TarFile, payload: Path, skipped: list[tarfile.TarInfo], path: str) -> None:
    """把略過的 path（檔案或整個資料夾）補解出來；裡面的連結又指到別的略過的檔案時一起補。"""
    path = posixpath.normpath(path)
    found = [m for m in skipped if f"{posixpath.normpath(m.name)}/".startswith(f"{path}/")]
    skipped[:] = [m for m in skipped if m not in found]
    for member in found:
        if target := _link_target(member):
            _put_back(tar, payload, skipped, target)
        tar.extract(member, payload, filter="data")


def _disk_size(members: list[tarfile.TarInfo]) -> int:
    """這些檔案在磁碟上佔多少：每個檔案以 4 KB 為單位（APFS、NTFS、ext4 的預設值）。Forge 有一萬多個小檔案，
    直接加檔案大小會少算三成。"""
    return sum(-(-m.size // 4096) * 4096 for m in members if m.isreg())


def extract(archive: Path, staging: Path, progress: Callable[[int], None] | None = None, *,
            slim: bool = True) -> Extracted:
    """解壓縮到 staging/payload/（先清掉上次留下的）。slim：略過 SLIM_SKIP 的檔案，根本不寫到磁碟。

    Forge 一定在 staging 底下的子資料夾：換上去時只搬那一層，標記檔留在 staging，之後才能安全地整個刪掉。

    一個成員一個成員解：bz2 不能往回跳，extractall 會先掃過一次所有成員再回頭解，要解壓兩次。
    filter="data" 擋掉絕對路徑、../、連結到外面等危險的成員。

    留下來的連結指到略過的檔案時，最後把那個檔案補解出來（要從頭再解壓一次，但 Forge 目前沒有這種連結）。"""
    _clear_staging(staging)
    staging.mkdir(parents=True)
    (staging / STAGING_MARK).write_text("deckanvil forge-update 的暫存資料夾，可以整個刪掉\n", encoding="utf-8")
    payload = staging / "payload"
    skipped: list[tarfile.TarInfo] = []
    links: list[tarfile.TarInfo] = []
    try:
        with tarfile.open(archive, "r:*") as tar:
            for n, member in enumerate(tar, 1):
                target = _link_target(member)
                if slim and _maybe_skipped(member.name):
                    skipped.append(member)
                elif slim and target and _maybe_skipped(target):
                    links.append(member)
                else:
                    tar.extract(member, payload, filter="data")
                if progress and n % 2000 == 0:
                    progress(n)
            for link in links:
                _put_back(tar, payload, skipped, _link_target(link) or "")
                tar.extract(link, payload, filter="data")
            root = find_root(payload)
            top = list(root.relative_to(payload).parts)
            for member in list(skipped):  # 其實不在 Forge 根資料夾的那個位置：不該略過
                parts = _path_parts(member.name)
                if (parts[:len(top)] != top or not skipped_by(parts[len(top):])) and member in skipped:
                    _put_back(tar, payload, skipped, member.name)
            skipped_bytes = _disk_size(skipped)
            size = _disk_size(tar.getmembers()) - skipped_bytes
        return Extracted(root, slim, size, sum(m.isreg() for m in skipped), skipped_bytes)
    except (tarfile.TarError, OSError, EOFError) as e:
        remove_staging(staging)
        raise RuntimeError(f"解壓縮 {archive.name} 失敗：{e}") from None
    except RuntimeError:
        remove_staging(staging)
        raise


def write_info(root: Path, release: Release, got: Extracted | None = None) -> None:
    (root / INFO_FILE).write_text(json.dumps({
        "channel": release.channel,
        "version": release.version,
        "asset": release.asset,
        "tag": release.tag,
        "published": release.published,
        "installed": dt.datetime.now().isoformat(timespec="seconds"),
        # 是不是精簡版：少了檔案的問題要先看這裡；slim=false 時下次更新也裝完整版
        **({"slim": got.slim, "size": got.size, "skipped_files": got.skipped_files,
            "skipped_bytes": got.skipped_bytes} if got else {}),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 換上去、換回來


def _rename(src: Path, dst: Path) -> None:
    """改資料夾名稱；Windows 上防毒或索引程式偶爾會短暫鎖住，重試幾次。"""
    for attempt in range(10):
        try:
            src.rename(dst)
            return
        except PermissionError:
            if attempt == 9:
                raise RuntimeError(f"{src} 正在被使用，沒辦法改名：可能有對打、viewer 的對局或 Forge 視窗正在跑，"
                                   "請等它結束（或關掉）再執行一次") from None
            time.sleep(0.5)


def swap_in(new_root: Path, forge_dir: Path) -> Path | None:
    """把 new_root 換到 forge_dir；原本的 forge_dir 留成 <forge>.previous（只留一份）。回傳舊版所在的資料夾。

    <forge>.previous 已經存在但不是 Forge 資料夾（不是我們留的）時不刪它，舊版留在 <forge>.replacing。

    順序：先把舊版移開 → 新版改名進來（失敗就把舊版移回去）→ 最後才刪更舊的備份，
    任何一步失敗都不會同時失去新版和舊版。"""
    backup = backup_dir(forge_dir)
    aside = forge_dir.with_name(forge_dir.name + ".replacing")
    if aside.exists():
        raise RuntimeError(f"{aside} 已經存在（上次換版本中斷？），請確認後自己處理")
    had_old = forge_dir.exists()
    if had_old:
        _rename(forge_dir, aside)
    try:
        _rename(new_root, forge_dir)
    except BaseException:
        if had_old:
            _rename(aside, forge_dir)
        raise
    if not had_old:
        return None
    if backup.exists():
        if not looks_like_forge(backup):  # 不是我們留的備份：不刪，舊版就留在 aside
            return aside
        shutil.rmtree(backup)
    _rename(aside, backup)
    return backup


def rollback(forge_dir: Path) -> tuple[Installed | None, Installed | None]:
    """把 <forge>.previous 換回 forge_dir，現在這版變成 <forge>.previous（再執行一次就換回來）。"""
    backup = backup_dir(forge_dir)
    if not looks_like_forge(backup):
        raise FileNotFoundError(f"沒有可以換回去的舊版：{backup} 不存在")
    before, after = installed(forge_dir), installed(backup)
    aside = forge_dir.with_name(forge_dir.name + ".rollback")
    if aside.exists():
        raise RuntimeError(f"{aside} 已經存在（上次換回中斷？），請確認後自己處理")
    had_current = forge_dir.exists()
    if had_current:
        _rename(forge_dir, aside)
    try:
        _rename(backup, forge_dir)
    except BaseException:
        if had_current:
            _rename(aside, forge_dir)
        raise
    if had_current:
        _rename(aside, backup)
    return before, after


# ---------------------------------------------------------------- 換完之後的報告


def deck_cards(path: Path, db: CardDB) -> list[str]:
    """牌表裡的牌（主牌＋指揮官），換成 Forge 的卡名；Scryfall 快取裡沒有的牌照原樣。"""
    from .cards import forge_name
    from .deck import parse_deck

    deck = parse_deck(path)
    return [forge_name(db.get(e.name)) if e.name in db else e.name for e in deck.main + deck.commander]


def newly_supported(old_index: dict[str, list[str]], new_index: dict[str, list[str]], deck_paths: list[Path],
                    db: CardDB) -> dict[str, list[str]]:
    """牌組 → 舊版 Forge 沒有、新版有的牌。"""
    out: dict[str, list[str]] = {}
    for p in deck_paths:
        try:
            names = deck_cards(p, db)
        except (OSError, ValueError):
            continue
        before = check_deck(names, old_index)[0]
        after = set(check_deck(names, new_index)[0])
        gained = [n for n in before if n not in after]
        if gained:
            out[p.name] = gained
    return out


def custom_now_official(env: ForgeEnv, builtin_index: dict[str, list[str]]) -> list[Path]:
    """forge-user/custom/cards/ 裡、新版 Forge 已經內建的牌：自己寫的腳本可以刪掉了。

    builtin_index 要用 forge.builtin_card_index（不含自己寫的），不然每一張自訂牌都會被當成已經內建。"""
    folder = custom_cards_dir(env)
    out = []
    for p in sorted(folder.rglob("*.txt")) if folder.is_dir() else []:
        try:
            name, _ = _parse_card_script(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if name and norm(name) in builtin_index:
            out.append(p)
    return out


# ---------------------------------------------------------------- 整個流程


def update(env: ForgeEnv, *, channel: str = "release", force: bool = False, check_only: bool = False,
           full: bool | None = None, test: bool = True, keep_download: bool = False, cache_dir: Path = Path("data/cache"),
           decks: tuple[Path, Path] | None = SMOKE_DECKS, deck_dir: Path = Path("decks"), db: CardDB | None = None,
           report_dir: Path | None = REPORT_DIR,
           release: Release | None = None, opener: Opener = urllib.request.urlopen, log: Log = print) -> bool:
    """查最新版、下載、檢查、換上去。回傳有沒有換了新版；失敗丟 RuntimeError（原本的 Forge 不會被動到）。

    full：True 全部解壓縮、False 略過 SLIM_SKIP；None 照目前這份 Forge 的選擇，沒選過就略過。網頁不問這個，
    所以要記得：用 --full 裝的人在網頁按更新，不能悄悄少掉冒險模式。"""
    forge_dir = env.forge_dir
    current = installed(forge_dir)
    log(f"目前：Forge {describe(current)}，在 {forge_dir}")
    latest = release or fetch_release(channel, opener)
    log(f"最新{CHANNEL_NAMES[latest.channel]}：{latest.version}（{latest.published[:10]}）")
    go, message = decide(current, latest, force)
    log(message)
    if not go or check_only:
        if check_only and go:
            log("（只檢查，沒有下載；拿掉 --check 就會更新）")
        elif current and full is not None and current.slim is not (not full):
            log(f"要重新裝成{'完整版' if full else '精簡版'}請加 --force")
        elif latest.channel == "release" and not go:
            log("想要更新的牌可以試開發人員模式：deckanvil forge-update --dev（每日快照）")
        return False
    if forge_dir.exists() and current is None:
        raise RuntimeError(f"{forge_dir} 已經存在，但裡面沒有 {_JAR_GLOB}，不敢覆蓋；請確認後刪掉或換一個 --forge-dir")
    if which(env.java) is None:
        raise RuntimeError(f"找不到 Java（{env.java}），Forge 需要 Java 17 以上")

    size = f"（{latest.size / 2**20:,.0f} MB）" if latest.size else ""
    log(f"下載 {latest.asset}{size}…")
    shown = [-1]

    def progress(done: int, total: int) -> None:
        pct = done * 100 // total if total else -1
        if pct != shown[0] and (pct % 10 == 0 or done == total):
            shown[0] = pct
            log(f"  {pct}%" if total else f"  {done / 2**20:,.0f} MB")

    archive = download(latest, cache_dir / "forge-download", opener=opener, progress=progress)
    staging = staging_dir(forge_dir)
    if full is None and current is not None and current.slim is False:
        full = True
        log("目前是用 --full 裝的完整版，新版也裝完整版（要改成精簡版請加 --no-full）")
    log(f"解壓縮到 {staging}…")
    try:
        got = extract(archive, staging, progress=lambda n: log(f"  {n:,} 個檔案"), slim=not full)
        root = got.root
        if got.skipped_files:
            log(f"  略過 {got.skipped_files:,} 個用不到的檔案，共 {_mb(got.skipped_bytes)}")
        write_info(root, latest, got)
        new_env = dataclasses.replace(env, forge_dir=root)
        db = db or CardDB(cache_dir / "cards.json")
        old_index = None
        if current is not None:
            try:
                old_index = forge_card_index(env, cache_dir)
            except (OSError, ValueError):
                pass
        log("檢查新版（全部通過才換上去）：")
        report = run_checks(new_env, cache_dir=cache_dir, db=db, decks=decks, games=test, log=log,
                            report_dir=report_dir, label=f"新版 {latest.version}", staging=True)
        if not report.ok:
            failed = "；".join(f"{s.title}（{BLAME.get(s.blame or '', '?')}）" for s in report.failed)
            raise RuntimeError(f"新版 Forge {latest.version} 沒通過檢查：{failed}"
                               + (f"\n報告（修的時候附上這份）：{report.path}" if report.path else ""))
        new_index = forge_card_index(new_env, cache_dir)
        backup = swap_in(root, forge_dir)
    except BaseException:
        remove_staging(staging)
        log(f"沒有換版本，原本的 Forge 保持不動（下載的檔案留在 {archive}，下次不用重新下載）")
        raise
    remove_staging(staging)
    if not keep_download:
        archive.unlink(missing_ok=True)

    done = installed(forge_dir)
    log(f"完成：Forge {describe(done)}")
    if note := size_note(done):
        log(f"  {note}")
    if got.skipped_files:
        log("需要略過的檔案時，用 deckanvil forge-update --full --force 重新裝成完整版")
    if backup == backup_dir(forge_dir):
        log(f"舊版留在 {backup}，有問題可以用 deckanvil forge-update --rollback 換回去")
    elif backup:
        log(f"舊版留在 {backup}（{backup_dir(forge_dir)} 已經存在而且不是 Forge 資料夾，沒有動它；"
            "要用 --rollback 的話，請先處理那個資料夾，再把舊版改名成它）")
    if old_index is not None:
        added = len(set(new_index) - set(old_index))
        log(f"卡牌腳本：{len(old_index):,} → {len(new_index):,} 張（新增 {added:,} 張）")
        decks_found = sorted(p for p in deck_dir.iterdir() if p.suffix.lower() in (".txt", ".dck", ".dec")) \
            if deck_dir.is_dir() else []
        for name, cards in newly_supported(old_index, new_index, decks_found, db).items():
            log(f"  {name}：原本 Forge 沒有、現在可以用了：{'、'.join(cards)}")
    official = custom_now_official(env, builtin_card_index(env, cache_dir))
    if official:
        log("這些自己寫的卡片腳本，新版 Forge 已經內建，建議刪掉（以官方版本為準）：")
        for p in official:
            log(f"  {p}")
    return True
