# 美國槓桿監控 Agent API

本 API 將槓桿存量、投資者申贖、去槓桿週期、機械性再平衡、剩餘超額槓桿與流動性承接分開輸出。

- `GET /api/v1/leverage/summary`：適合輪詢的精簡摘要
- `GET /api/v1/leverage/single-stock-etf?underlying=NVDA`：單一標的詳情
- `GET /api/v1/leverage/single-stock-etf/series?underlying=NVDA&since=YYYY-MM-DD`：PIT 序列
- `GET /api/v1/leverage/health`：覆蓋率、時效與 survivorship-bias 狀態
- `GET /api/v1/leverage/events?underlying=NVDA`：只在狀態改變或覆蓋跨越時產生、以 state_hash 去重的事件
- `GET /api/v1/leverage/state?underlying=NVDA`：目前狀態、前一狀態、驅動與反證
- `GET /api/v1/leverage/normalization?underlying=NVDA`：四維正常化證據矩陣

建議在排程收集完成後每 15 分鐘輪詢；相同 `state_hash` 不通知。覆蓋率只降低信心，不降低經濟壓力。缺失資料一律為 `UNAVAILABLE`，不當成中性或零。

重要：ETF 贖回不等於券商強制平倉；每日再平衡不等於投資者贖回；AUM 下跌不證明資金撤出。
