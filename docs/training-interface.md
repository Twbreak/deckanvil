# 訓練專案的介面需求：DeckAnvil 要提供什麼

> 狀態：M1 只剩 Linux（A4），其他都完成（2026-12-11 起實作）。正式評測組的 `forge`、`base` 基準 2026-12-13 跑完，過程中發現 Forge AI 會擋掉模型想打的某些牌，同一天修好（見 A5）。`base` 要重跑，但不用馬上：舊的紀錄濾過之後可以先用，第一個微調模型評測之前再重跑（見 E3）。2026-12-12 收到訓練專案的驗收回饋，採納後的調整見第 8 節，開發順序見第 6 節。
> 用途：另開一個專案微調 LLM。DeckAnvil 是它的對戰環境、錄製器、裁判和評測工具，訓練專案只專注在 LLM 訓練。這份文件列出訓練專案對 DeckAnvil 的需求，以及 DeckAnvil 目前缺什麼。

## 1. 背景：訓練專案要做什麼

目標是微調出一個模型：

- 很會打 MTG，什麼牌組都能上手；
- 能解釋一副牌的邏輯；
- 解釋裡的說法（例如組合技）可以用 Forge 的卡片腳本實際跑通來驗證。

開發路線：

```
0. 評測基準＋環境補齊
1. 會打、會解釋：LLM 跟 Forge AI 對戰 → 錄下對局 → 教練（強模型）復盤 → 微調   ┐
2. 價值模型：Forge 大量自打，訓練「盤面 → 勝率」，替每個決策打分數                ┘ 可以並行
3. 拉高上限：強化學習或打牌時搜尋，加上自我對打
   ↺ 用新模型的對局回到 1、2

貫穿全程：卡片理解（沒看過的牌也讀得懂）、Forge 驗證（組合技與解說）
之後：每次新系列的維護
```

第 1 步本質上是 DAgger：學生自己打，老師在學生實際走到的盤面上標出正確答案。所以訓練資料就是 DeckAnvil 錄下來的對局。

## 2. 分工

| | DeckAnvil | 訓練專案 |
|---|---|---|
| 負責 | Forge、Java、規則與合法性、隱藏資訊過濾、亂數種子、錄製、Forge 驗證、統計 | prompt、模型、推論伺服器、教練復盤、資料集、微調、價值模型訓練、要不要換新版 |
| 不碰 | 模型怎麼訓練、prompt 怎麼調 | Java、Forge 內部 API |

原則：

1. **prompt 歸訓練專案。** prompt 格式本身就是訓練的一部分，會一直改。DeckAnvil 只提供結構化盤面和合法動作；`src/deckanvil/pilot/prompt.py` 留著當預設的參考版本，訓練專案可以直接用，也可以換掉。
2. **隱藏資訊的邊界由 DeckAnvil 保證。** 訓練專案拿到的「觀測」只會有那個座位看得到的東西，全知資訊放在另外的欄位，不可能混用（B3）。
3. **格式都有版本號。** 訓練專案鎖定版本；DeckAnvil 改格式就升版本，並寫進變更紀錄（B4）。
4. **規則和合法性永遠由 Forge 判斷。** 訓練專案送來的答案，Java 端一律重新驗證，現在就是這樣（見 [agent-pilot.md](agent-pilot.md) 第 8 節）。

## 3. 介面形式

三種，各管一件事：

| 形式 | 用在 |
|---|---|
| **HTTP 策略介面**：DeckAnvil 對戰時呼叫訓練專案的伺服器 | 每次決策（A1） |
| **CLI＋任務檔** | 批次對戰、評測、大量自打、驗證（A2、C、D1、E） |
| **Python 套件**：訓練專案用 `uv add` 依賴 DeckAnvil | 讀紀錄、取得訓練用的觀測、呼叫驗證（B、C） |

### 3.1 策略介面

2026-12-12 已經照這一節實作（A1），完整格式、出錯時怎麼處理、範例伺服器見 [policy-server.md](policy-server.md)。

對應現在的 `Backend` 介面（`src/deckanvil/pilot/backends.py` 的 `start_game`／`decide`／`end_game`），改成 HTTP：

- `POST /start_game`：牌表、玩家、座位、種子。策略伺服器可以拿來建快取前綴。選填。
- `POST /decide`：一次決策。只有這個一定要實作。
- `POST /end_game`：勝負、回合數。選填。
- `GET /info`：伺服器上是哪個模型。選填，開打前問一次，內容寫進紀錄。草案沒有這個端點；加上它，同一個位址換了模型時，評測才看得出來。

`/decide` 的請求：

```jsonc
{
  "schema": "deckanvil-decide/1",
  "run": "rollout-student~m01",   // 結果 id，跟網頁的結果列表一樣
  "game": 3, "seat": 0, "seed": 12345,
  "hello": { /* 開局資料：雙方玩家、自己的牌表，跟 /start_game 的一樣 */ },
  "request": { /* Java 送給 bridge 的 decide 請求原文：kind、state、actions、card_texts、recent、log_index，重問時加上 error、previous */ },
  "memory": { "notes": "上一次決策留下的筆記", "known_cards": ["對手已經秀出的牌", "..."] }
}
```

回應跟現在的答案一樣，多一個 `meta` 讓策略伺服器記自己的資訊：

```jsonc
{"action": "a2", "targets": [[45]], "reason": "…", "notes": "…",
 "meta": {"model": "student-v3", "tokens": 812}}
```

不想回答就回 `{"delegate": true}`，交給 Forge AI。逾時、連線錯誤、格式錯誤：附上原因（`retry_reason`）重問一次，再不行就交給 Forge AI，並記在紀錄裡。

筆記（`notes`）和已知牌（`known_cards`）由 DeckAnvil 保存，跟開局資料（`hello`，草案沒有）一起每次附上，所以策略伺服器可以是無狀態的，紀錄也是完整的。`hello`、`request`、`memory` 跟訓練檔的 `start.hello`、`obs`、`memory` 一模一樣，訓練和對戰可以共用同一段組 prompt 的程式。

### 3.2 任務檔（草案）

```jsonc
{
  "schema": "deckanvil-job/1",
  "seed": 12345,                 // 整批一個；第 g 局用 gameSeed(seed, g)
  "games": 20,                   // 每組配對幾局
  "swap_seats": true,            // 每組配對雙方各坐一次
  "parallel": 4,
  "stops": "minimal",
  "record": "full",              // full：完整回放；summary：只留勝負
  "pairings": [
    {"decks": ["decks/a.txt", "decks/b.txt"], "pilots": ["policy:student", "forge"]}
  ],
  "policies": {
    "student": {"type": "http", "url": "http://127.0.0.1:9000", "timeout": 60}
  }
}
```

駕駛可以是 `forge`（Forge AI）、`policy:<名稱>`（外部策略），或現有的 `claude`／`ollama` 設定。

## 4. 需求

優先順序：**P0** 是第 0、1 步就要有的；**P1** 是第 1 步後段到第 2 步；**P2** 是第 3 步。

### A. 對戰環境

#### A1 外部策略介面（P0）

- **要做**：3.1 節的 HTTP 策略介面，新增一種後端，把決策轉給外部伺服器。
- **現況**（2026-12-12）：完成，附帶的 P1 也完成。格式和用法見 [policy-server.md](policy-server.md)，後端在 `pilot/http_policy.py`，範例伺服器是 `examples/policy_server.py`（永遠選第一個合法動作）。批次（A2）、評測（E1）、比較（E2）都能用；網頁設定和 `deckanvil pilot` 沒有這個選項。
- **跟草案不同的地方**：
  - 每題多附開局資料 `hello`，伺服器才真的可以無狀態；
  - 多一個選填的 `GET /info`，記下伺服器上是哪個模型；
  - `known_cards` 每種駕駛的訓練檔都有，拿 Claude 打的紀錄訓練時欄位也一樣。
