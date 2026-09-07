# 資金與宏觀監控 Monitor

這個資料夾是可獨立執行的 Monitor 專案，服務資金流、槓桿、Momentum & Leadership、Market Structure 與宏觀流動性頁面。它使用自己的 `src/`、`config/`、`server.py` 與 `viz/`；這些檔案是從 Option 專案在建立時固定的引擎快照，之後可各自演進。Monitor 執行時不會從 Option 資料夾匯入程式、讀取其快取，或透過 symlink 依賴 Option。

## 啟動

在本資料夾執行：

```sh
python3 server.py
```

預設網址是 <http://127.0.0.1:8788/monitor>。macOS 可雙擊 [`啟動資金與宏觀監控.command`](啟動資金與宏觀監控.command)，或從專案外雙擊根目錄的同名相容啟動器。命令列可用 `python3 server.py --port 8788` 覆寫連接埠。

可用標準庫 smoke 驗證這個 checkout 自己啟動子程序、頁面/資產路徑、跨 port 連結、獨立資金流 API 與本地期權 fixture：

```sh
python3 smoke_standalone.py
```

Monitor 的 Option 連結明確指向 <http://127.0.0.1:8787/options>；它需要 Option 專案另外啟動。Monitor 本身仍可在 Option 不存在時啟動與閱讀資金、槓桿和宏觀區塊。

## 資料源與設定

公開資料源由 `src/data_sources/` 的 adapter 各自處理。首次使用不需要 API key；部分資料源會因市場休市、上游限制、網路或授權狀態而顯示 `UNAVAILABLE`、`PARTIAL` 或延遲資料。這些狀態會原樣呈現在頁面，不能解讀為已完成的即時驗證。

需要授權或使用者資料的功能，請透過環境變數或本地檔案設定：

- `MARKET_STRUCTURE_CSV`：長格式 market-structure CSV；預設 `config/market_structure_inputs.json` 關閉。
- `LEVERAGED_ETF_CSV`：使用者或授權的槓桿 ETF CSV。
- FRED、FINRA、CFTC、NY Fed、KimPremium 與公開行情 adapter 依其檔案中的端點與欄位契約取資料。
- Futu OpenD 需本機已登入的 Futu OpenD；它不會初始化交易 context。

「載入 SPX 期權脈絡」是可選操作：按下後才呼叫 Monitor 自己的 `/api/options/intelligence`，把 Cboe/SPX Dealer Gamma、GEX 作為背景接入。資金與宏觀主流程不依賴這個請求；失敗時會保留獨立資料並顯示原因。Gamma/GEX 是 OI 與模型假設推導的條件式結構，不是 Dealer 真實庫存或方向預測。

## 專案邊界

初始專案只包含必要的 Python 引擎、設定、資料源 adapter、Monitor 靜態檔與啟動檔。`runtime/`、`snapshots/`、`calibration/`、虛擬環境、快取、日誌、測試輸出與秘密檔案均由 `.gitignore` 排除；本倉庫不包含 Option 的 `.git`、本機研究快照或使用者報告。
