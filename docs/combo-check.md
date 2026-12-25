# 組合技試打 `deckanvil combo-check`

擺一個指定的盤面，讓駕駛在 Forge 裡把組合技打出來，再由 Forge 的盤面檢查宣稱的結果有沒有發生。

- **Forge 是裁判**：駕駛只能從 Forge 列的合法動作裡選；結果只看盤面，不看駕駛怎麼說。
- **沒有人代選**：Forge AI 替駕駛做了任何選擇，這次試打就算「步驟不完整」，不算通過。任務檔寫 `"strict": false` 時放行，選了什麼記在結果裡。
- **駕駛可以換**：照任務檔寫好的步驟打（`--pilot script`），或交給 LLM 駕駛示範，跟正式對局用同一套決策流程和 prompt。

用途：確認一個固定盤面的打法真的打得出來。開局前的小抄（[cheatsheet.md](cheatsheet.md)）用同一個試打台驗證牌和牌的串聯；這裡也是 [training-interface.md](training-interface.md) C2「組合技驗證」的第一步。

## 怎麼跑

```powershell
uv run deckanvil combo-check jobs/combo-try.json
uv run deckanvil combo-check jobs/combo-try.json --pilot profile:abc12345
```

| 參數 | 說明 |
|---|---|
| `--pilot` | `script`（預設，照每個組合技的 `steps`）、`profile:<網頁設定的 id>`，或駕駛設定 JSON 檔（跟 `deckanvil eval` 一樣） |
| `--out` | 結果資料夾，預設 `results/combo-<任務檔名>` |
| `--xmx`、`--javac`、`--forge-dir`、`--user-dir`、`--java`、`--no-lazy-cards` | 跟其他對局指令一樣 |

全部通過回傳 0，有沒通過的回傳 1，任務檔有錯回傳 2。指令在 DeckAnvil 的資料夾執行，相對路徑從執行的資料夾算。

Python 用法：

```python
from pathlib import Path
from deckanvil import combo
from deckanvil.forge import ForgeEnv

anvil = Path("D:/code/mtg-test")
job = combo.load_job(Path("jobs/combo-try.json"))
state = combo.check_combos(job, ForgeEnv(anvil / "forge", anvil / "forge-user"),
                           lambda c: combo.ScriptBackend(c.steps), cache_dir=anvil / "data/cache")
```

`make_backend` 每個組合技呼叫一次，回傳任何 `pilot.backends.Backend`。只試打一個、自己管 Forge 行程時用 `combo.open_runner` 加 `combo.run_trial`。

## 任務檔（`deckanvil-combo-job/1`）

```jsonc
{
  "schema": "deckanvil-combo-job/1",
  "deck": "decks/my-deck.txt",   // 選填：駕駛看到的牌表（跟正式對局一樣寫在系統提示裡）。沒寫就是盤面上我方的牌
  "max_decisions": 60,           // 選填：每個組合技最多問駕駛幾題，預設 60
  "strict": true,                // 選填：Forge AI 替駕駛做了選擇就算沒通過（預設）。false 時放行，記在結果的 forge_chose
  "out": "results/combo-try",    // 選填
  "combos": [
    {
      "name": "growth-attack",
      "me": {"hand": ["Giant Growth"], "battlefield": ["Forest", "Grizzly Bears"]},
      "opp": {"life": 20},        // 選填，預設空場、20 點生命
      "claims": [{"type": "opp_life_lost", "at_least": 5}],
      "goal": "示範：Giant Growth 加攻擊",   // 選填：放進駕駛的筆記，每一題都看得到
      "steps": [                  // --pilot script 才需要
        {"play": "Giant Growth", "targets": ["Grizzly Bears"]},
        {"attack": ["Grizzly Bears"]}
      ]
    }
  ]
}
```

