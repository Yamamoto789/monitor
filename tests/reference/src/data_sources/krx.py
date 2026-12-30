"""
src/data_sources/krx.py
-----------------------
韓國交易所（KRX）KOSPI 200 期權 adapter —— **接口已定義，抓取邏輯待通路打通後實作**。

狀態：STUB。對應 market = "KR_EQUITY"（config/market_params.json 已定義）。

調研結論（2026-07 實測）：
- KRX 官方數據入口 data.krx.co.kr 的 EOD 查詢
  （POST /comm/bldAttendant/getJsonData.cmd，bld=dbms/MDC/STAT/standard/MDCSTAT12501，
   prodId=KRDRVOPK2I = KOSPI200 期權；亦有 OTP 檔案下載流程
   /comm/fileDn/GenerateOTP/generate.cmd -> /comm/fileDn/download_csv/download.cmd）
  從非韓國 IP 直接請求回傳 "LOGOUT"——疑似依 IP/session 擋境外程式化存取。
  若部署環境在韓國境內或有韓國出口節點，此免費 EOD 通路值得先重試。
- 替代通路：KOSCOM Open API（https://koscom.gitbook.io/open-api/）需註冊金鑰，
  提供衍生品行情（部分免費配額）；或韓國券商 API（韓投 KIS 等，需開戶）。

實作時的映射目標（本專案標準 input schema）：
  market            = "KR_EQUITY"
  underlying_price  <- KOSPI 200 指數收盤值
  options[].iv      <- KRX EOD 有內含 IV 欄位則直接用；否則用
                       data_sources/iv_inversion.implied_vol 從結算價反推
  options[].greeks.delta <- null（交給 normalize.py fallback）
  到期日規則：月約為到期月第二個星期四

沿用既有模式：fetch_raw()（只管 HTTP）與 convert_to_standard_schema()（純函數）
分開，寫完後在 main.py 的 _fetch_standardized 註冊 source="krx" 即可。
"""

_NOT_IMPLEMENTED_MSG = (
    "krx adapter 尚未實作：data.krx.co.kr 從非韓國 IP 回傳 LOGOUT（擋境外程式化存取），"
    "需要韓國出口節點重試免費 EOD 通路，或註冊 KOSCOM Open API 金鑰。"
    "映射目標與到期日規則見模組 docstring。"
)


def fetch_raw(product: str = "K200", trade_date: str | None = None, timeout: float = 15.0) -> dict:
    """抓 KOSPI200 期權 EOD 行情。【待實作】"""
    raise NotImplementedError(_NOT_IMPLEMENTED_MSG)


def convert_to_standard_schema(raw: dict, market: str = "KR_EQUITY") -> dict:
    """KRX 原始回應 -> 本專案標準 input schema（純函數）。【待實作】"""
    raise NotImplementedError(_NOT_IMPLEMENTED_MSG)


def fetch_and_convert(product: str = "K200", market: str = "KR_EQUITY") -> dict:
    """一步到位。【待實作】"""
    return convert_to_standard_schema(fetch_raw(product), market)
