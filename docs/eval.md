# 評測指令（deckanvil eval）和配對比較（deckanvil compare）

拿一份固定的評測組，換不同的駕駛跑，輸出格式一樣的指標，可以直接比較（[training-interface.md](training-interface.md) 的 E1）；再用 `deckanvil compare` 把兩次評測逐局對起來，看新模型是不是真的變強（E2）。三個基準駕駛的跑法見最後一節（E3）。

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
| 外部策略伺服器 JSON 檔 | `{"type": "http", "url": "http://127.0.0.1:9000", "model": "student-v3"}`：每個決策都送到你的伺服器，用它自己的 prompt。建議填 `model`，伺服器上的模型不一樣就不開打。見 [policy-server.md](policy-server.md) |
| 駕駛設定 JSON 檔 | 欄位跟網頁的 LLM 設定一樣，跟任務檔 `policies` 裡的一樣：`backend`、`model`、`effort`、`base_url`、`ollama_host`、`num_ctx`、`timeout`、`instructions`、`stops`，以及選填的 `keep_prompts`、`hide_opponent`（見 [rollout.md](rollout.md)）和 `openai` 後端的取樣參數 `temperature`、`top_p`、`max_tokens`、`seed`、`chat_template_kwargs`（見 [agent-pilot.md](agent-pilot.md) 7.3 節）。例如 `{"backend": "openai", "base_url": "http://127.0.0.1:8000/v1", "model": "gemma-4-12b"}`。`backend` 寫 `forge` 時走 LLM 駕駛的流程，但每題都交給 Forge AI，測流程用；寫 `pass` 是什麼都不做的駕駛（一律讓過、不攻擊、不阻擋），當「一定比較弱」的對照組。駕駛設定檔可以放在 `benches/pilots/`，不會進 repo。 |

`--name` 幫這次評測取名字，沒給時 Forge AI 是 `forge`，LLM 是模型名稱，沒寫 `model` 的外部策略伺服器是 `http-backend`。

## 開跑前檢查（`--check`）

LLM 的正式評測可能要跑幾十小時，而且照牌組順序打，有問題的那副牌可能好幾小時後才輪到。所以開跑前先檢查，指令一樣，多加 `--check`：

```
uv run deckanvil eval benches/trained.json --pilot benches/pilots/vllm-gemma-4-12b.json --name base -p 4 --check
```

每副受測牌組由受測駕駛打 1 局，然後逐副列出決策數、合法率、重問率、退回 Forge AI 的比例、選項有「Forge 決定細節」的題數，和選了卻沒打出來的牌。有問題的那副一打完就先印警告。**任何一副有問題，結束代碼就是 1**；全部正常是 0。

| 一副牌有任何一項就算有問題 | 為什麼 |
|---|---|
| 退回 Forge AI 超過 2%，而且至少 2 次 | 那副牌的成績有一部分是 Forge AI 打的。逾時、格式錯偶爾一次不算 |
| 同一張牌選了卻沒打出來 2 次以上 | 被退回後，模型常常改成讓過，退回的比例看不出來。通過檢查但施放失敗的也算 |
| 選項有「Forge 決定細節」的題目超過 5% | 這種牌（模式或目標由對手或隨機決定）Forge AI 覺得不划算就會擋掉；這一局沒擋，不代表之後不會 |
| 那一局沒打完，或駕駛一題都沒有被問到 | 沒有資料可以判斷 |

- 一定逐副判斷，不看全部的平均：平均會把壞的那副稀釋掉。
- 對手清單裡有同一副牌時打內戰，沒有就輪流挑。有問題的多半是控制牌，內戰打得最久，出過的牌也最多。
- 結果在 `results/check-<評測組名>-<駕駛名>-<時間>/`，每次都重打，所以改好程式後再檢查，不會拿到舊的結果。正式評測的資料夾完全不會動到。
- 要花的時間大約等於最久的那一局（`-p` 不小於牌組數時）。那次的內戰每局中位數：控制牌 32～42 分鐘，其他牌組 11～20 分鐘，最久的一局 2 小時。
- `forge` 和 `{"backend": "forge"}` 的每一步都是 Forge AI 決定的，沒有東西可以檢查，會拒絕。

