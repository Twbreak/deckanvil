# 開發

給要改 DeckAnvil 程式的人。只是使用的話看 [README](../README.md)，`tests/`、`tools/`、`docs/` 都不會裝到使用者的電腦。

```bash
git clone https://github.com/Twbreak/deckanvil.git
cd deckanvil
uv sync
uv run deckanvil viewer
```

在專案資料夾裡執行時，牌組、結果和 Forge 都用專案裡的 `decks/`、`results/`、`forge/`，不會用 `~/DeckAnvil`。

## 安裝測試

改了打包、路徑或相依套件，或要發佈新版之前跑。它會做出安裝檔、裝進全新的環境、在空資料夾啟動網頁（要連網下載套件，所以平常的 `uv run pytest` 會跳過）：

```bash
DECKANVIL_INSTALL_TEST=1 uv run pytest tests/test_install.py
```

## 發佈新版

`.github/workflows/release.yml`（做法跟 region-pin 一樣）在推 `v` 開頭的標籤時執行：

1. 掃描相依套件的已知漏洞，有就停止。
2. 在 Windows、macOS、Linux 跑完整測試和安裝測試。
3. 在 Windows 打包 `DeckAnvil.exe`，確認它能啟動，並在主機的桌面上雙擊它（`tests/test_windows_desktop.py`）。
4. 產生 SHA256 和建置來源證明，建立 GitHub Release。

任何一步失敗都不會發佈。步驟：

1. `uv version 新版號` 改版本，提交並推上去。
2. 想先試，在 GitHub 的 Actions 手動執行 Release：只測試和打包，不發佈。打包好的 exe 在那次執行的頁面最下面（Artifacts 的 `DeckAnvil-exe`），留 7 天；照功能清單的 `app.exe.real` 在 Windows 上試一遍。
3. 推標籤，標籤要跟版本一樣（例如版本 `0.2.0`、標籤 `v0.2.0`），不一樣會停止。

在自己的電腦打包（只能打包成目前這種系統的執行檔）：

```bash
uv run pyinstaller --noconfirm --clean DeckAnvil.spec
```

改了網頁 API、匯入、下載、執行外部程式，或發佈前，也要跑資安測試（平常的 `uv run pytest` 已經包含）：`tests/test_security.py`。

## 功能清單與測試

所有使用者看得到的功能都列在 [docs/features.md](features.md)：每一列寫了「怎樣算正常」，以及是自動測試還是手動驗證。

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
  forgeupdate.py  安裝、升級、換回 Forge（forge-update）；精簡安裝略過哪些檔案也在這裡（SLIM_SKIP）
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
  home.py       資料放哪個資料夾（專案資料夾或 ~/DeckAnvil）
  viewer/       視覺化網頁（server.py API、recorder.py 錄製器、textlog.py 文字 log 重建、static/ 前端）
src/deckanvil/java/  執行時才編譯的 Java：forge-events（錄製器）、agent-pilot（LLM 駕駛）、human-play（自己打）、scenario（組合技試打和規則情境測試）
src/deckanvil/examples/  裝好時附的範例牌組（跟 decks/example-* 一樣）
decks/          牌組（自己的和對手的都放這裡）
tests/          uv run pytest（e2e/ 是瀏覽器測試）
docs/features.md  功能清單（每個功能怎樣算正常、怎麼驗證）
tools/human-play/    自己打的實測機器人（stress.py）
tools/vendor_trystero.py  更新瀏覽器直連用的 Trystero（static/vendor/，不要手改）
tools/make_icon.py        改了 static/icon.svg 之後，重新產生 icon.ico（exe 的圖示）
docs/usage.md    使用說明
docs/replay-schema.md  回放 JSON 格式
docs/formats.md  所有輸出檔的格式與版本紀錄
docs/rollout.md  批次指令的任務檔與續跑規則
docs/branch.md   分支重跑的任務檔、結果格式和限制
docs/combo-check.md  組合技試打的任務檔、結果格式和限制
docs/cheatsheet.md   開局前的小抄：流程、結果格式和限制
docs/eval.md     評測和配對比較：評測組格式、受測駕駛、指標和檢定的定義、基準駕駛
docs/policy-server.md  外部策略伺服器（HTTP）的請求和回應格式
examples/       外部策略伺服器的範例
.claude/skills/ Claude Code skill（deck-analysis：寫分析報告）
```
