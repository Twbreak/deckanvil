# 開局前的小抄 `deckanvil cheatsheet`

駕駛模型自己看牌表、提出這副牌的組合技，每一條都要由同一個模型在 Forge 裡自己打成一次，通過的才寫進小抄。

- **模型自己寫**：提案和試打用同一個駕駛設定，沒有別的模型幫忙。
- **Forge 是裁判**：試打用 [combo-check.md](combo-check.md) 的試打台。小抄上的「打法」和「結果」是 Forge 看到的，不是模型說的。
- **第一版只放組合技**：贏法、調度標準、留牌建議都不放。

小抄還沒有接進對局的 prompt（下一階段）；這個指令目前只負責產生和存檔。

## 怎麼跑

```powershell
uv run deckanvil cheatsheet decks/my-deck.txt --pilot profile:abc12345
```

| 參數 | 說明 |
|---|---|
| `--pilot` | 必填：`profile:<網頁設定的 id>` 或駕駛設定 JSON 檔。後端要是本機模型（Ollama）、OpenAI 相容伺服器或 Claude API |
| `--max-combos` | 最多提幾條，預設 5 |
| `--out` | 結果資料夾，預設 `results/cheatsheet-<牌表檔名>-<駕駛名稱>` |
| `--xmx`、`--javac`、`--forge-dir`、`--user-dir`、`--java`、`--no-lazy-cards` | 跟其他對局指令一樣 |

寫得出小抄（包含空的）回傳 0；模型沒有回應或回的不是 JSON 回傳 1；牌表或參數有錯回傳 2。

## 流程

1. **提案**：把主牌的資料（Forge 的名稱、張數、費用、類別、規則敘述，跟正式對局開局時給的一樣）給模型，請它列出「一個回合內打得出來」的組合。每一條寫起始條件（手上、場上、墳墓場各要哪些牌，地也要寫）、一句話的打法、宣稱的結果。回答讀不出來（不是 JSON、被截斷）就附上錯在哪再問一次（被截斷的那次要它寫短一點），兩次都不行才放棄。三種後端都用 JSON schema 限制輸出格式：Ollama 用 `format`，OpenAI 相容伺服器用 `response_format`，Claude 用 `output_config.format`；後兩種是嚴格模式，用不到的欄位填 null。
2. **靜態檢查**（不開 Forge）：牌在不在牌表裡、用的張數有沒有超過牌表、手牌最多 7 張、場上最多 10 張、宣稱的結果是不是查得出來的種類。場上可以放這副牌做得出來的衍生物（從卡片腳本的 `TokenScript$` 找，列在牌表後面給模型看；調查的線索這類關鍵字做的不會列）。牌名之間夾的中文、日文字會拿掉再看，拼錯的牌名不猜。
3. **試打**：擺出起始條件，對手空場，同一個模型當駕駛打我方這一個回合，「打法」那句話放在它的筆記裡。Forge 的盤面達到宣稱的結果才算通過。
4. **重寫一次**：沒過的（靜態檢查或試打）連同原因、它實際打的動作、打完時手上剩什麼和還有幾塊地沒用，一起回給模型，重寫一次，再檢查、再試打。還是沒過就丟掉。
5. **小抄**：通過的每一條寫成「需要、打法、結果」，打法是試打時 Forge 接受的動作，結果是 Forge 看到的數字。

**長度跟著模型走**：試打時就知道這個模型的打牌指示放得下多少（見 [agent-pilot.md](agent-pilot.md) 8.3 節）。放得下就寫每一步（`full`）；放不下改用提案時的一句話打法（`short`）；還是放不下就從後面整條拿掉、註明少了幾條（`cut`）。要給 context 比較大的模型用，拿 `cheatsheet.json` 的 `full_text`。

**Forge 代選的決定放行並註明**（2026-12-23 決定）：有少數選擇駕駛在正式對局也不能選，由 Forge AI 決定（占卜、觸發的目標現在都由駕駛選）。試打時遇到不算沒通過，那一條多一行「註：試打時…是遊戲引擎替你決定的，正式對局也一樣，結果可能因此不同」。小抄的意思是「在正式對局的條件下做得到」。駕駛自己的答案被退回或沒答，還是算沒通過。

