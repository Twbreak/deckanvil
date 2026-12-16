# 回放 JSON 格式（`deckanvil-replay/1`）

viewer 回放的一局就是一份 JSON。目前有兩個產生來源：

- `src/deckanvil/java/forge-events` 錄製器：`results/replay-*/games/game-XXX.json.gz`，盤面完整。
- `src/deckanvil/viewer/textlog.py`：讀取時才從 forge-sim 的文字 log 轉換，盤面是近似的。

其他工具只要輸出同樣的格式，就能直接用 viewer 回放。有 LLM 駕駛的對局，同一個資料夾還有 `decisions.jsonl`（決策摘要，`log_index` 對應 `steps[].i`）和每局一個訓練檔 `game-XXX.pilot.jsonl.gz`（`deckanvil-pilot/1`，格式見 `docs/agent-pilot.md` 第 10.1 節）。回放是全知的（有雙方手牌），訓練請用訓練檔（`pilot.records.training_view`）。

## 設計原則

- **一步一個完整快照**：每一步（step）都附上當下的完整盤面，不存差異。前端可以任意跳步，不必從頭重算。檔案用 gzip 壓縮後，每局只有 10–30 KB。
- **一步對應一筆 log**：step 的 `kind`／`text` 就是 Forge GameLog 的一筆紀錄。`state` 是這筆紀錄**寫入當下**的盤面。抽牌之類沒有 log 的動作，會出現在下一步的盤面上。
- **欄位可以省略**：卡牌的布林值和選填欄位只在有意義時才寫出，例如沒橫置就不寫 `tapped`。
- **不知道就寫 `null`**：例如文字 log 看不到手牌，`hand` 就是 `null`；手牌是空的則是 `[]`。

## 最外層

```jsonc
{
  "schema": "deckanvil-replay/1",
  "source": "forge-events",      // 產生來源：forge-events／forge-log／其他工具自訂
  "approximate": false,          // true 表示盤面是推測的，viewer 會顯示提示
  "game": 0,                     // 這批對局裡的第幾局（從 0 開始）
  "seed": 42,                    // 這批的亂數種子，沒有就是 null；第 game 局實際用 gameSeed(seed, game)（見 ReplayRecorder.java）
  "players": [
    {"seat": 0, "name": "Ai(1)-Mono Red Aggro", "deck": "Mono Red Aggro"},
    {"seat": 1, "name": "Ai(2)-Azorius Control", "deck": "Azorius Control"}
  ],
  "result": {
    "winner": 1,                 // 勝方的 seat；平手或不明是 null
    "turns": 13,
    "ms": 2385,
    "timedOut": false,
    "error": null                // 對局中丟出例外時的訊息
  },
  "steps": [ /* Step，依時間順序 */ ]
}
```

`seat` 0 是我方（Forge 的 `Ai(1)`），`seat` 1 是對手。`name` 是 log 裡出現的玩家全名，前端用它把 log 裡的名字換成「我方／對手」。

## Step

```jsonc
{
  "i": 57,                       // 在 steps 裡的索引
  "kind": "STACK_ADD",           // Forge GameLogEntryType 的列舉名稱
  "text": "Ai(1)-Mono Red Aggro cast Lightning Strike targeting [Ai(2)-Azorius Control]",
  "state": { /* State */ }
}
```

`kind` 的值：`TURN`、`PHASE`、`MULLIGAN`、`LAND`、`MANA`、`STACK_ADD`、`STACK_RESOLVE`、`COMBAT`、`DAMAGE`、`LIFE`、`ZONE_CHANGE`、`DISCARD`、`EFFECT_REPLACED`、`PLAYER_CONTROL`、`GAME_OUTCOME`、`MATCH_RESULTS`、`INFORMATION`。其他工具可以自訂新的 kind，viewer 會原樣顯示。

## State

```jsonc
{
  "turn": 3,
  "active": 0,                   // 目前回合玩家的 seat；開局前是 null
  "phase": "MAIN2",              // Forge PhaseType 名稱，見下表；回合剛開始時可能是 null
  "players": [
    {
      "seat": 0,
      "life": 18,
      "poison": 0,
      "library": 49,             // 牌庫張數；不知道是 null
      "zones": {
        "hand": [ /* Card */ ],  // 不知道是 null
        "battlefield": [ /* Card */ ],
        "graveyard": [ /* Card */ ],   // 由舊到新
        "exile": [ /* Card */ ],
        "command": [ /* Card */ ]
      }
    }
  ],
  "stack": [                     // 由底到頂（最後一個最先結算）
    {"source": 81, "name": "Supreme Verdict", "controller": 1, "text": "Supreme Verdict - Destroy all creatures."}
  ],
  "combat": [                    // 只有戰鬥中才有
    {"attacker": 48, "defender": "p1", "blockers": [199]}
  ]
}
```

- 牌放在**控制者**那一側的 `battlefield`。被奪取控制權的牌會額外標 `controller`，它的值和所在那一側相同，`owner` 則是另一方。
- `combat[].defender`：攻擊玩家時是 `"p<seat>"`，攻擊鵬洛客或戰役時是那張牌的 `id`。

### Phase

| 值 | 中文 |
| --- | --- |
| `UNTAP` | 重置步驟 |
| `UPKEEP` | 維持步驟 |
| `DRAW` | 抽牌步驟 |
| `MAIN1` | 戰鬥前主階段 |
| `COMBAT_BEGIN` | 戰鬥開始步驟 |
| `COMBAT_DECLARE_ATTACKERS` | 宣告攻擊者步驟 |
| `COMBAT_DECLARE_BLOCKERS` | 宣告阻擋者步驟 |
| `COMBAT_FIRST_STRIKE_DAMAGE` | 先攻傷害步驟 |
| `COMBAT_DAMAGE` | 戰鬥傷害步驟 |
| `COMBAT_END` | 戰鬥結束步驟 |
| `MAIN2` | 戰鬥後主階段 |
| `END_OF_TURN` | 結束步驟 |
| `CLEANUP` | 清除步驟 |

## Card

```jsonc
{
  "id": 48,                      // 同一局內不變的識別碼（Forge card id）；推測出來的暫時 id 是字串，如 "x3"
  "name": "Soul-Scar Mage",      // 牌面朝下時是 null
  "tapped": true,                // 橫置
  "token": true,                 // 衍生物
  "faceDown": true,
  "power": 1, "toughness": 2,    // 只有生物才有（已計入所有效果）
  "damage": 1,                   // 本回合已受的傷害
  "sick": true,                  // 召喚失調（只在戰場上標示）
  "controller": 1,               // 控制者和擁有者不同時才寫
  "attachedTo": 93,              // 貼附在哪張牌上（靈氣、裝備）
  "counters": {"P1P1": 2}        // 指示物：鍵是 Forge CounterType 的名稱，值是數量
}
```

卡牌的費用、類型和規則敘述**不放在回放裡**。viewer 會用 `name` 去本機 Scryfall 快取查詢（`POST /api/cards`），所以回放檔可以保持精簡，也不含任何卡圖。

## 版本規則

- 新增選填欄位不必升級版本，讀取端要忽略不認得的欄位。
- 改變既有欄位的意義或刪除欄位時，`schema` 要改成 `deckanvil-replay/2`，變更紀錄寫在 [formats.md](formats.md)（所有輸出格式都記在那裡）。
- 專案改名前（mtgsim）錄的回放寫的是 `mtgsim-replay/1`，內容和 `deckanvil-replay/1` 完全相同，viewer 照樣讀。
