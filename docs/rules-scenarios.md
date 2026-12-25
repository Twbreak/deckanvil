# 規則情境測試

檢查 DeckAnvil **自己寫的、接在 Forge 上的那一層**有沒有照萬智牌規則走：擺一個指定的盤面，一步一步照劇本做，途中檢查盤面。慢慢累積，**每修一個規則 bug 就加一個情境**。

Forge 是被測的對象之一，不是標準答案。這裡不替 Forge 的每張牌寫測試。

| 檔案 | 內容 |
|---|---|
| `tests/rules/test_*.py` | 情境 |
| `tests/rules/rulestable.py` | 情境用的牌桌：擺盤面、動作、查盤面 |
| `src/deckanvil/java/scenario/ScenarioRunner.java` | Forge 端：擺盤面，把我們的控制器問的每一題轉給情境。組合技試打（[combo-check.md](combo-check.md)）也用它 |

## 怎麼跑

```bash
DECKANVIL_FORGE_DIR="$PWD/forge" uv run pytest tests/rules
```

全部共用一個 Forge 行程，連啟動約 10 秒。沒設定 `DECKANVIL_FORGE_DIR` 就略過。編譯結果、使用者資料、`forge.profile.properties` 都在臨時資料夾，不會寫進 Forge 資料夾、`forge-user/` 或 `data/cache/`。

## 加一個情境

```python
@scenario("CR 702.19b")                                    # 依據，必填
def test_trample_needs_lethal_first(table):
    """一句話寫規則上應該怎樣。"""
    t = table(me={"hand": ["Blaze"], "battlefield": ["Mountain"] * 4},   # 我方第一主階段開始
              opp={"battlefield": ["Grizzly Bears"], "life": 10})
    t.me.play("Blaze", x=3, targets=["opp"])               # 停在自己的下一個優先權，咒語還在堆疊上
    assert t.board.stack == ["Blaze"] and len(t.me.tapped) == 4
    t.resolve()                                            # 大家讓過，結算最上面那個
    assert t.opp.life == 7
```

1. **先查規則，寫好預期結果，再跑。** 不可以拿跑出來的結果回填。
2. 選最普通的牌，讓盤面只剩要測的那件事。
3. 跑過之後，把對應的程式暫時弄壞，確認情境真的會失敗，再還原。過得了的情境不一定測得到東西：召集那個第一版拿掉修正照樣通過，因為 Forge AI 要到第二主階段才會扣下阻擋者。

**盤面**：`life`、`speed`（速度 1～4，Start your engines!）、`battlefield`、`hand`、`graveyard`、`exile`、`library`，沒寫的是空的（牌庫預設 10 張 Plains）。牌名後面可以接 Forge 的標記：`|Tapped`、`|SummonSick`、`|Damage:2`、`|Counters:LOYALTY=3`、`|Id:1` 搭配 `|AttachedTo:1`（其他的看 Forge 原始碼 `GameState.java`）。同名的第二張寫 `牌名#2`。

**座位**：平常兩邊都是駕駛座位（`PlayerControllerAgent`）；`table(..., human=True)` 時我方是網頁「自己打」（`WebGui`）。

| 駕駛座位 | |
|---|---|
| `play(牌名, x=, modes=, targets=, kind=, text=, pay=)` | 打牌或起動異能；`targets` 每組一項，要分配點數時寫 `{"Craw Wurm": 2, "opp": 1}`；有好幾種打法時用 `text` 指定；`pay` 是費用要犧牲或棄掉的牌 |
| `trigger(牌名, modes=, targets=)` | 觸發進堆疊前選模式和目標（`trigger_choices`），寫法跟 `play` 一樣 |
| `accept(True/False)` | 「你可以……」（`trigger`） |
| `choose(牌名, ..., kind=)`、`candidates()` | 從候選選牌：搜尋、棄牌、犧牲、效果選牌、排序（同時進墳墓場的順序也是這題） |
| `arrange(top=, other=)` | 占卜（`other` 放牌庫底）、刺探（`other` 進墳墓場） |
| `options()`、`pick(文字, ...)` | 編號選項和觸發順序；每項寫選項文字的一段 |
| `damage(點數, ...)` | 戰鬥傷害分配，照 `recipients` 的順序 |
| `attack(...)`、`block((阻擋者, 攻擊者), ...)`、`pass_()` | 宣告攻擊、阻擋、讓過 |
| `refuses="原因"` | 這個答案不合規則，應該被退回（同一題只能錯一次，下一次要給對的） |
| `actions(牌名)` | 現在列出來的合法動作 |

| 網頁座位 | |
|---|---|
| `click(牌名, 區域, seat=)`、`click_player()`、`ok(提示)`、`cancel(提示)` | 點牌、點玩家、按按鈕；提示是 Forge 的英文，要對得上才會按 |
| `why(牌名)` | 輪到自己時，這張手牌為什麼不能用（`WhyNot` 的代碼）；`None` 是能用或不知道原因 |
| `refused(牌名, 區域, seat=)` | 選目標時點一張不能選的牌：應該被拒絕、盤面和提示不變，回傳原因 |
| `options(標題)`、`choose(標題, ...)`、`divide(標題, {...}, refuses=)` | 看選項、回答跳出來的問題、分配點數 |

整桌：`t.resolve()`（結算到一半要駕駛選擇時會停下來）、`t.pass_until("attack")`（或 `block`、`input`、`ask`、階段名稱）、`t.board`。

