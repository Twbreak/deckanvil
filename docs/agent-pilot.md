# Agent 駕駛（agent-pilot）設計

> 狀態：原型。第一階段決策（調度、主要動作含目標、攻擊、阻擋）與 `forge`、`claude`、`ollama`、`openai`（OpenAI 相容伺服器）四個後端已實作；`ollama` 已實際跑完 1 局（見第 13 節），`claude` 還沒用真的 API 跑過。檢索、棄牌、犧牲、占卜、刺探、效果選牌與觸發決策已接入（見 3.4）。Claude Code 不駕駛對局，只用來分析（見第 15 節）。
> 依據：Forge 2.0.16 原始碼（tag `forge-2.0.16`）、`results/` 裡現有的 Forge 對局 log、Claude API 現行文件（2026-11 版）。

目前分支的交付範圍、驗證結果和待辦事項見 [LLM 駕駛開發進度](pilot-progress.md)。

## Forge AI 還會在哪裡介入（Forge 2.0.16）

以下盤點以 `PlayerControllerAgent.java` 和安裝版的 `PlayerControllerAi` 為準。這些是可能走到的路徑，沒有量測出現頻率。

| 時機 | 控制權與影響 |
|---|---|
| 列出動作前 | `legalActions` 按卡片 ID 分開列出，付費版本由駕駛選。列舉和執行前共用 `ActionDetails.affordable`。法術力異能由支付流程處理；要選別的牌付費的（Bolg's Company 犧牲另一個哥布林）`pay` 寫不了，所以列成動作。檢查時拋例外的動作可能漏列。 |
| 優先權 | `StopPoints.shouldAsk` 沒開的窗口自動讓過。相同回合、階段與堆疊大小連續超過 15 次會轉交 AI。前者是設定，後者是防迴圈保護。 |
| 選擇施放細節 | `ActionDetails.leftToForge` 的對手或隨機選擇，以及列選項拋例外的牌會走 `getAi().canPlaySa`。AI 判斷不是 WillPlay 就拒絕。規則指定的選擇者仍應保留，應拆開處理 AI 對施放意願的判斷。 |
| 支付 | 駕駛在 `pay` 逐項寫出橫置哪個來源、產什麼顏色、用池裡哪一點、付不付生命、召集或即興橫置哪些牌，Forge 只照著付（3.3.1）。效果要求的法術力費用（觸發異能結算時的費用，例如「付 {2}{R} 任意次」）在付的當下問駕駛次數和明細；守護走「除非支付」。還沒接管：自己要付法術力的法術力異能（過濾地）、一次產多種組合的異能（`specifyManaCombo`）、掘穴、合併施放。 |
| 結算 | 駕駛決定檢索、棄牌、犧牲、占卜與可選觸發確認（見 3.4）。駕駛也決定觸發的模式和目標、刺探、效果選牌及移區排序。 |
| 繼承的決策 | 選顏色、數字、牌名、二選一、取代效應等已改問駕駛（`pilot.player_choices`）。還沒接管：擲骰重骰、黏貼、Attractions、協力付費、出價、換備牌。 |
| 接管 | 明確委派、後端錯誤、斷線或兩次無效答案走 AI。攻防沒有候選也會走父類別。分支重跑在指定動作後交給 AI，這是模擬策略，與實戰分開。 |

**已修正的旅法師案例**。Forge 2.0.16 的 `ComputerUtilCost.canPayCost(sa, me, false)` 會把用完忠誠度的固定費用視為策略選擇。對手沒有生物時一律拒絕，有生物時有一半機率拒絕。現在不經過這個判斷。`tests/test_forge_integration.py` 用 Gideon, Ally of Zendikar 驗證兩種盤面，確認進場就能用 4 點忠誠度換徽記。

### 沙盤推演（MCP 戰術推演）

在駕駛設定勾選「沙盤推演」，或在 `deckanvil pilot` 加上 `--tactics`。設定檔對應 `"tactics": true`，預設關閉。適用於經錄製器進行的 Claude、Ollama 和 OpenAI 相容模型對局。店家賽的多局換備牌模式尚未接入。

模型在拿到優先權時可直接回答，或先用 `simulate` 列出要比較的路線。每條路線從該題的實戰狀態開始。以下省略無關的空欄位，假定 a1 是 Sparkmage Apprentice。

```json
{"simulate":[
  [{"kind":"priority","action":"a1","pay":["11:R"]},{"kind":"trigger_choices","targets":[["p1"]]}],
  [{"kind":"priority","action":"pass"}]
]}
```

駕駛程式把結構化輸出轉成 MCP `tools/call`，呼叫 `forge_simulate`。工具接收 `lines`，只在這次決策的本機 HTTP 工作階段內可用。每次最多四條路線，每條最多十二步。推演次數和格式修正次數分開算（見下方「決策協議」），任一種用完就只接受實戰答案。若模型仍送出推演要求，駕駛會讓過並保留原筆記。每輪會另外啟動 JVM，模型用量、耗時和費用合併計入該決策。訓練檔的 `response.tactical_prompt` 可查模型最後看到的假設盤面。

- 錄製器在另一個 JVM 用原種子重播歷史，逐題比對觀測與結果。對手的難度和風格跟實戰一樣。「普通」以上的 Forge AI 試算有時間限制，同一局重播不保證選得一樣；分歧時放寬試算時間再試一次，還是對不上就回 `diverged`，那一題只能直接決定。到達分岔點才重發不可見手牌與牌庫，保留已知牌。同一題各條路線和第二輪使用同一個假設種子。推演中的抽牌不能當成實戰資訊。
- 推演沿用原本的模式、目標、支付與選牌驗證。未指定假設回應時雙方讓過堆疊上的回應。到達己方下一個空堆疊優先權時回傳 `resolved`、盤面及可選動作。可以把下一個 priority 接在原路線後繼續推演。讓過空堆疊時可能進入下一個步驟。
- `needs_choice` 表示還需要己方決定，將指定 kind 的答案接在原路線後重送。下一步的種類跟引擎問的不同時也停在那裡（prompt 第 31 版起；以前整條路線作廢），`stopped` 寫明第幾步、現在要決定什麼，`line` 只留走過的步驟。寫了 `attack`、`block` 的路線，中間沒寫到的優先權自動讓過，並打到戰鬥傷害結算。停在 `needs_choice` 時，`line` 會補上自動讓過的步驟，接續時才會停在同一個時機。對手的阻擋、犧牲等選擇由 Forge AI 代選。非法動作、無法重播、超時和已知仍需 AI 代選的特殊選擇各自回報狀態，不會當成已結算。未接管的特殊卡牌機制仍可能走 Forge 內部處理。
- 模型最後必須用原題的動作 ID 作答。只有實戰回答會送進原對局，推演中提議的筆記會撤回。離線分支評測仍使用原本的 AI 續打流程。
- 路線格式錯誤（`tactics.PlanError`）在下一次提示寫出錯誤物件和具體原因，例如未知路線編號、扁平和進階格式混用、步驟缺 `kind`、不支援的 `kind`、超過四條，以及 `forge_simulate` 本身的步驟檢查。這些訊息只用固定文字或模型自己填的值。重播、連線或引擎的錯誤只回「推演失敗」或「無法完成推演」，不把內部訊息放進提示。

#### 決策協議（prompt 第 23 版起）

小模型用來驗證規格能不能跑通，大模型之後沿用同一套。協議有四個部分，都不分後端：

**錯誤物件**（`pilot/errors.py`）。引擎退回答案的原因分類成

```json
{"code": "INSUFFICIENT_MANA", "field": "pay", "retryable": true, "missing": "{1}"}
```

`code` 是固定的代碼（清單和意思在 `errors.CODES`），`field` 是要改的回答欄位，`retryable` 是 false 時這個動作現在做不到（`ACTION_UNAVAILABLE`），要換動作或讓過。細節只放規則表用正規式抽出的費用符號或整數，選牌、排列和重複阻擋另外附錯的編號（第 24 版起）：`missing_ids` 是漏掉的、`duplicate_ids` 是重複的、`unknown_ids` 是不在候選裡的，從這一題的候選和模型上一次的答案算出來（`errors.explain`），紀錄不用多存。推演裡只有接續補選（`resume`）的路線附編號，因為只有它知道退回的是哪一步。分類在 Python 端照 Java 訊息的固定開頭做，Java 不用改，舊紀錄也能重算；`test_pilot_errors.py` 會掃 Java 原始碼，新的驗證訊息沒有規則就失敗。同一種物件出現在四個地方：

| 地方 | 怎麼出現 |
|---|---|
| 實戰重問 | prompt 的「你上一次的回答被引擎拒絕」多一行 `錯誤：{…}`，在原因上面。從 `req["error"]` 算，紀錄不用多存欄位 |
| 推演結果 | `illegal`、`not_played` 的路線附 `error`，取代第 22 版只有付款的 `payment` 字串，而且不放 Java 原文 |
| MCP 工具錯誤 | `isError` 時 `structuredContent.error` 是 `INVALID_PLAN_FORMAT`，`message` 是可以原文給模型的說明 |
| 外部策略伺服器 | 請求最外層的 `error_info`（見 [policy-server.md](policy-server.md)） |

**四種次數**。實戰重問由 Java 管（`MAX_ATTEMPTS`，評測 5 次、平常 2 次），重問時只要求改正答案，不重開推演。推演裡分三種：送新路線去 Forge 的推演最多 2 次（`prompt.MAX_SIMULATIONS`，工具自己失敗也算一次，避免一直重送），請求格式不對、沒有執行就退回的最多 2 次（`MAX_FORMAT_FIXES`，包括 intent 和 simulate 對不上、`PlanError`、工具回 `INVALID_PLAN_FORMAT`），只接續原有路線（`resume`／`repair`）的最多 4 次（`MAX_CONTINUATIONS`，第 31 版起，以前算在推演次數裡）。提示寫出三種各剩幾次。格式修正用完，或推演用完又沒有路線可以接續，就只問實戰答案。沒有執行的請求列在「以下推演請求沒有執行」，不佔路線編號；路線結果帶 `line_id`，`resume`／`repair` 用它。`response.budget` 記下三種各用了幾次，`response.plan_errors` 記下沒有執行的請求。

**每題最小 schema**。答案格式只有 `reason`、`notes` 和這種決策的欄位（`prompt.answer_schema(kind)`），例如調度只有 `keep`。推演進階格式的每一步依 `kind` 分開，`kind` 是單值 enum，只帶那種決策的欄位。三個後端都用同一份；Claude 再拿掉 API 不支援的長度限制。

**排列類的通用格式**（`pilot/protocol.py`，第 24 版起）。占卜、刺探、`order`、`trigger_order` 都是「每個候選剛好用到一次」，共用一個欄位：

```json
{"arrange": [{"id": 52, "to": "top"}, {"id": 51, "to": "bottom"}]}
```

