# Agent 駕駛（agent-pilot）設計

> 狀態：原型。第一階段決策（調度、主要動作含目標、攻擊、阻擋）與 `forge`、`claude`、`ollama` 三個後端已實作；`ollama` 已實際跑完 1 局（見第 13 節），`claude` 還沒用真的 API 跑過。`skill`、`human` 後端與第二階段決策還沒做。
> 依據：Forge 2.0.16 原始碼（tag `forge-2.0.16`）、`results/` 裡現有的 Forge 對局 log、Claude API 現行文件（2026-11 版）。

## 1. 目標與定位

讓 LLM 實際在 Forge 裡替一方做出牌決策。規則、合法性、法術力支付、結算都交給 Forge，模型只負責選擇。

- **Forge 內建 AI**：跑幾百局做勝率統計（現有的 `forge-sim`）。
- **LLM 駕駛**：跑少量局數做品質比較。同一個對局分別由 LLM 和 Forge AI 駕駛，看差多少；也能看 LLM 留下的理由，找出 Forge AI 不會打的牌。

LLM 不需要懂所有規則細節：每次決策只能從 Forge 列出的合法動作裡挑一個，選了不合法的東西會被擋下來。

## 2. 架構總覽

```
┌──────────────── Java（tools/agent-pilot/）────────────────┐      ┌──────── Python（src/mtgsim/pilot/）────────┐
│ AgentPilotMain（自己的 main，classpath 帶 Forge jar）      │      │ mtgsim pilot（CLI）                          │
│  ├─ LobbyPlayerAgent  extends LobbyPlayerAi               │      │  ├─ bridge：本機 TCP 伺服器，JSON lines      │
│  └─ PlayerControllerAgent extends PlayerControllerAi      │ TCP  │  ├─ prompt：盤面 → 文字、卡牌 Oracle 文字    │
│       ├─ 關鍵決策 → 列合法動作 → 問 bridge ─────────────────┼─────►│  ├─ backends：claude / ollama / skill /      │
│       │   ← 回答 → 驗證 → 執行（失敗就交給 super）         │◄─────┼──┤            human / forge（不呼叫 LLM）       │
│       └─ 其餘決策 → 直接用 PlayerControllerAi（Forge AI）  │      │  └─ log：decisions.jsonl、對局摘要          │
│ 另一方：一般 LobbyPlayerAi（Forge AI）                     │      └─────────────────────────────────────────────┘
└───────────────────────────────────────────────────────────┘
```

- Python 先開 bridge（`127.0.0.1` 的隨機埠），再啟動 Java 子行程，用 `--bridge 127.0.0.1:PORT` 告訴它連回來。
- 不用 stdin/stdout：Forge 會往 stdout 印大量 log，跟協定混在一起很難處理。用獨立的 TCP 連線比較乾淨，Forge log 照常寫進檔案。
- Java 端寫法跟視覺化那條線的 `tools/forge-events/ReplayRecorder` 一樣：無頭 `GuiDesktop`、`FModel.initialize`、自己建 `Match`。用 `javac -cp forge-gui-desktop-2.0.16-jar-with-dependencies.jar` 編譯，不需要 Maven。工作目錄必須是 `forge/`，才讀得到 `forge.profile.properties`（只讀，不改）。

### 為什麼繼承 `PlayerControllerAi`

`PlayerController` 有大約 100 個抽象方法：選目標、選模式、占卜、分配傷害、擲骰、投票、貼紙等等。如果直接繼承 `PlayerController`，每個方法都得自己實作。

改成繼承 `PlayerControllerAi`，只覆寫要交給 LLM 的那幾個方法，其他全部自動沿用 Forge AI。LLM 回答無效時，退回 Forge AI 也只要呼叫 `super.xxx()`。

`LobbyPlayerAi.createIngamePlayer()` 是 `public`，可以覆寫：

```java
class LobbyPlayerAgent extends LobbyPlayerAi {
    @Override public Player createIngamePlayer(Game game, int id) {
        Player p = new Player(getName(), game, id);
        p.setFirstController(new PlayerControllerAgent(game, p, this, bridge));
        return p;
    }
}
```

## 3. 決策點：要覆寫的方法、合法動作怎麼取得

### 3.1 主迴圈怎麼問決策