宣稱的結果可以用的種類：`opp_life_lost`、`life_gained`、`opp_library_lost`、`win`、`on_battlefield`、`power`、`counters`（定義見 [combo-check.md](combo-check.md)），只能看自己這邊。

## 結果

`cheatsheet.txt` 是給駕駛看的文字；沒有通過的組合時是空的。

`cheatsheet.json`（`deckanvil-cheatsheet/1`）：

| 欄位 | 內容 |
|---|---|
| `deck` | 牌組名稱、檔名、Forge 的牌表資料（`cards`） |
| `pilot`、`environment` | 駕駛設定、執行環境 |
| `combos` | 通過的：`name`、`start`（起始條件）、`how`（模型寫的打法）、`played`（Forge 接受的動作）、`claims`（含 `observed`）、`forge_chose`（Forge 代選了什麼）、`round`（第幾輪通過）、`decisions`、`seconds`、`record` |
| `rejected` | 沒過的每一次：`name`、`round`、`stage`（`static` 或 `trial`）、`reason`、`detail`、`proposal`（模型的原文）、`played`、`left`（打完時手上沒打出來的牌、沒用的地）、`record` |
| `text` | 小抄文字，跟 `cheatsheet.txt` 一樣 |
| `length`、`room`、`full_text` | 用了哪種寫法（`full`、`short`、`cut`）、這個模型的指示放得下多少 token、完整寫法的全文 |
| `system`、`asks` | 提案用的系統提示；每次問模型的問題、回答原文、用量、秒數 |

`asks.json` 是每次問模型的問題和回答原文，邊跑邊存，小抄寫不出來時也在。`trials/` 是每次試打的紀錄（跟訓練檔同格式，含模型的思考），`forge.log` 是 Forge 的輸出。

## 限制

- 試打台的限制都適用：只打一個回合、對手空場不做事、無限迴圈不會判（見 [combo-check.md](combo-check.md)）。
- **通過只代表「空場時做得到」**，不代表值得做。小抄上有的組合不一定是這副牌最好的打法。
- **結果看模型**：小模型可能一條都提不出來或打不成，小抄就是空的。
- 沒有檢查「每張牌都必要」：宣稱的結果只靠其中一張牌就達到的也會通過。
- 只看主牌，不看備牌。
- 提案是模型的一次回答，沒有固定亂數種子，重跑會得到不同的小抄。

## 驗收（2026-12-23，Forge 2.0.16，gemma4:26b）

用 `decks/example-mono-red.txt` 跑一次：流程跑完（提案 3 條、重寫 3 條、6 次試打，共 811 秒），**通過 0 條，小抄是空的**。

| 沒過的原因 | 次數 | 說明 |
|---|---|---|
| 宣稱的結果沒發生 | 3 | 模型算錯（傳紀第二章當回合不會發生、法術力不夠、少打一張牌） |
| Forge AI 代選 | 2 | 一次是 Play with Fire 的占卜（組合本身成立），一次是可選的觸發 |
| 駕駛沒答 | 1 | Ollama 回 500（token repeat limit） |

這一次 Forge 代選還算沒通過；之後改成放行並註明（見上面的流程）。

改完之後同一副牌、同一個模型再跑（577 秒）：提案 2 條、重寫 2 條，**通過 1 條**：

```
1. Prowess Burst
   需要：手上 Monastery Swiftspear、Play with Fire、Lightning Strike；場上 Mountain×4
   打法：Monastery Swiftspear → Play with Fire → 對手（opp，生命 20） → Lightning Strike → 對手（opp，生命 18） → 攻擊：Monastery Swiftspear→p1
   結果：對手少 8 點生命、Monastery Swiftspear 的力量到 3
   註：試打時占卜是遊戲引擎替你決定的，正式對局也一樣，結果可能因此不同
```

沒過的兩次：一條法術力不夠（宣稱 8 點，實際 5 點），一條場上寫了不存在的牌名。中間還有兩次跑不出結果，因此補了三件事：提案用 JSON schema 限制格式並放寬輸出上限（思考用掉上限，答案被截斷）、回答讀不出來再問一次、宣稱裡用不到的欄位不算錯。

只跑過這一個模型、這一副牌，每次提案都不一樣；小抄對勝率有沒有幫助還沒有測。
