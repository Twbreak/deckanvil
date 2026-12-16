# 店家賽模擬：換備牌評估

> 狀態：研究紀錄（2026-12-11），還沒實作。
> 依據：Forge 2.0.16 原始碼（tag `forge-2.0.16`，和 `forge/` 裡的 jar 比對過位元碼）、用 jar 實際跑的實驗。
> 問題：DeckAnvil 想模擬店家賽（瑞士制、BO3），第二、三局要換備牌。Forge 的電腦會不會換？LLM 換值不值得？換牌會不會改到原始牌組檔？

## 1. 結論

1. **Forge AI 會換備牌，而且有兩套邏輯**，但 DeckAnvil 現在用的 `forge sim` 命令列**一律不換**：`-m 3` 打 BO3 也是三局都用主牌組。
   要換就得自己寫 Java 主程式建 `Match`（DeckAnvil 已經有 `src/deckanvil/java/agent-pilot`、`src/deckanvil/java/forge-events` 這種寫法），把開關打開，或接管換牌那一步。
2. **換牌不會改到任何檔案**。有兩層隔離：Forge 從來不讀 `decks/*.txt`；Forge 自己也是改記憶體裡的複本。實測前後雜湊值完全相同（第 4 節）。
3. Forge 內建的兩套換法都不可靠：簡易版不看對手、只是同費用互換；看對手版用卡牌文字分類，會誤判。實測同一場對戰裡，一方換了勝率沒有明顯變化，另一方換了勝率從 20% 掉到 12%（第 4、5 節）。
4. LLM 換牌技術上不難，但**不建議讓 LLM 在每場比賽中途換**：LLM 駕駛一局約 16 分鐘，局數太少，看不出換得好不好。
   比較可行的是 **LLM（或使用者）每個對戰組合寫一份換牌計畫，Forge AI 照計畫打幾百局**，換前換後的勝率可以直接比較（第 5～7 節）。

## 2. Forge 換備牌的流程

每局開打前，`Match.prepareAllZones()`（`forge-game/.../Match.java:246`）判斷能不能換：

- 第一局不換；之後只要賽制允許（構築允許）就進入換牌。
- 對每位玩家呼叫 `PlayerController.sideboard(deck, gameType, name)`（`Match.java:300`），回傳新的主牌組；回傳 `null` 代表不換。
- Forge 會檢查主牌＋備牌的總內容不變，再把結果寫回這位玩家的 `currentDeck`。

AI 的 `PlayerControllerAi.sideboard()`（`forge-ai/.../PlayerControllerAi.java:168`）第一行就檢查
`GameRules.getAISideboardingEnabled()`。這個開關預設是 `false`（`GameRules.java:16`），只有桌面版 GUI 的
`HostedMatch` 會依偏好設定打開（`HostedMatch.java:84`）。`forge/view/SimulateMatch`（`sim` 命令列）從頭到尾沒有
打開它，jar 裡的 `SimulateMatch.class` 也完全沒有引用 `setAISideboardingEnabled`。

### 2.1 簡易換法（AI 設定檔的 `SIDEBOARDING_*`）

開關打開、又沒有開 Flat Monte Carlo 時用這套：

- 只換「同費用、顏色不超出原本那張、生物換生物」的牌；地和會產法術力的牌不換。
- 每一組候選換法有 50% 機率略過（`SIDEBOARDING_CHANCE_PER_CARD=50`）。
- **上一局贏的一方不換**（`SIDEBOARDING_CHANCE_ON_WIN=0`）。
- 完全不看對手是什麼牌組。

### 2.2 看對手換（`forge.ai.SideboardAdvisor`）

開關打開，而且這局開了 Flat Monte Carlo（`sim -mc on` 或 GUI 的偏好設定）才會用：

- 讀對手**上一局的整副主牌**（`Match.getPlayedMain()`），不只是看到的牌。比真人知道得多。
- 用卡牌文字的正規表示式把牌分成 7 種角色：神器／結界移除、墳墓場對策、生物移除、清場、反咒、對空、手牌破壞。依對手牌組算每種角色的需要程度，夠划算才換。
- 生物換生物、費用相近、顏色是牌組本來就有的；不換地、法術力來源、自己組合技的零件。
- 最多換 `max(2, min(7, 主牌張數 / 8))` 張，60 張是 7 張。
- `SideboardAdvisor.advise()` 是 `public static`，自己的 controller 可以直接呼叫，不必開 Monte Carlo（實驗的 `advisor` 模式就是這樣做）。

### 2.3 牌組檔裡預先寫好的計畫

