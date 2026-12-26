"""本機網頁 viewer：牌組輸入、少量局數對打（錄製回放）、逐步回放。"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field

from .. import goldfish, selfupdate
from ..cards import forge_name, load_sim_deck, without_tokens
from ..deck import parse_deck, parse_deck_text
from ..forge import ForgeEnv, ai_never_casts, check_deck, deck_size_problem, forge_card_index, index_cache_path
from ..scryfall import API, HEADERS, CardDB, CardNotFound, image_artist, image_url, is_dfc, norm
from ..scryfall import fetch as scryfall_fetch
from ..printed import PrintedDB, printed_artist
from ..export import export_markdown
from ..fileio import write_atomic
from .. import report as ai_report
from ..pilot import capacity as pilot_capacity
from ..pilot import platforms as pilot_platforms
from ..pilot import settings as pilot_settings
from ..pilot.backends import unload_ollama
from ..pilot.bridge import AbsentPilots
from ..pilot.slots import LlmSlots
from .tokens import TokenDB, token_info
from . import appupdate, appwindow, caches, forgeai, forgebench, forgesetup, prefetch, recorder, sysinfo, tourneyapi
from .play import ACTIONS as PLAY_ACTIONS
from .play import PlayError, PlaySession
from .runimport import ImportProblem, import_zip
from .covers import CoverOverrides, DeckCovers, cover_key, describe_cover
from .deckgroups import DeckGroups, GroupProblem
from .prefs import Prefs, PrefsProblem
from .runs import FORGE_AI, list_runs, load_replay, read_run, replay_gzip, valid_run_id
from .runs import _safe as safe_run_dir

STATIC = Path(__file__).parent / "static"
DECK_DIR = "decks"  # 牌組都放這裡；對打時雙方各自挑，沒有分我方／對手資料夾
DECK_SUFFIXES = {".dck", ".txt", ".dec"}
HUMAN = "human"  # 我方駕駛選「我自己」：在網頁上自己打
FRIEND = "friend"  # 對手是從房間代碼連進來的朋友（static/room.js），牌表跟著請求一起送來
# 跟朋友打：兩邊的瀏覽器先在這些公開的 Nostr 中繼站找到對方（內容用房間代碼加密），之後直接互連，對局資料不經過中繼站。
# 雙方要用同一份清單才碰得到面，改了要一起升級；CSP 也只准網頁連這幾個。
ROOM_RELAYS = ["wss://relay.primal.net", "wss://relay.snort.social", "wss://relay.nostr.net", "wss://relay.ditto.pub",
               "wss://nostr.data.haus", "wss://relay.mostro.network"]
ROOM_STUN = ["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302", "stun:stun.cloudflare.com:3478"]
BENCH_BUSY = "正在實測同時跑幾個 Forge（設定 → 對打），等它測完再開始"
MAX_GAMES = 50
MAX_BULK_GAMES = 1000  # 「設定 → 對打」打開大量對局後的上限（只限 Forge AI 對 Forge AI）
MAX_LLM_GAMES = 10  # LLM 一局要 10～20 分鐘：每個同時名額（設定頁的「同時跑幾局」）最多 10 局
MAX_LLM_GAMES_CAP = 100  # 不管同時跑幾局，一次最多這麼多局
MAX_DECISIONS = 400  # 每個工作保留的決策筆數
MAX_OUTPUT_LINES = 500  # 進度 log 保留的行數；Forge 啟動雜訊由前端過濾
IMAGE_VERSIONS = {"normal", "art_crop"}  # normal：完整卡圖（含畫家與版權行）；art_crop：牌桌縮圖
CARD_LANGS = ("zht",)  # 卡片語言：英文以外有官方印刷可以查的語言（Scryfall 語言代碼）
GLOSSARY_DEFAULT = Path(__file__).parent / "static" / "glossary-zht.txt"  # 預設詞彙表（隨程式更新）
IMPORT_MAX_BYTES = 1 << 30  # 匯入的 zip 最大 1 GiB
# 匯入只收這幾種 Content-Type：都不是瀏覽器跨站表單能送的，別的網站不能偷偷把東西塞進 results/
ZIP_TYPES = {"application/zip", "application/x-zip-compressed", "application/octet-stream"}


class CardImages:
    """Scryfall 卡圖的本機快取：同一張圖只下載一次，一次下載一張。

    卡片快取有卡圖網址的，直接從 cards.scryfall.io 抓（不限速）；舊快取沒存網址的才問 /cards/named，
    那個端點每秒只能 2 次，經過 scryfall.GATE 排隊。"""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        self.lock = threading.Lock()

    def path(self, name: str, version: str, face: str = "front", lang: str = "en") -> Path:
        key = hashlib.sha1(norm(name).encode("utf-8")).hexdigest()[:16]
        folder = self.cache_dir / version if lang == "en" else self.cache_dir / lang / version
        return folder / (f"{key}.jpg" if face == "front" else f"{key}-{face}.jpg")

    @staticmethod
    def named_url(name: str, version: str, face: str = "front") -> str:
        """舊快取沒存卡圖網址時，用 /cards/named 拿 Scryfall 預設印刷的英文卡圖。"""
        params = {"format": "image", "version": version, "exact": name}
        if face != "front":
            params["face"] = face
        return f"{API}/cards/named?" + urllib.parse.urlencode(params)

    @staticmethod
    def missing(target: Path) -> bool:
        """之前下載時 Scryfall 回 404（沒有這張卡圖）：記下來，不再重試。"""
        return target.with_suffix(".missing").exists()

    def fetch(self, target: Path, url: str) -> Path | None:
        """卡圖存在 target：已經有就直接用，沒有就從 url 下載；下載不到回傳 None。"""
        missing = target.with_suffix(".missing")
        if target.exists():
            return target
        if missing.exists():
            return None
        with self.lock:
            if target.exists():
                return target
            req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "image/*"})
            try:
                data = scryfall_fetch(req)  # api.scryfall.com 的請求會排隊；收到 429 會暫停，不會繼續打下一張
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    missing.parent.mkdir(parents=True, exist_ok=True)
                    missing.write_text("", encoding="utf-8")
                return None
            except OSError:
                return None
            write_atomic(target, data)  # 同一張圖同時被兩個請求下載時，各寫各的暫存檔
            return target


class TokenQuery(BaseModel):
    tokens: list[str] = Field(max_length=200)  # Forge 的名字，例如「Hero Token」
    cards: list[str] = Field(default_factory=list, max_length=2000)  # 這一局出現過的牌：用來挑是哪一種


class DeckText(BaseModel):
    text: str
    # 牌組頁目前的牌組檔案（新增時沒有）：牌表沒有 Name 時，手動代表牌用檔名記錄
    path: str | None = Field(None, max_length=300)


class GoldfishRequest(BaseModel):
    text: str
    games: int = Field(20000, ge=1000, le=100_000)
    turns: int = Field(7, ge=1, le=12)
    on: str = Field("both", pattern="^(play|draw|both)$")  # 先手／後手／兩者
    keep_min: int = Field(2, ge=0, le=7)  # 7 張起手留下的地數範圍
    keep_max: int = Field(5, ge=0, le=7)
    needs: list[str] = Field(default_factory=list, max_length=8)  # 湊齊條件，例如「A|B + C」
    seed: int | None = None


class SaveDeck(BaseModel):
    text: str
    filename: str | None = None
    overwrite: bool = False
    path: str | None = None  # 編輯現有的牌組：直接存回這個檔案（decks/xxx.txt），不看 filename／overwrite


class PrefsBody(BaseModel):
    values: dict[str, str | None] = Field(max_length=5000)  # 內容由 prefs.py 檢查
    page: str = Field("", max_length=64)
    n: int = 0


class DeckGroupsBody(BaseModel):
    groups: list = Field(max_length=500)  # 內容由 deckgroups.normalize 檢查


class DeckRef(BaseModel):
    path: str = Field(min_length=1, max_length=300)


class DeckCover(BaseModel):
    deck: str = Field(min_length=1, max_length=200)  # 牌組名稱（牌表的 Name，沒有就是檔名；見 covers.cover_key）
    card: str | None = Field(None, max_length=200)  # None＝改回自動挑選


class RunIds(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=5000)  # 「全選」可能選到很多批；zip 寫在暫存檔，不占記憶體


def trash(path: Path) -> None:
    """把結果資料夾移到資源回收筒（刪錯可以還原）；測試會換掉這個函式，不真的丟進回收筒。"""
    from send2trash import send2trash

    send2trash(str(path))


def run_files(top: Path) -> list[Path]:
    """結果資料夾裡的所有檔案。不跟進 junction 和符號連結：不然打包時會把資料夾外面的東西一起送出去。"""
    out, stack = [], [top]
    while stack:
        with os.scandir(stack.pop()) as it:
            for e in it:
                if e.is_symlink() or e.is_junction():
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(Path(e.path))
                elif e.is_file(follow_symlinks=False):
                    out.append(Path(e.path))
    return sorted(out)


_BITBUCKET = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
_NO_RECYCLE_POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"


def recycle_problem(path: Path) -> str | None:
    """丟進資源回收筒其實會被永久刪除的原因；沒問題回傳 None。

    send2trash 在 Windows 上用「不要問」的旗標：磁碟沒有資源回收筒、設定成不放進回收筒、資料夾比回收筒上限還大時，
    檔案總管會問「要永久刪除嗎？」，send2trash 則直接刪掉。所以先自己檢查，有這些情況就不刪，請使用者自己處理。
    不是 Windows 或查不到設定時當作沒問題。"""
    if os.name != "nt":
        return None
    import ctypes
    import winreg

    def reg(hive_path: str, name: str) -> int | None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, hive_path) as key:
                return int(winreg.QueryValueEx(key, name)[0])
        except (OSError, ValueError, TypeError):
            return None

    drive = os.path.splitdrive(str(path.resolve()))[0]
    if not drive or drive.startswith("\\\\"):
        return "網路位置沒有資源回收筒"
    root = drive + "\\"
    kernel32 = ctypes.windll.kernel32
    if kernel32.GetDriveTypeW(root) != 3:  # DRIVE_FIXED 以外（隨身碟、網路磁碟機…）都沒有資源回收筒
        return "這個磁碟沒有資源回收筒"
    if reg(_NO_RECYCLE_POLICY, "NoRecycleFiles") == 1:
        return "系統原則設定成刪除時不放進資源回收筒"
    buf = ctypes.create_unicode_buffer(100)
    if not kernel32.GetVolumeNameForVolumeMountPointW(root, buf, len(buf)):
        return None
    guid = re.search(r"\{[0-9A-Fa-f-]+\}", buf.value)
    if not guid:
        return None
    volume = f"{_BITBUCKET}\\{guid.group(0)}"
    if reg(volume, "NukeOnDelete") == 1:
        return "這個磁碟設定成刪除時不放進資源回收筒"
    cap = reg(volume, "MaxCapacity")  # MB
    if cap:
        size = sum(f.stat().st_size for f in run_files(path))
        if size > cap * 2**20:
            return f"資料夾（{size / 2**20:.0f} MB）比資源回收筒的上限（{cap} MB）還大"
    return None


class FriendDeck(BaseModel):
    """朋友的牌組，從他的瀏覽器直接傳來。"""

    name: str = Field(max_length=200)
    text: str = Field(max_length=50_000)


class BattleRequest(BaseModel):
    mine: str
    opponent: str = ""  # opp_pilot 是 FRIEND 時不用，看 friend_deck
    friend_deck: FriendDeck | None = None
    games: int = Field(5, ge=1, le=MAX_BULK_GAMES)
    seed: int | None = None
    bulk: bool = False  # 設定頁打開了「大量對局」：局數上限提高到 MAX_BULK_GAMES，可以同時跑好幾個 Forge
    parallel: int = Field(1, ge=1, le=sysinfo.MAX_PARALLEL)  # 大量對局時最多同時開幾個 Forge
    # "forge"、HUMAN（自己打，只能我方）、FRIEND（朋友，只能對手）或 LLM 設定的 id（見 /api/pilot/profiles）
    mine_pilot: str = "forge"
    opp_pilot: str = "forge"
    # 駕駛是 forge 時的難度和風格（見 /api/forge-ai）
    mine_level: str = forgeai.FAST
    mine_style: str = forgeai.DEFAULT_STYLE
    opp_level: str = forgeai.FAST
    opp_style: str = forgeai.DEFAULT_STYLE


class PlayAction(BaseModel):
    """玩家在牌桌上的一個動作，原樣轉給 Java（WebGui.receive）。"""

    type: Literal[*sorted(PLAY_ACTIONS)]
    id: int | None = None  # card：牌；stack：堆疊上的項目；answer：問題
    attacker: int | None = None  # block：id 這張牌要擋的攻擊者
    ref: str | None = Field(None, pattern=r"^p[01]$")  # player
    picks: list[int] | None = Field(None, max_length=1000)
    amounts: list[int] | None = Field(None, max_length=1000)
    text: str | None = Field(None, max_length=200)


class GlossaryText(BaseModel):
    text: str = Field(max_length=200_000)


class PilotProfiles(BaseModel):
    profiles: list[dict]
    servers: dict | None = None  # {伺服器 key: {"parallel": N}}：同時跑幾局（見 pilot.slots）


class Confirm(BaseModel):
    """空的 JSON 內容：別的網站送不出 application/json（要先過預檢），只能用自己的網頁觸發。"""


class CapacityRequest(BaseModel):
    profile: dict  # 要偵測的駕駛（可以是還沒儲存的）
    probe: bool = True  # 實際送測試題
    force: bool = False  # 伺服器上已經有別的請求在跑也照測


class ReportSettings(BaseModel):
    profile: str | None = None  # LLM 設定的 id
    prompt: str | None = None  # AI 分析報告的 prompt；None 或空白＝預設


@dataclass
class Job:
    id: str
    total: int
    status: str = "running"  # running / done / error
    done: int = 0
    run_id: str | None = None
    message: str = ""
    wins: list[int] = field(default_factory=lambda: [0, 0, 0])  # 我方勝、對手勝、平手
    seed: int | None = None  # 實際用的亂數種子（沒填時由伺服器隨機挑）
    output: list[str] = field(default_factory=list)
    pilots: list[str] = field(default_factory=lambda: [FORGE_AI, FORGE_AI])  # 我方、對手的駕駛
    llm: bool = False  # 有任何一方是 LLM
    decisions: list = field(default_factory=list)  # LLM 決策（deckanvil.pilot.bridge.DecisionEvent），最新的在後面
    warning: str | None = None  # 完成了但有狀況，例如 LLM 連線中斷、提早結束
    analysis: str | None = None  # 打完自動跑的對局分析："ready"，或失敗原因
    processes: int = 1  # 同時跑幾個 Forge
    absent: list[str] = field(default_factory=list)  # LLM 現在沒有在打、由 Forge AI 代打（bridge.AbsentPilots）
    note: str | None = None  # 開始時的狀況，例如 LLM 名額不夠、這次同時跑比較少局
    human: bool = False  # 我方是真人在網頁上打（畫面走 /api/jobs/{id}/play）
    friend: bool = False  # 對手也是真人（畫面走 /api/jobs/{id}/play?seat=1，由房主的網頁轉給他）


def land_colors(data: dict, face: dict) -> str:
    """地牌的這一面產哪些顏色的法術力（WUBRG 的子集）；不是地、只產無色或不產法術力（擷取地）時是空字串。"""
    if "Land" not in (face.get("type_line") or data.get("type_line") or ""):
        return ""
    colors = [c for c in "WUBRG" if c in (data.get("produced_mana") or ())]
    text = face.get("oracle_text") or ""
    if is_dfc(data) and "any color" not in text:
        # Scryfall 的 produced_mana 是兩面合在一起的，雙面地只留這一面寫到的顏色
        colors = [c for c in colors if f"{{{c}}}" in text]
    return "".join(colors)


def card_info(db: CardDB, name: str) -> dict | None:
    """卡框需要的文字資料（不含卡圖）。"""
    if name not in db:
        return None
    data = db.get(name)
    faces = data.get("card_faces") or []
    face = next((f for f in faces if norm(f.get("name", "")) == norm(name)), faces[0] if faces else data)
    return {
        "name": data["name"],
        "mana_cost": face.get("mana_cost") or data.get("mana_cost", ""),
        "type_line": face.get("type_line") or data.get("type_line", ""),
        "oracle_text": face.get("oracle_text") or data.get("oracle_text", ""),
        "cmc": data.get("cmc", 0),
        "faces": [{"name": f.get("name"), "mana_cost": f.get("mana_cost", ""), "type_line": f.get("type_line", ""),
                   "oracle_text": f.get("oracle_text", "")} for f in faces],
        "dfc": is_dfc(data),
        "land_colors": land_colors(data, face),
    }


def printed_text(data: dict | None) -> dict | None:
    """PrintedDB 的資料去掉卡圖網址和畫家（網頁用 /api/card-image?lang=、/api/card-artists 拿）。"""
    if not data:
        return None
    out = {k: v for k, v in data.items() if k not in ("image", "artist", "faces")}
    out["faces"] = [{k: v for k, v in f.items() if k not in ("image", "artist")} for f in data.get("faces") or []]
    return out


def _safe_filename(name: str) -> str:
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", name).strip(" .-") or "deck"
    return stem[:80]


LOCAL_HOSTS = ["127.0.0.1", "localhost", "[::1]"]


# 只執行自己的程式檔、不能被別的網站嵌進框架（騙使用者點按鈕）
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                "img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                                f"connect-src 'self' {' '.join(ROOM_RELAYS)}"),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def from_other_site(headers) -> bool:
    """請求是不是別的網站發的。瀏覽器會帶 Sec-Fetch-Site、Origin，網頁改不了；命令列工具兩個都沒有。
    same-site 也算：同一台電腦其他連接埠的網頁也是 same-site。"""
    if headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        return True
    origin = headers.get("origin")
    return origin is not None and urllib.parse.urlsplit(origin).netloc != headers.get("host")


# 匯出給別人時，路徑裡的使用者名稱換掉（JSON 裡的反斜線是兩個）
_USER_DIR = re.compile(rb"""((?:[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/))|/(?:Users|home)/)[^\\/"'\r\n:;]+""", re.I)


