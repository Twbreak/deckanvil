# 輸出檔的格式與版本

DeckAnvil 寫進 `results/` 的 JSON 都有 `schema` 欄位，值是「格式名稱/版本」。批次指令、分支重跑的任務檔和評測組是輸入，不是輸出，但一樣有 `schema` 和版本。格式名稱集中在 `src/deckanvil/schemas.py`。

## 版本規則

- 新增欄位不必升版，讀的人要忽略不認得的欄位。
- 改變既有欄位的意義或刪除欄位時，版本號加一（例如 `deckanvil-run/2`），同一個提交裡改 `schemas.py`，並在下面的變更紀錄加一列。
- `tests/test_schemas.py` 檢查 `schemas.py` 的每個版本在這裡都有紀錄，輸出檔也真的帶著 `schema`。
- 加上 `schema` 欄位以前寫的檔案（2026-12-11 以前）沒有這個欄位，內容跟各格式的第 1 版相同。

### prompt 格式版本（`deckanvil-prompt`）

`deckanvil-prompt` 不是檔案格式，是 `src/deckanvil/pilot/prompt.py` 送給模型的東西：系統提示、牌組段落、每種決策的 prompt、答案的 JSON schema。規則比較嚴：**改一個字就要升版**，因為舊紀錄是用 `prompt.py` 重組的。

- 版本記在 `prompt_version`：訓練檔的 `start.pilot`、`run.json` 的 `pilot_config`、`rollout.json`、`eval.json` 的 `pilot.config`。沒有這個欄位的是 2026-12-12 以前的紀錄，等於第 1 版；外部策略伺服器（`backend` 是 `http`）的紀錄也沒有，因為沒用到 `prompt.py`。
- `pilot.records` 的 `rebuild_prompt`、`rebuild_system` 發現紀錄的版本跟現在不同時，發出 `PromptVersionWarning`。
- 升版的步驟：`schemas.PROMPT` 加一，下面的變更紀錄加一列，再執行 `uv run python tests/test_prompt_version.py`，寫出新版的標準輸出 `tests/golden/prompt-N.txt`。舊版的標準輸出不要改。
- 忘了升版時 `tests/test_prompt_version.py` 會失敗：它拿固定的範例組出 prompt，跟標準輸出逐字比對，也檢查範例有用到 `prompt.py` 的每一段文字。

## 格式一覽

| 格式 | 檔案 | 誰寫的 | 說明 |
|---|---|---|---|
| `deckanvil-replay` | `games/game-XXX.json.gz` | Java 錄製器（`src/deckanvil/java/forge-events`） | 一局的完整回放，每一步一份全知盤面（含雙方手牌）。見 [replay-schema.md](replay-schema.md) |
| `deckanvil-pilot` | `games/game-XXX.pilot.jsonl.gz` | `pilot/bridge.py`、`pilot/records.py` | LLM 駕駛的訓練檔，一行一個 JSON（第一行 `header` 帶 `schema`）。見 [agent-pilot.md](agent-pilot.md) 10.1 節 |
| `deckanvil-decisions` | `decisions.jsonl` | `pilot/bridge.py` | LLM 駕駛每個決策的摘要，每一行都帶 `schema`。見 [agent-pilot.md](agent-pilot.md) 第 10 節 |
| `deckanvil-run` | `run.json` | `viewer/recorder.py`、店家賽每一場（`viewer/tourneyrun.py`） | 一批回放：雙方牌組、駕駛、亂數種子、每局勝負、LLM 決策統計、執行環境（`environment`）、LLM 駕駛設定（`pilot_config`） |
| `deckanvil-summary` | `summary.json` | `forge.write_summary`（`forge-sim`、錄製器、店家賽每一場） | 勝率表：每組對戰的勝負和勝率 95% 信賴區間；`summary.csv` 是同一份表。`forge-sim` 沒有 `run.json`，執行環境記在這裡（`environment`） |
| `deckanvil-rollout` | `rollout.json` | `rollout.py` | 批次指令：任務檔副本、種子、執行環境、每一組的牌表（路徑和內容雜湊）、駕駛設定、進度和勝負。見 [rollout.md](rollout.md) |
| `deckanvil-job` | 任務檔（使用者寫的） | — | 批次指令的輸入：配對、局數、平行數量、駕駛。見 [rollout.md](rollout.md) |
| `deckanvil-eval` | `eval.json` | `evaluate.py` | 評測指令：一個駕駛跑完一份評測組的勝率、合法率、重問率、退回 Forge AI 的比例、秒數、費用，以及每一局的結果。見 [eval.md](eval.md) |
| `deckanvil-bench` | 評測組（使用者寫的） | — | 評測指令的輸入：受測牌組、對手牌組、局數、種子。見 [eval.md](eval.md) |
| `deckanvil-compare` | `deckanvil compare --json` 指定的檔案 | `compare.py` | 兩次評測逐局配對比較：得分差和信賴區間、配對檢定、每組配對和每個座位的統計。見 [eval.md](eval.md) |
| `deckanvil-branch` | `branch.json` | `branch.py` | 分支重跑：種子、執行環境、每一局能不能重打、每一題能不能用和原因、耗時。見 [branch.md](branch.md) |
| `deckanvil-playout` | `playouts.jsonl` | `branch.py` | 分支重跑的每一次：題目、候選、第幾次發牌、誰贏、怎麼結束、失敗原因。見 [branch.md](branch.md) |
| `deckanvil-branch-job` | 任務檔（使用者寫的） | — | 分支重跑的輸入：哪些決策、哪些候選打法、每個打幾次。見 [branch.md](branch.md) |
| `deckanvil-cheatsheet` | `cheatsheet.json` | `cheatsheet.py` | 開局前的小抄：通過試打的組合技（起始條件、Forge 接受的動作、Forge 看到的結果）、沒過的和原因、小抄文字、問模型的原文。見 [cheatsheet.md](cheatsheet.md) |
| `deckanvil-combo` | `combo.json` | `combo.py` | 組合技試打：每個組合技通過或沒通過、原因、宣稱的結果 Forge 看到多少、每一題之後的盤面。見 [combo-check.md](combo-check.md) |
| `deckanvil-combo-job` | 任務檔（使用者寫的） | — | 組合技試打的輸入：起始盤面、宣稱的結果、照著打的步驟。見 [combo-check.md](combo-check.md) |
| `deckanvil-decide` | 不是檔案，是 HTTP 請求（`/start_game`、`/decide`、`/end_game`）的 `schema` | `pilot/http_policy.py` | 送給外部策略伺服器的請求和它的回應。見 [policy-server.md](policy-server.md) |
| `deckanvil-prompt` | 不是檔案，記在 `prompt_version` 欄位 | `pilot/prompt.py` | 送給模型的文字和答案格式是哪一版，見上面的「prompt 格式版本」 |
| `deckanvil-tournament` | `tournament.json` | `viewer/tourneyrun.py` | 店家賽：設定、參賽者、每一屆的配對和名次、很多屆的彙整、執行環境（`environment`） |

