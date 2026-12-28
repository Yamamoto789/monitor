# Macro Monitor ｜ 資金與宏觀監控

**如果 SPX 下跌 2%，哪些資金流可能放大賣壓？** 線上版以實際收盤資料重算市場壓力，並列公開期權指標、期貨持倉和美元流動性。本機版另提供槓桿 ETF、動能與資金流模型。

**[查看市場行情 ↗](https://yamamoto789.github.io/monitor/)**　·　[SPX −2% 情境](https://yamamoto789.github.io/monitor/#stress)　·　[SPX 期權結構](https://yamamoto789.github.io/monitor/#options)　·　[本機啟動](#本機啟動)　·　[模型與維護筆記](MAINTENANCE.md)

## 線上行情怎麼更新

[市場行情](https://yamamoto789.github.io/monitor/#market) 是線上首頁，免登入、免金鑰。頁面開著時每 15 分鐘重新讀取，也可以按「重新整理」。**報價有延遲，各項數據的觀測日請看卡片。** 右上角的 UTC 時間只表示網站何時檢查官方資料。

| 資料 | 更新頻率與讀法 |
|---|---|
| [GammaTape](https://gammatape.com/gex-widget) | 可切換 SPX、SPY、QQQ、NDX。供應商元件盤中約每 15 分鐘更新，休市顯示最近一次資料。0DTE Gamma 和 GEX 是第三方估算，不提供完整逐筆報價鏈。 |
| [S&P 500 經 FRED 提供](https://fred.stlouisfed.org/series/SP500) | S&P Dow Jones Indices LLC 的日收盤資料用於計算公開版壓力分數。只發布模型輸出，保留 126 個觀測日。觀測日可能落後最近收盤。 |
| [美國財政部](https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve) | 每日 2、10、30 年期美債殖利率，保留 126 個觀測日。10 年減 2 年的利差以基點顯示。 |
| 聯準會 H.4.1 | 每週三的總資產 [WALCL](https://fred.stlouisfed.org/series/WALCL) 減財政部帳戶 [WDTGAL](https://fred.stlouisfed.org/series/WDTGAL) 與其他逆回購 [WLRRAOL](https://fred.stlouisfed.org/series/WLRRAOL)，再換算成十億美元。此淨流動性代理值保留 52 週。原始資料來自 Board of Governors of the Federal Reserve System (US)，經 St. Louis Fed 的 FRED 取得。 |
| [CFTC TFF](https://www.cftc.gov/dea/newcot/FinFutWk.txt) | 每週期貨持倉，涵蓋 S&P 500、Nasdaq-100、道瓊及 VIX。淨口數為多頭減空頭。 |

[GitHub Actions](https://github.com/Yamamoto789/monitor/actions/workflows/market-pages.yml) 預定每日 UTC 01:23、12:23、18:23、22:23 檢查五組資料（美債、聯準會、純期貨、期貨與選擇權合併報告、股價壓力模型）。排程可能延遲。檢核失敗時優先沿用該組上次通過驗證的資料並標記，沒有可用值時顯示「—」。全部失敗則保留原站。GammaTape 直接在瀏覽器載入，網站不保存其報價。

## 如何讀五個頁面

線上版沒有預先生成的行情樣本。首頁顯示公開資料，其他頁面以觀測資料計算衍生指標或情境。以下截圖記錄一次實際執行，數值會隨觀測日改變。

### [資金總覽](https://yamamoto789.github.io/monitor/#overview)

公開版的價格壓力分數由四項指標各占 25%。[CTA 模型](src/mechanical/price.py) 採用 21、63、252 日趨勢，其餘三項為單日跌幅、21 日對數報酬的年化波動率，以及距 63 日高點的回撤。三者分別與該日之前 252 個交易日比較，同值取中間排名。[計算程式](src/mechanical/pages_pressure.py) 不將未來資料放入歷史分位。

這套分數與本機七因子模型口徑不同，不能當成真實基金賣出金額或與舊版分數直接銜接。未取得的 ETF 部位、強制平倉和板塊輪動等輸入不補值。

[![價格壓力走勢、CTA 賣壓和三項歷史分位](assets/overview.png)](https://yamamoto789.github.io/monitor/#overview)

### [SPX 情境分析](https://yamamoto789.github.io/monitor/#stress)

0% 對應總覽的同一筆分數。選擇 −2% 時，計算器把觀測日收盤價乘以 0.98，保留過去的收盤序列及排名基準，重算四項指標。這是條件試算，無法預測次日漲跌。

[![七種漲跌情境以相同公式重算價格壓力](assets/stress.png)](https://yamamoto789.github.io/monitor/#stress)

### [SPX 期權結構](https://yamamoto789.github.io/monitor/#options)

- **當日到期**　GammaTape 提供四個標的的延遲行情與 0DTE Gamma 關鍵位。時間以元件顯示為準。
- **每週部位**　同日的 [CFTC 合併報告](https://www.cftc.gov/dea/newcot/FinComWk.txt) 減去[純期貨報告](https://www.cftc.gov/dea/newcot/FinFutWk.txt)，得到標普 500 期貨選擇權的期貨等值差額。這與 SPX 指數期權逐約未平倉量不同。日期不一致時不計算差額。
- **逐履約價**　網站提供 [Cboe 報價鏈入口](https://www.cboe.com/delayed_quotes/spx/quote_table)。有權使用的 Cboe CSV 可以在瀏覽器內按到期日和履約價查詢 Bid、Ask、未平倉量、IV 和 Gamma。檔案不會上傳或自動更新，離開期權頁即清除。網站沒有公開轉載完整報價鏈。

[![CFTC 標普 500 期貨及選擇權每週報告比較](assets/options.png)](https://yamamoto789.github.io/monitor/#options)

### [宏觀流動性](https://yamamoto789.github.io/monitor/#macro)

以聯準會每週三的同日餘額拆解淨流動性，可切換 13、26、52 週。WLRRAOL 是其他逆回購，與每日隔夜逆回購操作口徑不同。

[![聯準會週報與淨流動性拆解](assets/macro.png)](https://yamamoto789.github.io/monitor/#macro)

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
| 資料 | 公開行情、官方週報及模型計算 | 依網路、來源可用性、授權和本機設定而定 |
| 使用方式 | 直接開啟網頁，切換五個資料頁面 | Python 提供 HTTP API 與完整監控介面 |
| 適合用途 | 追蹤公開指標、比較條件情境 | 研究美韓市場、槓桿、動能、資金結構與宏觀指標 |
| 儲存 | 在瀏覽器內切換情境 | 快照和快取留在本機，不隨 Demo 發布 |

Monitor 可獨立運行。頁面中的 Option 連結指向另一個本機服務，預設使用 8787 埠。

### 讀取真實資料前

- 查看每個區塊的來源、觀測日、發布時間與覆蓋率。`PARTIAL` 表示資料不完整，`UNAVAILABLE` 表示無可用結果。缺值不能當作零。
- **免金鑰查看 SPX 系列**　打開本機頁面，展開頂部「SPX 模型估算」，選到期日，再輸入履約價。頁面會定位最接近的履約價。Call／Put 未平倉量由 OCC 提供，IV、Gamma 和 GEX 由模型估算。頁面在前景時每 15 分鐘更新一次。
- **分辨估算與報價**　[FlashAlpha 公開曲面](https://flashalpha.com/docs/lab-api-surface)沒有逐合約 Bid／Ask。超出曲面範圍的估算留空。曲面無法使用時，仍可查詢 OCC 系列。可用「匯入 SPX CSV」分析本機授權快照，或參考[期權報價設定](MAINTENANCE.md#spx-公開資料與授權報價)。
- 執行 `python3 -B scripts/check_market_data.py` 可連線檢查 SPX、SPY 和 VIX 日線是否更新至最近已收盤的交易日。這項檢查不寫入快照。
- [市場結構 CSV](examples/market_structure_inputs_template.csv) 和 [槓桿 ETF CSV](examples/leveraged_etf_inputs_template.csv) 提供匯入格式範例。授權檔與憑證請留在本機。
- 公開資料可能延遲或修訂。CTA 和 ETF 賣壓含模型假設，無法直接觀察機構的實際交易。分數未經完整歷史績效校準。

## 重現線上版與插圖

[資料收集器](scripts/build_market.py) 使用 Python 3.10 以上版本及 curl。它會連網檢查來源，在 docs 產生不納入版本控制的 market.json。線上資料由 [GitHub Actions](.github/workflows/market-pages.yml) 自動產生。直接以 file:// 開啟時會提供正式站連結。

```sh
python3 -B scripts/build_market.py
python3 -B -m unittest discover -s tests
python3 -B smoke_standalone.py
```

瀏覽器測試需要 Node.js、playwright-core 和 Chrome。前兩項以實際取得的快照檢查本機頁面，另可使用 --online 驗收正式站。--capture 會更新上方四張圖片，期權插圖只截取 CFTC 區塊。

```sh
node tests/demo.cjs --capture
node tests/market_pages.cjs
node tests/demo.cjs --online
node tests/market_pages.cjs --online
```

詳見[模型與維護筆記](MAINTENANCE.md)。
