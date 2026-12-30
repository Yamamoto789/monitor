# Macro Monitor 的 Rust 與 TypeScript 開發版

本機分支沿用 `4e1bb20` 的頁面、權重、API 與資料目錄。建置、啟動、收集、校準、排程安裝、公開網站產物和預設測試都不需要 Python。既有的服務和排程須經明確重啟或重裝才會切換版本。建置不會啟動收集、覆寫預測或部署網站。

## 建置與啟動

從專案根目錄使用 Node.js 26、npm、Rust 1.91.1 和 C 編譯器。專案鎖定 TypeScript 5.9.3。[Rust 工具鏈設定](rust/rust-toolchain.toml) 包含 WASM 目標。下載行情需要支援 HTTPS 的 curl，打包擴充套件需要 zip。Futu 封包校驗使用系統 openssl。

```sh
npm ci --ignore-scripts
npm run build
npm run build:native
npm start
```

預設網址為 <http://127.0.0.1:8788/monitor>。按 Ctrl+C 停止。macOS 可雙擊[啟動器](啟動資金與宏觀監控.command)，缺少 Rust 執行檔時會提示重新建置。部分模型設定在編譯時嵌入，更新後請重建並重啟。

```sh
bin=rust/monitor/target/release
"$bin/macro-monitor" routes
"$bin/macro-monitor" port
"$bin/macro-monitor" serve --port 8790
```

`/health` 應回報 `engine=rust` 與 `compatibility_enabled=false`。保留 `--native-only` 讓舊指令可繼續使用。這個選項不限制連網。回應標頭 `x-monitor-engine` 為 `rust` 或 `unsupported`。取得 HTTP 200 時仍須檢查狀態、觀測時間和覆蓋率。

## 在本機分析

```sh
npm run monitor -- --help
npm run monitor -- examples/scene_dte.json --playbook long_call --capital 50000
npm run monitor -- examples/scene_normal.json --export-dir /tmp/monitor-example
npm run monitor -- --live SPX --source cboe --no-fetch
```

前三個命令不取行情。第三個會寫入 JSON、CSV 和 HTML。第四個需要 `runtime/cboe/` 或 `MONITOR_CBOE_DIR` 下的 SPX 本機報價，只能保留 JSON 或 CSV 其中之一。CSV 的時間是匯出時間，不能用於盤中訊號或授權報價驗證庫。`--no-fetch` 用於本機 Cboe 或部位資料。`--scan` 和 `--snapshot` 會寫入本機快照，`--flow` 會連線。市場與資料來源不符時會報錯。

[TypeScript CLI](scripts/monitor.cts) 也支援 watchlist、歷史差異、相似度、定位、預測與結算。策略可選 `long_call`、`protective_put` 和 `bullish_risk_reversal`。除來源本身提供的數據外，成交分析可選 `--trade-provider thetadata`。Deribit 與 OKX 可用 `--cross-check` 比對 IV。離線可用 `--peer FILE` 指定同標的另一交易所的原始鏈。

## 研究與校準

以下命令接受標準輸入的一個 JSON 物件，預設輸出 JSON。只有命令列能指定研究封存路徑。HTTP 請求無法藉由查詢參數指定寫入位置。

- `macro-monitor analyze` 接受 `raw` 或 `normalized`，參數放在字串值的 `query`。離線分析不會補抓行情。設定 `raw.pit_mode` 為 `STRICT_RESEARCH_PIT` 時，研究項目會排除發布時間無法驗證的 OI。[分析欄位](rust/analytics/README.md)涵蓋逐筆成交、開平倉、財報、共識、歷史曲面和同業比較。
- `macro-monitor snapshot` 使用 `query.symbol` 與 `query.source` 抓取資料。`analyze` 和 `snapshot` 可指定 `episode_store`，也可用上層 CLI 的 `--episode-store FILE`。只會在成功分析後附加新修訂。報告可傳給 `decay` 重算情境，或交給 `export` 輸出原始 CSV 或 HTML。
- `macro-monitor pit` 的 `kind` 為 `episode` 或 `feature`。提供 `path`，用 `operation=append` 附加 `record`，或用 `operation=query` 指定 `instrument_id`、`cutoff`。特徵的 `outcome` 操作另需 `feature_as_of` 與帶 `available_at` 的 `outcome`。使用含時區的時間。相鄰相同值只保存一次，A → B → A 會留下三版。
- `macro-monitor combine` 接受 `timestamp`、`mechanical`、`macro`，保留缺失值並拒絕未來資料。`backtest` 接受 `operation=macro_snapshots`、`macro` 或 `leverage`。後者先排序資本歷史，避免倒序輸入時混入未來觀察。
- [校準](rust/records/README.md)用 `monitor-calibration --list` 列出工作，`--once` 執行到期任務。[收集器](rust/collector/README.md)提供 `monitor-collector schedule --list`、`research --status`、`validation inspect`、`replay`、`evaluate` 和私有歷史工作所需的 `journal` 介面。保持可執行檔在同一個目錄。

## 資料接入與發布

- IBKR 經本機 IB_BAO，Futu 經 OpenD。ThetaData 的 EOD、snapshot 和逐筆資料使用已登入且具有相應權限的本機 Theta Terminal v3，預設位址為 `127.0.0.1:25503`。舊 Python SDK 的金鑰不會自動轉送。正式 dxFeed 使用原有的 `DXFEED_HOST`、`DXFEED_TOKEN`。Market Data 只在明確選取時使用，可能消耗額度。
- `npm run agent -- status` 查詢 macOS 排程。明確執行 `install` 會更新為原生收集器。安裝器檢查排程歸屬並保留既有 SQLite 歷史。`uninstall` 移除排程。已使用雲端排程時請避免雙重收集。
- [公開站](web/)、[監控台及擴充套件](dashboard/)使用 TypeScript 原始碼。`npm run build` 會同步編譯產物、[批次定價 WASM](rust/pricing/README.md) 與 Node 定價入口。`npm run build:pages` 另會下載公開資料、寫入網站設定及組裝擴充套件，請使用待發布副本。單獨驗證可用 `macro-monitor pages validate-market FILE` 和 `validate-series FILE`。請勿將授權行情、歷史庫、金鑰或私人快照加入公開產物。

## 驗證

```sh
npm run verify
npm run lint:rust
npm run test:server
```

`verify` 核對編譯產物、型別及原生測試。lint 需要 rustfmt 與 Clippy。[服務測試](tests/native_server.cjs)需先建置 release，會在暫存目錄以空的 PATH 啟動回環服務，核對 54 條 GET 路徑、28 個靜態資源、受保護的 POST、資料時效與歷史降級。此測試不驗證正式行情或帳戶權限。

只有額外的舊版比對需要 Python 3.10 以上。`npm run test:parity` 比對合成案例，`npm run test:legacy` 重跑舊單元測試，`npm run test:server:parity` 用原測試驗證 release。這些指令透過[獨立測試入口](tests/reference.cjs)在暫存目錄還原[舊版檔案](tests/reference/)，不載入實際帳戶、快照或研究庫。
