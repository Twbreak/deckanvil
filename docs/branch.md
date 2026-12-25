# 分支重跑 `deckanvil branch`

從錄好的一局中途分支：回到某個決策，把幾種打法各往下打很多次，回報每一次誰贏。給訓練專案用對局結果當老師（[training-interface.md](training-interface.md) 的 C1）。

DeckAnvil 只負責重打、重新發牌、打完、回報。選局面、產生候選、算勝率和挑答案，都在訓練專案做。

## 怎麼跑

```powershell
uv run deckanvil branch jobs/branch-try.json
```

指令在 DeckAnvil 的資料夾執行，相對路徑從執行的資料夾算。紀錄和結果放在別的專案時（例如 mtg-llm），任務檔寫絕對路徑。

| 參數 | 說明 |
|---|---|
| `-n`、`--deals` | 每個候選重新發牌幾次，蓋過任務檔的 `deals` |
| `--seed` | 種子，蓋過任務檔的 `seed`。換種子就是全新的發牌 |
| `-p`、`--parallel` | 最多同時開幾個 Forge |
| `--out` | 結果資料夾 |
| `--xmx`、`--javac`、`--forge-dir`、`--user-dir`、`--java`、`--no-lazy-cards` | 跟其他對局指令一樣 |

Python 用法：

```python
from pathlib import Path
from deckanvil import branch
from deckanvil.forge import ForgeEnv
from deckanvil.scryfall import CardDB

anvil = Path("D:/code/mtg-test")     # Forge 和卡牌快取在這裡
root = Path("D:/code/mtg-llm")       # 任務裡的相對路徑、結果 id、預設的 out 從這裡的 results/ 找
job = branch.parse_job({"schema": "deckanvil-branch-job/1", "seed": 1, "deals": 60, "parallel": 4,
                        "out": "results/branch-try", "questions": [...]}, root)
state = branch.run_branch(job, ForgeEnv(anvil / "forge", anvil / "forge-user"),
                          db=CardDB(anvil / "data/cache/cards.json"), cache_dir=anvil / "data/cache")
for row in branch.read_playouts(job.out):
    ...
```

`branch.load_job(路徑, root, seed=…, deals=…, parallel=…, out=…)` 讀任務檔。任務有錯、不能接著跑時丟 `branch.JobError`，訊息是中文說明。

## 任務檔（`deckanvil-branch-job/1`）

```jsonc
{
  "schema": "deckanvil-branch-job/1",
  "seed": 1,            // 必填
  "deals": 60,          // 必填：每個候選打幾次
  "parallel": 4,        // 預設 1
  "timeout": 120,       // 每一次（含重打前半局）最多幾秒，預設 120
  "out": "D:/code/mtg-llm/results/branch-try",   // 預設是 root 底下的 results/branch-<任務檔名>-s<種子>
  "questions": [
    {
      "run": "D:/code/mtg-llm/results/eval-trained-base/matches/m01",   // 結果資料夾；在 root 的 results/ 底下時也可以只寫結果 id「eval-trained-base~m01」
      "game": 0, "seat": 0, "id": 11,   // 局號、座位、決策 id（decisions.jsonl 和訓練檔的 id）
      "key": "q1",                      // 選填：題目代號，預設 "<結果 id>/g<局>/s<座位>/d<id>"
      "candidates": [
        "recorded",                     // 當時的選擇
        "forge",                        // Forge AI 在同一個時點的選擇；沒寫也會自動加上
        {"name": "bolt-face", "action": "a3", "targets": [["p1"]]},
        {"action": "pass"}              // 沒取名的依序叫 c1、c2…
      ]
    }
  ]
}
```

候選的 `action`、`targets`、`modes`、`x`、`pay` 跟模型的答案格式一樣（[policy-server.md](policy-server.md)），代號用那一題 `obs` 裡的。

- `recorded` 是那一題最後真的打出去的答案（重問過的話是最後一次；付款由程式補正過的，`pay` 用補過的明細）。模型答不出來、最後由 Forge AI 代打的，`recorded` 就等於 `forge`，`branch.json` 那一題會記 `"recorded_by_forge": true`。
- 同一題可以有兩個內容一樣、名稱不同的候選，結果一定相同。可以拿來檢查。

## 每一次怎麼打

1. 用同一個種子和錄下的答案，從開局重打到那一題。每個決策的請求都跟紀錄的 `obs` 逐欄比對，不一樣就停。
2. 重新發牌：從出牌方的角度，把看不到的牌（對手手牌、雙方牌庫）混在一起重發。手牌張數、牌庫張數不變。已經看過的牌留在原位：對手秀過又回手的、占卜或看牌庫頂看到的、知道放到牌庫底的。
3. 套用候選，之後雙方所有決定都交給 Forge AI，打到結束。

發牌的種子由（任務的 `seed`、那一題的 `obs`、第幾次）算出來，跟候選、平行數、執行順序、資料夾位置無關。所以：

- 同一題的所有候選，第 k 次用的是同一副發牌，可以逐次配對比較；
- 換 `seed` 是全新的發牌，可以用來重測挑出來的答案；
- 加大 `deals` 只是往後多打幾次，前面的不變。

### 發牌的限制