`.dck` 的 `[metadata]` 可以寫 `AiHints=SideboardingPlan$卡A->卡B;卡C->卡D`，AI 會照著換（不套用 50% 機率）。
限制：只能一張換一張整組換，同一張牌不能拆成兩種換法；不分對手；上一局贏的一方還是不換。
用來表達「依對手換」的計畫太粗，不建議用。

## 3. 會不會改到原始牌組檔

不會，而且有兩層：

| 層 | 做法 |
|---|---|
| DeckAnvil | Forge 從來不讀 `decks/*.txt`。每次對打 `forge._install_deck()` 把牌表轉成 `forge-user/decks/constructed/deckanvil_*.dck` 再交給 Forge。 |
| Forge | `RegisteredPlayer` 建立時把牌組複製成 `currentDeck`，原本的 `originalDeck` 註明「不可回傳或修改」（`RegisteredPlayer.java:18`）。換牌只改 `currentDeck`；`Match.clearGamesPlayed()` 會用 `restoreDeck()` 還原。`Match` 裡沒有任何寫檔的程式。 |

所以 Forge 的「沙盒」就是每位玩家一份記憶體裡的牌組複本，比賽結束就丟掉。
如果之後改成 DeckAnvil 自己換（第 7 節），換好的牌組也只會寫成本次結果資料夾裡的 `.dck`，不碰 `decks/`。

## 4. 實驗：同一場 BO3，五種換法

自寫的 Java 主程式（`Match` 設 `gamesPerMatch=3`），Azorius Momo 對 Mono-Blue Towns，種子 42，雙方都有 15 張備牌：

| 模式 | 做法 | 第二局開打前的變化 |
|---|---|---|
| `off` | 開關關閉（等同 `forge sim`） | 雙方都沒換 |
| `heuristic` | 開關打開，簡易換法 | Momo 贏了第一局，沒換；Towns −2 Desculpting Blast −3 Dreams of Laguna +3 Astrologian's Planisphere +2 Negate（只是同費用互換，跟對手無關） |
| `advisor` | 自訂 controller 直接呼叫 `SideboardAdvisor` | Momo −4 Practiced Offense −1 Daydream +1 Pyrrhic Strike +2 The Theorist, Jace Beleren +1 Ghost Vacuum +1 No More Lies；Towns −3 Dreams of Laguna +3 Annul |
| `mc` | 開關打開＋Flat Monte Carlo | 和 `advisor` 完全相同，Forge 的對局紀錄裡多了 `SIDEBOARD` 條目寫出理由；第一局 13 秒，沒開 Monte Carlo 時 3～7 秒 |
| `plan` | 自訂 controller 套用外部計畫「−2 Seam Rip −1 Erode +2 No More Lies +1 Spell Pierce」 | 完全照計畫換 |

- 五種模式結束後，`clearGamesPlayed()` 都把牌組還原成原樣。
- 兩副 `.dck` 和兩個原始 `decks/*.txt` 的 SHA-256 在實驗前後完全相同。
- `SideboardAdvisor` 的誤判：The Theorist, Jace Beleren 的 −2 是「把神器**或生物**彈回手上」，被當成「神器／結界移除」換進來；Momo 帶滿 4 張的 Practiced Offense（目標玩家的每個生物各放一個 +1/+1 指示物、一個生物得到雙擊或系命，還能從墳墓場再放一次）被當成普通牌，4 張全換掉。

## 5. 實驗：換了之後勝率怎麼變

把第 4 節 `advisor` 的換法直接寫成換好的 `.dck`，用現成的 `forge sim -n` 跑，不需要 BO3 或自訂程式。
每組 6 批 × 50 局（種子 11、12、13、111、112、113），Forge AI 駕駛雙方，沒有平手和逾時：

| 組 | 牌組 | Momo 勝率（95% 信賴區間） |
|---|---|---|
| A | 雙方主牌組 | 75.3%（±4.9） |
| B | Momo 換牌、Towns 主牌組 | 80.0%（±4.5） |
| C | 雙方都換牌 | 88.0%（±3.7） |

