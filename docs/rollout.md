# 批次指令 `deckanvil rollout`

照一個任務檔跑一批對局：好幾組配對、雙方各坐一次、平行好幾個 Forge。中斷後再執行同一個任務檔會接著跑。給訓練專案（mtg-llm）大量錄對局、跑評測用，需求見 [training-interface.md](training-interface.md) 的 A2。

```powershell
uv run deckanvil rollout jobs/student-vs-forge.json
```

Forge 路徑參數跟其他指令一樣（`--forge-dir`、`--user-dir`），另有 `--xmx`、`--javac`。

要用固定的評測組比較駕駛，用 `deckanvil eval`（[eval.md](eval.md)）：它把評測組和受測駕駛組成任務檔交給這個指令跑，再算出指標。

## 任務檔

```json
{
  "schema": "deckanvil-job/1",
  "seed": 12345,
  "games": 20,
  "swap_seats": true,
  "parallel": 4,
  "stops": "minimal",
  "pairings": [
    {"decks": ["decks/example-mono-red.txt", "decks/example-azorius-control.txt"], "pilots": ["policy:student", "forge"]},
    {"decks": ["decks/example-mono-red.txt", "decks/Azorius Momo by Shuhei Nakamura.txt"], "pilots": ["policy:student", "forge"]}
  ],
  "policies": {
    "student": {"backend": "openai", "base_url": "http://127.0.0.1:8000/v1", "model": "gemma-4-12b"}
  }
}
```

| 欄位 | 必填 | 說明 |
|---|---|---|
| `schema` | 是 | 固定是 `deckanvil-job/1` |
| `games` | 是 | 每一組（一個配對的一種座位順序）幾局 |
| `pairings` | 是 | 配對清單。`decks` 是兩個牌表路徑，第一個坐座位 0；`pilots` 是兩邊的駕駛，省略時雙方都是 Forge AI |
| `seed` | | 亂數種子。省略時第一次跑隨機挑一個，記在 `rollout.json`，續跑沿用。第 g 局的亂數是 `gameSeed(seed, g)`，每一組都用同一個種子 |
| `swap_seats` | | 每組配對雙方各坐一次（預設 `true`） |
| `parallel` | | 最多同時開幾個 Forge（預設 1）。組數多時好幾組同時跑、每組一個 Forge；組數比平行數量少時，每組開好幾個 Forge。有 LLM 駕駛時也能平行：每個 Forge 各自一個 bridge 和一組駕駛 |
| `stops` | | 所有 LLM 座位的停點等級（`minimal`／`standard`／`full`），蓋過各自設定裡的 |
| `timeout` | | 每局幾秒算逾時（有 LLM 的組預設 7200，雙方 Forge AI 預設 120） |
| `record` | | 目前只有 `full`（完整回放）。只留勝負的 `summary` 是需求 D1，還沒做 |
| `out` | | 結果資料夾，預設 `results/rollout-<任務檔名>` |
| `policies` | | 駕駛設定，名稱 → 設定，給 `policy:<名稱>` 用 |

牌組和 `out` 的相對路徑從目前的資料夾（DeckAnvil 專案）算起，跟其他指令一樣。

用 Claude API 時要注意：`parallel` 是幾，花錢的速度就大約乘上幾。

### 駕駛

| 寫法 | 意思 |
|---|---|
| `forge` | Forge AI（快速，出手前不試算） |
| `forge:<難度>` | Forge AI 的難度，跟對打頁一樣：`Fast`（快速，不試算）、`Normal`、`Hard`、`Hardest`；最難是 `forge:Hardest`。後三種出手前先試算，每個決定最多試算 1.5 秒，一局會慢很多，雙方都是 Forge AI 時每局逾時預設改成 600 秒；同一個種子重跑不保證一樣 |
| `forge:<難度>:<風格>` | 再加上風格（`res/ai/*.ai` 的檔名：`Default`、`Cautious`、`Reckless`、`Experimental`），例如 `forge:Hard:Reckless`。以前只寫風格的（`forge:Reckless`）照舊，是最難的試算加那個風格 |
| `policy:<名稱>` | 任務檔 `policies` 裡的設定。欄位跟網頁「設定 → LLM 駕駛」的一樣：`backend`（`openai`、`ollama`、`claude`、`chatgpt`、`gemini`；後三個的金鑰從系統密碼庫讀，不寫在任務檔）、`model`、`effort`、`base_url`、`ollama_host`、`num_ctx`、`timeout`、`instructions`、`stops`。另外可以加 `keep_prompts`、`hide_opponent`（見下面）；`openai` 還可以加取樣參數 `temperature`、`top_p`、`max_tokens`、`seed`、`chat_template_kwargs`（見 [agent-pilot.md](agent-pilot.md) 7.3 節） |
| `profile:<id>` | 網頁「設定 → LLM 駕駛」存的設定（`data/pilot-settings.json` 裡的 id） |

