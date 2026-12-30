# Monitor Collector

Rust 收集器使用現有的專案設定、SQLite 資料表和逐日驗證檔。從專案根目錄建置。若從其他目錄執行，在子命令之前加上 `--root PROJECT`。

```sh
npm run build:native
collector=rust/monitor/target/release/monitor-collector
"$collector" --help
"$collector" schedule --list
"$collector" status
"$collector" validation inspect
```

以上查詢不連線、不建立資料庫，也不安裝或啟動系統排程。建置需要 Rust 工具鏈和 Cargo 相依套件。執行公開資料下載使用支援 HTTPS 的 curl。報價定價和重播使用 Node.js 執行專案的 [定價入口](../../scripts/price_chain.cjs)，與瀏覽器共用定價程式。

## 執行方式

- `sync inventory` 取得 OCC 合約與未平倉量，`sync dx-demo [--verify] [--watch]` 加入延遲報價。持續模式每小時更新清單或每 15 分鐘更新報價。檔案放在 `runtime/spx/`，嚴格模式和一般模式各用獨立檔名。舊報價無法覆寫新檔。
- `letf [--if-stale]` 收集槓桿 ETF 發行方資料，加上旗標時先檢查時效。
- `schedule --list` 檢視 [UTC 快照排程](../../config/snapshot_schedule.json)。`schedule --once` 執行到期任務，`schedule --loop [SECONDS]` 在前景循環，預設間隔 1,800 秒。寫入前以標的為單位取得跨程序鎖並再次查重。傳統市場只接受收盤狀態，失敗的標的不影響其餘任務。
- `research` 回填七因子日線、保存本機機械資金流及已核對的 SPX 鏈。`research --live` 另取一次延遲測試報價。`research --watch` 每 15 分鐘執行，日線每六小時重算。Ctrl+C 停止前景循環。
- `research --scheduled` 執行單輪到期檢查。美東 09:45 起，每 15 分鐘一個報價時段，收盤前五分鐘另有一次機會，支援提早收盤。已成功時段不重複。排程只收開盤後且距今不超過 30 分鐘的鏈。日線和評估每六小時、延伸模型每十二小時執行。後三項失敗後 30 分鐘可重試。可用空間低於 4 GiB 時暫停本輪。狀態保留前次成功結果。
- `status` 和 `research --status` 讀取本機庫存和排程狀態。`replay TIMESTAMP` 和 `research --replay TIMESTAMP` 使用庫存中原樣的 SPX 觀測時間戳，取出該時刻最後一版壓縮報價與當時的美債曲線重算。差異會令命令以非零狀態結束。
- `evaluate [--net-csv FILE] [--split-csv FILE]` 以唯讀交易載入最新日線和已保存的預測，離線計算評估。無參數時在資料庫旁寫入 `model-study.json`。自備 CSV 的研究結果留在 `runtime/net-study.json` 或 `runtime/split-study.json`。
- `validation collect [--missing-only] [--chain cboe|marketdata]` 分別保存 OCC 未平倉量、帳戶成交量、機械資金流。僅指定 `--chain` 時才加入授權報價。Cboe 模式讀取本機 `runtime/cboe/SPX.json` 或 `MONITOR_CBOE_DIR` 中的同名檔案。CSV 匯出時間不能用作報價時間。Market Data 模式需要既有 `MONITOR_MARKETDATA_TOKEN` 授權，可能消耗帳戶額度。僅請求 cached 模式，快取未命中即停止該項。
- `validation inspect [--as-of RFC3339]` 離線檢查指定時間已知的修訂。`validation evaluate` 讀取 SPY 日線，從訊號次一交易日的收盤開始計算。若基準日或其後 20 個交易日內缺任何一根日線，該筆不納入評估。

## 儲存與相容性

若 `runtime/research-agent` 是既有的目錄符號連結，研究庫與排程狀態沿用該位置。否則寫入 `runtime/`。每批 SQLite 更新以一次交易完成，只有緊鄰的相同修訂會略過，A → B → A 保留三版。逐日驗證每一類資料使用獨立鎖與原子替換，收錄實際取得時間、來源時間及修訂關係。研究資料和授權報價只留在本機。執行收集前須確認資料使用條件允許保存。

排程使用同目錄的 `macro-monitor snapshot`，也可明確指定 `MONITOR_BIN`。支援 Cboe、Market Data、Deribit、OKX、TAIFEX、HKEX、Sina、IBKR 和 Futu。缺少執行檔或資料來源失敗時會回報錯誤。建置不會更改既有系統排程。

私有歷史收集器使用 `journal slot|spx|daily|extended|evaluation|replay`，從標準輸入讀取 JSON。欄位 `db` 須為 SQLite 絕對路徑，時段檢查可傳入 `now`，回放需提供原始時間戳 `stamp`。時段查詢不創建資料庫。評估將報告寫入資料庫所在目錄。

## 離線驗證

```sh
cargo test --locked --manifest-path rust/collector/Cargo.toml
cargo clippy --locked --manifest-path rust/collector/Cargo.toml --all-targets -- -D warnings
cargo fmt --manifest-path rust/collector/Cargo.toml --check
```

測試在臨時目錄建立合成資料，使用瀏覽器定價程式比對日線、模型、歷史修訂、報價重播及覆蓋率。測試不聯絡供應商，不需要帳戶或既有研究庫。從專案根目錄執行 `npm run test:parity` 可另行比對舊版。

## 個人 SPX 報價

`monitor-collector sync dx-live [--verify] [--watch]` 使用既有的 `DXFEED_HOST` 與 `DXFEED_TOKEN`。只在美股正常交易時段向正式 dxFeed 主機請求 SPX／SPXW 報價及 SPX、VIX 指數。持續模式每 30 秒執行，OCC 清單快取 15 分鐘。`--verify` 另以共用定價程式檢查雙側曝險、50% OI 覆蓋及 60 秒時效。

`monitor-collector sync eod [--verify] [--watch]` 與 `monitor-collector sync snapshot [--verify] [--watch]` 需要使用者已登入、已取得相應行情權限的 Theta Terminal v3，位址固定為 `127.0.0.1:25503`。原先只提供 Python SDK API key 的環境須先設定本機 Terminal。Rust 透過本機 REST API 下載兩個系列的 CSV；驗證模式逐系列核對同日報價合約清單。EOD 按延遲交易日每小時更新，snapshot 每 15 分鐘更新美東當日報價。[EOD 介面](https://thetadata.net/docs/operations/option_history_eod.html) · [盤中報價](https://thetadata.net/docs/operations/option_snapshot_quote.html) · [合約清單](https://thetadata.net/docs/operations/option_list_contracts.html)

每種模式在 `runtime/spx/` 下有獨立 JSON，嚴格驗證檔名加上 `-verified`。只有完整通過檢查且時間無倒退的結果會原子替換前檔。