- `id` 一律是這一題候選清單每行開頭方括號裡的數字。說明文字裡提到的牌寫成「牌 71」，不用方括號，一題才不會有兩種編號。
- 每個候選一項，陣列順序就是順序，有不同去處時寫 `to`（占卜是 `top`／`bottom`，刺探是 `top`／`graveyard`，排序沒有）。分組和排序在同一個陣列裡，不會互相矛盾。
- 模型填這個格式，`protocol.to_engine` 轉成引擎的欄位（`cards`、`bottom`、`graveyard`、`modes`）。Java、紀錄的 `answer`、外部策略伺服器和 `forge_simulate` 都沒有改。轉換只搬位置：漏掉或重複的照樣送給引擎退回，不替模型補。訓練目標要從紀錄的 `answer` 還原成模型的寫法時，用 `protocol.from_engine(kind, answer)`。
- schema 有兩種鬆緊，形狀相同。`Backend.question_schema` 是 `True` 的後端（Ollama、OpenAI 相容）把這一題的候選編號寫成 enum、長度固定為候選數；Claude 是 `False`，同一種題型永遠用同一份，因為 API 每換一份 schema 就要重新編譯，送太多種還會回 429（[官方說明](https://platform.claude.com/docs/en/build-with-claude/structured-outputs/later-models)）。戰術推演的首步付款清單（`tactical_schema`）從第 20 版起就依題目變動，Claude 也是，這部分沒有改。
- 不用 `{"52": "top"}` 這種以編號當鍵的寫法：Claude 的 schema 要事先列出所有鍵，每題都得換一份。

**答案的種類**。19 種決策可以歸成下面幾類。目前只有排列類統一了格式，其他維持原本的欄位：

| 種類 | 決策 | 目前的欄位 |
|---|---|---|
| 是非 | `mulligan`、`trigger` | `keep`、`accept` |
| 從候選選幾個 | `tuck`、`search`、`discard`、`sacrifice`、`effect`、`effect_options` | `cards`、`modes` |
| 排列（每個候選剛好一次，可以有去處） | `scry`、`surveil`、`order`、`trigger_order` | `arrange` |
| 指派（每個對象對到一個或幾個去處） | `attack`、`block`、所有的付款 | `attacks`、`blocks`、`pay` |
| 分配點數（總和固定） | `combat_damage` | `damage` |
| 數字、文字 | `number`、`name` | `x`、`action` |
| 組合 | `priority`、`trigger_choices` | 動作、模式、目標、X、付款 |

付款屬於指派：費用的每一格對應一個來源。如果題目先列出每一格、模型逐格填來源，少付、多付和重複使用同一個來源都會在答案裡直接看得到。還沒有改，因為費用會隨模式、目標、X、增幅改變，送出題目時不一定知道有幾格，召集、即興和瑞克西亞法術力也讓一格有好幾種付法。`block` 也沒有改：有些生物可以擋不只一個攻擊者，請求裡沒有這項資訊，直接改成一對一會拿掉合法的選擇。

**換模型時先檢查規格**。`uv run python -m deckanvil.pilot.conformance --base-url … --model … --out …` 用 `benches/protocol-questions.json` 的 120 題固定題目（100 題來自本專案的對局，20 題是把占卜擴成 2～3 張或改成刺探的合成題）問一個模型，列出各題型的第一次合法率和重問後合法率。要跟實際對局同樣條件時，用 `--instructions` 帶上同一段額外指示：第 23 版的占卜不帶指示時 Gemma 對 24／26，帶了只對 2／26。`--schema kind` 也要跑，因為依題目收緊的 schema 會把題目寫法的歧義蓋過去。兩個不同系列的模型錯同一種題，先懷疑規格；只有一個錯，當成那個模型的能力，不為它改規格。

#### 對手可能怎麼回應

開啟戰術推演時，模型看不到對手玩家名稱或牌組名稱。模型根據戰場、未橫置的永久物、手牌張數、曾公開的牌和目前堆疊判斷是否值得測試。曾經展示過某張牌，不代表它還在手上。從 prompt 第 10 版起，模型會收到下列公開資訊估計。

**如何讀持牌率**

[對手模型](../src/deckanvil/pilot/opponent.py) 對每種風格給一分起始權重。每個曾公開的牌名只提供一次線索。具名代表牌加三分，特定回應類型按風格給予不同權重。其餘可見牌面上的反擊、清場、回手、敏捷、靈技或進場賺牌等文字提供較弱的線索。顯示時扣掉起始分數。單有地牌不會判定為特定風格。

下表是**人工先驗**，表示某種風格在顏色相符時採用某一單張的假設機率。實作依四種風格的相對權重取加權平均，若尚未看到對應顏色線索則乘以 0.25。這些數字未經對局資料校準。

| 單張所屬類別 | 控制 | 節奏 | 快攻 | 中速 |
|---|---:|---:|---:|---:|
| 反擊 | 65% | 50% | 8% | 15% |
| 移除，含 Disfigure | 45% | 30% | 15% | 50% |
| 直傷 | 25% | 45% | 65% | 30% |
| 生物強化 | 3% | 25% | 45% | 15% |

1. 若仍在公開手牌中，標示「已展示在手」。未知手牌格數 H 等於公開手牌總數減已展示張數。未知池 N 採牌庫張數加 H。
2. 令 k 為假設投入張數，未採用為 0，採用時 1 到 4 張等權。曾公開就排除 k = 0。對手目前在戰場、墳墓場及放逐區的同名非衍生牌按 ID 去重，得到手外張數 s。排除 k 小於 s 及剩餘複本超過 N 的情況，以組合數 C(k, s) 調整權重。
3. 剩餘 r = k − s 張。均勻分配時，至少持一張的條件機率為 `1 − C(N − H, r) / C(N, r)`。對各 k 加權平均。沒有未知手牌格或四張都已在手外時，未展示的持牌率為零。
4. 用公開未橫置來源粗估顏色與總費用，雙色地只算一個來源。再看己方可施放的咒語種類、場上生物和戰鬥狀態。把同時符合來源與用途的候選按持牌率排列，提示前三張。模型仍可直接出牌或自行推演其他假設。

持牌率不等於施放率，也不等於威脅造成的損失。條件式產費、法術力池、費用調整、已知牌庫順序、調度和玩家刻意留牌都可能造成誤差。估計不會改寫合法動作，不會自動呼叫 MCP，也不會將選擇交給 Forge AI。

例如你準備用 11 號山脈施放費用為 {R} 的 a1，對手有兩座未橫置的海島（42、43），可以比較對手讓過、對手反擊和自己先不打。

```json
{"simulate":[
  [{"kind":"priority","action":"a1","pay":["11:R"]}],
  [{"kind":"priority","action":"a1","pay":["11:R"]},{"kind":"response","action":"Counterspell","targets":[["s1"]],"pay":["42:U","43:U"]}],
  [{"kind":"priority","action":"pass"}]
]}
```

從 prompt 第 17 版起，`response` 必須帶 `pay`，用公開戰場上的對手來源指定付款。己方推演步驟省略 `pay` 等同空明細，不能自動補費。結算遇到待決的付款會回傳 `needs_choice`，把 `trigger_choices` 和對應的 `x`、`pay` 補在原路線後再推演。

`response` 只能跟在 `priority` 後面，指定對手在下一次拿到優先權時嘗試的一個瞬間。堆疊頂是 `s1`，移除或強化戰場上的生物則指定它的卡牌 ID，例如 `[["41"]]`。推演沒有再對這次回應反擊的窗口。模型可以改測另一條出牌路線。

| 風險 | 可用的假設牌 |
|---|---|
| 反擊 | Counterspell、Negate、Essence Scatter |
| 移除與直傷 | Lightning Bolt、Shock、Doom Blade、Murder、Swords to Plowshares |
| 戰鬥詭計 | Giant Growth、Titanic Growth、Disfigure |

這份清單固定，與實際牌組無關。推演沿用已知的同名手牌，否則用 Forge 卡庫建立一張假設牌，替換重發後的一個未知手牌位置。對手的候選動作只從這張牌建立。Forge 檢查時機、目標和支付，模型看不到對手的私人決策畫面。沒有空位會得到 `no_slot`，無法施放會得到 `response_unavailable`，不合法的目標可能得到 `illegal`。這些結果都不能用來查證對手的暗牌。推演中的假設牌不會寫進實戰已知牌清單。

### 筆記提交時機

`decisions.jsonl` 的 notes 是模型提議。下次決策的 `memory.notes` 才是已採用的筆記。每次 retry、fallback、delegated 都丟掉該次提議，保留已公開的對手資訊。重試共用 id，但每次都有自己的 outcome。

非讓過的 priority 回答通過驗證時，Java 送 `outcome(ok, await_play=true)`，讓 ReplayBridge 照原順序比對。Python 等同 id 的 `played` 才提交。沿用 Forge 退費偵測（堆疊大小與來源區域未變且 hasFailedToCast），偵測到失敗時保留舊筆記，紀錄為 status=ok 並附 engine_error。分析施放成功率時要同時檢查兩欄。這不是結算成功保證，咒語成功施放後被反擊仍算已施放。舊版 Java 沒有 await_play 時按原本的 outcome 判斷。

## 1. 目標與定位

讓 LLM 實際在 Forge 裡替一方做出牌決策。模型選擇動作、支付來源和要保留的顏色，Forge 檢查合法性、執行支付與結算。

- **Forge 內建 AI**：跑幾百局做勝率統計（現有的 `forge-sim`）。
- **LLM 駕駛**：跑少量局數做品質比較。同一個對局分別由 LLM 和 Forge AI 駕駛，看差多少；也能看 LLM 留下的理由，找出 Forge AI 不會打的牌。

LLM 不需要懂所有規則細節：每次決策只能從 Forge 列出的合法動作裡挑一個，選了不合法的東西會被擋下來。

## 2. 架構總覽

```
┌──────────────── Java（java/agent-pilot/）─────────────────┐      ┌──────── Python（src/deckanvil/pilot/）────────┐
│ ReplayRecorder --bridge（java/forge-events） + AgentSeats  │      │ deckanvil pilot（CLI）／網頁對打               │
│  ├─ LobbyPlayerAgent  extends LobbyPlayerAi               │      │  ├─ bridge：本機 TCP 伺服器，JSON lines      │
│  └─ PlayerControllerAgent extends PlayerControllerAi      │ TCP  │  ├─ prompt：盤面 → 文字、卡牌 Oracle 文字    │
│       ├─ 關鍵決策 → 列合法動作 → 問 bridge ─────────────────┼─────►│  ├─ backends：claude / ollama /              │
│       │   ← 回答 → 驗證 → 執行（失敗就交給 super）         │◄─────┼──┤            human / forge（不呼叫 LLM）       │
│       └─ 其餘決策 → 直接用 PlayerControllerAi（Forge AI）  │      │  └─ records：decisions.jsonl、每局訓練檔    │
│ 另一方：一般 LobbyPlayerAi（Forge AI）                     │      └─────────────────────────────────────────────┘
└───────────────────────────────────────────────────────────┘
```

- Python 先開 bridge（`127.0.0.1` 的隨機埠），再啟動 Java 子行程，用 `--bridge 127.0.0.1:PORT` 告訴它連回來。
- 不用 stdin/stdout：Forge 會往 stdout 印大量 log，跟協定混在一起很難處理。用獨立的 TCP 連線比較乾淨，Forge log 照常寫進檔案。
- Java 端就是視覺化那條線的錄製器 `src/deckanvil/java/forge-events/ReplayRecorder`：無頭 `GuiDesktop`、`FModel.initialize`、自己建 `Match`。`--bridge`／`--agent N` 時，`AgentSeats` 把指定座位換成 LLM 控制器。`src/deckanvil/java/agent-pilot` 跟錄製器一起用 `javac -cp forge-gui-desktop-…-jar-with-dependencies.jar` 編譯（結果在 `data/cache/forge-events/`），不需要 Maven。工作目錄必須是 `forge/`，才讀得到 `forge.profile.properties`（只讀，不改）。
- 2026-12-11 以前 CLI 用另一個主程式 `AgentPilotMain`，只寫文字 log、整批只設一次亂數種子；之後改成跟網頁一樣經過錄製器，`AgentPilotMain` 已移除（見第 10 節）。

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
| 選模式、X 值、目標、分配點數（主動施放、起動時） | 併在上一列一起問（`ActionDetails`）；模式在施放時由 `chooseModeForAbility` 交出去 | 見 3.3 | 見 3.3 | 整個決策交給 `super` |
| 宣告攻擊 | `declareAttackers(Player, Combat)` | 自己的生物逐一用 `CombatUtil.canAttack(card, defender)`，防禦方用 `combat.getDefenders()`（玩家、鵬洛客、戰役） | `combat.addAttacker(card, defender)`，再用 `CombatUtil.validateAttackers(combat)` 檢查「必須攻擊」等限制 | 清空後呼叫 `super` |
| 宣告阻擋 | `declareBlockers(Player, Combat)` | 每個攻擊者 × 每個未橫置生物，用 `CombatUtil.canBlock(attacker, blocker, combat)` | `combat.addBlocker(...)`，再用 `CombatUtil.validateBlocks(combat, defender)`（回傳錯誤字串或 null） | 清空後呼叫 `super` |

### 3.3 主要動作的合法清單

1. `ComputerUtilAbility.getAvailableCards` 與 `getSpellAbilities` 取得候選。保留同名牌各自的 ID。之前施放失敗的牌在每個新窗口重新檢查。
2. `costChoices` 用 Forge 的 `GameActionUtil` 展開額外費用、替代費用與選付費用的組合。原本的 `getOriginalAndAltCostAbilities` 會呼叫 AI 的 `chooseOptionalCosts`，因此不再使用。每種打法都有獨立的 action ID。以 Goblin Bushwhacker 為例，能付兩點紅時，普通施放和增幅同時列出，後者的文字會註明 Kicker1。
3. 檢查時機、區域、可否施放、費用和目標。細節依賴 X 值的目標交給 `ActionDetails` 逐一檢查。費用採用 `ComputerUtilMana.canPayManaCost` 與 `CostPayment.canPayAdditionalCosts`。列舉時隔離亂數，避免改變後續洗牌或 AI 的選擇。
4. 仍然只問非法術力動作。清單保留所有通過初步檢查的版本，選好模式和目標後還要再檢查最終費用。舊局的動作數量、順序與 ID 可能不同，分支重播要用相同版本錄製。

每個動作能選的細節由 `ActionDetails.java` 列出來，都由駕駛選：

| 要選什麼 | 怎麼列 | 回答 |
|---|---|---|
| 目標 | `TargetRestrictions.getAllCandidates(sa, false)`；堆疊上的咒語和異能另外用 `canTargetSpellAbility` 一個一個看，代號是 `s1`、`s2`…（`s1` 最先結算） | `targets` |
| 分配點數（`divide`） | 總共幾點 | 同一個目標在 `targets` 裡寫幾次就是幾點 |
| X | 從 0（或牌上寫的下限）試到付不起為止；候選目標會跟著 X 改變的（例如「法術力值為 X 的目標」），每個 X 各看一次，候選上的 `x` 寫出哪些 X 才合法 | `x` |
| 模式（`modes`） | `CharmEffect.makePossibleOptions` 留下的模式，每個模式有自己的目標組；可以重複選（`repeat`）、每個模式要加付（`cost`）、用 `{P}` 計算（`pawprints`）的都有標 | `modes`，`targets` 依 `modes` 的順序接起來 |

選完之後 Forge 只檢查規則：目標數量、`hasLegalTargeting`、一定要指定的目標（旗手）、付不付得起（`ComputerUtilMana.canPayManaCost` 加 `CostPayment.canPayAdditionalCosts`）。**不能用 `canPlaySa` 或 `ComputerUtilCost.canPayCost`**：它們會加上 AI 自己的考量，覺得不划算就說不行。2026-12-13 以前用 `canPlaySa` 填這些細節，結果 LLM 想打的牌常被擋掉，次數見 [training-interface.md](training-interface.md) 的 A5。

召集、即興、水馭（Waterbend）可以橫置生物或神器來付費。要橫置哪些由 Forge AI 挑（`chooseCardsForConvokeOrImprovise`），它同樣混了自己的考量：攻擊前不肯為水馭橫置生物，之後會扣下想留著阻擋的，而且帶隨機。`PlayerControllerAgent` 覆寫了這個函式：先照 Forge AI 的挑法，不夠付時再加其他能橫置的牌（先挑損失小的，被這個動作指定的、還能攻擊的生物留到最後）。列動作、檢查、真的付費都走這裡，所以列得出來的就付得起。只用在駕駛選的動作，Forge AI 自己的決定不變。2026-12-14 以前這些合法動作常常沒列出來，或列了卻說付不起。

列選項時不能影響對局：檢查付費時 Forge 會抽亂數，所以先換上另外的亂數；Forge AI 留在牌上的模式、目標、X，看完要放回去。這樣每題都交還給 Forge AI 的駕駛（`backend` 是 `forge`），打出來的對局跟沒列過選項時一樣。

### 3.3.1 付款明細（pay）

法術力怎麼付是玩家的決定，所以由駕駛寫在回答的 `pay` 裡，Forge 只照著付，不用 Forge AI 的付款程式（prompt 第 15 版起）。每個 priority 請求的 `mana_sources` 列出自己戰場上現在能拿來付的卡牌 ID、名稱、付得出的顏色和橫置狀態（已橫置的也列；條件不符、召喚失調的不列，跟付款用同一個判斷 `ManaPayment.ability`）；`state.you.mana_pool_colors` 列出法術力池裡每一點的顏色。`pay` 的每一項是：

- `"牌的 id:顏色"`：啟動這張牌能產這個顏色的法術力異能，例如痛苦地寫 `G` 就是選了會受傷的那個異能。顏色是 W/U/B/R/G/C。
- `"pool:顏色"`：用池裡的一點。
- `"life"`：用 2 點生命付一個非瑞克西亞法術力。
- 不是法術力來源的生物或神器：拿來召集、即興或水馭（`"45:G"` 是綠色生物付 {G}，`"46:C"` 付無色）。

回答時先檢查格式、這張牌在不在、能不能產這個顏色、有沒有重複，不對就重問。真的付是在施放流程裡（`ManaPayment.pay`，從 `payManaCost` 和 `chooseCardsForConvokeOrImprovise` 接手）：先在費用副本上照明細試付，檢查累計生命、可用池中法術力、來源限制和剩餘費用。整份通過才會支付生命或啟動來源。產量隨盤面變動的來源（Howlsquad Heavy「每有一個哥布林就加 {R}」）照當下的盤面算；任意顏色組合的好幾點、特殊寫法與需要另選牌的來源啟動費用寫不進 `pay`，列成自己的動作（`needsOwnActivation`）：先起動，法術力留在法術力池再用 `pool` 付。費用在寫好 `pay` 之後才變少時，會略過用不到的來源，不當成多付：例如 Harmonize 在施放途中才問要橫置哪隻生物減費（`AgentCosts.takeOverHarmonize` 讓駕駛選，不給 Forge AI 選），`ManaPayment.trim` 比對回答當下的費用，變少了才拿掉多的，先省有代價的；選去減費的那隻不能再付法術力。其他的多付照樣退回。Forge 會把咒語退回手上、地也還原，駕駛下一題看到原因再選一次（Forge AI 記住的「這張牌施放失敗過」會清掉，不會因此不讓駕駛再打）。「除非支付」（包括對手的守護 ward）和攻擊、阻擋的額外費用選「支付」時，也要附上 `pay`，請求裡有 `pay_cost` 和 `mana_sources`。

效果要我付法術力時（觸發異能結算時的費用，例如 Bloodthirsty Adversary 的「付 {2}{R} 任意次」），Forge 要付的當下問一題 `trigger_choices`，附 `pay_cost` 和 `mana_sources`；可以付任意次的（牌的腳本寫 `Announce$ NumTimes`）另外附 `x` 能選的次數，駕駛寫 `x` 和全部次數加起來的 `pay`。Forge AI 原本會把次數改成付得起的最多次，現在次數和總費用都照駕駛寫的。「要不要付」如果是「你可以」，在這之前已經另外問過（`trigger`）。

第 17 版的付款項目限制為 `數字:顏色`、`pool:顏色` 或 `life`。若後端不遵守 JSON schema，但其他欄位合法，橋接會送出 `payment_error`（連同其他欄位）讓 Forge 重問。

**最後一次還是寫錯，由程式補**（2026-12-25）。小模型常常選對了動作、付款寫錯，以前重問後還是錯就整個動作作廢。現在第一次照樣退回、告訴它原因；最後一次還是錯時，`ManaPayment.repair` 補成剛好付清的明細：駕駛寫的來源能用的先用，不夠的從法術力池、只要橫置而且沒有副作用的來源補（顏色少的先用，生物最後）。付生命、犧牲寶藏、會受傷的地都不會替駕駛選，除非它自己寫了。補不出來時，出牌的題目交給 Forge AI 決定這個時點做什麼（以前是直接讓過），「除非支付」和觸發的費用就不支付。`outcome` 帶 `pay_fixed`（`reason`、`pay`），兩種紀錄都留；這種決策不算模型自己的決定（`skip_reason` 是 `pay_fixed`）。嚴格評測（`DECKANVIL_STRICT_PILOT`）和戰術推演不補，量到的才是模型自己的能力。

**一次產好幾點的來源**（prompt 第 27 版）：`mana_sources` 多一個 `amounts`，寫一次不是剛好產一點的顏色現在各產幾點，例如 `{"R": 5}`；`pay` 只寫一次，沒用完的留在法術力池。同時產兩種顏色的（Simic Growth Chamber「加 {G}{U}」）是 `together`（`"GU"`，prompt 第 29 版）：寫哪一色都兩點一起產，也只寫一次。同一個顏色另有產得更多、但有使用限制的異能時附 `bonus`（Tablet of Discovery：`{T}: Add {R}{R}`，只能施放瞬間和法術）：先照一般的量試付，不夠才改用那個。

**有使用限制的來源**：只能用在特定地方的顏色（例如 Secluded Courtyard 的彩色只能施放選定類別的生物）在 `mana_sources` 多一個 `limit`：`colors`（哪些顏色）、`text`（牌面的限制）、`chosen`（選了哪個類別）。

觸發、守護和攻防額外付款要等實付成功才回報成功並提交筆記。付款被退回時保留舊筆記。這些付款重問後仍失敗就不支付，不再交給 Forge AI。一般施放則等 `played` 回報後提交。這是針對法術力明細的預檢，不是任意 Forge 腳本或替代效應的全盤快照復原。

列出可用動作時算「付不付得起」仍用 Forge 的試算，那只是判斷合不合法，不是選擇。還沒接管的付款見本文開頭的表。

#### 用本機 vLLM 驗證付款

```powershell
$env:DECKANVIL_FORGE_DIR = (Resolve-Path ./forge).Path
$env:DECKANVIL_TEST_VLLM_MODEL = "gemma-4-12b"
uv run pytest tests/rules/test_vllm_payment.py -s -q
```

這項測試只連線到 `http://127.0.0.1:8000/v1`。未設定模型名稱時會略過。它給模型一個合成盤面，要求施放 Bloodthirsty Adversary，讓模型自行填付款來源。測試接著接受觸發，刻意多填一座山，將 Forge 的重問交給模型修正，最後核對實際橫置數。測試不使用自動補費。此處採溫度 0、repetition_penalty 1.08、關閉思考並提示單行 JSON，供重現測試，未更動一般對局的取樣預設。

### 3.4 付款和結算時的選擇

- `search` 接收單張和多張區域移動的候選，最少可選零張時允許找不到。只送該玩家能選的牌，不附上整個牌庫的次序。
- `discard` 處理手牌上限、效果、指定種類可改棄一張及一般棄牌費用。`sacrifice` 處理選擇犧牲永久物與一般犧牲費用。
- `scry` 把本次看到的牌分成牌庫頂與底，兩組都由駕駛排序。整組驗證成功才交給 Forge 移動。
- `trigger` 讓駕駛接受或拒絕 `confirmTrigger` 的非強制觸發，以及部分 `confirmAction` 的效果確認。是否接受與後續目標、模式是分開的決策。強制觸發不能因模型拒絕而取消。
- `trigger_order` 只排列 Forge 交給這位玩家的同時觸發異能。按入堆疊順序列出所有編號，最後放入的先結算。模型接著依序選擇各異能的模式和目標。
- `combat_damage` 按 Forge 的傷害來源逐一詢問。現行規則允許自由分配給阻擋者。踐踏到防守方之前須先分配致命傷害，計算時考慮已標記與已分配的傷害、死觸。舊規則另用 `order` 指定傷害順序。引擎負責實際造成傷害、預防和替代效應。
- `trigger_choices` 在觸發進堆疊時提供合法模式及各自的目標組。通過檢查後直接使用這些目標，避免 Forge AI 重新選擇。
- `surveil` 將看到的牌分成留頂與進墳墓場兩組。每張牌都要出現一次，留頂組第一張最先抽到。
- `effect` 涵蓋一般效果的單選、多選和逐組選牌。`order` 指定整組牌的移區順序。`effect_options` 處理選牌堆、異能或混合類型等選項。面朝下的牌堆只顯示張數。
- 所有回答由 Java 檢查，無效會重問。只有明確委派、重試仍失敗或斷線等情況才回到既有備援。範例見 [外部策略格式](policy-server.md)。

Forge 的 `ComputerUtil` 施放時直接建立 `AiCostDecision`。`AgentCosts` 暫時使用費用複本，只替換選牌的步驟：棄牌、犧牲問 `discard`、`sacrifice`，放逐、移回手上、橫置別的牌、放指示物（枯萎）問 `effect`；觸發結算時的費用（`playSpellAbilityNoStack`）也走這裡。一般效果費用則用 `getCostDecisionMaker`。引擎仍執行實際棄牌、犧牲與退費。指定來源本身、隨機、整手、全部、特定同名或異名組合等費用走原本流程。每次付款中間的選擇可讀取上一步提議的筆記。最新筆記隨出牌一起提交，退費就撤回。

### 3.5 仍交給 Forge AI 的決策

複製異能的特殊處理和部分特殊支付細節仍使用 Forge 原流程。

Forge 2.0.16 的牌庫裡約 30 張牌的目標由對手選（例如 Evangelize），選單上標「目標由對手選」。駕駛決定要不要打，Forge AI 不能否決；施放時問對手座位要選哪個（對手是 LLM 駕駛就問模型，是 Forge AI 就由它選）。還有約 10 張牌的目標隨機、模式隨機或由對手選模式，選單上標「Forge 決定細節」，細節由 Forge AI 用 `canPlaySa` 填，它覺得不值得打時還是會退回；自己要選的目標和對手要選的目標混在同一張牌上的，也還是這樣。

## 4. 什麼時候問 LLM（優先權停點）

每個步驟、每次堆疊有東西時，雙方都會拿到優先權。如果每次都問，一局會有好幾百次呼叫，所以先篩過再問。
停點可以調整：每組 LLM 設定有一個停點等級（網頁「設定 → LLM 駕駛」的拉桿，存在 `data/pilot-settings.json` 的
`stops` 欄位；CLI 用 `deckanvil pilot --stops`）。

不管哪個等級：

- **沒有合法動作就不問**：清單裡只剩「讓過」，或只剩單純換顏色的法術力異能（過濾地、Signet：費用只有法術力和橫置、沒有附帶效果）時，直接讓過。會犧牲自己或抽牌的（Chromatic Star）照樣問。
- 調度、宣告攻擊、宣告阻擋不是優先權，每次都會問。
- 同一個優先權時點最多問 15 次，超過交給 Forge AI（避免無限迴圈）。

| 等級 | 停點 |
|---|---|
| `minimal` 精簡（預設） | 自己的主要階段 1、2；雙方宣告阻擋之後；對手的結束步驟；對手的咒語或異能在堆疊上時 |
| `standard` 加強 | 精簡全部，加上：自己的戰鬥開始、自己宣告攻擊之後、對手的維持步驟、對手的戰鬥開始、對手宣告攻擊之後 |
| `full` 完整 | 每次拿到優先權都問（包括抽牌步驟、戰鬥傷害、自己的咒語還在堆疊上時） |

實作：等級定義在 `src/deckanvil/pilot/settings.py` 的 `STOP_LEVELS`，Python 把停點清單用
`--stops 座位=停點,停點,...` 傳給 Java；Java 端 `src/deckanvil/java/agent-pilot` 的 `StopPoints` 判斷。停點的寫法：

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

- **自己**：手牌全部、牌庫張數、墳墓場、放逐區、法術力池、生命、毒性指示物、速度（對手的速度也有）。
- **對手**：手牌張數；牌庫張數；墳墓場、放逐區全部。面朝下的牌用 `CardView.canBeShownTo(myPlayerView)` 判斷，看不到的只寫「面朝下 2/2」。
- **戰場**：雙方永久物，包含橫置、召喚失調（`isSick()`）、指示物、目前攻防、傷害、貼附對象、控制者與擁有者是否相同。
- **堆疊**：每個物件的來源、控制者、敘述（`getStackDescription()`），以及已選的目標。
- **戰鬥**：攻擊者與防禦對象、已宣告的阻擋。`blocked` 另外寫：阻擋者死了攻擊者還是被阻擋，還沒宣告阻擋時是 `null`。
- **回合資訊**：第幾回合、誰的回合、哪個步驟、這回合是否已經上過地。
- **最近發生的事**：上次決策之後的 GameLog 紀錄（不含隱藏資訊），例如「對手施放了 X」「Y 被消滅」。

Oracle 文字用 Forge 自己的牌面文字（`Card.getAbilityText()` 或 `CardView` 的 Oracle 文字）。好處是衍生物、轉化、變身後的牌面也有，而且和 Forge 實際執行的版本一致。Python 端的 Scryfall 快取當作補充，例如對手墳墓場裡的牌。

欄位命名盡量跟視覺化那條線的回放快照（`deckanvil-replay/1`：`id`、`name`、`tapped`、`sick`、`power`、`toughness`、`counters`、`attachedTo`）一致，方便之後合併。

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
   {"id": "a3", "kind": "ability", "card": 60, "text": "起動 Castle Embereth：{1}{R}{R},{T}: ..."},
   {"id": "a4", "kind": "spell", "card": 91, "text": "施放 Cryptic Command {1}{U}{U}{U}",
    "modes": {"min": 2, "max": 2, "options": [
      {"mode": 0, "text": "Counter target spell.",
       "targets": [{"slot": 0, "min": 1, "max": 1, "candidates": [{"ref": "s1", "text": "Absorb（對手的咒語，堆疊第 1 個）"}]}]},
      {"mode": 3, "text": "Draw a card."}]}},
   {"id": "a5", "kind": "spell", "card": 92, "text": "施放 Rolling Thunder {X}{R}{R}", "x": [0, 1, 2, 3],
    "targets": [{"slot": 0, "min": 0, "max": 2, "divide": 3, "depends_on_x": true, "candidates": ["..."]}]}
 ]}
