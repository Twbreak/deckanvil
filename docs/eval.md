# 評測指令（deckanvil eval）

拿一份固定的評測組，換不同的駕駛跑，輸出格式一樣的指標，可以直接比較。給訓練專案評測每一版模型用（[training-interface.md](training-interface.md) 的 E1）。

```
uv run deckanvil eval benches/example.json --pilot forge
uv run deckanvil eval benches/example.json --pilot student.json -p 4
uv run deckanvil eval benches/example.json --pilot profile:claude-sonnet --name sonnet-standard
```

實際跑的是批次指令（[rollout.md](rollout.md)）：評測組加上受測駕駛，組成一份任務檔，再交給批次指令跑。所以中斷續跑、平行、網頁回放都跟批次指令一樣。

## 評測組（`deckanvil-bench/1`）

```jsonc
{
  "schema": "deckanvil-bench/1",
  "name": "trained",                  // 可省略：預設是檔名；決定結果資料夾的名字
  "description": "訓練用過的牌組",     // 可省略
  "decks": ["decks/a.txt", "decks/b.txt"],   // 受測駕駛開的牌組
  "opponents": ["decks/c.txt"],       // 對手牌組，一律由 Forge AI 駕駛
  "games": 20,                        // 每一組（配對 × 座位順序）幾局
  "seed": 20261211,                   // 一定要寫：同一份評測組每次都打一樣的牌局
  "swap_seats": true,                 // 可省略：雙方各坐一次（預設 true）
  "stops": "minimal",                 // 可省略：受測駕駛的停點等級，蓋過駕駛自己的設定
  "timeout": 7200                     // 可省略：每局幾秒算逾時（有 LLM 的組預設 7200）
}
```

- 受測牌組和對手兩兩配對：上面的例子有 2 × 1 = 2 組配對，雙方各坐一次就是 4 組，每組 20 局，共 80 局。
- 牌組路徑從 DeckAnvil 專案的資料夾算起，跟其他指令一樣。
- 需求要求評測組分成兩份：一份用訓練過的牌組，一份用從沒拿來訓練的牌組。哪些牌組拿去訓練過只有訓練專案知道，所以由訓練專案照自己的牌組池寫這兩份評測組。DeckAnvil 只附一份用範例牌組寫的 `benches/example.json`。
- 自己寫的評測組放在 `benches/` 不會進 repo（跟 `decks/` 一樣只保留範例）。

## 受測駕駛（`--pilot`）

| 寫法 | 意思 |
|---|---|
| `forge` | Forge AI 本身。E3 的基準之一。 |
| `profile:<id>` | 網頁「設定」分頁存的 LLM 設定（`data/pilot-settings.json`）。 |
| 駕駛設定 JSON 檔 | 欄位跟網頁的 LLM 設定一樣，跟任務檔 `policies` 裡的一樣：`backend`、`model`、`effort`、`base_url`、`ollama_host`、`num_ctx`、`timeout`、`instructions`、`stops`。例如 `{"backend": "openai", "base_url": "http://127.0.0.1:8000/v1", "model": "gemma-4-12b"}`。`backend` 寫 `forge` 時走 LLM 駕駛的流程，但每題都交給 Forge AI，測流程用。 |

`--name` 幫這次評測取名字，沒給時 Forge AI 是 `forge`，LLM 是模型名稱。

## 結果

放在 `results/eval-<評測組名>-<駕駛名>/`：

```
rollout.json        批次指令的進度和設定（deckanvil-rollout/1）
matches/m01/        第 1 組配對，受測方坐座位 0；格式跟對打頁錄的回放一樣
matches/m01-swap/   同一組配對換邊，受測方坐座位 1
eval.json           指標（deckanvil-eval/1）
```