- **驗證**（2026-12-12，真的 Forge、平行 4 個）：
  - 範例伺服器打完 24 局（對 Forge AI，以及兩邊都是外部策略）。743 個決策全部標明 `backend: http`，伺服器收到的 835 個請求跟訓練檔逐一相同，`find_leaks` 沒有洩漏。
  - 另一個伺服器故意讓兩成左右的請求出錯（500、斷線、壞掉的 JSON、逾時），中途還關掉重開一次：8 局照樣打完，再問後成功的 30 題、交給 Forge AI 的 15 題都記了原因。
  - 還沒接過真的微調模型。
- **完成條件**：用一個測試用的策略伺服器（例如永遠選第一個合法動作）跑完整局，紀錄裡每個決策都標明來自外部策略。
- **附帶（P1）**：OpenAI 相容後端，用 DeckAnvil 自己的 prompt，接 vLLM 這類伺服器。方便直接評測一個模型，不用另外寫策略伺服器。
- **期限**（2026-12-12 回饋）：
  - 訓練專案會用自己的 prompt 格式微調。評測微調後的模型時，模型看到的格式要跟訓練時一樣，所以**第一個微調模型評測之前，A1 要完成**。
  - 不採用「讓 `openai` 後端可以換掉 `prompt.py`」的做法：prompt 歸訓練專案（原則 1），A1 就是為這件事做的。

#### A2 無頭批次指令（P0）

- **要做**：`deckanvil rollout job.json`，照 3.2 節的任務檔跑。平行開多個 Forge；中斷後再跑同一個任務檔，會跳過已經完成的局；單局出錯只影響那一局。
- **現況**（2026-12-11）：完成，用法見 [rollout.md](rollout.md)。
  - 任務檔照 3.2 節，駕駛目前是 `forge`、`policy:<名稱>`（任務檔裡的 LLM 設定，欄位跟網頁設定一樣）、`profile:<id>`（網頁存的設定）。`policies` 也可以是外部策略（`"type": "http"`，A1）；`record: summary` 等 D1。
  - 結果在 `results/rollout-<任務檔名>/`，每一組（配對 × 座位順序）是一般的回放資料夾（`matches/m01`、`matches/m01-swap`…），`training_view`、`find_leaks` 可以直接用；網頁結果列表列出每一組、可以回放。
  - 平行：組數多時好幾組同時跑；組數少時每組開好幾個 Forge。LLM 駕駛也能平行，每個 Forge 各自一個 bridge 和一組駕駛（`record_games` 的 `agent_factory`）。
  - 續跑：已經打完的局跳過，沒打完的局的決策紀錄、回放、訓練檔先清掉再重打；種子、配對、牌表內容、駕駛設定改過就拒絕。沒打到的局（Forge 異常結束、LLM 斷線）整批跑完後自動再試一次。Java 端多了 `--only` 指定局號。
  - 網頁對打和 CLI 的 `pilot` 不變。
  - 2026-12-12 訓練專案驗收通過：中斷兩次再續跑，都只補沒打完的局；同一個種子從頭跑一次，160 局每一步都一樣。
- **補充（回饋第 5 項，2026-12-12 完成）**：
  - **現象**：強制結束後，`rollout.json` 的 `games_done` 跟各組 `run.json` 合計對不上。實測一次是 76 對 79，另一次是 121 對 119。
  - **原因**：錄製器先呼叫 `on_game`，再節流寫 `run.json`（每 2 秒，`viewer/recorder.py`）。`rollout.json` 自己也節流寫。強制結束時，兩邊各自落後一段。
  - **改法**：`rollout.json` 不再自己數局數、也不再自己節流。錄製器每寫完一次 `run.json`，就把裡面已經打完的局交給批次指令（`record_games` 的 `on_saved`），`rollout.json` 馬上跟著更新。各組的 `done`、`wins`、`draws` 也一樣。強制結束時兩邊對得起來，除非剛好停在寫這兩個檔案的中間。
  - `status: running` 時，這個數字可能比實際打完的少幾局，[rollout.md](rollout.md) 有註明。
  - 續跑本來就以 `run.json` 和回放檔為準，結果不受影響。
  - **順便修**：一局打到一半 Forge 當機、同一次執行裡自動再試成功時，`decisions.jsonl` 會留下兩份那一局的決策，`pilot_stats` 和 `eval.json` 的決策數、秒數、費用會多算。現在重打前先清掉。訓練檔（`game-XXX.pilot.jsonl.gz`）每局一個、重打時整個換掉，沒有這個問題。
- **完成條件**：一個任務檔跑 2 組配對 × 雙方各坐一次 × 20 局，平行 4 個 Forge。中途停掉再執行，最後局數一樣，而且沒有重複的局。

#### A3 逐局種子與執行環境紀錄（P0）