def without_user_names(data: bytes) -> bytes:
    return _USER_DIR.sub(rb"\1user", data)


def create_app(root: Path = Path("."), env: ForgeEnv | None = None, db: CardDB | None = None,
               allowed_hosts: list[str] | None = None) -> FastAPI:
    """allowed_hosts：只接受這些 Host 標頭（serve 在本機位址時用 LOCAL_HOSTS）。

    擋 DNS rebinding：惡意網頁把自己的網域指到 127.0.0.1 後，瀏覽器會把它當同源，可以呼叫整個 API
    （開 Claude 對局會計費、覆蓋牌組）；這時 Host 標頭是對方的網域，就會被擋下。
    """
    root = root.resolve()
    results = root / "results"
    env = env or ForgeEnv(root / "forge", root / "forge-user")
    db = db or CardDB(root / "data" / "cache" / "cards.json")
    jobs: dict[str, Job] = {}
    cancels: dict[str, threading.Event] = {}
    plays: dict[str, list[PlaySession]] = {}  # 工作 id → 自己打的那一局，每位真人一個（跟朋友打有兩個）
    lock = threading.Lock()
    # LLM 名額：每台伺服器同時幾局，對打和店家賽共用（上限每次拿的時候從設定讀）
    slots = LlmSlots(lambda key: pilot_settings.server_parallel(root, key))

    app = FastAPI(title="DeckAnvil viewer", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.restart = lambda: None  # serve() 換成真的重新啟動（更新 DeckAnvil 之後）
    app.state.forge_busy = lambda: False  # 正在安裝、更新 Forge：不能開對局
    app.state.llm_slots = slots  # 測試用：模擬店家賽佔著名額

    @app.middleware("http")
    async def in_use(request, call_next):
        """有人在用。後加的先執行：放在下面兩個檢查之前加，別的網站送來的就到不了這裡，不能讓程式一直不結束。"""
        app.state.presence.touch()
        return await call_next(request)

    if allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.middleware("http")
    async def own_page_only(request, call_next):
        """只有自己的網頁能呼叫 API。使用者同時開著的別的網站，也能叫瀏覽器對 127.0.0.1 送請求。"""
        if request.url.path.startswith("/api/") and from_other_site(request.headers):
            response = JSONResponse({"detail": "只有 DeckAnvil 自己的網頁可以用"}, status_code=403)
        else:
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.middleware("http")
    async def no_stale_cache(request, call_next):
        # 網頁檔每次都向伺服器確認有沒有新版（沒變就回 304，很快），
        # 避免更新 viewer 後瀏覽器還在用舊的 app.js；API 結果一律不快取
        response = await call_next(request)
        if "cache-control" in response.headers:
            pass  # 自己指定快取規則的回應（例如卡圖可以長期快取）就不改
        elif request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response

    def type_of(name: str) -> str | None:
        return db.get(name).get("type_line") if name in db else None

    def index() -> dict[str, list[str]] | None:
        # 每次都重算：forge-update 換了 Forge 版本、或 custom/cards/ 多了自己寫的腳本，不用重開 viewer
        # （內建卡牌的索引在 forge 模組裡依版本記在記憶體，這裡只多讀幾個自訂腳本）
        try:
            return forge_card_index(env, cache_dir=root / "data" / "cache")
        except (FileNotFoundError, OSError):
            return None

    covers = DeckCovers(db, CoverOverrides(root / "data" / "deck-covers.json"))
    groups = DeckGroups(root / "data" / "deck-groups.json")
    prefs = Prefs(root / "data" / "viewer-settings.json")

    def deck_files() -> set[str]:
        d = root / DECK_DIR
        return {f"{DECK_DIR}/{f.name}" for f in d.iterdir() if f.suffix.lower() in DECK_SUFFIXES} if d.is_dir() else set()

    def deck_path(rel: str) -> Path:
        # 只收牌組清單裡有的名稱，不拿網址裡的字去碰檔案系統：\\\\主機\\分享 光是 resolve，Windows 就會連過去
        if rel not in deck_files():
            raise HTTPException(404, f"找不到牌組：{rel}")
        p = (root / rel).resolve()
        if p.parent.name != DECK_DIR or p.parent.parent != root or not p.is_file():
            raise HTTPException(404, f"找不到牌組：{rel}")
        return p

    @app.get("/api/status")
    def status() -> dict:
        try:
            jar = env.jar.name
        except FileNotFoundError:
            jar = None
        return {"forge_jar": jar, "forge_dir": str(env.forge_dir), "root": str(root)}

    @app.get("/api/decks")
    def decks() -> list[dict]:
        out = []
        d = root / DECK_DIR
        for f in sorted(d.iterdir()) if d.is_dir() else []:
            if f.suffix.lower() not in DECK_SUFFIXES:
                continue
            try:
                deck = parse_deck(f)
                out.append({"path": f"{DECK_DIR}/{f.name}", "name": deck.name,
                            "main": deck.main_count, "side": sum(e.count for e in deck.sideboard),
                            "problem": deck_size_problem(deck), **covers.get(f)})
            except (OSError, UnicodeDecodeError) as e:
                out.append({"path": f"{DECK_DIR}/{f.name}", "name": f.stem, "error": str(e)})
        return out

    @app.get("/api/decks/{folder}/{filename}")
    def deck_text(folder: str, filename: str) -> dict:
        p = deck_path(f"{folder}/{filename}")
        return {"path": f"{folder}/{filename}", "text": p.read_text(encoding="utf-8-sig")}

    @app.post("/api/decks/check")
    def check(body: DeckText) -> dict:
        deck = parse_deck_text(body.text, default_name="")
        entries = deck.main + deck.sideboard + deck.commander
        if not entries:
            raise HTTPException(400, "沒有讀到任何卡牌，請貼上 Arena 格式的牌表（Deck／Sideboard 段落）")
        unknown: list[str] = []
        try:
            db.ensure(e.name for e in entries)
        except CardNotFound:
            unknown = [e.name for e in entries if e.name not in db]
        except OSError as e:
            unknown = [e.name for e in entries if e.name not in db]
            if not unknown:
                raise HTTPException(502, f"連不上 Scryfall：{e}") from None
        deck, deck_tokens = without_tokens(deck, db)  # 對打、抽牌模擬也會略過
        known = [e for e in deck.main + deck.commander if e.name not in unknown]
        idx = index()
        missing, weak = (check_deck([forge_name(db.get(e.name)) for e in known], idx) if idx is not None
                         else ([], []))

        def flag(name: str) -> str | None:
            if name not in db:
                return "unknown"
            fname = forge_name(db.get(name))
            return "missing" if fname in missing else "weak" if fname in weak else None

        # 牌組頁的組成圖：每張牌的段落和問題標記，卡牌資料另外用 /api/cards 拿
        key = cover_key(deck, PurePosixPath(body.path).stem if body.path else "")
        cards = [{"name": e.name, "count": e.count, "section": section, "flag": flag(e.name)}
                 for section, group in (("commander", deck.commander), ("main", deck.main), ("sideboard", deck.sideboard))
                 for e in group]
        return {
            "name": deck.name,
            "main": deck.main_count,
            "side": sum(e.count for e in deck.sideboard),
            "unknown": unknown,
            "tokens": deck_tokens,
            "problem": deck_size_problem(deck),
            "forge_checked": idx is not None,
            "forge_missing": missing,
            "ai_weak": weak,
            # ai_weak 裡 AI 一定不會施放的：卡名 -> 沒有 AI 邏輯的效果。其餘是 Forge 自己標記的
            "ai_never_casts": ai_never_casts(weak, idx) if idx is not None else {},
            "cards": cards,
            "cover_key": key,  # 「設為代表牌」送出用；空字串＝不能指定（新牌組還沒存檔又沒有 Name）
            **describe_cover(deck, db, covers.overrides, key=key),
        }

    @app.post("/api/goldfish")
    def run_goldfish(body: GoldfishRequest) -> dict:
        """抽牌模擬（跟 deckanvil goldfish 同一套）：調度、上地、法術力使用、顏色到位率、湊齊條件。

        純 Python 計算，2 萬局先後手各一次約幾秒；FastAPI 會放到執行緒裡跑，不會卡住其他請求太久。"""
        deck = parse_deck_text(body.text, default_name="")
        if not (deck.main or deck.commander):
            raise HTTPException(400, "沒有讀到主牌，請貼上 Arena 格式的牌表（Deck 段落）")
        if body.keep_min > body.keep_max:
            raise HTTPException(400, "起手留地的範圍：最少不能比最多大")
        if any(len(n) > 300 for n in body.needs):
            raise HTTPException(400, "湊齊條件太長了")
        try:
            sd = load_sim_deck(deck, db)
        except CardNotFound:
            unknown = [e.name for e in deck.main + deck.commander if e.name not in db]
            raise HTTPException(400, f"Scryfall 找不到：{'、'.join(unknown)}，先按「檢查」確認牌表") from None
        except OSError as e:
            raise HTTPException(502, f"連不上 Scryfall：{e}") from None
        needs, notes = goldfish.resolve_needs(body.needs, lambda n: db.get(n)["name"] if n in db else None, sd)
        sides = {"play": [True], "draw": [False], "both": [True, False]}[body.on]
        labels = ["先手" if s else "後手" for s in sides]
        started = time.perf_counter()
        results = [goldfish.run(sd, goldfish.Config(games=body.games, turns=body.turns, on_play=s,
                                                    keep7=(body.keep_min, body.keep_max), needs=needs,
                                                    seed=body.seed))
                   for s in sides]
        return {"deck": goldfish.deck_stats(sd), "notes": notes, "keep": [body.keep_min, body.keep_max],
                "seconds": round(time.perf_counter() - started, 2), **goldfish.report(results, labels, sd)}

    @app.put("/api/deck-covers")
    def set_deck_cover(body: DeckCover) -> dict:
        """手動指定代表牌（依牌組名稱記錄，回放頁用這副牌的結果也會換）；card 是 null 就改回自動挑選。"""
        if body.card and body.card not in db:
            raise HTTPException(400, f"卡牌快取裡沒有 {body.card}，請先按「檢查」")
        covers.overrides.set(body.deck, body.card)
        return {"deck": body.deck.strip(), "card": body.card}

    @app.post("/api/decks")
    def save(body: SaveDeck) -> dict:
        deck = parse_deck_text(body.text, default_name="")
        if not deck.main:
            raise HTTPException(400, "牌表沒有主牌")
        if body.path is not None:  # 編輯：存回原檔（副檔名照舊），檔案已經不在就不存，免得默默多出一副
            path = deck_path(body.path)
            write_atomic(path, body.text.replace("\r\n", "\n").strip() + "\n")
            return {"path": body.path, "name": deck.name or path.stem}
        stem = _safe_filename(body.filename or deck.name or "deck").removesuffix(".txt")
        path = root / DECK_DIR / f"{stem}.txt"
        if path.exists() and not body.overwrite:
            raise HTTPException(409, f"{DECK_DIR}/{path.name} 已經存在")
        path.parent.mkdir(parents=True, exist_ok=True)
        text = body.text.replace("\r\n", "\n").strip() + "\n"
        path.write_text(text, encoding="utf-8")
        return {"path": f"{DECK_DIR}/{path.name}", "name": deck.name or stem}

    @app.post("/api/decks/delete")
    def delete_deck(body: DeckRef) -> dict:
        """把牌表檔移到資源回收筒，順便從分組拿掉（代表牌依牌組名稱記錄，留著：同名的牌組重新存回來還會用）。"""
        path = deck_path(body.path)
        if problem := recycle_problem(path):
            raise HTTPException(409, f"{problem}，刪掉就救不回來，請自己到檔案總管刪除")
        try:
            trash(path)
        except OSError as e:
            raise HTTPException(500, f"移到資源回收筒失敗：{e}") from None
        groups.forget(body.path)
        return {"deleted": body.path}

    @app.get("/api/deck-groups")
    def deck_groups() -> dict:
        exists = deck_files()  # 在檔案總管刪掉、改名的牌組不列出來（下次存分組時就從檔案清掉）
        return {"groups": [{**g, "decks": [d for d in g["decks"] if d in exists]} for g in groups.all()]}

    @app.put("/api/deck-groups")
    def save_deck_groups(body: DeckGroupsBody) -> dict:
        try:
            return {"groups": groups.save(body.groups)}
        except GroupProblem as e:
            raise HTTPException(400, str(e)) from None

    printed = {lang: PrintedDB(root / "data" / "cache" / f"cards-{lang}.json", lang) for lang in CARD_LANGS}

    @app.post("/api/cards")
    def cards(names: list[str], lang: str = "en") -> dict:
        """卡框和詳細資料用的文字資料。lang=zht 時每張牌多一個 zh：官方繁中印刷的卡名、類別行、敘述（沒有繁中版是 null）。"""
        names = names[:500]
        out = {n: card_info(db, n) for n in names}
        if lang in printed:
            pdb = printed[lang]
            pdb.ensure(info["name"] for info in out.values() if info)  # 第一次要向 Scryfall 查，之後讀快取
            for info in out.values():
                if info:
                    info["zh"] = printed_text(pdb.get(info["name"]))
        return out

    images = CardImages(root / "data" / "cache" / "images")

    def printed_source(name: str, version: str, face: str, lang: str) -> tuple[tuple[Path, str] | None, bool]:
        """這個語言的印刷卡圖（存檔位置, 網址）；沒有這個語言的印刷時是 None，改用英文版。
        第二個值：結果是不是確定的。連不上 Scryfall、還沒查到時是 False，英文圖不能讓瀏覽器快取太久。"""
        pdb = printed[lang]
        if not pdb.known(name):
            pdb.ensure([name])
        data = pdb.get(name)
        if not data:
            return None, pdb.known(name)  # 查過了確定沒有，或還沒查到（連不上）
        faces = data.get("faces") or []
        if face == "back":
            src = faces[1] if len(faces) > 1 else {}
        else:  # 雙面牌的卡圖在各面裡，單面牌在整張牌上
            src = data if data.get("image") else (faces[0] if faces else {})
        url = (src.get("image") or {}).get(version)
        if not url:
            return None, True
        return (images.path(name, version, face, lang), url), True

    def english_source(name: str, card: dict, version: str, face: str) -> tuple[Path, str]:
        """英文版卡圖（存檔位置, 網址）：卡片快取有網址就直接從 cards.scryfall.io 抓，沒有才問 /cards/named。"""
        return images.path(name, version, face), image_url(card, version, face) or images.named_url(name, version, face)

    @app.get("/api/card-image")
    def card_image(name: str, version: str = "normal", face: str = "front", lang: str = "en") -> FileResponse:
        if version not in IMAGE_VERSIONS:
            raise HTTPException(400, "version 只能是 normal 或 art_crop")
        if face not in ("front", "back"):
            raise HTTPException(400, "face 只能是 front 或 back")
        info = card_info(db, name)
        if info is None:
            raise HTTPException(404, f"找不到卡牌資料：{name}")
        if face == "back" and not info["dfc"]:
            raise HTTPException(404, f"{name} 不是雙面牌")
        path, final = None, True
        if lang in printed:
            src, final = printed_source(info["name"], version, face, lang)
            if src:
                path = images.fetch(*src)
                final = path is not None
        # 沒有這個語言的印刷就用英文版
        path = path or images.fetch(*english_source(info["name"], db.get(name), version, face))
        if path is None:
            raise HTTPException(404, f"Scryfall 沒有這張牌的卡圖：{name}")
        # 繁中圖暫時抓不到而改給英文圖時只快取 5 分鐘，網路恢復後就會換成繁中圖
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": f"max-age={604800 if final else 300}"})

    tokens = TokenDB(root / "data" / "cache" / "tokens.json")

    @app.post("/api/tokens")
    def token_cards(body: TokenQuery) -> dict:
        """衍生物的文字資料，格式跟 /api/cards 一樣；查不到、分不出是哪一種的是 null。"""
        seen = {norm(n) for n in body.cards}
        picked = {n: tokens.pick(n, seen) for n in body.tokens}
        return {n: token_info(n, t) if t else None for n, t in picked.items()}

    @app.get("/api/token-image")
    def token_image(id: str, version: str = "normal") -> FileResponse:
        url = tokens.image(id, version)
        path = images.fetch(images.path(f"token:{id}", version), url) if url else None
        if path is None:
            raise HTTPException(404, "沒有這個衍生物的卡圖")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=604800"})

    @app.post("/api/card-artists")
    def card_artists(names: list[str], lang: str = "en") -> dict:
        """插畫的畫家 {牌名: [正面, 背面]}，跟 /api/card-image 給的是同一個版本；單面牌只有一個。查不到的是 null。
        網頁等卡圖載入後才會問：以前的快取沒存畫家，第一次會向 Scryfall 批次補上。"""
        cards = {n: db.get(n) for n in names[:500] if n in db}
        official = [c["name"] for c in cards.values()]
        try:
            db.refresh_artists(cards)
            if lang in printed:
                printed[lang].ensure(official)
                printed[lang].refresh_artists(official)
        except (OSError, ValueError):
            pass  # 連不上 Scryfall：已經知道的照樣回，其他的下次再補

        def artist(card: dict, face: str) -> str | None:
            name = card["name"]
            if lang in printed and printed[lang].known(name):  # 沒查到的不要在這裡一張一張重查
                src, _ = printed_source(name, "art_crop", face, lang)
                # 繁中圖抓不到時 /api/card-image 給的是英文圖，畫家也要跟著用英文版的
                if src and not images.missing(src[0]) and (src[0].exists() or not images.path(name, "art_crop", face).exists()):
                    return printed_artist(printed[lang].get(name), face)
            return image_artist(card, face)

        out: dict[str, list | None] = {n: None for n in names[:500]}
        for n in cards:
            card = db.get(n)  # 可能剛補過，重新拿
            found = [artist(card, face) for face in (("front", "back") if is_dfc(card) else ("front",))]
            out[n] = found if any(found) else None
        return out

    # ---------------------------------------------------------------- 預先下載牌組卡圖（設定 → 顯示）

    def prefetch_image(name: str, version: str, face: str, lang: str) -> str:
        """預先下載一張卡圖（跟 /api/card-image 會給的是同一張），回傳 existing／downloaded／missing／failed。"""
        sources = []
        if lang in printed:
            src, _ = printed_source(name, version, face, lang)
            if src:
                sources.append(src)
        sources.append(english_source(name, db.get(name), version, face))
        for target, url in sources:
            if target.exists():
                return "existing"
            if images.fetch(target, url):
                return "downloaded"
        return "missing" if images.missing(sources[-1][0]) else "failed"

    prefetch_jobs: list[prefetch.PrefetchJob] = []  # 最近一次；同時只跑一個

    @app.post("/api/card-images/prefetch")
    def start_prefetch(lang: str = "en") -> dict:
        """把 decks/ 裡所有牌的卡圖先下載到本機（背景執行，用 GET 查進度）。"""
        if lang != "en" and lang not in printed:
            raise HTTPException(400, f"不支援的卡片語言：{lang}")
        with lock:
            if prefetch_jobs and prefetch_jobs[-1].status == "running":
                raise HTTPException(409, "已經在下載了，等它跑完")
            job = prefetch.PrefetchJob(lang)
            prefetch_jobs[:] = [job]
        names = prefetch.deck_card_names(root / f for f in sorted(deck_files()))
        threading.Thread(target=prefetch.run, args=(job, names, db, printed.get(lang), prefetch_image),
                         daemon=True).start()
        return job.to_json()

    @app.get("/api/card-images/prefetch")
    def prefetch_status() -> dict:
        return prefetch_jobs[-1].to_json() if prefetch_jobs else {"status": "idle"}

    @app.post("/api/card-images/prefetch/cancel")
    def cancel_prefetch() -> dict:
        if prefetch_jobs and prefetch_jobs[-1].status == "running":
            prefetch_jobs[-1].cancel.set()
        return prefetch_status()

    # ---------------------------------------------------------------- 機翻詞彙表

    glossary_path = root / "data" / "glossary-zht.txt"

    def default_glossary() -> str:
        try:
            return GLOSSARY_DEFAULT.read_text(encoding="utf-8")
        except OSError:
            return ""

    @app.get("/api/glossary")
    def glossary() -> dict:
        """機翻用的詞彙表：有自訂的（data/glossary-zht.txt）就用自訂的，否則用預設。"""
        custom = glossary_path.exists()
        default = default_glossary()
        text = glossary_path.read_text(encoding="utf-8-sig") if custom else default
        return {"text": text, "default": default, "custom": custom,
                "path": str(glossary_path.relative_to(root)).replace("\\", "/")}

    @app.put("/api/glossary")
    def save_glossary(body: GlossaryText) -> dict:
        text = body.text.replace("\r\n", "\n")
        if text.strip() == default_glossary().strip():  # 跟預設一樣就不另存，之後預設更新時會跟著更新
            glossary_path.unlink(missing_ok=True)
        else:
            write_atomic(glossary_path, text.rstrip("\n") + "\n")
        return glossary()

    @app.delete("/api/glossary")
    def reset_glossary() -> dict:
        glossary_path.unlink(missing_ok=True)
        return glossary()

    # ---------------------------------------------------------------- 快取（設定頁）

    cache_dir = root / "data" / "cache"

    def rel(p: Path) -> str:
        return str(p.relative_to(root)).replace("\\", "/")

    def forge_current() -> tuple[Path | None, Path | None]:
        """目前 Forge 版本用的索引檔和錄製器編譯資料夾；沒裝 Forge 時都是 None（全部算舊版本）。"""
        try:
            index_file = index_cache_path(env, cache_dir)
        except OSError:
            return None, None
        try:
            build = cache_dir / "forge-events" / recorder.recorder_key(env)
        except OSError:
            build = None
        return index_file, build

    def battling() -> bool:
        """有對打或店家賽在跑（在用錄製器）。"""
        with lock:
            if any(j.status == "running" for j in jobs.values()):
                return True
        return tourney_running()

    def cache_report() -> dict:
        index_file, build = forge_current()
        items = {
            "images": {"path": rel(images.cache_dir), **caches.image_stats(images.cache_dir)},
            **{f"printed-{lang}": {"path": rel(pdb.cache_path), **caches.file_stats(pdb.cache_path), **pdb.stats()}
               for lang, pdb in printed.items()},
            "scryfall": {"path": rel(db.cache_path), **caches.file_stats(db.cache_path), "entries": len(db.cards)},
            "forge-index": {"path": rel(cache_dir) + "/forge_cards_*.json",
                            **caches.versioned_stats(caches.forge_index_files(cache_dir), index_file)},
            "recorder": {"path": rel(cache_dir / "forge-events"), "busy": battling(),
                         **caches.versioned_stats(caches.recorder_builds(cache_dir), build)},
        }
        total = sum(v["bytes"] for v in items.values())
        return {"root": rel(cache_dir), "total": total, "items": items}

    @app.get("/api/cache")
    def cache_info() -> dict:
        """data/cache 底下各種快取的大小和筆數。"""
        return cache_report()

    @app.delete("/api/cache/{kind}")
    def clear_cache(kind: str, scope: str = "all") -> dict:
        """清快取。scope：all（全部）、missing（只清「找不到」的紀錄，下次重查）、old（只清舊版本）。"""
        if kind == "images" and scope in ("all", "missing"):
            with images.lock:  # 等正在下載的那張圖寫完
                removed = caches.clear_images(images.cache_dir, missing_only=scope == "missing")
        elif kind.startswith("printed-") and kind[8:] in printed and scope in ("all", "missing"):
            removed = printed[kind[8:]].clear(missing_only=scope == "missing")
        elif kind == "forge-index" and scope == "old":
            removed = caches.remove_old(caches.forge_index_files(cache_dir), forge_current()[0])
        elif kind == "recorder" and scope == "old":
            if battling():
                raise HTTPException(409, "對打進行中，等打完再清")
            removed = caches.remove_old(caches.recorder_builds(cache_dir), forge_current()[1])
        else:
            raise HTTPException(400, f"不能這樣清除：{kind}（{scope}）")
        return {"removed": removed, **cache_report()}

    def with_covers(run: dict) -> dict:
        for p in run["pairings"]:  # 牌表路徑換成代表牌和顏色，網頁不需要知道檔案在哪
            # 結果資料夾裡的是牌表副本，檔名前面多了座位編號（沒有 Name 的牌組用檔名記代表牌）
            p["decks"] = [covers.get(path, snapshot=path is not None and path.is_relative_to(results))
                          for path in p.pop("deck_paths")]
        return run

    @app.get("/api/runs")
    def runs() -> JSONResponse:
        """所有結果的摘要（不含每一局）；每一局的清單在 /api/runs/{run}。

        直接回 JSONResponse：資料本來就是 JSON 型別，不用再過一次 FastAPI 的 jsonable_encoder。"""
        return JSONResponse([with_covers(r) for r in list_runs(results, user_dir=env.user_dir)])

    @app.get("/api/runs/{run}")
    def run_detail(run: str) -> JSONResponse:
        """一個結果的完整資料：摘要加上每一局（games）。"""
        try:
            return JSONResponse(with_covers(read_run(results, run, user_dir=env.user_dir)))
        except FileNotFoundError:
            raise HTTPException(404, "找不到這個結果") from None

    @app.get("/api/export/{run}")
    def export(run: str, game: list[str] | None = Query(None)) -> Response:
        try:
            name, text = export_markdown(results, run, games=game, type_of=type_of)
        except FileNotFoundError:
            raise HTTPException(404, "找不到這個結果") from None
        quoted = urllib.parse.quote(name)
        return Response(text, media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"})

    def run_dirs(ids: list[str]) -> tuple[list[Path], list[str]]:
        """網頁送來的結果 id → (結果資料夾, 已經不在的 id)。只能是 results/ 底下的一層，重複的只算一次。
        格式正確但資料夾已經不在（例如在另一個分頁刪掉了）的另外列出，不讓整批失敗；
        格式不對、跑出 results/、大小寫或結尾的點跟資料夾不一樣的，整批 404。"""
        out: list[Path] = []
        gone: list[str] = []
        for run in dict.fromkeys(ids):
            try:
                out.append(safe_run_dir(results, run))
            except FileNotFoundError:
                if valid_run_id(run) and not (results / run).exists():
                    gone.append(run)
                    continue
                raise HTTPException(404, f"找不到這個結果：{run}") from None
        return out, gone

    def recording(run: str) -> bool:
        """對打錄製中（結果資料夾名稱結尾是工作 id）。"""
        with lock:
            return any(j.status == "running" and run.endswith(f"-{j.id}") for j in jobs.values())

    def run_busy(run: str) -> str | None:
        """還在寫入的結果不能刪：對打錄製中，或正在產生 AI 分析報告。"""
        if recording(run):
            return "還在錄製中"
        with lock:
            if any(r == run and j.get("status") == "running" for (r, _), j in report_jobs.items()):
                return "正在產生 AI 分析報告"
        return None

    @app.post("/api/runs/export")
    def export_runs(body: RunIds) -> Response:
        """把選到的結果資料夾打包成一個 zip；別台電腦在回放頁匯入（或解壓放進 results/）就能看。
        用 POST 送 id 清單：結果很多時放在網址裡會太長。"""
        dirs, gone = run_dirs(body.ids)
        if not dirs:
            raise HTTPException(404, "選的結果都已經不在了")
        busy = [d.name for d in dirs if recording(d.name)]
        if busy:
            raise HTTPException(409, f"{'、'.join(busy)} 還在錄製中，等它結束再匯出")
        # 寫到暫存檔再送出：選很多批時整包放在記憶體裡會很大；送完就刪
        fd, tmp = tempfile.mkstemp(prefix="deckanvil-", suffix=".zip")
        os.close(fd)
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                for d in dirs:
                    for f in run_files(d):
                        info = zipfile.ZipInfo.from_file(f, f"{d.name}/{f.relative_to(d).as_posix()}", strict_timestamps=False)
                        info.compress_type = zipfile.ZIP_DEFLATED
                        data = f.read_bytes()
                        z.writestr(info, data if f.suffix == ".gz" else without_user_names(data))
        except BaseException:
            os.unlink(tmp)
            raise
        name = f"{dirs[0].name}.zip" if len(dirs) == 1 else f"deckanvil-results-{_stamp()}-{len(dirs)}批.zip"
        quoted = urllib.parse.quote(name)
        return FileResponse(tmp, media_type="application/zip", background=BackgroundTask(os.unlink, tmp),
                            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}",
                                     "X-Missing-Runs": str(len(gone))})

    @app.post("/api/runs/import")
    async def import_runs(request: Request, name: str = "") -> dict:
        """匯入別人匯出的 zip（請求內容就是 zip 檔本身）。name 是 zip 的檔名，
        zip 沒有外層資料夾時拿來當結果名稱。回傳匯入了哪些、哪些跳過和原因。"""
        ctype = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if ctype not in ZIP_TYPES:
            raise HTTPException(415, "要上傳 zip 檔")
        fd, tmp = tempfile.mkstemp(prefix="deckanvil-import-", suffix=".zip")
        try:
            size = 0
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > IMPORT_MAX_BYTES:
                        raise HTTPException(413, f"zip 超過 {IMPORT_MAX_BYTES >> 30} GB")
                    f.write(chunk)
            try:
                return await run_in_threadpool(import_zip, Path(tmp), results, name)
            except ImportProblem as e:
                raise HTTPException(400, str(e)) from None
        finally:
            os.unlink(tmp)

    @app.post("/api/runs/delete")
    def delete_runs(body: RunIds) -> dict:
        """把結果資料夾移到資源回收筒。還在寫入的跳過，回報哪些刪了、哪些沒刪和原因。"""
        deleted, skipped = [], []
        dirs, gone = run_dirs(body.ids)
        skipped += [{"id": run, "reason": "已經不在了（可能在別的分頁刪掉了）"} for run in gone]
        for d in dirs:
            reason = run_busy(d.name)
            if reason is None and (problem := recycle_problem(d)):
                reason = f"{problem}，刪掉就救不回來，請自己到檔案總管刪除"
            if reason is None:
                try:
                    trash(d)
                    deleted.append(d.name)
                    continue
                except OSError as e:
                    reason = f"移到資源回收筒失敗：{e}"
            skipped.append({"id": d.name, "reason": reason})
        return {"deleted": deleted, "skipped": skipped}

    @app.get("/api/replay/{run}/{game}")
    def replay(run: str, game: str, request: Request) -> Response:
        try:
            gz = replay_gzip(results, run, game)
            if gz is not None and "gzip" in request.headers.get("accept-encoding", ""):
                # 錄製器的 gz 原封不動送出去，瀏覽器自己解壓（每個瀏覽器都送 Accept-Encoding: gzip）
                return Response(gz.read_bytes(), media_type="application/json",
                                headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
            return JSONResponse(load_replay(results, run, game, type_of=type_of))
        except FileNotFoundError:
            raise HTTPException(404, "找不到這一局") from None
        except (ValueError, RecursionError) as e:
            raise HTTPException(400, f"這一局的回放壞了：{e}") from None

    # ---------------------------------------------------------------- LLM 駕駛設定

    def servers_info(profiles: list[dict]) -> dict[str, dict]:
        """每台伺服器：同時跑幾局、上次偵測、現在用了幾個名額、誰在用。駕駛用到的伺服器，加上正在用名額的。"""
        saved = pilot_settings.load_servers(root)
        usage = slots.usage()
        out: dict[str, dict] = {}
        backends = {pilot_settings.server_key(p): p["backend"] for p in profiles}
        for key in list(backends) + [k for k in usage if k not in backends]:
            backend = backends.get(key) or saved.get(key, {}).get("backend") or ""
            s, u = saved.get(key, {}), usage.get(key, {})
            out[key] = {"key": key, "backend": backend, "label": pilot_settings.server_label(key, backend),
                        "parallel": s.get("parallel", 1), "checked": s.get("checked"),
                        "used": u.get("used", 0), "holders": u.get("holders", {})}
        return out

    def with_servers(profiles: list[dict]) -> list[dict]:
        return [dict(p, server=pilot_settings.server_key(p)) for p in profiles]

    @app.get("/api/pilot/profiles")
    def pilot_profiles() -> dict:
        problems: list[str] = []
        profiles = pilot_settings.load_profiles(root, problems)
        return {"profiles": with_servers(profiles), "servers": servers_info(profiles),
                "path": str(pilot_settings.settings_path(root).relative_to(root)), "problems": problems}

    @app.get("/api/forge-ai")
    def forge_ai_options() -> dict:
        """對打頁和店家賽的 Forge AI 難度、風格選單。"""
        return forgeai.options(env)

    @app.put("/api/pilot/profiles")
    def save_pilot_profiles(body: PilotProfiles) -> dict:
        try:
            profiles = pilot_settings.save_profiles(root, body.profiles, body.servers)
        except pilot_settings.SettingsError as e:
            raise HTTPException(400, str(e)) from None
        return {"profiles": with_servers(profiles), "servers": servers_info(profiles)}

    @app.get("/api/pilot/servers")
    def pilot_servers() -> list[dict]:
        """設定 → 對打的「LLM 同時跑幾局」清單。"""
        return list(servers_info(pilot_settings.load_profiles(root)).values())

    # ---------------------------------------------------------------- 偵測可以同時跑幾局

    capacity_jobs: dict[str, pilot_capacity.CapacityJob] = {}

    @app.post("/api/pilot/capacity")
    def start_capacity(body: CapacityRequest) -> dict:
        """讀伺服器設定，勾了實測就同時送好幾題接近實際對局大小的題目（背景執行，用 GET 查進度）。伺服器上已經有請求在跑
        （可能是別人在用）時先回 busy，網頁問過使用者、帶 force 再送一次才測。"""
        try:
            profile = pilot_settings.normalize(body.profile)
        except pilot_settings.SettingsError as e:
            raise HTTPException(400, str(e)) from None
        key = pilot_settings.server_key(profile)
        with lock:
            if any(j.status == "running" for j in capacity_jobs.values()):
                raise HTTPException(409, "已經在偵測了，等它跑完")
        info = pilot_capacity.read_server(profile)
        probe = body.probe and profile["backend"] not in pilot_platforms.CLOUD
        if probe and info.busy and not body.force:
            return {"status": "busy", "busy": info.busy, "key": key}
        job = pilot_capacity.CapacityJob(uuid.uuid4().hex[:8], key, probe=probe)
        with lock:
            if any(j.status == "running" for j in capacity_jobs.values()):
                raise HTTPException(409, "已經在偵測了，等它跑完")
            capacity_jobs[job.id] = job

        def work() -> None:
            history = None
            if info.kind == "vllm" or probe:  # KV 估計和「一題要幾秒」都照這台電腦打過的實際對局大小算
                try:
                    history = pilot_capacity.decision_stats(results, profile["model"])
                except OSError:
                    pass
            pilot_capacity.run_job(job, profile, memory=sysinfo.forge_memory_cap(env.xmx), info=info, history=history)
            if job.status == "done":
                try:
                    pilot_settings.record_check(root, key, profile["backend"],
                                                {"time": job.time, "recommended": job.recommended,
                                                 "probe": job.probe, "reasons": job.reasons})
                except OSError:
                    pass

        threading.Thread(target=work, daemon=True).start()
        return job.to_json()

    @app.get("/api/pilot/capacity/{job_id}")
    def capacity_status(job_id: str) -> dict:
        job = capacity_jobs.get(job_id)
        if not job:
            raise HTTPException(404, "找不到這次偵測")
        return job.to_json()

    @app.get("/api/pilot/models")
    def pilot_models(host: str = pilot_settings.DEFAULT_OLLAMA_HOST,
                     base_url: str = pilot_settings.DEFAULT_BASE_URL) -> dict:
        return pilot_settings.model_catalog(host, base_url)

    def from_this_computer(request: Request) -> None:
        """金鑰的 API 只給這台電腦用。viewer 用 --host 開放給其他電腦時，別人也連得到網頁，但不能存、刪、測金鑰。
        連線位址和 Host 標頭都要是本機：只看位址的話，經過這台電腦上的轉送程式進來的也會過。"""
        try:
            ip = ipaddress.ip_address(request.client.host if request.client else "")
            local = (getattr(ip, "ipv4_mapped", None) or ip).is_loopback
        except ValueError:
            local = False
        host = request.headers.get("host", "")
        name = host[:host.find("]") + 1] if host.startswith("[") else host.partition(":")[0]
        if not local or name not in LOCAL_HOSTS:
            raise HTTPException(403, "API key 只能在執行 DeckAnvil 的那台電腦上設定，而且要用 127.0.0.1 或 localhost 開網頁")

    def key_result(action: Callable[[], dict]) -> dict:
        try:
            return action()
        except pilot_settings.SettingsError as e:
            raise HTTPException(404, str(e)) from None

    @app.put("/api/pilot/keys/{platform}", dependencies=[Depends(from_this_computer)])
    async def save_pilot_key(platform: str, request: Request) -> dict:
        """先連平台測試，能用才存進系統的密碼庫。回應只有 ok 和原因，不會有金鑰。

        內容自己解：交給 pydantic 的話，格式不對時的 422 會把收到的內容（金鑰）原樣放進回應。"""
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "要用 JSON 送")
        try:
            data = json.loads(await request.body())
        except ValueError:
            data = None
        key = data.get("key") if isinstance(data, dict) else None
        return await run_in_threadpool(key_result, lambda: pilot_settings.save_key(platform, key))

    @app.post("/api/pilot/keys/{platform}/test", dependencies=[Depends(from_this_computer)])
    def test_pilot_key(platform: str, body: Confirm) -> dict:
        return key_result(lambda: pilot_settings.test_key(platform))

    @app.delete("/api/pilot/keys/{platform}", dependencies=[Depends(from_this_computer)])
    def delete_pilot_key(platform: str) -> dict:
        return key_result(lambda: pilot_settings.delete_key(platform))

    @app.post("/api/pilot/test")
    def pilot_test(profile: dict) -> dict:
        try:
            return pilot_settings.test_profile(profile)
        except pilot_settings.SettingsError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "找不到這個工作")
        ev = cancels.get(job_id)
        if job.status == "running" and ev is not None:
            ev.set()
            job.message = "停止中…"
        return asdict(job)

    def pilot_label(pilot_id: str, ai: forgeai.ForgeAi) -> str:
        if pilot_id == "forge":
            return ai.label
        if pilot_id == HUMAN:
            return "我自己"
        if pilot_id == FRIEND:
            return "朋友"
        p = pilot_settings.find_profile(root, pilot_id)
        return f"{p['name']}（{p['model']}）"
    def run_analysis(run_dir: Path, refresh: bool = False) -> str:
        """對一個結果資料夾跑對局分析（寫到 <結果>/analysis/）。成功回傳 "ready"，失敗回傳原因，不丟例外。"""
        from ..analyze import cached_analysis

        try:
            cached_analysis(run_dir, user_dir=env.user_dir, forge_dir=env.forge_dir,
                            cards_cache=root / "data" / "cache" / "cards.json", refresh=refresh)
            return "ready"
        except Exception as e:  # noqa: BLE001 — 分析失敗不影響對打結果
            return f"分析失敗：{e}"

    @app.get("/api/analysis/{run}")
    def analysis(run: str, refresh: bool = False) -> dict:
        """對局分析（deckanvil analyze）：結果存在 <結果>/analysis/，log 沒變就直接讀快取。

        forge-sim 的結果讀 logs/；對打頁錄的回放先轉成同樣格式的文字 log（deckanvil.replaylog）。
        """
        from ..analyze import cached_analysis
        from ..replaylog import is_replay_run, replay_ids

        try:
            d = safe_run_dir(results, run)
        except FileNotFoundError:
            raise HTTPException(404, "找不到這個結果") from None
        replay = is_replay_run(d)
        if not (d / "logs").is_dir() and not replay:
            raise HTTPException(400, "這個結果沒有可以分析的對局紀錄")
        try:
            data = cached_analysis(d, user_dir=env.user_dir, forge_dir=env.forge_dir,
                                   cards_cache=root / "data" / "cache" / "cards.json", refresh=refresh)
        except (FileNotFoundError, ValueError) as e:
            raise HTTPException(400, str(e)) from None
        ids = replay_ids(d) if replay else []
        for deck in data["decks"]:  # 對應到回放頁的局 id
            for g in [*deck.get("key_games", []), *deck.get("games", [])]:
                ref = g.get("game") or g.get("id")
                log, _, num = ref.rpartition("#")
                if replay:  # 回放：games.log 的第 n 局 → game-XXX
                    n = int(num) - 1
                    g["replay"] = ids[n] if 0 <= n < len(ids) else None
                else:  # forge-sim：<log 檔名去掉 .log>.<從 0 起算的局號>
                    g["replay"] = f"{Path(log).stem}.{int(num) - 1}"
        report = d / "analysis" / "claude-report.md"
        data["claude_report"] = report.read_text(encoding="utf-8") if report.exists() else None
        for i, deck in enumerate(data["decks"]):  # AI 報告每副牌的視角各一份
            deck["ai_report"] = ai_report.read_report(d, deck["slug"], legacy=i == 0)
        data["run"] = run
        return data

    def report_deck(d: Path, deck: str | None) -> tuple[str, bool] | None:
        """AI 報告要寫哪副牌的視角：回傳 (slug, 是不是第一副牌)。沒給就用第一副牌；還沒有分析回傳 None。
        slug 會拿來組檔名，只認 analysis.json 裡有的。"""
        try:
            decks = json.loads((d / "analysis" / "analysis.json").read_text(encoding="utf-8")).get("decks", [])
            slugs = [x["slug"] for x in decks if ai_report.valid_slug(x.get("slug"))]
        except (OSError, ValueError, AttributeError, TypeError, RecursionError):  # 別人給的可能不是這個樣子
            return None
        if not slugs:
            return None
        if deck is None:
            return slugs[0], True
        if deck not in slugs:
            raise HTTPException(404, "這個結果的分析裡沒有這副牌")
        return deck, deck == slugs[0]

    # ---------------------------------------------------------------- AI 分析報告

    report_jobs: dict[tuple[str, str], dict] = {}  # (結果 id, 牌組 slug) → 產生中的報告（每個視角同時只跑一份）

    @app.get("/api/report/settings")
    def report_settings() -> dict:
        s = ai_report.load_settings(root)
        profiles = [{"id": p["id"], "name": p["name"], "backend": p["backend"], "model": p["model"]}
                    for p in pilot_settings.load_profiles(root)]
        return {**s, "default_prompt": ai_report.DEFAULT_PROMPT, "profiles": profiles,
                "path": str(ai_report.settings_path(root).relative_to(root))}

    @app.put("/api/report/settings")
    def save_report_settings(body: ReportSettings) -> dict:
        return ai_report.save_settings(root, body.profile, body.prompt)

    @app.post("/api/analysis/{run}/ai-report")
    def start_ai_report(run: str, body: ReportSettings, deck: str | None = None) -> dict:
        """用選的 LLM 設定寫 AI 分析報告（背景執行，用 GET 查進度）。prompt 留空就用預設。
        deck 是哪副牌的視角（analysis.json 的 slug），沒給就是第一副牌。"""
        try:
            d = safe_run_dir(results, run)
        except FileNotFoundError:
            raise HTTPException(404, "找不到這個結果") from None
        which = report_deck(d, deck) if (d / "analysis" / "report.md").exists() else None
        if which is None:
            raise HTTPException(400, "這個結果還沒有基本數據分析，先打開分析讓它算完")
        slug, first = which
        try:
            profile = pilot_settings.find_profile(root, body.profile or "")
        except pilot_settings.SettingsError as e:
            raise HTTPException(400, str(e)) from None
        ai_report.save_settings(root, profile["id"], body.prompt)  # 記住這次的選擇
        job = {"status": "running", "text": "", "message": "準備資料…", "profile": profile["name"],
               "model": profile["model"], "started": time.time()}
        with lock:  # 檢查和登記在同一段鎖裡：同時按兩次（或兩個分頁）只會開一份，Claude 不會重複計費
            if report_jobs.get((d.name, slug), {}).get("status") == "running":
                raise HTTPException(409, "這副牌的 AI 報告正在產生中")
            report_jobs[(d.name, slug)] = job

        def progress(text: str, message: str) -> None:
            job["text"], job["message"] = text, message

        def work() -> None:
            try:
                out = ai_report.generate(d, profile, body.prompt, cards_cache=root / "data" / "cache" / "cards.json",
                                         on_progress=progress, deck=slug, legacy=first)
                job.update(status="done", text=out["text"], result=out,
                           message=f"完成，花了 {out['seconds']:.0f} 秒" + (f"、約 ${out['cost']:.3f}" if out["cost"] else "")
                           + ("。注意：輸出到上限被截斷，報告不完整" if out.get("truncated") else ""))
            except Exception as e:  # noqa: BLE001 — 錯誤要回報給網頁
                job.update(status="error", message=str(e))

        threading.Thread(target=work, daemon=True).start()
        return job

    @app.get("/api/analysis/{run}/ai-report")
    def ai_report_status(run: str, deck: str | None = None) -> dict:
        try:
            d = safe_run_dir(results, run)
        except FileNotFoundError:
            raise HTTPException(404, "找不到這個結果") from None
        which = report_deck(d, deck)
        if which is None:
            return {"status": "none"}
        slug, first = which
        job = report_jobs.get((d.name, slug))
        if job:
            return {**job, "elapsed": round(time.time() - job["started"])}
        saved = ai_report.read_report(d, slug, legacy=first)
        return {"status": "saved", **saved} if saved else {"status": "none"}

    @app.get("/api/system/resources")
    def system_resources() -> dict:
        """這台電腦的 CPU、記憶體和建議的 Forge 平行數量。網頁要先問過使用者、對方同意才會呼叫。"""
        return sysinfo.resources(env.xmx)

    bench_jobs: dict[str, forgebench.BenchJob] = {}
    bench_cancels: dict[str, threading.Event] = {}

    def bench_running() -> bool:
        return any(j.status == "running" for j in bench_jobs.values())

    app.state.bench_busy = bench_running  # 實測中：不能開對局（會搶 CPU，也共用 forge-user 的卡片載入設定）

    @app.post("/api/system/benchmark")
    def start_benchmark() -> dict:
        """實測同時開幾個 Forge 最快（背景執行，用 GET 查進度）。網頁要先問過使用者、對方勾了實測才會呼叫。"""
        if app.state.forge_busy():
            raise HTTPException(409, "Forge 正在安裝或更新，等它完成再測")
        if battling():
            raise HTTPException(409, "有對打或店家賽在跑，等它打完再測：同時跑的話測出來的數字不準")
        cap = min(sysinfo.MAX_PARALLEL, sysinfo.cpu_count(), sysinfo.forge_memory_cap(env.xmx)[0] or sysinfo.MAX_PARALLEL)
        job = forgebench.BenchJob(uuid.uuid4().hex[:8], cap)
        cancel = threading.Event()
        with lock:
            if bench_running():
                raise HTTPException(409, "已經在實測了，等它跑完")
            bench_jobs[job.id] = job
            bench_cancels[job.id] = cancel
        threading.Thread(target=forgebench.run_job, args=(job, env),
                         kwargs={"cache_dir": root / "data" / "cache", "cancel": cancel}, daemon=True).start()
        return job.to_json()

    @app.get("/api/system/benchmark/{job_id}")
    def benchmark_status(job_id: str) -> dict:
        job = bench_jobs.get(job_id)
        if not job:
            raise HTTPException(404, "找不到這次實測")
        return job.to_json()

    @app.post("/api/system/benchmark/{job_id}/cancel")
    def cancel_benchmark(job_id: str) -> dict:
        job = bench_jobs.get(job_id)
        if not job:
            raise HTTPException(404, "找不到這次實測")
        bench_cancels[job_id].set()
        return job.to_json()

    def check_friend_deck(body: FriendDeck) -> None:
        """朋友的牌組有問題就在開局前說：這時他還在輸入代碼的畫面，看得到原因。"""
        deck = parse_deck_text(body.text, default_name="朋友的牌組")
        problem = deck_size_problem(deck)
        if not problem:
            try:
                db.ensure(e.name for e in deck.main + deck.sideboard + deck.commander)
            except CardNotFound as e:
                raise HTTPException(400, f"朋友的牌組有找不到的牌：{e}") from None
            except OSError as e:
                raise HTTPException(502, f"房主這邊連不上 Scryfall，查不到朋友的牌：{e}") from None
            deck, _ = without_tokens(deck, db)
            problem = deck_size_problem(deck)
            idx = index()
            missing = check_deck([forge_name(db.get(e.name)) for e in deck.main + deck.commander], idx)[0] if idx is not None else []
            if missing:
                raise HTTPException(400, "房主的 Forge 沒有朋友牌組裡的這些牌：" + "、".join(missing))
        if problem:
            raise HTTPException(400, f"朋友的牌組：{problem}")

    @app.post("/api/battles")
    def battle(body: BattleRequest) -> dict:
        if app.state.forge_busy():
            raise HTTPException(409, "Forge 正在安裝或更新，等它完成再開始")
        if app.state.bench_busy():
            raise HTTPException(409, BENCH_BUSY)
        friend = body.opp_pilot == FRIEND
        if friend != (body.friend_deck is not None) or (friend and body.mine_pilot != HUMAN):
            raise HTTPException(400, "跟朋友打的時候，要自己坐我方，並附上朋友的牌組")
        mine, opp = deck_path(body.mine), None if friend else deck_path(body.opponent)
        if friend:
            check_friend_deck(body.friend_deck)
        for rel, p in ((body.mine, mine), *(() if friend else ((body.opponent, opp),))):
            problem = deck_size_problem(parse_deck(p))
            if problem:
                raise HTTPException(400, f"{rel}：{problem}，請先到「牌組」頁修正")
        pilot_ids = {0: body.mine_pilot or "forge", 1: body.opp_pilot or "forge"}
        human = pilot_ids[0] == HUMAN
        if pilot_ids[1] == HUMAN:
            raise HTTPException(400, "自己打的時候請坐我方")
        ais = {0: forgeai.ForgeAi(body.mine_level, body.mine_style), 1: forgeai.ForgeAi(body.opp_level, body.opp_style)}
        for s, ai in ais.items():
            if pilot_ids[s] == "forge" and (problem := forgeai.problem(env, ai)):
                raise HTTPException(400, f"{problem}，請重新選")
        # 要另外告訴 Forge 的座位；原本的 Forge AI（快速、預設風格）不用
        forge_ai = {s: ai for s, ai in ais.items() if pilot_ids[s] == "forge" and ai != forgeai.PLAIN}
        search = any(ai.search for ai in forge_ai.values())
        if human and pilot_ids[1] not in ("forge", FRIEND):
            raise HTTPException(400, "自己打的時候，對手目前只能選 Forge AI")
        if human and body.games != 1:
            raise HTTPException(400, "自己打的時候一次打一局")
        try:
            labels = [pilot_label(pilot_ids[s], ais[s]) for s in (0, 1)]
        except pilot_settings.SettingsError as e:
            raise HTTPException(400, str(e)) from None
        llm_seats = [s for s, pid in pilot_ids.items() if pid not in ("forge", HUMAN, FRIEND)]
        profiles = {s: pilot_settings.find_profile(root, pilot_ids[s]) for s in llm_seats}
        keys = sorted({pilot_settings.server_key(p) for p in profiles.values()})  # 用到的 LLM 伺服器
        note = None
        if llm_seats:
            # 同時跑幾局看設定（雙方不同伺服器取小的）；局數上限是每個名額 10 局
            limit = min(slots.limit(k) for k in keys)
            max_games = min(MAX_LLM_GAMES_CAP, MAX_LLM_GAMES * limit)
            if body.games > max_games:
                raise HTTPException(400, f"有 LLM 駕駛時一次最多 {max_games} 局（同時跑 {limit} 局 × 每局 {MAX_LLM_GAMES} 局，"
                                         f"最多 {MAX_LLM_GAMES_CAP} 局；每局約 10～20 分鐘）")
        elif not body.bulk and body.games > MAX_GAMES:
            raise HTTPException(400, f"一次最多 {MAX_GAMES} 局；要打更多局，先到「設定 → 對打」打開「大量對局」")
        granted = 0
        if llm_seats:
            want = min(body.games, limit)
            busy = {k: (slots.free(k), slots.busy_text(k)) for k in keys}  # 拿之前誰在用，寫進說明
            granted = slots.acquire(keys, want, "對打")
            if granted == 0:
                k = next((k for k in keys if slots.free(k) == 0), keys[0])
                label = pilot_settings.server_label(k, next(p["backend"] for p in profiles.values()
                                                            if pilot_settings.server_key(p) == k))
                raise HTTPException(409, f"{label} 同時 {slots.limit(k)} 局的名額都在用（{slots.busy_text(k)}），"
                                         "等它空出來，或到「設定 → LLM 駕駛」調高同時跑幾局")
            if granted < want:
                k = min(keys, key=lambda k: busy[k][0])
                note = f"LLM 名額只剩 {granted} 個（{busy[k][1]}），這次同時跑 {granted} 局"
            parallel = granted
            processes = granted
        else:
            parallel = body.parallel if body.bulk else 1
            processes = len(recorder.split_games(body.games, parallel))
        job = Job(uuid.uuid4().hex[:8], body.games, seed=body.seed if body.seed is not None else recorder.new_seed(),
                  pilots=labels, llm=bool(llm_seats), processes=processes, note=note, human=human, friend=friend)
        cancel = threading.Event()
        decision_lock = threading.Lock()  # 平行好幾局時，決策從好幾個 bridge 的執行緒來
        session = PlaySession() if human else None
        friend_session = PlaySession() if friend else None
        with lock:  # 檢查和登記在同一段鎖裡，連按兩次「開始」只會開一局
            if human and any(j.human and j.status == "running" for j in jobs.values()):
                raise HTTPException(409, "還有一局沒打完：重新整理對打頁可以接回去，或先結束那一局")
            jobs[job.id] = job
            cancels[job.id] = cancel
            if session:
                plays.clear()  # 打完的那幾局不用再留著畫面
                plays[job.id] = [s for s in (session, friend_session) if s]

        def add_output(*lines: str) -> None:
            job.output = (job.output + list(lines))[-MAX_OUTPUT_LINES:]

        def on_game(g: recorder.RecordedGame) -> None:
            job.done += 1
            job.wins[2 if g.winner is None else g.winner] += 1
            result = "平手" if g.winner is None else ("我方勝" if g.winner == 0 else "對手勝")
            add_output(f"[deckanvil] 第 {g.index + 1} 局：{result}，{g.turns} 回合，{g.steps} 步，{g.ms / 1000:.1f} 秒")
            job.message = "對打中…"

        starting = (f"Forge 啟動中（同時開 {job.processes} 個，載入卡牌資料約需 10～20 秒）…" if job.processes > 1
                    else "Forge 啟動中（載入卡牌資料約需 10 秒）…")

        def on_output(line: str) -> None:
            if job.done == 0 and not job.decisions:
                job.message = starting
            add_output(line)

        absent = AbsentPilots()

        def on_decision(ev) -> None:
            side = "我方" if ev.seat == 0 else "對手"
            with decision_lock:
                job.decisions = (job.decisions + [ev])[-MAX_DECISIONS:]
                if absent.add(side, str(ev.game), ev):
                    add_output(f"[deckanvil] 第 {ev.game + 1} 局第 {ev.turn or 0} 回合起，{side} LLM 沒有在打，由 Forge AI 代打：{ev.absent}")
                job.absent = absent.now()
            job.message = f"第 {ev.game + 1} 局，第 {ev.turn or 0} 回合：{side} LLM 剛決定「{ev.choice}」（{ev.seconds:.0f} 秒）"

        released = []

        def free_slots() -> None:
            """還 LLM 名額（只還一次）。在改 job.status 之前還，網頁看到結束時名額已經空出來。"""
            if granted and not released:
                released.append(True)
                slots.release_and_unload(keys, granted, "對打", profiles.values())

        def make_agents() -> dict:
            """每個 Forge 行程一組新的駕駛（筆記是每局各自的）；Ollama 等名額都還了才卸載。"""
            made = {s: pilot_settings.make_backend(profiles[s], unload=False) for s in llm_seats}
            for b in made.values():
                b.sheets_dir = results
            return made

        def work() -> None:
            agents = {}
            friend_dir = None
            try:
                job.message = "準備牌組、編譯錄製器…"
                opp_file = opp
                if friend:  # 錄製器會留一份牌表在結果資料夾，這個檔用完就刪；不放進自己的 decks/
                    friend_dir = tempfile.TemporaryDirectory(prefix="deckanvil-friend-")
                    slug = re.sub(r"[^\w-]+", "_", body.friend_deck.name).strip("_")[:40] or "牌組"
                    opp_file = Path(friend_dir.name) / f"朋友-{slug}.txt"
                    opp_file.write_text(body.friend_deck.text, encoding="utf-8")
                if llm_seats:
                    job.message = "載入 LLM 設定…"
                    agents = make_agents()
                    job.message = starting
                if note:
                    add_output(f"[deckanvil] {note}")
                run = recorder.record_games(env, mine, opp_file, games=body.games, db=db, seed=job.seed,
                                            on_game=on_game, on_output=on_output,
                                            cache_dir=root / "data" / "cache",
                                            out_dir=results / f"replay-{_stamp()}-{job.id}",
                                            timeout=7200 if agents else recorder.LEVEL_TIMEOUT if search else 120,
                                            agents=agents or None, pilots=dict(enumerate(labels)),
                                            agent_factory=make_agents if agents else None,
                                            on_decision=on_decision, cancel=cancel, parallel=parallel,
                                            forge_ai=forge_ai or None,
                                            **({"human": session} if session else {}),
                                            **({"friend": friend_session} if friend_session else {}))
                free_slots()  # LLM 打完了，分析不需要名額
                job.run_id = run.out_dir.name if run.games else None
                if session and not run.games:  # 自己打到一半按「中止」：沒有東西可以看，空的結果資料夾不留
                    shutil.rmtree(run.out_dir, ignore_errors=True)
                if run.games:  # 打完就跑基本數據分析，分析畫面打開時直接讀快取
                    job.message = "分析對局…"
                    job.analysis = run_analysis(run.out_dir)
                job.status = "done"
                job.message = (f"已停止，保留 {len(run.games)} 局" if cancel.is_set()
                               else f"完成 {len(run.games)} 局")
                job.warning = "；".join([*([run.warning] if run.warning else []), *absent.summary()]) or None
            except Exception as e:  # noqa: BLE001 — 錯誤要回報給網頁
                free_slots()
                job.status = "error"
                job.message = str(e)
                add_output(*traceback.format_exc().splitlines())
            finally:
                free_slots()
                for s in (session, friend_session):
                    if s:
                        s.close()
                if friend_dir:
                    friend_dir.cleanup()

        try:
            threading.Thread(target=work, daemon=True).start()
        except BaseException:
            if granted:
                slots.release(keys, granted, "對打")
            raise
        return asdict(job)

    @app.get("/api/jobs")
    def job_list() -> list[dict]:
        """工作清單（不含輸出和決策）：網頁重新整理後用來接回還在跑的對打。"""
        with lock:
            items = list(jobs.values())
        return [{"id": j.id, "status": j.status, "total": j.total, "done": j.done, "llm": j.llm, "pilots": j.pilots,
                 "human": j.human, "friend": j.friend} for j in items]

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: str) -> dict:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "找不到這個工作")
        return asdict(job)

    def play_session(job_id: str, seat: int) -> PlaySession:
        sessions = plays.get(job_id) or []
        if not 0 <= seat < len(sessions):
            raise HTTPException(404, "找不到這一局")
        return sessions[seat]

    @app.get("/api/rooms")
    def room_config() -> dict:
        """跟朋友打：網頁要連哪些中繼站找對方（見 ROOM_RELAYS）。"""
        return {"relays": ROOM_RELAYS, "stun": ROOM_STUN}

    @app.get("/api/jobs/{job_id}/play")
    def play_view(job_id: str, since: int = -1, frame: int = -1, seat: int = 0) -> dict:
        """自己打的畫面，seat 1 是朋友看到的。長輪詢：有比 since 新的才回，最多等 20 秒。"""
        return play_session(job_id, seat).view(since, frame)

    @app.post("/api/jobs/{job_id}/play")
    def play_act(job_id: str, body: PlayAction, seat: int = 0) -> dict:
        try:
            play_session(job_id, seat).act(body.model_dump(exclude_none=True))
        except PlayError as e:
            raise HTTPException(409, str(e)) from None
        return {}

    # 店家賽分頁（tourneyapi.py）。trash／recycle_problem 用的時候才查：測試會換掉這兩個
    tourney_running = tourneyapi.register(app, root=root, env=env, db=db, covers=covers, deck_path=deck_path,
                                          trash=lambda p: trash(p), recycle_problem=lambda p: recycle_problem(p),
                                          stamp=_stamp, slots=slots)

    def busy() -> str | None:
        """有沒有不能被打斷的工作；有的話說是什麼。"""
        if battling():
            return "還有對打或店家賽在跑"
        if any(j.get("status") == "running" for j in list(report_jobs.values())):
            return "正在產生 AI 報告"
        return None

    setup = forgesetup.register(app, root=root, env=env, db=db, busy=busy)  # 在網頁上安裝、更新 Forge
    app.state.forge_busy = setup.running
    updating = appupdate.register(app, root=root, busy=lambda: "正在安裝或更新 Forge" if setup.running() else busy())

    def human_game() -> Job | None:
        with lock:
            return next((j for j in jobs.values() if j.human and j.status == "running"), None)

    def quit_warning() -> str | None:
        """現在結束會中斷什麼。"""
        if updating():
            return "DeckAnvil 正在更新，更新完會自己重新啟動。現在結束的話這次更新就不算。"
        if setup.running():
            return "正在安裝或更新 Forge，結束的話要重新來過。"
        if job := human_game():
            return ("你正在跟朋友打，結束的話兩邊都會中斷，不會留下紀錄。" if job.friend
                    else "這一局還沒打完，結束的話不會留下紀錄。")
        if app.state.bench_busy():
            return "正在實測同時跑幾個 Forge，結束會中斷它。"
        return f"{why}，結束會中斷它。" if (why := busy()) else None

    def working() -> bool:
        """有沒有要做完才能自動結束的事。自己打的那一局不算：人走了它不會自己打完。"""
        with lock:
            games = any(j.status == "running" and not j.human for j in jobs.values())
        return bool(games or tourney_running() or updating() or setup.running() or app.state.bench_busy()
                    or any(j.get("status") == "running" for j in list(report_jobs.values()))
                    or (prefetch_jobs and prefetch_jobs[-1].status == "running"))

    def stop_work() -> None:
        """停掉所有 Forge，等它們關了才回來：這個程式結束時，Forge 不會自己跟著關。"""
        with lock:
            events = [cancels[j.id] for j in jobs.values() if j.status == "running"]
        for ev in [*events, *list(bench_cancels.values())]:
            ev.set()
        app.state.stop_tournaments()
        end = time.monotonic() + 10
        while (battling() or app.state.bench_busy()) and time.monotonic() < end:
            time.sleep(0.1)

    app.state.working = working
    app.state.playing = lambda: human_game() is not None
    app.state.presence = appwindow.register(app, why=quit_warning, stop=stop_work)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def home() -> HTMLResponse:
        return HTMLResponse(prefs.into((STATIC / "index.html").read_text(encoding="utf-8")),
                            headers={"Cache-Control": "no-store"})  # 裡面有設定，按「上一頁」也要拿新的

    @app.put("/api/viewer-settings")
    async def save_viewer_settings(body: PrefsBody) -> dict:  # 不丟到別的執行緒：改完馬上重新整理時，要比首頁先處理
        try:
            prefs.update(body.values, body.page, body.n)
        except PrefsProblem as e:
            raise HTTPException(400, str(e)) from None
        except OSError as e:
            raise HTTPException(500, f"設定存不進 {prefs.path}：{e.strerror or e}") from None
        return {"ok": True}

    return app