- 同一份評測組、同一個駕駛名就是同一個資料夾。中斷後（Ctrl+C、當機）再執行同樣的指令會接著跑，跑完再執行只重算 `eval.json`。這也是 E3 的「固定位置」：基準跑一次就留在那裡，之後每個新模型都跟它比。
- 同一個模型換設定（停點、提示詞、思考強度）比較時，要用 `--name` 取不同的名字。設定改了卻用同一個名字，會拒絕執行並說明，避免一份結果混了兩種設定。
- 網頁的結果列表看得到每一組（「批次」標籤），可以回放。
- 中途中斷時，`eval.json` 也會先算好已經打完的局，`status` 是 `cancelled` 或 `incomplete`。

## 指標（`eval.json`）

```jsonc
{
  "schema": "deckanvil-eval/1",
  "status": "done",                    // done／incomplete（有局沒打完）／cancelled（中斷）
  "bench": {"name", "file", "description", "seed", "games", "swap_seats", "stops",
            "decks": [{"path", "name", "sha1"}], "opponents": [{"path", "name", "sha1"}]},
  "pilot": {"name", "spec", "label", "config"},   // config 是實際用的駕駛設定；Forge AI 是 null
  "environment": {...},                // 執行環境（見 formats.md）
  "games_total": 80, "games_done": 80,
  "result": {"games", "wins", "losses", "draws", "win_rate", "ci95": [下限, 上限], "turns_mean"},
  "by_seat": {"0": {...}, "1": {...}}, // 受測方坐座位 0／1 時，欄位跟 result 一樣
  "pairings": [{"deck", "deck_name", "opponent", "opponent_name", ...跟 result 一樣..., "by_seat": {...}}],
  "decisions": {...},                  // 下面說明；受測方是 Forge AI 時是 null
  "errors": [],                        // 失敗的組和原因
  "games": [{"deck", "opponent", "seat", "game", "group", "result", "turns", "ms",
             "decisions", "fallbacks", "seconds", "cost"}]   // 每一局；後四個欄位 Forge AI 是 null
}
```

### 勝率

受測方的勝場 ÷（勝＋敗），平手另外列，跟 `forge-sim` 一樣。95% 信賴區間用 Wilson 區間。整體、每組配對、受測方坐哪個座位各算一份。

### 決策（`decisions`）

LLM 駕駛的每個決策請求叫一個「決策點」。Forge 判定答案不合法時，會帶著錯誤訊息再問一次；第二次還是不合法，就交給 Forge AI。模型或連線放棄時（格式錯、API 錯誤、逾時、拒答）也交給 Forge AI。

| 欄位 | 意思 |
|---|---|
| `points` | 決策點數（重問算同一個） |
| `attempts` | 問模型的次數（重問算兩次） |
| `answered` | 模型給出答案的次數（不含放棄） |
| `accepted` | 答案被 Forge 接受的次數 |
| `per_game` | 每局平均幾個決策點 |
| `legal_rate` | 合法率：`accepted ÷ answered` |
| `retry_rate` | 重問率：至少被重問一次的決策點 ÷ `points` |
| `fallback_rate` | 退回 Forge AI 的比例：最後交給 Forge AI 的決策點 ÷ `points` |
| `fallbacks` | 退回的原因：`illegal`（重問後還是不合法）、`gave_up`（模型或連線放棄） |
| `seconds` | 每個決策點的秒數（重問的幾次加起來）：`total`、`mean`、`median`、`p90` |
| `cost` | 費用（美元）：`total`、`per_game`、`per_decision`；本機模型是 0 |
| `tokens` | 各後端回報的 token 數加總（欄位名稱照後端，例如 `input_tokens`、`output_tokens`） |
| `by_kind` | 依決策種類（`priority`、`attack`、`block`…）分開的 `points`、`retry_rate`、`fallback_rate` |

只算打完的局：當機或中斷那一局的決策不算。

### 每一局（`games`）

用（`deck`、`opponent`、`seat`、`game`）就能把兩次評測的同一局對起來。同一份評測組種子固定，同一局的牌序一樣，給之後的配對比較（E2）用。
