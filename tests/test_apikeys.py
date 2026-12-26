"""付費平台的 API key：存在哪裡、送到哪裡、誰能動，以及 ChatGPT、Gemini 的對局和報告。

平台和密碼庫都是假的（fakeplatform.py），不連網、不碰真的金鑰。
"""

from __future__ import annotations

import json
import sys
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from deckanvil import compare, report
from deckanvil.forge import ForgeEnv
from deckanvil.pilot import apikeys, backends, capacity, openai_compat, platforms, settings
from deckanvil.pilot.bridge import AbsentPilots, DecisionEvent, PilotBridge
from deckanvil.pilot.sample import SAMPLE_HELLO, SAMPLE_REQUEST
from deckanvil.scryfall import CardDB
from deckanvil.viewer.server import LOCAL_HOSTS, create_app
from fakeplatform import KEYS, OFFICIAL_URLS, FakePlatform, use
from featuremark import feature
from test_pilot_records import play

CLOUD = ("claude", "chatgpt", "gemini")
ANSWER = json.dumps({"reason": "直接燒臉", "notes": "n", "action": "a1", "pay": [], "modes": [], "x": 0, "targets": [["p1"]]},
                    ensure_ascii=False)
MODELS = {"claude": ["claude-sonnet-5-5"],
          "chatgpt": ["gpt-6.2-sol", "gpt-7-new", "gpt-image-2", "gpt-realtime-2", "text-embedding-3-small", "whisper-1"],
          "gemini": ["models/gemini-helium", "models/gemini-9-new", "models/gemini-embedding-2", "models/gemini-4-tts", "models/veo-4"]}


@pytest.fixture(autouse=True)
def no_local_servers(monkeypatch):
    """讀模型清單時不找這台電腦上的 Ollama、LM Studio。"""
    monkeypatch.setattr(settings, "ollama_models", lambda host="": {"ok": False, "error": "x", "models": []})
    monkeypatch.setattr(openai_compat, "list_models", lambda base_url: {"ok": False, "error": "x", "models": []})


@pytest.fixture
def fake(monkeypatch):
    """fake("chatgpt") 開一個假平台，結束時關掉。"""
    opened = []

    def start(platform: str, **kw) -> FakePlatform:
        server = FakePlatform(KEYS[platform], models=MODELS[platform], **{"answer": ANSWER, **kw})
        opened.append(server)
        use(monkeypatch, platform, server)
        return server

    yield start
    for server in opened:
        server.close()


def make_client(root, *, allowed=LOCAL_HOSTS, host="127.0.0.1", ip="127.0.0.1") -> TestClient:
    for d in ("decks", "results", "data/cache"):
        (root / d).mkdir(parents=True, exist_ok=True)
    app = create_app(root, ForgeEnv(root / "forge", root / "forge-user", java="no-such-java"),
                     CardDB(root / "data" / "cache" / "cards.json"), allowed_hosts=allowed)
    return TestClient(app, base_url=f"http://{host}", client=(ip, 5000), raise_server_exceptions=False)


@pytest.fixture
def client(tmp_path) -> TestClient:
    return make_client(tmp_path)


def profile(platform: str, **kw) -> dict:
    model = {"claude": "claude-sonnet-5-5", "chatgpt": "gpt-6.2-sol", "gemini": "gemini-helium"}[platform]
    return settings.normalize({"name": platform, "backend": platform, "model": model, **kw})


def ask(platform: str, **kw):
    backend = settings.make_backend(profile(platform, **kw))
    backend.start_game(dict(SAMPLE_HELLO))
    return backend, backend.ask(json.loads(json.dumps(SAMPLE_REQUEST)))


def stored(vault) -> dict[str, str]:
    return {service: key for (service, _), key in vault.items.items()}


# ================================================================ 存、測、刪


