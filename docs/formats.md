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
| `deckanvil-cheatsheet` | `cheatsheet.json` | `cheatsheet.py` | 開局前的小抄：主軸、角色、誰帶動誰（牌面原文、Forge 看到的反應）、不要做的事、拿掉的和原因、小抄文字、問模型的原文。見 [cheatsheet.md](cheatsheet.md) |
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
| `deckanvil-pilot/1` | 2026-12-11 | 第一版。2026-12-12：`start.pilot` 多 `prompt_version`，隱藏對手資訊時多 `hide_opponent`；打開「存送出的 prompt」時，`start` 多 `system`、決策多 `prompt`；`openai` 後端的 `start.pilot` 多有填的取樣參數、`server_model`；`memory` 多 `known_cards`（每種駕駛都有）；2026-12-13：決策的 `obs.actions`、`answer` 多模式、X、分配點數的欄位，跟 `deckanvil-decide` 一樣；外部策略伺服器（`backend` 是 `http`）的 `start.pilot` 有 `url`、`timeout`、`server_model`、`start_error`，沒有 `prompt_version`，決策多 `reasked`（新增欄位，不升版）。2026-12-25：決策多 `first_response`（格式不對重問時第一次的回應）、`pay_fixed`；`start.pilot` 多 `instructions_trimmed`（指示放不下時，`instructions` 是實際送出的）；多一種行 `forge_chose`（駕駛還不能選、由 Forge AI 代選的費用）（新增欄位，不升版）。2026-12-26：`start.pilot` 多 `cheatsheet_text`、`cheatsheet_source`、`cheatsheet_length`（有用賽前筆記時）（新增欄位，不升版） |
| `deckanvil-decisions/1` | 2026-12-11 | 開始帶 `schema`；欄位跟之前的 `decisions.jsonl` 相同。2026-12-12：外部策略伺服器第一次失敗、再問一次時多 `reasked`（新增欄位，不升版）。2026-12-25：內建模型的答案不符合格式、再問一次時也有 `reasked`；程式替駕駛補付款時多 `pay_fixed`（`reason`、`pay`） |
| `deckanvil-run/1` | 2026-12-11 | 開始帶 `schema`；欄位跟之前的 `run.json` 相同。同一天新增 `environment`、`pilot_config`（新增欄位，不升版）。2026-12-12：店家賽每一場的 `run.json` 也會有 LLM 駕駛（`pilots`、`pilot_config`、`decisions`、`pilot_stats`），`tournament` 多 `llm`（雙方的駕駛，Forge 人格是 null）；`pilot_config` 多 `prompt_version`、有填的取樣參數、`server_model`、有開的 `hide_opponent`（新增欄位，不升版）。2026-12-22：新增 `forge_levels`（出手前會先試算的 Forge AI，座位 → 人格，例如 `{"1": "Hardest"}`：對打頁選了程度，或店家賽打開「先試算」；都沒有是 null），那一方的 `pilots` 寫成「Forge AI・最難」（新增欄位，不升版）。2026-12-23：難度和風格分開選，`forge_levels` 改記難度（會試算的座位 → `Normal`、`Hard`、`Hardest`；以前的檔案是人格名稱），新增 `forge_styles`（選了難度或風格的座位 → 風格，例如 `{"1": "Reckless"}`；沒有這個欄位就是以前的檔案），`pilots` 寫成「Forge AI・難度・風格」，風格是預設時不寫（新增欄位，不升版） |
| `deckanvil-summary/1` | 2026-12-11 | 開始帶 `schema`；欄位跟之前的 `summary.json` 相同。同一天新增 `environment`（只有 `forge-sim` 寫） |
| `deckanvil-tournament/1` | 2026-12-11 | 開始帶 `schema`；欄位跟之前的 `tournament.json` 相同（`version: 1` 保留）。同一天新增 `environment`；同一天改成分區排程：進行中的屆，`swiss`、`playoff` 的同一輪可能只排了一部分（欄位不變，不升版）。2026-12-12：LLM 駕駛參賽，`entrants` 和 `config.lineup` 多 `pilot`（id、名稱、後端、模型；Forge 人格的參賽者沒有這個欄位）（新增欄位，不升版）。2026-12-23：`config` 多 `search`（有沒有人會先試算；沒有這個欄位就是沒有）；`entrants` 和 `config.lineup` 多 `level`（Forge AI 參賽者的難度，`ai` 是風格；沒有這個欄位又有 `search` 的，是每個人都用最強的試算）（新增欄位，不升版） |
| `deckanvil-rollout/1` | 2026-12-11 | 第一版。2026-12-12：多 `prompt_version`、`parallel_used`（新增欄位，不升版） |
| `deckanvil-job/1` | 2026-12-11 | 第一版。2026-12-12：`policies` 的設定多選填的 `keep_prompts`、`hide_opponent` 和 `openai` 後端的取樣參數；`policies` 可以是外部策略伺服器（`"type": "http"`）（新增欄位，不升版）。2026-12-26：`policies` 多選填的 `cheatsheet`（新增欄位，不升版） |
| `deckanvil-bench/1` | 2026-12-11 | 第一版 |
| `deckanvil-eval/1` | 2026-12-11 | 第一版。2026-12-12：`pilot.config` 多 `prompt_version`、有填的取樣參數、有開的 `hide_opponent`；`pilot` 多 `server_models`；多 `parallel`（新增欄位，不升版）。2026-12-25：`decisions` 多 `reasked` |
| `deckanvil-compare/1` | 2026-12-11 | 第一版。2026-12-12：多 `settings_diff`，`a`、`b` 多 `parallel`（新增欄位，不升版）。2026-12-13：多 `excluded` |
| `deckanvil-branch-job/1` | 2026-12-14 | 第一版 |
| `deckanvil-branch/1` | 2026-12-14 | 第一版 |
| `deckanvil-playout/1` | 2026-12-14 | 第一版 |
| `deckanvil-cheatsheet/2` | 2026-12-25 | 小抄改成「牌和牌怎麼互相帶動」：`combos` 換成 `plan`、`roles`、`links`、`avoid`，`max_combos` 換成 `max_links`，多 `forge_runs`；沒有 `trials/`。舊檔讀不進來，要重跑。同一天：Forge 出錯而沒驗證到的 `links` 多 `error`（新增欄位，不升版） |
| `deckanvil-cheatsheet/1` | 2026-12-23 | 第一版。2026-12-25：多 `length`、`room`、`full_text`（新增欄位，不升版） |
| `deckanvil-combo-job/1` | 2026-12-23 | 第一版。2026-12-25：步驟多 `optional`、`choose`，盤面可以放衍生物（`T:腳本名稱`） |
| `deckanvil-combo/1` | 2026-12-23 | 第一版。2026-12-25：盤面上的牌多 `token`（是不是衍生物）；`reason` 多 `error`（Forge 中途出錯），每打完一個就寫檔，中途停下來時 `combos` 比 `total` 少 |
| `deckanvil-decide/1` | 2026-12-12 | 第一版。2026-12-13：`actions` 多 `x`、`modes`，`targets` 多 `divide`、`depends_on_x`，候選多 `x` 和堆疊的代號 `s1`、`s2`…，回答多 `modes`、`x`（見 [policy-server.md](policy-server.md)）。2026-12-18：**`pay` 變成必填**（沒有升版）：要付法術力的動作和題目都要寫，引擎不再自動付，沒寫的舊伺服器打不出要付費的牌；請求多 `mana_sources`、`mana_pool_colors`、`pay_cost`；多了 `number`、`name` 等種類的題目，不會答的可以回 `delegate` |
| `deckanvil-prompt/1` | 2026-12-12 | 第一版。文字跟 2026-12-11 開始存訓練檔時一樣，所以沒有 `prompt_version` 的舊紀錄也是這一版 |
| `deckanvil-prompt/2` | 2026-12-12 | 系統提示拿掉寫死的「對手由 Forge 內建 AI 操作」，對手的身分只寫在牌組段落（以前 LLM 對 LLM 時兩邊互相矛盾）。多了選填的 `hide_opponent`，打開時對手的牌組名稱、身分、玩家名稱都不出現。沒打開時，牌組段落和每題的 prompt 跟第 1 版一樣，只有系統提示少了那一句 |
| `deckanvil-prompt/3` | 2026-12-13 | 模式、X 值、分配點數、堆疊上的目標改由模型選：選項列出能選的模式（各有自己的目標組）、X、點數，答案格式多 `modes`、`x`，系統提示多了怎麼填的說明。「Forge 決定細節」只剩少數由對手或隨機決定的牌 |
| `deckanvil-prompt/4` | 2026-12-18 | priority 列出 mana_sources，回答增加 pay_from 和 reserve_colors。 |
| `deckanvil-prompt/5` | 2026-12-18 | 新增 search、discard、sacrifice、scry 和 trigger 決策，回答新增 bottom、accept。 |
| `deckanvil-prompt/6` | 2026-12-18 | 新增 trigger_choices、effect、effect_options、order、surveil，刺探用 graveyard 指定放入墳墓場的牌。 |
| `deckanvil-prompt/7` | 2026-12-18 | 新增 trigger_order、combat_damage。回答用 modes 指定觸發順序，damage 指定各對象分到的傷害。 |
| `deckanvil-prompt/8` | 2026-12-18 | 可選的 MCP 推演在 priority 增加 simulate 與假設盤面。response.tactical_prompt 記錄附加的提示。 |
| `deckanvil-prompt/9` | 2026-12-18 | MCP 增加公開資訊摘要和假設對手回應的 response 步驟。 |
| `deckanvil-prompt/11` | 2026-12-18 | 評測可單獨開啟推演或附加離線校準提示。 |
| `deckanvil-prompt/10` | 2026-12-18 | 啟用推演時加入公開資訊牌型線索、持牌機率估計與回應風險排序。 |
| `deckanvil-prompt/12` | 2026-12-18 | 新增 number（回答 x）和 name（回答 action，英文完整牌名）決策。選顏色、類別、指示物種類、投票、二選一、猜硬幣、「除非支付」、取代效應的順序與確認等改用 effect_options 問模型，不再由 Forge AI 代選 |
| `deckanvil-prompt/13` | 2026-12-18 | trigger_choices 也用在從效果施放的咒語（瀑布等），可以帶 x。 |
| `deckanvil-prompt/14` | 2026-12-18 | 目標由對手選的牌（Evangelize 等）不再標「Forge 決定細節」，改標「目標由對手選」（`targets_chosen_by_opponent`），Forge AI 不能否決；被要求替別人的咒語選目標時用 trigger_choices 問。 |
| `deckanvil-prompt/15` | 2026-12-18 | 法術力怎麼付改由模型寫：回答的 `pay`（「牌 id:顏色」「pool:顏色」「life」，召集、即興寫生物或神器）取代 `pay_from`、`reserve_colors`，引擎照著付、不再自動付；`effect_options` 的「除非支付」也可以帶 `pay`，請求有 `pay_cost`、`mana_sources`。狀態的 `you` 多了 `mana_pool_colors`（池裡每一點的顏色）。 |
| `deckanvil-prompt/16` | 2026-12-19 | `trigger_choices` 的答案多了 `x` 和 `pay`（之前 `x` 會被 Python 端丟掉）。效果要付法術力時（觸發異能結算時的費用）問 `trigger_choices`，附 `pay_cost`、`mana_sources`，可以付任意次的附 `x`（次數）；題目顯示「要付」或「每次要付」。 |
| `deckanvil-prompt/25` | 2026-12-22 | 觸發排序的候選改成跟占卜一樣的清單，每行開頭方括號裡是 `id`，說明文字裡的牌改寫成「牌 71」；系統提示寫明 `arrange` 的 `id` 取自候選清單。第 24 版兩個模型都把牌的編號當成 `id` |
| `deckanvil-prompt/31` | 2026-12-26 | 沙盤推演：下一步跟引擎問的不同時停在那裡讓模型接著選，並加上攻擊路線的寫法；補選和修正付款另外計次（最多 4 次），推演次數用完後的格式只剩接續；`illegal` 的錯誤多了 `step`。沒開推演時文字跟第 30 版一樣。 |
| `deckanvil-prompt/30` | 2026-12-26 | 有這副牌的賽前筆記（小抄）時，系統提示在打牌指示後面多一段。沒有筆記時文字跟第 29 版一樣。 |
| `deckanvil-prompt/29` | 2026-12-25 | `mana_sources` 只列現在付得出來的來源和顏色（條件不符、召喚失調、要先付法術力的不列），要先付法術力的（過濾地、Signet）改列成動作；一次產兩種顏色的地多了 `together`（`"GU"`）；同一個顏色還有產得更多、但有使用限制的異能時多了 `bonus`（Tablet of Discovery）。盤面多了：永久物的 `gained`、`lost`（得到、失去的關鍵字異能）、`chosen`（進場時選的）、`class_level`、`status`、`text_as`（同名但敘述不同時看哪一份），放逐區的 `counters`，玩家的 `counters`（能量等）、`marks`（城市祝福、君主、先機）、`emblems`、`land_plays`，以及 `spells_cast_this_turn`、`day`。攻擊候選多了 `must_attack`。內容完全一樣的動作只列一次；選牌、選顏色的說明不再是空的。系統提示配合改寫。 |
| `deckanvil-prompt/28` | 2026-12-25 | 戰鬥中每個攻擊者多了 `blocked`（`true`、`false`，還沒宣告阻擋是 `null`）：阻擋者死了或離場，題目改寫成「仍算被阻擋」，不再寫「沒有被阻擋」；宣告阻擋之前寫「還沒宣告」。雙方多了 `speed`（有速度才有），寫在生命後面。 |
| `deckanvil-prompt/27` | 2026-12-25 | `mana_sources` 多了 `amounts`：一次不是剛好產一點的來源，現在每個顏色產幾點（Sol Ring、Howlsquad Heavy），題目在來源旁邊寫「R 一次產 5 點，只寫一次」。 |
| `deckanvil-prompt/26` | 2026-12-25 | 答案不符合格式時同一題再問一次，後面多一段原因；法術力來源註明哪些顏色有使用限制；打牌指示放不下時從後面整行略過並註明；選生物類別時只列用得到的。答案格式不變 |
| `deckanvil-prompt/24` | 2026-12-22 | 占卜、刺探、排序、觸發排序共用 `arrange` 格式（每個候選一項，陣列順序就是順序，有去處時寫 `to`），題目寫出共幾項，schema 可依候選收緊；錯誤物件加 `missing_ids`、`duplicate_ids`、`unknown_ids`，排列類的 `field` 是 `arrange`；重問時「上一次的回答」拿掉橋接訊息的 `type`、`id`。引擎、紀錄的 `answer`、外部策略伺服器、MCP 工具的欄位沒變 |
| `deckanvil-prompt/23` | 2026-12-21 | 決策協議：重問和推演結果附錯誤物件（code、field、retryable）；推演和格式修正各自計次並寫出剩餘次數；路線加 line_id；每題答案只填該題欄位，推演步驟依 kind 分開。 |
| `deckanvil-prompt/22` | 2026-12-20 | 待補選時第二輪簡式只呈現續接欄位，新路線仍可用完整格式。 |
| `deckanvil-prompt/21` | 2026-12-20 | 首步基本費用點數、按路線編號補選或重新付款、重播分歧獨立重驗。 |
| `deckanvil-prompt/20` | 2026-12-20 | 簡式推演按當前來源列出付款字串，說明通用費用仍需支付。 |
| `deckanvil-prompt/19` | 2026-12-20 | 支援扁平首步比較。多步與對手假設保留巢狀格式。 |
| `deckanvil-prompt/18` | 2026-12-20 | MCP 優先權回答先判斷推演價值，再填路線與實戰動作。新增出牌及假設回應短格式。 |
| `deckanvil-prompt/17` | 2026-12-19 | 推演沿用實戰付款，假設回應也由模型指定 pay。來源顯示可直接使用的字串，schema 限制付款項目格式。 |