```

Python → Java：

```json
{"type": "answer", "id": 17, "action": "a2", "targets": [[45]],
 "reason": "先處理 Lyra，否則下回合攻擊加上系命會讓我追不上",
 "notes": "對手手上還有 2 張牌，留著 4 費以上的反制可能性"}
```

- 要選模式的動作多回答 `modes`（模式的編號），要選 X 的多回答 `x`：`{"action": "a4", "modes": [0, 3], "targets": [["s1"]]}`、`{"action": "a5", "x": 3, "targets": [["p2", "p2", 45]]}`（對手 2 點、Lyra 1 點）。不用選的動作可以不寫。
- `depends_on_x`：`min`、`max`、`divide` 會跟著 X 改變，清單寫的是 X 最大時的數字。
- `kind` 有 `mulligan`、`tuck`、`priority`、`attack`、`block`。攻擊的回答是 `[{"attacker": 12, "defender": "p2"}, ...]`，阻擋是 `[{"blocker": 30, "attacker": 12}, ...]`。
- `notes` 是 agent 留給自己的筆記（上限約 300 字），下次決策時原樣放回 prompt。這樣不用帶整局對話紀錄，也能記得「對手剛才秀出了什麼牌」「這回合打算怎麼打」。
- Java 收到回答後一定重新驗證，不信任 Python 端。

## 7. 後端（使用者可選）

用 `--pilot` 選後端，同一套 bridge 和 prompt：

```powershell
uv run deckanvil pilot decks/a.txt decks/b.txt --pilot claude --model claude-sonnet-5-5 --effort medium
uv run deckanvil pilot decks/a.txt decks/b.txt --pilot ollama --model gemma4:26b
uv run deckanvil pilot decks/a.txt decks/b.txt --pilot forge      # 不呼叫 LLM，所有決策退回 Forge AI，用來測整條流程
```

`human`（在終端機自己選，除錯用）還沒做，`--pilot` 接受 `claude`、`chatgpt`、`gemini`、`ollama`、`openai`、`forge`。

### 7.1 `claude`：Claude API

- 套件：`uv add anthropic`（官方 Python SDK）。
- 認證：照順序用第一個找到的——「設定 → LLM 駕駛」存的 API key（見 7.5）、環境變數 `ANTHROPIC_API_KEY`、`ANTHROPIC_AUTH_TOKEN`、`ant auth login`（Claude Console 帳號，跟 claude.ai 不同）。用存的金鑰時固定送到 `https://api.anthropic.com`，不看 `ANTHROPIC_BASE_URL`；其他三種跟官方 SDK 的行為一樣。
- 預設模型 `claude-sonnet-5-5`、effort `medium`（2026-12-10 跟使用者確認），可以用 `--model`、`--effort` 換成 `claude-opus-5-5` 或 `claude-haiku-5-5`。
- 思考：Sonnet 5.5 和 Opus 5.5 都用 `output_config.effort`（`low`／`medium`／`high`）控制深度與費用，程式一律明確設定。
- 輸出格式：用結構化輸出（`output_config.format` 的 JSON schema），固定欄位 `action`、`targets`、`reason`、`notes`。schema 每次都一樣，不會讓快取失效；合不合法由 Java 驗證。
  - Claude 不接受 `minLength`、`maxLength`、數值範圍、`maxItems` 等限制，送了整個請求會被退回（400）。`backends.claude_schema` 送出前把這些拿掉，結構不變；vLLM、Ollama 照原樣送，限制仍然有效。戰術推演的 `reason`、`notes` 長度上限因此只對本機模型生效。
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
- 不要改用 Ollama 的 OpenAI 相容端點（`/v1`）：那裡沒辦法設定 context 長度，詳見 7.3。
- 實測（第 13 節）：免費，但每次決策約 30 秒，比 API 慢；打牌品質比 Forge AI 差。適合用來跑流程，或比較「小模型 vs 大模型 vs Forge AI」，不適合大量重複測試。