門檻是用 2026-12-13 的 `base` 基準（322 局，prompt 第 2 版）定的。那次有兩副牌不能用，其他 5 副退回的比例最高 0.43%。拿那批紀錄來算，**只看一局**抓到的機率：

| 牌組（整批的退回比例） | 打內戰，不算「Forge 決定細節」那一項 | 打內戰，四項都算 | 對手隨便挑，不算那一項 |
|---|---|---|---|
| Four-Color Control（14.1%） | 83% | 94% | 52% |
| Azorius Control (example)（3.8%） | 90% | 100% | 72% |
| 其他 5 副（誤報） | 0% | 0～30% | 0% |

最後一列的 0～30% 是牌組裡真的有這種牌，只是 Forge AI 剛好沒有擋；prompt 第 3 版以後這種牌只剩約 40 張。警告會寫出是哪幾張牌，看過再決定要不要跑。

1 局不會碰到每一張牌，所以檢查通過不代表一定沒問題。正式評測進行中，某一副累計超過退回的門檻（2%，至少 2 次）時也會馬上印一行警告，結束時再逐副列一次。警告不會讓評測停下來，要停就按 Ctrl+C，打完的局會留著。

## 結果

放在 `results/eval-<評測組名>-<駕駛名>/`（`--results-dir 資料夾` 可以換掉 `results/`，`--check` 也適用）：

```
rollout.json        批次指令的進度和設定（deckanvil-rollout/1）
matches/m01/        第 1 組配對，受測方坐座位 0；格式跟對打頁錄的回放一樣
matches/m01-swap/   同一組配對換邊，受測方坐座位 1
eval.json           指標（deckanvil-eval/1）
```

- 同一份評測組、同一個駕駛名就是同一個資料夾。中斷後（Ctrl+C、當機）再執行同樣的指令會接著跑，跑完再執行只重算 `eval.json`。這也是 E3 的「固定位置」：基準跑一次就留在那裡，之後每個新模型都跟它比。
- 同一個模型換設定（停點、提示詞、思考強度、取樣參數）比較時，要用 `--name` 取不同的名字。例如開、關思考各寫一份駕駛設定檔，分別用 `--name gemma-think`、`--name gemma-nothink`。設定改了卻用同一個名字，會拒絕執行並說明，避免一份結果混了兩種設定。打到一半時 prompt 格式升了版也一樣。
- 網頁的結果列表看得到每一組（「批次」標籤），可以回放。用 `--results-dir` 放到別的地方時，列表看不到。
- 用了 `--results-dir`，接著跑時要給同一個資料夾。整個結果資料夾搬走之後，把 `--results-dir` 指到新的位置就能接著跑。
- 中途中斷時，`eval.json` 也會先算好已經打完的局，`status` 是 `cancelled` 或 `incomplete`。

## 指標（`eval.json`）