`PhaseHandler.mainLoopStep()` 每次給某位玩家優先權時，都會呼叫 `controller.chooseSpellAbilityToPlay()`：

- 回傳 `null` 代表讓過。
- 回傳一串 `SpellAbility`，就逐一呼叫 `playChosenSpellAbility(sa)`。
- 執行完之後，同一位玩家重新取得優先權（CR 117.3c），所以「一次只做一個動作，做完再問下一個」很自然。

上地也是 `SpellAbility`（`sa.isLandAbility()`），一樣走這條路。

### 3.2 第一階段要接管的決策（原型範圍）

| 決策 | 覆寫的方法 | 合法選項怎麼取得 | 執行與驗證 | 無效時 |
|---|---|---|---|---|
| 調度 | `mulliganKeepHand(Player, int)` | 手牌 `player.getCardsIn(Hand)`，選項只有留／洗 | 直接回傳 boolean | `super` |
| 調度後放回牌庫底 | `tuckCardsViaMulligan(hand, n)` | 手牌 | 檢查剛好 n 張、都在手上 | `super` |
| 主要動作（上地、施放、起動異能、讓過） | `chooseSpellAbilityToPlay()` | 見 3.3 | 見 3.3 | 整個決策交給 `super` |
| 選目標（主動施放時） | 併在上一列一起問 | `TargetRestrictions.getAllCandidates(sa, false)`，加上 `getMinTargets`／`getMaxTargets` | `sa.getTargets().add(...)`，再用 `sa.isTargetNumberValid()` 和 `game.getStack().hasLegalTargeting(sa)` 檢查 | 只讓 Forge AI 選目標：`getAi().canPlaySa(sa)` 會順便填目標 |
| 宣告攻擊 | `declareAttackers(Player, Combat)` | 自己的生物逐一用 `CombatUtil.canAttack(card, defender)`，防禦方用 `combat.getDefenders()`（玩家、鵬洛客、戰役） | `combat.addAttacker(card, defender)`，再用 `CombatUtil.validateAttackers(combat)` 檢查「必須攻擊」等限制 | 清空後呼叫 `super` |
| 宣告阻擋 | `declareBlockers(Player, Combat)` | 每個攻擊者 × 每個未橫置生物，用 `CombatUtil.canBlock(attacker, blocker, combat)` | `combat.addBlocker(...)`，再用 `CombatUtil.validateBlocks(combat, defender)`（回傳錯誤字串或 null） | 清空後呼叫 `super` |

### 3.3 主要動作的合法清單

Forge 自己的模擬 AI（`forge.ai.simulation.SpellAbilityPicker`）已經有一套列出候選動作的方法，直接照抄：

```java
CardCollection cards = ComputerUtilAbility.getAvailableCards(game, player);   // 手牌、戰場、可施放的墳墓場／放逐區等
List<SpellAbility> all = ComputerUtilAbility.getSpellAbilities(cards, player);
List<SpellAbility> cands = ComputerUtilAbility.getOriginalAndAltCostAbilities(all, player); // 含替代費用版本
// 逐一過濾：
//   跳過法術力異能（sa.isManaAbility()）——付費交給 Forge
//   sa.setActivatingPlayer(player)
//   sa.checkRestrictions(host, player) && sa.isLegalAfterStack() && sa.canPlay()
//   ComputerUtilCost.canPayCost(sa, player, false)      // 付得起
//   ComputerUtilAbility.isFullyTargetable(sa)            // 有合法目標
```

跟 Forge AI 的差別：Forge AI 會再問「這張牌我想不想打」（`canPlayAI`），LLM 駕駛不做這層篩選，只要合法就列出來。

執行時呼叫 `ComputerUtil.handlePlayingSpellAbility(player, sa, null)`。這是 Forge AI 自己施放咒語用的函式，會處理移到堆疊、付費（自動選要橫置哪些地）、觸發。所以 LLM 只要決定「打什麼、指定什麼」，不用管法術力怎麼付。

### 3.4 第一階段先交給 Forge AI 的決策

這些都繼承 `PlayerControllerAi`，不用寫任何程式。第二階段再依需要接管：