不算輸出格式、沒有 `schema` 的：`analysis/` 底下的分析快取（`analysis.json`、`games.jsonl`、`games.json`、`games.log`，隨時可以從回放或 log 重新產生）、`recorder.log`、`summary.csv`，以及 `data/` 裡的設定和快取。

`environment` 的內容（`deckanvil/environment.py`）：

```jsonc
{"deckanvil": {"version": "0.1.0", "commit": "e30613d…", "dirty": false},   // 不是從 git 資料夾執行時 commit、dirty 是 null
 "forge": {"version": "2.0.16", "channel": "release", "jar": "forge-gui-desktop-2.0.16-jar-with-dependencies.jar",
           "fingerprint": "67539dbbd7"},                                     // 每日快照同名，靠指紋分新舊
 "python": "3.14.0", "os": "Windows-11"}
```

## 變更紀錄

| 版本 | 日期 | 變更 |
|---|---|---|
| `deckanvil-replay/1` | 2026-12 | 第一版（專案改名前寫的是 `mtgsim-replay/1`，內容相同） |
| `deckanvil-pilot/1` | 2026-12-11 | 第一版。2026-12-12：`start.pilot` 多 `prompt_version`，隱藏對手資訊時多 `hide_opponent`；打開「存送出的 prompt」時，`start` 多 `system`、決策多 `prompt`；`openai` 後端的 `start.pilot` 多有填的取樣參數、`server_model`；`memory` 多 `known_cards`（每種駕駛都有）；2026-12-13：決策的 `obs.actions`、`answer` 多模式、X、分配點數的欄位，跟 `deckanvil-decide` 一樣；外部策略伺服器（`backend` 是 `http`）的 `start.pilot` 有 `url`、`timeout`、`server_model`、`start_error`，沒有 `prompt_version`，決策多 `reasked`（新增欄位，不升版） |
| `deckanvil-decisions/1` | 2026-12-11 | 開始帶 `schema`；欄位跟之前的 `decisions.jsonl` 相同。2026-12-12：外部策略伺服器第一次失敗、再問一次時多 `reasked`（新增欄位，不升版） |
| `deckanvil-run/1` | 2026-12-11 | 開始帶 `schema`；欄位跟之前的 `run.json` 相同。同一天新增 `environment`、`pilot_config`（新增欄位，不升版）。2026-12-12：店家賽每一場的 `run.json` 也會有 LLM 駕駛（`pilots`、`pilot_config`、`decisions`、`pilot_stats`），`tournament` 多 `llm`（雙方的駕駛，Forge 人格是 null）；`pilot_config` 多 `prompt_version`、有填的取樣參數、`server_model`、有開的 `hide_opponent`（新增欄位，不升版）。2026-12-22：新增 `forge_levels`（出手前會先試算的 Forge AI，座位 → 人格，例如 `{"1": "Hardest"}`：對打頁選了程度，或店家賽打開「先試算」；都沒有是 null），那一方的 `pilots` 寫成「Forge AI・最難」（新增欄位，不升版） |
| `deckanvil-summary/1` | 2026-12-11 | 開始帶 `schema`；欄位跟之前的 `summary.json` 相同。同一天新增 `environment`（只有 `forge-sim` 寫） |
| `deckanvil-tournament/1` | 2026-12-11 | 開始帶 `schema`；欄位跟之前的 `tournament.json` 相同（`version: 1` 保留）。同一天新增 `environment`；同一天改成分區排程：進行中的屆，`swiss`、`playoff` 的同一輪可能只排了一部分（欄位不變，不升版）。2026-12-12：LLM 駕駛參賽，`entrants` 和 `config.lineup` 多 `pilot`（id、名稱、後端、模型；Forge 人格的參賽者沒有這個欄位）（新增欄位，不升版）。2026-12-23：`config` 多 `search`（有沒有打開「先試算」；沒有這個欄位就是沒有）（新增欄位，不升版） |
| `deckanvil-rollout/1` | 2026-12-11 | 第一版。2026-12-12：多 `prompt_version`、`parallel_used`（新增欄位，不升版） |
| `deckanvil-job/1` | 2026-12-11 | 第一版。2026-12-12：`policies` 的設定多選填的 `keep_prompts`、`hide_opponent` 和 `openai` 後端的取樣參數；`policies` 可以是外部策略伺服器（`"type": "http"`）（新增欄位，不升版） |
| `deckanvil-bench/1` | 2026-12-11 | 第一版 |
| `deckanvil-eval/1` | 2026-12-11 | 第一版。2026-12-12：`pilot.config` 多 `prompt_version`、有填的取樣參數、有開的 `hide_opponent`；`pilot` 多 `server_models`；多 `parallel`（新增欄位，不升版） |
| `deckanvil-compare/1` | 2026-12-11 | 第一版。2026-12-12：多 `settings_diff`，`a`、`b` 多 `parallel`（新增欄位，不升版）。2026-12-13：多 `excluded` |
| `deckanvil-branch-job/1` | 2026-12-14 | 第一版 |
| `deckanvil-branch/1` | 2026-12-14 | 第一版 |
| `deckanvil-playout/1` | 2026-12-14 | 第一版 |
| `deckanvil-cheatsheet/1` | 2026-12-23 | 第一版 |
| `deckanvil-combo-job/1` | 2026-12-23 | 第一版。2026-12-24：步驟多 `pay`、`choose`，盤面可以放衍生物（`T:腳本名稱`） |
| `deckanvil-combo/1` | 2026-12-23 | 第一版。2026-12-24：盤面上的牌多 `token`（是不是衍生物） |
| `deckanvil-decide/1` | 2026-12-12 | 第一版。2026-12-13：`actions` 多 `x`、`modes`，`targets` 多 `divide`、`depends_on_x`，候選多 `x` 和堆疊的代號 `s1`、`s2`…，回答多 `modes`、`x`（見 [policy-server.md](policy-server.md)）。2026-12-24：多一種 `kind`：`choose`，回答是 `choices`；`actions` 多 `optional_costs`、`mana_ability` |
| `deckanvil-prompt/1` | 2026-12-12 | 第一版。文字跟 2026-12-11 開始存訓練檔時一樣，所以沒有 `prompt_version` 的舊紀錄也是這一版 |
| `deckanvil-prompt/2` | 2026-12-12 | 系統提示拿掉寫死的「對手由 Forge 內建 AI 操作」，對手的身分只寫在牌組段落（以前 LLM 對 LLM 時兩邊互相矛盾）。多了選填的 `hide_opponent`，打開時對手的牌組名稱、身分、玩家名稱都不出現。沒打開時，牌組段落和每題的 prompt 跟第 1 版一樣，只有系統提示少了那一句 |
| `deckanvil-prompt/3` | 2026-12-13 | 模式、X 值、分配點數、堆疊上的目標改由模型選：選項列出能選的模式（各有自己的目標組）、X、點數，答案格式多 `modes`、`x`，系統提示多了怎麼填的說明。「Forge 決定細節」只剩少數由對手或隨機決定的牌 |
| `deckanvil-prompt/4` | 2026-12-24 | 多一種決策 `choose`（可選的觸發要不要用、付費時選哪些牌、法術力的顏色），答案格式多 `choices`。動作清單多了要犧牲東西的法術力異能（標「法術力異能」）和有付可選費用的打法（標「加付」），系統提示多了這三項的說明 |
