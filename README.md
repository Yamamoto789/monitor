# Macro Monitor ｜ 資金與宏觀監控

**如果 SPX 下跌 2%，哪些資金流可能放大賣壓？** 線上版以實際收盤資料重算市場壓力，並列公開期權指標、期貨持倉和美元流動性。總覽及情境分析預設使用公開版七因子，仍可切換至原本的四因子價格模型。

**[查看市場行情 ↗](https://yamamoto789.github.io/monitor/)**　·　[SPX −2% 情境](https://yamamoto789.github.io/monitor/#stress)　·　[SPX 期權結構](https://yamamoto789.github.io/monitor/#options)　·　[本機啟動](#本機啟動)　·　[模型與維護筆記](MAINTENANCE.md)

## v1.0 候選版 · 功能凍結

**自 2026-12-29 起，維護重點是資料可靠性和事前驗證。** 凍結範圍涵蓋七因子、壓力情境、宏觀流動性、槓桿、動能與板塊輪動、SPX 期權分析及現有五個線上頁面。維護工作限於錯誤修復、資料源相容、歷史收集與回放、測試、安全及必要的技術債清理。新增因子、交易訊號、頁面和架構改寫先暫停。

正式評分維持原權重。候選權重與 GEX 試算獨立記錄，不自動取代主模型。歷史回算可能包含修訂後的資料，事前驗證只採實際入庫時已產生的預測。這次凍結代表功能範圍穩定，模型效力仍須累積樣本驗證。

**歷史資料由 GitHub Actions 自動收集，無需保持電腦開機。** [查看收集時段與資料範圍](#research-agent)　·　[維護與驗收原則](MAINTENANCE.md#freeze)

本機服務、模型及資料收集器使用 Rust。公開站、監控台、OCC 擴充套件及命令列使用 TypeScript。上方連結指向既有部署。[建置與驗證指南](NATIVE.md)

## 研究中心與行情連線

本次增補限定於資料品質、歷史分析、回放、模型驗證與來源設定。正式權重、評分方法與既有排程維持原樣。

- 啟動本機 Rust 服務後，從監控台進入[研究中心](http://127.0.0.1:8788/lab/research.html)或[期權與資料連線](http://127.0.0.1:8788/lab/index.html#options)。本機服務只提供明確允許的網站資產，無法讀取私人月誌與離線報告。
- 開啟 [研究中心](docs/research.html)。網站可檢查已部署的六組公開資料、C1 目錄日期及歷史留出檢驗。沒有私人檔案時不產生模擬盤面。
- 選取同一資料集的所有 `YYYY-MM.jsonl` 月誌、`status.json` 與 `model-study.json`。無需選取 ETF 原始檔或提供 GitHub 憑證。資料只在分頁記憶體解析，清除後需重新載入。請勿把私人檔案放進 docs。
- 「資料健康」用入庫時間估算時段覆蓋，單列報價時間、延遲與 OI 異常。首末入庫以外、未涵蓋的日曆年份不推算缺口。漏載月份可能產生表面缺口。更新日曆後執行 `npm run build`。
- 「Gamma 歷史」可按觀測日範圍選取快照，與前一筆或上一個有資料日的末筆比較。零 Gamma 只在 ±3% 的離散遠期情境內插，並非觀察到的指數價位。曲面與定價採用當次入庫數據。
- 「模型驗證」用已載入的收盤觀測計算 1、5、10、20 個交易日的報酬、回撤和年化實現波動。請載入連續月份，缺失交易日不會用後續交易日替代。正式相關性與區間直接讀取 Rust 研究報告。報告與本機試算可能因截止日或載入範圍不同而有差異。
- 「盤面重播」可逐筆播放，只顯示入庫當下已知的日線及擴充分數。選取同名的私有 `.json.gz` 檔可核對 SHA-256、報價時間、合約數、OI 覆蓋及淨 GEX，查看逐約 Bid、Ask、IV、Gamma、0DTE 曝險與集中履約價。僅在可信任的月誌與重播檔上使用。不同引擎版本可能無法精確重算。
- [期權結構](docs/index.html#options) 內的「資料連線設定」可測試及切換來源、重新連線、追蹤本機快照、自訂 JSON 欄位和更新間隔。個人檔案重新整理後需再次選取。一般自訂檔不會標為即時。供應商密鑰只留在本機收集器。

### 每日摘要與資料品質

- [每日摘要](https://yamamoto789.github.io/monitor/research.html#brief)按最新兩次公開觀測計算壓力變化、各因子加權貢獻和每週淨流動性變化。各組觀測日期可能不同，請先查看沿用及過期標示。選取私人月誌後可比較最近兩個觀測日的末筆淨 GEX。選取對應重播檔後核對並列出兩日 0DTE 淨 GEX 和兩側集中履約價。盤中末筆不等同收盤。
- [跨來源交叉驗證](https://yamamoto789.github.io/monitor/?connections=1#options)位於期權連線設定。保留目前行情再切換來源，或選取另一個本機檔。預設以 60 秒核對快照與逐約時間，也可選 5 或 15 分鐘。只對共同合約計算雙邊報價差異及重算 IV，雙方 OI 齊全才比較 GEX。比較不會修改主模型，切換來源與時間造成的差異分列。
- [事前驗證](https://yamamoto789.github.io/monitor/research.html#performance)逐日核對交易日曆。先取同一觀測日首次預測，相同起點保留最後一組。缺收盤、日曆未涵蓋及待結算均不進入相關性統計。市場環境按當時可見的前 20 個交易日資料區分。逐項移除與高壓力後波動回落的反例只供研究。分組未滿 20 筆或變異為零時不顯示相關。既有權重與原始預測不變。

### 一鍵更新私人報告

macOS 雙擊 [更新私人研究.command](更新私人研究.command) 或執行 `npm run research:sync`。需要 Node 26、curl、已登入的本機 gh 及獲授權的私有歷史讀取權。程式固定同一提交，唯讀取得月誌、狀態、模型報告與最近兩個觀測日各自末筆的重播檔。另以固定公開網址讀取市場快照與合約目錄，不向公開站傳送私有內容。同步不合併或改寫 Git 工作區。

核對 Git 物件、月誌追加關係與重播檔 SHA-256 後才原子替換 `runtime/research-latest.html`。失敗時保留舊檔並提示原截止時間。此檔只供本人離線使用，請勿分享。載入上限為月誌與報告合計 96 MiB，每個重播檔 32 MiB。下方完全離線的原有指令仍輸出另一份 `runtime/research.html`。

### 私人離線報告

在專案根目錄使用已同步至 `runtime/monitor-history/records/` 的本機資料。下列第一條指令完全離線，第二條另用本機 gh 讀取私有重播檔。可將 latest 換成月誌裡的確切檔名。這兩種方式均以現有本機月誌為準，不會自動同步或修改倉庫。

```sh
npm run research
npm run research -- --fixture latest
```

開啟 `runtime/research.html`。單檔內含選定的私人歷史與可選重播資料，禁止公開發布或分享。清除畫面不會刪除原始檔或重寫離線報告。公開資料使用本機已有的 market.json 和 series.json，請核對頁面的檢查時間。

### 日終資料匯入

「Gamma 歷史」另支援獨立的 SPX／SPXW NDJSON 日終檔。欄位參考 [Unusual Whales Data Shop](https://unusualwhales.com/data_shop/option_chains) 公開範例，未驗收付費檔案。每行一個物件，須提供 date、underlying_symbol、option_symbol、open_interest，gamma 可缺。合成範例如下。

```json
{"date":"2026-12-29","underlying_symbol":"SPX","option_symbol":"SPXW261231C06000000","open_interest":10,"gamma":0.002}
```

同日同合約重複時拒絕整批。未換算金額的日終 Gamma 僅供單獨核對，不參與即時標籤、月誌寫入或模型事前驗證。

## 快速使用

- **打開即自動查詢 SPX／SPXW**　進入[期權結構](https://yamamoto789.github.io/monitor/#options)，往下看「逐履約價報價」。無需安裝、帳號、金鑰或選檔。**來源約延遲 15 分鐘。** 網頁在前景時預設每 30 秒檢查全鏈，可選 1、5 或 15 分鐘節省流量。畫面分列期權最新一側、SPX 和 VIX 距今多久。縮短檢查間隔只能減少網頁等待時間。瀏覽器啟用省流量提示，或回報 2G、3G 等慢速連線時，預設每 5 分鐘檢查。支援 Web Worker 時，在背景執行緒解析全鏈及定價。離開期權頁會停止，返回後重新查詢。按「停止並清除」會暫停至按下「重新同步全鏈」或重新載入網站。
- **追蹤單一履約價**　選到期日並輸入履約價，離開輸入框後自動訂閱最接近的 Call／Put。留空時優先選最接近隱含遠期的履約價。表格上方的延遲串流每秒顯示最新收到的買賣價，時間取各合約較早一側。全鏈距今時間取最新一側。兩者都保留來源時間，流動性低或休市時報價可能更舊。串流不改寫整鏈及 IV、Gamma、GEX 試算。
- **看懂覆蓋率**　合約範圍依畫面標示日期的 [Cboe C1 系列目錄](https://cdn.cboe.com/resources/release_notes/2024/Cboe-Updates-Options-Symbol-Reference-and-Equities-Symbols-Traded-File-URLs.pdf)，排除已結算系列。瀏覽器直接向 [dxFeed REST 測試服務](https://demo.dxfeed.com/webservice/rest-demo.jsp)分批查詢延遲 Bid、Ask 和 OI。報價時間為全鏈最新一側，星號標出超過 30 分鐘的報價。零買價、有效雙向報價與 IV 可解數量分列。目錄可能尚未收錄盤中新掛牌合約。
- **自動切換**　C1 合約重試後仍缺資料時，若同日 OCC 清單內每份合約都取得買賣價、時間及 OI，頁面會標出兩個範圍的差額，僅用完整的 OCC 範圍計算。這裡的 OI 仍由瀏覽器向 dxFeed 查詢。每 15 分鐘或目錄更動時重新核對完整 C1。兩個範圍都不完整時保留前次時間，沒有前次結果則顯示重試提示。
- **備用方式**　展開「其他資料來源與本機檔案」，可改用 [OCC 原始清單](https://marketdata.theocc.com/series-search?symbolType=U&symbol=SPX)、[選用擴充功能](#occ-auto)或[本機同步](#spx-sync)。選擇 OCC 清單時只更新買賣價，OI 沿用該檔，跨紐約日期須重選。
- **比較七因子與歷史結果**　[資金總覽](https://yamamoto789.github.io/monitor/#overview)下方顯示歷史檢驗。展開本機監控台的「七因子共同基準」可直接讀取同一份公開分數。面板優先匹配同日，無法匹配時列出各自日期並隱藏差額。本機擴充版另用 SPY 成交、更多證券、FINRA 與 CFTC，缺項會重分配權重。

<a id="occ-auto"></a>

### 備用來源 · 選用 OCC 擴充功能

1. 下載 [Macro Monitor OCC 擴充套件](https://yamamoto789.github.io/monitor/occ-monitor.zip)並解壓縮。已有專案時可直接使用 [extension/occ](extension/occ)。
2. 在 Chrome 開啟 `chrome://extensions`，啟用開發人員模式，按「載入未封裝項目」，選取含有 manifest.json 的資料夾。此為自行載入版，沒有發布到 Chrome 線上應用程式商店。
3. 重新整理[期權頁](https://yamamoto789.github.io/monitor/#options)，展開「其他資料來源與本機檔案」，按「自動同步 OCC 與延遲報價」。前景每 15 分鐘更新。離開期權頁會暫停，在同分頁返回會繼續。按「停止並清除」或切換檔案可取消自動模式。可在擴充功能頁停用或移除。
4. 查看逐約報價、定價覆蓋率及 IV 曲面，再開啟總覽或情境分析。

套件的內容指令碼只匹配此專案的正式網站，背景服務只向 [OCC 批次查詢](https://www.theocc.com/market-data/market-data-reports/other-market-data-info/batch-processing/series-search-batch-processing)發送固定 SPX 查詢，不收任意網址，不帶帳號資訊。網頁取得清單後，直接向 [dxFeed](https://kb.dxfeed.com/en/getting-started.html)查詢合約代碼。GitHub Pages 不轉播買賣價，不提供正式行情授權。訪客端測試不會寫入本機 SQLite。

## 線上行情怎麼更新

[市場行情](https://yamamoto789.github.io/monitor/#market) 是線上首頁，免登入、免金鑰。頁面開著時每 15 分鐘重新讀取，也可以按「重新整理」。**報價有延遲，各項數據的觀測日請看卡片。** 右上角的 UTC 時間只表示網站何時檢查官方資料。

| 資料 | 更新頻率與讀法 |
|---|---|
| SPX／SPXW 逐約延遲測試 | C1 目錄隨部署更新。瀏覽器預設每 30 秒查詢目錄與買賣價，每 15 分鐘重查未平倉量。所選履約價另用 [dxFeed 事件串流](https://demo.dxfeed.com/webservice/rest/help)，僅供個人整合測試。服務可用性與延遲不保證，Pages 不轉播報價和持倉量。 |
| [GammaTape](https://gammatape.com/gex-widget) | 可切換 SPX、SPY、QQQ、NDX。供應商元件盤中約每 15 分鐘更新，休市顯示最近一次資料。0DTE Gamma 和 GEX 是第三方估算，不提供完整逐筆報價鏈。 |
| [S&P 500 經 FRED 提供](https://fred.stlouisfed.org/series/SP500) | S&P Dow Jones Indices LLC 的日收盤資料用於計算公開版壓力分數。走勢圖保留 126 個觀測日，另發布期間較長的回測統計。觀測日可能落後最近收盤。 |
| [美國財政部](https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve) | 每日 2、10、30 年期美債殖利率，保留 126 個觀測日。10 年減 2 年的利差以基點顯示。 |
| 聯準會 H.4.1 | 每週三的總資產 [WALCL](https://fred.stlouisfed.org/series/WALCL) 減財政部帳戶 [WDTGAL](https://fred.stlouisfed.org/series/WDTGAL) 與其他逆回購 [WLRRAOL](https://fred.stlouisfed.org/series/WLRRAOL)，再換算成十億美元。此淨流動性代理值保留 52 週。原始資料來自 Board of Governors of the Federal Reserve System (US)，經 St. Louis Fed 的 FRED 取得。 |
| [CFTC TFF](https://www.cftc.gov/dea/newcot/FinFutWk.txt) | 每週期貨持倉，涵蓋 S&P 500、Nasdaq-100、道瓊及 VIX。淨口數為多頭減空頭。 |

[GitHub Actions](https://github.com/Yamamoto789/monitor/actions/workflows/market-pages.yml) 預定每日 UTC 01:23、12:23、13:23、18:23、22:23 檢查 C1 目錄與六組資料（美債、聯準會、純期貨、期貨與選擇權合併報告、四因子價格模型及七因子模型）。排程可能延遲。檢核失敗時優先沿用該組上次通過驗證的資料並標記，沒有可用值時顯示「—」。全部失敗則保留原站。GammaTape 直接在瀏覽器載入，網站不保存其報價。

## 如何讀五個頁面

線上版沒有預先生成的行情樣本。首頁顯示公開資料，其他頁面以觀測資料計算衍生指標或情境。以下截圖記錄一次實際執行，數值會隨觀測日改變。

### [資金總覽](https://yamamoto789.github.io/monitor/#overview)

<a id="seven"></a>

**七因子公開版** 保留[本機模型權重](config/mechanical_flow_params.json)，採用可取得的公開資料作為代理指標。兩版資料涵蓋範圍不同，分數不能直接拼接，也不能當成實際機構買賣金額。網站只發送模型輸出，不發布基金或指數歷史原檔。

| 因子 | 權重 | 公開版輸入與算法 |
|---|---:|---|
| CTA 賣壓 | 25% | [SPX](https://fred.stlouisfed.org/series/SP500) 21、63、252 日波動調整趨勢。 |
| 槓桿 ETF 再平衡 | 20% | [ProShares 歷史 NAV](https://www.proshares.com/resources/data-downloads) 的 UPRO、SPXU 前日資產，按 AUM × (L² − L) × SPX 報酬估算，再取賣出額分位。兩檔合計無賣壓時計零，不代表全市場。 |
| 融資流動性 | 20% | 前一可用日的 [SOFR](https://fred.stlouisfed.org/series/SOFR) 減 [IORB](https://fred.stlouisfed.org/series/IORB) 利差分位。反映融資市場，無法量度 SPY 訂單簿深度。 |
| 動能平倉 | 10% | Nasdaq 銀行、運輸、保險、工業、電腦、電信與生技指數，套用本機 12−1 動能分組及反轉模型。 |
| 板塊輪動 | 5% | 以 SPX 為比較基準，計算這七個產業中動能減速、耗盡或平倉的比例。 |
| ETF 槓桿存量 | 10% | UPRO、SPXU 絕對槓桿曝險合計的分位，不含本機模型的 FINRA 融資或 CFTC 部位。 |
| 被動賣壓確認 | 10% | [VIX](https://fred.stlouisfed.org/series/VIXCLS) 分位、跌破 50 日均線的產業占比和 ETF 賣壓的平均。與再平衡因子有重疊，無法直接證明強制平倉。 |

[七因子程式](rust/models/src/public.rs) 使用 Nasdaq、Cboe、S&P Dow Jones Indices 經 FRED 提供的日線和發行商資料，對齊最近共同觀測日。若 FRED 缺少最近已收盤交易日的 SPX 或 VIX，先核對前次共同收盤，再從 Cboe 的 [SPX](https://cdn.cboe.com/api/global/us_indices/daily_prices/SPX_History.csv) 或 [VIX](https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv) 歷史檔補缺。其他日線仍須齊備。分位以先前 252 筆比較，保留 126 個交易日。歷史資料可能修訂，這套代理指標未經完整績效校準。資料不齊時沿用前次通過驗證的整組結果並標記，沒有備援就不評分。

**四因子價格版** 使用 CTA 賣壓、單日跌幅、21 日波動及 63 日回撤，各占 25%。[四因子計算程式](rust/models/src/public.rs) 獨立更新。

[![七因子走勢、權重和資料來源](assets/overview.png)](https://yamamoto789.github.io/monitor/#overview)

#### 七因子歷史檢驗

[歷史檢驗](rust/models/src/study.rs)從 SOFR 與 IORB 有足夠共同歷史、各因子可計算的日期起逐日重建。以當日收盤為起點，統計未來 1、5、10、20 個交易日報酬、峰谷最大回撤和年化實現波動。分數與回撤、波動的 Pearson 相關係數同時列出重疊樣本和首日起每隔相應天數取一筆的結果。未走完的區間不計，分組少於 20 筆時隱藏均值。較早資料有缺口時退回最近 126 日檢驗，畫面列出實際期間。

資料為最新修訂版本，並未還原每一天實際發布時間，不能據此推論可交易績效。結果僅涵蓋公開七因子，未將今天的 GEX 補入過去。

#### 權重校準與事前驗證

[總覽](https://yamamoto789.github.io/monitor/#overview)另列時間留出檢驗和候選分數。因子延後一個交易日，目標為其後五日實現波動。先用 504 筆已走完區間的樣本訓練，每 63 個交易日重估一次。2026 年起的留出段固定使用 2025 年底以前的資料擬合。這是回顧性時間切分，研究時已檢視過整段行情。主分數及警報繼續用原權重。

私有研究排程保存兩版實際產生的分數與入庫時間。事前檢驗只取每個觀測日第一次記錄的版本，從寫入 UTC 日期之後的第一個交易日開始。未滿 20 組完整區間時只顯示筆數。

#### 獨立 GEX 歷史檢驗

下文收集器指令均從專案根目錄執行。先完成[本機建置](#本機啟動)，並在終端設定 `bin=rust/monitor/target/release`。

- 自算資料採每個交易日收盤前一小時內最後一份合格的完整鏈，需在紐約同日入庫。分開計算原版與加入 Put 絕對曝險占比的結果。詳見[歷史資料自動收集](#research-agent)。
- 個人持有的雙邊資料可用 `"$bin/monitor-collector" evaluate --split-csv runtime/split.csv`。欄位為 `date,available_at,call_gex,put_gex`，同一天兩側必須採相同單位、覆蓋與時點。available_at 為含時區的 ISO 時間。結果保存於 `runtime/split-study.json`。
- 只有淨 GEX 時可用 `"$bin/monitor-collector" evaluate --net-csv runtime/net.csv`。需 `date,price,gex`，日期遞增，price 為 SPX 收盤。僅以先前 252 筆為基準測試淨值的反向分位，另外產生 `runtime/net-study.json`。淨額無法還原雙邊比重。三組結果均不回寫正式模型。工具不會向外下載或公開第三方 GEX 歷史。

#### 加入報價鏈的七因子試算

打開[期權結構](https://yamamoto789.github.io/monitor/#options)，等待「盤中同步」出現，再切換到[總覽](https://yamamoto789.github.io/monitor/#overview)或[情境分析](https://yamamoto789.github.io/monitor/#stress)。表格在同一組盤中輸入下比較「盤中基準」和「含 GEX」。離開期權頁即停止更新，超時自動隱藏合併分數。

- **延遲測試**　每輪由瀏覽器向 dxFeed 查詢 SPX、VIX 的延遲指數與昨收。兩個指數與期權鏈最新一側的時間須落在同一個紐約正常交易時段，三者最早與最晚相差最多 60 秒，距現在都不得超過 30 分鐘。行情本身約延遲 15 分鐘，個別合約可能更舊。
- **授權快照**　若已有 SPX／SPXW 期權和 SPX、VIX 指數的即時權限，可使用[授權同步](#spx-sync)。同一份快照中的鏈最新價、SPX 與 VIX 均須在最近 60 秒內。任一逾時就撤下合併分數，保留有時間標記的快照。個別合約任一側落後鏈最新價逾 60 秒時排除該合約。授權檔不會混入測試站的指數或串流。
- **盤中更新**　以前一交易日為基準，把 SPX 盤中價視為假設收盤，重算 CTA、ETF 賣壓，並以盤中 VIX 分位更新第七因子。各情境對 SPX 和期權遠期施加相同百分比變動。含 GEX 試算將第七因子的 25% 分配給 Put 絕對曝險占比，仍保留第七因子總權重 10%。
- **日線輸入**　動能、板塊輪動、板塊廣度與 ETF 槓桿存量沿用前一交易日。融資利差使用建置時可取得、早於試算交易日的最近一期。頁面分列兩個日期。盤中試算不覆寫日線、回測或事前預測。
- **缺資料時**　若前一交易日資料不齊、昨收日期不符、時間超限、報價缺漏、只有一個根代碼可解，或可解合約涵蓋不到 50% 的 OI，就不顯示合併分數。單獨載入[本機同步](#spx-sync)的報價檔仍可檢視可用的 IV、Gamma 和 GEX，檔案不會上傳。

- **符號假設**　以 Call 為正、Put 為負估算 GEX。OI 沒有揭露做市商淨持倉，無法由此確認實際避險買賣。詳見[定價與限制](MAINTENANCE.md#spx-greeks)。

- **定價與 IV 曲面**　逐到期日用美國財政部 1 個月至 30 年期的 11 點票面殖利率線性插值，作為折現利率近似。僅取早於報價 UTC 日期且相隔不超過七個日曆日的資料。缺資料時標示使用 4.5%。曲面顯示遠期的 90%、95%、100%、105%、110% 五點，缺少兩側有效期權或間距過寬時留白。情境仍固定各合約 IV 和 OI。

### [SPX 情境分析](https://yamamoto789.github.io/monitor/#stress)

0% 對應總覽的同一筆分數。選擇 −2% 時，計算器把觀測日收盤價乘以 0.98，保留過去的收盤序列及排名基準，七因子版重算 CTA、ETF 再平衡及被動賣壓，固定其他四項。價格版重算全部四項。這是條件試算，無法預測次日漲跌。

[![七種漲跌情境以相同公式重算價格壓力](assets/stress.png)](https://yamamoto789.github.io/monitor/#stress)

### [SPX 期權結構](https://yamamoto789.github.io/monitor/#options)

- **當日到期**　GammaTape 提供四個標的的延遲行情與 0DTE Gamma 關鍵位。時間以元件顯示為準。
- **每週部位**　同日的 [CFTC 合併報告](https://www.cftc.gov/dea/newcot/FinComWk.txt) 減去[純期貨報告](https://www.cftc.gov/dea/newcot/FinFutWk.txt)，得到標普 500 期貨選擇權的期貨等值差額。這與 SPX 指數期權逐約未平倉量不同。日期不一致時不計算差額。
- **逐履約價**　網站提供 [Cboe 報價鏈入口](https://www.cboe.com/delayed_quotes/spx/quote_table)。目前沒有取得允許公開轉載全鏈的授權。可在瀏覽器內讀取有權使用的 Cboe 格式 CSV 或 JSON，按到期日和履約價查詢 Bid、Ask、未平倉量、IV 和 Gamma。支援檔案存取 API 的瀏覽器可選「追蹤報價檔」，前景每 2 秒檢查修改時間與大小，檔案變更後重讀，由授權軟體提供新快照。選檔本身不會下載市場資料。離開期權頁或按「停止並清除」即停用，檔案不會上傳。
- **報價時效與範圍**　只計算 Bid 大於零且 Ask 不低於 Bid 的有效雙向報價。以檔案時間標示，超過一天會顯示歷史提示。一般檔案的合約數只代表收到的內容。ThetaData 可選擇核對同日曾出現報價的合約清單，與每份合約都有有效雙向報價是兩件事。買賣報價的網頁統計與本機模型另行篩選 IV、到期時間及成交量的口徑不同。
- **公開自動源**　僅限有權向所有訪客公開完整內容的 HTTPS CSV 或 JSON。維護者可設定 GitHub Actions 變數 `SPX_PUBLIC_FEED_URL` 並部署。網址會公開，禁止加入金鑰或簽名。來源須允許跨來源讀取，格式見[維護筆記](MAINTENANCE.md#spx-公開資料與授權報價)。可依供應商允許的頻率設定 `SPX_PUBLIC_FEED_SECONDS`（5 至 900 秒，預設 900）。錯誤或時間倒退時保留前次並提示。未設定網址時使用 C1 目錄及瀏覽器直連測試。更新頻率不代表行情時效，使用即時資料另需相應的[行情與分發權限](https://www.opraplan.com/)。

[![CFTC 標普 500 期貨及選擇權每週報告比較](assets/options.png)](https://yamamoto789.github.io/monitor/#options)

<a id="spx-sync"></a>

#### 在本機同步 SPX 和 SPXW

**免帳號測試**　啟動[本機監控台](#本機啟動)，點選「SPX／SPXW 延遲報價測試」，或開啟 [127.0.0.1:8788/spx-test](http://127.0.0.1:8788/spx-test)。不用申請金鑰、安裝行情 SDK 或手動下載 CSV。首次載入約需半分鐘，前景每 15 分鐘重新檢查，關閉分頁即停止。

- [OCC](https://www.theocc.com/market-data/market-data-reports/other-market-data-info/batch-processing/series-search-batch-processing) 提供合約清單和未平倉量。程式對清單內每一份未排除的 SPX、SPXW 合約，分批查詢 [dxFeed 官方測試服務](https://kb.dxfeed.com/en/getting-started.html) 的延遲 Bid 和 Ask。這個服務供整合測試使用，沒有正式行情可用性保證。
- 畫面分列買賣時間。星號代表該側報價已超過 30 分鐘。買價為零也算收到資料，只有買價大於零且賣價不低於買價才列為有效雙向報價。覆蓋率以本輪 OCC 清單為準，盤中新掛牌的合約可能尚未出現在清單中。
- 本機測試頁要求全數符合，缺漏時提示失敗並保留頁面上次成功結果。若要留一份測試檔，執行 `"$bin/monitor-collector" sync dx-demo --verify`，輸出至 `runtime/spx/dx-demo-verified.json`。一般開啟本機頁面不需要執行指令。

本機測試頁同時讀取最新公開七因子日線，並在有本機機械性資金流快照時另列本機分數。若部分因子缺值，依本機模型原本的可用權重重新正規化，明列缺項與有效權重。兩版資料與分數分開顯示。

##### 其他同步方式與本機檔案

**[線上期權頁](https://yamamoto789.github.io/monitor/#options)沒有公開轉播完整 Bid／Ask。** 頁面可讀取本機同步檔案。金鑰留在本機，個人資料不會放進 GitHub Pages。請只在你的資料授權允許本機使用和儲存快照時啟用。

| 想查看的資料 | 來源及需求 | 本機指令 |
| --- | --- | --- |
| 授權盤中全鏈、SPX 和 VIX | 需 dxFeed 正式 REST 權限及允許儲存快照，OI 來自 OCC | `"$bin/monitor-collector" sync dx-live --watch` |
| 全鏈延遲報價整合測試與 OI | [dxFeed 測試 API](https://demo.dxfeed.com/webservice/rest/help) 與 OCC，免帳號 | `"$bin/monitor-collector" sync dx-demo --verify --watch` |
| 合約、履約價和未平倉量，無買賣價 | [OCC 批次報表](https://www.theocc.com/market-data/market-data-reports/other-market-data-info/batch-processing/series-search-batch-processing)，免帳號 | `"$bin/monitor-collector" sync inventory` |
| 日終最後買賣價 | [ThetaData 日報](https://docs.thetadata.us/operations/option_history_eod.html)，[免費方案](https://docs.thetadata.us/Articles/Getting-Started/Subscriptions.html)需帳號，延遲一天 | `"$bin/monitor-collector" sync eod --watch` |
| 當日逐約買賣價和各自的時間 | [ThetaData 盤中快照](https://docs.thetadata.us/operations/option_snapshot_quote.html)，需相應方案 | `"$bin/monitor-collector" sync snapshot --watch` |

使用 ThetaData 時，先啟動 Theta Terminal v3 並登入具備相應方案的帳戶。收集器經本機 REST 介面 `127.0.0.1:25503` 取得報價。[Theta 連線與核對方式](rust/collector/README.md)

**驗收授權行情**　設定下列正式權限後，可先執行 `"$bin/monitor-collector" sync dx-live --verify`。需安裝 Node.js。這會在本機檢查四組買賣權、SPX 與 VIX 的事件時間及可定價 OI 覆蓋，通過才寫入 `runtime/spx/dx-live-verified.json`。目前只通過合成資料與失敗路徑測試，尚未取得正式即時行情驗收結果。公開 Demo 仍使用延遲行情。

**已有 dxFeed 授權時**　僅在執行程式的主機設定 `DXFEED_HOST`（供應商指定的正式主機名稱）及 `DXFEED_TOKEN`（短效 Bearer token）。執行上表的 `dx-live` 指令，在期權頁按「追蹤報價檔」選取 `runtime/spx/dx-live.json`。正常交易時段每輪結束後等待 30 秒，未取得合格快照時保留前檔。此模式預設關閉，不會設定本機排程或公開上傳。詳見[驗證規則](MAINTENANCE.md#spx-greeks)。

**其他模式**　啟動後在期權頁按「追蹤報價檔」，選取 `runtime/spx/` 內的 `dx-demo-verified.json`、`inventory.json`、`eod.json` 或 `snapshot.json`。瀏覽器不支援追蹤時可單次讀檔。`--watch` 每小時檢查清單或日報，每 15 分鐘檢查盤中快照。移除該參數只執行一次。離開期權頁會停止讀檔，終端機按 Ctrl+C 停止同步。

**如何判斷 ThetaData 覆蓋範圍？** 程式分開請求 SPX 和 SPXW 的所有到期日、履約價和兩側合約。可加 `--verify` 比對 [ThetaData 當日曾報價合約清單](https://docs.thetadata.us/operations/option_list_contracts.html)，需要額外權限。只有完全符合才更新 `eod-verified.json` 或 `snapshot-verified.json`。未核對檔案另存，避免蓋掉已核對的結果。當日從未報價的掛牌合約不在這個核對範圍內。詳見[資料與時效規則](MAINTENANCE.md#spx-公開資料與授權報價)。


<a id="research-agent"></a>

### 歷史資料自動收集

**日常收集由獨立的私有 GitHub Actions 工作流程執行。** 本機自動排程已停用。關機、休眠或關閉瀏覽器都不影響雲端收集。既有本機 SQLite 紀錄保留在原處，兩邊的資料不會自動同步或合併。

| 工作 | 預定時間（紐約） | 私有紀錄 |
|---|---|---|
| SPX／SPXW | 交易日 09:47 起約每 15 分鐘，09:53、12:51、12:56、15:51 及 15:56 加查開收盤時段，同一時段去重 | OCC 合約與未平倉量、dxFeed 延遲買賣價、定價曲線、IV、Gamma 與 GEX 重算結果 |
| 七因子與擴充模型 | 每日 08:26、18:26 | 可回填的日線、分數修訂、事前預測及資料品質 |
| 驗證報告 | 隨每日兩輪模型更新 | 合格 GEX 日數、事前預測筆數及已走完的驗證區間 |

**如何解讀時間**　排程會依實際啟動時間、假日和提早收盤日曆判斷是否收集，並略過已完成的時段。GitHub 可能延後或略過排程，dxFeed 測試報價本身另有約 15 分鐘延遲。每日 GEX 檢驗只採紐約同日入庫、報價時間在收盤前一小時內的最後一份合格快照。漏掉的盤中快照保留缺口，回填日線不計為事前預測。

**公開範圍**　[公開建置流程](.github/workflows/market-pages.yml)更新 GitHub Pages 的公開指標與 C1 合約目錄。網頁由瀏覽器直接查詢報價，合約範圍可能與研究用的 OCC 清單不同。雲端保存的原始報價、逐筆研究紀錄及驗證報告僅供私有倉庫成員存取，不隨本專案或 Pages 發布。複製公開倉庫不會啟用私有工作流程。

#### 選用的本機研究工具

可在專案根目錄執行 `"$bin/monitor-collector" research --status` 查閱本機舊資料，或用 `"$bin/monitor-collector" evaluate` 從 SQLite 重算並在資料庫旁輸出 `model-study.json`。這些指令只讀取本機觀測，不會啟動背景排程。

<details>
<summary>自行建立本機歷史庫或重新啟用 macOS 排程</summary>

僅在資料使用條件允許儲存時使用。已有雲端排程的維護者通常無需安裝 [LaunchAgent](scripts/research_agent.cts)。

**在 macOS 首次安裝或更新收集程式**　需要 已建置的 Rust 執行檔、Node.js 26 和 curl。在此專案根目錄執行下列指令。首次安裝前先關閉舊的手動收集程序及監控台，避免同時寫入舊庫。安裝後可重新開啟監控台。

```sh
npm run agent -- install
"$bin/monitor-collector" research --status
```

排程在使用者登入時載入，每五分鐘檢查一次到期工作。開機未登入、休眠或離線時可能漏掉盤中資料。恢復後從當前時段繼續，能重新下載的日線會回填，錯過的報價與事前預測保留缺口。

| 本機工作 | 預設週期 | 保存內容 |
|---|---|---|
| SPX／SPXW | 紐約交易日 09:45 起，每 15 分鐘一個時段，收盤前最後 5 分鐘另查一次 | OCC 清單與 OI、dxFeed 延遲買賣價、定價曲線、IV／Gamma 覆蓋及 GEX 結果。依專案假日與提早收盤日曆處理。 |
| 七因子 | 每 6 小時 | 重建可取得的歷史日線、保存修訂，並記錄最新可校準日的原版與候選分數。 |
| 本機擴充版 | 每 12 小時 | 更新現有機械性資金流模型，記錄可用的分數、成分與來源。 |
| 驗證報告 | 每 6 小時 | 重算 `model-study.json`，列出合格 GEX 日數、事前預測筆數及已走完的驗證區間。 |

**怎麼檢查**　`research --status` 回傳 JSON。`database` 是現用 SQLite 路徑，`inventory` 列出觀測與修訂，`state` 列出排程狀態。排程狀態的 `checked` 是最近檢查時間，`success` 是工作成功時間，`result.observed` 是資料日期或報價時間，三者可能不同。相同內容不重複入庫。資料源出錯會保留上次成功結果並列出 `error`，同一交易時段可再試，其他工作失敗後約 30 分鐘重試。可用空間低於 4 GiB 時排程暫停並標示 `low_disk`，不自動清除歷史。

```sh
npm run agent -- status
"$bin/monitor-collector" research --status
"$bin/monitor-collector" evaluate
```

首次安裝會將舊的 `runtime/research.sqlite3` 複製到使用者的 `~/Library/Application Support/Macro Monitor/runtime/`，校驗後保留舊庫作備份。專案中的 `runtime/research-agent/` 指向現用資料目錄。後續重新安裝只更新執行檔與設定，不覆寫歷史。使用 `npm run agent -- uninstall` 停用登入排程，資料及指向現用資料庫的連結會保留。

**手動使用**　若從未安裝排程，資料會存放在 `runtime/`。可用 `"$bin/monitor-collector" research --live` 手動取一次，或用 `--watch` 前景連續收集，Ctrl+C 停止。不必同時運行兩種模式。無參數會回填日線及處理既有核對檔。以 `--replay` 加上 `--status` 所列的完整 SPX UTC 時間戳可離線重播，`identical` 表示重算結果與入庫時相同。

</details>

### [宏觀流動性](https://yamamoto789.github.io/monitor/#macro)

以聯準會每週三的同日餘額拆解淨流動性，可切換 13、26、52 週。WLRRAOL 是其他逆回購，與每日隔夜逆回購操作口徑不同。

[![聯準會週報與淨流動性拆解](assets/macro.png)](https://yamamoto789.github.io/monitor/#macro)

## 本機啟動

從專案根目錄執行下列指令。建置使用 Node.js 26 與專案鎖定的 Rust 1.91.1，含 WASM 目標；其餘工具見[建置指南](NATIVE.md)。

```sh
npm ci --ignore-scripts
npm run build
npm run build:native
npm start
```

開啟 [本機 Monitor](http://127.0.0.1:8788/monitor)。要更換連接埠，可執行 `npm start -- --port 8790`。macOS 建置後也可雙擊[啟動資金與宏觀監控.command](啟動資金與宏觀監控.command)。按 Ctrl+C 停止命令列服務。

離線分析可執行 `npm run monitor -- examples/scene_normal.json`。匯入 CSV 使用 `npm run monitor -- --csv FILE`，完整參數見 `npm run monitor -- --help`。設定 `bin=rust/monitor/target/release` 後，可直接執行下文的原生工具指令。

| | 線上 Demo | 本機 Monitor |
|---|---|---|
| 資料 | 公開行情、官方週報及模型計算 | 依網路、來源可用性、授權和本機設定而定 |
| 使用方式 | 直接開啟網頁，切換五個資料頁面 | 啟動 Rust 服務，透過瀏覽器或命令列查詢 |
| 適合用途 | 追蹤公開指標、比較條件情境 | 研究美韓市場、槓桿、動能、資金結構與宏觀指標 |
| 儲存 | 在瀏覽器內切換情境 | 快照和快取留在本機，不隨 Demo 發布 |

Monitor 可獨立運行。頁面中的 Option 連結指向另一個本機服務，預設使用 8787 埠。

### 本機目錄、動能與資料時效

- 目錄先搜尋所有可見區塊，再顯示前 12 筆。動能表可用 Tab 移到股票代碼，再按 Enter 或空白鍵查看明細。展開「來源、公式與限制」可查回應內的公式。
- 本機輪動目前以 SPY 為市場基準。API 的 `rs_vs_market` 依 `market_benchmark` 計算，舊欄位 `rs_vs_spx` 只是相同數值的相容別名。線上七因子的產業基準另用 SP500。分類依觀測日選用生效版本，缺少當時名單就不提供成分排名。板塊基準走勢與研究樣本廣度分開計算，研究名單無法重建完整歷史指數成分。
- 回到前景或切換頁籤時，監控台只重查已到期的來源。失敗會列出上次資料或接收時間。動能期權批次仍需手動啟動。

### 讀取真實資料前

- 查看每個區塊的來源、觀測日、發布時間與覆蓋率。`PARTIAL` 表示資料不完整，`UNAVAILABLE` 表示無可用結果。缺值不能當作零。
- **免金鑰查看 SPX 系列**　打開本機頁面，展開頂部「SPX 模型估算」，選到期日，再輸入履約價。頁面會定位最接近的履約價。Call／Put 未平倉量由 OCC 提供，IV、Gamma 和 GEX 由模型估算。頁面在前景時每 15 分鐘更新一次。
- **分辨估算與報價**　[FlashAlpha 公開曲面](https://flashalpha.com/docs/lab-api-surface)沒有逐合約 Bid／Ask。超出曲面範圍的估算留空。曲面無法使用時，仍可查詢 OCC 系列。可用「匯入 SPX CSV」分析本機授權快照，或參考[期權報價設定](MAINTENANCE.md#spx-公開資料與授權報價)。
- 執行 `"$bin/macro-monitor" check-market` 可連線檢查 SPX、SPY 和 VIX 日線是否更新至最近已收盤的交易日。這項檢查不寫入快照。
- [市場結構 CSV](examples/market_structure_inputs_template.csv) 和 [槓桿 ETF CSV](examples/leveraged_etf_inputs_template.csv) 提供匯入格式範例。授權檔與憑證請留在本機。
- 公開資料可能延遲或修訂。CTA 和 ETF 賣壓含模型假設，無法直接觀察機構的實際交易。分數未經完整歷史績效校準。

## 重現線上版與插圖

完成本機建置後，以下指令核對離線資產、模型與 API，並連網產生 Pages 的 `docs/market.json` 和 `docs/series.json`。系列目錄只含目錄日期、合約數、系列代碼與履約價。[原生建置器](rust/monitor/src/pages.rs) · [Pages 工作流程](.github/workflows/market-pages.yml)

```sh
npm run verify
npm run test:server
npm run build:pages
```

選用的 `npm run test:parity` 使用 Python 重跑原始參考實作，核對相同輸入的結果。

瀏覽器測試需要 Node.js、playwright-core 和 Chrome。direct.cjs 離線驗證自動更新，personal.cjs --direct --online 會直接向測試服務查詢完整鏈。--capture 會更新上方四張圖片，期權插圖只截取 CFTC 區塊。

```sh
node tests/chain.cjs
node tests/direct.cjs
node tests/personal.cjs --direct --online --follow
node tests/demo.cjs --capture
node tests/market_pages.cjs
node tests/demo.cjs --online
node tests/market_pages.cjs --online
```

詳見[模型與維護筆記](MAINTENANCE.md)。
