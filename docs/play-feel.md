# 自己打：每個動作怎麼呈現

牌桌（`static/play.js`）的手感規則和研究筆記。改動作、秒數或版面前先看這份；試玩後覺得不對就改這份的數字，再改程式。

## 要解決的事

第一版規則都能打，但每次盤面一變就整個換掉：牌從哪裡來、誰打了誰，要看 log 才知道。
目標是**不看 log 也能回答四個問題**：

1. 對手剛剛做了什麼？
2. 那個咒語或攻擊是衝著誰來的？
3. 誰被誰擋住，哪幾隻會打到臉？
4. 我的生命或生物為什麼變了？

## 別人怎麼做

| 遊戲 | 做法 | 我們拿來用 |
|---|---|---|
| 爐石 | 對手瞄準時畫面上出現一支大箭頭；攻擊是生物**飛過去撞**、畫面震動；大生物落地比較重（[2013 年玩家的介面評論](https://inanage.com/2013/08/29/hearthstones-ui/)） | 目標箭頭、攻擊衝撞、力道跟著傷害大小 |
| 爐石 | 介面設計的目標是每個動作都像真的在移動卡牌，每次點擊都有回饋（[介面設計案例整理](https://www.gamedeveloper.com/audio/6-examples-of-ui-design-that-every-game-developer-should-study)） | 牌不憑空出現或消失，一定從某個地方移到某個地方 |
| 符文大地 | 牌平常在自己的備戰區，攻擊時才排到中間的戰場，防守方把阻擋者排到對面（[牌桌說明](https://www.invenglobal.com/articles/10266/the-legends-of-runeterra-board-explained)） | 戰鬥時把攻擊者拉到中間，一隻一路，阻擋者站在對面 |
| MTGA | 堆疊放在畫面右邊，可以回應的時候一直留著，滑鼠移上去看目標；最上面的大按鈕等於空白鍵（[對局介面說明](https://mtgazone.com/playing-a-match/)、[快捷鍵說明](https://mtgazone.com/arena-hot-keys-and-interface-guide-simplify-your-game-with-these-easy-tricks/)） | 右側的大張堆疊、空白鍵等於主要按鈕；目標**直接畫線**，不用移滑鼠 |
| MTGA | 首席設計師 Chris Clay：特效[做完該做的事就退場](https://www.pcgamesn.com/magic-the-gathering-arena/mtg-arena-snappiness-flow)；預設略過多數優先權，[只在該停的例外停](https://magic.wizards.com/en/news/mtg-arena/announcements-october-27-2025)；戰役牌擺哪一側，[以戰鬥的感受優先](https://magic.wizards.com/en/news/mtg-arena/we-put-battles-on-mtg-arena-what-was-that-like) | 停頓只留給要讀的東西；位置先服務「誰打誰」 |
| MTGA 的缺點 | 同一份說明提到堆疊會蓋住鵬洛客、小圖示和光暈容易漏看；玩家抱怨[沒人要回應，堆疊還是結算得很慢](https://steamcommunity.com/app/2141910/discussions/0/673976005041413233/)、[長串觸發一個一個演](https://steamcommunity.com/app/2141910/discussions/0/4330852522340207396/) | 要選目標時堆疊自動縮小；一樣的觸發疊起來、重複的快快帶過 |
| 爐石 | 資深特效師：特效首先要傳達資訊；磁力機制試玩後[拿掉箭頭和零碎火花，改成一道光束](https://playhearthstone.com/en-us/blog/22552047) | 關係用一條大而連續的線，不用一堆小記號 |
| Marvel Snap | Ben Brode：動畫要[非常快，因為會一直重複](https://gamesbeat.com/ben-brode-bets-super-speed-will-make-marvel-snap-stand-out/) | 越常見的動作越短、越輕 |
| 爐石、符文大地 | 玩家長年抱怨動畫太慢，等它播完才能動 | 可以跳過、可以調速度、自己的動作不用等 |

沒查到的：MTGA 沒有公開任何動作的秒數，抽牌、結算、死亡、換回合的畫面細節也沒有可靠來源；堆疊和快捷鍵的內容來自玩家說明。Slay the Spire、Balatro、Gwent、寶可夢、Magic Online 沒讀到可引用的開發者說法。下面的秒數是我們自己訂的起點，要靠試玩調。

## 理論依據

實驗材料是圖表、點雲或動作遊戲，**套到牌桌上都是推論**。

| 發現 | 我們怎麼用 |
|---|---|
| 連續移動比瞬間切換容易追蹤；簡單分段有幫助，分太細反而變差（[Heer & Robertson 2007](https://vis.berkeley.edu/papers/animated_transitions/2007-AnimatedTransitions-InfoVis.pdf)） | 牌換區一定看得到路線，一個動作最多兩三段 |
| 慢起慢停最容易追蹤（[Dragicevic 等 2011](https://cs.au.dk/~elm/pdf/timedistort.pdf)，1 秒的移動） | 對手的牌慢起慢停；自己的牌一按就動（快起慢停） |
| 一般介面建議 [100–500 毫秒](https://nngroup.com/articles/animation-duration)，追蹤研究引用的參考值是 500–1000 | 自己的 260，對手的 450，取中間 |
| 同時出現的小干擾就算沒蓋住變化，也會讓人漏看（[O'Regan 等 1999](https://cim.mcgill.ca/~clark/vmrl/web-content/papers/jjclark_nature_398_1999.html)） | 重要的變化獨佔一拍，不在別處閃光 |
| 東西越快、越擠，能同時追蹤的越少（[Alvarez & Franconeri 2007](https://visualcognition.psych.northwestern.edu/publications/AlvarezTracking2007.pdf)，只讀到摘要） | 戰鬥一路一路打 |
| 同時移動的東西錯開起跑沒幫助，甚至有害（[Chevalier 等 2014](https://visualcognition.psych.northwestern.edu/publications/ChevalierDragicevicFranconeri2014.pdf)，只讀到摘要） | 規則上同時死的一起離場，不做波浪 |
| 碰撞後延遲約 67 毫秒，「是它造成的」就明顯變弱（[White 2025](https://orca.cardiff.ac.uk/id/eprint/178603/1/white-2025-michotte-s-research-on-perceptual-impressions-of-causality-a-registered-replication-study.pdf)） | 數字、晃動、扣血在碰到的那一刻開始 |
| 回饋跟著結果走有加分，單純放大反而扣分（[Kao 等 2024](https://spiral.imperial.ac.uk/entities/publication/253c32f5-d124-4a23-88b5-9aaaf114608d)） | 力道跟著傷害走 |

## 規則

1. **牌只會移動，不會換掉。** 手牌 → 堆疊 → 戰場 → 墳墓場，每一段都看得到路線。
2. **一次只講一件事。** 盤面變化照順序排隊播，播完才輪到玩家動作。
3. **對手的動作慢一點、停久一點，自己的動作立刻反應。** 自己剛做的事自己知道，只要移動；對手的咒語要留時間讀。這一局第一次看到、又沒問你要不要回應的咒語，停到你按「繼續」。
4. **用線回答「衝著誰」。** 咒語和目標、沒被擋住的攻擊者和玩家之間都畫線。一個關係一支連續的箭：往上拱，尾巴細而淡、靠近目標變粗，停在目標邊上，目標也亮框。牌到位後線從來源長到目標（220 毫秒），之後重畫不再長。選目標時也是同一種箭，碰到能選的就吸上去。
5. **力道看結果。** 傷害越大撞得越重、數字越大；不加跟結果無關的特效。
6. **同時的一起，重複的快過。** 一起死的牌一起離場；一樣的觸發疊成 ×N，這回合演過的同一種觸發不再停下來讀。
7. **永遠可以跳過。** 播放中點牌桌或按空白鍵就跳到最後；速度可以選標準、快、關。系統設定「減少動態效果」時不移動，只保留停頓和標示。

## 每個動作（標準速度，毫秒）

「移動／共停」：牌移動多久，以及從開始移動到播下一件事總共多久。秒數寫在 `playfx.js` 開頭和 `play.js` 的 `holdFor`。

| 動作 | 畫面 | 自己 | 對手（移動／共停） |
|---|---|---|---|
| 抽牌 | 從牌庫那一側滑進手牌 | 260 | 牌背加一張 |
| 使用地、東西進戰場 | 手牌飛到戰場；有同名的就飛進那一疊 | 260，不等 | 450／700 |
| 施放、觸發 | 牌飛到右側堆疊、變大張顯示內文，畫線指向目標 | 260，不等 | 450／1350；沒看過的咒語停到按「繼續」 |
| 這回合演過的同一種觸發 | 一樣的疊成 ×N | 260，不等 | 260／300 |
| 結算 | 從堆疊飛到戰場或墳墓場 | 260，不等 | 450／550；後面還有一樣的 260／150 |
| 宣告攻擊 | 攻擊者往中間站成一路一路，畫線指向玩家，頭像旁顯示預計傷害 | 260 | 450／900 |
| 宣告阻擋 | 阻擋者站到攻擊者對面，線消失、中間出現交戰記號 | 260 | 450／900 |
| 戰鬥傷害 | 一路一路出手：後退 → 衝撞 → 彈回，撞到的瞬間跳傷害數字、對方晃動 | 每路 420 | 同左 |
| 生命變化 | 頭像閃紅（或綠）、跳出增減數字 | 不等 | 不等 |
| 死亡、放逐、回手 | 縮小飛向墳墓場、放逐或手牌；同時死的一起走 | 320／350 | 320／350 |
| 換回合 | 中間橫幅「你的回合」「對手的回合」 | 停 650 | 停 450 |

## 每一輪

- **第一輪**：播放佇列、移動、堆疊大張、目標線、戰鬥分路和衝撞、大頭像、跳過和速度。
- **第二輪**：照上面的研究調整。對手的動作放慢、沒看過的咒語等你看完、一樣的觸發疊起來並加速、一起死的一起離場、飛進同名那一疊的牌也看得到。
- **第三輪**：目標線從細線加虛線改成一支連續的箭（上面第 4 條）；堆疊不再蓋住中間那一條字。
- **之後的候選**，試玩後再排：拖曳出牌和拖曳攻擊、付費時預覽會橫置哪些地、手牌扇形和停留放大、對手思考的提示、音效、對手的牌動之前先亮一下、撞擊的短暫定格（只停參與的兩張）。