- 觸發式異能的目標（`chooseTargetsFor`）、可選觸發（`confirmTrigger`）
- 占卜、刺探（`arrangeForScry`、`arrangeForSurveil`）
- 因手牌上限而棄牌（`chooseCardsToDiscardToMaximumHandSize`）、效果要求的棄牌
- 搜尋牌庫（`chooseCardsForZoneChange`、`chooseSingleCardForZoneChange`）
- 選模式（`chooseModeForAbility`）、X 值（`announceRequirements`）、額外費用（`chooseOptionalCosts`）
- 「你可以……」類的確認（`confirmAction`）
- 戰鬥傷害分配、阻擋順序、法術力支付細節

依現有 log 的頻率估計，第二階段最值得接的是觸發目標、占卜／刺探和棄牌，每局合計約 3～10 次。

## 4. 什麼時候問 LLM（優先權停點）

每個步驟、每次堆疊有東西時，雙方都會拿到優先權。如果每次都問，一局會有好幾百次呼叫，所以先篩過再問。
停點可以調整：每組 LLM 設定有一個停點等級（網頁「設定 → LLM 駕駛」的拉桿，存在 `data/pilot-settings.json` 的
`stops` 欄位；CLI 用 `mtgsim pilot --stops`）。

不管哪個等級：

- **沒有合法動作就不問**：清單裡只剩「讓過」時，直接讓過。
- 調度、宣告攻擊、宣告阻擋不是優先權，每次都會問。
- 同一個優先權時點最多問 15 次，超過交給 Forge AI（避免無限迴圈）。

| 等級 | 停點 |
|---|---|
| `minimal` 精簡（預設） | 自己的主要階段 1、2；雙方宣告阻擋之後；對手的結束步驟；對手的咒語或異能在堆疊上時 |
| `standard` 加強 | 精簡全部，加上：自己的戰鬥開始、自己宣告攻擊之後、對手的維持步驟、對手的戰鬥開始、對手宣告攻擊之後 |
| `full` 完整 | 每次拿到優先權都問（包括抽牌步驟、戰鬥傷害、自己的咒語還在堆疊上時） |

實作：等級定義在 `src/mtgsim/pilot/settings.py` 的 `STOP_LEVELS`，Python 把停點清單用
`--stops 座位=停點,停點,...` 傳給 Java；Java 端 `tools/agent-pilot` 的 `StopPoints` 判斷。停點的寫法：

- `own:階段`／`opp:階段`：堆疊是空的、在自己／對手回合的這個步驟。階段是 Forge 的 `PhaseType` 名稱
  （`UPKEEP`、`DRAW`、`MAIN1`、`COMBAT_BEGIN`、`COMBAT_DECLARE_ATTACKERS`、`COMBAT_DECLARE_BLOCKERS`、
  `COMBAT_FIRST_STRIKE_DAMAGE`、`COMBAT_DAMAGE`、`COMBAT_END`、`MAIN2`、`END_OF_TURN`）。宣告攻擊之後的
  戰鬥步驟只有真的進入戰鬥時才算。
- `stack:opp`／`stack:own`：堆疊最上面是對手／自己的咒語或異能。
- `all`：每次都問。

實測（不呼叫 LLM、Mono-Blue Towns 對 Azorius Control，每個等級 2 局，換算每回合的提問次數）：精簡 3.1、加強 4.5、完整 8.2，
也就是加強約 1.5 倍、完整約 2.5～3 倍。

要加新的等級，只要改 `STOP_LEVELS`（和網頁顯示用的 `STOP_POINT_LABELS`），不用改 Java。

## 5. 盤面與隱藏資訊

每次決策時，由 Java 從 `Game` 物件組出盤面 JSON，只放這位玩家看得到的東西：

- **自己**：手牌全部、牌庫張數、墳墓場、放逐區、法術力池、生命、毒性指示物。
- **對手**：手牌張數；牌庫張數；墳墓場、放逐區全部。面朝下的牌用 `CardView.canBeShownTo(myPlayerView)` 判斷，看不到的只寫「面朝下 2/2」。
- **戰場**：雙方永久物，包含橫置、召喚失調（`isSick()`）、指示物、目前攻防、傷害、貼附對象、控制者與擁有者是否相同。
- **堆疊**：每個物件的來源、控制者、敘述（`getStackDescription()`），以及已選的目標。
- **戰鬥**：攻擊者與防禦對象、已宣告的阻擋。
- **回合資訊**：第幾回合、誰的回合、哪個步驟、這回合是否已經上過地。
- **最近發生的事**：上次決策之後的 GameLog 紀錄（不含隱藏資訊），例如「對手施放了 X」「Y 被消滅」。

