# 外部策略伺服器（HTTP 策略介面）

DeckAnvil 對戰時，每個決策都送到你的 HTTP 伺服器，由它回答要做什麼。給模型看什麼、怎麼問、怎麼解析，都由伺服器決定，DeckAnvil 不會用自己的 `prompt.py`。格式是 `deckanvil-decide/1`。

適合用在：微調過的模型（訓練時用自己的 prompt 格式）、搜尋、規則寫死的對照組。只是要接一個 OpenAI 相容的模型、用 DeckAnvil 的 prompt 就好時，用 `openai` 後端比較省事（見 [agent-pilot.md](agent-pilot.md) 7.3 節）。

## 開始用

範例 `examples/policy_server.py` 永遠選第一個合法、付得起的動作，只用標準函式庫。怎麼從 `mana_sources` 算出 `pay` 可以參考它的 `pick_mana`（簡單的挑法，不會用召集和有使用限制的顏色）。先開伺服器：

```powershell
uv run python examples/policy_server.py --port 9000
```

批次的任務檔（見 [rollout.md](rollout.md)）在 `policies` 寫這個伺服器：

```json
{
  "schema": "deckanvil-job/1",
  "games": 5,
  "pairings": [
    {"decks": ["decks/example-mono-red.txt", "decks/example-azorius-control.txt"], "pilots": ["policy:student", "forge"]}
  ],
  "policies": {
    "student": {"type": "http", "url": "http://127.0.0.1:9000"}
  }
}
```

評測（見 [eval.md](eval.md)）是把同一組設定單獨存成 JSON 檔，交給 `--pilot`：

```powershell
uv run deckanvil eval benches/example.json --pilot student-v3.json
```

### 設定

| 欄位 | 必填 | 說明 |
|---|---|---|
| `type` | 是 | 固定是 `http` |
| `url` | 是 | 伺服器位址，例如 `http://127.0.0.1:9000`。下面的端點接在它後面 |
| `timeout` | | 每次請求最多等幾秒（1～3600，預設 60） |
| `stops` | | 停點等級（`minimal`／`standard`／`full`），任務檔和評測組的 `stops` 會蓋過它 |
| `model` | | 這個伺服器上應該是哪個模型。伺服器的 `/info` 說的不一樣就不開打。**評測時建議填**：同一個位址換了模型，才不會把兩個模型的局混在同一份結果 |

其他欄位（`effort`、`instructions`、`hide_opponent`、`keep_prompts`、取樣參數…）會被拒絕，因為在這裡沒有作用：這些由伺服器自己決定。

目前用在批次和評測。網頁「設定」和 `deckanvil pilot` 沒有這個選項。雙方可以是不同的伺服器，任務檔的 `pilots` 寫兩個不同的 `policy:` 就好。

## 端點

只有 `POST /decide` 一定要實作，其他回 404 就好。請求和回應都是 UTF-8 的 JSON。

| 端點 | 什麼時候 | 伺服器出錯時 |
|---|---|---|
| `GET /info`（選填） | 開打前、每開一個 Forge 時 | 連不上或回 5xx 就不開打；回 404 或不是 JSON 物件時當作沒有資訊 |
| `POST /start_game`（選填） | 一局開始，可以拿來建快取前綴 | 照樣開打，原因記在訓練檔的 `start.pilot.start_error`（404 不算錯） |
| `POST /decide` | 每個決策 | 重問一次，再不行就交給 Forge AI（見下面） |
| `POST /end_game`（選填） | 一局結束，通知勝負。最多等 10 秒 | 忽略 |

`parallel` 大於 1 時會同時有好幾個請求，伺服器要能平行處理。（`run`、`game`、`seat`）認得出是哪一局的哪個座位。

Forge 中途當掉時不會有 `/end_game`，重打會再送一次同樣（`run`、`game`、`seat`）的 `/start_game`，所以收到 `/start_game` 就當作這一局重新開始。

### `/info`

```json
{"model": "student-v3", "checkpoint": "step-1200"}
```

欄位隨意，整個物件寫進紀錄的 `server_model`，`deckanvil compare` 會列出兩次評測差在哪裡。不要放每次都不一樣的東西（時間、請求數），不然會被當成中途換過模型。`model` 有填時，當作這個駕駛的模型名稱。

### `/decide` 的請求

