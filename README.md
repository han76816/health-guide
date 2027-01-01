# 健康中樞

在自己的電腦上整理抽血、健康檢查和 InBody 報告，看懂數值的變化，追蹤後續安排，並準備一頁就診摘要。資料留在本機，Claude 與 Codex 共用同一份操作規則。

> 本工具用來整理自己的健康檢查紀錄，呈現數值、趨勢與提醒。它不是醫療器材，不提供診斷或治療建議，不能取代醫師判斷。身體不適請直接就醫。

**資料流向**：網站與離線網頁不連網。請 AI 助理判讀報告時，圖片會傳給該 AI 服務商處理；不想傳出去的資料不要交給助理判讀。

有兩種用法：

| | 只讀說明 | 在自己電腦跑整套 |
|---|---|---|
| 需要 | 能看圖的 AI Agent | Python 與能執行指令的 AI 助理 |
| 資料保存 | 本專案不保存 | 只存本機 |
| 適合 | 看懂一份報告 | 累積紀錄、看趨勢、追蹤 |
| 從這裡開始 | [guide.md](guide.md) | [先用示範資料看看](#先用示範資料看看) |

> 早期版本：只用虛構資料測過，讀圖可能出錯，請一律對照原始報告。

## 用法一：只讓 AI Agent 幫忙看報告

不用安裝任何程式。

1. 把 [guide.md](guide.md) 傳給能看圖的 AI Agent；能讀網址的 Agent 也可以直接給它這個網址：

   ```text
   https://raw.githubusercontent.com/han76816/health-guide/main/guide.md
   ```
2. 傳報告照片，說「請照附件說明解讀這張報告，不要把內容記下來」。
3. 對照原圖確認它抄的數字，再請它解讀。
4. 要看變化，再傳前一次的報告。

### 使用前要知道

- 照片和文字會傳給該 Agent 的服務商。姓名、身分證字號、病歷號先遮住。
- 是否保存對話、是否用來訓練模型，由服務商的設定決定，請先查看。
- 幫別人看報告前，先取得對方同意。
- 身體急性不適，或報告註明需儘速就醫時，直接就醫。

說明版本與更新日期寫在 [guide.md](guide.md) 開頭。

## 用法二：在自己電腦跑整套

以下各節都屬於這個用法。

## 需要什麼

- Windows（其他作業系統尚未驗證）
- Python 3.11 以上，指令為 `py`
- 選配：Pillow（看圖副本）、pdftoppm（PDF）
- 匯入報告需要 Claude Code、Codex 或相容的助理

## 先用示範資料看看

```powershell
py scripts/demo.py
```

會在 `demo/` 建立一份**虛構**資料和儀表板。用瀏覽器開啟 `demo/output/dashboard.html`。要看網站版：

```powershell
py scripts/webui.py --root demo
```

## 開始用自己的資料

```powershell
py scripts/health.py build
```

建立空白資料表後，雙擊 [開啟健康中樞.pyw](開啟健康中樞.pyw)，或執行 `py scripts/desktop.py`。網站只在這台電腦的 `127.0.0.1:8791` 運作。啟動器在 `%LOCALAPPDATA%\Health-Agent` 存放本次啟動的隨機通行碼，請從捷徑開啟，不要分享啟動網址。右上角電源鍵可停止服務。

只想查閱和列印，可雙擊 [開啟健康儀表板.html](開啟健康儀表板.html)。

## 匯入報告

1. 把報告放進 `inbox/`。一份報告有多張圖就放同一個子資料夾，檔名依頁序 `1.jpg`、`2.jpg`。
2. 在這個資料夾開啟助理，說「**處理新報告**」。
3. 助理讀兩次後給一張核對表。請對照原圖，特別看小數點、`<` 符號、單位和「待確認」項目。
4. 沒問題就說「確認匯入」。原圖會移到 `archive/` 並設為唯讀。
5. 助理接著做完整性檢查（`verify`）、補上對不到的項目名稱，並更新分析報告。

拍照建議：JPG 或 PNG（HEIC 先轉檔）、放平避開反光、拍到日期、單位和參考區間，姓名與身分證字號可先遮住。

## 看結果

- **總覽**：各項最近一次已確認的結果。
- **變化**：和前一次、約一年前、約三年前比較。單位、方法或參考區間不同就不比較。
- **數據**：依項目、身體部位或報告查詢。
- **日常**：居家量測、睡眠、時間軸。
- **追蹤**：待辦、院所提醒與就診摘要。

排序只代表建議先看哪一項，不代表嚴重程度。

## 唯讀查詢檢驗結果

先執行 `py scripts/demo.py` 建立虛構資料，再試下列指令。查詢自己的本機資料時，拿掉 `--root demo`。

```powershell
py scripts/health.py --root demo query 空腹血糖 --limit 1
py scripts/health.py --root demo query FPG --from 2024-01-01 --to 2025-12-31 --json
py scripts/health.py --root demo query --report R20250310-01
py scripts/health.py --root demo query --review unclear
```

- 可用原名或標準名稱的關鍵字、完整代碼或對照表別名。省略項目就查全部項目，預設顯示最新 20 筆已確認結果。`--review unclear` 只列待核對項目，`--review all` 兩者都列。
- 日期範圍含首尾兩天。優先用採檢日，缺少時標明使用報告日，兩者都缺少的資料只在未指定日期範圍時出現。
- `--json` 的 `total` 是符合條件的總筆數，`results` 是套用 `--limit` 後的陣列。`date_kind` 為 `collected`、`report` 或 `unknown`。數值、單位與參考範圍保留原文，不做換算或跨次比較。
- 查無符合資料時回傳空陣列，結束碼 0。缺檔或參數錯誤時訊息寫到標準錯誤，結束碼 2。查詢不會初始化資料表或更新報告。輸出含個人健康資料，請只在本機使用。

## 虛構報告讀圖測試

執行下列指令，建立一份可列印的 12 項虛構報告。每次產生請指定新的資料夾，以免蓋掉已有作答。

```powershell
py scripts/reading_benchmark.py generate output/reading-test
```

1. 開啟 `report.html`。只把截圖或紙本照片交給受測者，將 `answer_key.csv` 留在本機。勿使用真實報告做測試。
2. 把 `template.csv` 另存為 `response.csv`，保留 UTF-8 表頭。每項一列，依序填入項目原名、結果原文、單位、參考範圍。用純文字編輯器填寫，避免試算表把範圍轉成日期或去掉尾端的 0。
3. 用下列指令查看得分與逐欄差異。評分只讀作答和內建答案，不會匯入健康中樞。

```powershell
py scripts/reading_benchmark.py score output/reading-test/response.csv
py scripts/reading_benchmark.py score output/reading-test/response.csv --json
```

依原名配對，順序不限，忽略欄位頭尾空白。四欄原文全部相符才算答對，含大小寫、界限符號與小數位。漏答不給分，重複名稱整組不給分。分母為 12 加上額外作答列數與重複多出的列數。名稱抄錯會同時計為漏答與多答。分數代表這份虛構報告的轉錄正確率。

## 追蹤與個人紀錄

```powershell
py scripts/health.py track "整理看診問題" --basis "自己安排" --due 2027-01-05
```

```powershell
py scripts/health.py complete T0001
```

```powershell
py scripts/health.py event visit "虛構門診" --date 2025-04-03
```

事件類型還有 `medication`、`home`、`life`。

## 個人設定（選配）

建立 `config/local.json`（不會進 Git）：

```json
{
  "habits": {"habit_a": "睡前伸展"},
  "med_keywords": {"血壓與腎功能": ["藥名關鍵字"]},
  "med_reminders": {"藥名關鍵字": "要提醒自己核對的一句話"},
  "sleep_clues": {"血糖": "dinner"},
  "sleeplog": "~/Documents/sleeplog.csv"
}
```

- `habits`：睡眠紀錄可追蹤兩個自訂習慣（`habit_a`、`habit_b`），記錄時加 `--habit-a`。
- `med_keywords`：把用藥紀錄列在對應主題旁，只做時間並列。
- `med_reminders`：用藥紀錄出現關鍵字時，在「可以問的事」列出你寫的那句話。
- `sleep_clues`：在指定主題旁列睡眠線索，`night_waking`（夜醒晚數）或 `dinner`（晚餐紀錄晚數）。
- 舊版睡眠表欄名不同時，用 `py scripts/health.py sleep-rename-columns --map 舊欄名=habit_a` 轉換。
- `sleeplog`：檯燈日誌路徑，每行是「日期時間,關閉檯燈／打開檯燈」。用 `py scripts/health.py sleep-lights` 核對。

提醒門檻可用 `config/alert_rules.json` 調整。想統計「入睡後多久第一次醒」落在某段時間的晚數，加上 `"wake_gap_from"` 與 `"wake_gap_to"`（分鐘），預設不統計。

## 備份與還原

- `py scripts/health.py snapshot` 建立完整備份（未加密）。`--destination "資料夾"` 可指定加密隨身碟，避免放雲端同步資料夾。
- `py scripts/health.py check-backup "備份資料夾"` 驗證；加 `--restore-to "新資料夾"` 還原。
- 健康資料不進 Git，請自己定期備份。
- 不要用 Excel 存檔 `data/` 的 CSV，可能把 `3-5` 變成日期。

## 開發

```powershell
py -m unittest discover -s tests
```

```powershell
py scripts/precheck.py
```

`.gitignore` 是白名單，新檔要放行才會進版本紀錄。

## 授權

- [guide.md](guide.md)：[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，可自由使用、修改與分享，請註明出處「health-guide（han76816）」。詳見 [LICENSE-guide](LICENSE-guide)。
- 程式與其他檔案：[GPL-3.0](LICENSE)（GPL-3.0-only），© 2026 han76816。可自由使用與修改；散布修改版時，須以相同條款一併提供原始碼。不附任何擔保。