Oracle 文字用 Forge 自己的牌面文字（`Card.getAbilityText()` 或 `CardView` 的 Oracle 文字）。好處是衍生物、轉化、變身後的牌面也有，而且和 Forge 實際執行的版本一致。Python 端的 Scryfall 快取當作補充，例如對手墳墓場裡的牌。

欄位命名盡量跟視覺化那條線的回放快照（`mtgsim-replay/1`：`id`、`name`、`tapped`、`sick`、`power`、`toughness`、`counters`、`attachedTo`）一致，方便之後合併。

## 6. Bridge 協定（JSON lines）

Java → Python，每次決策一筆：

```json
{"type": "decide", "id": 17, "kind": "priority",
 "game": 1, "turn": 5, "phase": "MAIN1", "active": "me",
 "state": { "...": "見第 5 節" },
 "recent": ["Opponent cast Counterspell targeting Lightning Strike", "..."],
 "actions": [
   {"id": "pass", "text": "讓過"},
   {"id": "a1", "kind": "land", "card": 112, "text": "上地：Mountain"},
   {"id": "a2", "kind": "spell", "card": 87, "text": "施放 Lightning Strike {1}{R}",
    "targets": [{"slot": 0, "min": 1, "max": 1,
                 "candidates": [{"ref": "p2", "text": "對手"}, {"ref": 45, "text": "Lyra Dawnbringer 5/5"}]}]},
   {"id": "a3", "kind": "ability", "card": 60, "text": "起動 Castle Embereth：{1}{R}{R},{T}: ..."}
 ]}
```

Python → Java：

```json
{"type": "answer", "id": 17, "action": "a2", "targets": [[45]],
 "reason": "先處理 Lyra，否則下回合攻擊加上系命會讓我追不上",
 "notes": "對手手上還有 2 張牌，留著 4 費以上的反制可能性"}
```

- `kind` 有 `mulligan`、`tuck`、`priority`、`attack`、`block`。攻擊的回答是 `[{"attacker": 12, "defender": "p2"}, ...]`，阻擋是 `[{"blocker": 30, "attacker": 12}, ...]`。
- `notes` 是 agent 留給自己的筆記（上限約 300 字），下次決策時原樣放回 prompt。這樣不用帶整局對話紀錄，也能記得「對手剛才秀出了什麼牌」「這回合打算怎麼打」。
- Java 收到回答後一定重新驗證，不信任 Python 端。

## 7. 後端（使用者可選）

用 `--pilot` 選後端，同一套 bridge 和 prompt：

```powershell
uv run mtgsim pilot decks/a.txt gauntlet/b.txt --pilot claude --model claude-sonnet-5-5 --effort medium
uv run mtgsim pilot decks/a.txt gauntlet/b.txt --pilot ollama --model gemma4:26b
uv run mtgsim pilot decks/a.txt gauntlet/b.txt --pilot skill      # 由 Claude Code 駕駛，見 7.3
uv run mtgsim pilot decks/a.txt gauntlet/b.txt --pilot forge      # 不呼叫 LLM，所有決策退回 Forge AI，用來測整條流程
uv run mtgsim pilot decks/a.txt gauntlet/b.txt --pilot human      # 在終端機自己選，除錯用
```

### 7.1 `claude`：Claude API

