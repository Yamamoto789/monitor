"""
src/data_sources/taifex.py
--------------------------
臺灣期貨交易所（TAIFEX）的資料源 adapter：把期交所行情資訊網（MIS）的期權快照
轉換成本專案標準 input schema（normalize.py 吃的格式），對應 market = "TW_EQUITY"。

端點（免金鑰）：
- 行情快照：POST https://mis.taifex.com.tw/futures/api/getQuoteList
  期交所官方行情資訊網的後端接口。盤中為即時（或近即時）快照，收盤後回傳
  最近一個交易日的收盤快照。回傳每檔合約的最佳買賣價、成交量、未沖銷部位（OI）。
- 商品清單：POST https://mis.taifex.com.tw/futures/api/getCmdyDDLItemByKind
  可列出全部期權商品（TXO 臺指選、TGO 黃金選、ETF/個股選擇權等）。

職責分離（呼應 CLAUDE.md 的 adapter 規則）：
- fetch_raw()：只負責 HTTP 請求，期交所特定的格式細節全部關在這個檔案裡
- parse_symbol_id() / convert_to_standard_schema()：純函數，不打網路，方便單元測試

TAIFEX 特定格式知識（不可外洩到核心模組）：
- 合約代碼 = 商品代碼(固定3碼) + 履約價(整數) + 月份碼(1碼) + 年份末碼(1碼) + "-O"
  例："TXO31200G6-O" = TXO、履約價31200、G=7月Call、6=2026。
  月份碼 A~L = 1~12 月的 Call；M~X = 1~12 月的 Put（業界通用慣例）。
- 到期日：週選擇權的 DispEName 直接帶日期，如 "TXXF3 (2026/07/17)"；
  月選擇權（DispEName 如 "TXO076" = 2026年07月）依規則取該月第三個星期三。
- 標的價：SymbolID 為 "{商品代碼}-Q" 的彙總列，其 CLastPrice/CRefPrice 即標的指數。
- MIS 不提供 IV 與 greeks：IV 由本 adapter 用 BSM 從報價中值反推（依 CLAUDE.md，
  資料補全是 adapter 的責任）；delta 一律填 null 交給 normalize.py 的 fallback 機制。

已知限制：
- 收盤後抓到的是收盤快照（等同延遲資料）；盤中即為即時。MIS 是官方網站的
  內部接口而非正式對外 API，格式若變動只需要改這個檔案。
- IV 反推假設股息率 q=0（TAIEX 為價格指數，除息季會低估 call IV / 高估 put IV，
  屬樸素假設，後續接正式資料源時以來源 IV 為準）。
- 深度價內、mid 低於內在價值的合約無法反推 IV（無解），直接濾掉。
- ETF/個股選擇權的履約價在代碼中可能含小數位縮放，尚未驗證；目前以指數選擇權
  （TXO/TFO/TEO/TGO）為主要支援對象。

未來擴充接口（已預留、待實作）：
- fetch_time_and_sales()：期交所官方 OpenAPI 的每日選擇權逐筆成交
  （GET https://openapi.taifex.com.tw/v1/OptionsTimeAndSalesData，免金鑰、盤後公佈），
  轉成 classify.py/flow.py 的 enriched trade schema 後即可接通資金流管線。
- 若需要正式的盤中即時源（做市商級別），屆時新增 fetch_raw 的替代實作即可，
  convert_to_standard_schema 與下游完全不用動。
"""

from typing import Any
import calendar
import json
import re
import urllib.request
from data_sources.http_client import urlopen
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from data_sources.iv_inversion import bsm_price, implied_vol  # noqa: F401 (re-export 供測試與下游沿用)
from market_calendar import year_fraction_to_expiry


CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"

MIS_QUOTE_ENDPOINT = "https://mis.taifex.com.tw/futures/api/getQuoteList"
MIS_PRODUCT_LIST_ENDPOINT = "https://mis.taifex.com.tw/futures/api/getCmdyDDLItemByKind"
OPENAPI_TIME_AND_SALES_ENDPOINT = "https://openapi.taifex.com.tw/v1/OptionsTimeAndSalesData"

# 月份碼：A~L = 1~12 月 Call；M~X = 1~12 月 Put
_CALL_CODES = "ABCDEFGHIJKL"
_PUT_CODES = "MNOPQRSTUVWX"

# 合約代碼（去掉固定3碼商品代碼後的部分）："31200G6-O"
_SYMBOL_TAIL_RE = re.compile(r"^(?P<strike>\d+)(?P<code>[A-X])(?P<year>\d)-O$")

# 週選擇權 DispEName 內嵌的到期日："TXXF3 (2026/07/17)"
_EXPIRY_IN_NAME_RE = re.compile(r"\((?P<y>\d{4})/(?P<m>\d{2})/(?P<d>\d{2})\)")

# 月選擇權 DispEName："TXO076" = 商品代碼(3碼) + 月份(2碼) + 年份末碼(1碼)
_MONTHLY_NAME_RE = re.compile(r"^[A-Z0-9]{3}(?P<m>\d{2})(?P<y>\d)$")