### 7.3 `openai`：OpenAI 相容伺服器（LM Studio、llama.cpp 的 llama-server、vLLM…）

- 用 `/v1/chat/completions` 加上 `response_format`（`json_schema`，跟 Ollama、Claude 同一份 schema）。這是本機伺服器之間的共同介面，換伺服器不用改程式。只用標準函式庫，不需要 openai SDK。
- `--base-url` 要包含 `/v1`（LM Studio 預設 `http://127.0.0.1:1234/v1`，llama-server 預設 `http://127.0.0.1:8080/v1`），`--model` 一定要指定（伺服器上 `/v1/models` 列出的名稱）。
- `--effort` 轉成 `reasoning_effort`（xhigh／max 當成 high）。不會思考的模型收到這個欄位時，有的伺服器回 400，這時拿掉再送一次，這局之後就不再送；llama-server 會直接忽略。
- **`effort` 不一定有作用**：它只會變成 `reasoning_effort`，模型的 chat template 不看這個欄位時就沒有差別。例如 Gemma 4 只看 `enable_thinking`，有沒有思考取決於伺服器的啟動參數（vLLM 的 `--default-chat-template-kwargs`）。這種模型要用下面的 `chat_template_kwargs` 明確指定。
- **取樣參數**（選填）：寫在任務檔的 `policies`、評測的駕駛設定檔，或 `data/pilot-settings.json` 的駕駛裡。網頁的設定表單沒有這些欄位，但從網頁存檔時會留著。

  | 欄位 | 值 |
  |---|---|
  | `temperature` | 0 以上的數字 |
  | `top_p` | 大於 0、不超過 1 的數字 |
  | `max_tokens` | 1 以上的整數，包含思考；太小時答案會被截斷，那一題交給 Forge AI |
  | `seed` | 整數，每個請求都送同一個 |
  | `chat_template_kwargs` | JSON 物件，例如 `{"enable_thinking": false}` |

  - 原樣放進每個請求，也寫進 `run.json` 的 `pilot_config`、訓練檔的 `start.pilot`、`eval.json` 的 `pilot.config`。
  - 沒填就不送，用伺服器的預設，紀錄裡也不會出現這個欄位。伺服器的預設 DeckAnvil 看不到，所以要比較的評測最好都明確填。
  - 只有 `openai` 後端能用，填在其他後端會報錯。伺服器不接受某個欄位時會回 400，那一題交給 Forge AI，原因寫在決策紀錄的 `error`。