- 套件：`uv add anthropic`（官方 Python SDK）。
- 認證：`ant auth login`（Claude Console 帳號，跟 claude.ai 不同），或設定 `ANTHROPIC_API_KEY`。
- 預設模型 `claude-sonnet-5-5`、effort `medium`（2026-12-10 跟使用者確認），可以用 `--model`、`--effort` 換成 `claude-opus-5-5` 或 `claude-haiku-5-5`。
- 思考：Sonnet 5.5 和 Opus 5.5 都用 `output_config.effort`（`low`／`medium`／`high`）控制深度與費用，程式一律明確設定。
- 輸出格式：用結構化輸出（`output_config.format` 的 JSON schema），固定欄位 `action`、`targets`、`reason`、`notes`。schema 每次都一樣，不會讓快取失效；合不合法由 Java 驗證。
- 提示快取：
  - **固定前綴**（快取，5 分鐘 TTL）：系統提示（協定說明、出牌原則），加上這局雙方牌表裡所有卡牌的 Oracle 文字。自己的牌表是公開資訊；對手的牌只列「已經看過的牌」，放在不快取的部分。
  - **每次變動的部分**：盤面、合法動作、最近事件、筆記。
  - 每局的呼叫間隔遠小於 5 分鐘，快取會一直有效。
- 拒答處理：Sonnet 5.5／Opus 5.5 預設開啟伺服器端 fallback（`server-side-fallback-2026-07-01` beta，`fallbacks: "default"`）。如果還是拒答，這個決策交給 Forge AI（見第 8 節）。

### 7.2 `ollama`：本機模型

- 這台電腦已經裝了 Ollama，顯示卡是 RTX 5070 Ti（16 GB VRAM），能跑 14B 左右的模型，量化過的 20～32B 模型也勉強可以。
- 用 Ollama 的 `/api/chat`，加上 `format`（JSON schema）強制輸出格式。小模型最常見的問題就是格式跑掉，這樣可以大幅減少。
- 預設模型 `gemma4:26b`，用 `--model` 換；`--ollama-host` 指定別台機器。有思考能力的模型會自動開 `think`（gpt-oss 吃 `--effort` 的 low／medium／high，其他模型 `low` 以外都開）。
- 系統提示（含牌表）每次都一樣、放在最前面，Ollama 會重用這段前綴的 KV 快取。
- 一批對局打完會呼叫 `keep_alive: 0` 卸載模型，把 VRAM 還回來。
- OpenAI 相容端點（LM Studio、llama.cpp server）還沒做。
- 實測（第 13 節）：免費，但每次決策約 30 秒，比 API 慢；打牌品質比 Forge AI 差。適合用來跑流程，或比較「小模型 vs 大模型 vs Forge AI」，不適合大量重複測試。

### 7.3 `skill`：由 Claude Code 駕駛

不呼叫 API，讓一個 Claude Code session 當駕駛，用的是使用者自己的 Claude 訂閱。

- bridge 改成排隊模式：決策進來就放著，等外部來拿。
- 新增兩個指令：
  - `uv run mtgsim pilot next`：等下一個決策，印出盤面和合法動作（跟 API 版同一份 prompt）。
  - `uv run mtgsim pilot answer '{"action":"a2",...}'`：送出回答。印出驗證結果，不合法就說明原因。
- 寫一個專案 skill `.claude/skills/mtg-pilot/SKILL.md`，教 Claude Code：開局、反覆 `next` → 判斷 → `answer`、對局結束後寫摘要。
- 優點：不用 API key、不另外計費；可以邊打邊跟使用者討論「為什麼這樣打」。
- 缺點：每個決策要兩次工具呼叫，加上思考，大約 20～40 秒；一局 40～80 個決策要 20～50 分鐘。整局的盤面都會累積在 session 的對話裡，長局可能觸發自動摘要。適合看幾局、討論打法，不適合跑統計。

## 8. 無效回應怎麼處理

分三層，任何一層失敗都不會讓對局卡住或打出不合法的牌：

1. **格式**（Python 端）：JSON 解析失敗、缺欄位、`action` 不在清單裡、目標不在候選清單裡。
   → 帶著錯誤訊息重問一次（API：在對話後面加一則說明錯誤的訊息，前綴快取不受影響）。
2. **規則**（Java 端）：格式正確但 Forge 判定不合法，例如攻擊組合違反「必須攻擊」、目標數量不對、施放後 `hasLegalTargeting` 失敗。
   → 把 Forge 的錯誤訊息回傳給 Python，重問一次。
3. **退回 Forge AI**：重問後還是無效、API 錯誤（SDK 已自動重試 2 次）、逾時（API 預設 90 秒、本機模型 120 秒、skill 模式不限）。
   → 這個決策交給 `super.xxx()`，也就是 Forge AI。

