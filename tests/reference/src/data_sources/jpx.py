"""
src/data_sources/jpx.py
-----------------------
日本交易所（JPX/大阪）Nikkei 225 期權 adapter —— **接口已定義，待資料通路確定後實作**。

狀態：STUB。對應 market = "JP_EQUITY"（config/market_params.json 已定義）。

調研結論（2026-07）：
- JPX 沒有免金鑰、可程式化的期權鏈公開 API。官網每日公佈的衍生品統計
  （日經225期權的結算價一覽）為 PDF/頁面形式，且對爬蟲有 403 防護。
- 可行通路：J-Quants API（JPX 官方，需註冊，期權數據在付費檔）、
  JPX Data Cloud（付費）、或 IBKR API（OSE 期權鏈含報價/IV，需帳戶+行情訂閱）。
- 市場優先級提醒：日本個股期權 FY2025 創新高也僅 450 萬張/年，Nikkei 225
  期權遠月/虛值流動性薄；本市場投入產出比在六個市場中最低，故暫緩。

實作時的映射目標（本專案標準 input schema）：
  market            = "JP_EQUITY"
  underlying_price  <- Nikkei 225 指數
  options[].iv      <- J-Quants/IBKR 提供則直接用；否則 iv_inversion 反推
  到期日規則：月約為到期月第二個星期五的前一營業日（SQ 日前日）
"""

_NOT_IMPLEMENTED_MSG = (
    "jpx adapter 尚未實作：JPX 無免金鑰公開期權鏈 API，需 J-Quants（註冊/付費檔）"
    "或 IBKR 行情訂閱。市場流動性與優先級評估見模組 docstring。"
)


def fetch_raw(product: str = "NK225", timeout: float = 15.0) -> dict:
    """抓 Nikkei 225 期權鏈。【待實作】"""
    raise NotImplementedError(_NOT_IMPLEMENTED_MSG)


def convert_to_standard_schema(raw: dict, market: str = "JP_EQUITY") -> dict:
    """JPX 原始回應 -> 本專案標準 input schema（純函數）。【待實作】"""
    raise NotImplementedError(_NOT_IMPLEMENTED_MSG)


def fetch_and_convert(product: str = "NK225", market: str = "JP_EQUITY") -> dict:
    """一步到位。【待實作】"""
    return convert_to_standard_schema(fetch_raw(product), market)
