# DeckAnvil：MTG 牌組驗證工具

用兩種方式驗證自己組的牌組，都不需要 LLM：

1. **抽牌模擬（goldfish）**：不需要對手，幾秒內跑幾萬局。可以看調度率、上地、顏色到位率、法術力曲線，以及組合技湊齊的機率。
2. **Forge AI 批次對打**：讓開源引擎 [Forge](https://github.com/Card-Forge/forge) 的內建 AI 用你的牌組自己對打幾百局，統計對每副對手的勝率。規則由 Forge 處理，結果一定合法。

**名稱由來**：Anvil 是鐵砧。Forge 是鍛造爐，牌組就是放在鐵砧上的鐵塊：交給 Forge 反覆敲打幾百、幾千局，把弱點敲出來再修改。專案原本叫 mtgsim，因為 GitHub 上已經有好幾個同名專案，2026 年 12 月改成 DeckAnvil。

## 安裝

需要 [uv](https://docs.astral.sh/uv/)；要跑 Forge 對打的話，另外需要 Java 17 以上。

```powershell
uv sync
```

## 牌組檔

標準格式是 Arena 匯出格式，存成 `.txt`。段落之間空一行，卡名後面不寫系列代碼：

```
About
Name $20 Mono-Blue Towns

Deck
4 PuPu UFO
9 Island
...

Sideboard
4 Annul
...
```

另外也讀得懂 Forge `.dck` 和 MTGO 牌表。Forge 需要的 `.dck` 由 `forge-sim` 自動轉換，不用自己準備。

- `decks/`：所有牌組都放這裡，自己的和對手的（例如目前環境的主流牌組）都一樣。對打時雙方各自從這裡挑。

卡牌資料從 Scryfall 下載，存在 `data/cache/cards.json`，同一張牌只會下載一次。

> 純文字牌表如果沒有段落標題，空行之後會被當成備牌。建議加上 `Deck`／`Sideboard` 標題。

把 Arena 或純文字牌表轉成 Forge 格式：

```powershell
uv run deckanvil convert decks/my-deck.txt
```

## 抽牌模擬

```powershell
uv run deckanvil goldfish decks/example-mono-red.txt
```

網頁上也可以跑：「牌組」頁點進一副牌，切到「抽牌模擬」分頁（見下面「視覺化」）。

| 參數 | 說明 |
|---|---|
| `-n 20000` | 模擬局數。2 萬局的誤差大約 ±0.7% |
| `--turns 7` | 模擬到第幾回合 |
| `--on both` | `play`（先手）、`draw`（後手）或 `both`（兩者） |
| `--keep 2-5` | 7 張起手要留的地數範圍；6 張時上限自動減 1，5 張一律留 |
| `--need "A+B\|C"` | 到第幾回合湊齊特定牌：`+` 分隔每一組，`\|` 表示任一張都可以；可以重複指定 |
| `--seed 1` | 固定亂數種子，結果可以重現 |

範例：檢查組合技第幾回合能湊齊。

```powershell
uv run deckanvil goldfish decks/combo.dck --need "Thassa's Oracle+Demonic Consultation|Tainted Pact"
```

### 輸出怎麼看

- **調度**：留 7／6／5 張手牌的比例，以及調度前起手 7 張的地數分布。
- **上地**：第 t 回合場上有 t 張地的機率。「卡地」是第 4 回合只有 2 張地以下；「爆地」是第 6 回合手上卡著 2 張以上用不到的地。
- **法術力使用**：每回合平均用掉多少法術力、有沒有施放咒語、法術力有沒有用光。「前 4 回合累計」可以當作快攻牌組的速度指標。
- **顏色到位率**：在地數足夠的前提下，第 MV 回合只靠地能不能付出這張牌的顏色，算法和 Frank Karsten 的分析相同。低於 90% 會標 `!`，代表該補這個顏色的來源。
- **湊齊條件**：到第 t 回合為止（含起手）已經抓到指定牌的累計機率。

### 簡化假設

抽牌模擬只管抽牌和法術力，不打牌。看結果時要記得以下簡化：

- 地都不橫置進場。擷取地這類不直接產法術力的地，當作能產牌組裡的任何顏色。
- 地只算「{T}: Add …」免費產的顏色。Capital City 這種要多付 {1} 才能轉成任意顏色的過濾地，只算無色來源。
- 額外放地的效果（例如 PuPu UFO 從手上放地）沒有模擬。
- 不模擬抽牌咒語、尋找、儀式。X 當作 0；非瑞克西亞法術力當作付生命。
- 法術力生物和法術力神器只認「{T}: Add …」這種可以重複使用的異能，而且施放後下一回合才算進可用法術力。
- 每回合用「法術力值高的先放」的貪婪法施放，不保證是最佳組合。
- 背面是地的模組化雙面牌：手上沒有其他地、而且場上地少於 4 張時，才翻成地使用。
- 指揮官牌組（有 `[Commander]` 段落）第一次調度免費，指揮官每回合都可以從指揮區施放。

## Forge 批次對打

### 安裝 Forge

```powershell
uv run deckanvil forge-update
```

會從 [Forge Releases](https://github.com/Card-Forge/forge/releases) 下載最新的正式版（約 290 MB），解壓縮到專案內的 `forge/`，並寫好 `forge/forge.profile.properties`，讓 Forge 的牌組和設定存在專案內的 `forge-user/`，不會寫到 `%APPDATA%`。專案資料夾改名或搬家後不用重新設定，每次啟動 Forge 前會自動把路徑改對。裝好之前會先跑一遍檢查（見下面「升級 Forge」），沒通過就不會裝上去。

也可以自己下載 `forge-installer-<版本>.tar.bz2` 解壓縮到 `forge/`，再執行 `uv run deckanvil forge-setup` 寫設定檔。

### 跑對打

```powershell
uv run deckanvil forge-sim decks/example-mono-red.txt -n 200
```

你只需要提供 Arena 格式的 `.txt`。每次執行時，程式會自動做以下幾件事：

1. 用 Scryfall 把卡名轉成 Forge 用的名稱，寫成 `.dck` 存到 `forge-user/decks/constructed/`。
2. 對照 Forge 的卡牌資料庫檢查每張牌：
   - Forge 沒有的牌會直接報錯，不會開始跑。
   - Forge 標記為 AI 不會用（`AI:RemoveDeck:All`）的牌會列出警告。

速度參考：開 4 個 Forge 同時跑，每分鐘大約 55 局，1,000 局約 20 分鐘。

| 參數 | 說明 |
|---|---|
| `--vs` | 對手牌組，可以給檔案或資料夾；不給就是 `decks/` 裡其他所有牌組（不含這次要測的） |
| `-n 100` | 每組對局跑幾局 |
| `--parallel 3` | 同時跑幾個 Forge，每個約吃 1～3 GB 記憶體 |
| `--chunk 25` | 每個 Forge 行程跑幾局。每開一次 Forge 約要 2 秒（完整載入卡片腳本時約 11 秒） |
| `--format Constructed` | Forge 賽制，例如 `Constructed`、`Commander` |
| `--quiet` | 只留勝負結果，不保留完整對局紀錄 |
| `--no-lazy-cards` | 每次都完整載入全部卡片腳本（見下面「Forge 啟動加速」）。所有開 Forge 的指令都有這個參數 |

結果存在 `results/forge-<時間>/`：

- `summary.csv`、`summary.json`：每組對局的勝、敗、平、勝率，以及 95% 信賴區間
- `logs/`：Forge 的完整對局紀錄，可以拿來分析輸的那幾局是怎麼輸的

### Forge 啟動加速（只載入用到的卡片腳本）

Forge 預設每次啟動都把三萬多個卡片腳本全部解析一遍，光這一步就要約 9 秒。DeckAnvil 會打開 Forge 內建的「延遲載入卡片腳本」設定（`LOAD_CARD_SCRIPTS_LAZILY`），改成用到哪張才讀哪張：

| | 開打前要等多久 |
|---|---|
| 完整載入 | 約 11 秒 |
| 只載入用到的牌（預設） | 約 2 秒 |

（Ryzen 5 5600X、沒有其他對局在跑時量的。）每局本身的速度不變，所以受益最大的是短的跑法：網頁上打幾局、LLM 駕駛、`forge-check`，以及 `forge-sim` 每批 25 局重開一次 Forge。網頁對打幾百局時每個 Forge 只開一次，差別就不明顯。

例外：只載入用到的牌時，Forge 是從版本資料（`forge/res/editions/`）找卡名，沒有列在任何版本裡的牌會找不到。Forge 2.0.16 裡有 19 張，多半是 Arena 限定的 Alchemy 平衡版（`A-` 開頭）和新手牌組的牌。Forge 找不到時不會停下來，而是把那張牌從牌組拿掉繼續打，結果就不準了，所以 DeckAnvil 有兩道防線：

1. 每次開 Forge 前先檢查這次用到的牌組，有這種牌就那一次改回完整載入，並印出是哪幾張。
2. 打完掃 Forge 的輸出，看到「找不到這張牌」就警告這批結果不能信（`forge-sim` 印在終端機，網頁對打附在完成訊息後面）；`forge-check` 遇到會直接判定失敗。

這個設定寫在 `forge-user/preferences/forge.preferences`，DeckAnvil 每次開 Forge 前都會重寫這一行，其他設定不動。用同一個 `forge-user` 開 Forge 介面時也會套用。想一律完整載入就加 `--no-lazy-cards`（`uv run deckanvil viewer --no-lazy-cards` 讓網頁對打也完整載入）。

### 卡牌資料從哪來、怎麼保持最新

這個工具用到兩份卡牌資料，各自獨立：

| 用途 | 來源 | 更新方式 |
|---|---|---|
| Forge 對打（規則怎麼執行） | Forge 開發者為每張牌手寫的規則腳本，放在 `forge/res/cardsfolder/cardsfolder.zip`，隨 Forge 版本發布；自己寫的放在 `forge-user/custom/cards/` | `deckanvil forge-update`（見下面） |
| 抽牌模擬、卡名轉換 | Scryfall API，快取在 `data/cache/cards.json` | 遇到新牌會自動下載；想重抓全部就刪掉這個檔 |

### 升級 Forge

```powershell
uv run deckanvil forge-update          # 升級到最新正式版
uv run deckanvil forge-update --check  # 只查有沒有新版，不下載
uv run deckanvil forge-update --dev    # 開發人員模式：改裝每日快照
uv run deckanvil forge-update --rollback  # 換回上一版
```

- **正式版**（預設）：大約每 6～8 週一版，最穩定。
- **每日快照**（`--dev`，開發人員模式）：每天自動建置，新系列的牌最早出現在這裡，但比較不穩定。裝了快照之後，不加參數的 `forge-update` 不會自動換回正式版（快照通常比較新）；要換回正式版請加 `--force`。

升級的流程：

1. 下載新版，解壓縮到 `forge/` 旁邊的 `forge.staging/`。原本的 `forge/` 這時候完全沒動。
2. 對新版跑一遍 `forge-check` 的檢查（見下面），**全部通過才換上去**。沒通過就保持舊版，並寫一份報告說明壞在哪裡。
3. 舊版改名成 `forge.previous/` 留一份，有問題可以用 `--rollback` 換回去（再執行一次就換回來）。
4. 最後列出新版多了幾張牌，以及 `decks/` 裡的牌組有哪些牌原本 Forge 沒有、現在可以用了。

升級後不需要其他動作：牌組和設定存在 `forge-user/`，升級不會動到；卡牌索引、對打錄製器依 Forge 版本分開快取（每日快照的 jar 每天同名，所以看的是檔案內容的指紋，不只是檔名），換版本後會自動重建。

如果 Forge 正在跑（對打頁的對局、`forge-sim`），資料夾會被鎖住、沒辦法換上去，等它結束再執行一次就好，下載的檔案會留著不用重抓。

### 檢查 Forge 還能不能用（forge-check）

```powershell
uv run deckanvil forge-check          # 完整檢查，約一兩分鐘
uv run deckanvil forge-check --quick  # 不試打，幾秒就好
```

`forge-update` 換上新版之前會自動跑同樣的檢查；平常懷疑哪裡怪怪的也可以自己跑。每一步都是實際跑一次，不是看版本號猜：

| 步驟 | 檢查什麼 | 壞掉影響 |
|---|---|---|
| Forge 安裝與設定檔 | jar 在不在、`forge.profile.properties` 有沒有指到 `forge-user/` | 全部 |
| Java／JDK | Java 17 以上；有沒有 `javac` | 全部；沒有 `javac` 時錄製器和 LLM 駕駛不能用 |
| 卡牌索引 | 讀得到多少張卡片腳本（含自己寫的） | 牌組檢查 |
| 編譯錄製器與 LLM 駕駛 | `tools/forge-events`、`tools/agent-pilot`、`tools/human-play` 用新版 Forge 編譯得過 | 網頁對打、自己打、回放、LLM 駕駛 |
| Forge sim 試打一局＋解析 log | `forge-sim` 的路徑，以及 `forgelog.py` 讀不讀得懂新版的 log | `forge-sim`、對局分析 |
| 錄製器試打一局 | 錄得到回放、轉得出文字 log | 網頁對打、回放、分析 |
| LLM 駕駛流程試打一局 | 不呼叫 LLM、全部交給 Forge AI，測 Java 控制器和 Python 之間的通訊 | LLM 駕駛 |
| 店家賽 LLM 座位試打一場 | 店家賽的 Forge 行程打一場三戰兩勝、開換備牌，LLM 座位（不呼叫 LLM）每一局都要經過 bridge | 店家賽的 LLM 參賽者 |

每次都會在 `data/forge-check/` 寫一份報告（Markdown 和 JSON，失敗的檔名結尾是 `-FAILED`），內容有 Forge 版本、Java 版本、每一步的結果，失敗時附上錯誤輸出，以及**該找誰修**：

- **這台電腦的環境**（沒有 JDK、沒網路、檔案被鎖住）：照錯誤訊息修好再跑一次。
- **Forge 本身**（Forge sim 打不完一局、卡片腳本不完整、Forge 找不到牌組裡的牌）：先換回上一版；如果是「找不到牌組裡的牌」，可以先加 `--no-lazy-cards` 再跑一次，能過就是只載入用到的卡片腳本出了問題；確定是 Forge 的問題就到 [Forge 的 Issues](https://github.com/Card-Forge/forge/issues) 回報，附上報告裡的錯誤輸出。每日快照本來就可能壞，也可以等明天的快照。
- **DeckAnvil**（Forge sim 正常，但錄製器、LLM 駕駛編譯不過或打不完、log 讀不懂）：新版 Forge 改了 DeckAnvil 用到的內部 API 或 log 格式。先換回上一版繼續用，把報告交給 Claude Code（或開發者）說「forge-check 失敗，請修」。

接真的 Forge 的自動化測試平常會跳過，要跑時指定 Forge 位置：

```powershell
$env:DECKANVIL_FORGE_DIR = "D:\code\mtg-test\forge"; uv run pytest tests/test_forge_integration.py -s
```

### 新牌還沒有腳本怎麼辦

新系列剛上市時，Forge 可能還沒實作全部的牌。`forge-sim` 和對打遇到 Forge 沒有的牌會直接報錯，可以照順序試：

1. **等正式版**，或用 `uv run deckanvil forge-update --dev` 改裝每日快照，新牌最早出現在這裡。
2. **自己寫卡片腳本**：放在 `forge-user/custom/cards/<卡名第一個字母>/<卡名>.txt`，Forge 會讀這個資料夾，牌組檢查也會把它當成「Forge 有」。放在 `forge-user/` 裡，升級 Forge 不會被刪掉。寫法見 Forge 的 [Creating a custom Card](https://github.com/Card-Forge/forge/wiki/Creating-a-custom-Card)，最快的方法是找一張機制相近的牌，從 `forge/res/cardsfolder/cardsfolder.zip` 裡複製它的腳本來改。Forge 引擎還不支援的新機制寫不出來，只能等 Forge 更新。
3. 之後升級 Forge 時，`forge-update` 會列出哪些自己寫的牌已經有官方版本，建議刪掉自己寫的（以官方版本為準）。

目前沒有自己寫卡片腳本，但這條路一直保留著：自己寫的牌不在 Forge 的版本資料裡，Forge 仍然一律完整載入它們，所以只載入用到的卡片腳本時也找得到。`tests/test_lazy_cards.py` 和 `tests/test_forge_update.py` 會持續測試自己寫的牌能不能被牌組檢查、對打和升級流程認得，哪天需要時直接放進 `forge-user/custom/cards/` 就能用。

### 怎麼看結果才準

- **測的是「牌組 + Forge AI 的駕駛能力」。** Forge AI 打快攻和中速還可以，打組合技和控制明顯偏弱，所以絕對勝率不要太當真。
- **看相對比較。** 同一組對手下比較 A 版和 B 版（例如 23 地對 24 地、換掉某張牌），AI 駕駛能力的偏差大部分會互相抵銷。
- **局數要夠。** 勝率在 50% 左右時，100 局的誤差大約 ±10%，400 局約 ±5%。要分辨兩個版本差 5% 勝率，每個版本大約要 1,500 局。
- **先檢查有沒有 AI 不會用的牌。** Forge 的卡片腳本會用 `AI:RemoveDeck` 標記 AI 打不好的牌，牌組裡有這類牌的話，結果要打折扣。

## 視覺化

本機網頁，可以貼上牌表、讓兩副牌組對打，再逐步回放每一局：

```powershell
uv run deckanvil viewer --forge-dir D:\code\mtg-test\forge --user-dir D:\code\mtg-test\forge-user
```

會自動開啟 <http://127.0.0.1:8765/>。加上 `--no-browser` 就不會自動開瀏覽器，`--port` 可以換連接埠。網頁有「結果」「對打」「店家賽」「牌組」「設定」五個分頁：

- **牌組**：先看到牌組庫，`decks/` 裡的牌組依分組列出，用代表牌當封面。上方可以搜尋牌組名稱或檔名。
  - **分組**：按「＋ 新增分組」建立後直接打名稱。把牌組卡片拖到分組裡就換組（收合的分組拖到標題列也可以），沒有分組的放在最後的「未分組」。滑鼠移到分組標題會出現「＋ 牌組」「改名」「↑ ↓」（調整順序）和「刪除分組」；刪除分組時裡面的牌組回到未分組，牌組檔案不會刪。分組只記在 `data/deck-groups.json`，不搬動 `decks/` 裡的檔案，所以 CLI 的路徑、對打頁記住的牌組和舊結果都不受影響。在檔案總管刪掉或改名的牌組不會出現在分組裡。
  - **看一副牌**：點牌組卡片進入，上方有分組選單（也可以在這裡換組）、「編輯」和「刪除」（移到資源回收筒）。下面分成「組成」和「抽牌模擬」兩個分頁。
  - **組成**：會用 Scryfall 和 Forge 卡牌索引檢查。檢查項目有：Scryfall 找不到的牌、Forge 沒有的牌，以及 Forge 標記 AI 不會用的牌。下方用卡圖列出牌組組成：依指揮官、生物、鵬洛客、瞬間・巫術、其他、地、備牌分組，標出張數和有問題的牌，旁邊有法術力曲線。
  - 代表牌（牌組卡片和「結果」頁卡片的封面）預設自動挑，也可以在組成圖的牌上按「設為代表牌」手動指定，按「改回自動」還原。手動指定依牌組名稱（About 段落的 Name）記在 `data/deck-covers.json`，不改牌表檔；用這副牌的舊結果也會換封面。牌表沒有 Name（例如 Arena 匯出的只有 Deck 段落）就依檔名記錄，改了檔名或另存新檔要重新指定；新增的牌組要先存檔才能指定。
  - **抽牌模擬**：跟 `deckanvil goldfish` 同一套計算（見上面「抽牌模擬」）。可以設定局數、模擬到第幾回合、先後手、起手留地範圍和湊齊條件（一行一個），按「開始模擬」，2 萬局先後手約幾秒。機率越高的格子底色越深，顏色到位率低於 90% 的牌標紅。模擬的是存好的牌表；設定所有牌組共用，湊齊條件跟著牌組記在瀏覽器裡。
  - **編輯**：按「編輯」才會出現牌表編輯區，右邊（窄視窗在下面）是組成圖，改完按「檢查」更新。「儲存修改」存回原本的檔案；「另存新牌組」原檔不動，另外存一個檔案（檔名先填好，放在同一個分組；牌表的 Name 沒改會提醒，不然結果頁分不出是哪一副）。有沒存的改動時，按「取消」「← 所有牌組」或關掉分頁都會先問。
  - **新增牌組**：按「＋ 新增牌組」（或分組標題的「＋ 牌組」），貼上牌表、選分組、按「儲存」存到 `decks/`。檔名沒填就用牌組名稱；同名的檔案已經存在會先問要不要覆蓋。
- **對打**：雙方牌組各用一張代表牌卡片表示，點一下開選牌視窗更換（`decks/` 裡的牌組兩邊都能選，跟牌組頁一樣依分組列出、可以搜尋；「⇄ 交換」對調雙方）。每一方選 Forge AI 或 LLM 駕駛，局數用常用按鈕或自己填，一次最多 50 局（有 LLM 駕駛時是 10 × 同時局數，最多 100 局，見下面的「LLM 同時跑幾局」），亂數種子在「進階」裡。每一局都會錄下來，結果存到 `results/replay-<時間>/`。
  - **自己打**：我方駕駛選「我自己」，按「開始對打」整頁就換成牌桌，由你打我方的牌，對手是 Forge AI，一次一局。綠框是現在能用的牌，橘框是可以選的目標，點牌就使用；下面一條寫著現在要你決定什麼。規則、付費、觸發都由 Forge 處理，對手的手牌和牌庫不會送到網頁。重新整理網頁可以接回去；「投降」算輸、會存成回放，「中止」不留紀錄。打完的回放和分析跟 AI 對打一樣存在 `results/`。
  - **大量對局**：在「設定 → 對打」打開「大量對局（進階）」後，Forge AI 對 Forge AI 一次最多 1000 局，局數多時會同時開好幾個 Forge 平行錄（每個至少分到 10 局，數量在同一頁設定）。按「依這台電腦的配置設定…」並同意後，會讀這台電腦的 CPU 和記憶體算出建議值：邏輯處理器的一半，和「可用記憶體扣掉 2 GB 再除以每個 Forge 的上限（`-Xmx`，預設 3 GB）」，取比較小的那個。讀到的資料只用來算建議值，不存檔也不上傳。
  - 大概的量：每局 1～3 秒，1000 局開 3 個 Forge 約 10～20 分鐘；回放加上分析檔每 1000 局約 60 MB。錄製中每 2 秒把進度寫進 `run.json`，viewer 中途被關掉時已經打完的局不會遺失；打完的分析只要幾秒（錄的時候就順便轉好文字 log）。
  - 上萬局的勝率統計請用 `deckanvil forge-sim`：它不錄回放，檔案小得多。
- **店家賽**：模擬一場店家賽，以「人」為單位。先按「＋ 加入牌組」挑這次店家可能出現的牌組（牌組池），再設定有幾個人來（5～64 人）：每個人一列，選用牌組池裡的哪一副、用哪一種 Forge 人格（Forge 的 AI 設定檔：預設、謹慎、莽撞、實驗、困難、最難）或哪一個 LLM 駕駛；第一個人是「我」。「🎲 隨機分配牌組」「🎲 隨機分配人格」讓每個人（包括我）各抽一個，可以重複，抽完還能手動改（選了 LLM 駕駛的人不會被抽換人格）。有 LLM 參賽者時，每場三戰兩勝要 30～60 分鐘，預估會寫出大約幾小時；有 LLM 的比賽要等 LLM 名額，名額滿了先打 Forge 對 Forge 的比賽。
  - 賽制照 MTR：瑞士輪三戰兩勝，勝 3 分、平 1 分、負 0 分，輪空算 2-0 勝；同分依序比 OMW%、GW%、OGW%（最低算 33%）。前幾名進單淘汰的決賽圈（1 對 8、4 對 5、2 對 7、3 對 6），高種子第一局先手，決賽圈不能平手（逾時的局重打，最多五局）。
  - 配對（跟 MTR 不同的地方是不用等全場打完）：第一輪隨機抽籤分桌。之後分區配對：第 2 輪每兩桌一區，那兩桌打完就往下打（勝者對勝者、輸家對輸家），不用等其他桌；之後每輪把相鄰兩區併成一區，一區的人都打完上一輪就配下一輪，併到整場一區後就跟一般瑞士輪一樣等全場打完。區內同分的優先配在一起、不重複碰到同一個對手，奇數人時排名最低、還沒輪空過的人輪空（每輪只有一個輪空）。例如 16 人打 5 輪：第 2 輪 4 人一區、第 3 輪 8 人一區，第 4、5 輪整場。MTR 是全場同分的人隨機配；因為第一輪是隨機分桌，同一區裡同分的配在統計上跟它幾乎一樣。決賽圈也一樣，前一輪相鄰兩場打完就打下一場。配對只跟結果有關，跟哪一場先打完無關。
  - 輪數和決賽圈依人數照 MTR 建議帶入：5～8 人全部直接單淘汰、9～16 人瑞士 5 輪前 4 名、17～32 人 5 輪前 8 名、33～64 人 6 輪前 8 名，也可以自己改。不模擬比賽時間，一局在 Forge 裡超過時限（120 秒）才算平手；也不模擬協議平手（ID）。
  - 「換備牌」預設關閉；打開後第二、三局雙方由 Forge 的 AI 看對手上一局的牌組換備牌（沒有備牌的牌組照原樣打）。換牌只在記憶體裡做，不會改到 `decks/` 的牌表。
  - 「屆數」可以一次打好幾屆（預設 10 屆），看名次分布。比賽同時開好幾個 Forge 打（數量照「設定 → 對打」的設定），前面的屆優先；前面的屆暫時排不出比賽時（例如等全場打完才能排決賽圈、決賽只有一場），空著的 Forge 先打下一屆，所以第 1 屆快打完時第 2 屆已經開始是正常的，每屆各自獨立、不影響結果。
  - 結果存在 `results/tournament-<時間>/`（不出現在「結果」頁的列表），在店家賽分頁的「歷史」點進去看：我的平均名次、進決賽圈率、奪冠率、名次分布、對每副牌組的戰績，每副牌組的表現和參賽／進決賽圈／冠軍的主題分布圓餅圖，以及每一屆的名次表（牌組、人格、積分、OMW%、GW%、OGW%）和每一輪的對戰。圓餅圖依主題分塊：主牌（不算基本地）平均重疊一半以上的牌組自動算同一個主題，例如同一套牌改了幾張的兩個版本。每場比賽都錄了完整回放，按對戰旁的「回放」用結果頁的回放畫面看。
- **結果**：先列出所有結果，每組對戰一張卡片，有雙方牌組名稱、代表牌、勝負和時間，可以搜尋牌組名稱、篩選完整回放／文字 log。點卡片進入那個結果，左欄的「回放｜分析」切換兩個畫面（下次點進來沿用上次的畫面），按「← 所有結果」回到列表。
  - 回放：打開這組對戰的第一局，左邊換局。
  - 分析：整批的統計和圖表，雙方各一份視角（見下面「對局分析」）。
  - 代表牌從牌表自動挑：不算地，張數多、鵬洛客或生物、傳奇、費用高的優先；有指揮官就用指揮官。開了「顯示 Scryfall 卡圖」時顯示插畫，滑鼠停留看完整卡圖；沒開時用牌的顏色當底色，寫上牌名和費用。
  - 對打頁錄的結果會在資料夾的 `decks/` 留一份當時的牌表，之後改了牌表，舊結果的代表牌、匯出和分析還是用當時的版本。
  - 右上角 ⋯ 選單可以匯出、匯入、刪除結果。匯出：勾選要的結果，打包成一個 zip 給別人。匯入：選別人匯出的 zip（可以一次選好幾個，也可以直接拖到結果列表上），結果會放進 `results/`，保留原本的時間；已經有同名的結果不會覆蓋。刪除：移到資源回收筒。
  - 牌桌分成上下兩區，上方是對手、下方是我方，各自顯示手牌、戰場（地另外一列）、生命、牌庫張數、墳墓場和放逐區。中間一列是回合、階段和堆疊。
  - 橫置的牌會轉 90°。召喚失調的牌用虛線框。攻擊者和阻擋者用不同顏色的框標示，跟上一步比有變動的牌會用黃框標示。
  - 一模一樣的牌（名稱、橫置、召喚失調、力量/防禦力、傷害、指示物都相同）會疊成一疊，右上角標 ×N；正在攻擊／阻擋、有貼附或剛變動的牌會單獨放。手牌裡重複的牌也會疊。
  - 中間列的回合文字旁有一排階段點，目前階段放大並用回合玩家的顏色。
  - 右邊的 log 會同步高亮目前步驟，點任何一行都可以跳過去。我方的行是藍色、對手的行是紅色；「複製」會把整局 log 連同結果名稱、局號和亂數種子複製下來。
  - 可以用 ← →（一步）、PageUp／PageDown（一回合）、空白鍵（自動播放）操作；「略過階段」會把只有階段變化的步驟藏起來。
  - 點一張牌，右上角會顯示它的費用、類型和規則敘述。

### 回放資料從哪來

| 來源 | 怎麼產生 | 盤面 |
| --- | --- | --- |
| 錄製器（`results/replay-*`） | 網頁的「對打」，或 `deckanvil forge-record` | 完整：雙方手牌、戰場、橫置、召喚失調、力量/防禦力、傷害、指示物、貼附、墳墓場、放逐區、堆疊、戰鬥配對、牌庫張數 |
| 文字 log（`results/forge-*`） | `deckanvil forge-sim` 的 `logs/*.log` | 近似：看不到手牌和牌庫，有些離場的牌沒有記錄，網頁上會標示 |

錄製器是 `tools/forge-events/src/ReplayRecorder.java`。它直接呼叫 Forge 的內部 API，在每一筆 log 出現時拍下整個盤面的快照。第一次對打時會用 `javac` 自動編譯，結果放在 `data/cache/forge-events/`，所以需要 **JDK 17 以上**，只有 JRE 不夠。Forge 換版本後，如果內部 API 有改，編譯會失敗，這時要調整 `ReplayRecorder.java`。

不開網頁也可以錄製：

```powershell
uv run deckanvil forge-record decks\example-mono-red.txt --vs decks\example-azorius-control.txt -n 5 --forge-dir D:\code\mtg-test\forge --user-dir D:\code\mtg-test\forge-user
```

每局大約 1–3 秒。每局存成一個 `games/game-XXX.json.gz`，大小約 10–30 KB，格式見 [docs/replay-schema.md](docs/replay-schema.md)。

亂數種子是整批一個，第 N 局用「種子＋局號」算出自己的亂數，所以不管同時開幾個 Forge、拆成怎樣，同一個種子的第 N 局都打得一樣。這是 2026-12-11 改的：在那之前錄的結果，用同一個種子重跑不會得到一樣的對局。

### 卡圖與版權

- 預設只用**純文字卡框**，顯示名稱、費用、類型和力量/防禦力。點一張牌可以看規則敘述，這些文字資料來自本機的 Scryfall 快取，完全不使用卡圖。
- 在「設定 → 顯示」勾選「顯示 Scryfall 卡圖」後，滑鼠停在牌上會跳出完整卡圖，卡牌詳細資料裡也會顯示。完整卡面保留畫家與版權列，屬於 Wizards of the Coast 粉絲內容政策允許的非商業個人用途。
- 再勾「牌桌顯示卡圖」，牌桌上的牌會變成依顏色上色的外框，上方一條牌名、中間是插畫（Scryfall 的 art crop），力量/防禦力在右下角。
- 雙面牌在滑鼠停留和詳細資料裡會兩面並排，朝上的那面加藍框，詳細資料也會列出兩面的規則敘述。
- 卡圖由 viewer 從 Scryfall 下載，存在本機 `data/cache/images/`（不進 repo），同一張圖只下載一次。第一次打開一局時圖會陸續出現；想先全部抓好，在「設定 → 顯示」按「下載牌組卡圖」，會把 `decks/` 裡所有牌的卡圖下載到本機，顯示進度，可以中途停止。
- 卡圖網址存在卡片快取裡，直接從不限速的 cards.scryfall.io 下載。比較舊的快取沒存網址，那些牌會改問 Scryfall 的 `/cards/named`，那個端點每秒只能 2 次；按一次「下載牌組卡圖」就會批次補上網址。
- 封面和圓餅圖只用插畫部分，看不到卡圖上印的畫家，所以在同一個畫面用文字列出畫家和版權。舊的快取沒存畫家，第一次顯示時會用卡圖網址裡的 Scryfall ID 批次查（同一個印刷版本才不會標錯人），查過就存在快取裡。
- 所有向 api.scryfall.com 的請求（卡牌資料、繁中搜尋、卡圖）都經過同一個排隊器，依 Scryfall 的[速率上限](https://scryfall.com/docs/api/rate-limits)：同一個端點上一個請求結束後隔 0.5 秒才送下一個（搜尋、查卡名、批次查卡每秒 2 次），收到 429 就全部暫停 30 秒（或照 Retry-After）再試一次。
- 資料來源、要遵守的規定和哪些資料會送出這台電腦，整理在「設定 → 聲明」。

### 卡片語言與機翻

- 「設定 → 卡片語言」可以選繁體中文：有官方繁中版的牌，牌桌、詳細資料和卡圖都用 Scryfall 上最新的繁中印刷（繁中印刷只到 2022 年 6 月的 CLB）；沒有繁中版的牌用英文卡圖和英文敘述。步驟 log 維持英文。繁中資料存在 `data/cache/cards-zht.json`，卡圖存在 `data/cache/images/zht/`，每 15 張牌查一次，查過的不會再查。
- 回放畫面詳細資料的「機翻」按鈕：用瀏覽器內建的翻譯（Chrome 138 以上的桌面版，離線、免費）把沒有官方譯名的卡名、類別行和規則敘述翻成中文。按鈕影響整個網頁（牌桌上的牌名也會換），設定裡可以選擇是否預設開啟。第一次要下載翻譯模型（按「機翻」或設定頁的「下載翻譯模型」）。Claude 桌面版的內建瀏覽器不能用這個功能。
- 詞彙表把特定用語固定成官方譯法（例如 Flying → 飛行）：`英文 = 繁中` 在翻譯前先把英文換成中文，整行都是詞彙時（例如 `Flying, vigilance`）直接用詞彙表翻、不送機翻；`錯 => 對` 在翻譯後修正。內建的預設詞彙表在 `src/deckanvil/viewer/static/glossary-zht.txt`（從 Scryfall 的繁中印刷整理），在設定頁修改後存成 `data/glossary-zht.txt`。翻譯結果存在瀏覽器裡，改詞彙表後會自動重翻受影響的句子。

### 快取

「設定 → 快取」列出各種快取用了多少空間，並可以清除。這些都能重新下載或重建，清掉不會遺失牌組、回放或設定：

| 快取 | 位置 | 可以做的事 |
|---|---|---|
| 卡圖 | `data/cache/images/` | 全部清除；或只清「Scryfall 沒有這張卡圖」的紀錄，讓它重試 |
| 官方繁中卡牌資料 | `data/cache/cards-zht.json` | 全部清除；或只重查沒有繁中版的牌 |
| Scryfall 卡牌資料 | `data/cache/cards.json` | 只顯示：回放和分析靠它對卡名，清掉後舊回放會暫時看不到卡牌資料 |
| Forge 卡牌索引 | `data/cache/forge_cards_*.json`（檔名是 jar 名稱加上 Forge 指紋） | 清除舊 Forge 版本的索引 |
| 對打錄製器 | `data/cache/forge-events/` | 清除舊版本的編譯檔（對打進行中不能清） |
| 機翻結果 | 瀏覽器的 localStorage | 清除這個瀏覽器存的翻譯 |

## 對局分析

`forge-sim` 留下的完整對局紀錄（`logs/*.log`）可以進一步分析：每張牌用了幾次、什麼時候用、卡地／爆地、輸局的常見模式、對手用什麼打敗你。

```powershell
uv run deckanvil analyze results/forge-20261210-211013
```

不給資料夾就分析 `results/` 裡最新的一次 `forge-sim`。每副牌各一份分析，「我方」是那副牌：A 對 B 的結果會有 A 的視角和 B 的視角兩份，數字互為鏡像（A 的先手局就是 B 的後手局）。一批裡同一副牌對上好幾副對手時，它的那一份包含所有對手。鏡像對局（雙方同一副牌）用座位分開，名稱後面加「（座位 1）」「（座位 2）」。

網頁「對打」頁錄的回放（`results/replay-*`）也能分析：在網頁的「結果」頁點進那個結果、切到「分析」，CLI 則指定資料夾，例如 `uv run deckanvil analyze results/replay-20261210-230717-631e9356`。回放會先轉成同樣格式的文字 log（存在該資料夾的 `analysis/source/`）。局數少的結果一樣能看，但勝率的信賴區間會很寬。

| 參數 | 說明 |
|---|---|
| `-o` | 輸出資料夾，預設 `<結果資料夾>/analysis/` |
| `--forge-dir`、`--user-dir` | Forge 和使用者資料的位置。用來找 `.dck`（判斷每張牌屬於哪一方、列出沒用過的牌），以及檢查 AI 不會用的牌 |
| `--top 10` | 排行榜列幾名 |
| `--min-games 5` | 使用局數少於這個數字的牌不列勝率 |
| `--show-game "<log 檔名>#3"` | 只印出某一局的精簡紀錄 |

輸出：

- `report.md`：可讀的統計報告，每副牌一節；`report--<牌組>.md` 是只有那副牌的一份（給 AI 報告用）
- `analysis.json`：完整數字，給視覺化或 LLM 使用（`decks` 每副牌一份）
- `games.jsonl`：逐局的結構化資料（先後手、調度、每回合上地、施放、傷害、生命變化、勝因）
- `key-games/`：每副牌幾局代表性對局的精簡紀錄（最快／最長的輸局、差一點贏的輸局、卡地、爆地、最快的贏局），去掉了階段、法術力等雜訊行；檔名開頭是牌組代號，`[我方]` 是那副牌

### 在網頁上看

`uv run deckanvil viewer` 的「結果」頁點進一個結果，左欄的「回放｜分析」切到「分析」，會顯示同樣的統計，並加上圖表：對局長度、漏地比例、每輪的平均生命曲線，以及每張牌勝率的信賴區間。每張牌的表格可以點欄位標題排序。下次點進結果時會沿用上次看的畫面。

- 左欄「從誰的角度看」列出這個結果的每副牌（封面、戰績），點一副就換成它的視角；預設是點進來那組對戰的第一副牌。看坐對手座位的牌組時，圖表的「我方」顏色會換成對手座位的顏色，跟左上的標頭一致。
- 「關鍵局與對局列表」的每一局都有「回放」按鈕，會切到回放畫面打開那一局。對局列表可以篩選，例如只看「卡地」的輸局。
- 表格、清單和 AI 報告裡的卡名，滑鼠停留會顯示完整卡圖（跟回放一樣，要開「顯示 Scryfall 卡圖」）。
- 分析結果存在該結果資料夾的 `analysis/`；log 沒有變動就直接讀，不會重算。要強制重算就按「重新分析」。
- 「對打」頁打完、`deckanvil forge-sim` 跑完都會自動跑基本數據分析，不用手動按；對打頁完成後會出現「看分析」按鈕。
- 頁面最下方是「AI 分析報告」，要手動按（見下面「讓 AI 寫分析報告」），每個視角各一份。資料夾裡有 `analysis/claude-report.md` 的話也會一起顯示（整批一份）。

### 報告內容

- **總覽**：每組對局的勝率、95% 信賴區間、平均輪數。
- **先後手、調度、對局長度**：先手／後手、留 7／6／5 張的勝率，以及贏局和輸局各在第幾輪結束。
- **法術力與節奏**：自己每個回合的平均累計地數、漏地比例、卡地和爆地跡象的比例與勝率。
- **每張牌**：使用局數、總次數、平均首次回合、起動次數，以及「有使用」和「沒使用」的勝率差。整批對局從沒用過的牌會另外列出。
- **輸局模式**：調度、後手、卡地、爆地、速敗、長局等情況在輸局和贏局各占多少；每輪的平均生命曲線；對我方造成傷害的來源。
- **我方的傷害來源**：哪些牌造成了多少傷害、其中多少是戰鬥傷害。
- **對手的互動與威脅**：被反擊、被指定的牌，以及在我方輸局中出現比例特別高的對手牌。

### 解讀限制

- log 沒有抽牌紀錄，看不到手牌。每張牌的勝率是「這局有施放／打出」，不是 17lands 的「在手上」，而且長局施放的牌比較多，有偏誤。
- 卡地、爆地是從打出的地和施放紀錄推估的，用效果放進場的地不算。「爆地跡象」和長局高度相關。
- Forge 讓上一局的輸家選先手，先後手勝率有選擇偏誤。
- 和對打勝率一樣，結果反映的是「牌組＋Forge AI 的駕駛能力」。

### 讓 AI 寫分析報告

基本數據分析是程式算的；把統計「詮釋」成輸贏原因、每張牌的評價和換牌建議，交給 LLM：

- **網頁**：分析畫面最下方的「AI 分析報告」選一組 LLM（跟「設定 → LLM 駕駛」共用，可以用本機 Ollama 模型、OpenAI 相容伺服器或 Claude API），按「產生 AI 報告」。報告是目前這個視角的：只送這副牌的統計、它和對手的牌表、它的關鍵局，存成該結果的 `analysis/ai-report--<牌組>.md`，寫作過程會即時顯示。換到另一方的視角可以再產生一份。舊版留下的 `analysis/ai-report.md` 會顯示在第一副牌的視角。
- **預設 prompt**：已經內建一份（結論、勝率與信心、怎麼贏怎麼輸、每張牌評價、換牌建議、怎麼驗證、限制，以及解讀陷阱）。展開「Prompt」可以修改，改過的版本會存在 `data/report-settings.json`，按「還原預設 prompt」回到內建版本。統計報告、雙方牌表與卡牌內容、關鍵局紀錄會自動接在 prompt 後面。
- **本機模型的長度限制**：Context 至少用 16K。放不下時關鍵局只送開頭和結尾，頁面會說明截斷了哪些；想讓模型看更多就到「設定 → LLM 駕駛」調大 Context 長度（需要更多顯示卡記憶體）。Claude API 不會截斷，但會計費。

#### 用 Claude Code 寫

專案附了一個 Claude Code skill（`.claude/skills/deck-analysis/`）。在 Claude Code 裡說「分析最新的對局結果」或輸入 `/deck-analysis`，Claude 會跑 `deckanvil analyze`、讀統計和關鍵局，寫出 `analysis/claude-report.md`，內容包括輸贏原因、每張牌的評價、換牌建議和驗證用的 `forge-sim` 指令。不需要 API key。寫好的報告也會出現在網頁分析畫面的最下方。

## LLM 駕駛（原型）

讓 LLM 駕駛其中一方，對手由 Forge AI 操作。調度、主要動作（含目標）、攻擊、阻擋問 LLM，其他決策交給 Forge AI。設計與實測紀錄見 [docs/agent-pilot.md](docs/agent-pilot.md)。

```powershell
# 本機模型（Ollama，免費，每次決策約 30 秒）
uv run deckanvil pilot decks/example-mono-red.txt decks/example-azorius-control.txt --pilot ollama
# OpenAI 相容伺服器（LM Studio、llama.cpp 的 llama-server、vLLM…；context 長度在伺服器設成 16384 以上）
uv run deckanvil pilot decks/example-mono-red.txt decks/example-azorius-control.txt --pilot openai --base-url http://127.0.0.1:1234/v1 --model <伺服器上的模型名稱>
# Claude API（先 ant auth login 或設定 ANTHROPIC_API_KEY；預設 claude-sonnet-5-5、effort medium）
uv run deckanvil pilot decks/example-mono-red.txt decks/example-azorius-control.txt --pilot claude
# 不呼叫 LLM，只測流程；加 --keep-prompts 可以看 LLM 會收到的 prompt
uv run deckanvil pilot decks/example-mono-red.txt decks/example-azorius-control.txt --pilot forge --keep-prompts
```

網頁 viewer 也可以用：對打頁每一方都能選「Forge AI」或一組 LLM 設定（兩邊都選就是 LLM 對 LLM），店家賽的參賽者也可以選，LLM 設定在「設定 → LLM 駕駛」新增、調整和測試，存在 `data/pilot-settings.json`。

**LLM 同時跑幾局**：vLLM 這類伺服器可以同時處理很多請求。在「設定 → LLM 駕駛」編輯駕駛時設「同時跑幾局」（跟著伺服器，同一台伺服器的駕駛共用，對打和店家賽加起來最多同時這麼多局；沒設定過是 1）。每局同時只有一個請求在等 LLM，所以這個數字就是伺服器同時處理幾個請求，跟停點無關（停點只影響一局打多久，預估時間會照停點乘上倍數）。不知道設多少就按「偵測…」：會讀 vLLM 的 KV 快取大小（每題照這台電腦打過的對局大小算）、這台電腦的記憶體，勾了「實際送測試題」還會用接近實際對局大小的題目，同時送 1、2、4、8…題，看每秒輸出的 token 什麼時候不再變快，給出建議值和理由（約 3～6 分鐘）。「設定 → 對打」列出每台伺服器現在用了幾局、誰在用。命令列的 `rollout`／`eval` 不算在裡面，偵測時看到伺服器上有別的請求在跑會提醒。細節見 [docs/agent-pilot.md](docs/agent-pilot.md) 第 16 節。

**停點**：拿到優先權時什麼時候要問 LLM。每組 LLM 設定都有一個停點拉桿：精簡（預設，只問主要階段、阻擋之後、對手回合結束、回應對手的咒語）、加強（再加上戰鬥前後和對手的維持步驟）、完整（每次拿到優先權都問）。停點越多，能用到的瞬間時機越多，但決策次數越多、越慢。CLI 用 `--stops minimal|standard|full`。詳細見 [docs/agent-pilot.md](docs/agent-pilot.md) 第 4 節。

Forge 路徑參數跟 `forge-sim` 一樣（`--forge-dir`、`--user-dir`）。CLI 跟網頁對打走同一個錄製器（第一次執行會用 `javac` 編譯），結果寫到 `results/pilot-*/`（用 `--out` 指定別的資料夾；放在 `results/` 底下，結果列表才看得到），格式跟網頁對打一樣，`deckanvil viewer` 的結果列表看得到、可以回放：`games/`（每局的回放，和訓練檔 `game-XXX.pilot.jsonl.gz`）、`decisions.jsonl`（每次決策的選擇與理由）、`run.json`（亂數種子、駕駛和設定、決策統計、DeckAnvil 和 Forge 的版本）、`summary.json`、`recorder.log`。每局用各自的亂數種子，`--seed` 可以用同樣的亂數重跑。

**訓練檔**：每局的 `game-XXX.pilot.jsonl.gz` 存 Java 送來的決策請求原文、決策前的筆記和模型的原始回應（含思考內容），只靠它就能重組當時送給模型的 prompt（`deckanvil.pilot.records.rebuild_prompt`），給訓練模型用。訓練請用 `training_view(結果資料夾, 座位)`，只有那個座位看得到的東西；回放有雙方手牌，是全知的。`prompt.py` 改版以後，重組舊紀錄會警告；要留原文就用 `--keep-prompts`（或任務檔的 `keep_prompts`）。格式見 [docs/agent-pilot.md](docs/agent-pilot.md) 第 10.1 節；所有輸出檔的格式名稱和版本紀錄見 [docs/formats.md](docs/formats.md)。

## 批次對局（rollout）

照一個任務檔跑一批對局：好幾組配對、雙方各坐一次、平行好幾個 Forge，LLM 駕駛也能平行。中斷後再執行同一個任務檔會接著跑，只打沒打完的局。給訓練專案大量錄對局、跑評測用。

```powershell
uv run deckanvil rollout jobs/student-vs-forge.json
```

任務檔是 JSON（`deckanvil-job/1`），寫配對、每組局數、平行數量、駕駛（`forge`、任務檔裡的 LLM 設定、網頁存的 LLM 設定，或你自己的 HTTP 策略伺服器）。結果在 `results/rollout-<任務檔名>/`：每一組一個資料夾，格式跟對打頁錄的回放一樣，網頁的結果列表看得到、可以回放。任務檔格式、續跑規則見 [docs/rollout.md](docs/rollout.md)。

**接自己的模型**：任務檔和評測的駕駛可以是 `{"type": "http", "url": "http://127.0.0.1:9000"}`，每個決策都送到這個伺服器，由它決定給模型看什麼、怎麼回答，不用 DeckAnvil 的 prompt。格式見 [docs/policy-server.md](docs/policy-server.md)，範例 `examples/policy_server.py` 永遠選第一個合法動作。

## 分支重跑（branch）

從錄好的對局中途分支：回到某個決策，重新發看不到的牌，把幾種打法各往下打很多次（雙方由 Forge AI 打完），回報每一次誰贏。給訓練專案用對局結果挑出比較好的打法。

```powershell
uv run deckanvil branch jobs/branch-try.json
```

任務檔是 JSON（`deckanvil-branch-job/1`），寫哪幾局的哪幾個決策、要比哪些打法、每種打幾次。中斷後再執行會接著跑。格式、Python 用法、限制見 [docs/branch.md](docs/branch.md)。

## 評測駕駛（eval）

拿一份固定的評測組（受測牌組 × 對手牌組、局數、種子）評測一個駕駛：勝率和 95% 信賴區間、合法率、重問率、退回 Forge AI 的比例、每個決策的秒數和費用。換不同駕駛跑，輸出格式一樣，可以直接比較。

```powershell
uv run deckanvil eval benches/example.json --pilot forge
```

`--pilot` 可以是 `forge`（Forge AI，當基準）、`profile:<id>`（網頁存的 LLM 設定）或駕駛設定 JSON 檔。結果在 `results/eval-<評測組>-<駕駛名>/eval.json`，中斷後再執行同樣的指令會接著跑。

LLM 的評測可能要跑幾十小時，開跑前先加 `--check`：每副受測牌組只打 1 局，逐副列出退回 Forge AI 的比例和選了卻沒打出來的牌，有任何一副有問題就警告、結束代碼是 1。正式評測進行中，某一副退回太多也會馬上警告。

兩次評測用 `deckanvil compare` 逐局配對比較，一次可以跟好幾個基準比：

```powershell
uv run deckanvil compare results/eval-example-base results/eval-example-forge
```

印出兩邊的勝率、平均得分差和 95% 信賴區間，以及只看結果不同的局的配對檢定（p < 0.05 才判定哪邊比較強）。評測組格式、每個指標的定義、三個基準駕駛的跑法見 [docs/eval.md](docs/eval.md)。

## 匯出分析檔（給任何 AI 分析）

回放畫面左邊的「匯出分析檔」可以下載整批或單局的 Markdown：開頭是給 AI 的分析指示，接著是雙方牌表、勝負表、每回合雙方的生命／手牌／戰場和動作，有 LLM 駕駛時含每個決策的選擇與理由。上傳或貼到 ChatGPT、Gemini、claude.ai 等任何 AI 就能請它分析，不需要 Claude Code。命令列：

```powershell
uv run deckanvil export results/replay-20261211-000214-23331f92
```

局數多時預設只附 10 局細節（優先附輸掉的局），可以用 `--game game-003` 指定或 `--max-games` 調整。`forge-*`（文字 log）也能匯出，但看不到手牌。

## 功能清單與測試

所有使用者看得到的功能都列在 [docs/features.md](docs/features.md)：每一列寫了「怎樣算正常」，以及是自動測試還是手動驗證。

```powershell
uv run pytest
```

會跑全部測試，包括 `tests/e2e/` 的瀏覽器測試：用電腦上已經裝好的 Edge 或 Chrome（無頭模式，不會跳出視窗）實際操作每一頁，大約一分多鐘。測試只用臨時資料夾裡的假專案，不會動到你的牌組、結果和設定，也不連網。兩種瀏覽器都沒有時，執行 `uv run playwright install chromium` 下載一個。

`tests/test_feature_list.py` 會檢查清單和測試對不對得上：清單上標「自動」的功能一定要有測試，改版時功能被弄丟就會被抓到。標「手動」的（要 Forge、LLM 或 Chrome 內建翻譯）在改到那一頁時照清單上的步驟走一遍。

## 專案結構

```
src/deckanvil/
  deck.py       牌表讀寫（.dck／Arena／MTGO）
  scryfall.py   Scryfall 卡牌資料與快取
  printed.py    官方繁中印刷的卡名、敘述與卡圖網址（卡片語言用）
  cards.py      把卡牌資料轉成模擬用的模型
  mana.py       法術力費用解析與支付（二分圖匹配）
  goldfish.py   抽牌模擬
  forge.py      執行 Forge sim 模式並解析結果
  forgeupdate.py  安裝、升級、換回 Forge（forge-update）
  forgecheck.py   Forge 健康檢查與報修報告（forge-check）
  forgelog.py   逐局解析 Forge 完整對局紀錄
  analyze.py    對局分析：統計與報告
  pilot/        LLM 駕駛：bridge、prompt、後端（claude／ollama／openai／forge）、網頁設定
  export.py     匯出給 AI 分析的 Markdown
  rollout.py    批次指令：任務檔、好幾組配對平行跑、續跑（rollout）
  branch.py     分支重跑：從錄好的決策重新發牌，比較幾種打法（branch）
  evaluate.py   評測指令：評測組、受測駕駛、勝率和決策指標、進行中逐副警告（eval）
  preflight.py  評測開跑前的檢查：每副牌先打一局（eval --check）
  compare.py    兩次評測逐局配對比較：得分差、信賴區間、配對檢定（compare）
  environment.py  結果記下的執行環境（DeckAnvil commit、Forge 版本）
  schemas.py    每種輸出檔的格式名稱和版本（變更紀錄在 docs/formats.md）
  cli.py        命令列
  viewer/       視覺化網頁（server.py API、recorder.py 錄製器、textlog.py 文字 log 重建、static/ 前端）
tools/agent-pilot/  LLM 駕駛的 Java 控制器（Forge PlayerController）
decks/          牌組（自己的和對手的都放這裡）
tests/          uv run pytest（e2e/ 是瀏覽器測試）
docs/features.md  功能清單（每個功能怎樣算正常、怎麼驗證）
tools/forge-events/  Forge 對局錄製器（Java）
tools/human-play/    自己打：把 Forge 的真人控制器接到網頁（Java），和實測用的機器人（stress.py）
docs/replay-schema.md  回放 JSON 格式
docs/formats.md  所有輸出檔的格式與版本紀錄
docs/rollout.md  批次指令的任務檔與續跑規則
docs/branch.md   分支重跑的任務檔、結果格式和限制
docs/eval.md     評測和配對比較：評測組格式、受測駕駛、指標和檢定的定義、基準駕駛
docs/policy-server.md  外部策略伺服器（HTTP）的請求和回應格式
examples/       外部策略伺服器的範例
.claude/skills/ Claude Code skill（deck-analysis：寫分析報告）
```