- 從「雙方牌表扣掉看得到的牌」平均隨機發，沒有考慮對手到目前為止的打法透露的訊息（例如有空地卻沒反擊，手上多半沒有反擊咒語）。
- 有些情況記不準，會寫在那一題的 `warnings`：

| `warnings` | 意思 |
|---|---|
| `opponent_face_down_kept`、`own_face_down_kept` | 場上或放逐區有出牌方看不到正面的牌，沒有重發，還是原局那一張 |
| `opponent_face_down_returned` | 對手有一張面朝下的牌回到手牌或牌庫過，當成不知道的牌重發 |
| `opponent_returned_known_card` | 對手把出牌方知道的一張手牌放回牌庫，出牌方不一定知道放的是哪張，當成不知道 |

`kept` 列出留在原位的牌（座位、區域、位置、卡名），可以抽查。

## 結果

```
results/branch-try/
  branch.json       設定、執行環境、每一局的檢查、每一題的狀態、耗時（deckanvil-branch/1）
  playouts.jsonl    每次一行（deckanvil-playout/1）
  decks/            重打用的 .dck（從當時的牌表副本產生）
  forge-1.txt…      每個 Forge 行程的輸出，出問題時看
```

`playouts.jsonl` 的一行：

```jsonc
{"schema": "deckanvil-playout/1", "question": "q1", "candidate": "bolt-face", "deal": 0,
 "seed": 5259389454795527,     // 這次發牌的種子
 "status": "ok", "reason": null,
 "winner": 0, "won": true,     // 贏的座位（平手是 null）；won 是出牌方有沒有贏
 "deal_id": "1f3c9a…",         // 發牌結果的代號，一樣就是同一副發牌
 "turns": 11, "end": "AllOpponentsLost", "losses": [null, "LifeReachedZero"], "life": [7, -1],
 "ms": 1350, "replay_ms": 120} // 這一次總共幾毫秒、其中重打前半局幾毫秒
```

算勝率時只用 `status` 是 `ok` 的：

| `status` | 意思 |
|---|---|
| `ok` | 打完了。勝負用兩種方法核對過：Forge 的對局結果，和每位玩家的落敗標記（生命、中毒、牌庫） |
| `winner_mismatch` | 兩種方法對不起來，不要用 |
| `illegal` | 引擎不接受這個候選（不合法、付不起），`reason` 是引擎的說明 |
| `not_played` | 引擎接受了，但實際沒有打出來 |
| `timeout` | 超過 `timeout` 秒 |
| `diverged` | 重打時跟紀錄不一樣 |
| `error`、`crashed` | Forge 出錯；行程當掉會重開再試一次，再當掉才記下來 |

`branch.json` 的 `questions` 每題有 `status`：`ok` 或 `unusable`。`unusable` 的沒有打，`reason` 是：

| `reason` | 意思 |
|---|---|
| `no_record` | 那一局沒有訓練檔（`game-XXX.pilot.jsonl.gz`）、沒有種子或讀不到 |
| `not_found` | 那個座位沒有這個 `id` |
| `unsupported_kind` | 不是出牌的決策（攻擊、阻擋等，第一版不支援） |
| `stack_not_empty` | 堆疊上有東西（第一版不支援） |
| `not_replayable` | 重打到這一題之前，就已經跟紀錄不一樣（例如那一局是舊版 DeckAnvil 錄的）。駕駛第 4 版 prompt 以前（沒有 `mana_sources`）錄的局都是這樣，要用當時的版本重打 |
| `bad_deck` | 當時的牌表讀不到，或這個版本的 Forge 沒有那些牌 |

`games` 是每一局照紀錄打完整局的檢查：`status` 是 `ok` 或 `diverged`，`at` 是從第幾筆決策開始不同（在那之前的題目仍然可以用），`same_result` 是勝負和回合數跟原局一不一樣。

`timing` 每跑一次加一筆：打了幾次、平行幾個、總共幾秒、平均每次幾秒。

## 中斷與續跑

每打完一次就寫一行。中斷（Ctrl+C、關掉程式、當機）後再執行同一個任務，只補沒打過的，檢查過的局也不再檢查。

- 可以增加題目、候選、`deals`，`parallel` 隨便改。
- `seed`、`timeout`、候選的內容、那一題的紀錄、Forge 或 DeckAnvil 的 Java 程式改過就拒絕，請換一個 `out`。
- 失敗的也算打過，不會自動重打。要重打就先刪掉 `playouts.jsonl` 裡的那幾行。

全部打完後會照題目、候選、第幾次排序。除了 `ms`、`replay_ms`，內容跟平行數無關。

## 跟一般對局不同的地方

- Forge AI 每次思考原本最多 5 秒，電腦忙的時候會提早收手，同樣的輸入就可能選得不一樣。分支重跑把它放寬到 `timeout`，換來可以重現。
- 對局不會寫成回放，網頁的結果列表也看不到。

## 速度

2026-12-14 在 Windows 這台電腦上測，平行 4 個，10 局、每局 3～4 題、每個候選 4 次：平均每次 0.59 秒（當時電腦上還有另一個 Forge 在跑）。Air Nomad 互打最慢，平均約 1.05 秒。每個 Forge 行程上限 3 GB 記憶體，啟動約 10 秒，之後一直重複使用。