**盤面**（`me`、`opp`）：`life`、`battlefield`、`hand`、`graveyard`、`exile`、`library`，沒寫的是空的（牌庫預設 10 張 Plains）。擺盤面時牌進場會問的（例如 Blood Crypt 要不要付 2 點生命）不問駕駛：可以不要的都不要，生命和橫置照盤面寫的；一定要選的（例如選顏色）由 Forge AI 選。從我方第 3 回合的第一主階段開始，場上的牌沒有召喚失調。牌名後面可以接 Forge 的標記（`|Tapped`、`|SummonSick`、`|Counters:LOYALTY=3`…，見 [rules-scenarios.md](rules-scenarios.md)）。戰場上的衍生物寫 `T:腳本名稱`，腳本在 Forge 的 `res/tokenscripts/`，例如 `T:c_a_treasure_sac` 是寶藏；在 `claims` 和 `steps` 裡用它在 Forge 的名稱（`Treasure Token`）。

**宣稱的結果**（`claims`）：每一項從盤面算出一個數字，至少要 `at_least`（預設 1）。回合中任何一刻達到就算，所以「這回合力量變成 5」也查得到。

| `type` | 算什麼 | 其他欄位 |
|---|---|---|
| `opp_life_lost` | 對手比開始時少幾點生命 | |
| `life_gained` | 自己比開始時多幾點生命 | |
| `opp_library_lost` | 對手的牌庫比開始時少幾張 | |
| `win` | 這個回合內贏了 | |
| `on_battlefield` | 戰場上有幾張這個名稱的牌（衍生物也算） | `name`，`side`（`me` 或 `opp`，預設 `me`） |
| `left_battlefield` | 這個名稱的牌比開始時少幾張 | `name`，`side` |
| `power` | 這個名稱的生物最大的力量 | `name`，`side` |
| `counters` | 這個名稱的牌上最多有幾個這種指示物 | `name`，`counter`（Forge 的指示物名稱），`side` |

**步驟**（`steps`）：輪到下一步能做的時候就做，還不能做就讓過（例如等堆疊結算）。

| 寫法 | 說明 |
|---|---|
| `{"play": 牌名}` | 上地、施放或起動。有目標、模式、X 時加 `targets`、`modes`、`x`；同一張牌有好幾種打法時用 `text`（正規表達式）指定 |
| `play` 加 `"optional": "Bargain"` | 有可選費用的牌要付哪一種（正規表達式，比對動作的文字和費用）。沒寫就是不付。法術力由腳本自動付，不用寫 |
| `play` 加 `"choose": ["Grizzly Bears", "yes"]` | 依序回答之後跳出來的題目：付費或效果選哪張牌、要不要用可選的觸發（`yes`、`no`）、付幾次（`"2"`）、選項的開頭文字、觸發的目標（寫法同 `targets`；有模式時寫 `{"modes": [0], "targets": ["opp"]}`）。答案被退回、同一題再問一次時，照同一項再答，不會往下跳。一題要選好幾個時寫陣列。占卜、排序、戰鬥傷害分配腳本還不會答 |
| `{"attack": [生物名稱…]}` | 宣告攻擊時讓這些生物攻擊對手 |

`targets` 每組一項：`me`、`opp`、牌名（先找自己的戰場，再找對手的）、`me:牌名`、`opp:牌名`，同名的第二張寫 `牌名#2`；一組有好幾個目標寫陣列，分配點數寫 `{名稱: 點數}`。

## 結果

`combo.json`（`deckanvil-combo/1`）：任務檔副本（`job`）、駕駛設定（`pilot`）、執行環境（`environment`）、`passed`、`total`，以及每個組合技一項（`combos`）：

| 欄位 | 內容 |
|---|---|
| `status`、`reason`、`detail` | `pass` 或 `fail`；沒通過時的原因代號和給人看的說明 |
| `claims` | 每個宣稱加上 `observed`（Forge 看到的數字，回合中最大的）和 `ok` |
| `forge_chose` | Forge AI 替駕駛做的選擇：`method`（Forge 的方法名稱；觸發式異能的目標是 `triggerTargets`）和 `result` |
| `decisions`、`seconds` | 問了駕駛幾題、花了幾秒 |
| `steps` | 每一題：`seat`、`auto`（不用問駕駛的：對手、只能讓過的時點）、`kind`、`phase`、`choice`、`reason`、`status`（Forge 的判定）、`error`、`seconds`、`board`（那一題之後的盤面） |
| `record` | `trials/` 底下那次試打的紀錄檔名 |

