# Macro Monitor 維護筆記

[返回專案首頁](README.md) · [操作線上 Demo](https://yamamoto789.github.io/monitor/)

> **版本範圍**　這份文件記錄從 `e020901` 開始的重構、資料源修復與本機驗證結果。完整監控服務、[收集工具](scripts/)與[回歸測試](tests/)隨原始碼提供。線上五頁使用公開資料和模型輸出，公開版七因子代理、四因子價格模型與本機完整模型分開計算，本機快照與授權報價不隨倉庫分發。

這個資料夾是可獨立執行的 Monitor 專案，服務資金流、槓桿、Momentum & Leadership、Market Structure 與宏觀流動性頁面。本機服務與模型位於 `rust/`，監控台與公開站的 TypeScript 原始碼分別位於 `dashboard/` 和 `web/`。設定和執行資料由 Monitor 自行管理。

<a id="freeze"></a>

## v1.0 候選版維護範圍

自 2026-12-29 起凍結功能。修復時保留原指標口徑、正式七因子權重、資料時點與缺值處理。模型或資料口徑若有必要更正，需記錄生效版本、受影響樣本與回歸測試，保留舊的事前預測。新增功能或調整正式模型須另行決定。

[本機排程](README.md#research-agent)和公開建置分離。LaunchAgent 的識別碼為 `io.github.Yamamoto789.monitor.research`，安裝位置在使用者的 `~/Library/LaunchAgents/`。背景工作讀取安裝時複製到 Application Support 的程式與設定，避免要求桌面存取權。修改收集程式、Node 路徑或專案設定後重新執行 install。手動停用不刪除資料。排查時先看 `--status`、`research-status.json`，無法啟動再看 `~/Library/Logs/io.github.Yamamoto789.monitor.research.log`。執行完即退出屬正常行為。核對最近一次退出碼及 `checked` 是否持續更新。

驗收要涵蓋正常交易日、假日、提前收盤、夏令時間、重複觸發、上游失敗、低磁碟空間、重裝保留資料與 SQLite 重播。應定期核對 `config/market_holidays.json` 的年份覆蓋。資料庫及外部報價不得加入 Git 或 Pages 發布目錄。

### v1.0.0-rc.3 維護驗收

- 研究收集器在每日擴充模型執行時檢查發行商有沒有新資料。盤前若交易時段已指向下一場，前一場已收盤的日線仍可使用。近 90 天缺少報酬或流動性的發行商觀測可補同日已收盤行情，按實際取得時間追加修訂。歷史查詢只看當時可見的內容。保留原評分權重和 20 個合格觀測日的分位門檻。
- 重新建立收集環境時需保留發行商觀測與所有修訂，僅靠過去的分數無法恢復持倉。檢查每日結果中的 `rebalance_sessions` 和 `rebalance_available`。缺少分位時檢查同日報酬、流動性與資料時效，避免把空值當作零賣壓。
- 重播舊 `dxfeed-demo` 的 `forward-v2` 摘要時，若原始紀錄尚無同步狀態欄位，只移除重算結果新增的 `synchronized=false`。其餘欄位、原始封存和新版同步判定保持不變。此版本不要求授權即時行情。
- 發布前執行 `npm run verify`、`npm run lint:rust`、`npm run build:native` 和 `npm run test:server`。跨日測試涵蓋新環境恢復、盤前日線、收盤後補值及 19／20 日的分位邊界。長期觀察另記實際缺口、失敗重試及到期樣本，不用模擬日數代替實際日數。

## Rust 與 TypeScript 建置

[建置與驗證指南](NATIVE.md)列出原生服務、收集器、分析 CLI 和套件需求。公開站五頁共用的七個腳本來自 [web/](web/)，本機監控台、SPX 試算頁及 OCC 擴充套件來自 [dashboard/](dashboard/)。既有發布排程只讀取產物，修改 TypeScript 後一併更新編譯產物。

公開站建置時，Rust 只將同一紐約日期抓取的 OCC 清單中經 C1 核對的系列和履約價寫入選用的 `series.json` 欄位 `occ`。不寫入 OI、報價或原始報表。OCC 須包含兩種根代碼、每個履約價的買賣權、至少 30 組系列，且必須是 C1 的真子集。另設 90% 規模下限，防止明顯截斷的報表。瀏覽器排除已結算合約後再次核對。兩條路徑都要求各自範圍內 100% 的合約通過檢查。OCC 抓取日期不代表 OI 結算日期。

[報價 Worker](web/pricing.ts) 每個執行緒只載入一次同源的 `pricing.wasm`。若下載超時、介面不符或計算失敗，會從失敗批次改用 [TypeScript](web/greeks.ts)。無 Worker、匯入檔案、Node 回放及本機試算使用 TypeScript 編譯的 JavaScript。

[Rust 批次定價](rust/pricing/README.md) 的 `price_batch_v2` 每次處理同到期組別最多 1,024 個履約價，合計最多 2,048 份買賣權。使用 34 次二分法求 IV，計算 Gamma 與七個未帶方向的情境曝險。TypeScript 負責結算、時效、報價品質、遠期推算、正負號、彙總及評分。新增公式時須同步更新備援。

### 建置與核對

```sh
npm ci --ignore-scripts
npm run build
npm run build:native
npm run verify
npm run lint:rust
npm run test:server
```

另可執行 `npm run test:parity`，使用 `tests/reference/` 中按原目錄保存的 Python 參考實作核對數值。日常建置、服務及收集使用 Rust、Node.js 26 與 TypeScript。

只改公開站可用 `npm run build:web`，只改監控台可用 `npm run build:dashboard`。只執行既有產物的 Node 測試可用 `npm test`。正式授權行情另行驗收。

有 Chrome 和 `playwright-core` 時，可用 `node tests/direct.cjs` 核對實際啟用 Rust，另加 `--fallback` 可測無 Worker 的環境。已有本機 `docs/market.json` 時，用 `node tests/demo.cjs` 及 `node tests/market_pages.cjs --offline` 檢查頁面。後者只核對第三方元件網址和切換行為。

## 為什麼需要重構

原候選版由 Python 提供 HTTP API 與金融模型，瀏覽器用原生 JavaScript、HTML 和 CSS 顯示結果，歷史資料保存在本機檔案。最初從 Option 拆出時，部分期權邏輯、資料取得、評分和畫面更新交織在一起。新增功能時若只在其中一條路徑修補，同一份資料就可能產生互相矛盾的結果。

在基準版本 `e020901`，`server.py` 有 1,340 行，同時管理路由、來源選擇、快取與快照。`viz/shared_dashboard.js` 的 1,313 行裡，有 81 行各自超過 1,000 個字元。畫面、公式和事件處理寫在同一行，修改一個欄位也很難從差異中看出哪些行為受到影響。維護時應優先拆開這些職責，讓每個分數有一個明確的計算位置。

下表記錄 2026-12-28 在基準版本 `e020901` 重現的問題。數字來自隔離測例，不能當成市場觀測。後續變更應保留這些回歸案例。

| 問題 | 原版可觀察到的後果 | 修復與重構的驗收條件 |
|---|---|---|
| 前後端各自計算機械風險 | 相同輸入在兩頁得到 49.1 和 51.8，跨過 50 分的風險門檻 | 兩頁共用後端分數，任何載入順序下都顯示相同狀態 |
| 資料取得與畫面耦合 | 首頁等待整批期權鏈，切換槓桿範圍會清空動能表格 | 各區獨立更新，期權按需取得，重繪保留動能 |
| 共用快取鎖涵蓋網路操作 | 一個慢來源可拖住其他 API，背景更新失敗仍顯示舊快照為新鮮 | 同一份工作只執行一次，舊資料明示時效與錯誤 |
| 來源、覆蓋率及有效性各自判斷 | 本地 CSV 被標成發行商即時資料，缺失或過期資料仍能影響警報 | 保留實際來源，缺值不當成中性，過期資料不進當前評分 |
| 日曆與歷史資料分散 | CFTC 新制觀測日引發 HTTP 400，H.8 可能提前七天進入回測，修訂污染過去數值 | 依發布時間、交易日及當時已知版本查詢，單一來源失敗不拖累其他來源 |
| 槓桿 ETF 多條計算路徑 | 短歷史淨贖回引發 HTTP 502，當日再平衡的 20% 權重缺少分位輸入 | 共用觀測歷史，樣本不足時保留金額並揭露分位缺失 |
| 市場結構混用指標 | ETF 資產規模旁的歷史排名取自跌幅情境賣壓，匯入 CSV 也會漏掉發布時間 | AUM 與再平衡壓力各自排名，依發布時刻篩選資料，樣本不可比時停用變化值 |
| 排程重疊與快照寫入 | 兩個程序可能同時抓取同一標的，中途寫入失敗可能留下不完整檔案 | 同標的互斥，成功後才替換檔案，失敗可重試 |
| 缺少自動回歸驗證 | 服務能啟動，錯誤的分數和資料標籤仍可通過 smoke | 分開測試 API、計算、日期邊界、失敗降級和前端互動 |

**使用限制**　目前的歷史驗證只涵蓋部分元件。CTA、流動性與 Dealer Gamma 都含有模型假設。請先檢查來源、觀測日、發布日、缺失項及覆蓋率，勿將綜合分數視為已校準的交易訊號。

### 現在如何維護

下表列出目前執行的原始碼，以及修改時需保留的資料契約。[原始碼與執行入口](NATIVE.md)

| 要修改的行為 | 程式入口 | 應保留的行為 |
|---|---|---|
| HTTP 與路由 | [伺服器](rust/monitor/src/main.rs)、[處理函式](rust/monitor/src/api.rs)、[路由與資源目錄](rust/monitor/src/catalog.rs) | 伺服器只處理 HTTP、靜態檔及輸入檢查。新增前端資源時一併核對靜態資源目錄 |
| 當前評分與情境 | [快照組裝](rust/models/src/snapshot.rs)、[評分](rust/models/src/scoring.rs)、[權重](config/mechanical_flow_params.json) | 兩頁和 0% 當日列都讀 `current_mechanical_state.score`。其他跌幅或漲幅讀各自的 `conditional_pre_dealer_risk`。Gamma 和 GEX 另列，載入期權不會改寫機械分數 |
| 歷史計算 | [日線](rust/models/src/bars.rs)、[動能](rust/models/src/rotation.rs)、[歷史驗證](rust/models/src/backtest.rs) | 同一交易日的價格和流動性序列可重用。SPX 與 SPY 交易日不同時重新對齊，當日缺成交量不沿用前一日分數 |
| 槓桿 ETF | [資料集與報告](rust/leverage/src/report.rs)、[歷史與修訂](rust/leverage/src/history.rs) | 歷史查詢只用當時可見的觀測與修訂。申贖和每日槓桿再平衡各自計算 |
| 市場結構 | [市場結構](rust/structure/src/)、[公開來源](rust/sources/src/)、[CSV](rust/structure/src/configured.rs) | 各渠道保留來源、日期、單位與限制。避免重複計入合計與明細，成分改變時不直接推論資金流 |
| 畫面與請求 | [啟動](dashboard/viz/app_boot.ts)、[載入控制器](dashboard/viz/monitor_controller.ts)、[監控台](dashboard/viz/) | 各來源獨立更新，同時完成的回應合併重繪。「載入動能期權」才啟動整批期權請求 |

### 資料可用性與限制

- **評分**　缺值會移除對應權重，其他有效權重按比例換算。若某個跌幅缺少 ETF 分位，該列保留缺值，不套用其他跌幅的分位。每日價格過期時停用當前與情境總分。
- **公開日線**　[價格來源](rust/collector/src/daily.rs) 統一輸出 DailyBar（`rust/models/src/bars.rs`），只保留已完成的交易日。SPX 與 VIX 優先讀取 FRED。若缺少最近收盤或請求失敗，再查 Yahoo 的 `^GSPC` 或 `^VIX`，選用最新的一整段序列，避免拼接不同來源。快照的 `daily_price_sources` 記錄實際來源。
- **分位與方向**　共用分位計算（`rust/models/src/stats.rs`） 排除無效樣本，再檢查最少觀測數，同值各計半權。機械資金流的 CTA 賣壓分數隨趨勢訊號上升而下降。市場結構頁顯示趨勢訊號本身的分位，原始賣壓分位另存於 `derived_metrics.sell_pressure_percentile_ratio`。兩者以 0 到 1 表示，加總為 1。
- **市場結構**　ETF 的資產規模分位只比較 AUM。舊快照缺少這個欄位時顯示缺值。標的下跌 1% 的再平衡壓力分位單獨保留在 `derived_metrics.minus_1pct_rebalance_pressure_percentile`。資產規模變化還受價格影響，不能直接解讀成申贖。
- **服務與失敗處理**　快取（`rust/monitor/src/cache.rs`） 限制保留筆數，同一資料的並行請求只抓取一次。模型更新失敗時，上次成功的快照（`rust/collector/src/mechanical.rs`） 標示日期與原因，並停用當前總分、情境表和跨策略警報。若本次計算成功但寫檔失敗，保留本次分數並附儲存警告。宏觀資料取得（`rust/macro/src/providers.rs`） 與 [評分](rust/macro/src/composite.rs) 分開，部分 FRED 序列失敗時可單獨沿用先前資料並標記時效。
- **宏觀資料**　有效覆蓋率低於 [設定值](config/macro_liquidity_params.json) 50% 時，頁面保留可用元件並隱藏總分。這是保守的顯示門檻，尚未經實盤校準。信心度採覆蓋率、時效和來源品質的乘積。五個交易日變化需要該日期的真實快照。資料不足時不拿最近五筆代替。準備金變化的 API 單位為十億美元。
- **日期與版本**　[CFTC 新制](https://www.cftc.gov/PressRoom/PressReleases/9336-26) 從 2026-12-14 起適用，週一與週三觀測通常於週三與週五美東時間 15:30 發布。[例外日](config/cftc_release_calendar.json) 需跟隨[官方日程](https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm?page=1)維護。五年視窗按日期計算。H.8 週三數字通常到次週五才發布，可對照 [Fed 歷史發布表](https://www.federalreserve.gov/releases/h8/20240614/)。匯率依 [H.10](https://www.federalreserve.gov/releases/h10/) 的次週發布規則處理。例外日仍需維護，FRED 最新修訂資料無法還原所有歷史版本。
- **槓桿 ETF**　[共用資料集](rust/leverage/src/lib.rs) 依查詢截止時間挑選當時可見的修訂，歷史查詢不抓取今日行情。總曝險與資本存量分開排名。當日再平衡至少需要 20 個有報酬與流動性資料的觀測日才提供分位，買入與持平不增加賣壓。五日流量與歷史五日合計比較。若兩次份額觀測之間漏了交易日，估算差額列為 `gap_flow_usd`，不算作單日申贖。

### 已驗證範圍與剩餘問題

原版回歸紀錄如下。模型測試（`tests/reference/tests/test_mechanical.py`） 比對標準差、歷史視窗、缺失交易日及各情境分數。API 測試（`tests/reference/tests/test_monitor_api.py`） 涵蓋市場分組、快取共用與儲存失敗。前端測試（`tests/monitor_ui.js`） 以兩種順序回傳機械與宏觀資料，檢查兩頁對同一個 51.8 分測例顯示相同交叉狀態，並驗證加入 Gamma 不會改寫情境分數。

- 排程測試（`tests/reference/tests/test_scheduler.py`） 用模擬報價及暫存目錄執行 30 天、每小時一次的 720 次檢查，得到 30 份快照。另驗證重疊執行、無效設定、寫入失敗與重試。正式環境尚未連續運行 30 天。
- 瀏覽器測試（`tests/monitor_layout.cjs`） 使用獨立的無頭 Chrome，攔截網路請求並回傳合成資料。在 390 與 1440 像素寬度、繁中與英文下，檢查美股、韓股及宏觀頁面、橫向溢出和手機目錄鍵盤操作。
- 2026-12-28 以公開日線實測，SPX、SPY、VIX 均取得截至 2026-12-24 的日線。SPX 與 VIX 使用 Yahoo 備援。只用 SPX 推估 CTA 趨勢、以 SPY 推估流動性，取得 481 筆可評估樣本。只有後續滿 20 個交易日的分數才納入統計。這項檢查無法驗證正式授權行情、逐日的期權鏈、動能成分或槓桿 ETF 完整快照。各分組結果只供描述，未驗證策略績效。
- 整合測試（`tests/reference/tests/test_integration.py`） 離線跑完四份內建期權範例，檢查風險分類與 JSON 數值，並驗證 SPX 事件不會出現在其他標的。範例只用來驗證程式行為。
- 歷史版本測試（`tests/reference/tests/test_archive.py`） 使用暫存資料檢查提早收盤、跨時區發布、並行寫入、修訂還原、來源中斷和缺少交易日。
- 資料源測試（`tests/reference/tests/test_public_sources.py`） 檢查 OCC 報表、標的與日期、授權報價、快取、半導體股票池及 FINRA 可見時間。2026-12-28 本機實測取得 OCC 兩份報表與 2026-12-24 的機械快照。大盤組納入 25/25 檔，半導體組納入 19/20 檔，QRVO 缺少足夠日線。驗證庫狀態為 `PARTIAL`，沒有完整 SPX 報價鏈。這些本機觀測不隨 Git 分發。
- Yahoo 使用 `BRK-B`、`BRK-A`，程式內維持 `BRK.B`、`BRK.A`。動能成分必須涵蓋 SPY 最近 254 個觀測日，缺少日期時會列出被排除的標的。市場廣度另用最近 50 個觀測日對齊。這些股票池以現有研究名單計算，無法重建歷史指數成分。
- FINRA 月報缺少精確發布時間時，歷史估計為月末後 30 天的美東日終。若程式更早讀到已結束月份的官方工作簿，會以此次實際取得的時間作為可見上限，標示 `OBSERVED_AT_FETCH`，不推定更早的發布時間。

### 候選版後的維護驗收

- 本機輪動引擎的 `as_of` 會先截斷價格歷史，再以實際基準觀測日篩選名單。起日 `effective_date` 包含當天，迄日 `end_date` 不含當天。板塊按基準、半導體按股票代碼各自取當時最新有效版本。名單未生效時回傳 `NO_EFFECTIVE_SAMPLE`。板塊另列 `members_observed`、`members_expected` 與 `breadth_scope`，沒有可觀測成分時廣度為空。只修正新計算的時點選擇，沒有改寫歷史紀錄。
- `tests/monitor_ui.js` 模擬前景恢復、同時切頁和更新失敗。ETF 資料檢查間隔為 5 分鐘，韓國資料為 10 分鐘，機械資金流、部位、美國結構及宏觀為 30 分鐘，美國槓桿序列為 60 分鐘。失敗後 30 秒起可重試。這些是切頁或恢復前景時的檢查期限，來源本身依各自發布時間更新。
- `tests/monitor_layout.cjs` 驗證第 13 項的搜尋與定位、重複和隱藏項排除、鍵盤選取與重繪焦點、公式及市場基準，另以 390px 寬度放大動能區至 200%。

#### 全鏈效能測試

執行 `node tests/chain_performance.cjs`，需本機 Chrome 和 `playwright-core`。測試只在回環介面提供 30 個到期系列、30,000 份合成合約，來源事件固定落後 900 秒。對照組在主執行緒經 JSON、Blob 和文字轉換，另兩組以同一個 Worker 分別測試 WASM 回應 404 時的 TypeScript 備援及 Rust 定價。測試確認載入的引擎，逐輪核對整鏈、IV、Gamma、GEX 及情境結果的摘要雜湊。

批次定價版本在本機 Chrome 的一輪合成對照中，桌面首輪、只更新報價、重抓 OI 的定價耗時，TypeScript Worker 分別為 102、105、103 毫秒，Rust Worker 為 96、71、71 毫秒。手機模擬分別為 68、63、57 和 60、79、80 毫秒。桌面三輪較快，手機模擬後兩輪較慢。結果只適用於本次測例，無法推論實盤延遲。

**以下為原候選版的歷史紀錄**，舊、新指當時主執行緒和 JavaScript Worker 的比較。

2026-12-30 單次測量如下。時間單位為毫秒，總時間含本機網路與執行緒間傳遞，止於取得結果。解析欄只計全鏈轉換，舊流程另含 Blob 往返。互動欄從送出點擊到確認按鈕事件執行，列出該輪最大值。手機模擬採 390px 視窗及 Chrome 主執行緒四倍 CPU 節流，背景執行緒未必受相同比例限制。

| 環境 | 階段 | 資料請求 | HTTP 回應位元組 | 新版解析 | 新版定價 | 總時間 舊 → 新 | 最慢點擊 舊 → 新 |
|---|---|---:|---:|---:|---:|---:|---:|
| 桌面 | 首輪 | 10 | 501,532 | 42 | 63 | 229 → 222 | 95 → 52 |
| 桌面 | 只更新報價 | 10 | 302,610 | 39 | 55 | 170 → 183 | 95 → 26 |
| 桌面 | 重抓 OI | 10 | 501,532 | 52 | 63 | 190 → 212 | 87 → 33 |
| 手機模擬 | 首輪 | 10 | 501,532 | 42 | 64 | 724 → 287 | 402 → 84 |
| 手機模擬 | 只更新報價 | 10 | 302,610 | 42 | 55 | 649 → 244 | 373 → 68 |
| 手機模擬 | 重抓 OI | 10 | 501,532 | 53 | 65 | 755 → 275 | 467 → 68 |

固定樣本的預算為 10 個資料請求，最多 8 批期權，暖啟動不重取 OI。合約與可定價數均須達 30,000，互動延遲以 100 毫秒為觀察目標。流量計入回環 HTTP 回應標頭及 gzip 內容，不含請求、靜態檔、TLS 或選定履約價串流。合成報價容易壓縮，無法推算真實電信流量。新版在桌面兩輪總時間稍長，改善集中在操作回應。相同頻率的單輪報價量未縮小，慢速連線預設將每小時排定檢查從 120 輪降至 12 輪。

## 啟動

在根目錄完成上方建置後，執行 `npm start`。預設網址為 [本機 Monitor](http://127.0.0.1:8788/monitor)。可用 `npm start -- --port 8790` 更換連接埠，macOS 亦可使用[啟動器](啟動資金與宏觀監控.command)。

### 本機驗證

`npm run verify` 檢查建置產物並執行 Rust、TypeScript／Node 測試。`npm run test:server` 使用已建置的 release 服務與暫存資料檢查 HTTP 路徑。需檢查瀏覽器版面時，以本機 Chrome 與 `playwright-core` 執行 `node tests/monitor_layout.cjs`。

以下第一行指定本文件使用的原生工具目錄。行情時效檢查會連線到公開來源，回報 SPX、SPY 和 VIX 日線的觀測日。

```sh
bin=rust/monitor/target/release
"$bin/macro-monitor" check-market
```

Monitor 的 Option 連結明確指向 <http://127.0.0.1:8787/options>；它需要 Option 專案另外啟動。Monitor 本身仍可在 Option 不存在時啟動與閱讀資金、槓桿和宏觀區塊。

## 資料源與設定

公開資料源由各領域的 Rust adapter 處理。首次使用不需要 API key；部分資料源會因市場休市、上游限制、網路或授權狀態而顯示 `UNAVAILABLE`、`PARTIAL` 或延遲資料。這些狀態會原樣呈現在頁面，不能解讀為已完成的即時驗證。

需要授權或使用者資料的功能，請透過環境變數或本地檔案設定：

- `MARKET_STRUCTURE_CSV` 指向[長格式 CSV](examples/market_structure_inputs_template.csv)，預設在 [設定檔](config/market_structure_inputs.json) 關閉。必填欄位為 `market,channel_id,metric,as_of,value`。可加 `published_at`，建議使用含時區的 ISO 8601 時間。只有日期時按 UTC 當日結束處理。未填時僅依觀測日 `as_of` 篩選，無法排除延遲發布造成的前視偏誤。
- `LEVERAGED_ETF_CSV`：使用者或授權的槓桿 ETF CSV。
- FRED、FINRA、CFTC、NY Fed、KimPremium 與公開行情 adapter 依其檔案中的端點與欄位契約取資料。
- Futu 行情使用已登入的 OpenD 與系統 `openssl`。IBKR 行情透過本機 IB_BAO，ThetaData 成交與報價配對透過 Theta Terminal v3。三者均需對應行情權限。

### SPX 公開資料與授權報價

線上版的 [SPX 讀取器](docs/options.js) 支援 48 MiB 以內的 Cboe 配對 CSV（含 EDT 或 EST 匯出時間）與 JSON（timestamp、data.symbol 為 SPX 或 _SPX、data.options 含 option、bid、ask，選填 open_interest、iv、gamma）。JSON 的 IV 使用小數。沒有時區的 JSON 時間按 UTC 處理。時間戳必須隨新快照遞增。報價檔追蹤僅限使用者選定檔案，不要求目錄權限。

[同步指令](rust/collector/src/main.rs) 、[dxFeed 測試轉換器](rust/collector/src/quotes.rs) 和 [ThetaData 轉換器](rust/collector/src/theta.rs) 支援四種本機資料。指令與安裝見 [README](README.md#spx-sync)。本機檔案只寫入 Git 忽略的 `runtime/spx/`，不會進入模型快取。網頁的公開自動來源會拒絕這四種本機檔案格式。請依[供應商授權](https://www.thetadata.net/terms-and-conditions)使用，個人資料不公開轉發。

- `dxfeed-demo` 依 OCC 明列的 Call／Put 轉換代碼，以 [REST POST](https://demo.dxfeed.com/webservice/rest/help) 分批請求 Quote。每批最多 4,000 份，依序傳送，每批只補查一次未回應的代碼，符合正常 SPX 規模下的 [REST 請求限制](https://kb.dxfeed.com/en/market-data-api/data-access-solutions/rest.html)。分別保留兩側時間戳，時間單位為 Unix 毫秒。未收到價格或有效時間時該側留空，買價高於賣價時兩側都留空。報價來自各合約最近一筆事件，不能視為同一時刻的盤口。
- [本機測試頁](viz/spx_test.html) 使用同源且限回環位址的 POST，快取 14 分鐘，前景每 15 分鐘更新。供應商將其定位為[延遲測試服務](https://kb.dxfeed.com/en/getting-started.html)，不得把本機服務代理到公開站或用於正式行情分發。報價只參與瀏覽器內的獨立七因子試算，不改寫正式分數或回測資料。命令列 `dx-demo` 允許輸出明列缺漏的測試檔，`--verify` 和本機頁則要求 OCC 每份合約均有有效時間與 0 ≤ Bid ≤ Ask 且 Ask > 0。
- `occ-series` 只取 OCC 明列的 Call／Put 與未平倉量，排除截至最近已收盤交易日到期的系列。顯示的是擷取時間，報表未提供 OI 結算日。
- `theta-eod` 根據美東 17:15 產生日報、再延遲一天的保守時限選交易日。顯示報告時間。各筆價格為日報的最後 NBBO，並非同一秒觀測。交易日判斷使用專案假日日曆。
- `theta-snapshot` 限美東當日，拒絕混入前幾天的報價。摘要顯示最新一筆，各合約另列 UTC 時間。兩側沒有可用報價時留空，零買價保留但不計入有效雙向數量。這兩種檔案不會以模型或不同日期的 OI 補值。
- 兩種 ThetaData 報價同步都要求兩個系列各有有效的 Call 與 Put。重複合約、錯誤系列、跨日、時間倒退或嚴格比對不符時不替換前檔。嚴格比對使用供應商獨立的 quote 清單，並非 OCC 掛牌清單。兩次請求期間清單也可能變動，失敗時等下一輪再查。

[部署設定](scripts/configure_chain.cts) 只允許不含憑證及查詢字串的公開 HTTPS .csv 或 .json URL，加入網站安全政策的連線名單。資料直接由訪客瀏覽器讀取。禁止將本機授權檔、需付費的個人報價或私人連結當作公開來源。[Cboe](https://www.cboe.com/data/quotes/spx/options) 禁止自動擷取報價表，[Market Data](https://www.marketdata.app/docs/account/data-policies/data-redistribution/) 的個人方案也不允許公開轉發。


<a id="spx-greeks"></a>

#### 個人連線測試和授權來源

[合約索引建置器](rust/monitor/src/pages/series.rs)下載 [Cboe C1 All Series 參照檔](https://cdn.cboe.com/resources/release_notes/2024/Cboe-Updates-Options-Symbol-Reference-and-Equities-Symbols-Traded-File-URLs.pdf)，按 Last-Modified 的紐約日期標示版本。檢查 SPX 與 SPXW、到期日、重複與缺邊後，將兩側共同的千分之一點整數履約價寫入 Pages 的 series.json。下載或驗證失敗時沿用上次部署的索引，保留原日期。超過六個日曆日則停用該索引，其他面板仍可用。

[瀏覽器連線](docs/delayed.js)在期權頁自動啟動。排除已結算系列後直接向 dxFeed 測試端點查詢 Quote 和 Summary.openInterest。每批最多 4,000 個合約代碼，同時最多三批。前景預設每 30 秒重讀索引與買賣價，省流量模式或瀏覽器回報慢速連線（slow-2g、2g、3g）時為五分鐘。OI 在目前連線內沿用至多 15 分鐘，目錄日期、合約集合或紐約日改變時重新查詢。缺漏或無效資料補查一次，仍缺少時保留上一輪，目錄日期或最新報價時間倒退也不替換。手動 OCC 檔與擴充功能模式使用 OCC 的 OI，只查 Quote。切換資料源或離頁時取消。原始 OI 與報價不會隨 Pages 發布。使用 `node tests/direct.cjs` 離線測試計時與失敗路徑，`node tests/personal.cjs --direct --online` 驗證無擴充功能的正式站。

[單一履約價串流](docs/focus.js)透過 EventSource 直接向 dxFeed 示範服務訂閱兩份 Quote。限制每分鐘啟動八次，隱藏、切頁或清除時關閉，錯誤時 30 秒後重連。不接收倒退時間，時間戳取各合約較舊一側。串流和全鏈分開，兩者的行情都有來源延遲。`node tests/personal.cjs --direct --online --follow` 會等待下一輪真實報價，適合在活躍交易時段驗收。

若已有明確公開再分發權，可設定 `SPX_PUBLIC_FEED_URL`。依合約及服務限制設定 `SPX_PUBLIC_FEED_SECONDS`（整數 5 至 900，預設 900），只影響該外部來源。一般 CSV／JSON 沿用展示模式。若需完整試算，JSON 的 `source` 須為 `licensed-spx-v1`，`timestamp` 是全鏈最新一側 UTC ISO 時間，`data.symbol` 為 SPX，`data.options` 含兩個根代碼的逐約記錄。每筆包括 OCC 格式的 `option`、`open_interest`、`bid`、`ask`、Unix 毫秒的 `bid_time` 和 `ask_time`。另附 `coverage`，其 `requested`、`received`、`priced` 必須等於唯一合約數，`valid` 等於正買價的有效雙向筆數。來源需自行驗證清單，格式標記無法證明授權或全市場覆蓋。公開更新通道拒收個人 dxFeed 測試檔。

授權鏈可另附同一來源的 `indices`。依 [dxFeed REST](https://kb.dxfeed.com/en/market-data-api/data-access-solutions/rest.html) 結構，`indices.Trade` 和 `indices.Summary` 均以 `SPX`、`VIX` 為鍵。兩者都需 `eventSymbol` 與 `dayId`，Trade 另需 `price`、`time`（Unix 毫秒），Summary 另需 `prevDayId`、`prevDayClosePrice`。交易日編號為交易日日期與 1970-01-01 相隔的日數。缺任何一項、交易日不符或時間逾限時不做盤中合併。要持續提供 60 秒內的快照，需依授權調整來源與公開端兩邊的更新週期並預留傳輸時間，公開端預設 900 秒不適用。

[個人取價器](rust/collector/src/licensed.rs)僅連接供應商指定的 `*.dxfeed.com` 正式主機，固定使用 HTTPS POST 到 `/webservice/rest/events.json`，以 [Bearer 標頭](https://kb.dxfeed.com/en/data-services/real-time-and-delayed-services/token-based-authorization/establishing-connection.html)驗證，不接受重新導向。需要對應 REST 服務、SPX／SPXW 逐約即時買賣價和兩項指數的權限。盤中每輪重新取得所有報價及兩項指數，OCC 清單與 OI 最多沿用 15 分鐘。所有合約必須有買賣價，且兩個根代碼各自至少有一份 Call 和一份 Put 的正買價與賣價均在最近 60 秒內。只保存通過驗證的欄位。失敗時不切換為測試行情。此取價器與 GitHub 歷史收集分開，個人授權不代表可以轉發給訪客。

授權模式加上 `--verify` 時，另用 Node.js 執行與瀏覽器相同的定價器，以內建 4.5% 折現代理檢查報價可用性。定價後重算 SPX、VIX、全鏈和四組可定價買賣權的事件年齡，須仍在 60 秒內。可定價 OI 至少要占 50%。任一項失敗都不覆寫已驗證檔案。追蹤授權檔案時，讀取失敗會立即撤下評分，檔案停止更新則由最早到期的必要事件撤分。正式取價與公開轉發權限仍待外部驗證。

#### 自動連線測試

[選用擴充功能](extension/occ)由 `scripts/configure_chain.cts` 僅打包 manifest、bridge 和 worker 到 Pages。解壓安裝方式見 [README](README.md#occ-auto)。內容指令碼只匹配正式站的 /monitor/，只在前景期權頁接收固定事件。服務工作者固定請求 OCC 的 SPX Series Search，不加入 Cookie、金鑰或使用者自訂 URL。可在獨立的 Playwright Chromium 以 `node tests/personal.cjs --extension --online` 進行實際訪客連線測試。

#### 歷史校準及限制

[權重檢驗](rust/models/src/study.rs)由前一日七項因子預測未來五個交易日的年化波動。每一批訓練截至測試起點前一日，剔除尚未完整結算的標籤。把因子與目標除以 100 並在訓練段內去均值，最小化均方誤差加 0.02 倍權重與原權重的平方距離。投影限制權重非負、總和為一。留出期內不重新估計。每次重建仍可能因上游歷史修訂而改變，屬回顧性檢驗。

相關性差值採配對的 20 日連續區塊重抽 500 次，期間樣本不足 100 時不報區間。此區間未校正多次檢定，亦不含重新估計參數的不確定性。近 126 日的公開走勢維持原始權重。SQLite 的 forecast 紀錄保存執行當下的初版和修訂，事前檢驗只使用最初版本，相同起算日僅留一筆。

[Gamma 檢驗](rust/models/src/gamma.rs)分開自算雙邊占比、匯入雙邊占比和外部淨額反向分位。分數變動為 0.025 乘上新訊號與原第七因子的差，源自第七因子權重 10% 與新增成分 25%。比較只使用相同日期、區間已走完的配對。外部淨值 CSV 的收盤與本機重疊日相差超過 0.1% 時拒收。外部資料無法證明當時的發布時點，僅作歷史研究。

#### 研究資料與重現

SQLite 的 observations 表按 series、observed 和 id 記錄版本，archived 為寫入時間。seven 記錄 SPX 收盤、分數、七項因子、兩檔 ETF 資產和再平衡估算，extended 保留本機分數及來源，study 保留未來區間統計，spx 保存壓縮報價和同版網頁定價器的結果及利率。歷史重建與實際觀測分開，原有 validation 時點檔不變。收集器用法見 [README](README.md)。重播選用指定時間的最新修訂。

IV 曲面取價外 Put 和 Call，平價採 Call，依 ln(K/F) 插值。區間寬度超過遠期的 3% 或超出有資料的履約價範圍時留白。此表不補入 GEX 中缺失的合約。

#### 從逐約中價估算 IV、Gamma 和 GEX

[定價程式](docs/greeks.js) 由本機測試頁和 Pages 共用。dxFeed 資料只在本機或目前的瀏覽器分頁內計算，不能用於公開轉播。個人檔案與試算結果不進入 `market.json` 或歷史回測。原有 FlashAlpha 曲面估算獨立保留。

1. 以鏈內最後一筆買賣時間為估值時刻。買價必須大於零，兩側時間皆不可落後該時刻超過 15 分鐘（附指數的授權鏈為 60 秒），價差不得超過中價的 50%。SPX 結算採美東 09:30 近似，SPXW 採 16:00 或提早收盤的 13:00。2026 到 2027 年提前收盤清單依專案日曆，後續年度須一併維護。年期按實際秒數除以 365 天。
2. 每個根代碼與到期日獨立估計遠期 F。折現 D = exp(−r(T) T)，取最多七組買賣權中價差絕對值最小的履約價，以 K + (C − P) / D 的排序中位值作 F。至少三組且過半估計須在 F 上下 0.5% 內。r(T) 採報價日之前最多七天內最近的美債票面殖利率曲線，按年期線性插值，端點外採最近端點。票面利率直接近似連續折現率，沒有進行零息曲線剝離。缺少曲線時明示 4.5% 備援。
3. 用 Black–76 對各腿中價做 34 次二分反推，年化 IV 範圍 0.01% 到 500%。排除超出價格界限者。遠期 Gamma = D × φ(d₁) / (F × IV × √T)。每 1% GEX = 符號 × Gamma × F² × 0.01 × 100 × OI。情境從 −3% 到 +3%，按相同比例平移每個遠期，在固定 IV、到期時間和 OI 下重算 Gamma。
4. 報價鏈需全部有價、兩個根代碼均可估算，OI 覆蓋率至少 50%，各情境 Call 和 Put 絕對曝險均大於零。[盤中七因子](docs/greeks.js)只接受該交易日同步的 SPX 與 VIX。三個來源時間差至多 60 秒，最舊不超過 30 分鐘（附指數的授權鏈為 60 秒）。指數昨收日須等於七因子日線末日，試算日須是交易日曆上的下一交易日。缺資料只保留可用的 GEX。另行提供的本機擴充模型僅允許同日收盤後一小時內仍新鮮的報價與當日收盤分數比較。
5. 2026-12-29 起，七因子建置可用 Cboe 補最近已收盤日缺少的 SPX 或 VIX。上次共同收盤價誤差須在 0.011 點內，成功時在 study 的 `cboeCloses` 記錄來源。初次修復補入 2026-12-24 的 SPX 收盤。建置另輸出下一交易日的 CTA 對數報酬統計量、ETF 賣壓與 VIX 相對分位門檻，沒有輸出有序價格歷史。正式權重、歷史評分和事前預測的口徑不變。
6. `node tests/greeks.cjs` 核對盤中情境、時間、日期及覆蓋率；原公式的數值對照收在 `npm run test:parity`。盤中可用 `node tests/personal.cjs --direct --online --aligned --follow` 測試正式站連續兩輪行情。離線檔驗證使用 `node tests/risk.cjs`，確認僅憑過去的報價檔不能產生同步分數。

#### 自動更新的 SPX 系列與 GEX 估算

本機頁面開啟時會自動讀取[估算摘要](http://127.0.0.1:8788/api/options/spx-estimate?symbol=SPX)，在前景每 15 分鐘及回到分頁時重新查詢。選擇到期日會附加 `&expiration=YYYY-MM-DD` 讀取該日的系列。摘要和明細共用 15 分鐘快取，最近完成的交易日變更時換新。這條路徑不需要帳號，不會動用授權報價額度。

- [OCC Series Search](https://www.theocc.com/market-data/market-data-reports/other-market-data-info/batch-processing/series-search-batch-processing) 提供 SPX、SPXW 的到期日、履約價與兩側未平倉量。畫面分別標示 OCC 擷取時間與曲面時間，兩者未必同步。OCC 請求失敗時，僅可用同一交易日索引的本機備援，並顯示備援標記。
- [FlashAlpha 公開 IV 曲面](https://flashalpha.com/docs/lab-api-surface) 提供標的價格、年期與對數價內外程度的插值網格。[模型](rust/exposure/src/estimate.rs) 以年期和 `ln(K/S)` 雙線性插值，同一系列的 Call 和 Put 共用估算 IV。SPX 上午結算以美東 09:30 近似，SPXW 依正常或提早收盤時間計算。利率與乘數取自設定，股息率假設為零。
- 在做市商多頭 Call、空頭 Put 的假設下，每系列每 1% 變動的估算 GEX 為 `BSM Gamma × 乘數 × S² × 0.01 × (Call OI − Put OI)`。覆蓋率是可估算系列的未平倉口數占 OCC 篩選後總口數的比例。曲面外不外推，極短期合約可能整批缺少估算，覆蓋率不能代表 Gamma 風險覆蓋率。
- 曲面早於最近完成交易日、時間在未來、格式錯誤或請求失敗時，若 OCC 可用，回傳 `OI_ONLY`。估算模式為 `MODEL_ESTIMATE`。兩種結果都標記 `quote_chain=false`，不生成買賣價，不計入 `coverage.options`、機械壓力分數或授權報價分析。
- 2026-12-28 本機連線驗證，曲面時間為 2026-12-24 18:15 UTC，OCC 共 55 個到期日、14,907 個系列。11,127 個系列有正未平倉量且落在曲面內，涵蓋 16,499,990 / 21,614,682 口（76.34%）。此為單次驗證，未平倉量結算日未知。

#### OCC 摘要與成交量

按「查看 SPX 未平倉量與成交量」會呼叫 [OCC 摘要 API](http://127.0.0.1:8788/api/options/occ?symbol=SPX)。OCC 介面（`rust/exposure/src/occ.rs`） 只納入 SPX 和 SPXW，兩份報表各自更新。若其中一份失敗，頁面會顯示錯誤。有同一交易日的本機快照時，會標示備援與原始擷取時間。

- [Series Search](https://www.theocc.com/market-data/market-data-reports/other-market-data-info/batch-processing/series-search-batch-processing) 提供到期日、履約價及 Call／Put 未平倉量。介面排除到期日在最近已收盤交易日或之前的序列，按履約價跨到期日合計。[OCC 說明](https://www.theocc.com/market-data/market-data-reports/series-and-trading-data/series-search) 指出未平倉量來自前一次結算。下載檔未標明結算日，程式保留空值。存檔日期僅用來索引收集時最近完成的交易日。
- [Volume Query](https://www.theocc.com/market-data/market-data-reports/other-market-data-info/batch-processing/volume-query-batch-processing) 提供指定交易日按客戶、自營、做市商分類的 Call／Put 口數。各類數字分開列示，不加總為單邊成交量，也無法從中判斷買賣方向。
- 兩份報表都沒有完整的逐合約買賣報價與隱含波動率。未平倉量可供上述獨立模型使用。兩份報表均不進入授權期權鏈或機械評分，也不會計入 `coverage.options`。

#### 逐合約報價與匯入

在本機選「匯入 SPX CSV」可一次分析 12 MiB 以內的 Cboe 雙欄匯出檔。只接受同源本機請求，CSV 在記憶體中處理，不寫入快取或驗證庫。程式核對 SPX／SPXW 代碼、到期日、履約價及買賣權方向，排除過期、無有效雙向報價、IV 或數量不合格的合約。畫面列出可用及原始合約數，無法據此保證全市場覆蓋。CSV 表頭時間只代表匯出時間，不能證明逐合約報價時點，因此停用盤中機率和收盤驗證入庫。使用[公開歷史樣本](https://github.com/phammings/SPX500-Gamma-Exposure-Calculator)做離線回放，19,670 筆合約中 17,684 筆通過篩選。此檔未加入倉庫，當前監控拒絕其過期時間。

原本的 Cboe 延遲報價請求曾回傳 HTTP 403。[Cboe 報價頁](https://www.cboe.com/data/quotes/detailed_quotes/dashboard/) 明確禁止自動下載該報價表，Monitor 已停用此請求。以下三種途徑可另行取得期權報價。

1. [Cboe 格式本機匯出](rust/collector/src/cboe.rs) 為美股預設模式。預設讀取 `runtime/cboe/`，可設定 `MONITOR_CBOE_DIR` 指向其他目錄。`SPX.csv` 和 `SPX.json` 同時存在時拒絕載入。更換檔案後重新載入會按新檔案版本計算。JSON 格式沿用原始 JSON 的 `timestamp`、`data.symbol`、`data.current_price` 及 `data.options`。每個合約需有 OCC 代碼 `option`、`bid`、`ask`、`iv`、`volume` 和 `open_interest`。既有標示 `source=cboe` 的排程和動能批次也只讀本機授權檔。請把資料放在 Git 之外或已排除的 `runtime/` 內。
2. Market Data（`rust/collector/src/marketdata.rs`） 需透過環境變數 `MONITOR_MARKETDATA_TOKEN` 提供有權限的憑證。選擇 [Market Data 頁面模式](http://127.0.0.1:8788/monitor?source=marketdata)，再按「載入 SPX 授權期權鏈」。只請求 [Option Chain](https://www.marketdata.app/docs/api/options/chain/) 的 [cached 模式](https://www.marketdata.app/docs/api/universal-parameters/mode/)，可能消耗帳戶額度。快取未命中或方案不支援時不升級為逐合約收費查詢。已用公開 AAPL 範例驗證格式，未以付費 SPX 帳戶驗證。授權憑證請勿放進網址或提交至 Git。
3. 已配置 IB_BAO 的環境可明確選擇 `source=ibkr`。它會切換本機訂閱標的，失敗時直接回報錯誤，避免其他來源的報價混入 IBKR 快取。

授權期權鏈僅為選用背景，載入失敗不會清除資金與宏觀數據。Gamma／GEX 使用模型假設，無法直接觀察 Dealer 實際庫存。

### 逐日保存當時可見的資料

驗證工具（`rust/collector/src/validation.rs`） 將收集、檢查覆蓋率與評估分開。先用下列指令離線檢查本機資料。指定截止時間時須包含時區，且不能晚於現在。

```sh
"$bin/monitor-collector" validation inspect
"$bin/monitor-collector" validation inspect --as-of 2026-12-24T20:00:00Z
```

要開始累積資料，可在美股收盤且延遲報價更新後執行一次收集。此命令會連網並更新一般快取與本機驗證庫。專案沒有自動安裝收集排程。

```sh
"$bin/monitor-collector" validation collect
```

預設分別取得 `occ_oi`、`occ_volume`、`mechanical`。期權鏈 `options` 需額外選擇授權來源。要重試缺少的資料，可依需求選用以下其中一條指令。

```sh
"$bin/monitor-collector" validation collect --missing-only
"$bin/monitor-collector" validation collect --missing-only --chain cboe
"$bin/monitor-collector" validation collect --missing-only --chain marketdata
```

- 收集器（`rust/collector/src/validation.rs`） 會繼續處理其他來源，任何已要求的來源失敗時最後回傳非零結束碼。`--missing-only` 會略過當日已有的資料集，包含已入庫的降級快照。要更新修訂，請移除此參數。
- [版本庫](rust/collector/src/archive.rs) 在 `runtime/validation/<資料集>/YYYY-MM-DD.json` 存檔。同一份內容不增加版本，修訂按實際取得時間保存。交易日與提早收盤依[日曆](config/market_holidays.json)判斷，目前涵蓋 2026、2027 年。
- `coverage.complete` 需要機械分數、可用雙側期權報價、當日動能成分，以及當日有效的 ETF 淨值與流通份額。沿用舊值或已過期的 ETF 不合格。此計數只檢查已收錄成分，不保證市場覆蓋率或所有到期日均完整。

累積足夠資料後，可執行下列命令。它會連網讀取 SPY 日線，不改寫驗證庫。

```sh
"$bin/monitor-collector" validation evaluate
```

評估以次一交易日收盤前已取得的機械分數為準，從該次收盤開始計算報酬。基準日與後續 20 個交易日均須有 SPY 價格。有效分數即使只有部分來源也會納入，計算不含 Dealer Gamma。沒有成熟樣本時回傳非零結束碼。SPY 使用查詢時可取得的歷史價格，仍可能包含事後修訂。結果只供描述，應搭配覆蓋率解讀。

### 槓桿 ETF 歷史收集

`LEVERAGED_ETF_CSV` 有設定時只使用指定檔案。否則會合併本機觀測庫與舊版紀錄，當前查詢缺少最近交易日資料時才嘗試抓取。要累積可回查的紀錄，可執行下列命令。它會依 [供應商設定](config/leveraged_etf_inputs.json) 連網，並將新觀測、修訂與來源健康狀態寫入本機 `runtime/`。

```sh
"$bin/monitor-collector" letf --if-stale
```

收集器（`rust/collector/src/main.rs`） 可以交給本機排程定時執行。本次沒有安裝常駐服務或自動排程。[快照排程器](rust/collector/src/schedule.rs) 是既有的期權快照排程，與 ETF 收集分開運作。它以 UTC 判斷到期時間及新快照的檔名日期，既有快照不會重新命名。可用 `"$bin/monitor-collector" schedule --list` 只看狀態。執行收集時以 POSIX 檔案鎖防止同一標的重複啟動，適用於 macOS 和 Linux。快照寫入（`rust/collector/src/files.rs`） 先在同一目錄完成 JSON 序列化，再原子替換目標檔案。

## 專案邊界

本專案包含 Rust 引擎、TypeScript 工具與介面、設定、測試及啟動檔。`runtime/`、`snapshots/`、`calibration/`、虛擬環境、快取、日誌、測試輸出與秘密檔案均由 `.gitignore` 排除；本倉庫不包含 Option 的 `.git`、本機研究快照或使用者報告。

### 正式站發布閘門

公開站建置完成後執行 `npm run test:pages` 和 `node scripts/pages_guard.cts`，需要 Chrome、unzip 及已建置的原生程式。前者測試離線匯入、行動裝置、定價 Worker、備援與資料中斷，後者核對發布清單、研究頁空預載、敏感字串、公開快照與擴充套件內容。任何一項失敗會在上傳前停止，保留當時的正式站。新增公開檔案必須更新清單及測試。部署後另以實際 HTTPS 回應逐檔比對 SHA-256，允許短暫快取延遲。發布後驗證失敗會顯示紅燈，不會自動改寫主分支或回滾。

新版事前驗證及日曆範圍內的 GEX 配對排除缺交易日的視窗。原始月誌與模型權重不變，舊報告到下次重新評估才會更新。更新交易日曆時需重建 Rust 與網頁，並更新私有收集器的版本。
