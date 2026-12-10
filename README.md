# mtgsim：MTG 牌組驗證工具

用兩種方式驗證自己組的牌組，都不需要 LLM：

1. **抽牌模擬（goldfish）**：不需要對手，幾秒內跑幾萬局。可以看調度率、上地、顏色到位率、法術力曲線，以及組合技湊齊的機率。
2. **Forge AI 批次對打**：讓開源引擎 [Forge](https://github.com/Card-Forge/forge) 的內建 AI 用你的牌組自己對打幾百局，統計對每副對手的勝率。規則由 Forge 處理，結果一定合法。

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

- `decks/`：放你要測的牌組
- `gauntlet/`：放對手牌組（例如目前環境的主流牌組）

卡牌資料從 Scryfall 下載，存在 `data/cache/cards.json`，同一張牌只會下載一次。

> 純文字牌表如果沒有段落標題，空行之後會被當成備牌。建議加上 `Deck`／`Sideboard` 標題。

把 Arena 或純文字牌表轉成 Forge 格式：

```powershell
uv run mtgsim convert decks/my-deck.txt
```

## 抽牌模擬

```powershell
uv run mtgsim goldfish decks/example-mono-red.txt
```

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
uv run mtgsim goldfish decks/combo.dck --need "Thassa's Oracle+Demonic Consultation|Tainted Pact"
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

1. 到 [Forge Releases](https://github.com/Card-Forge/forge/releases) 下載 `forge-installer-<版本>.tar.bz2`，解壓縮到專案內的 `forge/`。
2. 執行設定。這一步會產生 `forge/forge.profile.properties`，讓 Forge 的牌組和設定存在專案內的 `forge-user/`，不會寫到 `%APPDATA%`。

```powershell
uv run mtgsim forge-setup
```

### 跑對打

```powershell
uv run mtgsim forge-sim decks/mono-blue-towns.txt --vs gauntlet/ -n 200
```

你只需要提供 Arena 格式的 `.txt`。每次執行時，程式會自動做以下幾件事：

1. 用 Scryfall 把卡名轉成 Forge 用的名稱，寫成 `.dck` 存到 `forge-user/decks/constructed/`。
2. 對照 Forge 的卡牌資料庫檢查每張牌：
   - Forge 沒有的牌會直接報錯，不會開始跑。
   - Forge 標記為 AI 不會用（`AI:RemoveDeck:All`）的牌會列出警告。

速度參考：開 4 個 Forge 同時跑，每分鐘大約 55 局，1,000 局約 20 分鐘。

| 參數 | 說明 |
|---|---|
| `--vs` | 對手牌組，可以給檔案或資料夾；不給就用 `gauntlet/` |
| `-n 100` | 每組對局跑幾局 |
| `--parallel 3` | 同時跑幾個 Forge，每個約吃 1～3 GB 記憶體 |
| `--chunk 25` | 每個 Forge 行程跑幾局。每次啟動要先載入卡牌資料庫，所以不要設太小 |
| `--format Constructed` | Forge 賽制，例如 `Constructed`、`Commander` |
| `--quiet` | 只留勝負結果，不保留完整對局紀錄 |

結果存在 `results/forge-<時間>/`：

- `summary.csv`、`summary.json`：每組對局的勝、敗、平、勝率，以及 95% 信賴區間
- `logs/`：Forge 的完整對局紀錄，可以拿來分析輸的那幾局是怎麼輸的

### 卡牌資料從哪來、怎麼保持最新

這個工具用到兩份卡牌資料，各自獨立：

| 用途 | 來源 | 更新方式 |
|---|---|---|
| Forge 對打（規則怎麼執行） | Forge 開發者為每張牌手寫的規則腳本，放在 `forge/res/cardsfolder/cardsfolder.zip`，隨 Forge 版本發布 | 升級 Forge |
| 抽牌模擬、卡名轉換 | Scryfall API，快取在 `data/cache/cards.json` | 遇到新牌會自動下載；想重抓全部就刪掉這個檔 |

升級 Forge 的步驟：

1. 到 [Forge Releases](https://github.com/Card-Forge/forge/releases) 下載新版的 `forge-installer-<版本>.tar.bz2`。
   - 正式版大約每 1～2 個月一版。
   - `daily-snapshots` 是每日建置，新系列的牌會最早出現在這裡，但比較不穩定。
2. 刪掉舊的 `forge/`，把新版解壓縮到 `forge/`。
3. 重新執行 `uv run mtgsim forge-setup`。設定檔放在 `forge/` 裡面，換版本時會跟著被刪掉。

升級後不需要其他動作：

- 牌組和設定存在 `forge-user/`，升級不會動到。
- Forge 卡牌索引是依版本快取的，換版本後會自動重建。

新系列剛上市時，Forge 可能還沒實作全部的牌。`forge-sim` 遇到 Forge 沒有的牌會直接報錯，這時改用 daily snapshot，或等下一個正式版。

### 怎麼看結果才準

- **測的是「牌組 + Forge AI 的駕駛能力」。** Forge AI 打快攻和中速還可以，打組合技和控制明顯偏弱，所以絕對勝率不要太當真。
- **看相對比較。** 同一組對手下比較 A 版和 B 版（例如 23 地對 24 地、換掉某張牌），AI 駕駛能力的偏差大部分會互相抵銷。
- **局數要夠。** 勝率在 50% 左右時，100 局的誤差大約 ±10%，400 局約 ±5%。要分辨兩個版本差 5% 勝率，每個版本大約要 1,500 局。
- **先檢查有沒有 AI 不會用的牌。** Forge 的卡片腳本會用 `AI:RemoveDeck` 標記 AI 打不好的牌，牌組裡有這類牌的話，結果要打折扣。

## 對局分析

`forge-sim` 留下的完整對局紀錄（`logs/*.log`）可以進一步分析：每張牌用了幾次、什麼時候用、卡地／爆地、輸局的常見模式、對手用什麼打敗你。

```powershell
uv run mtgsim analyze results/forge-20261210-211013
```

不給資料夾就分析 `results/` 裡最新的一次。視角固定是 Ai(1)，也就是 `forge-sim` 第一個參數的牌組。

| 參數 | 說明 |
|---|---|
| `-o` | 輸出資料夾，預設 `<結果資料夾>/analysis/` |
| `--forge-dir`、`--user-dir` | Forge 和使用者資料的位置。用來找 `.dck`（判斷每張牌屬於哪一方、列出沒用過的牌），以及檢查 AI 不會用的牌 |
| `--top 10` | 排行榜列幾名 |
| `--min-games 5` | 使用局數少於這個數字的牌不列勝率 |
| `--show-game "<log 檔名>#3"` | 只印出某一局的精簡紀錄 |

輸出：

- `report.md`：可讀的統計報告
- `analysis.json`：完整數字，給視覺化或 LLM 使用
- `games.jsonl`：逐局的結構化資料（先後手、調度、每回合上地、施放、傷害、生命變化、勝因）
- `key-games/`：幾局代表性對局的精簡紀錄（最快／最長的輸局、差一點贏的輸局、卡地、爆地、最快的贏局），去掉了階段、法術力等雜訊行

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

### 讓 Claude 寫分析報告

專案附了一個 Claude Code skill（`.claude/skills/deck-analysis/`）。在 Claude Code 裡說「分析最新的對局結果」或輸入 `/deck-analysis`，Claude 會跑 `mtgsim analyze`、讀統計和關鍵局，寫出 `analysis/claude-report.md`，內容包括輸贏原因、每張牌的評價、換牌建議和驗證用的 `forge-sim` 指令。不需要 API key。

## 專案結構

```
src/mtgsim/
  deck.py       牌表讀寫（.dck／Arena／MTGO）
  scryfall.py   Scryfall 卡牌資料與快取
  cards.py      把卡牌資料轉成模擬用的模型
  mana.py       法術力費用解析與支付（二分圖匹配）
  goldfish.py   抽牌模擬
  forge.py      執行 Forge sim 模式並解析結果
  forgelog.py   逐局解析 Forge 完整對局紀錄
  analyze.py    對局分析：統計與報告
  cli.py        命令列
decks/          你的牌組
gauntlet/       對手牌組
tests/          uv run pytest
.claude/skills/ Claude Code skill（deck-analysis：寫分析報告）
```
