---
name: mtg-pilot
description: 在 mtgsim 的 Forge 對局裡親自駕駛一方（skill 模式）：用 `mtgsim pilot-wait` 取得每個決策的盤面和合法選項，想好之後用 `mtgsim pilot-answer` 回答，直到對局結束。使用者說「用 mtg-pilot 駕駛」「你來打這局」「skill 模式開始了」、或網頁對打頁有一方選了「Claude Code（skill）」時使用。
---

# 在 Forge 裡駕駛一方

對局由網頁（`mtgsim viewer` 的對打頁，駕駛選「Claude Code（skill）」）或 CLI（`uv run mtgsim pilot <我方> <對手> --pilot skill`）啟動。
啟動之後，每遇到要你決定的時點，對局就會暫停，把題目放進 `data/pilot-queue/`，等你回答。你不需要啟動對局，只要負責答題。

## 迴圈

1. 取題目（會等到有題目才回來，最多 10 分鐘）：

   ```bash
   uv run mtgsim pilot-wait
   ```

   - exit code 0：印出題目。每局第一題會先印「對局說明與你的牌表」，請記住，之後不會再印（要再看一次加 `--full`）。
   - exit code 3：對局結束，印出勝負。跟使用者回報結果後停止。
   - exit code 4：還沒有題目（對局還在啟動，或輪到對手）。直接再執行一次。

2. 想清楚之後回答。答案是一行 JSON，欄位照題目最後一行列出的：

   ```bash
   uv run mtgsim pilot-answer 00012-a1 '{"reason":"對手只剩 3 點，Lightning Strike 打臉直接贏","notes":"對手手上可能有反擊","action":"a1","targets":[["p1"]]}'
   ```

   - JSON 裡有單引號時，改用標準輸入：`echo '<JSON>' | uv run mtgsim pilot-answer 00012-a1 -`（或寫進檔案再 `< file`）。
   - 回答被引擎拒絕時，下一題會是同一個決策（id 結尾變成 `-a2`），題目裡會寫拒絕原因，改正後再答。兩次都不合法就交給 Forge AI。

3. 回到第 1 步，直到 exit code 3。

## 答題原則

- 只能從題目列出的選項裡選；卡牌用方括號裡的數字 id，玩家用 p0／p1。
- 一次只做一個動作。做完如果還有優先權會再問你，想連續打好幾張就一張一張答。
- `pass` 是讓過：堆疊上有東西會讓它結算，堆疊空的就進入下一個步驟。
- 法術力由引擎自動支付，但要自己算打完還剩多少。
- `notes` 是留給自己的筆記，會附在下一題（例如對手秀過的牌、你的計畫）。沒有新東西就沿用。
- 牌的效果照題目給的規則敘述讀，不要憑印象；「當〜進入戰場時」只觸發一次。
- 每題 10 分鐘內要答，逾時這一題就交給 Forge AI。不要在答題之間做別的事。

## 回報

對局結束後，用繁體中文、台灣用語跟使用者說：勝負、回合數、你覺得打得好和打錯的關鍵決策。結果在 `results/` 最新的資料夾，回放可以在網頁的「回放」頁看；要請其他 AI 分析可以用回放頁的「匯出分析檔」，或 `uv run mtgsim export results/<資料夾>`。