def _stamp() -> str:
    import datetime as dt

    return f"{dt.datetime.now():%Y%m%d-%H%M%S}"


def serve(root: Path, env: ForgeEnv, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True,
          window: bool = False) -> None:
    """window：像一般程式一樣用（appwindow.py）：開獨立視窗、已經開著就打開那一個、網頁都關了自動結束。"""
    import socket
    import webbrowser

    import uvicorn

    url = f"http://{host}:{port}/"
    def taken() -> bool:
        with socket.socket() as s:
            s.settimeout(1)
            return s.connect_ex(("127.0.0.1" if host in ("0.0.0.0", "::", "") else host, port)) == 0

    end, ending = time.monotonic() + 20, False
    while taken():
        other = appwindow.running(url) if window else None
        ending = ending or bool(other and other.get("quitting"))
        if ending and time.monotonic() < end:  # 剛按了結束就又打開：等它關完再開新的
            time.sleep(0.3)
            continue
        if other and open_browser:
            print(f"DeckAnvil 已經開著：{url}")
            appwindow.open_window(url)
            return
        raise ValueError(f"連接埠 {port} 已經有程式在用，可能是 DeckAnvil 已經開著：先看看 http://127.0.0.1:{port}/。"
                         f"不是的話，用 deckanvil viewer --port {port + 1} 換一個")

    if host in ("0.0.0.0", "::", ""):
        # 給其他電腦連線時列不出所有可能的名稱，不檢查 Host
        allowed = None
        print("注意：viewer 開放給其他電腦連線，沒有 Host 檢查。網頁可以開 LLM 對局（付費平台會計費）、"
              "修改牌組，只在信任的網路使用。")
    else:
        allowed = list(dict.fromkeys([*LOCAL_HOSTS, f"[{host}]" if ":" in host else host]))
    app = create_app(root, env, allowed_hosts=allowed)

    def warm_runs() -> None:  # 第一次列結果要把每個 run.json 讀一遍（結果多時要一兩秒），開網頁前先在背景讀好
        try:
            list_runs(root / "results", user_dir=env.user_dir)
        except Exception:  # noqa: BLE001 — 只是預先讀，失敗了打開結果頁時會再讀一次
            pass

    threading.Thread(target=warm_runs, daemon=True).start()
    print(f"DeckAnvil viewer：{url}（Ctrl+C 結束）")
    # 按更新時網頁可能還有等待中的長請求，最多等 3 秒
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=3))
    if open_browser:

        def show() -> None:  # 真的開始服務了才開，連接埠不能用時不要跳出連不上的網頁
            while not server.started:
                time.sleep(0.1)
            (appwindow.open_window if window else webbrowser.open)(url)

        threading.Thread(target=show, daemon=True).start()
    updated = threading.Event()

    def restart() -> None:
        updated.set()
        server.should_exit = True

    app.state.restart = restart
    if host in LOCAL_HOSTS or host == "::1":  # 開放給其他電腦時不給：別人也按得到

        def leave() -> None:
            server.should_exit = True

        app.state.quit = leave
        if window:
            threading.Thread(target=appwindow.quit_when_unused, daemon=True,
                             args=(app.state.presence, app.state.working, app.state.playing, app.state.quit_app)).start()
    if selfupdate.install_kind() == "exe":
        threading.Thread(target=selfupdate.clean_old, args=(Path(sys.executable),), daemon=True).start()
    server.run()
    if updated.is_set():  # 伺服器停了、連接埠放開了，才開新版。網頁會自己重新整理，不用再開瀏覽器
        print("更新完成，重新啟動 DeckAnvil…")
        selfupdate.relaunch(["--home", str(root.resolve()), "viewer", "--host", host, "--port", str(port), "--no-browser",
                             "--forge-dir", str(env.forge_dir.absolute()), "--user-dir", str(env.user_dir.absolute()),
                             "--java", env.java, "--xmx", env.xmx, *([] if env.lazy_cards else ["--no-lazy-cards"]),
                             *(["--app"] if window else [])], hidden=window)