`trials/trial-NNN.pilot.jsonl.gz` 跟對局的訓練檔同一個格式（`deckanvil-pilot/1`，用 `pilot.records.read_game` 讀）：每一題的請求原文、決策前的筆記、模型的原始回應（含思考）、答案、Forge 的判定。`start` 多一個 `trial`（組合技名稱和 `goal`）。`forge.log` 是 Forge 的輸出。

沒通過的原因：

| `reason` | 意思 |
|---|---|
| `claims` | 打完了，但宣稱的結果沒有發生 |
| `incomplete` | 步驟不完整：Forge AI 替駕駛做了選擇（例如觸發式異能的目標、占卜）。`strict` 是 false 時不會有 |
| `rejected` | 同一題的答案被 Forge 退回兩次 |
| `delegated` | 駕駛沒有答（後端出錯、逾時、回答格式不對） |
| `too_long` | 問了 `max_decisions` 題還沒打完 |
| `script` | 還有步驟沒有機會做（例如法術力不夠） |
| `setup` | 盤面擺不出來：Forge 沒有這張牌、寫法不對，或一擺上去就離場（例如防禦力 0） |
| `error` | Forge 中途沒回應、行程結束或出錯，這一個沒有結果。跟組合技成不成立無關，可以重跑 |

每打完一個組合技就寫一次 `combo.json`，中途停下來時前面的結果都在（`total` 是任務檔的總數，`combos` 只有打過的）。Forge 沒回應或行程結束時，正在打的那一個記成 `error`（`steps` 只有打到那裡、問過駕駛的題目，沒有 `trials/` 紀錄），關掉重開 Forge 後接著打下一個，不重試同一個。重開失敗一次就不再試，剩下的全部記成 `error`。一開始就開不起來時直接報錯，回傳 1。`forge.log` 接著寫，重開前的輸出留著。

## 限制

- **只打我方這一個回合。** 輪到對手的回合就停；要跨回合的組合技驗不了。
- **只證明「做得到」。** 不證明值得做，也不管對手有反制或擋牌時還成不成立。對手不會做任何事，也不阻擋。
- **標準是 Forge。** Forge 的牌有 bug 時會照 Forge 的行為判定；正式對局也在同一個 Forge 裡打。
- **靠 Forge AI 代選的組合技過不了。** 觸發的目標、占卜、搜尋牌庫這些現在都由駕駛選；還沒接管的少數選擇（見 [agent-pilot.md](agent-pilot.md)）只要真的有得選，就是 `incomplete`。
  - 法術力怎麼付由駕駛寫明細（`pay`），寫錯付不了時 Forge 退回，步驟的 `error` 有原因。少數寫法特別的費用（總和、同名、隨機）還是 Forge AI 選，而且攔不到。
- **無限迴圈還不會判。** 會停在 `max_decisions`，是 `too_long`。C2 的迴圈檢查（每圈回到同一個盤面）還沒做。
- LLM 駕駛照它自己的停點問（跟正式對局一樣）；`script` 每次拿到優先權都問。
- 會把 Forge 偏好設定裡的「只載入用到的卡片腳本」改成這次需要的值，跟其他對局指令一樣。

## 驗收（Forge 2.0.16）

`tests/test_combo_forge.py` 用真的 Forge 跑 19 個已知的組合技，判定都正確：13 個成立（付款寫錯由引擎補正、進場會問要不要付生命的地、減費後的費用、閃電擊、Giant Growth 加攻擊、致命傷害、犧牲哥布林換法術力、場上的寶藏、協商、枯萎、可選的觸發、付兩次的觸發、觸發的目標），6 個不成立（不用可選的觸發、沒付協商、宣稱太多是 `claims`，法術力不夠是 `script`，觸發的目標沒寫是 `delegated`，不存在的牌是 `setup`）。