def load_data_source_params() -> dict:
    with open(CONFIG_DIR / "data_source_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def load_market_params(market: str) -> dict:
    with open(CONFIG_DIR / "market_params.json", "r", encoding="utf-8") as f:
        return json.load(f)[market]


def fetch_raw(product_id: str = "TXO", timeout: float = 15.0) -> dict:
    """打 MIS 行情接口，回傳該期權商品全部合約的原始快照 dict"""
    payload = json.dumps({
        "MarketType": "0",       # 0 = 日盤
        "SymbolType": "O",       # O = 選擇權
        "KindID": "1",
        "CID": product_id.upper(),
        "ExpireMonth": "",
        "RowSize": "9999",
        "PageNo": "1",
        "SortColumn": "",
        "AscDesc": "A",
    }).encode("utf-8")
    req = urllib.request.Request(
        MIS_QUOTE_ENDPOINT, data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    with urlopen(req, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    if raw.get("RtCode") != "0" or not (raw.get("RtData") or {}).get("QuoteList"):
        raise ValueError(f"TAIFEX MIS 回傳異常 (RtCode={raw.get('RtCode')}, RtMsg={raw.get('RtMsg')})")
    return raw


# ---------------------------------------------------------------------------
# 純函數：代碼解析與到期日推算
# ---------------------------------------------------------------------------

def _resolve_year(year_digit: int, as_of_year: int) -> int:
    """年份末碼 -> 完整年份：取 >= (as_of_year - 1) 的最近一個同末碼年份。
    -1 的餘裕是讓剛過期但仍出現在快照裡的合約能解析成正確年份而非跳到十年後。"""
    year = as_of_year - (as_of_year % 10) + year_digit
    if year < as_of_year - 1:
        year += 10
    return year


def third_wednesday(year: int, month: int) -> date:
    """該月第三個星期三（TAIFEX 月選擇權的到期/最後交易日規則）"""
    first_weekday = calendar.weekday(year, month, 1)  # Mon=0 ... Sun=6
    first_wednesday = 1 + (calendar.WEDNESDAY - first_weekday) % 7
    return date(year, month, first_wednesday + 14)


def parse_symbol_id(symbol_id: str) -> dict:
    """解析合約代碼，回傳 {root, strike, type, month, year_digit}"""
    root, tail = symbol_id[:3], symbol_id[3:]
    match = _SYMBOL_TAIL_RE.match(tail)
    if not match:
        raise ValueError(f"無法解析的 TAIFEX 期權代碼: {symbol_id}")

    code = match.group("code")
    if code in _CALL_CODES:
        option_type, month = "call", _CALL_CODES.index(code) + 1
    else:
        option_type, month = "put", _PUT_CODES.index(code) + 1

    return {
        "root": root,
        "strike": float(match.group("strike")),
        "type": option_type,
        "month": month,
        "year_digit": int(match.group("year")),
    }


def resolve_expiration(disp_name: str, month: int, year_digit: int, as_of_year: int) -> str:
    """由群組顯示名稱 + 代碼月份推到期日（ISO 格式）。
    週選擇權名稱內嵌完整日期，直接採用；月選擇權用第三個星期三規則。"""
    embedded = _EXPIRY_IN_NAME_RE.search(disp_name)
    if embedded:
        return f"{embedded.group('y')}-{embedded.group('m')}-{embedded.group('d')}"

    if _MONTHLY_NAME_RE.match(disp_name):
        year = _resolve_year(year_digit, as_of_year)
        return third_wednesday(year, month).isoformat()

    raise ValueError(f"無法從顯示名稱推斷到期日: {disp_name}")


# ---------------------------------------------------------------------------
# 轉換主流程（IV 反推共用 data_sources/iv_inversion.py，MIS 不提供 IV）
# ---------------------------------------------------------------------------

def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _quote_timestamp(summary_row: dict | None, quote_list: list) -> tuple:
    """取快照時間戳：優先用彙總列的 CDate/CTime，缺 CTime 時以日盤收盤 13:45 代替"""
    cdate = (summary_row or {}).get("CDate") or max(
        (q.get("CDate") or "" for q in quote_list), default="")
    if len(cdate) != 8:
        raise ValueError("TAIFEX MIS 回應缺少可用的日期欄位 CDate")
    as_of_date = f"{cdate[0:4]}-{cdate[4:6]}-{cdate[6:8]}"
    ctime = (summary_row or {}).get("CTime") or ""
    time_part = f"{ctime[0:2]}:{ctime[2:4]}:{ctime[4:6]}" if len(ctime) == 6 else "13:45:00"
    local = datetime.fromisoformat(f"{as_of_date}T{time_part}").replace(
        tzinfo=ZoneInfo("Asia/Taipei")
    )
    timestamp = local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return as_of_date, timestamp


def convert_to_standard_schema(
    raw: dict,
    market: str = "TW_EQUITY",
    max_reasonable_iv: float | None = None,
    skip_zero_bid: bool = True,
) -> dict:
    """
    把 MIS 快照轉成標準 input schema（純函數，不打網路）。
    - skip_zero_bid=True 濾掉 bid<=0 的合約（沒有真實買方報價，理由同 cboe.py）
    - IV 用 BSM 從 (bid+ask)/2 反推；反推無解（深度價內貼內在價值、異常報價）的合約濾掉
    - 超過 max_reasonable_iv 門檻（config/data_source_params.json）視為殘值濾掉
    - 已過期（expiration 早於快照日）的合約一律濾掉
    """
    if max_reasonable_iv is None:
        max_reasonable_iv = load_data_source_params()["taifex"]["max_reasonable_iv"]

    risk_free_rate = load_market_params(market)["risk_free_rate"]

    quote_list = raw["RtData"]["QuoteList"]
    contracts = [q for q in quote_list if q.get("SymbolID", "").endswith("-O")]
    summary_row = next((q for q in quote_list if q.get("SymbolID", "").endswith("-Q")), None)

    if not contracts:
        raise ValueError("TAIFEX MIS 回應中沒有任何期權合約列")

    as_of_date, timestamp = _quote_timestamp(summary_row, contracts)
    as_of_year = int(as_of_date[0:4])

    underlying_price = _to_float(summary_row.get("CLastPrice")) if summary_row else 0.0
    if underlying_price <= 0:
        raise ValueError(
            "MIS CLastPrice 不可用；CRefPrice 是參考／前結算價，不會冒充當前分析價格")

    symbol = (summary_row or {}).get("DispEName") or contracts[0]["SymbolID"][:3]

    options = []
    for row in contracts:
        try:
            parsed = parse_symbol_id(row["SymbolID"])
            expiration = resolve_expiration(
                row.get("DispEName", ""), parsed["month"], parsed["year_digit"], as_of_year)
        except ValueError:
            continue  # 格式無法解析的列直接跳過（防禦性處理）

        if expiration < as_of_date:
            continue

        bid = _to_float(row.get("CBidPrice1")) or _to_float(row.get("CBestBidPrice"))
        ask = _to_float(row.get("CAskPrice1")) or _to_float(row.get("CBestAskPrice"))
        if skip_zero_bid and (bid <= 0 or ask <= 0 or ask < bid):
            continue

        mid = (bid + ask) / 2 if (bid and ask) else (bid or ask)
        time_to_expiry = year_fraction_to_expiry(timestamp, expiration, market)

        iv = implied_vol(mid, underlying_price, parsed["strike"], time_to_expiry,
                         risk_free_rate, parsed["type"])
        if iv is None or iv <= 0 or iv > max_reasonable_iv:
            continue

        options.append({
            "expiration": expiration,
            "strike": parsed["strike"],
            "type": parsed["type"],
            "bid": bid,
            "ask": ask,
            "mid": round(mid, 6),
            "iv": iv,
            "iv_source": "adapter_bsm_inverted",
            "volume": int(_to_float(row.get("CTotalVolume"))),
            "open_interest": int(_to_float(row.get("OpenInterest"))),
            "greeks": {"delta": None},
        })

    return {
        "symbol": symbol,
        "market": market,
        "underlying_price": underlying_price,
        "timestamp": timestamp,
        "options": options,
        "source_metadata": {
            "provider": "TAIFEX MIS",
            "analysis_price": {
                "value": underlying_price,
                "source_field": "summary.CLastPrice",
                "kind": "last_trade_or_close_snapshot",
                "timestamp": timestamp,
                "is_fallback": False,
                "intraday_eligible": True,
                "label": "TAIFEX 最近成交／收盤快照",
            },
            "reference_price": _to_float(summary_row.get("CRefPrice")) if summary_row else None,
            "reference_price_role": "context_only",
        },
    }


def fetch_and_convert(product_id: str = "TXO", market: str = "TW_EQUITY") -> dict:
    """一步到位：抓 MIS 快照 + 轉換成本專案標準 schema"""
    raw = fetch_raw(product_id)
    return convert_to_standard_schema(raw, market)


# ---------------------------------------------------------------------------
# 預留接口（待實作）：官方 OpenAPI 每日逐筆成交 -> flow.py / classify.py
# ---------------------------------------------------------------------------

_TIME_AND_SALES_NOT_IMPLEMENTED = (
    "taifex 逐筆成交接口尚未實作：資料在期交所官方 OpenAPI（免金鑰、盤後公佈全日逐筆）"
    f"{OPENAPI_TIME_AND_SALES_ENDPOINT}，實作時把回應映射成 classify.py/flow.py 的 "
    "enriched trade schema（expiration/strike/type/price/size/timestamp，"
    "bid/ask 需另配報價快照），即可接通資金流管線。"
)


def fetch_time_and_sales(product_id: str = "TXO") -> list:
    """每日選擇權逐筆成交（官方 OpenAPI，盤後）。【待實作，接口已預留】"""
    raise NotImplementedError(_TIME_AND_SALES_NOT_IMPLEMENTED)


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    product = sys.argv[1] if len(sys.argv) > 1 else "TXO"
    standardized = fetch_and_convert(product)
    print(json.dumps(standardized, indent=2, ensure_ascii=False))
