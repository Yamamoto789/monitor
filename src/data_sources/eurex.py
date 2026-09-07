"""
src/data_sources/eurex.py
-------------------------
歐洲期貨交易所（Eurex）股票/指數期權 adapter —— **接口已定義，待資料通路確定後實作**。

狀態：STUB。實作時需在 config/market_params.json 新增 "EU_EQUITY" 市場參數
（BSM、ECB 利率、typical_iv_range 約 [0.12, 0.40]）。

調研結論（2026-07）：
- Eurex 是歐洲個股期權主戰場（500+ 家公司、900+ 合約、20+ 國家），
  另有 EURO STOXX 50（OESX）/DAX（ODAX）指數期權。
- 免費層只有官網每日結算價/OI 的頁面與檔案下載，無免金鑰的程式化期權鏈 API；
  完整報價/IV 需付費 vendor（dxFeed、Deutsche Börse Market Data 等）或 IBKR
  行情訂閱（一個 IBKR 整合可同時覆蓋 Eurex/HKEX/JPX 三個市場的盤中數據，
  是付費路線裡性價比最高的一條）。
- 純機構市場，「散戶偷跑」類異常訊號的成分較低；優先級次於 HKEX/KRX。

實作時的映射目標（本專案標準 input schema）：
  market            = "EU_EQUITY"（需新增）
  underlying_price  <- 對應指數/個股現價
  options[].iv      <- vendor 提供則直接用；否則 iv_inversion 從結算價反推
  到期日規則：月約為到期月第三個星期五
"""

_NOT_IMPLEMENTED_MSG = (
    "eurex adapter 尚未實作：無免金鑰程式化期權鏈 API，需付費 vendor 或 IBKR 行情訂閱"
    "（後者可同時覆蓋 Eurex/HKEX/JPX）。實作前先在 market_params.json 新增 EU_EQUITY。"
)


def fetch_raw(product: str = "OESX", timeout: float = 15.0) -> dict:
    """抓 Eurex 期權鏈。【待實作】"""
    raise NotImplementedError(_NOT_IMPLEMENTED_MSG)


def convert_to_standard_schema(raw: dict, market: str = "EU_EQUITY") -> dict:
    """Eurex 原始回應 -> 本專案標準 input schema（純函數）。【待實作】"""
    raise NotImplementedError(_NOT_IMPLEMENTED_MSG)


def fetch_and_convert(product: str = "OESX", market: str = "EU_EQUITY") -> dict:
    """一步到位。【待實作】"""
    return convert_to_standard_schema(fetch_raw(product), market)
