# 資訊安全

DeckAnvil 在自己的電腦上開一個網頁伺服器，會讀別人給的結果 zip、下載並執行 Forge。擋的是這三種情況，每一項都有攻擊測試（`tests/test_security.py`，平常的 `uv run pytest` 就會跑）。

| 情況 | 做法 |
|---|---|
| 使用者同時開著惡意網站，它叫瀏覽器對 `127.0.0.1` 送請求 | 只聽本機；檢查 Host、Origin、Sec-Fetch-Site，不是自己的網頁就拒絕（`viewer/server.py` 的 `own_page_only`），包括「結束」和回報網頁開關；CSP、不准嵌入框架 |
| 別人給的結果 zip 有問題 | 檔名、大小檢查（`viewer/runimport.py`）；裡面寫的路徑只用字串判斷，跑出結果資料夾就不用（`runs.inside`、`forgelog.find_dck`）；牌組代號只收固定格式（`report.valid_slug`）；解壓縮、log 每行長度有上限 |
| Windows 上，別的程式被放在 DeckAnvil.exe 旁邊（例如「下載」資料夾） | 外部程式一律經過 `programs.command`／`programs.which`，換成 PATH 裡的完整路徑；開獨立視窗用的 Edge、Chrome 只看固定的安裝位置（`viewer/appwindow.py`） |
| 跟朋友打時，對方（或猜到代碼的人）送奇怪的東西過來 | 房主的網頁只轉送三種要求，而且只能動座位 1（`static/room.js` 的 `serve`、`PlayAction` 檢查格式）；第一個加入的人佔住房間，之後換人就拒絕；牌組只當成文字解析、有大小上限，不放進 `decks/`；給朋友的畫面在 Java 就濾掉房主的手牌；CSP 只准網頁連固定的幾個中繼站 |

## 寫程式時要注意

- 從網址、匯入的檔案拿到的路徑，**先用字串檢查，再碰檔案系統**。Windows 上對 `\\主機\分享` 做 `exists()`、`resolve()` 就會連過去，可能送出登入用的雜湊。
- 執行外部程式用 `subprocess.run(command([...]))`，找程式用 `programs.which`，不要用 `shutil.which`。
- 一個結果壞掉只能影響它自己，不能讓清單整頁打不開。
- 讀 `.gz` 用 `fileio.read_gzip`（有大小上限）。

## 已知的限制

- 跟朋友打時雙方會知道彼此的 IP 位址；Forge 在房主的電腦上跑，懂技術的房主看得到朋友的手牌和牌庫。只跟認識的人打。
- `--host 0.0.0.0` 開給區域網路時沒有密碼，同一個網路的人都能用，包括刪除結果、用你設定的 LLM（但不能從網頁結束 DeckAnvil）。只在信任的網路用。
- 匯出的結果仍然有 LLM 駕駛的設定：模型、額外指示、伺服器位址（不含金鑰）。
- 「設定 → 更新」只從 `Twbreak/deckanvil` 的 GitHub Releases 下載 DeckAnvil.exe，一定要有 SHA-256 而且核對通過才換；雜湊和檔案都來自 GitHub，所以帳號或 repo 被入侵時擋不住。建置來源證明不會自動核對。
- Forge 從它的 GitHub Releases 下載。GitHub 有提供 SHA-256 就核對，沒有提供時只靠 HTTPS。
- DeckAnvil.exe 沒有程式碼簽章，Windows SmartScreen 會警告。下載後可以照 README 核對。
- Windows 的部分是在 macOS 上模擬測試的，發佈流程會在 Windows 上再跑一次全部測試。