`policies` 的 `backend` 也可以是 `forge`：走 LLM 駕駛的流程（bridge、訓練檔、決策紀錄），但每一題都交給 Forge AI，不花錢，用來測整條流程。也可以是 `pass`：什麼都不做（拿到優先權一律讓過、不下地、不施放、不攻擊、不阻擋、留起手牌，選牌放到牌庫底時交給 Forge AI），明顯比任何正常駕駛弱，評測時當「一定比較弱」的對照組。這兩種只能在任務檔和駕駛設定檔用，網頁設定沒有。

`{"type": "http", "url": "http://127.0.0.1:9000"}` 是外部策略伺服器：每個決策都送到你的伺服器回答，不用 DeckAnvil 的 prompt。另外可以寫 `timeout`、`stops`、`model`，其他欄位會被拒絕。請求格式和範例伺服器見 [policy-server.md](policy-server.md)。雙方可以是兩個不同的伺服器。

`"keep_prompts": true`：把送給模型的系統提示和每個決策的 prompt 原文存進訓練檔（`start.system`、`decision.prompt`），不寫進 `decisions.jsonl`。平常不用開，用 `rebuild_prompt` 就能重組；要在 `prompt.py` 改版以後還拿得到原文（例如 DPO、RL）時才開。格式見 [agent-pilot.md](agent-pilot.md) 10.1 節。

`"cheatsheet"`：賽前筆記（見 [agent-pilot.md](agent-pilot.md) 8.4 節）。不寫是目前資料夾的 `results/` 裡有這副牌的就用，`false` 不用，`true` 找不到時提醒。

`"hide_opponent": true`：讓模型看不到對手的牌組名稱、身分（Forge AI 還是另一個 LLM）和玩家名稱，細節見 [agent-pilot.md](agent-pilot.md) 10.1 節。這會改變模型看到的東西，所以打到一半不能改。想先看模型會看到什麼、不花錢，就用 `{"backend": "forge", "keep_prompts": true, "hide_opponent": true}` 跑一局，再看訓練檔裡的 `prompt`。

## 輸出

```text
results/rollout-<任務檔名>/
  rollout.json          任務檔副本、種子、執行環境、每一組的進度和勝負（deckanvil-rollout/1）
  matches/m01/          第 1 組配對，座位照任務檔
  matches/m01-swap/     同一組配對換邊
  matches/m02/ …
```

每一組的資料夾格式跟對打頁錄的回放一樣：`run.json`、`summary.json`、`games/`（回放，有 LLM 駕駛時另有訓練檔 `game-XXX.pilot.jsonl.gz`）、`decisions.jsonl`、`decks/`（牌表副本）、`recorder.log`。所以 `deckanvil.pilot.records` 的 `training_view`、`find_leaks`、`iter_decisions` 都可以直接拿每一組的資料夾來用。

網頁的結果列表會列出每一組（標籤「批次」），可以回放；分析畫面和匯出只在一般的結果有。批次的組不能在列表上勾選刪除或匯出，要刪除請整批刪掉 `results/rollout-…` 資料夾。

結束時終端機印出每一組的局數、雙方勝場和座位 0 的勝率（含 95% 信賴區間）。

## 中斷和續跑

- 按 Ctrl+C 或程式被關掉，打完的局都留著。再執行同一個任務檔，已經打完的局跳過，沒打完的局重打。沒打完的局留下的決策紀錄、回放和訓練檔會先清掉，不會重複。
- 某個 Forge 異常結束、或 LLM 連線中斷時，那個 Forge 後面的局也沒打到。整批跑完後，沒打到的局會自動再試一次。還是沒打完的話狀態是 `incomplete`，指令回傳 1，再執行一次會補打。
- 續跑時以下設定要跟上次一樣，不一樣就拒絕並說明哪裡不同：種子、配對、換邊設定、牌表內容、每個座位的駕駛和駕駛設定。這樣一批結果不會混了兩種設定。要用新的設定，請改 `out` 或刪掉舊的資料夾。
- 有 LLM 駕駛時，prompt 格式版本（`rollout.json` 的 `prompt_version`，見 [formats.md](formats.md)）也要一樣：打到一半時 DeckAnvil 改了 prompt，就不能接著跑。已經全部打完的、用外部策略伺服器的不受影響。
- `games`、`parallel`、`timeout` 可以改。`games` 加大就是每組再多打幾局。`rollout.json` 的 `parallel_used` 記下打這些局時用過的每一個平行數。

`rollout.json` 的 `status`：`running`（還在跑，或程式被直接關掉）、`done`、`incomplete`、`cancelled`（按了 Ctrl+C）。

`games_done` 和每一組的 `done`、`wins`、`draws` 以各組 `run.json` 已經記下的局為準，`run.json` 每寫一次就跟著更新。`status` 是 `running` 時只是進度參考：`run.json` 每組最多每 2 秒寫一次，所以可能比實際打完的少幾局。程式被強制關掉時，還沒記下的那幾局續跑會重打。