```jsonc
{
  "schema": "deckanvil-decide/1",
  "run": "rollout-student~m01",   // 結果 id，跟網頁的結果列表一樣
  "game": 3, "seat": 0,
  "seed": 12345,                  // 整批的種子，不是每一局的
  "hello": { /* 開局資料，跟 /start_game 的一樣：players（雙方玩家）、deck（自己的牌表，含規則敘述） */ },
  "request": { /* 這一題：kind、state、actions、card_texts、recent、log_index… */ },
  "memory": {
    "notes": "之前留下的筆記",
    "known_cards": ["Plains", "Opt"]   // 對手這一局到這一題為止秀過的牌，照先後，不重複
  },
  "retry_reason": "…"             // 只有重問時才有：上一次為什麼失敗
}
```

每一題都附上 `hello` 和 `memory`，所以伺服器可以不存任何狀態，中途重啟也能接著打。

**跟訓練檔一模一樣**：`hello`、`request`、`memory` 就是訓練檔（`deckanvil-pilot/1`，見 [agent-pilot.md](agent-pilot.md) 10.1 節）的 `start.hello`、`decision.obs`、`decision.memory`。組 prompt 的程式吃這三樣東西，訓練和對戰就可以共用同一段。

- `memory.known_cards` 每種駕駛的訓練檔都有，拿 Claude 或 Forge AI 打的紀錄來訓練也一樣。2026-12-12 以前的紀錄沒有這個欄位，可以依序對每個 `obs` 呼叫 `deckanvil.pilot.records.opponent_cards` 補算。
- `known_cards` 只看每一題的盤面（戰場、墳墓場、放逐區、秀出來的手牌、堆疊），衍生物不算。兩題之間出現又回到手牌或牌庫的牌不會在裡面，要看 `recent`。
- `request` 是只有那個座位看得到的資訊，但有對手的玩家名稱、牌組名稱（`hello.players`）。訓練時不想讓模型看到，就要在組 prompt 時拿掉。

依 `request.kind` 選擇回答欄位。選牌用候選的整數 `id`，每張只能選一次。

| `kind` | 請求裡的選項 | 回答 |
|---|---|---|
| `mulligan` | `hand`、`on_play`、`cards_to_bottom_if_keep` | `{"keep": true}` |
| `tuck` | `hand`、`count`（要放幾張到牌庫底） | `{"cards": [12, 15]}`，剛好 `count` 張 |
| `search` | 檢索或移動牌，`source`、`prompt`、`candidates`、`min`、`max` | `{"cards":[23]}`，min 為零可以回空陣列 |
| `discard` | 效果、費用或超過手牌上限。同上，有 `instead_one` 時可改選其中一張 | `{"cards":[12,17]}` |
| `sacrifice` | 效果或費用，同上 | `{"cards":[42]}` |
| `trigger_order` | `modes.options` 列出本次同時觸發的異能 | `{"modes":[1,0]}`，每個編號一次，先放 1 再放 0，0 先結算 |
| `combat_damage` | `source` 分配 `total` 點。依 `recipients` 的順序填寫，`lethal` 是還需要的致命傷害，`requires_lethal` 表示前面所有對象須先分到致命傷害 | `{"damage":[4,1,1]}`，逐一填非負整數，沒分到填 0，合計等於 total |
| `trigger_choices` | 頂層的 `modes`、`targets`、`x` 格式同出牌，無須回傳 action；題目有 `pay_cost` 時加 `pay` | `{"modes":[1],"targets":[["p0"]]}`，只回答選中模式需要的目標組；付觸發的費用：`{"x":1,"pay":["11:R","12:R","13:R"]}` |
| `effect` | 從 `candidates` 選 min 到 max 張。optional 允許取消 | `{"cards":[8]}` |
| `effect_options` | 從 `modes.options` 選編號：選牌堆、異能、顏色、類別、指示物種類、保護、投票、二選一（含猜硬幣、先手後手）、「除非支付」、要不要套用取代效應或靜止式異能、先套用哪個取代效應 | `{"modes":[0]}` |
| `number` | 在 `min`～`max` 之間選一個整數（例如付幾點生命、費用減少多少） | `{"x":3}` |
| `name` | 說出一個牌名，任何符合條件的牌都可以；`seen` 是這局看過、符合條件的牌，只是參考 | `{"action":"Lightning Bolt"}` |
| `order` | 排列移區的牌 | `{"cards":[8,2,6]}`，全部各一次 |
| `surveil` | 刺探看到的牌 | `{"cards":[6,2],"graveyard":[8]}`，全部各一次，6 在牌庫頂 |
| `scry` | `candidates` 是這次看到的牌 | `{"cards":[6,2],"bottom":[8]}`，兩組合計每張剛好一次，從上往下排，下一張抽 6 |
| `trigger` | 可選觸發或效果確認，`source` 和 `prompt` | `{"accept":false}` 拒絕，true 接受 |
| `priority` | 要付法術力的一定要寫 `pay`（見「指定法術力來源」）。`actions`：每個有 `id`，要目標的有 `targets`（每組目標的 `min`、`max`、`candidates`），要選模式、X 的見下面 | `{"action": "a2", "targets": [[45], ["p1"]], "pay": ["11:U"]}`，每組目標一個陣列，填 `candidates` 的 `ref`；不動作是 `"pass"` |
| `attack` | `attackers`（每個有 `can_attack`）、`defenders` | `{"attacks": [{"attacker": 12, "defender": "p1"}]}`，不攻擊是 `[]` |
| `block` | `attackers`、`blockers`（每個有 `can_block`） | `{"blocks": [{"blocker": 20, "attacker": 12}]}`，不阻擋是 `[]` |