- **Momo 的換法（A → B）**：+4.7 個百分點，但 z ≈ 1.4（p ≈ 0.17），300 局分不出來是不是真的變好。雖然第 4 節看到明顯的誤判，結果並沒有變差。
- **Towns 的換法（B → C）**：Towns 勝率從 20.0% 掉到 12.0%，z ≈ 2.7（p ≈ 0.008），**確定換壞了**。−3 Dreams of Laguna（濾牌）+3 Annul（只能反擊神器和結界咒語）讓牌組變弱。
- 結論：同一套換牌邏輯，一邊可能有幫助、一邊明顯有害。光看換法合不合理猜不準，**一定要跑大量對局量測**。
- 這個方法可以直接拿來評估任何換牌計畫（使用者寫的、LLM 寫的、`SideboardAdvisor` 算的）：換好的 `.dck` 對主牌組各跑幾百局比較就好。
- 限制：只有一組對戰、每組 300 局；Forge AI 會不會用換進來的牌也算在結果裡，換到真人手上不一定一樣。

## 6. LLM 換備牌

### 6.1 兩種接法

| | 比賽中途讓 LLM 駕駛自己換 | LLM 只寫換牌計畫，Forge AI 照著打 |
|---|---|---|
| 怎麼做 | `PlayerControllerAgent` 覆寫 `sideboard()`，bridge 加一種 `kind: "sideboard"` 決策；Java 驗證張數和卡名，不合法就不換 | 每個對戰組合（我方牌組 × 對手牌組）問 LLM 一次，存成計畫檔；對打時由自訂 controller 套用（同實驗的 `plan` 模式），或直接產生換好的 `.dck` |
| 要改的地方 | `AgentPilotMain` 現在每局都建新的 `Match` 並設 `gamesPerMatch=1`，要改成真正的 BO3 | 新的對打主程式，或在 Python 端產生換好的牌組 |
| 費用 | 每場比賽多 1～2 次呼叫，相對整局可以忽略 | 每個對戰組合 1 次，可以重複使用 |
| 能不能評估好壞 | 不能：LLM 駕駛一局約 16 分鐘（`docs/agent-pilot.md` 第 13 節實測），BO3 約 40 分鐘，局數太少 | 能：同一組對戰，換前和換後各跑幾百局比較 |

### 6.2 該給 LLM 看什麼

- 真人打完第一局，只知道對手打出過的牌；`SideboardAdvisor` 直接讀整副牌，等於偷看。
- 店家賽模擬裡，對手牌組可以當成「研究過環境的玩家都知道的牌表」，直接給整副比較簡單，也和 Forge 的做法一致。要更像真人，就只給第一局對局紀錄裡出現過的牌。這是設計選擇，實作前要決定。

### 6.3 有沒有用要靠量測

- 用第 5 節的方法：換好的牌組直接用現有的 `sim -n` 大量跑，跟主牌組比勝率。不需要真的打 BO3。
- 200 局的勝率標準誤約 ±3.5 個百分點；要看出 5 個百分點的差異，大約每組要 400 局。
- 換進來的牌也要跑現有的 `check_deck`：有 `AI:RemoveDeck` 標記的牌 Forge AI 不會用，換進去只會更差。

## 7. 建議做法

1. **店家賽第一版先不換備牌**：BO3 三局都用主牌組。配對、計分、同分排序在 Python 端做，每場比賽交給 Forge 打。
2. **對打程式預留換牌的接口**：換牌計畫（每個「我方 × 對手」一份，−N 卡名／+N 卡名）存在牌表以外的檔案，不改 `decks/*.txt`。
   要讓第二、三局的先後手正確（上一局輸家先手），用自訂的 Java 主程式打真正的 BO3，controller 覆寫 `sideboard()` 套用計畫（實驗的 `plan` 模式約 30 行）。
3. **計畫的來源可以有三種，用同一套量測比較**：使用者自己寫、LLM 每個對戰組合寫一次、`SideboardAdvisor` 自動算（免費，但第 5 節顯示可能換壞）。
4. **每份計畫上線前先跑 A/B**（第 5 節的方法）：換後勝率沒有比較好的計畫就不要用，或標示出來給使用者看。

## 8. 順帶發現

- **Forge 內建的瑞士制（`sim -t Swiss`）太簡化**：輪數固定是 ⌈log₂ 人數⌉（`TournamentSwiss.java:20`），不是 MTR 的對照表；沒有平手、沒有 OMW%／GW%／OGW% 同分排序、沒有決賽圈。店家賽的配對和計分最好由 DeckAnvil 在 Python 端自己做，Forge 只負責打每一場。
- **`sim -n` 第二局起由上一局的輸家先手**：同一批的所有局共用一個 `Match`，`GameAction.determineFirstTurnPlayer()` 讓上一局的輸家先攻，AI 一律選先手。第一局才擲硬幣。現有的勝率統計因此不是「先後手各半」，弱的一方先手的局數會比較多，勝率會稍微往 50% 靠。BO3 的第二、三局本來就是這個規則，所以對店家賽模擬反而是對的。
