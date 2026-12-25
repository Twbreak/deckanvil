"""每一種輸出檔的格式名稱和版本（JSON 裡的 "schema" 欄位）。

改變既有欄位的意義或刪除欄位時，版本號加一，並在 docs/formats.md 的變更紀錄加一列；只新增欄位不必升版，
讀的人要忽略不認得的欄位。tests/test_schemas.py 檢查這裡的每個版本在 docs/formats.md 都有紀錄。
"""

REPLAY = "deckanvil-replay/1"          # games/game-XXX.json.gz（Java 錄製器寫，見 java/forge-events）
PILOT = "deckanvil-pilot/1"            # games/game-XXX.pilot.jsonl.gz：LLM 駕駛的訓練檔
DECISIONS = "deckanvil-decisions/1"    # decisions.jsonl 的每一行
RUN = "deckanvil-run/1"                # run.json：一批回放的設定和每局勝負
SUMMARY = "deckanvil-summary/1"        # summary.json：勝率表
TOURNAMENT = "deckanvil-tournament/1"  # tournament.json：店家賽
ROLLOUT = "deckanvil-rollout/1"        # rollout.json：批次指令的進度和設定
JOB = "deckanvil-job/1"                # 批次指令的任務檔（輸入，不是輸出；一樣有版本）
BENCH = "deckanvil-bench/1"            # 評測組（輸入）：固定的牌組、對手、局數、種子
EVAL = "deckanvil-eval/1"              # eval.json：一個駕駛跑完一份評測組的指標
COMPARE = "deckanvil-compare/1"        # deckanvil compare --json：兩次評測逐局配對比較
BRANCH_JOB = "deckanvil-branch-job/1"  # 分支重跑的任務檔（輸入）：哪些決策、哪些候選打法
BRANCH = "deckanvil-branch/1"          # branch.json：分支重跑的設定、每一題能不能用、進度
PLAYOUT = "deckanvil-playout/1"        # playouts.jsonl 的每一行：一個候選打法、一次發牌，打完誰贏
COMBO_JOB = "deckanvil-combo-job/1"    # 組合技試打的任務檔（輸入）：起始盤面、宣稱的結果、腳本步驟
COMBO = "deckanvil-combo/1"            # combo.json：每個組合技試打通過或失敗、原因、每一步的盤面
CHEATSHEET = "deckanvil-cheatsheet/2"  # cheatsheet.json：駕駛模型開局前自己整理的牌與牌怎麼互相帶動，串聯經過 Forge 驗證
DECIDE = "deckanvil-decide/1"          # 不是檔案：送給外部策略伺服器的 HTTP 請求（pilot/http_policy.py）
PROMPT = "deckanvil-prompt/26"          # 不是檔案：pilot/prompt.py 組出的文字和答案格式，改一個字就要升版

ALL = (REPLAY, PILOT, DECISIONS, RUN, SUMMARY, TOURNAMENT, ROLLOUT, JOB, BENCH, EVAL, COMPARE, BRANCH_JOB, BRANCH,
       PLAYOUT, COMBO_JOB, COMBO, CHEATSHEET, DECIDE, PROMPT)