## 嚴格模式

情境沒寫到的事就失敗，不會有人默默代選：

- 輪到別人、問的是別種問題、動作或目標不在清單上、答案被退回、動作沒有真的執行 → 失敗。
- Forge AI 替駕駛座位做了選擇 → 失敗，訊息會寫是哪個方法。跟結論無關的才用 `forge_may=("方法",)` 放行，並註明原因。攔截的清單是從 Forge 的 `PlayerController` 自動產生的，升級後多出來的選擇也會攔。判斷方式是 `PlayerControllerAgent.settled()`：方法結束時駕駛回答過的題數沒有變多，就是退回了 Forge AI。
- 規則上只剩一種做法的（只有一個合法對象、只有一個選項）不問，也不算 Forge AI 代選。同時進墳墓場的順序會問擁有者，情境要用 `choose(..., kind="order")` 回答。
- 已知漏洞：一個選擇裡面又套了另一個由駕駛回答的選擇時，外層退回 Forge AI 不會被抓到。
- **列成動作的法術力異能**（過濾地、Springleaf Drum）不進堆疊，用 `make_mana("Flooded Grove", mana=["Island:U"])` 起動。
- **付費也把關**：法術力怎麼付由駕駛的 `pay` 決定。`play()`、`pick()`、`trigger()` 可以用 `mana=["Forest:G", "pool:B", "life"]` 寫明細（`trigger()` 的 `x` 是付幾次）（牌名會換成未橫置那張的 id，同名的依序用不同張）；沒寫時 `deckanvil.pilot.manapay` 用簡單的貪婪法補上（只會用法術力來源，不會召集）。列動作時的「付不付得起」試算不算選擇。費用裡的其他選擇（例如犧牲哪一隻）Forge AI 不經過控制器，攔不到，這種牌要檢查盤面或避開。

每次問駕駛座位時，還會自動核對 `StateBuilder` 給它看的盤面跟 Forge 的是否一樣、有沒有洩漏對手手牌。

## 標準答案從哪裡查

1. **官方完整規則**：<https://magic.wizards.com/en/rules>（TXT 版好搜尋）。目前的條號都對過 2026-11-06 生效的版本。規則改版時條號可能會移動。
2. **牌面文字和官方裁定**：[Gatherer](https://gatherer.wizards.com/)，依據寫「牌名 裁定 2024-06-07」這樣，附日期。

查不到就在依據寫「查不到」，標成待裁定，不要憑記憶填條號。條號寫不寫會自動檢查，寫得對不對要靠人核對。

找到錯誤時：先留下會失敗的情境。錯在我們的程式就修；錯在 Forge 或規則不清楚，用 `@pytest.mark.xfail(strict=True, reason="已知問題：…")` 或 `"待裁定：…"` 標起來，**不要改預期結果去配合**，也不要改 `forge/`。

## 目前涵蓋

| 主題 | 依據 |
|---|---|
| 沒有踐踏、被擋住：不能分給玩家（`ddea48c`） | 510.1c、509.1h |
| 踐踏：每個阻擋者先致命傷害；可以全留給阻擋者；扣掉已受的傷害、扣掉另一個攻擊者這次分的 | 702.19b |
| 踐踏加死觸：每隻 1 點 | 702.19b、702.2c |
| 踐踏鵬洛客：阻擋者 → 忠誠度 → 玩家；死觸不減少鵬洛客那一份 | 702.19c、702.2c |
| 召集：想留著阻擋的也能橫置（`f63fbce`）；少一隻就不列出來 | 702.51a、601.2h、302.6 |
| 水馭：攻擊前也能橫置生物（`f63fbce`） | 701.67a |
| X 是 0、1、3，付的和造成的一樣；免費施放時 X 是 0 | 107.3a、601.2b、107.3b |
| 模式照駕駛選的；沒有合法目標的模式不能選 | 700.2a、608.2c |
| 唯一的目標不見了：整個不結算；少一個目標：其他照常 | 608.2b |
| 分配傷害：總數要對、每個至少 1（駕駛和網頁） | 601.2d |
| 威懾要兩隻擋；必須攻擊的不能留下 | 702.111b、509.1b、508.1d |
| 網頁說的「為什麼不能用」：法術力差多少、第二張地、時機、沒有目標、被禁止、額外費用 | 601.2h、305.2、305.3、307.1、302.1、601.2c、101.2 |
| 網頁說的「為什麼不能選」：辟邪、帷幕、保護、種類、操控者、區域；收回已經選的不算 | 702.11b、702.18a、702.16b、115.1 |

## 下一批候選

- 同一個模式選兩次、各有各的目標（Mystic Confluence，700.2d）。
- 反擊堆疊上的咒語；目標是堆疊上的異能。
- 分配 +1/+1 指示物，以及 X 決定分配總數的牌。
- 交織、增幅、「額外費用」跟 X 一起出現；降低費用時的 X（107.3b 最後一句）。
- 即興；水馭只能付水馭那一部分的費用（701.67b 的例子就是 Spirit Water Revival）。
- 網頁座位的 X、模式，以及先攻加踐踏（兩次傷害步驟）。
- 阻擋者在宣告阻擋後離場：沒有踐踏的不造成傷害，有踐踏的全部打玩家（510.1c、702.19d）。
- 不可毀滅、防止傷害不影響「致命傷害」的計算（702.19b）。
- 複製咒語時的模式、X 和目標；換區後還用舊資訊的牌。