- **伺服器的模型資訊**：開工時把 `/v1/models` 對這個模型的說明記成 `server_model`（`run.json` 的 `pilot_config`、訓練檔的 `start.pilot`）。vLLM 有 `root`（實際載入的模型）、`max_model_len`，LoRA 另有 `parent`；llama-server 有 `meta`，另外從 `/props` 記下 `slots`（同時處理幾個請求）。伺服器只給名稱時（例如 LM Studio）就沒有這個欄位。
- **context 長度在伺服器那邊設定**：LM Studio 載入模型時的 Context Length、llama-server 的 `-c`。至少 16384，不然長一點的盤面會被截斷。設定頁的「Context 長度」只用來決定 AI 報告能送多少資料。
- **不接 Ollama**：連到 Ollama 時直接請使用者改用 `ollama` 後端。Ollama 的 `/v1` 不能指定 context 長度，用預設的 4096 載入模型，而且它啟動 llama-server 時加了 `--context-shift`，超過的部分會從前面默默丟掉（2026-12-11 實測：約 1.5 萬 token 的 prompt 只剩 2,051 token，模型答不出開頭的內容，也沒有任何錯誤）。
- 永遠不送 API key：位址是使用者自己填的，送金鑰就可能把它送到任意網址。官方的 ChatGPT、Gemini 用 7.5 的後端。
- 拿 Ollama 下載的模型檔（`T:\Ollama\model\blobs\…`）給 llama-server 用時要注意：Ollama 的 GGUF 裡 chat template 可能只寫一個名稱（例如 `mistral-v7-tekken`），llama-server 預設開 Jinja，會把這串文字原樣當成 prompt（`prompt_tokens` 只有 8）。要加 `--no-jinja --chat-template <名稱>`。從 Hugging Face 或 LM Studio 下載的 GGUF 沒有這個問題。


### 7.4 `http`：外部策略伺服器

不用這裡的 prompt：每個決策都轉給訓練專案自己的 HTTP 伺服器（`pilot/http_policy.py`），由它決定給模型看什麼、怎麼解析。用在任務檔的 `policies` 和評測的駕駛設定檔，格式和範例見 [policy-server.md](policy-server.md)。

### 7.5 `chatgpt`、`gemini`：官方 API（2026-12-26 加上）

