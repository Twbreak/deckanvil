"""平台的 API key：存在作業系統的密碼庫（Windows 認證管理員、macOS 鑰匙圈、Linux 的 Secret Service）。

界線（docs/security.md 也寫了）：
- 金鑰只有一個方向：網頁貼上 → 這裡 → 密碼庫。之後只有送請求的程式讀得到（platforms.py、claude_client），
  網頁只問得到「有沒有存」。
- 不寫進設定檔、對局紀錄、匯出檔。密碼庫不能用就說不能用，不退回存成檔案。
- 要顯示或寫進紀錄的錯誤訊息先過 scrub：平台的錯誤訊息可能帶著一部分金鑰。

密碼庫用 keyring 套件，但自己指定後端，不用 keyring.get_keyring()：它會讀使用者的設定檔和環境變數，
可能換成存明文檔的後端；打包成執行檔後也找不到 entry point。
"""

from __future__ import annotations

import re
import sys
import threading

USERNAME = "api-key"
VAULT_NAMES = {"win32": "Windows 認證管理員", "darwin": "macOS 鑰匙圈"}
VAULT_NAME = VAULT_NAMES.get(sys.platform, "系統的密碼庫（Secret Service）")
MASK = "（金鑰已遮住）"

_lock = threading.Lock()  # 更換是「刪掉、再存」，中間不能讓別的執行緒讀到沒有


class VaultError(RuntimeError):
    """密碼庫不能用。訊息是給人看的中文，不含金鑰。"""


class KeyFormatError(ValueError):
    """貼上的東西不像 API key。訊息不含貼上的內容。"""


def _service(platform: str) -> str:
    return f"DeckAnvil/{platform}"


def _vault():
    """這個作業系統的密碼庫。測試換成假的（tests/conftest.py），不碰真的密碼庫。"""
    try:
        if sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring

            _ = WinVaultKeyring.priority  # 不能用時丟 RuntimeError
            vault = WinVaultKeyring()
            vault.persist = "local machine"  # 預設會跟著網域帳號漫遊到別台電腦
            return vault
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring

            _ = Keyring.priority
            return Keyring()
        from keyring.backends.SecretService import Keyring as SecretService

        _ = SecretService.priority
        return SecretService()
    except Exception as e:  # noqa: BLE001 — 少套件、沒有桌面環境…原因很多，都是不能用
        raise VaultError(f"{VAULT_NAME}不能用（{type(e).__name__}），所以沒辦法儲存 API key。"
                         "DeckAnvil 不會改存成一般檔案") from None


def _failed(action: str, e: Exception) -> VaultError:
    return VaultError(f"{VAULT_NAME}{action}失敗（{type(e).__name__}）。密碼庫如果上鎖了，解鎖後再試一次")


def check_format(key: object) -> str:
    """去掉前後空白；不像金鑰就丟 KeyFormatError。只擋一定不對的（空白、換行、中文），格式由平台判斷。"""
    if not isinstance(key, str) or not (key := key.strip()):
        raise KeyFormatError("還沒有貼上 API key")
    if not re.fullmatch(r"[\x21-\x7e]{8,512}", key):
        raise KeyFormatError("這看起來不是 API key：應該是一整串英文、數字和符號，中間沒有空格或換行")
    return key


def owner(key: str) -> str | None:
    """看開頭認出是哪個平台的金鑰；認不出來是 None。貼錯平台時不要把它送出去。"""
    if key.startswith("sk-ant-"):
        return "claude"
    if key.startswith("sk-"):
        return "chatgpt"
    return "gemini" if key.startswith(("AIza", "AQ.")) else None


def load(platform: str) -> str | None:
    """存著的金鑰；沒有就是 None。密碼庫不能用時丟 VaultError。"""
    with _lock:
        vault = _vault()
        try:
            return vault.get_password(_service(platform), USERNAME) or None
        except Exception as e:  # noqa: BLE001
            raise _failed("讀取", e) from None


def _drop(vault, platform: str) -> str | None:
    old = vault.get_password(_service(platform), USERNAME)
    if old is not None:
        vault.delete_password(_service(platform), USERNAME)
    return old


def save(platform: str, key: str) -> None:
    """存或更換。先刪再存：keyring 在 Windows 上直接覆蓋時，會把舊的金鑰改個名字留著。"""
    key = check_format(key)
    with _lock:
        vault, old = _vault(), None
        try:
            old = _drop(vault, platform)
            vault.set_password(_service(platform), USERNAME, key)
        except Exception as e:  # noqa: BLE001
            if old is not None:  # 沒換成功，把原來的放回去
                try:
                    vault.set_password(_service(platform), USERNAME, old)
                except Exception:  # noqa: BLE001
                    pass
            raise _failed("儲存", e) from None


def delete(platform: str) -> None:
    """刪掉；本來就沒有也算成功。"""
    with _lock:
        vault = _vault()
        try:
            _drop(vault, platform)
        except Exception as e:  # noqa: BLE001
            raise _failed("刪除", e) from None


# 平台錯誤訊息裡看得出是金鑰的片段：sk-…（OpenAI、Anthropic）、AIza…／AQ.…（Google），還有平台自己遮了中間的「abcd****wxyz」
_KEY_LIKE = re.compile(r"\bsk-[\w*.\-]{4,}|\bAIza[\w*.\-]{4,}|\bAQ\.[\w*.\-]{4,}|[\w.\-]*\*{3,}[\w.\-]*")


def scrub(text: object, key: str | None = None) -> str:
    text = str(text)
    if key:
        text = text.replace(key, MASK)
    return _KEY_LIKE.sub(MASK, text)


ANTHROPIC_URL = "https://api.anthropic.com"


def anthropic_with_key(key: str, timeout: float, max_retries: int = 2):
    """用這組金鑰的 Claude 客戶端：只送到官方網址（不看環境變數 ANTHROPIC_BASE_URL），也不跟著重新導向走。"""
    import anthropic

    return anthropic.Anthropic(api_key=key, base_url=ANTHROPIC_URL, timeout=timeout, max_retries=max_retries,
                               http_client=anthropic.DefaultHttpxClient(follow_redirects=False))


def claude_client(timeout: float, max_retries: int = 2):
    """Claude 客戶端。先用設定頁存的金鑰；沒有存（或密碼庫不能用）就跟以前一樣，由 SDK 自己找環境變數和 ant 的登入。"""
    import anthropic

    try:
        key = load("claude")
    except VaultError:
        key = None
    if key:
        return anthropic_with_key(key, timeout, max_retries)
    return anthropic.Anthropic(timeout=timeout, max_retries=max_retries)
