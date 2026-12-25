# DeckAnvil：MTG 牌組驗證工具

在自己的電腦上驗證 MTG 牌組，用瀏覽器操作：

- **抽牌模擬**：幾秒內模擬幾萬局，看調度率、上地、顏色到位率、法術力曲線和組合技湊齊的機率。
- **對打**：讓開源引擎 [Forge](https://github.com/Card-Forge/forge) 的 AI 用你的牌組自動對打，統計勝率，每一局都能逐步回放。
- **自己打**：在網頁上用你的牌組跟 Forge AI 打一局，或用房間代碼跟另一台電腦上的朋友打。
- **店家賽**：模擬瑞士輪加決賽圈，看名次分布。

都不需要 LLM。想讓 LLM 代打或寫分析報告，可以另外設定。

## 下載

**[⬇ 下載 DeckAnvil.exe（Windows，最新版）](https://github.com/Twbreak/deckanvil/releases/latest/download/DeckAnvil.exe)**

不需要安裝 Python，下載後雙擊就會打開 DeckAnvil 的視窗（用電腦上的 Edge 或 Chrome 顯示）。所有版本見 [Releases](https://github.com/Twbreak/deckanvil/releases)。

- 執行檔沒有數位簽章，Windows SmartScreen 可能會警告：按「其他資訊」→「仍要執行」。想先確認檔案沒有被改過，見下面「確認下載的 exe」。
- 用完按右上角的「結束」。直接關掉視窗也可以，沒有對局在跑的話，過一下會自己結束。
- **要對打的話，另外安裝 [JDK 17 以上](https://adoptium.net/temurin/releases/?version=17)**。只用抽牌模擬可以跳過。

### macOS、Linux，或想用指令安裝

安裝 [uv](https://docs.astral.sh/uv/getting-started/installation/)（不用另外裝 Python）和上面的 JDK，然後在終端機執行：

```bash
uv tool install git+https://github.com/Twbreak/deckanvil
```

```bash
deckanvil viewer
```

想要獨立視窗，改成 `deckanvil viewer --app`。

如果說找不到 `deckanvil`，執行 `uv tool update-shell`，再重新開啟終端機。

### 確認下載的 exe

每個 Release 都附有 `DeckAnvil.exe.sha256`。在 PowerShell 執行下面的指令，結果要跟檔案內容一樣：

```powershell
Get-FileHash .\DeckAnvil.exe -Algorithm SHA256
```

裝有 [GitHub CLI](https://cli.github.com/) 的話，也可以確認 exe 確實是由這個專案的流程打包的：

```powershell
gh attestation verify .\DeckAnvil.exe --repo Twbreak/deckanvil
```

## 開始使用

DeckAnvil 會自動打開（網址是 <http://127.0.0.1:8765/>）。

1. 到「牌組」貼上牌表。已經放了兩副範例牌組可以先試。
2. 點進一副牌，切到「抽牌模擬」就能跑。
3. 第一次打開時會先問要把對打用的 Forge 裝在哪裡（下載約 290 MB，只要一次，裝好後約佔 170 MB）。先略過的話，之後到「對打」也能裝。裝好後在「對打」按「開始對打」。

每個功能的細節和其他指令見[使用說明](docs/usage.md)。文件裡的 `deckanvil …` 指令，用 exe 的人換成 `.\DeckAnvil.exe …`。

## 資料放在哪裡

牌組、對局結果、卡牌快取和 Forge 都在你的使用者資料夾裡的 `DeckAnvil`（`~/DeckAnvil`），不管在哪裡執行都一樣。Forge 可以在安裝時改放別的位置。要備份或換電腦，複製裡面的 `decks/`、`results/` 和 `data/` 就好。

想放別的地方，用 `deckanvil --home 資料夾 viewer`，或設定環境變數 `DECKANVIL_HOME`。

## 更新和移除

- **exe**：到「設定 → 更新」按「檢查更新」，有新版就能直接更新；也可以自己下載新版換掉舊的。移除就刪掉 exe。
- **uv**：`uv tool upgrade deckanvil` 更新，`uv tool uninstall deckanvil` 移除。
- **Forge**：先結束對局，再到「設定 → 更新」更新，或執行 `deckanvil forge-update`。

牌組和結果會留在 `~/DeckAnvil`，不要的話再自己刪掉。

## 遇到問題

- **對打跑不起來**：執行 `deckanvil forge-check`，它會逐項檢查並說明要修什麼，也會寫一份報告，回報問題時請附上。
- **說 Forge 沒有某張牌**：新系列的牌可能還沒做好，見[使用說明](docs/usage.md#新牌還沒有腳本怎麼辦)。
- **勝率跟預期差很多**：Forge AI 不擅長控制和組合技，看兩個版本的相對差距比看絕對勝率可靠，見[怎麼看結果才準](docs/usage.md#怎麼看結果才準)。

## 授權

Copyright (C) 2026 Andrew Lin

DeckAnvil 是自由軟體，以 [GNU GPL 第 3 版](LICENSE)（GPL-3.0-only）授權：可以使用、修改和散布，散布時要附上原始碼並用同樣的授權。程式不提供任何保證。

授權只包含 DeckAnvil 自己的程式碼。卡名、規則敘述和卡圖屬於 Wizards of the Coast 等權利人，Forge 是另外下載的獨立專案。跟朋友打的連線用 [Trystero](https://github.com/dmotz/trystero) 和 [noble-secp256k1](https://github.com/paulmillr/noble-secp256k1)（MIT 授權，授權全文在 `src/deckanvil/viewer/static/vendor/trystero/` 各資料夾的 `LICENSE`）。

## 其他

- 要改程式：[開發](docs/development.md)。**名稱由來**：Anvil 是鐵砧，牌組放在上面讓 Forge（鍛造爐）反覆敲打，找出弱點再修改。
- DeckAnvil 是非官方的粉絲工具，跟 Wizards of the Coast、Scryfall、Forge 都沒有關係。資料來源和規定寫在網頁的「設定 → 聲明」。
