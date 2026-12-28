# Macro Monitor ｜ 資金與宏觀監控

**如果 SPX 下跌 2%，哪些資金流可能放大賣壓？** Macro Monitor 把趨勢交易、槓桿 ETF 再平衡、動能輪動和美元流動性放在一起，讓你從總分追到每項假設。

**[查看市場行情 ↗](https://yamamoto789.github.io/monitor/)**　·　[SPX −2% 情境](https://yamamoto789.github.io/monitor/#stress)　·　[SPX 期權結構](https://yamamoto789.github.io/monitor/#options)　·　[本機啟動](#本機啟動)　·　[模型與維護筆記](MAINTENANCE.md)

## 線上行情怎麼更新

[市場行情](https://yamamoto789.github.io/monitor/#market) 是線上首頁，免登入、免金鑰。頁面開著時每 15 分鐘重新讀取，也可以按「重新整理」。**報價有延遲，各項數據的觀測日請看卡片。** 右上角的 UTC 時間只表示網站何時檢查官方資料。

| 資料 | 更新頻率與讀法 |
|---|---|
| [GammaTape](https://gammatape.com/gex-widget) | 可切換 SPX、SPY、QQQ、NDX。供應商元件盤中約每 15 分鐘更新，休市顯示最近一次資料。0DTE Gamma 和 GEX 是第三方估算，不提供完整逐筆報價鏈。 |
| [美國財政部](https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve) | 每日 2、10、30 年期美債殖利率，保留 126 個觀測日。10 年減 2 年的利差以基點顯示。 |
| 聯準會 H.4.1 | 每週三的總資產 [WALCL](https://fred.stlouisfed.org/series/WALCL) 減財政部帳戶 [WDTGAL](https://fred.stlouisfed.org/series/WDTGAL) 與其他逆回購 [WLRRAOL](https://fred.stlouisfed.org/series/WLRRAOL)，再換算成十億美元。此淨流動性代理值保留 52 週。原始資料來自 Board of Governors of the Federal Reserve System (US)，經 St. Louis Fed 的 FRED 取得。 |
| [CFTC TFF](https://www.cftc.gov/dea/newcot/FinFutWk.txt) | 每週期貨持倉，涵蓋 S&P 500、Nasdaq-100、道瓊及 VIX。淨口數為多頭減空頭。 |

[GitHub Actions](https://github.com/Yamamoto789/monitor/actions/workflows/market-pages.yml) 預定每日 UTC 01:23、12:23、18:23、22:23 抓取三組官方資料。排程可能延遲。檢核失敗時優先沿用該組上次通過驗證的資料並標記，沒有可用值時顯示「—」。三組全部失敗則保留原站。GammaTape 直接在瀏覽器載入，網站不保存其報價。

**其餘四頁是可重現的模擬情境。** 以下案例和插圖使用固定合成樣本，並未將當日行情代入壓力評分或期權模型。

[![Macro Monitor 資金總覽，基準壓力為 39.4 分。折線顯示近 63 個觀測日，右側列出七項壓力來源。](assets/overview.png)](https://yamamoto789.github.io/monitor/#overview)

## 跟著一個案例看懂分數

### 1. 比較市場下跌時的壓力

在 [情境分析](https://yamamoto789.github.io/monitor/#stress) 保留「基準」，先選 **0%**，再選 **−2%**。本例的壓力分數從 **39.4** 上升到 **51.6**，跨過 50 分的高壓門檻。比較下表的變化，就能看到這個假設裡 ETF 賣壓分位升得最多。

| 模擬輸入與結果 | SPX 持平 | SPX 下跌 2% |
|---|---:|---:|
| CTA 賣壓 | 21.7 | 29.0 |
| 槓桿 ETF 賣壓分位 | 48.9 | 80.9 |
| 綜合壓力 | 39.4 | 51.6 |

[![SPX 情境分析，從下跌 3% 到上漲 3% 的七種情境，可點選長條或百分比按鈕。](assets/stress.png)](https://yamamoto789.github.io/monitor/#stress)

0% 沿用總覽的七因子分數。其他六列重新計算 CTA，套用各情境的 ETF 賣壓假設，並固定流動性、動能和槓桿存量。兩種評分使用不同權重，分數差也會反映權重變化。**51.6 分不代表有 51.6% 的下跌機率。**

再把右上角的市場情境切到「去槓桿」，觀察同樣的 −2% 衝擊如何改變結果。切換頁籤會保留選定的市場情境。

### 2. 用同一個履約價比較不同到期日的 Gamma

打開 [SPX 期權結構](https://yamamoto789.github.io/monitor/#options)，保留「基準」和「全部」。預設履約價 **9,750** 的明細會並列 7、30、90 天的模擬系列，方便對照隱含波動率（IV）、Gamma 和 Gamma 曝險（GEX）。點選長條、聚焦圖表後按左右鍵，或輸入履約價再按 Enter，都能切換查看的系列。

[![SPX 期權結構示範。左側是 Call 與 Put 未平倉量分布，右側比較履約價 9,750 在三個到期日的 IV、Gamma 和 GEX 估算。](assets/options.png)](https://yamamoto789.github.io/monitor/#options)

基準樣本中，75 個系列有 48 個落在模擬波動率曲面內，涵蓋 **86.2% 的未平倉口數**。這個比例無法衡量已涵蓋多少 Gamma 風險。試著輸入 **9,150**，就能看到曲面外的系列保留口數，估算欄位顯示「—」。選「僅未平倉量」可模擬整個曲面中斷。

GEX 採用做市商多頭 Call、空頭 Put 的情境假設。Demo 無逐合約買賣報價，估算不加入機械壓力分數。連線取得 OCC 與公開 IV 曲面、匯入授權 CSV 等功能只在[本機版](#本機啟動)提供。

### 3. 拆開美元流動性的變化

在 [宏觀流動性](https://yamamoto789.github.io/monitor/#macro) 選擇「資產」「TGA」或「RRP」，再切換 1、3、6 個月的觀察窗。基準案例用下列簡化公式計算，單位為十億美元。

**聯準會總資產 6,730 − 財政部一般帳戶 720 − 隔夜逆回購 100 ＝ 淨流動性代理 5,910**

[![宏觀流動性，左側為六個月模擬走勢，右側拆解聯準會總資產、TGA 與逆回購。](assets/macro.png)](https://yamamoto789.github.io/monitor/#macro)

這個代理指標描述美元資金環境。總覽中的「流動性壓力」則描述交易流動性，兩者衡量的對象不同。

## 本機啟動

使用 Python 3.10 以上版本。基本服務使用 Python 標準庫與瀏覽器原生 JavaScript。已下載專案時，直接在倉庫根目錄執行最後一行。

```sh
git clone https://github.com/Yamamoto789/monitor.git
cd monitor
python3 server.py
```

開啟 [http://127.0.0.1:8788/monitor](http://127.0.0.1:8788/monitor)。macOS 也可雙擊 [啟動資金與宏觀監控.command](啟動資金與宏觀監控.command)。可用 `python3 server.py --port 8790` 更換連接埠，按 Ctrl+C 停止。

| | 線上 Demo | 本機 Monitor |
|---|---|---|
| 資料 | 公開延遲行情與獨立的模擬樣本 | 依網路、來源可用性、授權和本機設定而定 |
| 使用方式 | 直接開啟網頁，切換行情與四個模擬頁面 | Python 提供 HTTP API 與完整監控介面 |
| 適合用途 | 追蹤公開指標、比較模擬情境 | 研究美韓市場、槓桿、動能、資金結構與宏觀指標 |
| 儲存 | 在瀏覽器內切換情境 | 快照和快取留在本機，不隨 Demo 發布 |

Monitor 可獨立運行。頁面中的 Option 連結指向另一個本機服務，預設使用 8787 埠。

### 讀取真實資料前

- 查看每個區塊的來源、觀測日、發布時間與覆蓋率。`PARTIAL` 表示資料不完整，`UNAVAILABLE` 表示無可用結果。缺值不能當作零。
- **免金鑰查看 SPX 系列**　打開本機頁面，展開頂部「SPX 模型估算」，選到期日，再輸入履約價。頁面會定位最接近的履約價。Call／Put 未平倉量由 OCC 提供，IV、Gamma 和 GEX 由模型估算。頁面在前景時每 15 分鐘更新一次。
- **分辨估算與報價**　[FlashAlpha 公開曲面](https://flashalpha.com/docs/lab-api-surface)沒有逐合約 Bid／Ask。超出曲面範圍的估算留空。曲面無法使用時，仍可查詢 OCC 系列。可用「匯入 SPX CSV」分析本機授權快照，或參考[期權報價設定](MAINTENANCE.md#spx-公開資料與授權報價)。
- 執行 `python3 -B scripts/check_market_data.py` 可連線檢查 SPX、SPY 和 VIX 日線是否更新至最近已收盤的交易日。這項檢查不寫入快照。
- [市場結構 CSV](examples/market_structure_inputs_template.csv) 和 [槓桿 ETF CSV](examples/leveraged_etf_inputs_template.csv) 提供匯入格式範例。授權檔與憑證請留在本機。
- 公開資料可能延遲或修訂。CTA 和 ETF 賣壓含模型假設，無法直接觀察機構的實際交易。分數未經完整歷史績效校準。

## 重現 Demo 與插圖

[靜態網站](docs/) 直接開啟 `docs/index.html` 時預設進入離線模擬總覽。[樣本產生器](scripts/build_demo.py) 使用固定亂數種子建立價格序列與因子輸入，再交給專案的 Python 引擎計算 CTA 和壓力分數。期權頁使用合成未平倉量與波動率曲面，透過本機版的 [SPX 估算模型](src/spx_estimate.py) 產生逐履約價結果。產生器不連線，也不匯入本機快照。

```sh
python3 -B scripts/build_demo.py
python3 -B smoke_standalone.py
```

[畫面測試](tests/demo.cjs) 需要 Node.js、可載入的 `playwright-core` 及 Chrome。測試會檢查四種螢幕寬度、三個市場情境、切頁、圖表鍵盤操作及網路請求範圍。

```sh
node tests/demo.cjs
node tests/demo.cjs --capture
node tests/demo.cjs --online

# 行情測試會連線。先在本機產生不納入 Git 的 docs/market.json
python3 -B scripts/build_market.py
node tests/market_pages.cjs
node tests/market_pages.cjs --online
```

`--capture` 會更新本文件的四張 PNG 插圖。`--online` 會檢查已發布的 GitHub Pages 版本。更多關於模型權重、資料來源限制、重構經過與驗證範圍，請參閱[維護筆記](MAINTENANCE.md)。
