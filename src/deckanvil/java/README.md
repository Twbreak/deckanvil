# 執行時才編譯的 Java 程式

這些原始碼跟著套件一起安裝，第一次用到時才用使用者的 JDK 和 Forge 編譯（`viewer/recorder.py`）：

- `forge-events/`：對局錄製器、分支重跑
- `agent-pilot/`：LLM 駕駛的控制器
- `human-play/`：自己打
- `scenario/`：擺指定的盤面、一題一題問（組合技試打 `deckanvil combo-check`、規則情境測試 `tests/rules`）。另外編譯，改它不會換掉錄製器的版本代號

**改任何一個字（包括註解）都會換掉錄製器的版本代號**，跑到一半的 `deckanvil branch` 會接不上，所以搬家時註解裡的舊路徑 `tools/…` 沒有改。

# forge-events：Forge 對局錄製器

`forge-events/ReplayRecorder.java` 把 Forge 的 desktop jar 放進 classpath，在同一個 JVM 裡跑 AI 對 AI 對局。它對 `GameLog` 掛觀察者，每寫入一筆 log，就拍下整個盤面的快照（雙方各區、堆疊、戰鬥），每局輸出一份 `game-XXX.json.gz`。格式見 [docs/replay-schema.md](../../../docs/replay-schema.md)。

平常不需要直接執行它：`deckanvil forge-record` 和 viewer 的「對打」頁會自動編譯（`javac --release 17`，輸出到 `data/cache/forge-events/<雜湊>/`），再用正確的參數執行。

## 手動執行

工作目錄必須是 Forge 安裝資料夾，這樣才會讀到 `forge.profile.properties`。牌組要先轉成 .dck，可以用 `deckanvil convert`，或直接沿用 forge-sim 寫在 `forge-user/decks/constructed/` 的檔案。

錄製器會用到 LLM 駕駛的類別（`src/deckanvil/java/agent-pilot`），要跟 `ReplayRecorder.java` 一起編譯，只編它一個檔會找不到類別：

```powershell
javac --release 17 -encoding UTF-8 -nowarn -cp forge-gui-desktop-2.0.16-jar-with-dependencies.jar -d build ..\src\deckanvil\java\forge-events\ReplayRecorder.java ..\src\deckanvil\java\forge-events\BranchRunner.java (Get-ChildItem ..\src\deckanvil\java\agent-pilot -Recurse -Filter *.java).FullName
java -Xmx3g --add-opens java.base/java.lang=ALL-UNNAMED (其餘 --add-opens 同 forge.sh) -cp "forge-gui-desktop-2.0.16-jar-with-dependencies.jar;build" ReplayRecorder --out out --games 3 --seed 42 a.dck b.dck
```

每跑完一局，stdout 會印一行 `REPLAY<TAB>局號<TAB>檔名<TAB>勝方 seat 或 -<TAB>回合數<TAB>毫秒<TAB>步數`。

## 可行性實驗紀錄（2026-12-10，Forge 2.0.16）

- Forge 的 sim 模式只是在對局結束後把 `GameLog` 倒著印出來，所以文字 log 的資訊量就是 GameLog，不含手牌和完整區域內容。
- `Game.getGameLog()` 是 `java.util.Observable`，`GameLog.add()` 每寫一筆就 `notifyObservers()` 一次，而且是在遊戲執行緒上同步呼叫，所以觀察者可以安全地讀取盤面。
- 另外也有 `Game.subscribeToEvents()`（Guava EventBus），可以收到 `GameEventCardChangeZone`、`GameEventCardTapped`、`GameEventTurnPhase` 等約 60 種事件。目前的錄製器沒有用到，以後要補沒有 log 的動作（例如抽牌）時可以用。
- 效能：兩副 60 張的構築牌組，每局約 1.5–3 秒，每局 250–700 步，原始 JSON 0.3–1.2 MB，gzip 後 10–26 KB。
- 輸掉的玩家會從 `game.getPlayers()` 移除，所以座位要在開局時固定下來。
