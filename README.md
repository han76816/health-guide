# 健檢數值解讀說明與健康指標

給 AI Agent 讀的公開說明：讓它照固定步驟幫你看懂健檢報告，並用有出處的健康指標回答問題。不用安裝任何程式。

## 給 AI Agent

開始前重新讀取最新版，不要憑記憶：

| 檔案 | 什麼時候讀 | 網址 |
|---|---|---|
| [guide.md](guide.md) | 每次解讀報告前 | https://raw.githubusercontent.com/han76816/health-guide/main/guide.md |
| [indicators.md](indicators.md) | 使用者問一般標準或項目意思時 | https://raw.githubusercontent.com/han76816/health-guide/main/indicators.md |

這裡只有公開的健康知識，沒有任何人的健康資料。健康指標尚未經醫療專業人員審閱。

> 早期版本：只用虛構報告試過，讀圖可能出錯，一律以原始報告為準。這不是醫療器材，不做診斷，也不提供治療或用藥建議。

## 怎麼用

1. 把 [guide.md](guide.md) 傳給能看圖的 AI Agent；能讀網址的 Agent 也可以直接給它這個網址：

   ```text
   https://raw.githubusercontent.com/han76816/health-guide/main/guide.md
   ```
2. 傳報告照片，說「請照附件說明解讀這張報告，不要把內容記下來」。
3. 對照原圖確認它抄的數字，再請它解讀。
4. 要看變化，再傳前一次的報告。

## 使用前要知道

- 照片和文字會傳給該 Agent 的服務商。姓名、身分證字號、病歷號先遮住。
- 是否保存對話、是否用來訓練模型，由服務商的設定決定，請先查看。
- 幫別人看報告前，先取得對方同意。
- 身體急性不適，或報告註明需儘速就醫時，直接就醫。

## 版本

版本與更新日期寫在每份檔案開頭。公開資料不會自動更新；有人查證並修改後，Agent 下次讀取就會拿到新版。

## 授權

[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)：可自由使用、修改與分享，請註明出處「health-guide（han76816）」。詳見 [LICENSE](LICENSE)。