付款期間可能收到棄牌或犧牲問題。策略會看到剛才出牌時提議的筆記，付款成功才正式採用最新筆記。舊策略遇到未支援的種類可回 `{"delegate":true}`。卡牌 id 不屬於候選、重複或數量不符時，Forge 會重問。

**模式、X、分配點數**（2026-12-13 加的）。`priority` 的動作有這些欄位時，回答要跟著寫：

| 動作裡的欄位 | 意思 | 回答 |
|---|---|---|
| `x`：`[0, 1, 2, 3]` | 這個動作要選 X，這些是能選的值 | `"x": 3` |
| `modes`：`min`、`max`、`options` | 要選幾個模式。每個模式有編號 `mode`、`text`，要目標的有自己的 `targets`。`repeat` 是 `true` 時同一個可以選很多次；`cost` 是選它要加付的費用；有 `pawprints` 時，`max` 是 `{P}` 的總數，不是模式的數量 | `"modes": [0, 3]`。`targets` 只寫選到的模式的目標組，照 `modes` 的順序接起來 |
| `targets[].divide`：`3` | 這組目標要分配 3 點 | 同一個 `ref` 寫幾次就是幾點，總共寫 3 個：`[["p1", "p1", 45]]` |
| `targets[].depends_on_x` | `min`、`max`、`divide` 是 X 最大時的數字，X 選小就會變少 | |
| `candidates[].x`：`[2]` | 這個目標只有選這些 X 時才合法 | |
| `forge_decides_details`：`true` | 模式或目標由對手或隨機決定，只有少數的牌。Forge AI 覺得不值得打時會退回 | 只寫 `action` |

候選的 `ref` 有三種：牌是整數 id，玩家是 `"p0"`、`"p1"`，堆疊上的咒語和異能是 `"s1"`、`"s2"`（`s1` 最先結算，順序跟 `state.stack` 一樣）。

沒寫 `modes` 或 `x` 的舊伺服器還是能用，但要選模式或 X 的動作會被退回重問，還是沒寫就交給 Forge AI。沒寫 `pay` 的（2026-12-18 起必填）打不出要付法術力的牌。

### `/decide` 的回應

上面的回答欄位，加上這些選填的：

```json
{"action": "a2", "targets": [[45]], "reason": "先處理 Lyra", "notes": "對手可能有反擊咒語",
 "meta": {"model": "student-v3", "tokens": 812}}
```

| 欄位 | 說明 |
|---|---|
| `reason` | 給人看的理由，網頁回放會顯示 |
| `notes` | 字串。DeckAnvil 只在選擇通過且動作執行成功後保存。重試、交給 Forge AI 或施放失敗時保留舊筆記。之後每一題放在 `memory.notes` 送回來，也可以拿來存伺服器自己的狀態。沒寫就保留原本的，空字串是清掉。最多 20,000 個字，超過算格式錯 |
| `meta` | 伺服器自己的資訊，隨意。`model` 會寫進 `decisions.jsonl` 的 `model`；`tokens`、`input_tokens`、`output_tokens` 會算進評測的 token 數 |
| `delegate` | `true` 是這一題交給 Forge AI，不用寫其他回答欄位。評測算進「退回 Forge AI 的比例」 |

整個回應的原文存在訓練檔的 `response.content`，所以 `meta` 裡放 token id、logprob 之類的東西，之後都拿得回來。

### 出錯時

| 情況 | 怎麼處理 |
|---|---|
| 逾時、連線錯誤、HTTP 4xx／5xx、不是 JSON、欄位型別不對 | 同一題再問一次，多附 `retry_reason`；還是不行就交給 Forge AI |
| 格式對，但 Forge 判定不合法（例如目標不在候選裡） | 同一題再問一次，`request` 多了 `error`（原因）、`previous`（上次的回答），`attempt` 是 2；請求最外層另有 `error_info`，是同一個原因分類後的錯誤物件（見下方）；還是不行就交給 Forge AI |