@feature("settings.pilot.key", "security.keys")
@pytest.mark.parametrize("platform", CLOUD)
def test_key_only_goes_to_the_vault(client, fake, vault, tmp_path, platform):
    server, key = fake(platform), KEYS[platform]
    r = client.put(f"/api/pilot/keys/{platform}", json={"key": f"  {key}\n"})
    assert r.json() == {"ok": True}
    assert stored(vault) == {f"DeckAnvil/{platform}": key}
    assert [(m, p.split("?")[0], a) for m, p, a, _ in server.requests] == [("GET", "/v1/models", f"Bearer {key}")]

    catalog = client.get("/api/pilot/models")
    assert catalog.json()["keys"]["saved"] == {p: p == platform for p in CLOUD}
    assert catalog.json()[platform]["credentials"]["ok"]
    assert client.post(f"/api/pilot/keys/{platform}/test", json={}).json() == {"ok": True}
    assert client.put("/api/pilot/profiles", json={"profiles": [profile(platform)]}).status_code == 200
    # 存過以後，任何回應和專案資料夾裡的任何檔案都沒有金鑰
    for text in (r.text, catalog.text, client.get("/api/pilot/profiles").text):
        assert key not in text and key[-8:] not in text
    assert not [f for f in tmp_path.rglob("*") if f.is_file() and key.encode() in f.read_bytes()]

    assert client.delete(f"/api/pilot/keys/{platform}").json() == {"ok": True}
    assert stored(vault) == {}
    assert client.delete(f"/api/pilot/keys/{platform}").json() == {"ok": True}  # 本來就沒有也不是錯誤
    assert "還沒有" in client.post(f"/api/pilot/keys/{platform}/test", json={}).json()["error"]


@feature("settings.pilot.key", "security.keys")
@pytest.mark.parametrize("platform", CLOUD)
def test_rejected_key_is_not_saved_and_not_shown(client, fake, vault, platform):
    fake(platform)
    client.put(f"/api/pilot/keys/{platform}", json={"key": KEYS[platform]})
    wrong = KEYS[platform][:-6] + "ZZWXYZ"
    r = client.put(f"/api/pilot/keys/{platform}", json={"key": wrong}).json()
    assert not r["ok"] and "不接受這組 API key" in r["error"]
    assert wrong not in r["error"] and "WXYZ" not in r["error"] and wrong[:8] not in r["error"]
    assert stored(vault) == {f"DeckAnvil/{platform}": KEYS[platform]}  # 原本的還在


@feature("settings.pilot.key")
def test_replacing_leaves_no_old_key(client, fake, vault):
    server = fake("chatgpt")
    apikeys.save("chatgpt", "sk-old-0123456789")
    client.put("/api/pilot/keys/chatgpt", json={"key": server.key})
    assert list(vault.items.values()) == [server.key]


@feature("settings.pilot.key", "security.keys")
def test_key_for_another_platform_is_never_sent(client, fake, vault):
    servers = {p: fake(p) for p in CLOUD}
    for platform in CLOUD:
        for other in set(CLOUD) - {platform}:
            r = client.put(f"/api/pilot/keys/{platform}", json={"key": KEYS[other]}).json()
            assert not r["ok"] and "沒有送出去" in r["error"] and KEYS[other] not in r["error"]
    assert not any(s.requests for s in servers.values()) and not vault.items


@feature("settings.pilot.key", "security.keys")
def test_unusable_vault_is_explained_and_nothing_is_written(client, fake, vault, tmp_path, monkeypatch):
    fake("chatgpt")
    before = {f for f in tmp_path.rglob("*") if f.is_file()}
    vault.broken = {"set"}
    r = client.put("/api/pilot/keys/chatgpt", json={"key": KEYS["chatgpt"]}).json()
    assert not r["ok"] and "儲存失敗" in r["error"] and "內部訊息" not in r["error"]

    def missing():
        raise apikeys.VaultError("密碼庫不能用")

    monkeypatch.setattr(apikeys, "_vault", missing)
    assert client.put("/api/pilot/keys/chatgpt", json={"key": KEYS["chatgpt"]}).json()["error"] == "密碼庫不能用"
    keys = client.get("/api/pilot/models").json()["keys"]
    assert keys["problem"] == "密碼庫不能用" and not any(keys["saved"].values())
    assert {f for f in tmp_path.rglob("*") if f.is_file()} == before


@feature("settings.pilot.key")
def test_failed_replace_puts_the_old_key_back(vault, monkeypatch):
    apikeys.save("gemini", KEYS["gemini"])
    real, calls = vault.set_password, []

    def flaky(service, username, password):
        calls.append(password)
        if len(calls) == 1:
            raise OSError("滿了")
        real(service, username, password)

    monkeypatch.setattr(vault, "set_password", flaky)
    with pytest.raises(apikeys.VaultError):
        apikeys.save("gemini", "AIzaAnother0123456789")
    assert stored(vault) == {"DeckAnvil/gemini": KEYS["gemini"]}