- 用兩個平台的 Chat Completions，跟 `openai` 後端共用解析答案的部分，但連線分開寫（`pilot/platforms.py`）：網址寫死、會送金鑰、不跟著重新導向走。只用標準函式庫。
- 金鑰從網頁「設定 → LLM 駕駛」貼上，存在系統的密碼庫（`pilot/apikeys.py`），界線見 [security.md](security.md) 的「API key」。命令列讀同一組，沒有環境變數的選項。
- 預設模型 `gpt-6.2-sol`、`gemini-helium`。設定頁先列推薦清單，測試連線後換成帳號能用的一般文字模型。
- `effort` → `reasoning_effort`：ChatGPT 的 `max` 當成 `xhigh`；Gemini 的 `xhigh`、`max` 當成 `high`。模型回 400 而且指明是這個欄位時，先降成 `high`，再不行就不送。
- ChatGPT 送 `max_completion_tokens` 25,000（包含思考）和 `store: false`。Gemini 的相容端點沒有寫輸出上限怎麼設，所以不送。
- 排列類的 schema 用依題型的版本，跟 Claude 一樣：OpenAI 每份新的 schema 第一次都要多等。
- 429 和 5xx 照平台說的時間再試最多兩次。每分鐘的限制要等得到，所以一次最多等 75 秒；等待和重試都算在駕駛的逾時（預設 180 秒）裡，等完剩不到 10 秒就不等。按停止時 `close()` 會中斷等待，也不再送。
- Gemini 的官方文件沒有寫 429 的內容。[公開的實例](https://github.com/yetone/magpie/issues/9632)：外面包一層陣列，標頭沒有 `Retry-After`，時間在 `details` 的 `RetryInfo.retryDelay` 和訊息的「Please retry in 12h41m46.3s」，超過哪種額度在 `QuotaFailure.violations[].quotaId`。標頭、`retryDelay`、訊息都讀，照最久的等。
- 再等也沒用的不等也不重試：額度用完、到了花費上限、`quotaId` 有 `PerDay`、訊息寫 `limit: 0`（這個模型沒有額度）、平台要求等超過 75 秒。這一局後面的題目不再送請求，直接交給 Forge AI（`Backend.paused`），下一局的第一題再試一次。
- LLM 沒有在打時（`paused`，或任何後端連續 3 題問不到），`DecisionEvent.absent` 帶著原因，對打和店家賽的進度會寫出來。
- 費用是估計：價格寫在 `backends.PRICES`，思考的 token 算輸出。文件沒寫 Gemini 的 `completion_tokens` 有沒有包含思考，所以取它和「總數減輸入」比較大的那個。
- **還沒有用真的金鑰測過**：請求格式照官方文件寫，用假平台測試。Gemini 金鑰無效時回什麼狀態碼、429 是不是都長上面那樣、`completion_tokens` 怎麼算，要等真的測過才知道。

## 8. 無效回應怎麼處理

分三層，任何一層失敗都不會讓對局卡住或打出不合法的牌：

1. **格式**（Python 端）：JSON 解析失敗、缺欄位、`action` 不在清單裡、目標不在候選清單裡。
   → 帶著錯誤訊息重問一次（API：在對話後面加一則說明錯誤的訊息，前綴快取不受影響）。
2. **規則**（Java 端）：格式正確但 Forge 判定不合法，例如攻擊組合違反「必須攻擊」、目標數量不對、施放後 `hasLegalTargeting` 失敗。
   → 把 Forge 的錯誤訊息回傳給 Python，重問一次。
3. **退回 Forge AI**：重問後還是無效、API 錯誤（SDK 已自動重試 2 次）、逾時（API 預設 90 秒、本機模型 120 秒）。
   → 這個決策交給 `super.xxx()`，也就是 Forge AI。

每次退回都記在 log 的 `fallback` 欄位，對局摘要會統計次數。一局退回超過 5 次（可以設定），這局就標記為「LLM 駕駛不完整」，比較時預設排除。

施放後才失敗的情況（例如付完費才發現目標不合法）由 Forge 處理：`MagicStack` 會退還法術力、把牌放回原處，跟 Forge AI 失敗時一樣。

### 8.1 格式不對：不送進 Forge，擋下來重寫

「格式」和「合不合規則」分開管。格式由 Python 檢查：不是 JSON、缺欄位、型別不對、寫到一半被截斷，都不送進 Forge，附上原因同一題再問一次（`Backend.check_format`），還是不對才交給 Forge AI。被截斷的那次要它寫短一點，Ollama 會思考的模型那一次先關掉思考。合不合規則由 Forge 檢查，用上面的重問次數，兩邊各算各的。逾時、連不上、拒答不是格式問題，不多問；只有 `pay` 寫法不對時照舊送進 Forge 退回，因為其他欄位還用得上。

記在 `reasked`（第一次的原因）和 `first_response`（第一次的原文），每局統計多 `reasked`。

### 8.2 只有一種答案的題目不問

模式、X、目標合起來只有一種合法的填法，或候選全部都要選時，Java 端直接套用（`ActionDetails.onlyAnswer`、`selectCards`、`numberedOptions`），不花一次模型呼叫，也少一次答錯的機會。「最多一個目標」可以不選、「你可以」可以不要、排順序有先後，都還是問。

### 8.3 打牌指示放得下多少

放得下的 token 數 ＝ context − 說明和牌表 − 4,800（量過的最長一題）− 4,096（思考和答案；有設 `max_tokens` 就用它），至少 500。context：Ollama 用設定的 Context 長度，OpenAI 相容伺服器用它回報的 `max_model_len`、沒有就用設定的，Claude 用 20 萬。token 數是估的（中日文一個字 0.75、英數 3.2 個字元一個）。放不下時從後面整行略過，在結尾註明，結果的警告寫出原本和送出的字數，訓練檔的 `start.pilot` 記 `instructions_trimmed`。

### 8.4 賽前筆記

開局時在 `results/cheatsheet-*/cheatsheet.json` 找這副牌的小抄（見 [cheatsheet.md](cheatsheet.md)），接在打牌指示後面放進系統提示。牌名完全一樣才算同一副牌，不看張數和基本地；同一個模型寫的優先，再來是最新的。長度用打牌指示剩下的（8.3 節），剩不到 200 token 就不放。訓練檔的 `start.pilot` 記 `cheatsheet_text`、`cheatsheet_source`、`cheatsheet_length`。

駕駛設定的 `cheatsheet`：不寫是有筆記就用，`false` 不用，`true` 找不到時會提醒。比較兩種設定的評測請明寫 `true` 或 `false`，不要靠 `results/` 裡剛好有沒有。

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

- Forge AI 那一方的思考時間每局只有幾秒，可以忽略。
- 可以同時跑多局：每局一個 Java 行程（約 3 GB RAM），這台電腦能開 4～6 個。API 會受速率限制；本機模型看伺服器：Ollama 預設一次處理一個請求，vLLM 可以同時處理很多個。網頁怎麼決定同時跑幾局見第 16 節。
- 現有 `forge-sim` 的 120 秒逾時會把 LLM 對局判和局，所以有 LLM 駕駛時錄製器的每局上限改成 2 小時（`--timeout 7200`），另外每個決策各自逾時。

## 10. Log 與輸出

CLI 每次執行寫一個資料夾 `results/pilot-YYYYMMDD-HHMMSS/`（可以用 `--out` 指定，要是空的或還不存在），網頁對打寫 `results/replay-…`，內容格式相同，網頁的結果列表都看得到：

- `games/game-XXX.json.gz`：完整回放（`docs/replay-schema.md`）。錄製器逐局設亂數種子，種子記在 `run.json`。
- `games/game-XXX.pilot.jsonl.gz`：訓練檔（`deckanvil-pilot/1`，見下面），一局打完才寫出。
- `decisions.jsonl`：每次決策一行（`deckanvil-decisions/1`），給人看的摘要。包含局數、回合、步驟、類型、合法動作清單、選擇、理由、筆記、後端與模型、token 用量、耗時、是否重問、是否退回；`log_index` 對應回放的 `steps[].i`。CLI 的 `--keep-prompts` 時多一個 `prompt` 欄位（送給模型的那一則訊息全文）；駕駛設定的 `keep_prompts` 只寫訓練檔（見 10.1 節）。
- `run.json`：雙方牌組、駕駛名稱、亂數種子、每局勝負、每個座位的決策統計（`pilot_stats`）、每個 LLM 座位的駕駛設定（`pilot_config`：後端、模型、思考強度、停點、prompt 格式版本、有填的取樣參數、伺服器的模型資訊），以及執行環境（`environment`：DeckAnvil 版本和 git commit、Forge 版本，見 [formats.md](formats.md)）。
- `summary.json`／`summary.csv`：勝率表（跟 `forge-sim` 同格式）；`recorder.log`：Forge 的輸出；`decks/`：當時的牌表。

2026-12-11 以前 CLI 寫的是 `game-NNN.log`（文字 log）、`forge-stdout.log` 和另一種格式的 `summary.json`，沒有回放；那些舊資料夾不會出現在結果列表。

### 10.1 訓練檔（`deckanvil-pilot/1`）

`decisions.jsonl` 只有摘要，不夠拿來重組模型的輸入。訓練檔另外存「重組 prompt 需要的原始資料」，訓練專案換 prompt 格式時不用重打。一行一個 JSON：

| `type` | 欄位 |
|---|---|
| `header` | `schema`（`deckanvil-pilot/1`）、`game` |
| `start` | 每個 LLM 座位一行：`seat`、`hello`（Java 送來的開局訊息原文：雙方玩家、自己的牌表）、`pilot`（`backend`、`model`、`effort`、`instructions`、`stops`、`prompt_version`，有開的 `hide_opponent`，加上各後端自己的設定，例如 `base_url`、有填的取樣參數、`server_model`）；存送出的 prompt 時多 `system`（系統提示全文） |
| `decision` | `seat`、`id`、`attempt`、`obs`（Java 送來的決策請求原文，只有那個座位看得到的資訊）、`memory`（決策**前**的記憶：`notes` 是之前留下的筆記，`known_cards` 是對手這一局到這一題為止秀過的牌，`prompt.py` 沒有用到）、`response`（模型原始回應：`content`，加上 `thinking`／`reasoning` 等思考內容和停止原因；沒呼叫模型時是 `null`）、`answer`（送回 Java 的答案）、`error`（後端錯誤）、`status`（引擎的結果：`ok`／`retry`／`fallback`／`delegated`）、`engine_error`；存送出的 prompt 時多 `prompt`（那一題送給模型的訊息全文）；外部策略伺服器第一次連線或格式出錯、再問一次時多 `reasked`（第一次失敗的原因） |

- `id` 跟 `decisions.jsonl` 的 `id` 一樣，可以對起來；重問的決策 `attempt` 會加 1，`obs` 裡有 `error`／`previous`。
- 讀取：`deckanvil.pilot.records` 的 `read_game`、`iter_decisions`。重組：`rebuild_prompt(decision, start)` 是送給模型的那一則訊息，`rebuild_system(start)` 是系統提示，都照 `prompt.py`，版本相同時跟當時送出的逐字相同（`tests/test_pilot_records.py` 驗證）。
- prompt 格式版本：重組用的是現在的 `prompt.py`。紀錄的 `prompt_version` 跟現在不同時，`rebuild_*` 會發出 `PromptVersionWarning`，因為組出來的不是模型當時看到的文字。要當成錯誤就用 `warnings.simplefilter("error", PromptVersionWarning)`。版本規則見 [formats.md](formats.md)。
- 存送出的 prompt：要留模型當時看到的原文時（例如 DPO、RL），在任務檔的 `policies` 或評測的駕駛設定檔加 `"keep_prompts": true`，或用 CLI 的 `--keep-prompts`。之後 `prompt.py` 改版也不影響這些原文。預設不存。
- 隱藏對手資訊：駕駛設定加 `"hide_opponent": true`（任務檔的 `policies`、評測的駕駛設定檔、`data/pilot-settings.json` 都可以），模型就看不到對手的牌組名稱、身分（Forge AI 還是另一個 LLM）和玩家名稱（`Ai(2)-牌組名稱`）。
  - 牌組段落只寫對手的代號。事件紀錄、目標候選、堆疊敘述、錯誤訊息、筆記裡的對手名稱都換成「對手」。自己的名稱不變。
  - 只影響送給模型的文字。訓練檔的 `hello` 和 `obs` 仍是原文，裡面還有對手的名稱，所以自己從 `obs` 或 `training_view` 組訓練資料時要自己拿掉；用 `rebuild_prompt`、`rebuild_system` 重組時會照紀錄的設定隱藏。
  - 預設不隱藏。
- 只學模型自己的決定：`training_view(run, seat, own_decisions=True)` 去掉兩種題目，每局多一個 `skipped`（原因和題數）。單獨一題用 `skip_reason(decision)` 判斷。
  - `not_played`：模型的答案沒有照著打（被 Forge 退回，或交給 Forge AI）。
  - `forge_details`：選項裡有「Forge 決定細節」的動作，**不管模型有沒有選它**。prompt 第 2 版以前，要選模式、X 值、堆疊目標的牌常被 Forge AI 擋掉（[training-interface.md](training-interface.md) 的 A5）。只去掉被擋的題目，留下的就都是「手上有這張牌卻沒打」，模型會學成不打這些牌。
  - 留下的舊紀錄可以用 `rebuild_prompt` 重組成第 3 版。模型的回答沒有 `modes`、`x`，當訓練目標時要補 `"modes": []`、`"x": 0`。
- 資訊邊界：訓練用 `training_view(run, seat)`，只有那個座位看得到的東西（開局訊息、每個決策的 `obs`、筆記、模型回應、答案，加上一局結束時公開的勝負）。回放有雙方手牌，是全知資訊，只給教練復盤用。`find_leaks(run)` 拿回放對照每個 `obs`，找出對手沒公開的手牌（id 出現在任何地方，或名稱出現在 `card_texts`、候選目標說明卻不是公開的牌；請求最外層和重問時附上的上一次回答 `previous` 裡的 `id` 是決策編號，不算）；`deckanvil forge-check` 的 LLM 駕駛試打每次都會跑這項檢查（停點全開）。
- 版本規則和變更紀錄見 [formats.md](formats.md)。

## 11. 原型範圍與步驟

完成條件：用 LLM 駕駛一方，完整跑完 1 局，對手是 Forge AI。

1. **Java 骨架**：`AgentPilotMain`（後來移除，改走錄製器）、`LobbyPlayerAgent`、`PlayerControllerAgent`。先接 `--pilot forge` 跑通（所有決策都問 bridge，bridge 一律回答「交給 Forge AI」）。這一步可以驗證盤面 JSON、合法動作清單和整條通訊。
2. **Python bridge 與 CLI**：`deckanvil pilot` 子指令（`cli.py` 只新增）、TCP bridge、log 輸出。
3. **第一階段決策**：調度、主要動作（含目標）、攻擊、阻擋，加上第 8 節的驗證與退回。
4. **`claude` 後端**：prompt、提示快取、結構化輸出、費用統計。
5. 跑 1 局完整對局，檢查 log 和費用估算是否準確。
6. `ollama` 已完成；`human` 後端，以及第二階段決策，原型確認可行後再做。

預估工作量：步驟 1～5 大約 1～2 天。最大的不確定性在步驟 3 的目標選擇：多目標、有子異能的咒語結構比較複雜，原型先支援常見情況，太複雜的目標選擇直接交給 Forge AI。

## 12. 需要確認的事

1. **比較實驗的預設模型和 effort**：Opus 5.5 medium（品質優先，每局約 $1.75），還是 Sonnet 5.5 medium（每局約 $0.88）？
2. **原型的後端**：先做 `claude` 加 `forge`（流程測試），`ollama` 放第二步？還是原型就要包含其中一個？
3. **第一階段決策範圍**（3.2 節）：調度、主要動作（含目標）、攻擊、阻擋，這樣夠嗎？
4. **對手回合的停點**（第 4 節）：預設只在回應、對手宣告阻擋後、對手結束步驟問，可以嗎？
5. **API 認證**：要用 `ant auth login` 還是 `ANTHROPIC_API_KEY`？（用 `ant auth login` 的話，如果 Claude Code 提示自己的 `/login` 快到期，要先重新 `/login`，避免 Claude Code 改用這組 Console 憑證而另外計費。）

## 13. 原型實測紀錄

### 2026-12-10：gemma4:26b（Ollama）駕駛 Mono Red，對 Forge AI 的 Azorius Control

指令：`uv run deckanvil pilot decks/example-mono-red.txt decks/example-azorius-control.txt --pilot ollama --seed 1`

- 結果：Forge AI 獲勝，雙方合計 28 回合，16 分鐘。對手最低被打到 4 點。
- 決策 31 次（priority 26、attack 4、mulligan 1），**全部是合法回答**：沒有重問，也沒有退回 Forge AI。結構化輸出加上 Java 端的驗證，格式問題等於零。
- 速度：平均 30.6 秒，中位數 28.9 秒，最慢 77 秒（第一次含載入模型 48 秒）。prompt 平均約 3,900 token、最多 6,800；輸出平均 140 token。
- 打得好的地方：第 1 回合下 Swiftspear 就攻擊；知道對手掉血後 Light Up the Stage 可以用 Spectacle 費用；用 Play with Fire 打掉 Teferi；從 Light Up the Stage 放逐的牌打地。
- 打錯的地方：
  - 以為場上的 Portable Hole 會放逐之後才進場的 2 費以下生物，第 9 回合因此一度不敢下生物；第 19 回合把 Eidolon 當成 3 費。都是讀錯規則敘述，不是流程問題。prompt 已加一行說明觸發式能力只觸發一次。
  - 沒有目標的動作也會填 targets（引擎會忽略）。prompt 已說明沒有目標就給 []。
- 沒測到：阻擋（對手攻擊時我方都沒有能擋的生物）、重問流程。
- 另外：這台的 `gpt-oss:20b` 模型檔在 Ollama 0.32.9 載入失敗（`tensor ... size overflow`），可能要重新 `ollama pull`。

### 2026-12-11：升級 Ollama 0.40.21 後重跑，加上 OpenAI 相容後端

同一組牌、`--seed 1`，LLM 駕駛 Mono Red 對 Forge AI 的 Azorius Control。兩局都是 Forge AI 獲勝，都沒有重問、也沒有退回 Forge AI。

| | 12-10：gemma4:26b（Ollama 0.32.9） | gemma4:26b（Ollama 0.40.21，原生 API） | ministral-3:14b（llama-server，`openai` 後端） |
|---|---|---|---|
| 決策次數 | 31 | 26 | 36 |
| 每次決策 平均／中位數／最慢 | 30.6／28.9／77 秒 | 27.7／27.5／46 秒 | 5.4／5.4／8.4 秒 |
| 整局 | 28 回合，16 分鐘 | 22 回合，12.1 分鐘 | 28 回合，3.3 分鐘 |
| 顯示卡 | 一部分在 CPU（17 GB 模型） | 27% CPU／73% GPU | 全部在 GPU（約 10 GB） |

- 升級只快了約一成：時間幾乎都花在思考上（平均輸出約 1,800 token，含思考）。新版把「思考＋JSON schema」改成一次生成（Ollama PR #18479），最慢的一步從 77 秒降到 46 秒。想再快，要關掉思考（effort low）或換小模型。
- **新版 Ollama 在這張卡（RTX 5070 Ti）上不穩**：gemma4:26b 連續三次載入失敗，暖機時 CUDA 的 flash attention 核心初始化錯誤（`fattn-mma-f16`：`CUDA error: shared object initialization failed`），llama-server 結束碼 0xc0000409；第四次載入成功，卻卡在一個 42 token 的請求上（顯示卡使用率 3%）。之後再載入就正常了。`OLLAMA_FLASH_ATTENTION` 本來就是 false，但 Ollama 還是傳 `--flash-attn auto`，沒辦法用環境變數關掉。整個放得進顯示卡的 ministral-3:14b 沒遇到。
- ministral-3:14b 快五倍，格式也完全沒問題，但比較常讀錯牌：以為 Eidolon of the Great Revel 能破壞 Portable Hole、把雙方生命記錯。gemma4:26b 的理由比較短，但比較少這種錯誤。
- `openai` 後端實際接的是 Ollama 附的 llama-server（`--no-jinja --chat-template mistral-v7-tekken -c 16384 -ngl 99`，原因見 7.3），設定頁的「試問一題」也通過（3.8 秒，答對）。

## 14. 網頁整合（分支 claude/pilot-web）

`deckanvil viewer` 的網頁可以直接讓 LLM 駕駛：

- **對打頁**：我方、對手各有一個「駕駛」選單，選 Forge AI 或任何一組 LLM 設定；兩邊都選 LLM 就是 LLM 對 LLM。有 LLM 時一次最多 10 × 同時局數（第 16 節，最多 100 局），進度區即時列出每個決策（選擇、理由、秒數、費用、有沒有被引擎拒絕），可以隨時按「停止」，已經打完的局會保留。
- **設定 → LLM 駕駛**：可以存多組設定（`data/pilot-settings.json`，不進 git），每組有後端（Ollama／OpenAI 相容伺服器／Claude、ChatGPT、Gemini API）、伺服器位址（OpenAI 相容）、模型（Ollama 自動列出本機已安裝的模型）、思考強度、Ollama 位址、context 長度、每次決策逾時、附加打牌指示（加進系統提示）。「測試」用固定盤面（對手剩 3 點生命、手上有 Lightning Strike）問一次，顯示回答、理由、耗時、費用和完整 prompt。頁面上方顯示 Ollama 連線狀態和有沒有偵測到 Claude 憑證；API key 可以從網頁貼上，但只會進系統的密碼庫，不會再傳回網頁（界線見 [security.md](security.md)）。
- **錄製**：LLM 對局一樣用 `ReplayRecorder` 錄完整回放。`--bridge`／`--agent N` 讓指定座位改用 `AgentSeats` 建立的 LLM 控制器。決策寫在結果資料夾的 `decisions.jsonl`，`log_index` 對應回放的 `steps[].i`，`/api/replay` 會把那一局的決策放在 `decisions` 欄位；每局另有訓練檔（第 10.1 節）。
- **CLI**：`deckanvil pilot` 也經過同一個錄製器（2026-12-11 起），只駕駛一個座位（`--seat 0` 或 `--seat 1`），LLM 對 LLM 目前要從網頁開。

雙方都是 LLM 時，每個座位各有一個後端實例（各自的筆記和已知牌），bridge 依決策請求裡的 `seat` 轉給對應的後端。

## 15. 匯出分析檔

Claude Code 只負責分析（`.claude/skills/deck-analysis`），不駕駛對局。2026-12-11 曾經加過讓 Claude Code 透過檔案佇列答題的 skill 模式駕駛，同一天移除：它不是需要的用途，而且雙方都選它時，同一個 session 會同時看到兩邊的手牌。

- **匯出分析檔**：`src/deckanvil/export.py` 用 viewer 的 `load_replay` 讀回放（錄製器或文字 log 都可以），輸出 Markdown：分析指示 → 牌表 → 勝負表 → LLM 統計 → 每局逐回合（回合開始列生命、雙方手牌、戰場；略過 PHASE／MANA；牌的實體編號和觸發的附加資訊去掉；玩家名換成「我方／對手」），LLM 決策依 `log_index` 插在對應的 log 前。網頁 `GET /api/export/{run}?game=…`，CLI `deckanvil export`。一局約 1–2 萬字。

## 16. 同時跑幾局（網頁的對打和店家賽）

### 16.1 名額

一局在任何時刻最多只有一個請求在等 LLM：Forge 等回答才繼續，雙方輪流，就算兩邊都是 LLM 也一樣。所以「同時跑 N 局」等於「對那台伺服器最多 N 個同時請求」。名額跟著**伺服器**，不跟著駕駛：

- 伺服器的 key：OpenAI 相容伺服器是 `base_url`、Ollama 是 `ollama_host`、Claude 全部算一個 `claude`。同一台 vLLM 上換指示、換思考強度的好幾個駕駛共用名額。
- 設定存在 `data/pilot-settings.json` 的 `servers`：`{"http://127.0.0.1:8000/v1": {"backend": "openai", "parallel": 4, "checked": {...}}}`。沒設定過是 1，跟以前一樣。網頁在「設定 → LLM 駕駛」編輯駕駛時改，跟駕駛一起儲存；已經沒有駕駛在用的伺服器會拿掉。
- viewer 裡一個共用的名額表（`pilot/slots.py` 的 `LlmSlots`，只在記憶體）：對打和店家賽都從這裡拿、用完還。上限每次拿的時候才讀設定，所以改設定對下一個工作就生效；調低時已經在跑的不受影響。「設定 → 對打」列出每台伺服器用了幾個、誰在用。
- **對打**：要的名額＝min(局數, 上限)；雙方用不同伺服器時兩邊都要拿到，取少的。拿到幾個就同時開幾個 Forge（每個 Forge 一組新的駕駛，`record_games` 的 `agent_factory`）；拿到的比要的少就照拿到的跑並寫在進度；一個都拿不到就拒絕並說明誰在用。局數上限是每個名額 10 局（最多 100 局）。
- **店家賽**：任何參賽者都可以選 LLM 駕駛。每場比賽要它用到的每台伺服器各 1 個名額；`tourneyrun.MatchQueue` 照（屆, 輪, 桌）挑第一場可以開打的，拿不到名額的有 LLM 比賽先讓後面 Forge 對 Forge 的比賽打。每場有 LLM 的比賽開一條 `PilotBridge`（資料夾是那場比賽的資料夾），送給 Java 的那一行多 `bridge` 和 `agents`；換備牌 LLM 座位也交給 Forge 的 SideboardAdvisor，不問 LLM。
- Ollama 打完會卸載模型：viewer 建駕駛時關掉自動卸載，名額歸零才卸載，免得還有別的局在用時被卸掉。
- **命令列的 `rollout`／`eval` 不經過 viewer，不算在名額裡**。所以偵測和開工時會讀 vLLM 的 `/metrics`，看到已經有別的請求在跑就提醒。

### 16.2 怎麼判斷可以同時跑幾局（`pilot/capacity.py`）

「設定 → LLM 駕駛」的「偵測…」。先說前提：**同時 N 局 ＝ 對伺服器同時 N 個請求，跟停點無關**。一局在任何時刻最多一個請求在等 LLM，而且一局 99.5% 以上的時間都在等（2026-12-12 用 30 局 gemma-4-12b、精簡停點量的：每局決策秒數總和 ÷ 一局的時間；Forge AI 自己的決策一局加起來只有一兩秒）。停點只改變一局要問幾次、打多久，不改變同時幾個請求，所以不必依停點給不同的建議。

建議值是下面幾項取最小，每一項都寫成一句理由顯示在網頁上：

1. **伺服器設定**（不花資源）
   - vLLM：`{root}/metrics`（Prometheus 文字）的 `vllm:cache_config_info` 標籤 `num_gpu_blocks × block_size` 是 KV 快取總 token；`vllm:num_requests_running`／`waiting` 看有沒有別人在用；`/v1/models` 的 `max_model_len`。KV 估計＝`floor(KV token × 0.9 ÷ 每題 token)`。每題 token 用 `results/` 裡這個模型打過的決策（`decisions.jsonl` 的 `usage`，對打、評測／批次、店家賽的比賽都算，至少 30 個）輸入加輸出的 P90 × 1.25；沒有紀錄時用 8,000。
   - 有實測時 KV 估計只當參考：KV 不夠時 vLLM 會排隊或搶占（preemption）重算，代價是變慢，不會出錯；實測已經會看到變慢。估計比實測少時加一句提醒。沒實測時它就是上限。
   - 前綴快取不另外算：同時跑的各局只有系統提示（約 770 token）能共用，佔每題約 4,700 token 的 16%；KV 的大頭是輸出（思考）。
   - llama-server：`{root}/props` 的 `total_slots` 直接當上限。
   - LM Studio、Ollama、其他：讀不到，只靠實測。
2. **實測**（勾了才做，約 3～6 分鐘，會佔用顯示卡）
   - 題目大小接近實際對局：範例盤面補到輸入約 2,500 token（vLLM 用 `/tokenize` 算，其他伺服器用字數估），輸出固定 2,000 token（vLLM 用 `min_tokens = max_tokens`；其他伺服器只能設上限）。範例題原本只有輸入約 1,300、輸出 550～1,000，實際對局輸入平均 2,528、輸出平均 2,182、P90 3,709（777 個決策），用範例題測會把同時處理量估得太好。
   - 直接打 `/v1/chat/completions`（Ollama 是 `/api/chat`），不經過駕駛、不檢查答案合不合法，只量速度；系統提示最前面加一段亂數，避免前綴快取讓結果好看得不真實。
   - 同時 1、2、4、8、16 題，再加上上限本身（上限是記憶體、llama-server slot、16 裡最小的，例如上限 6 就測 1、2、4、6）。每一級每個名額連續送題 20 秒，之後不再送新題、等送出去的回來。
   - 每一級記：每秒輸出的 token（合計，這一級的吞吐量）、每題自己每秒輸出幾個 token、照實際對局的輸出 P90（有紀錄用紀錄，沒有用 3,700）估一題要幾秒、錯誤；vLLM 另外每 0.5 秒讀一次 `/metrics`，記平均和最長連續排隊、被搶占幾次。
   - 比吞吐量用每秒輸出的 token，不用每分鐘幾題：每題輸出長短差很多時，題數的雜訊比差異還大（舊版就是因為這樣，同時 2 題算出「沒變快」停在 1 局，實際上同時 4 題的輸出吞吐量是 1 題的 2.5～3 倍）。
   - 馬上停、取上一級：有錯誤或逾時；伺服器持續排隊（平均超過 0.5 題，或連續 5 秒以上；vLLM 的 chunked prefill 偶爾短暫排一題是正常的）；照實際對局的輸出估一題超過駕駛逾時的三分之一，或最慢一題超過逾時的一半（碰到長的決策容易逾時、交給 Forge AI）。
   - 沒有明顯變快：每秒輸出的 token 比目前最好的那一級多不到 15%。不馬上停，連續兩級都沒變快才停；中間一級沒變快、下一級又明顯變快，就用下一級。
   - 開始前伺服器上已經有請求在跑時先問使用者，測出來會偏低。
   - vLLM 的 `max_num_seqs`（啟動參數，同時超過這麼多題一定排隊）`/metrics` 讀不到，靠排隊偵測發現。
3. **這台電腦的記憶體**：每局一個 Forge，LLM 對局的 Forge 大多在等、CPU 用不多，所以只算記憶體（跟 `sysinfo` 一樣保留 2 GB、每個 Forge 算 `-Xmx`）。
4. 上限 16。

Claude 不實測（會花錢），只算記憶體，提示上限看 API 用量等級的每分鐘請求數；同時跑越多費用不變，只是比較快。Ollama 可以實測：超過 `OLLAMA_NUM_PARALLEL` 時它會排隊，實測就會看到不再變快。

偵測結果（時間、建議值、理由、有沒有實測）記在 `servers` 的 `checked`，編輯駕駛時顯示在「同時跑幾局」下面；套用之後要按「儲存」才寫入。

### 16.3 停點和時間預估

停點讓一局要問幾次（第 6 節不呼叫 LLM 量的：每回合精簡 3.1、加強 4.5、完整 8.2 次），一局的時間幾乎都在等 LLM，所以時間和費用跟著決策次數成正比。對打頁和店家賽頁的預估以精簡為準（對打每局 10～20 分鐘、店家賽每場三戰兩勝 30～60 分鐘），選了加強乘 1.5、完整乘 2.5～3，有好幾個 LLM 時照停點最多的那個算，超過兩小時改寫小時。上面的時間都是一方 LLM、另一方 Forge AI；兩邊都是 LLM 時每局要問的決策多一倍，兩邊輪流問（只佔一個名額），所以時間再乘 2：對打直接乘 2，店家賽把時間照「LLM 座位」算（每個 LLM 參賽者打一場算一份，兩邊都是 LLM 的比賽算兩份），並寫出最多幾場兩邊都是 LLM。這個 2 倍是推估，還沒用 LLM 對 LLM 的對局量過。

精簡的實際數字（2026-12-12，30 局 gemma-4-12b、medium，紅快攻對藍白控制）：每局平均 23.9 個決策、15.3 分鐘（P90 22.9 分），一回合 1.5～1.8 個決策，比上面不呼叫 LLM 量的少，倍數會跟著牌組變。**加強、完整還沒用真的 LLM 對局量過**，倍數是推估，之後要補：各跑一個小評測組，量每局決策數、每局分鐘數、每題 token 的 P90、等 LLM 的比例。

## 離線持牌校準與配對評測

在專案根目錄用 `uv run`、JDK 17 和本機 Ollama 執行。請把 Forge 和使用者目錄換成實際路徑。每次使用新的輸出目錄。

```powershell
uv run python -m deckanvil.pilot.calibration_pool --forge ./forge --user ./forge-user --out data/pool
uv run python -m deckanvil.pilot.calibrate data/pool data/calibration.json
uv run python -m deckanvil.pilot.study --forge ./forge --user ./forge-user --out data/paired --calibration data/calibration.json --model gemma4:e4b --games 1 --seed 20261218
uv run python -m deckanvil.pilot.compare data/paired
```

可直接用 `benches/response-calibration.json` 略過前兩步。也可以把第二步輸入改成獨立的已結束 Forge 回放目錄。校準集、留出集和勝率評測必須分開，勿把評測輸出放進校準目錄或用同一批對局調參。工具不會自動判斷不同目錄是否來自同一場比賽。

- `calibration_pool` 讓 Forge AI 互打五組單色範例，每組 24 局。校準器按批次種子和局號去重，以 SHA-256 對兩者的組合取模 5，餘 0 留出。相同組合即使牌組不同也只保留一局。
- 每回合首次 MAIN1 估計非主動玩家的持牌率。僅使用手牌與牌庫張數、公開戰場和墓地及先前階段見過的公開牌。先預測，才讀賽後手牌名稱作二元標籤。離線視角少了實戰可能有的亮牌、牌面文字和放逐資訊。全知回放及牌表快照留在本機，請勿傳給模型。
- 每張牌的係數為（命中數 + 20）除以（預測機率總和 + 20）。只擬合介於 0 和 1 的機率，無正例的牌保留原估計，整批無正例時拒絕擬合。未知持牌率乘上係數後最高 99.9%，確定值不變。報表列出校準前後的平均平方誤差及校準後每 10 個百分點區間的平均預測和命中率。一般遊戲仍使用原先驗。
- `study` 可用 `--deck`、`--opponent` 換牌組。預設三組各跑兩個座位，每個座位跑 `--games` 局。固定 minimal 停點、溫度 0、模型種子及 16384 上下文。off 關閉推演，mcp 提供工具和公開線索，risk 再加入校準後機率與風險排序。模型自行決定是否使用。中斷後可用 `--arms risk` 等選項分組執行，既有座位目錄不會覆寫。
- `compare` 賽後核對設定、牌組快照摘要與局號。勝率為勝局除以總局數，和局不算勝。delta_pp 為前組減後組的勝率百分點，gained 和 lost 計成對的勝負變化。Wilson 區間只作單組參考。tool_prompts 含重問，simulation_decisions 計有推演回傳紀錄的回答次數，lines_returned 計回傳路線，可能包含無效步驟。seconds 為決策總秒數，game_ms 為整局總毫秒數。

### 本機 vLLM 的三組配對實測

在專案根目錄執行，替換兩個 Forge 路徑並指定未使用的輸出目錄。模型服務固定在 `http://127.0.0.1:8000/v1`。三組各跑兩個座位，以下設定共 18 局。記憶體不足時降低 `--jobs`。

```powershell
uv run python -m deckanvil.pilot.study --vllm --model gemma-4-12b --games 3 --jobs 6 --seed 20261218 --forge ./forge --user ./forge-user --calibration benches/response-calibration.json --out data/gemma12
uv run python -m deckanvil.pilot.compare data/gemma12 --audit --output data/gemma12-report.json
```

若保存了舊版六局的原始評測目錄，第二步可加 `--baseline data/paired`。這需要原始決策檔，只有上次的匯總 JSON 無法重算。舊組和新組的付款格式、模型、重問次數及取樣設定不同，不能把差異全部歸因於單一修正。

- 使用本機 vLLM 時，固定溫度 0、重複懲罰 1.08、最多 2048 輸出 token，關閉思考。三組皆隱藏對手名稱和牌組。各局分開記憶。只有對手使用 Forge AI。
- 評測子行程設 `DECKANVIL_STRICT_PILOT=1`。每題至多嘗試五次，優先權無合法回答時讓過，可選費用未完成則不付。必要決策無法完成會報錯，禁止以 AI 答案補齊。平常對局不套用此設定。分類為必須交給引擎代選細節的動作會被退回。
- 付款失敗率用「付款被退回 + 執行才發現的付款失敗」除以「上述失敗 + 成功支付的有費用動作」。重問或同一動作重試會再計一次。未選支付、讓過、免費動作及其他純目標錯誤不計。使用本次回覆的 `engine_error` 分類，不能用上一筆的 `rejected`。只比較可辨認的法術力付款。
- MCP 主動使用率按每局不同決策 ID 計算，有送出工具請求的決策數除以有工具提示的決策數。重問合併。未提供工具時比率為空值。另列真正的 RPC 次數、要求路線、收到路線與結算完成路線。舊紀錄缺少 RPC 計數時，只能由是否收到推演結果判斷有無使用。
- `--audit` 在對局結束後才用完整回放檢查局號、種子、結果、逾時和已知的隱藏資訊洩漏模式。檢查結果只寫入計數，原始手牌與牌表不送入模型。這項偵測無法排除所有文字側漏。