每次退回都記在 log 的 `fallback` 欄位，對局摘要會統計次數。一局退回超過 5 次（可以設定），這局就標記為「LLM 駕駛不完整」，比較時預設排除。

施放後才失敗的情況（例如付完費才發現目標不合法）由 Forge 處理：`MagicStack` 會退還法術力、把牌放回原處，跟 Forge AI 失敗時一樣。

## 9. 呼叫次數、費用與速度估計

### 9.1 每局呼叫次數

從 `results/forge-20261210-211013` 的 Forge AI 對局 log（各 20 局）統計，每局平均：

| 對局 | 總回合數 | 上地 | 施放 | 起動異能 | 攻擊的生物 |
|---|---|---|---|---|---|
| Mono Red vs Azorius Control | 20.2 | 6.5 | 11 | 1 | 4.2 |
| Mono-Blue Towns vs Azorius Control | 30.6 | 11.3 | 16.6 | 8.9 | 2.7 |

總回合數是雙方合計，所以每位玩家自己大約有 10～15 個回合。換算成 LLM 駕駛那一方的呼叫次數：

| 來源 | 每局次數 |
|---|---|
| 調度 | 1～2 |
| 主要階段動作（每個動作一次，加上每個主要階段最後的「讓過」；沒有合法動作的階段不問） | 25～45 |
| 宣告攻擊 | 6～10 |
| 宣告阻擋 | 3～8 |
| 對手回合的瞬間窗口（只有手上有瞬間類動作才會問） | 0～20 |
| 重問 | 約 5% |
| **合計** | **約 40～80，取 60 估算** |

### 9.2 每次呼叫的 token

- 快取前綴：約 6,000（系統提示約 1,500，加上 20～30 種牌的 Oracle 文字）
- 每次新輸入：約 3,000（盤面、合法動作、最近事件、筆記）
- 輸出（含思考）：effort `low` 約 300、`medium` 約 800、`high` 約 2,000

這些是估計值，原型做好後會用 `count_tokens` 和實際的 `usage` 校正。

### 9.3 費用（每局 60 次呼叫，美元）

價格：Opus 5.5 輸入 $4／輸出 $20／快取讀取 $0.20（每百萬 token），Sonnet 5.5 是 $2／$10／$0.10，Haiku 5.5 是 $0.10／$0.50。

| 模型 | effort low | effort medium | effort high |
|---|---|---|---|
| `claude-opus-5-5` | $1.15 | $1.75 | $3.20 |
| `claude-sonnet-5-5` | $0.58 | $0.88 | $1.60 |
| `claude-haiku-5-5` | — | 約 $0.05 | — |
| `ollama`（本機） | $0 | $0 | $0 |
| `skill`（Claude Code） | 算在訂閱的用量裡 | | |

- 每局第一次寫入快取約 $0.03（Opus），可以忽略。
- 新輸入的 3,000 token 是大宗：Opus medium 每次約 $0.012 輸入、$0.016 輸出。想省錢優先壓縮盤面描述，其次降 effort。
- 比較實驗的規模參考：一個對局各跑 20 局，Sonnet medium 約 $18，Opus medium 約 $35。

### 9.4 速度

| 後端 | 每次決策 | 每局（60 次） |
|---|---|---|
| Opus 5.5 medium | 6～15 秒 | 6～15 分鐘 |
| Sonnet 5.5 medium | 4～10 秒 | 4～10 分鐘 |
| Haiku 5.5 | 1～3 秒 | 1～3 分鐘 |
| Ollama gemma4:26b（RTX 5070 Ti，實測） | 平均 31 秒（12～77 秒） | 實測 31 次決策 16 分鐘 |
| skill 模式 | 20～40 秒 | 20～50 分鐘 |

- Forge AI 那一方的思考時間每局只有幾秒，可以忽略。
- 可以同時跑多局：每局一個 Java 行程（約 3 GB RAM），這台電腦能開 4～6 個。API 會受速率限制，本機模型同時只能跑一個請求比較實際。
- 現有 `forge-sim` 的 120 秒逾時會把 LLM 對局判和局，所以 `AgentPilotMain` 不用 `SimulateMatch` 的逾時機制。改成每個決策各自逾時，整局另設上限（預設 2 小時）。

## 10. Log 與輸出

每次執行寫一個資料夾 `results/pilot-YYYYMMDD-HHMMSS/`：