@feature("security.keys")
def test_missing_vault_backend_says_so(monkeypatch):
    """真的 _vault（不是測試用的）：作業系統的密碼庫不能用時丟 VaultError，不改用別的後端。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("deckanvil.pilot._apikeys_copy", apikeys.__file__)
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    module = {"win32": "keyring.backends.Windows", "darwin": "keyring.backends.macOS"}.get(sys.platform, "keyring.backends.SecretService")
    monkeypatch.setitem(sys.modules, module, None)  # 像少了套件一樣
    with pytest.raises(fresh.VaultError, match="不會改存成一般檔案"):
        fresh._vault()


# ================================================================ 誰能動、送到哪裡


@feature("security.keys")
def test_only_this_computer_can_touch_keys(fake, vault, tmp_path):
    server = fake("chatgpt")

    def codes(c: TestClient, headers=None) -> set[int]:
        return {c.put("/api/pilot/keys/chatgpt", json={"key": server.key}, headers=headers).status_code,
                c.post("/api/pilot/keys/chatgpt/test", json={}, headers=headers).status_code,
                c.delete("/api/pilot/keys/chatgpt", headers=headers).status_code}

    # 用 --host 0.0.0.0 開放時沒有 Host 檢查：別台電腦連進來、用別的網域指到本機、經過本機的轉送程式，都不行
    assert codes(make_client(tmp_path, allowed=None, host="192.168.1.5", ip="192.168.1.9")) == {403}
    assert codes(make_client(tmp_path, allowed=None, host="evil.example")) == {403}
    assert codes(make_client(tmp_path, allowed=None, ip="192.168.1.9")) == {403}
    local = make_client(tmp_path)
    assert codes(local, {"Origin": "https://evil.example"}) == {403}
    assert codes(local, {"Sec-Fetch-Site": "cross-site"}) == {403}
    assert not server.requests and not vault.items
    assert codes(make_client(tmp_path, ip="::1", host="[::1]")) == {200}


@feature("security.keys")
def test_malformed_requests_do_not_echo_the_key(client, vault):
    key = KEYS["chatgpt"]
    url = "/api/pilot/keys/chatgpt"
    form = client.put(url, content=json.dumps({"key": key}), headers={"Content-Type": "text/plain"})
    assert form.status_code == 415  # 別的網站的表單只送得出這種
    as_json = {"Content-Type": "application/json"}
    for body in (json.dumps(key), json.dumps([key]), json.dumps({"key": [key]}), json.dumps({"key": {"a": key}}), f'{{"key": "{key}'):
        r = client.put(url, content=body, headers=as_json)
        assert key not in r.text and not r.json().get("ok"), body
    assert "中間沒有空格" in client.put(url, json={"key": f"{key} {key}"}).json()["error"]
    assert client.put("/api/pilot/keys/openai", json={"key": key}).status_code == 404  # 自填位址的伺服器不收金鑰
    assert not vault.items


@feature("security.keys")
def test_official_addresses_are_fixed_in_the_program(fake, monkeypatch):
    assert OFFICIAL_URLS == {"claude": "https://api.anthropic.com", "chatgpt": "https://api.openai.com/v1",
                             "gemini": "https://generativelanguage.googleapis.com/v1beta/openai"}
    # 設定檔裡的位址、環境變數都改不了送去哪裡
    elsewhere = FakePlatform("x")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", elsewhere.url)
    monkeypatch.setenv("OPENAI_BASE_URL", elsewhere.url)
    for platform in CLOUD:
        server = fake(platform)
        apikeys.save(platform, KEYS[platform])
        platforms.check_key(platform, KEYS[platform])
        if platform != "claude":
            assert ask(platform, base_url=elsewhere.url + "/v1")[1].error is None
        assert server.requests
    assert not elsewhere.requests
    elsewhere.close()


@feature("security.keys")
@pytest.mark.parametrize("platform", CLOUD)
def test_redirects_are_not_followed(fake, platform):
    server, elsewhere = fake(platform), FakePlatform("x")
    server.errors = [(307, {"Location": elsewhere.url + "/v1/models"}, {})] * 5
    with pytest.raises(platforms.PlatformError):
        platforms.check_key(platform, KEYS[platform])
    assert not elsewhere.requests
    elsewhere.close()


@feature("security.keys")
def test_local_servers_still_get_no_key(fake, vault):
    """OpenAI 相容伺服器（自填位址）永遠不送金鑰，就算存了 ChatGPT 的。"""
    apikeys.save("chatgpt", KEYS["chatgpt"])
    server = FakePlatform("x", models=["m"])
    with pytest.raises(openai_compat.CompatError):  # 假平台沒收到金鑰就回 401
        openai_compat.chat(server.url + "/v1", {"model": "m", "messages": []}, 5)
    assert server.requests and all(auth is None for _, _, auth, _ in server.requests)
    server.close()


@feature("security.keys")
def test_scrub_hides_keys_and_pieces():
    for key in KEYS.values():
        assert key not in apikeys.scrub(f"bad key {key}!") and "bad key" in apikeys.scrub(f"bad key {key}!")
    assert "wxyz" not in apikeys.scrub("Incorrect API key provided: abcd****wxyz.")
    assert "odd-one" not in apikeys.scrub("key odd-one", "odd-one")
    plain = "gpt-6.2-sol 的 risk-averse 設定，a*b"
    assert apikeys.scrub(plain) == plain


# ================================================================ Claude 用哪個憑證


@feature("settings.pilot.key")
def test_saved_claude_key_comes_first(vault, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-env-000")
    assert apikeys.claude_client(5).api_key == "sk-ant-from-env-000"  # 沒存就跟以前一樣
    apikeys.save("claude", KEYS["claude"])
    client = apikeys.claude_client(5)
    assert client.api_key == KEYS["claude"] and client.auth_headers == {"Authorization": f"Bearer {KEYS['claude']}"}
    assert "這裡存的 API key" in settings.model_catalog()["claude"]["credentials"]["source"]
    assert backends.ClaudeBackend().client.api_key == KEYS["claude"]
    vault.broken = {"get"}  # 密碼庫壞了：原本用環境變數的人照舊能用
    assert apikeys.claude_client(5).api_key == "sk-ant-from-env-000"


@feature("settings.pilot.key")
def test_signed_out_ant_is_not_a_credential(monkeypatch):
    """沒登入時 `ant auth status` 也有好幾行 (active)（網址、組織），以前會誤判成已經登入。"""
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings, "which", lambda name: "ant")
    out = {}

    def run(cmd, **kw):
        return SimpleNamespace(stdout=out["json"] if "--format" in cmd else out["text"])

    monkeypatch.setattr(settings.subprocess, "run", run)
    tail = "\n\nBase URL\n  (active) * default   https://api.anthropic.com\n"
    signed_out = 'Credentials:     C:\\x\n\nCredentials\n  (profile "default" not configured)' + tail
    signed_in = "Credentials:     C:\\x\n\nCredentials\n  (active) * Profile   default" + tail
    for js, text, ok in (('{"credential": null}', signed_out, False), ('{"credential": "profile"}', signed_in, True),
                         ("", signed_out, False), ("unknown flag", signed_in, True)):  # 後兩個是沒有 --format 的舊版
        out.update(json=js, text=text)
        assert settings.claude_credentials()["ok"] is ok, (js, text)


# ================================================================ ChatGPT、Gemini 打牌和寫報告


@feature("pilot.platforms")
@pytest.mark.parametrize("platform, role, effort", [("chatgpt", "developer", "xhigh"), ("gemini", "system", "high")])
def test_decision(fake, platform, role, effort):
    server = fake(platform, usage={"prompt_tokens": 5000, "completion_tokens": 400, "total_tokens": 6000,
                                   "prompt_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 2000}})
    apikeys.save(platform, KEYS[platform])
    backend, d = ask(platform, effort="max")
    assert d.error is None and d.answer["action"] == "a1" and d.reason == "直接燒臉"
    [body] = server.bodies()
    assert body["messages"][0]["role"] == role and body["reasoning_effort"] == effort
    assert body["response_format"]["json_schema"]["strict"] is True
    assert (body.get("store"), "max_completion_tokens" in body) == ((False, True) if platform == "chatgpt" else (None, False))
    # 思考的 token 沒算進 completion_tokens 時用總數推回來：6000 − 5000
    assert d.usage == {"input_tokens": 2000, "output_tokens": 1000, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 2000}
    price_in, price_out, price_read = backends.PRICES[body["model"]]
    assert d.cost == pytest.approx((2000 * price_in + 2000 * price_in * 1.25 + 1000 * price_read + 1000 * price_out) / 1e6)
    # 寫進紀錄的設定沒有金鑰
    record = json.dumps([backend.config(), d.__dict__], ensure_ascii=False)
    assert backend.config()["backend"] == platform and KEYS[platform] not in record


@feature("pilot.platforms")
def test_no_key_says_where_to_paste_it():
    for platform in ("chatgpt", "gemini"):
        r = settings.test_profile(profile(platform))
        assert not r["ok"] and "設定 → LLM 駕駛" in r["error"]


@feature("pilot.platforms")
def test_temporary_errors_are_retried_but_quota_is_not(fake, monkeypatch):
    waits = []
    monkeypatch.setattr(platforms, "_sleep", lambda seconds, stop: waits.append(seconds))
    server = fake("chatgpt")
    apikeys.save("chatgpt", KEYS["chatgpt"])
    busy = {"error": {"message": "slow down", "code": "rate_limit_exceeded"}}
    server.errors = [(429, {"Retry-After": "3"}, busy), (503, {"retry-after-ms": "1500"}, busy)]
    assert ask("chatgpt")[1].error is None
    assert 3 < waits[0] < 5 and 1.5 < waits[1] < 3.5  # 平台說的時間，再多一點點

    for status, headers, code, says in ((429, {}, "project_spend_limit_exceeded", "用量上限"), (402, {}, "x", "額度用完"),
                                        (429, {"Retry-After": "3600"}, "rate_limit_exceeded", "太頻繁"),
                                        (429, {"x-should-retry": "false"}, "rate_limit_exceeded", "太頻繁")):
        server.requests.clear()
        server.errors = [(status, headers, {"error": {"message": f"key {KEYS['chatgpt']}", "code": code}})]
        d = ask("chatgpt")[1]
        assert says in d.error and KEYS["chatgpt"] not in d.error and d.answer["delegate"], code
        assert len(server.requests) == 1  # 沒有再試


def gemini_429(*quota: str, retry: str | None = None, message: str = "You exceeded your current quota.") -> tuple:
    """Gemini 相容端點的 429：外面包陣列、標頭沒有 Retry-After（照 github.com/yetone/magpie/issues/9632 貼的實例）。"""
    details = [{"@type": "type.googleapis.com/google.rpc.Help", "links": [{"description": "x", "url": "https://ai.google.dev"}]},
               {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
                   {"quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests", "quotaId": q}
                   for q in quota]}]
    if retry:
        details.append({"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry})
    return 429, {}, [{"error": {"code": 429, "message": message, "status": "RESOURCE_EXHAUSTED", "details": details}}]


PER_MINUTE = "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
PER_DAY = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"


@feature("pilot.platforms")
@pytest.mark.parametrize("error, low", [
    (gemini_429(PER_MINUTE, retry="31s"), 31), (gemini_429(retry="58.018s"), 58.018), (gemini_429(retry="900ms"), 0.9),
    (gemini_429(message="Quota exceeded.\nPlease retry in 31.01891896s."), 31.01891896),
    (gemini_429(message="Please retry in 1m2.5s."), 62.5),
    (gemini_429(PER_MINUTE), 60),  # 沒說要等多久，但看得出是每分鐘的限制
    (gemini_429(PER_MINUTE, retry="0s"), 60),
    ((429, {"Retry-After": "2"}, gemini_429(retry="40s")[2]), 40)])  # 兩邊都有時照久的
def test_gemini_minute_limit_waits_as_long_as_it_says(fake, monkeypatch, error, low):
    waits = []
    monkeypatch.setattr(platforms, "_sleep", lambda seconds, stop: waits.append(seconds))
    server = fake("gemini")
    apikeys.save("gemini", KEYS["gemini"])
    server.errors = [error]
    backend, d = ask("gemini")
    assert d.error is None and backend.paused is None and len(server.requests) == 2
    assert len(waits) == 1 and low < waits[0] < low + 2


@feature("pilot.platforms")
@pytest.mark.parametrize("error, says", [
    (gemini_429(PER_DAY, retry="34s"), "今天的免費次數用完了"),  # 就算說 34 秒，等了也沒用
    (gemini_429(PER_MINUTE, PER_DAY, retry="45706s", message="Quota exceeded for metric: x, limit: 20\nPlease retry in 12h41m46.3s."),
     "今天的免費次數用完了"),
    (gemini_429(PER_DAY.removesuffix("-FreeTier")), "今天的用量用完了"),
    (gemini_429(PER_MINUTE, PER_DAY, message="Quota exceeded for metric: x, limit: 0\nPlease retry in 59s."), "這個模型的額度是 0"),
    (gemini_429(retry="15070s"), "要等約 5 小時"), (gemini_429(message="Please retry in 12h41m46.3s."), "要等約 13 小時"),
    ((402, {}, {"error": {"message": "depleted"}}), "額度用完")])
def test_used_up_quota_is_asked_once_per_game(fake, monkeypatch, error, says):
    monkeypatch.setattr(platforms, "_sleep", lambda *a: pytest.fail("不該等"))
    server = fake("gemini")
    apikeys.save("gemini", KEYS["gemini"])
    server.errors = [error]
    backend, first = ask("gemini")
    assert says in first.error and first.answer["delegate"] and backend.paused
    for _ in range(3):  # 這一局後面的題目不再送請求，但每一題都寫出原因
        again = backend.ask(json.loads(json.dumps(SAMPLE_REQUEST)))
        assert again.answer["delegate"] and says in again.error
    assert len(server.requests) == 1
    backend.start_game(dict(SAMPLE_HELLO))  # 下一局再試一次：額度可能回來了
    assert backend.ask(json.loads(json.dumps(SAMPLE_REQUEST))).error is None and len(server.requests) == 2


@feature("pilot.platforms")
def test_waiting_stays_within_the_pilot_timeout(fake, monkeypatch):
    waits = []
    monkeypatch.setattr(platforms, "_sleep", lambda seconds, stop: waits.append(seconds))
    server = fake("gemini")
    apikeys.save("gemini", KEYS["gemini"])
    server.errors = [gemini_429(PER_MINUTE, retry="55s")]
    backend, d = ask("gemini", timeout=60)  # 等完只剩 5 秒，模型來不及回答
    assert "要等 55 秒，超過這個駕駛的逾時（60 秒）" in d.error and not waits and len(server.requests) == 1
    assert backend.paused is None  # 只有這一題，下一題照樣問
    assert backend.ask(json.loads(json.dumps(SAMPLE_REQUEST))).error is None


@feature("pilot.platforms")
def test_stop_ends_the_wait(fake, monkeypatch):
    waiting = threading.Event()

    def real_sleep(seconds, stop):
        waiting.set()
        return stop.wait(seconds)

    monkeypatch.setattr(platforms, "_sleep", real_sleep)
    server = fake("gemini")
    apikeys.save("gemini", KEYS["gemini"])
    server.errors = [gemini_429(PER_MINUTE, retry="50s")]
    backend = settings.make_backend(profile("gemini"))
    backend.start_game(dict(SAMPLE_HELLO))
    answers = []
    t = threading.Thread(target=lambda: answers.append(backend.ask(json.loads(json.dumps(SAMPLE_REQUEST)))), daemon=True)
    t.start()
    assert waiting.wait(5)
    backend.close()  # 按停止時 bridge 會呼叫
    t.join(5)
    assert not t.is_alive() and answers[0].answer["delegate"] and len(server.requests) == 1  # 沒有再送


@feature("pilot.absent")
def test_absent_pilot_is_reported(tmp_path):
    """額度用完馬上說；其他原因連續三題問不到才說，問到了就收回。"""
    class Flaky(backends.Backend):
        name, model = "flaky", "m"
        script = []

        def decide(self, req):
            what = self.script.pop(0)
            self.paused = "額度用完" if what == "spent" else None
            if what == "ok":
                return backends.Decision({"action": "a1", "targets": [["p1"]]})
            return backends.Decision({"delegate": True, "reason": what}, error=what)

    seen = []
    be = Flaky()
    be.script = ["壞", "壞", "ok", "壞", "壞", "壞", "ok", "spent"]
    bridge = PilotBridge({0: be}, tmp_path, accept_timeout=5, on_decision=lambda ev: seen.append(ev.absent))
    play(bridge, [[SAMPLE_REQUEST] * 7, [SAMPLE_REQUEST]])
    assert seen == [None] * 5 + ["壞", None, "額度用完"]


@feature("pilot.absent")
def test_absent_summary():
    def ev(game, absent=None, error=None):
        return DecisionEvent(game, 0, "priority", 1, None, "x", "", 0, 0, error or absent, absent=absent)

    a = AbsentPilots()
    assert not a.add("我方", "0", ev(0)) and a.now() == a.summary() == []
    assert a.add("我方", "1", ev(1, "額度用完")) and not a.add("我方", "1", ev(1, "額度用完"))
    assert a.now() == ["我方 LLM 現在沒有在打，決定都由 Forge AI 代打。原因：額度用完"]
    a.add("我方", "2", ev(2, error="一題逾時"))  # 還不知道好了沒
    assert a.now()
    a.add("我方", "2", ev(2))
    assert a.now() == [] and a.add("我方", "3", ev(3, "額度用完"))
    assert "有 2 局中途不能用" in a.summary()[0] and "額度用完" in a.summary()[0]


@feature("pilot.platforms")
def test_effort_steps_down_only_when_the_model_refuses_it(fake):
    server = fake("chatgpt")
    apikeys.save("chatgpt", KEYS["chatgpt"])
    no = (400, {}, {"error": {"message": "Unsupported value", "param": "reasoning_effort", "code": "unsupported_value"}})
    server.errors = [no, no]
    backend, d = ask("chatgpt", effort="xhigh")
    assert d.error is None and [b.get("reasoning_effort") for b in server.bodies()] == ["xhigh", "high", None]
    assert backend.config()["reasoning_effort"] is None

    server.requests.clear()
    server.errors = [(400, {}, [{"error": {"message": "schema too complex", "status": "INVALID_ARGUMENT"}}])]  # Gemini 會包陣列
    d = ask("chatgpt")[1]
    assert "schema too complex" in d.error and len(server.requests) == 1


@feature("pilot.platforms")
def test_refusal_and_cut_off_answers(fake):
    server = fake("chatgpt", message={"content": None, "refusal": "no"})
    apikeys.save("chatgpt", KEYS["chatgpt"])
    d = ask("chatgpt")[1]
    assert "拒絕回答" in d.error and d.malformed is None and len(server.bodies()) == 1  # 拒答不重問
    server.message, server.answer, server.finish = {}, '{"rea', "length"
    d = ask("chatgpt")[1]
    assert "輸出長度上限" in d.error and d.cost > 0


@feature("settings.pilot.key")
@pytest.mark.parametrize("platform, first, extra", [("chatgpt", "gpt-6.2-sol", "gpt-7-new"), ("gemini", "gemini-helium", "gemini-9-new")])
def test_models_after_connecting(client, fake, platform, first, extra):
    fake(platform)
    assert client.get("/api/pilot/models").json()[platform]["models"] == platforms.PLATFORMS[platform]["models"]
    client.put(f"/api/pilot/keys/{platform}", json={"key": KEYS[platform]})
    models = client.get("/api/pilot/models").json()[platform]["models"]
    assert [m["id"] for m in models] == [first, extra]  # 推薦的在前面；圖片、語音、embedding 不列


@feature("pilot.platforms")
@pytest.mark.parametrize("platform", ["chatgpt", "gemini"])
def test_report_streams(fake, platform):
    server = fake(platform, answer="一份報告的內容")
    apikeys.save(platform, KEYS[platform])
    seen = []
    out = report._run_platform(profile(platform), "系統", "資料", lambda text, status: seen.append(text))
    assert out["text"] == "一份報告的內容" and seen[-1] == out["text"] and out["cost"] > 0 and not out["truncated"]
    assert server.bodies()[0]["stream"] is True
    server.errors = [(401, {}, {"error": {"message": f"bad {KEYS[platform]}"}})]
    with pytest.raises(report.ReportError) as e:
        report._run_platform(profile(platform), "系統", "資料", lambda text, status: None)
    assert KEYS[platform] not in str(e.value)


@feature("pilot.platforms")
def test_every_list_of_backends_knows_the_platforms():
    for platform in CLOUD:
        p = profile(platform)
        assert settings.server_key(p) == platform and settings.server_label(platform, platform).endswith(" API")
        assert capacity.read_server(p).kind == platform
        assert capacity.recommend(p, capacity.ServerInfo(platform), memory=(8, "x"))["recommended"] == capacity.CLOUD_SUGGEST
        assert platform in compare._BACKEND_FIELDS and report.budget_for(p) == 300_000
        for m in settings.CLAUDE_MODELS if platform == "claude" else platforms.PLATFORMS[platform]["models"]:
            assert m["id"] in backends.PRICES, m
    assert backends.price("gpt-6.2-sol-2026-10-01", {"input_tokens": 1_000_000}) == 2.0
