# SPX 批次定價

在專案根目錄執行 `npm run build` 產生網頁腳本和 WebAssembly，執行 `npm run verify` 重建比對、執行 Rust 與 Node 測試。使用本目錄指定的 Rust 工具鏈與 `wasm32-unknown-unknown` 目標。

## WebAssembly ABI v2

每個 Worker 獨立持有一份模組。TypeScript 負責結算時間、報價時效、遠期價格與最終彙總。每批只含同一到期組別，最多 1,024 個履約價。Rust 以 34 次二分搜尋反解波動率。當買權和賣權的搜尋區間相同，可共用常態分布尾端的計算，兩者仍各自比較目標價。模組匯入主機的 `Math.exp` 和 `Math.log`，維持與 TypeScript 相同的捨入行為。

- `batch_input()`、`batch_output()` 回傳模組記憶體中的位元組偏移量。`batch_capacity()` 回傳可容納的履約價數。
- 輸入每列 5 個 `f64`，依序為履約價、買權中價、買權未平倉量、賣權中價、賣權未平倉量。缺少中價填 0，缺少未平倉量填 −1。
- `price_batch_v2(count, forward, years, discount)` 同步回傳已寫入列數。超過容量或重入時回傳 0。
- 輸出每列 18 個 `f64`，買權在前、賣權在後。各側依序為年化 IV、Gamma、遠期價格變動 −3% 到 +3% 的七個曝險金額。無法定價的一側全部為 0。輸出記憶體會在下一批重用。

載入時會測試買權、賣權和未通過定價條件的合約。每一批都會先清除前次的輸出。若執行中斷、寫入不完整、數值異常或緩衝區失效，Worker 會停用該模組並用 TypeScript 從失敗批次接續，不會重抓行情或重複累加。

本機已安裝 Chrome 與 `playwright-core` 時，可執行 `node tests/chain_performance.cjs` 以 30,000 筆合成合約比較主執行緒、TypeScript Worker 與 Rust Worker。測試會核對實際呼叫次數及定價結果。瀏覽器的 CPU 降速設定對 Worker 的影響可能與主執行緒不同。