- **要做**：所有會開 Forge 的指令都用 `gameSeed(seed, g)` 決定第 g 局的亂數。每批結果記下 DeckAnvil 版本（git commit）、Forge 版本、停點、每個座位的駕駛和模型。
- **現況**（2026-12-12）：完成（`forge-sim` 除外）。LLM 的取樣參數和思考開關見下面的「補充」。
  - 錄製器（網頁對打、`deckanvil pilot`、店家賽）逐局用 `gameSeed(seed, g)`，種子記在 `run.json`。`record_games(first_game=N)` 可以只跑第 N 局起的幾局，局號決定亂數，所以跟整批裡的同一局一樣。
  - `run.json`、`tournament.json`、`forge-sim` 的 `summary.json` 記下 `environment`：DeckAnvil 版本、git commit、有沒有還沒提交的修改、Forge 版本和指紋（`src/deckanvil/environment.py`，格式見 [formats.md](formats.md)）。有 LLM 駕駛時 `run.json` 另有 `pilot_config`：每個座位的後端、模型、思考強度、停點。訓練檔每局的 `start` 行也有同樣的設定。
  - 用真的 Forge 驗證過（`tests/test_forge_integration.py` 的 `same_seed` 兩個測試）：雙方 Forge AI 時，第 3 局單獨跑和整批跑每一步都一樣（只差結尾的實際耗時）；有 LLM 座位時起手一樣。LLM 座位全部交給 Forge AI 時，整局 508 步也一樣；真的接 LLM 時，模型每次回答不一定相同，只保證起手和牌庫順序。
  - `forge-sim` 用 Forge 內建的 sim 模式，沒有種子參數，所以不能重現；要可重現的大量勝率，用 A2 的批次指令（`record: summary`）。
  - **重打不一樣的問題**（2026-12-12，訓練專案回報，已修正）：雙方都是 Forge AI 時，少數對局重打會不一樣。原因有兩個，都在 Forge 2.0.16 的 AI 裡，跟種子、平行局數無關：
    - **Flashback 的無窮遞迴**：兩張 Flashback 都在墳場、其中一張又可以打的時候（實際看到的多半是 Tablet of Discovery 剛磨到、這回合可以打），AI 評估 A 要不要重放 B，B 又要問能不能重放 A，一直繞下去直到 `StackOverflowError`，那次決策就放棄。每一層都會抽亂數，而真正爆掉的深度每次差幾十層，所以之後的亂數全部錯開，勝負可能改變。把會發生的兩局各重打 12 次，各有 10 種和 11 種結果。`decks/` 裡有 Flashback 的是 Four-Color Control；另外有 42 張牌用同一套 AI 邏輯（例如 Snapcaster Mage），沒有測過。
      - 上游：遞迴在 [`ComputerUtil.targetPlayableSpellCard`](https://github.com/Card-Forge/forge/blob/forge-2.0.16/forge-ai/src/main/java/forge/ai/ComputerUtil.java#L3178)。原始碼註解知道產法術力的儀式牌會造成堆疊溢位，只擋了那一類。2026-12-12 使用者查過，Forge 的 GitHub 沒有人回報，最新版也還沒修。
    - **必須攻擊的生物**：AI 用好幾條執行緒同時檢查，誰先檢查完誰先加進攻擊者名單，所以攻擊順序不固定。
    - **修法**：錄製器用自己的亂數產生器（`ReplayRecorder.GameRandom`），抽出來的數不變，但呼叫超過 500 層就丟出同樣的錯誤，每次都停在同一個地方；Java 加 `-XX:ActiveProcessorCount=1`，攻擊檢查只用一條執行緒。一般對局和店家賽都有套用。
    - **影響**：沒有碰到這兩種情況的對局，打法跟以前完全一樣。碰到的對局，同一個種子會打出跟舊版不同的結果，所以新舊結果不能逐局對照。
    - **驗證**：兩份正式評測組 322 局各重打兩次，每一步都一樣。跟修正前的 `forge` 基準比，贏家全部相同；312 局連每一步都一樣，4 局步數不同（都碰到遞迴），6 局只有攻擊順序不同。沒碰到遞迴的對局呼叫最深 74 層，離上限很遠。兩份合計從 7 分半降到 5 分半。`tests/test_forge_integration.py` 的 `despite_forge_ai_bugs` 會重打兩個原本不一樣的對局（要有 Forge 才跑）
- **完成條件**：雙方都是 Forge AI 時，同一個種子的第 N 局，不管單獨跑還是放在整批裡跑，都打得一模一樣。有 LLM 時，至少起手和牌庫順序一樣（洗牌發生在任何決策之前）。
- **補充（P0，回饋第 1 項，2026-12-12 完成）：LLM 的取樣參數和思考開關**
  - **原本的現象**：
    - `openai` 後端只送 `reasoning_effort`，有的模型不讀這個欄位。例如 Gemma 4 的 chat template 只看 `enable_thinking`。
    - 模型實際有沒有思考，取決於伺服器的啟動參數（vLLM 的 `--default-chat-template-kwargs`），紀錄裡的 `effort` 看不出來。
    - `temperature`、`top_p`、`max_tokens` 都沒送，用的是伺服器預設，紀錄裡也沒有。
    - 結果：同一個模型開、關思考各跑一次評測，兩份 `eval.json` 的駕駛設定一模一樣，讀的人分不出來。
  - **要做**：
    - 駕駛設定（任務檔的 `policies`、`eval --pilot` 的設定檔；網頁的設定頁不一定要開出來）加選填的 `chat_template_kwargs`、`temperature`、`top_p`、`max_tokens`、`seed`。`openai` 後端原樣放進每個請求，vLLM 每個請求都接受這些欄位。
    - 這些欄位寫進 `run.json` 的 `pilot_config`、訓練檔的 `start`、`eval.json` 的 `pilot.config`。
    - **沒填的欄位就不出現在設定裡**：續跑時會逐字比對駕駛設定，這樣已經有的結果還能續跑。
    - 開工時記下 `/v1/models` 回傳的那個模型的資訊（vLLM 有 `max_model_len`、`root`）。
    - [agent-pilot.md](agent-pilot.md) 7.3 節註明：`effort` 只會變成 `reasoning_effort`，對哪些模型沒有作用，那些模型要改用 `chat_template_kwargs`。
  - **完成條件**：同一個模型開、關思考各跑一次評測組，兩份 `eval.json` 的駕駛設定不一樣，`compare` 標出差在哪裡（見 E2）。
  - **做法**：
    - 欄位和檢查規則在 `pilot/settings.py` 的 `SAMPLING`，說明見 [agent-pilot.md](agent-pilot.md) 7.3 節。填在其他後端會直接報錯，不會默默忽略。
    - 模型資訊記成 `server_model`，在 `run.json` 的 `pilot_config` 和訓練檔的 `start`。`eval.json` 的 `pilot.server_models` 從訓練檔整理出來，列出打這些局時用過的每一種，所以中途換過模型檔也看得出來。
    - 完成條件用假的伺服器驗證（`tests/test_eval.py` 的 `test_same_model_with_and_without_thinking`）。真的 vLLM 還沒跑過。

#### A4 能在 Linux 上跑（P0）

- **要做**：訓練機多半是 Linux。批次指令、錄製器、Java 編譯要能在 Linux 上跑，最好附一個 Docker 映像。
- **現況**：只在 Windows 用過。
- **完成條件**：在乾淨的 Linux 容器裡跑完 A2 的完成條件。

#### A5 接管更多決策（P1）

- **要做**：觸發的目標、可選觸發、占卜／刺探、棄牌、搜尋牌庫，都能問外部策略（施放和起動時的模式、X 值、目標已經完成，見下面）。每個決策都標明最後是誰決定的：策略、重問後的策略、Forge AI（退回或交辦）。
- **現況**：這些都直接交給 Forge AI，紀錄裡看不到（[agent-pilot.md](agent-pilot.md) 3.4 節）。
- **Forge AI 會擋掉模型選的牌**（2026-12-13 跑 `base` 基準時發現，同一天修好）：
  - 原因：指定堆疊上咒語、選模式、有 X 費用的牌，以前模型只決定「要不要打」，細節交給 Forge AI 的 `canPlaySa` 填。但它同時會判斷值不值得打，覺得不值得，這個動作就被退回。重問後還是不行，那一步改由 Forge AI 決定。
  - 修法：模式、X 值、目標、分配的點數都列給模型選，Forge 只檢查合不合規則、付不付得起（[agent-pilot.md](agent-pilot.md) 3.3 節）。prompt 升到第 3 版，外部策略的請求和回答多了 `modes`、`x`（[policy-server.md](policy-server.md)）。只剩約 40 張由對手或隨機決定的牌還是舊做法。
  - 驗證：用隨機選選項的駕駛，在真的 Forge 上用 5 副牌打了 36 局（含 Four-Color Control 互打），選的模式、X、目標都照著打出來，沒有一次施放失敗；被退回的都是真的付不起或目標數量不對。每題都交還給 Forge AI 的駕駛，改版前後打出來的 12 局一模一樣。
  - 修好以前，`base` 基準裡的次數（「想打」是模型第一次就選它的決策數）：

    | 牌組 | 因為擋牌改由 Forge AI 決定 | 主要是哪些牌（想打 → 打出） |
    |---|---|---|
    | Four-Color Control（`trained`） | 274／1950 個決策，14.1% | Jeskai Revelation 351 → 48、No More Lies 53 → 17、Spell Snare 22 → 13 |
    | Azorius Control (example)（`heldout`） | 77／2026 個決策，3.8% | Shark Typhoon（循環的 X）200 → 54、Absorb 50 → 25、Dovin's Veto 27 → 18 |
    | 其他 5 副 | 1 次 | green 的 Defend the Rider |

  - 不重跑也能先用（使用者 2026-12-13 決定先往下走）：訓練資料用 `training_view(…, own_decisions=True)` 濾掉受影響的題目（[agent-pilot.md](agent-pilot.md) 10.1 節）。`trained` 的 5,009 題剩 3,790 題：紅先鋒 1,047、Air Nomad Legacy 1,643、Four-Color Control 1,100。剩下的沒有反擊咒語和選模式的例子，要靠新錄的對局補。`heldout` 是考題，不能拿來訓練。
    - **拿這批題目訓練，`trained` 就要換種子。** 它們是 `trained` 評測組自己的局，種子固定，微調後再考同樣的局，等於先看過考題。換種子後 `forge`（約 3 分鐘）和 `base` 的 `trained` 都要重跑；`base` 本來就要重跑，所以不會多花時間。不換的話，只能看 `heldout`。
  - 影響：這次 `base` 的成績裡，這兩副牌有一部分是 Forge AI 在打，所以要重跑。prompt 第 2 版以前的訓練資料，也混著「模型選了卻沒打出來」的決策；訓練檔的 `status`、`engine_error` 分得出來。
- **完成條件**：一局對局裡，LLM 那一方所有「需要選擇」的時點都出現在紀錄裡，沒有沉默地交給 Forge AI 的決策。

#### A6 影子 Forge AI（P1）

- **要做**：每個策略決策，順便算出 Forge AI 在同一個時點會怎麼選（只算、不執行），記在紀錄裡。
- **用途**：兩者選得不一樣的地方，是教練復盤時優先看的候選。成本幾乎是零。
- **完成條件**：紀錄的每個決策都有 `forge_choice` 欄位；Forge AI 算不出來時是 `null`。

#### A7 對手資訊開關（P0，A1 之前的過渡，2026-12-12 回饋第 6 項）

- **要做**：駕駛設定加一個開關，讓模型看不到下面這些東西。預設照舊顯示（但下面的「順便修」會改到預設的系統提示）。
  - 對手的牌組名稱；
  - 對手的身分（由 Forge AI 還是另一個 LLM 操作）；
  - 對手的玩家名稱（Forge AI 是 `Ai(2)-…`）。
- **為什麼**：
  - 訓練專案自己重組訓練資料時會拿掉這些資訊。但 A1 做好之前，評測走的是 DeckAnvil 的 `prompt.py`。
  - 沒有這個開關，基底模型、微調後的模型在評測時看到的資訊，就可能跟訓練格式不一樣。
  - A1 做好之後，給模型看什麼由訓練專案的 prompt 決定。這個開關只剩 `claude`、`ollama`、`openai` 後端會用到。
- **順便修**：
  - 系統提示的固定說明寫死「對手由 Forge 內建 AI 操作」（`pilot/prompt.py` 的 `SYSTEM_PROMPT`）。LLM 對 LLM 時，這句話跟牌組段落的「由另一個 AI agent 操作」互相矛盾。
  - 改成：對手身分只寫在牌組段落（`deck_block`），並跟著開關走。
- **順序**：這兩件事都會改到 prompt 文字，所以排在 B6 之後，改完要升 prompt 版本。
- **完成條件**：開關打開時，系統提示和每個決策的 prompt 都不含對手的牌組名稱、身分、玩家名稱，有測試檢查。開關關著時，LLM 對 LLM 的系統提示不再自相矛盾。
- **現況**（2026-12-12）：完成。prompt 升到第 2 版（`deckanvil-prompt/2`）。
  - 開關是駕駛設定的 `"hide_opponent": true`，任務檔的 `policies`、評測的駕駛設定檔、`data/pilot-settings.json` 都可以寫；預設關著。有開才會記在 `pilot_config`、訓練檔的 `start`、`eval.json`，`compare` 會標出兩邊不同。
  - 對手的玩家名稱（`Ai(2)-牌組名稱`）不只在牌組段落，也在事件紀錄、目標候選、可攻擊的對象、堆疊敘述裡。打開時都換成「對手」。
  - 關著時，跟第 1 版只差系統提示少了寫死的那一句，牌組段落和每題的 prompt 都沒變。
  - **訓練專案要注意**：訓練檔的 `hello`、`obs` 仍是原文，裡面有對手的名稱。自己組訓練資料時，除了牌組段落，上面那些地方也要拿掉，才會跟打開開關時看到的一樣；或直接用 `rebuild_prompt`、`rebuild_system`，它們會照紀錄的設定隱藏。

### B. 紀錄（訓練資料的原料）

#### B1 存原始請求（P0，最急）

- **要做**：每個決策都存 Java 送來的請求原文（結構化盤面、帶 id 的合法動作、卡牌敘述、最近事件、重問時的錯誤和上一次的回答），加上當時的 `memory`（筆記、已知牌），以及每局開頭的 `start_game` 內容。
- **現況**（2026-12-11 完成）：每局另存訓練檔 `games/game-XXX.pilot.jsonl.gz`（`deckanvil-pilot/1`）：`start`（hello 原文和駕駛設定）、每個決策的 `obs`（請求原文）、`memory`（決策前的筆記）、`response`（模型原始回應）。已知牌從 hello 的牌表算得出來，不另存。`decisions.jsonl` 格式不變，用 `id` 對起來。讀取和重組在 `deckanvil.pilot.records`，`tests/test_pilot_records.py` 驗證重組的 prompt 和系統提示逐字相同。格式見 [agent-pilot.md](agent-pilot.md) 10.1 節。
- **為什麼最急**：訓練專案一定會改 prompt 格式。沒有原始請求，現在錄的對局之後就沒辦法用新格式重組訓練輸入。越晚補，浪費掉的對局越多。
- **完成條件**：只用紀錄（不重打），透過 `prompt.py` 重新組出的 prompt，跟 `--keep-prompts` 當時存下的逐字相同。
- **驗收**（2026-12-12）：訓練專案用假的 OpenAI 相容伺服器配真的 Forge，打了 4 局、261 個決策（含 29 次重問）。三份 prompt 逐字相同：伺服器實際收到的、`--keep-prompts` 存的、用 `rebuild_prompt` 重組的。`rebuild_system` 也跟實際送出的系統提示相同。
- **缺口**：重組用的是當下的 `prompt.py`，`prompt.py` 改了以後，舊紀錄就重組不回原文。見 B6。

#### B2 每局都錄完整回放（P0）

- **要做**：A2 的批次指令（以及 CLI 的 `pilot`）一律用錄製器錄 `deckanvil-replay/1` 回放。決策用 `log_index` 對到回放的步驟。
- **現況**（2026-12-12）：完成。
  - CLI 的 `pilot`、A2 的批次指令都走錄製器，跟網頁對打一樣，每局有 `games/game-XXX.json.gz`，決策的 `log_index` 對得到回放的步驟。
  - 訓練專案驗收了 `results/eval-example-base`（20 局、483 個決策）：每局都有回放和訓練檔，`decisions.jsonl` 和訓練檔的 `(id, attempt)` 一一對應，`log_index` 都指得到回放的步驟。
- **完成條件**：批次結果的每一局都有 `games/game-XXX.json.gz`，每個決策的 `log_index` 都指得到回放裡的一步。

#### B3 資訊邊界寫進格式（P0）

- **要做**：決策紀錄裡給策略看的部分放在 `obs`，只有那個座位看得到的東西。全知資訊（雙方手牌、牌庫順序）只在回放或另外的欄位。另外提供 Python 函式 `training_view(run, seat)`，只回傳看得到的資訊。
- **現況**（2026-12-11 完成）：訓練檔的決策行把請求原文放在 `obs`（Java 組盤面時已經過濾隱藏資訊，見 [agent-pilot.md](agent-pilot.md) 第 5 節），全知資訊只在回放。`deckanvil.pilot.records.training_view(run, seat)` 只回傳那個座位看得到的東西；`find_leaks(run)` 拿回放對照每個 `obs`，檢查對手沒公開的手牌。檢查本身有離線測試（`tests/test_pilot_records.py`）；Java 端真的不會漏，靠 `deckanvil forge-check`（和 `tests/test_forge_integration.py`）每次用真的 Forge 打一局、停點全開來驗證。2026-12-11 用真的 Forge 打了 15 局、約 900 個決策（雙方座位都有），沒有洩漏。注意：開局訊息有對手的牌組名稱，會出現在系統提示裡（「牌組名稱：…（內容未知）」）。訓練資料要不要拿掉，由訓練專案決定；評測時要不要給模型看，由 A7 的開關決定。2026-12-12 訓練專案驗收：所有局都跑過 `find_leaks`，包括停點全開的局，沒有洩漏。
- **完成條件**：有測試保證：對手沒公開過的手牌，從來不會出現在任何 `obs` 裡。

#### B4 格式版本與變更紀錄（P0）

- **要做**：決策紀錄、任務檔、策略介面、批次結果摘要都加 `schema` 欄位。格式變更寫在本文件或 `docs/replay-schema.md` 的變更紀錄裡。
- **現況**（2026-12-11）：`results/` 裡的輸出都帶 `schema`：回放、訓練檔、`decisions.jsonl`（每一行）、`run.json`、`summary.json`、`tournament.json`。格式名稱集中在 `src/deckanvil/schemas.py`，版本規則和變更紀錄在 [formats.md](formats.md)，`tests/test_schemas.py` 檢查兩邊對得上。任務檔和策略介面還沒做，做的時候照同樣的方式加。
- **完成條件**：所有輸出的 JSON 都有 `schema`；改格式的提交一定同時改版本號和變更紀錄。

#### B5 決策點存檔（P1）

- **要做**：在每個決策點存一份能還原的 Forge 盤面，包含牌庫順序和所有隱藏資訊，給 C1 分支重跑用。可以考慮 Forge 的 `forge.game.GameState`（謎題的 `[state]` 格式就是它在讀），或模擬 AI 用的 `forge.ai.simulation.GameCopier`。
- **現況**：回放只記牌庫張數，沒有順序，不夠還原。
- **完成條件**：從存檔還原後，再讓雙方 Forge AI 用同一個種子打完，結果跟原局從那一點接著打的一樣。

#### B6 prompt 格式版本（P0，2026-12-12 回饋第 2 項）

- **要做**：
  - 加一個 prompt 格式版本常數（`deckanvil-prompt/1`），寫進訓練檔的 `start`、`run.json` 的 `pilot_config`、`eval.json` 的 `pilot.config`。
  - `rebuild_prompt`、`rebuild_system` 發現紀錄的版本跟現在的 `prompt.py` 不同時，要發出警告。
  - 用測試鎖住 prompt：拿固定的範例開局和請求組出系統提示和 prompt，跟測試裡存的結果比對。改了 prompt 文字卻沒升版本，測試就失敗。做法跟 B4 的 `schema` 一樣，變更紀錄也寫在 [formats.md](formats.md)。
- **選填：存送出的 prompt**（批次版的 `--keep-prompts`）：
  - 駕駛設定可以打開這個選項。打開後，`start` 存系統提示，每個決策行存送出的 prompt。
  - 要用模型當時看到的原文時（DPO、RL），就不必切回舊版本的 DeckAnvil 重組。
- **現況**（2026-12-12）：完成。版本規則和升版步驟見 [formats.md](formats.md) 的「prompt 格式版本」。
  - 版本常數是 `schemas.PROMPT`，記在 `prompt_version` 欄位，`rollout.json` 也有。以前的紀錄沒有這個欄位，等於第 1 版：從開始存訓練檔到加上版本，prompt 沒有改過。
  - 版本不同時，`rebuild_prompt`、`rebuild_system` 發出 `PromptVersionWarning`。訓練程式可以用 `warnings.simplefilter("error", PromptVersionWarning)` 把它變成錯誤。
  - 批次和評測打到一半時 prompt 升了版，會拒絕接著跑，避免一批結果混了兩種 prompt。已經全部打完的不受影響，`eval.json` 記的是當時的版本。
  - 存送出的 prompt：任務檔的 `policies`、評測的駕駛設定檔加 `"keep_prompts": true`，原文存在訓練檔的 `start.system` 和每個決策的 `prompt`，`training_view` 也拿得到。CLI 的 `--keep-prompts` 除了原本的 `decisions.jsonl`，也會寫進訓練檔。
  - 鎖住 prompt 的測試是 `tests/test_prompt_version.py`，每一版的標準輸出在 `tests/golden/`。答案的 JSON schema 也算在裡面，因為它會限制模型的輸出。
- **為什麼排在 A7 前面**：A7 會改 prompt 文字。有了版本號，這次修改和之後的每一次修改才追溯得到。
- **完成條件**：
  - 改了 prompt 文字卻沒升版本，測試失敗。
  - 版本不同時，`rebuild_prompt` 發出警告。
  - 打開「存送出的 prompt」的批次，每個決策存的 prompt 都跟伺服器收到的逐字相同。

### C. 驗證（Forge 當裁判）

#### C1 分支重跑（P1）

- **要做**：從 B5 的存檔點套用一個動作（或一串動作），有兩種跑法：
  - **腳本**：照指定的動作走，回傳每一步的盤面，給呼叫端檢查；
  - **接手打完**：交給雙方 Forge AI 打完 N 次，回傳勝負。每次都重新抽樣看不到的資訊（對手手牌、雙方牌庫順序），不能沿用原局的真實資訊。
- **用途**：驗證教練的修正。確定性的修正（「這回合其實有致命傷害」）用腳本跑；機率性的修正（「先下 A 比較好」）用接手打完比勝率。
- **完成條件**：CLI 和 Python 函式都能用；同一個存檔、動作和種子，結果可以重現。

#### C2 組合技驗證（P1）

- **要做**：輸入起始盤面（`[state]` 格式）、步驟（施放、起動、目標、模式、X 值、觸發排序、可選效果的選擇）、預期結果；輸出通過或失敗、失敗在第幾步和原因、每一步的盤面。需要一個能接管所有選擇的腳本駕駛：步驟沒寫到的選擇就回報「步驟不完整」，不交給 Forge AI 決定。
- **無限迴圈**：把迴圈跑 3 到 5 圈，檢查三件事：
  - 盤面每圈都回到同一個狀態（排除宣告會累積的量）；
  - 累積量每圈都往宣稱的方向變；
  - 沒有資源每圈在減少。

  輸出分成三種：真的無限、可以任意大但要自己選何時停、其實會用光。停不下來的強制迴圈另外標出來。
- **每片都必要**：選用的檢查，依序拿掉每一片再跑一次，每次都應該失敗。
- **完成條件**：用幾個已知的組合技（例如兩片的無限組合技）和幾個已知不成立的組合技當測試，判定都正確。

#### C3 常駐的 Forge 工作池（P2）

- **要做**：開幾個常駐的 Forge 行程，一直接 C1、C2 的任務，每題重設盤面就好，不用每次都重開 JVM（現在每次約 2 秒）。
- **完成條件**：單一工作行程每秒能處理的簡單驗證題，至少是每次重開 JVM 的 10 倍。

### D. 大量自打與資料匯出

#### D1 大量 Forge AI 自打資料（P1）

- **要做**：雙方 Forge AI 大量對打，輸出價值模型用的精簡資料：每個決策點（或每回合開始）的盤面，加上最後誰贏。同時提供全知版本和各座位看得到的版本。全知版本只能在訓練時當評估器用，打牌時用不了。輸出要分片，每片幾千局。
- **現況**：`forge-record` 每局 1–3 秒，已經可以用 `--first`／`--step` 拆給好幾個行程跑。但輸出是給人看的逐步快照，每局 10–30 KB，幾百萬局太大。
- **完成條件**：一個指令就能產生指定局數、指定牌組池的資料。100 萬局的大小在可以接受的範圍（目標 10 GB 以下）。

#### D2 牌組池（P1）

- **要做**：牌組可以加標籤：類型（快攻、中速、控制、組合技）、賽制、是否留給評測（不拿來訓練）。任務檔可以用標籤選牌組。每副牌都要通過 Forge 牌組檢查（Forge 有這張牌、有沒有 AI 不會用的牌）。
- **現況**：所有牌組都在 `decks/`。`forge-sim` 會檢查 Forge 有沒有這張牌，也會列出 AI 不會用的牌，但牌組沒有標籤。
- **完成條件**：任務檔可以寫「所有標了控制、而且不是評測用的牌組」。

#### D3 卡片資料匯出（P1）

- **要做**：匯出卡片語料：Oracle 文字、Forge 卡片腳本、官方繁中卡名與敘述，給訓練專案做卡片理解資料（規則問答、Oracle 文字和腳本的配對）。
- **現況**：資料都有，但分散在不同地方：Scryfall 快取 `data/cache/cards.json`、Forge 的 `cardsfolder.zip`、`printed.py` 的繁中資料。
- **完成條件**：一個指令輸出一份 JSONL，每張牌一行。

### E. 評測

#### E1 固定評測組（P0）

- **要做**：評測組檔案，固定牌組 × 對手 × 種子 × 座位。`deckanvil eval bench.json --pilot <駕駛>` 輸出以下指標：
  - 勝率和 95% 信賴區間
  - 合法率、重問率、退回 Forge AI 的比例
  - 每次決策的秒數、費用

  評測組要分成兩份：一份用訓練過的牌組，一份用從沒拿來訓練的牌組。
- **現況**（2026-12-11）：完成。評測組格式 `deckanvil-bench/1`，`deckanvil eval bench.json --pilot <forge｜profile:<id>｜駕駛設定 JSON 檔>` 透過批次指令（A2）跑，結果在 `results/eval-<評測組>-<駕駛名>/`，指標寫在 `eval.json`（`deckanvil-eval/1`）：勝率和 95% 信賴區間（整體、每組配對、每個座位）、合法率、重問率、退回 Forge AI 的比例（分成重問後還是不合法、模型或連線放棄）、每個決策點的秒數（平均、中位數、P90）、費用和 token、每一局的結果（E2 用來逐局對照）。Forge AI 沒有 LLM 決策，那些欄位是 null，格式不變。訓練過／沒訓練過的兩份評測組由訓練專案照自己的牌組池寫，repo 附一份範例 `benches/example.json`。格式和指標的定義見 [eval.md](eval.md)。
- **驗收**（2026-12-12）：訓練專案自己用 `run.json` 重算兩份 `eval.json`，勝率、各座位勝場、平均回合數都相同。
- **補充（回饋第 4 項，2026-12-12 完成）**：
  - `eval.json` 的 `parallel` 是打這些局時用過的平行數，寫成清單，例如 `[4]`；中途改過就會有好幾個。來源是 `rollout.json` 的 `parallel_used`，不是任務檔的 `parallel`：全部打完後再執行一次只會重算，任務檔的值卻會被那一次的 `-p` 蓋掉。
  - 每個決策的秒數包含在推論伺服器排隊的時間。實測同一個模型，平行 4 局時平均 37.7 秒，單局時是 25 秒。所以平行數不同，秒數就不能直接比。
  - 伺服器同時處理幾個請求，只有 llama-server 讀得到（`server_model.slots`）；vLLM 的 `/v1/models` 沒有這項。
- **完成條件**：同一份評測組，換不同駕駛跑，輸出格式完全一樣，可以直接比較。

#### E2 配對比較（P0）

- **要做**：`deckanvil compare <結果A> <結果B>`，用（配對、座位、種子）把兩次結果的每一局對起來，輸出勝率差和配對檢定。
- **完成條件**：同一個駕駛跑兩次，差異落在信賴區間內；換掉一個明顯比較弱的駕駛，差異看得出來。
- **現況**（2026-12-11）：完成。`deckanvil compare <新的結果> <基準1> [基準2 …] [--json]` 用（受測牌組、對手、座位、局號）配對 E1 的 `eval.json`，輸出兩邊勝率、平均得分差和 95% 信賴區間、只看結果不同的局的二項檢定（McNemar 精確檢定），每組配對和每個座位各一份。「明顯比較弱的駕駛」是新增的 `pass` 駕駛（一律讓過、不攻擊、不阻擋）。見 [eval.md](eval.md)。
- **補充**（配合 A3 和 E1 的補充，2026-12-12 完成）：
  - 兩邊的平行數不同、中途改過、或有一邊沒有記錄時，提示秒數不能直接比。
  - 兩邊都是 LLM 駕駛時，列出設定差在哪裡（`settings_diff`），包括伺服器回報的模型資訊。不限標籤相同時才列：用 `--name` 分開的兩次評測，標籤本來就不一樣。
  - 標籤相同時，另外印出結果的路徑，分得出哪一份是哪一份。

#### E3 基準駕駛（P0）

- **要做**：E1 的評測組可以直接用三種基準跑：Forge AI 駕駛、還沒微調的基底模型（經 A1 的策略介面或 OpenAI 相容後端）、Claude 駕駛。
- **完成條件**：三種基準各跑一次評測組，結果存在固定位置，之後每個新模型都跟它們比。
- **現況**（2026-12-11）：三種基準都能用 E1 直接跑，名字固定為 `forge`、`base`、`claude`，結果在 `results/eval-<評測組>-forge|base|claude/`，跑法寫在 [eval.md](eval.md) 最後一節。範例評測組已經跑了 `forge` 和 `base`（vLLM 的 gemma-4-12b）；`claude` 要花 API 費用，等使用者決定再跑。訓練過／沒訓練過兩份正式評測組由訓練專案寫好之後，三種基準要各跑一次。
- **正式基準什麼時候跑**（2026-12-12）：訓練專案寫好正式評測組後會通知我們。要等 B6、A3 的取樣參數、A7 都做完再跑（三項都已完成，2026-12-12），基準的紀錄才完整，prompt 也已經定版，之後不用重跑。
- **正式基準的進度**（2026-12-13，兩種基準都用 DeckAnvil `4389140`）。**`base` 是 prompt 第 2 版跑的，A5 修好之後要重跑**，由使用者排時間；`forge` 不經過 LLM 駕駛，不用重跑。重跑用新的名字（例如 `--name base-p3`），舊的 `results/eval-*-base` 留著對照；同一個名字會因為 prompt 版本不同而拒絕接著跑。
  - **什麼時候要重跑**：評測第一個微調模型之前。新模型用新格式，又能自己選模式和目標，跟舊的 `base` 比，分不出是微調有效還是格式變好。錄資料、微調不用等它。如果拿舊的 `trained` 對局去訓練，`trained` 要先換種子（見 A5）。
  - **重跑之前的暫時基準**：`compare --without-deck` 排除受影響的兩副（Four-Color Control、Azorius Control (example)），只看另外 5 副。`trained` 的 `base` 65／108、`forge` 62／108（p = 0.72）；`heldout` 59／120、62／120（p = 0.74）。合計都是 124／228。
  - **重跑前先做**：每一副受測牌組先由 LLM 打一局，逐副看退回 Forge AI 的比例，以及模型想打的牌有沒有真的打出來，全部正常再放著跑。這次就是漏了這一步：開跑前 LLM 只開過 example-mono-red，開跑後也只看了前 4 局，都是紅色快攻，碰不到有問題的牌。
  - **可以分段跑**：中途停掉，再執行同樣的指令會接著打，打完的局會保留。也可以先寫一份只有受影響那兩副的評測組（`seed`、`games`、對手不變，`decks` 只留一副），牌局跟完整的一樣，因為每局的牌序只由種子和局號決定。這兩副占這次總時間的 40%。

  評測組在訓練專案的 `D:\code\mtg-llm\benches`，`trained` 162 局（3 副互打）、`heldout` 160 局（4 副互打）。牌表的 sha1 跟訓練專案的 README 核對過，都一致。

  | 基準 | `trained` | `heldout` |
  |---|---|---|
  | `forge` | 完成：162 局，3 分鐘，`results/eval-trained-forge` | 完成：160 局，4 分鐘，`results/eval-heldout-forge` |
  | `base`（gemma-4-12b） | 完成：162 局，15.3 小時，`results/eval-trained-base` | 完成：160 局，15.4 小時，`results/eval-heldout-base` |
  | `claude` | 先不做（使用者 2026-12-12 決定） | 先不做 |

  - 兩份 `forge` 都沒有錯誤或逾時，總勝率剛好 50%（同一組牌互打，本來就會這樣）。Forge AI 開各副牌的勝率：紅先鋒 74.1%、Air Nomad Legacy 40.7%、Four-Color Control 35.2%；Goblins 60.0%、藍黑磨牌 52.5%、Azorius Control (example) 45.0%、green 42.5%。
  - A3「重打不一樣的問題」修正之後，兩份 `forge` 都重跑過，各副牌的勝場跟修正前一樣。
  - **`base` 跟 `forge` 分不出高下**（`deckanvil compare`，逐局配對）：

    | 評測組 | `base` 勝率（95% 信賴區間） | `forge` | 只有 `base` 贏／只有 `forge` 贏 | p |
    |---|---|---|---|---|
    | `trained` | 83／162，51.2%（43.6%～58.8%） | 50.0% | 28／26 局 | 0.89 |
    | `heldout` | 75／160，46.9%（39.3%～54.6%） | 50.0% | 22／27 局 | 0.57 |

  - `base` 開各副牌的勝場（括號是 `forge` 在相同的局）：紅先鋒 35／54（40）、Air Nomad Legacy 30／54（22）、Four-Color Control 18／54（19）；Goblins 21／40（24）、green 20／40（17）、藍黑磨牌 18／40（21）、Azorius Control (example) 16／40（18）。
  - `base` 的決策：`trained` 合法率 87.2%、退回 Forge AI 5.9%；`heldout` 94.5%、1.7%。退回的 362 次裡有 352 次是 A5 寫的擋牌；模型逾時或回答不是 JSON 共 6 次。每個決策平均約 37 秒（平行 4 局）。
  - 花的時間比估計的 20 小時久，合計約 31 小時：控制牌組互打平均一局約 40 分鐘，是其他組的 2～4 倍，而且同一組只能一局接一局打。

#### E4 對手也可以是外部策略（P2，跟著 A1 完成）

- **要做**：任務檔裡雙方都可以是外部策略，而且可以是不同的策略伺服器（例如目前的模型對上舊版本），給自我對打用。
- **現況**（2026-12-12）：完成。bridge 本來就依座位把決策轉給不同的後端，A1 做好後就能用。紀錄的 `model`、`pilot_config` 分得出兩邊是哪個伺服器。
- **完成條件**：任務檔寫兩個不同的 `policy:` 駕駛，能跑完而且紀錄分得清楚。

## 5. 不放進 DeckAnvil 的

- 教練復盤的邏輯和 prompt；
- SFT／DPO 資料格式、資料集管理；
- 價值模型和 LLM 的訓練；
- 推論伺服器和模型服務；
- 要不要換成新版模型的判斷。

`export.py`（給教練看的 Markdown）和 `analyze`（對局統計）留在 DeckAnvil，因為它們是讀對局，不是訓練。

## 6. 里程碑

| 里程碑 | 需求 | 完成後能做什麼 |
|---|---|---|
| M1 | A1、A2、A3、A4、A7、B1、B2、B3、B4、B6、E1、E2、E3 | 訓練專案開始第 1 步：學生對戰、錄資料、復盤、微調、評測 |
| M2 | A5、A6、B5、C1、C2、D1、D2、D3 | 用 Forge 驗證教練的修正和組合技，開始第 2 步的價值模型 |
| M3 | C3、E4 | 第 3 步：大量驗證、自我對打 |

需求的字母（A～E）是領域分類，不是先後；重要程度看每一項的 P0／P1／P2，先後看里程碑。

M1 的開發順序：
- 2026-12-11 跟使用者確認的順序是第 1～7 項，接著是 A1、A4。
- 2026-12-12 收到訓練專案的回饋後，在中間插入第 8～12 項，A1、A4 改成第 13、14 項（同日跟使用者確認；回饋見第 8 節）。

原則：
- 誰要用到誰的結果，被用到的先做；
- 會影響訓練資料能不能重現的先做，越晚做，錄了不能用的對局越多。

| 順序 | 需求 | 狀態 | 為什麼排這裡 |
|---|---|---|---|
| 1 | B1 存原始請求 | 完成，已驗收 | 不依賴其他需求；越晚做，錄了不能用的對局越多 |
| 2 | B2 每局完整回放 | 完成，已驗收 | 使用者一開始就提出的缺口，跟 B1 一起做 |
| 3 | B3 資訊邊界、B4 格式版本 | 完成，已驗收 | 紀錄格式先定下來，後面的批次結果才不用重錄 |
| 4 | A3 執行環境紀錄（剩下的部分） | 完成（`forge-sim` 除外），已驗收；取樣參數見第 9 項 | 工作量小；之後每一批結果都能追溯是哪一版 DeckAnvil、哪一版 Forge 打的 |
| 5 | A2 批次指令 | 完成，已驗收 | E1 的評測組要靠它跑 |
| 6 | E1 評測組 | 完成，已驗收 | E2、E3 都要用到它 |
| 7 | E2 配對比較、E3 基準駕駛 | E2 完成，已驗收；E3 工具完成，正式基準見第 12 項 | 兩項都需要 E1 的結果 |
| 8 | B6 prompt 格式版本 | 完成 | 訓練專案馬上要開始錄資料，之後每次改 prompt 都要追溯得到；A7 會改 prompt，所以 B6 要先做 |
| 9 | A3 待補：取樣參數、思考開關、伺服器的模型資訊；連同 E1 記平行數、E2 標出差異 | 完成 | 開始錄訓練資料之前就要有，不然錄下的資料看不出當時的設定 |
| 10 | A7 對手資訊開關（含修正系統提示寫死的對手身分） | 完成 | 會改 prompt，排在 B6 之後；正式基準要等它 |
| 11 | 小項：A2 的 `games_done`、`pilot --out`、短局改印秒數 | 完成 | 都不影響資料，一次做完 |
| 12 | E3 正式評測組的基準 | `forge` 完成（2026-12-13）；`base` 跑完一次，排除受影響的兩副牌後先當暫時基準，第一個微調模型評測之前要重跑；`claude` 先不做 | prompt 和紀錄都定版之後再跑，基準才不用重跑 |
| 13 | A1 HTTP 策略介面 | 完成 | 第一個微調模型評測之前要完成；在那之前 OpenAI 相容後端已經能接 vLLM |
| 14 | A4 Linux | | 等訓練搬到 Linux 再做 |

「已驗收」是指 2026-12-12 訓練專案驗收通過，見第 8 節。

第 11 項的兩個 `pilot` 小項（2026-12-12 完成）：
- 加 `--out`，指定結果資料夾。資料夾裡已經有東西時拒絕，不然兩次的對局會混在一起；
- 一局不到 1 分鐘時，印秒數，不印「0.0 分鐘」。

## 7. 待決定的事

1. **策略介面用 HTTP，還是讓訓練專案直接連現在的 TCP bridge？** 本文件先用 HTTP：訓練專案不必懂 bridge 協定，也方便放在另一台機器上。代價是每次決策多一次 HTTP 往返，相對 LLM 推論的時間可以忽略。
2. **存檔用什麼格式？** `forge.game.GameState` 的文字格式，還是自己定義？要先確認它能不能完整存下貼附、指示物、衍生物、堆疊上的物件。
3. **分支重跑時，看不到的資訊怎麼抽樣？** 最簡單的是對手手牌和牌庫從「牌表扣掉已知的牌」隨機抽，但這會忽略對手到目前為止的打法透露的資訊。
4. **大量自打資料存成什麼格式？** 分片的 `jsonl.gz` 還是 Parquet？
5. **Docker 映像要不要包 Forge？** Forge 約 290 MB，授權是 GPL-3.0；也可以讓映像啟動時自己執行 `forge-update`。
6. **訓練專案怎麼依賴 DeckAnvil？** 本機路徑（`uv add --editable`），還是鎖定 git tag？鎖 tag 比較能重現，但兩邊同時開發時比較麻煩。
   - **已決定（2026-12-12，訓練專案決定）**：用本機路徑，不用 git tag。訓練專案的 `pyproject.toml` 寫 `deckanvil = { path = "../mtg-test", editable = true }`。
   - **影響**：`D:\code\mtg-test` 工作目錄裡還沒提交的修改，訓練專案也會馬上用到。可重現性靠 A3 的 `environment` 補上：每批結果都記了 commit，也記了有沒有還沒提交的修改。
   - **工作約定**：
     - 改到一半的東西，放在分支或 worktree 上做，master 的工作目錄要隨時能用；
     - 改完就提交，不要把做完的修改留在 master 的工作目錄。
   - 不管哪一種，DeckAnvil 都要能跟 vLLM 裝在同一個環境（RL 在同一個行程裡用 vLLM 生成）。vLLM 0.35.0 鎖 `fastapi>=0.133.0,<0.137.0`，所以 DeckAnvil 的 fastapi 下限放寬到 `>=0.133.0`（2026-12-12，提交 `50d8f77`；原本的 0.166.0 只是 `uv add` 當時的最新版）。訓練專案驗證過：不加任何鎖定，vLLM 0.35.0、訓練套件和 DeckAnvil 在 Python 3.14 上可以一起解析。0.133.0 和 0.136.3 都跑過完整測試。之後不要隨手調高 fastapi、uvicorn 的下限；真的要用新版才有的功能，先跟訓練專案確認 vLLM 的範圍。
   - 只有網頁（`viewer/server.py`、`viewer/tourneyapi.py`）用到 fastapi；`pilot.records`、`rollout`、`evaluate`、`compare`、`viewer.recorder`、`cli` 都不會載入它。之後如果又跟 vLLM 撞版本，再把 fastapi、uvicorn 移到選裝的 `deckanvil[viewer]`。

## 8. 訓練專案的回饋（2026-12-12）

回饋原文在 mtg-llm 的 `docs/deckanvil-feedback-2026-12-12.md`，驗證的是 DeckAnvil master `2436cca`。

**驗收結果**：M1 已經完成的 B1～B4、A2、A3、E1～E3 都照文件運作，沒有找到錯誤，79 個單元測試全部通過。訓練專案可以開始錄訓練資料。驗收方式：
- 離線讀已經錄好的結果；
- 用假的 OpenAI 相容伺服器配真的 Forge 打牌；
- 雙方都用 Forge AI 跑批次。

各項驗收細節寫在第 4 節各需求的「驗收」或「現況」裡。

**問題和建議**：每一項都先對照程式碼驗證，再決定要不要採納。

| # | 回饋 | 驗證 | 決定 | 落在 |
|---|---|---|---|---|
| 1 | 思考開關和取樣參數，紀錄裡看不出來（中） | 屬實：`openai` 後端只送 `reasoning_effort`，沒有其他取樣參數；`/v1/models` 只留模型 id。補充：`compare` 不會把兩邊合併，但兩邊的標籤和設定一模一樣，讀的人分不出來 | 採納 | A3 補充、E2 補充，順序 9 |
| 2 | 訓練檔沒有 prompt 格式版本（中） | 屬實：`rebuild_prompt`、`rebuild_system` 用當下的 `prompt.py`，`start` 沒有版本 | 採納：版本常數，加上鎖住 prompt 的測試；「存送出的 prompt」也做成選填 | 新增 B6，順序 8 |
| 3 | fastapi 版本衝突 | 已提交（`50d8f77`），回饋裡寫的「還沒提交」已經過時 | 已完成 | 第 7 節第 6 項 |
| 4 | `eval.json` 沒記平行數（低） | 屬實：`rollout.json` 的任務裡有 `parallel`，`eval.json` 沒有 | 採納 | E1、E2 補充，順序 9 |
| 5 | 強制結束後 `rollout.json` 的局數不準（低） | 屬實，原因是錄製器和批次指令各自節流寫檔 | 採納：以各組 `run.json` 為準 | A2 補充，順序 11 |
| 6 | 系統提示透露對手資訊（低，待決定） | 屬實。另外發現系統提示寫死「對手由 Forge 內建 AI 操作」，LLM 對 LLM 時自相矛盾 | 採納：加開關，預設照舊；一起修正寫死的那句 | 新增 A7，順序 10 |
| 7 | `pilot` 不能指定輸出資料夾；短局印「0.0 分鐘」（低） | 屬實 | 採納 | 順序 11 |
| — | A1：評測微調模型時需要 A1，或讓 `openai` 後端換掉 `prompt.py` | 同意需要 | 採 A1，不採換掉 `prompt.py`（原則 1）；2026-12-12 已完成 | A1 期限，順序 13 |
| — | D1 `record: summary` 不急 | — | 同意，留在 M2 | D1 |
| — | 依賴方式用本機路徑 | — | 記錄決定，加上工作約定 | 第 7 節第 6 項 |
| — | 正式評測組由訓練專案寫，寫好通知我們跑三種基準 | — | 同意；等 B6、A3 待補、A7 都做完再跑 | E3，順序 12 |