```jsonc
{
  "schema": "deckanvil-eval/1",
  "status": "done",                    // done／incomplete（有局沒打完）／cancelled（中斷）
  "bench": {"name", "file", "description", "seed", "games", "swap_seats", "stops",
            "decks": [{"path", "name", "sha1"}], "opponents": [{"path", "name", "sha1"}]},
  "pilot": {"name", "spec", "label", "config"},   // config 是實際用的駕駛設定，加上 prompt_version（打這些局時的 prompt 格式版本）；Forge AI 是 null
                                       // 還有 server_models：打這些局時伺服器回報的模型資訊，通常只有一個；沒有記錄時是 []
  "environment": {...},                // 執行環境（見 formats.md）
  "parallel": [4],                     // 打這些局時用過的平行數；中途改過會有好幾個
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
| `seconds` | 每個決策點的秒數（重問的幾次加起來）：`total`、`mean`、`median`、`p90`。包含在伺服器排隊的時間，所以 `parallel` 不同的兩次評測不能直接比秒數 |
| `cost` | 費用（美元）：`total`、`per_game`、`per_decision`；本機模型是 0 |
| `tokens` | 各後端回報的 token 數加總（欄位名稱照後端，例如 `input_tokens`、`output_tokens`；外部策略伺服器還可以有 `tokens`） |
| `by_kind` | 依決策種類（`priority`、`attack`、`block`…）分開的 `points`、`retry_rate`、`fallback_rate` |

只算打完的局：當機或中斷那一局的決策不算。

### 每一局（`games`）

用（`deck`、`opponent`、`seat`、`game`）就能把兩次評測的同一局對起來。同一份評測組種子固定，同一局的牌序一樣，給之後的配對比較（E2）用。

## 配對比較（`deckanvil compare`）

```
uv run deckanvil compare results/eval-trained-student results/eval-trained-forge results/eval-trained-base results/eval-trained-claude
uv run deckanvil compare results/eval-trained-student results/eval-trained-base --json compare.json
```

第一個是要比的結果（例如新模型），後面每一個都跟它比。可以給評測結果資料夾或 `eval.json`。

- **配對**：用（受測牌組、對手、座位、局號）把兩邊的每一局對起來。同一份評測組種子固定，同一局的牌序一樣：抽到爛牌的局兩邊通常都輸，逐局對照比只比總勝率更快看出真正的差距。
- **得分差**：每局贏 1、平 0.5、輸 0，算平均得分差（A − B）和 95% 信賴區間（配對 t 區間，截在 -1～1 之間）。
- **配對檢定**：只看兩邊結果不一樣的局，數 A 比較好、B 比較好各幾局，用二項分布算雙尾 p 值（McNemar 精確檢定，也叫符號檢定）。**p < 0.05 才判定有差異**，否則印「看不出差異」：可能真的差不多，也可能局數不夠，要加局數再比。
- 每組配對、每個座位也各算一份。
- 種子不同就拒絕。牌表內容（雜湊）不同、或只有一邊有的局不配對，列在「沒配到」。還沒打完的評測也可以比，只比已經打完的局，並提醒。
- **排除牌組**：`--without-deck 牌組`（牌組名稱或檔名，可以寫很多次）不比那副受測牌組，它當對手的局還是會比。例如舊的 `base` 受擋牌問題影響，只影響兩副牌，排除之後其他的還能當暫時的基準：

  ```
  uv run deckanvil compare results/eval-trained-base results/eval-trained-forge --without-deck "Four-Color Control"
  uv run deckanvil compare results/eval-heldout-base results/eval-heldout-forge --without-deck example-azorius-control
  ```

  只能整副排除，不能只挑掉有出問題的局：那樣留下來的是比較順的局，勝率會不準。合法率、秒數和費用仍然是整份評測的。
- 兩邊有 LLM 決策時，順便列出合法率、重問率、退回 Forge AI 的比例、每個決策的秒數和費用。平行數不同、中途改過、或有一邊沒有記錄（舊的結果）時，提示秒數不能直接比。
- 兩邊都是 LLM 駕駛時，列出設定差在哪裡，例如 `chat_template_kwargs：A {"enable_thinking": true}；B {"enable_thinking": false}`。只看會影響怎麼打的欄位；後端不同時，各自才有的欄位不列。也會比伺服器回報的模型資訊，所以同一個名稱換了模型檔看得出來。有一邊沒有記錄時不列。

Forge AI 是確定性的：同一個種子的同一局，跑幾次都一模一樣，所以 Forge AI 跟自己比，得分差一定是 0。2026-12-12 之前錄的結果有少數例外（Forge 的 AI 有兩個問題，錄製器已經避開，見 [training-interface.md](training-interface.md) A3）。LLM 駕駛有隨機性，同一個模型跑兩次也會有一些局結果不同，這就是信賴區間和檢定要處理的雜訊。

`--json` 另存的比較結果（`deckanvil-compare/1`）：

```jsonc
{
  "schema": "deckanvil-compare/1",
  "subject": "results/eval-trained-student",
  "comparisons": [{                     // 每個基準一份
    "bench": {"name", "seed", "b_name"},
    "a": {"path", "name", "label", "status", "games_done", "parallel", "decisions"},   // decisions：合法率等，Forge AI 是 null
    "b": {...},
    "settings_diff": [{"field", "a", "b"}],   // 駕駛設定差在哪裡，沒填的是 null；一樣是 []，有一邊是 Forge AI 是 null
    "excluded": {"decks": [{"path", "name"}], "games": 54},   // --without-deck 排除的受測牌組和局數；沒有用是 null
    "unpaired": {"a_only", "b_only", "decks_changed"},        // 不含排除的
    "paired": 80,
    "result": {"a": {...}, "b": {...}}, // 配對到的局的勝負，欄位跟 eval.json 的 result 一樣
    "score": {"a", "b", "diff", "ci95": [下限, 上限]},
    "sign_test": {"a_better", "b_better", "same", "p"},
    "verdict": "a",                     // a／b：p < 0.05 時比較強的那邊；看不出差異是 null
    "pairings": [{"deck", "deck_name", "opponent", "opponent_name", ...跟上面一樣的統計...}],
    "by_seat": {"0": {...}, "1": {...}}
  }]
}
```

## 基準駕駛（E3）

每一份評測組都先跑三個基準，之後每個新模型都用 `deckanvil compare` 跟它們比。名字固定用 `forge`、`base`、`claude`，結果就在固定的位置 `results/eval-<評測組>-forge|base|claude/`：

```
uv run deckanvil eval benches/trained.json --pilot forge --name forge -p 4
uv run deckanvil eval benches/trained.json --pilot benches/pilots/vllm-gemma-4-12b.json --name base -p 4
uv run deckanvil eval benches/trained.json --pilot profile:claude-sonnet --name claude -p 4
```

| 基準 | 駕駛 | 說明 |
|---|---|---|
| `forge` | Forge AI | 不花錢、幾分鐘跑完；確定性的，跑一次就好。受測牌組和對手是同一組牌互打時，總勝率一定是 50% 左右，要看的是每副牌各自的勝率 |
| `base` | 還沒微調的基底模型 | 經 OpenAI 相容後端接 vLLM（例如 `{"backend": "openai", "base_url": "http://127.0.0.1:8000/v1", "model": "gemma-4-12b"}`）。模型要用自己的 prompt 格式時，改接外部策略伺服器（見 [policy-server.md](policy-server.md)） |
| `claude` | Claude 駕駛 | 網頁「設定」存的 Claude 設定。要花 API 費用：Sonnet 5.5 medium 每局約 $0.88（估計方式見 [agent-pilot.md](agent-pilot.md) 第 9 節），80 局約 $70 |

- 跑 LLM 的基準之前先加 `--check` 跑一次（見「開跑前檢查」），每一副都正常再放著跑。
- 基準要在評測組定下來之後各跑一次；評測組改了（牌組、局數以外的設定），基準也要重跑。
- 換了基底模型或 Claude 設定時，用新的 `--name`（例如 `base-gemma5`），舊的基準留著。
- `pass`（什麼都不做）不是基準，是驗證評測和比較有沒有用的對照組：任何正常駕駛跟它比都要明顯比較強。

範例評測組（`benches/example.json`，20 局）跑過的結果（2026-12-12），可以拿來估正式評測組要幾局：

| 比較 | 結果 | compare 的判定 |
|---|---|---|
| `forge` 對 `pass` | 11 勝 9 敗對 0 勝 20 敗 | Forge AI 明顯比較強（p = 0.001） |
| `base`（gemma-4-12b）對 `forge` | 14 勝 6 敗對 11 勝 9 敗；gemma 合法率 99.8%、每個決策平均 38 秒 | 看不出差異（得分差 +0.15，95% 信賴區間 -0.16～+0.46，p = 0.51） |
| 同一個 gemma 跑兩次（4 局的小評測組） | 4 勝 0 敗對 2 勝 2 敗 | 看不出差異（p = 0.5），這是對的 |

最後一列說明局數少時，同一個駕駛的勝率也會從 50% 跳到 100%；20 局要分出 gemma 和 Forge AI 也還不夠，正式評測組要多打幾局。
