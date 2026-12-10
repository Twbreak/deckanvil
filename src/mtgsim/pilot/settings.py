"""LLM 駕駛設定：存在 data/pilot-settings.json 的多組設定（profile），以及模型清單、憑證狀態、測試。

網頁的「設定」分頁讀寫這裡。API key 不經過這裡：Claude 用 `ant auth login` 或環境變數
ANTHROPIC_API_KEY，這裡只回報有沒有偵測到。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from .backends import PRICES, Backend, ClaudeBackend, OllamaBackend
from .bridge import describe_choice
from .sample import SAMPLE_HELLO, SAMPLE_REQUEST, SAMPLE_EXPECTED

BACKENDS = ("ollama", "claude", "skill")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
CLAUDE_MODELS = [
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5（預設，速度與品質平衡）"},
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5（最強，約 2 倍價格）"},
    {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5（最便宜、最快）"},
]
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"

DEFAULT_PROFILES = [
    {"id": "ollama-gemma4-26b", "name": "本機 gemma4:26b", "backend": "ollama", "model": "gemma4:26b",
     "effort": "medium", "num_ctx": 16384, "timeout": 300, "ollama_host": DEFAULT_OLLAMA_HOST, "instructions": ""},
    {"id": "claude-sonnet", "name": "Claude Sonnet 5.5", "backend": "claude", "model": "claude-sonnet-5-5",
     "effort": "medium", "num_ctx": 16384, "timeout": 120, "ollama_host": DEFAULT_OLLAMA_HOST, "instructions": ""},
]


class SettingsError(ValueError):
    pass


def settings_path(root: Path) -> Path:
    return root / "data" / "pilot-settings.json"


def load_profiles(root: Path) -> list[dict]:
    p = settings_path(root)
    if not p.exists():
        return [dict(x) for x in DEFAULT_PROFILES]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [dict(x) for x in DEFAULT_PROFILES]
    return [normalize(x) for x in data.get("profiles", [])]


def save_profiles(root: Path, profiles: list[dict]) -> list[dict]:
    clean = [normalize(x) for x in profiles]
    ids = [x["id"] for x in clean]
    if len(set(ids)) != len(ids):
        raise SettingsError("設定的 id 重複")
    names = [x["name"] for x in clean]
    if len(set(names)) != len(names):
        raise SettingsError("設定名稱重複，請換一個名字")
    p = settings_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "profiles": clean}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return clean


def normalize(x: dict) -> dict:
    """檢查並補齊一組設定的欄位。"""
    backend = x.get("backend")
    if backend not in BACKENDS:
        raise SettingsError(f"不認得的後端：{backend}（可用 {'、'.join(BACKENDS)}）")
    name = str(x.get("name") or "").strip()
    if not name:
        raise SettingsError("每組設定都要有名稱")
    model = str(x.get("model") or ("claude-code" if backend == "skill" else "")).strip()
    if not model:
        raise SettingsError(f"「{name}」沒有選模型")
    effort = x.get("effort") or "medium"
    if effort not in EFFORTS:
        raise SettingsError(f"「{name}」的思考強度 {effort} 不正確")
    host = str(x.get("ollama_host") or DEFAULT_OLLAMA_HOST).strip()
    if not re.match(r"^https?://", host):
        raise SettingsError(f"「{name}」的 Ollama 位址要以 http:// 或 https:// 開頭")

    def num(key: str, default: int, lo: int, hi: int) -> int:
        try:
            v = int(x.get(key) or default)
        except (TypeError, ValueError):
            raise SettingsError(f"「{name}」的 {key} 要是整數") from None
        return max(lo, min(hi, v))

    return {
        "id": str(x.get("id") or uuid.uuid4().hex[:8]),
        "name": name[:60],
        "backend": backend,
        "model": model,
        "effort": effort,
        "num_ctx": num("num_ctx", 16384, 4096, 131072),
        "timeout": num("timeout", {"ollama": 300, "claude": 120, "skill": 600}[backend], 10, 3600),
        "ollama_host": host.rstrip("/"),
        "instructions": str(x.get("instructions") or "")[:4000],
    }


def find_profile(root: Path, profile_id: str) -> dict:
    for p in load_profiles(root):
        if p["id"] == profile_id:
            return p
    raise SettingsError(f"找不到 LLM 設定 {profile_id}，請到「設定」分頁確認")


def make_backend(profile: dict, keep_prompts: bool = False, root: Path | None = None) -> Backend:
    if profile["backend"] == "skill":
        from .skillqueue import DEFAULT_QUEUE, SkillBackend

        return SkillBackend(queue=(root / DEFAULT_QUEUE) if root else DEFAULT_QUEUE, timeout=float(profile["timeout"]),
                            instructions=profile["instructions"], keep_prompts=keep_prompts)
    if profile["backend"] == "claude":
        return ClaudeBackend(model=profile["model"], effort=profile["effort"], instructions=profile["instructions"],
                             timeout=float(profile["timeout"]), keep_prompts=keep_prompts)
    return OllamaBackend(model=profile["model"], effort=profile["effort"], instructions=profile["instructions"],
                         host=profile["ollama_host"], num_ctx=profile["num_ctx"], timeout=float(profile["timeout"]),
                         keep_prompts=keep_prompts)


# ---------------------------------------------------------------- 模型清單與憑證


def ollama_models(host: str = DEFAULT_OLLAMA_HOST) -> dict:
    """本機 Ollama 已安裝的模型。連不到就回報錯誤，不丟例外。"""
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
        return {"ok": False, "error": f"連不到 Ollama（{host}）：{getattr(e, 'reason', e)}", "models": []}
    models = []
    for m in data.get("models", []):
        det = m.get("details") or {}
        models.append({
            "id": m.get("name"),
            "size_gb": round((m.get("size") or 0) / 1e9, 1),
            "params": det.get("parameter_size"),
            "quant": det.get("quantization_level"),
            "thinking": "thinking" in (m.get("capabilities") or []),
        })
    models.sort(key=lambda m: m["id"] or "")
    return {"ok": True, "models": models}


def claude_credentials() -> dict:
    """偵測 Claude API 憑證：環境變數，或 ant auth login 的設定檔。不回傳任何金鑰內容。"""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return {"ok": True, "source": "環境變數 ANTHROPIC_API_KEY"}
    if os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return {"ok": True, "source": "環境變數 ANTHROPIC_AUTH_TOKEN"}
    ant = shutil.which("ant")
    if ant:
        try:
            out = subprocess.run([ant, "auth", "status"], capture_output=True, text=True, timeout=10,
                                 encoding="utf-8", errors="replace").stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        if "(active)" in out:
            return {"ok": True, "source": "ant auth login"}
        return {"ok": False, "source": None,
                "hint": "ant 已安裝但沒有登入：在終端機執行 ant auth login，或設定環境變數 ANTHROPIC_API_KEY 後重新啟動 viewer"}
    return {"ok": False, "source": None,
            "hint": "沒有偵測到憑證：安裝 ant 後執行 ant auth login，或設定環境變數 ANTHROPIC_API_KEY 後重新啟動 viewer"}


def model_catalog(host: str = DEFAULT_OLLAMA_HOST) -> dict:
    return {
        "ollama": ollama_models(host),
        "claude": {"models": CLAUDE_MODELS, "credentials": claude_credentials(),
                   "prices": {k: {"input": v[0], "output": v[1]} for k, v in PRICES.items()}},
        "efforts": list(EFFORTS),
    }


# ---------------------------------------------------------------- 測試


def test_profile(profile: dict) -> dict:
    """用固定的範例盤面問一次，回報回答、理由、耗時、費用。會真的呼叫模型（Claude 會計費）。"""
    profile = normalize(profile)
    if profile["backend"] == "skill":
        return {"ok": False, "error": "skill 模式要在 Claude Code 裡答題，不能在這裡測試。開始對打後，在 Claude Code 說「用 mtg-pilot skill 駕駛」。"}
    try:
        backend = make_backend(profile, keep_prompts=True)
    except Exception as e:  # noqa: BLE001 — 回報給網頁
        return {"ok": False, "error": str(e)}
    try:
        backend.start_game(dict(SAMPLE_HELLO))
        d = backend.decide(json.loads(json.dumps(SAMPLE_REQUEST)))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        backend.close()
    action = d.answer.get("action")
    valid_ids = {a["id"] for a in SAMPLE_REQUEST["actions"]}
    return {
        "ok": d.error is None and not d.answer.get("delegate") and action in valid_ids,
        "choice": describe_choice(SAMPLE_REQUEST, d),
        "reason": d.reason,
        "answer": d.answer,
        "expected": SAMPLE_EXPECTED,
        "matches_expected": action == SAMPLE_EXPECTED["action"],
        "seconds": round(d.seconds, 1),
        "cost": round(d.cost, 5),
        "usage": d.usage,
        "error": d.error or (None if action in valid_ids or d.answer.get("delegate") else f"選了不存在的動作 {action}"),
        "prompt": d.prompt,
    }