`error_info` 的格式和 DeckAnvil 自己的模型看到的一樣（[agent-pilot.md](agent-pilot.md) 的「決策協議」）：`code` 是錯誤種類（`INSUFFICIENT_MANA`、`INVALID_TARGET`、`ACTION_UNAVAILABLE`…），`field` 是要改的回答欄位，`retryable` 是 `false` 時這個動作現在做不到，要換動作或讓過；`missing`（還欠的費用）、`missing_ids`、`duplicate_ids`、`unknown_ids`（選牌、排列、重複阻擋時漏掉、重複、不在候選裡的編號）只有查得出來時才有。策略伺服器的回答欄位沒有變：占卜仍是 `cards`、`bottom`，刺探是 `cards`、`graveyard`，排序是 `cards`，觸發排序是 `modes`，`field` 也用這些名稱。認不得的原因是 `INVALID_ANSWER`。這是選填欄位，伺服器不用也可以只看 `request.error` 的原文。

兩種都記在 `decisions.jsonl` 和訓練檔：第一種再問之後成功，那一筆有 `reasked`（第一次失敗的原因）；失敗兩次是 `error`，`status` 是 `delegated`。第二種跟其他駕駛一樣，是 `status` 的 `retry`、`fallback`。

## 紀錄裡怎麼認

- `decisions.jsonl` 每一行的 `backend` 是 `http`，`model` 是實際回答的模型（`meta.model`，沒有就是設定或 `/info` 的 `model`）。
- 訓練檔的 `start.pilot`、`run.json` 的 `pilot_config`：`backend`、`model`、`url`、`timeout`、`stops`、`server_model`。沒有 `prompt_version`，因為沒用到 `prompt.py`；`rebuild_prompt`、`rebuild_system` 遇到這種紀錄會丟 `ValueError`。
- 只改 DeckAnvil 的 prompt 版本，不影響打到一半的外部策略批次，可以接著跑。

## 指定法術力來源

priority 請求會附上 `mana_sources`，`state.you.mana_pool_colors` 是法術力池裡每一點的顏色。例如你控制海島與山脈，想用山脈付一點通用費用，留下海島給之後的藍色咒語：

```json
{"mana_sources":[{"id":11,"name":"Island","colors":"U","tapped":false},{"id":12,"name":"Mountain","colors":"R","tapped":false}]}
```

| 回答 | 怎麼付 |
|---|---|
| `{"action":"a2","pay":["12:R"]}` | 橫置山脈產 {R} 付掉。海島不動。 |
| `{"action":"a3","pay":["11:U","pool:B"]}` | 海島產 {U}，再用池裡的一點 {B}。 |
| `{"action":"a4","pay":["life"]}` | 用 2 點生命付一個非瑞克西亞法術力。 |
| `{"action":"a5","pay":["12:R","45:G","46:C"]}` | 召集：山脈加上兩隻生物（綠色的付 {G}、另一隻付無色）。 |

要付法術力時一定要寫 `pay`，引擎不會替你挑；不用付（上地、讓過、免費的咒語）給 `[]`。要剛好付清：少付或多列都會讓這次施放失敗、整個退回，下一題的 `error` 會說原因。重問後還是寫錯時，引擎會照你寫的來源補成付得清的（不替你付生命、不犧牲東西），紀錄裡有 `pay_fixed`；補不出來就交給 Forge AI。費用在你回答之後才變少的（Harmonize 橫置生物減費）不算多列，用不到的來源會略過。來源有 `limit` 代表那幾個顏色只能用在 `text` 說的地方；有 `amounts`（例如 `{"R": 5}`）代表那個顏色一次產好幾點，`pay` 只寫一次，沒用完的留在法術力池；有 `together`（例如 `"GU"`）代表寫哪一色都會同時產這幾點，也只寫一次；有 `bonus`（`color`、`amount`、`text`）代表用途符合 `text` 時最多可以產那麼多點，照樣只寫一次。`mana_sources` 只列現在付得出來的顏色；過濾地、Springleaf Drum 這種要先付別的費用的在 `actions` 裡，起動後用 `pool` 付。格式不對、來源不存在、已經橫置、產不出那個顏色、同一張寫兩次，會直接重問。`effect_options` 的「除非支付」（包括對手的守護）選支付時也一樣寫 `pay`，請求會附 `pay_cost`（要付的法術力）和 `mana_sources`。效果要你付法術力時（觸發異能結算時的費用）會問一題 `trigger_choices`，附 `pay_cost`，回答 `pay`；可以付任意次的另外附 `x`（能選的次數），例如 `{"x": 1, "pay": ["11:R", "12:R", "13:R"]}` 是付一次 {2}{R}，`{"x": 0, "pay": []}` 是不付。