- `decisions.jsonl`：每次決策一行。包含局數、回合、步驟、類型、合法動作清單、選擇、理由、筆記、後端與模型、token 用量、耗時、是否重問、是否退回。
- `game-NNN.log`：Forge 原始 GameLog（跟 `forge-sim` 相同格式，現有的解析程式可以直接用）。
- `summary.json`：勝負、回合數、每局呼叫次數、總 token、總費用、退回次數。

跟視覺化那條線的關係：每筆決策記錄當時的 GameLog 序號（對應回放 JSON 的 `steps[].i`），之後回放檢視器可以把「LLM 在這一步選了什麼、為什麼」疊上去。如果 `docs/replay-schema.md` 定案，可以加一個選項，直接輸出含 `decisions` 欄位的 `mtgsim-replay/1` JSON。這需要兩邊對一下欄位，不在原型範圍內。

## 11. 原型範圍與步驟

完成條件：用 LLM 駕駛一方，完整跑完 1 局，對手是 Forge AI。

1. **Java 骨架**：`AgentPilotMain`、`LobbyPlayerAgent`、`PlayerControllerAgent`。先接 `--pilot forge` 跑通（所有決策都問 bridge，bridge 一律回答「交給 Forge AI」）。這一步可以驗證盤面 JSON、合法動作清單和整條通訊。
2. **Python bridge 與 CLI**：`mtgsim pilot` 子指令（`cli.py` 只新增）、TCP bridge、log 輸出。
3. **第一階段決策**：調度、主要動作（含目標）、攻擊、阻擋，加上第 8 節的驗證與退回。
4. **`claude` 後端**：prompt、提示快取、結構化輸出、費用統計。
5. 跑 1 局完整對局，檢查 log 和費用估算是否準確。
6. `ollama` 已完成；`skill`、`human` 後端，以及第二階段決策，原型確認可行後再做。

預估工作量：步驟 1～5 大約 1～2 天。最大的不確定性在步驟 3 的目標選擇：多目標、有子異能的咒語結構比較複雜，原型先支援常見情況，太複雜的目標選擇直接交給 Forge AI。

## 12. 需要確認的事

1. **比較實驗的預設模型和 effort**：Opus 5.5 medium（品質優先，每局約 $1.75），還是 Sonnet 5.5 medium（每局約 $0.88）？
2. **原型的後端**：先做 `claude` 加 `forge`（流程測試），`ollama` 和 `skill` 放第二步？還是原型就要包含其中一個？
3. **第一階段決策範圍**（3.2 節）：調度、主要動作（含目標）、攻擊、阻擋，這樣夠嗎？
4. **對手回合的停點**（第 4 節）：預設只在回應、對手宣告阻擋後、對手結束步驟問，可以嗎？
5. **API 認證**：要用 `ant auth login` 還是 `ANTHROPIC_API_KEY`？（用 `ant auth login` 的話，如果 Claude Code 提示自己的 `/login` 快到期，要先重新 `/login`，避免 Claude Code 改用這組 Console 憑證而另外計費。）

## 13. 原型實測紀錄

### 2026-12-10：gemma4:26b（Ollama）駕駛 Mono Red，對 Forge AI 的 Azorius Control

指令：`uv run mtgsim pilot decks/example-mono-red.txt gauntlet/example-azorius-control.txt --pilot ollama --seed 1`

- 結果：Forge AI 獲勝，雙方合計 28 回合，16 分鐘。對手最低被打到 4 點。
- 決策 31 次（priority 26、attack 4、mulligan 1），**全部是合法回答**：沒有重問，也沒有退回 Forge AI。結構化輸出加上 Java 端的驗證，格式問題等於零。
- 速度：平均 30.6 秒，中位數 28.9 秒，最慢 77 秒（第一次含載入模型 48 秒）。prompt 平均約 3,900 token、最多 6,800；輸出平均 140 token。
- 打得好的地方：第 1 回合下 Swiftspear 就攻擊；知道對手掉血後 Light Up the Stage 可以用 Spectacle 費用；用 Play with Fire 打掉 Teferi；從 Light Up the Stage 放逐的牌打地。
- 打錯的地方：
  - 以為場上的 Portable Hole 會放逐之後才進場的 2 費以下生物，第 9 回合因此一度不敢下生物；第 19 回合把 Eidolon 當成 3 費。都是讀錯規則敘述，不是流程問題。prompt 已加一行說明觸發式能力只觸發一次。
  - 沒有目標的動作也會填 targets（引擎會忽略）。prompt 已說明沒有目標就給 []。
