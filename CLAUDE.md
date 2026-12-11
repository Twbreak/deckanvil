# DeckAnvil 開發規則

## 功能不能悄悄消失

`docs/features.md` 是所有使用者看得到的功能的清單，每一列寫了「怎樣算正常」和驗證方式。改版時把舊功能弄丟（例如重做牌組頁時「設為代表牌」被藏起來），就靠這份清單和測試抓出來。

- 動到使用者看得到的功能之前，先讀清單上對應的那幾列。
- 重新設計或改版某一頁時，那一頁清單上的每一列都要還在、行為一樣。要拿掉或改變某個功能，先問使用者；同意後再改清單，並在提交訊息裡寫明。
- 新增功能：清單加一列，加上測試，用 `@feature("代號")` 標上（`from featuremark import feature`）。網頁功能的測試放在 `tests/e2e/test_e2e_<頁面>.py`，用真的瀏覽器操作；命令列的放在 `tests/test_cli.py` 或相關的測試檔。
- 只有需要 Forge、LLM 或特定瀏覽器 API、沒辦法離線自動測的功能，才可以在清單上標「手動」，而且要寫出步驟。改到那一頁時照步驟走一遍，並在回報裡說有沒有走、結果如何。
- 完成前跑 `uv run pytest`。`tests/test_feature_list.py` 會檢查清單和測試對不對得上：標「自動」的代號沒有測試、測試用了清單上沒有的代號，都會失敗。不要為了讓它通過而把「自動」改成「手動」。

## 測試

- Python 一律用 uv：`uv run pytest`、`uv add --dev 套件`，不用 pip 或自己建 venv。
- 瀏覽器測試（`tests/e2e/`）用 Playwright 開電腦上已經裝好的 Edge 或 Chrome（無頭模式），不另外下載瀏覽器。網頁上出現 JS 錯誤或 API 回 4xx／5xx，測試就失敗；故意觸發的錯誤要用 `errors.allow(...)` 排除。
- 測試只用臨時資料夾裡的假專案（`tests/e2e/conftest.py` 的 `build_project`），不碰真正的 `decks/`、`data/`、`results/`、`forge-user/`，也不連網：卡牌資料是假的快取，卡圖用 `fake_card_images` 攔下，LLM 駕駛的模型清單是固定的，刪除不會真的丟進資源回收筒，對打用 `FakeForge` 代替 Forge。
- 網頁畫面先更新、存檔在背景送出的操作（例如分組），檢查檔案時要等到內容符合（`disk_groups_become`），不要馬上讀。