- 沒測到：阻擋（對手攻擊時我方都沒有能擋的生物）、重問流程。
- 另外：這台的 `gpt-oss:20b` 模型檔在 Ollama 0.32.9 載入失敗（`tensor ... size overflow`），可能要重新 `ollama pull`。

## 14. 網頁整合（分支 claude/pilot-web）

`mtgsim viewer` 的網頁可以直接讓 LLM 駕駛：

- **對打頁**：我方、對手各有一個「駕駛」選單，選 Forge AI 或任何一組 LLM 設定；兩邊都選 LLM 就是 LLM 對 LLM。有 LLM 時一次最多 10 局，進度區即時列出每個決策（選擇、理由、秒數、費用、有沒有被引擎拒絕），可以隨時按「停止」，已經打完的局會保留。
- **設定 → LLM 駕駛**：可以存多組設定（`data/pilot-settings.json`，不進 git），每組有後端（Ollama／Claude API）、模型（Ollama 自動列出本機已安裝的模型）、思考強度、Ollama 位址、context 長度、每次決策逾時、附加打牌指示（加進系統提示）。「測試」用固定盤面（對手剩 3 點生命、手上有 Lightning Strike）問一次，顯示回答、理由、耗時、費用和完整 prompt。頁面上方顯示 Ollama 連線狀態和有沒有偵測到 Claude 憑證；API key 不經過網頁。
- **錄製**：LLM 對局一樣用 `ReplayRecorder` 錄完整回放。`--bridge`／`--agent N` 讓指定座位改用 `AgentSeats` 建立的 LLM 控制器。決策寫在結果資料夾的 `decisions.jsonl`，`log_index` 對應回放的 `steps[].i`，`/api/replay` 會把那一局的決策放在 `decisions` 欄位（回放畫面還沒顯示）。
- **CLI**：`mtgsim pilot` 給兩次 `--seat`（`--seat 0 --seat 1`）時雙方都由 LLM 駕駛，但目前兩邊只能用同一個後端設定。

雙方都是 LLM 時，每個座位各有一個後端實例（各自的筆記和已知牌），bridge 依決策請求裡的 `seat` 轉給對應的後端。

## 15. skill 模式與匯出分析檔

- **skill 模式（選用）**：`SkillBackend`（`src/mtgsim/pilot/skillqueue.py`）把每個決策寫成 `data/pilot-queue/pending/<id>.json`，等 `answers/<id>.json`。Claude Code 用 `.claude/skills/mtg-pilot` 的流程反覆執行 `mtgsim pilot-wait`（印出題目，每局第一題附系統說明和牌表）與 `mtgsim pilot-answer <id> '<JSON>'`。`pilot-answer` 會檢查欄位齊全；引擎拒絕時下一題是同一決策的 `-a2`，附拒絕原因。沒人答題時每題逾時（預設 600 秒）交給 Forge AI。對局結束時 `state.json` 變成 `done`，`pilot-wait` 回傳 exit code 3。
  - 優點：不需要 API key 或顯示卡，用 Claude Code 自己的額度。缺點：一定要開著 Claude Code 答題，一局約 60 題，每題要一次工具往返。
  - 2026-12-11 實測：調度、放牌庫底、主要動作、故意答非法 id 後收到拒絕並重問，流程都正常。
- **匯出分析檔**：`src/mtgsim/export.py` 用 viewer 的 `load_replay` 讀回放（錄製器或文字 log 都可以），輸出 Markdown：分析指示 → 牌表 → 勝負表 → LLM 統計 → 每局逐回合（回合開始列生命、雙方手牌、戰場；略過 PHASE／MANA；牌的實體編號和觸發的附加資訊去掉；玩家名換成「我方／對手」），LLM 決策依 `log_index` 插在對應的 log 前。網頁 `GET /api/export/{run}?game=…`，CLI `mtgsim export`。一局約 1–2 萬字。

