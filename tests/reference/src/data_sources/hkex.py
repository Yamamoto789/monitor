"""
src/data_sources/hkex.py
------------------------
港交所（HKEX）恒指期權的資料源 adapter：解析 HKEX 官網的每日衍生品市場報告
（免金鑰、盤後公佈的固定寬度文本），轉成本專案標準 input schema，
對應 market = "HK_EQUITY"。

端點（免金鑰，EOD）：
- 期權日報：https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/hsio{yymmdd}.htm
  每個系列的日盤結算價（O.Q.P.）、**IV%（官方提供，不需反推）**、成交量、
  未平倉合約（OI）。這是六個亞太傳統市場裡罕見的「官方免費給 IV」的來源。
- 期貨日報：https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/hsif{yymmdd}.htm
  期權日報不含標的指數收盤值，改取近月恒指期貨結算價作為標的價代理
  （近月基差通常很小，屬樸素假設，docstring 聲明）。

職責分離：
- fetch_raw()：只負責 HTTP。報告為 T 日盤後公佈，抓取時從指定日期往回找
  最多 lookback 天（跳過週末/假日/未出報告的日子）
- parse_series_line() / convert_to_standard_schema()：純函數，不打網路

HKEX 特定格式知識（不可外洩到核心模組）：
- 報告是 <PRE> 固定寬度文本，每行一個系列，三段以 "|" 分隔：
  盤後時段(T-1) | 日盤時段（O.Q.P. 結算、IV%、量） | 合併統計（高低/量/OI/OI變動）
- 系列行開頭格式："JUL-26  16000 C  ..."（月份-年 履約價 C/P）
- 月約到期日 = 該月倒數第二個「營業日」；此處用倒數第二個平日近似
  （未扣港股假期，誤差一天以內，對日級訊號影響可忽略，docstring 聲明）
- IV% 為整數百分比（20 = 20%）；未成交且無市場報價的深度系列 IV=0，
  代表「無可信 IV」而非波動率為 0，一律濾掉（同 cboe 的 zero-iv 過濾）

已知限制：
- EOD 資料（收盤後公佈），無盤中頻率；適合每日 --snapshot 累積後跑 --diff
- 報告無 bid/ask，bid/ask 欄位以結算價填充（spread=0），signals.py 的
  流動性分項對本源恆為零貢獻，不影響其他分項
- 只做恒指月約（hsio）；週約（hsiwo）、小型恒指（mhio）、科指（htio）與
  個股期權（dqe 系列報告）格式相同，之後要擴充時傳不同報告代碼即可
- 即時/盤中數據需 HKEX OMD 授權數據商或 IBKR 訂閱，屆時新增 fetch_raw
  替代實作，轉換層與下游不動
"""

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import re
import urllib.error
import urllib.request
from data_sources.http_client import urlopen
from datetime import date, timedelta
from pathlib import Path


CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"

REPORT_ENDPOINT = "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/{report}{yymmdd}.htm"

_MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
           "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}

# 系列行："JUL-26  16000 C        0 ... | ... | ..."
_SERIES_LINE_RE = re.compile(
    r"^(?P<mon>[A-Z]{3})-(?P<yy>\d{2})\s+(?P<strike>[\d,]+)\s+(?P<cp>[CP])\s")

# 期貨日報數據行："JUL-26   23,975  24,092 ... | ... 24,158  +181 | ..."
_FUTURES_LINE_RE = re.compile(r"^(?P<mon>[A-Z]{3})-(?P<yy>\d{2})\s")


def load_data_source_params() -> dict:
    with open(CONFIG_DIR / "data_source_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _http_get_text(url: str, timeout: float) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("iso-8859-1", errors="replace")


def fetch_raw(symbol: str = "HSI", as_of: date | None = None,
              lookback_days: int = 8, timeout: float = 20.0) -> dict:
    """抓最近一個交易日的期權日報 + 期貨日報（往回找跳過週末/假日）"""
    report_map = {"HSI": ("hsio", "hsif")}  # 之後擴充：MHI/HTI/個股期權報告代碼
    if symbol.upper() not in report_map:
        raise ValueError(f"hkex adapter 目前只支援 {sorted(report_map)}，收到: {symbol}")
    option_report, futures_report = report_map[symbol.upper()]

    day = as_of or date.today()
    last_error = None
    for _ in range(lookback_days):
        yymmdd = day.strftime("%y%m%d")
        try:
            options_text = _http_get_text(
                REPORT_ENDPOINT.format(report=option_report, yymmdd=yymmdd), timeout)
            if "DAILY MARKET REPORT" in options_text:
                futures_text = _http_get_text(
                    REPORT_ENDPOINT.format(report=futures_report, yymmdd=yymmdd), timeout)
                return {
                    "symbol": symbol.upper(),
                    "report_date": day.isoformat(),
                    "options_report": options_text,
                    "futures_report": futures_text,
                }
        except urllib.error.HTTPError as exc:  # 404 = 該日無報告（週末/假日）
            last_error = exc
        day -= timedelta(days=1)

    raise ValueError(f"往回 {lookback_days} 天都抓不到 HKEX 日報（最後錯誤: {last_error}）")


# ---------------------------------------------------------------------------
# 純函數：行解析與到期日推算
# ---------------------------------------------------------------------------

def _num(token: str) -> float:
    return float(token.replace(",", "").replace("+", ""))


def second_last_weekday(year: int, month: int) -> date:
    """該月倒數第二個平日（HSI 期權到期日的近似規則，未扣港股假期）"""
    if month == 12:
        day = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        day = date(year, month + 1, 1) - timedelta(days=1)
    weekdays_found = 0
    while True:
        if day.weekday() < 5:
            weekdays_found += 1
            if weekdays_found == 2:
                return day
        day -= timedelta(days=1)


def parse_series_line(line: str) -> dict | None:
    """解析期權日報的單一系列行，回傳 dict；非系列行回傳 None。
    欄位取日盤時段的 O.Q.P./IV%/量與合併段的 OI。"""
    match = _SERIES_LINE_RE.match(line)
    if not match:
        return None

    sections = line.split("|")
    if len(sections) != 3:
        return None

    day_tokens = sections[1].split()
    combined_tokens = sections[2].split()
    # 日盤段：open high low O.Q.P.close O.Q.P.change IV% volume（7 欄）
    # 合併段：contract_high contract_low volume OI change_in_OI（5 欄）
    if len(day_tokens) != 7 or len(combined_tokens) != 5:
        return None

    return {
        "month": _MONTHS[match.group("mon")],
        "year": 2000 + int(match.group("yy")),
        "strike": _num(match.group("strike")),
        "type": "call" if match.group("cp") == "C" else "put",
        "settlement": _num(day_tokens[3]),
        "iv": _num(day_tokens[5]) / 100.0,  # 官方 IV%，整數百分比
        "volume": int(_num(day_tokens[6])),
        "open_interest": int(_num(combined_tokens[3])),
    }


def parse_front_settlement(futures_report: str) -> float:
    """從期貨日報取近月合約的結算價（標的指數的樸素代理，近月基差通常很小）"""
    for line in futures_report.splitlines():
        if not _FUTURES_LINE_RE.match(line):
            continue
        sections = line.split("|")
        if len(sections) != 3:
            continue
        day_tokens = sections[1].split()
        # 日盤段：open high low volume settlement change（6 欄），行序近月在前
        if len(day_tokens) == 6:
            settlement = _num(day_tokens[4])
            if settlement > 0:
                return settlement
    raise ValueError("HKEX 期貨日報裡找不到可用的近月結算價")


def convert_to_standard_schema(
    raw: dict,
    market: str = "HK_EQUITY",
    max_reasonable_iv: float | None = None,
) -> dict:
    """
    把日報文本轉成標準 input schema（純函數，不打網路）。
    - IV=0（無可信官方 IV 的深度/無報價系列）一律濾掉，理由同 cboe 的 zero-iv 過濾
    - volume=0 且 OI=0 的佔位系列（報告為完整履約價網格，多數行全零）濾掉
    - 已過期（expiration 早於報告日）的系列濾掉
    - 無 bid/ask，以結算價填充（spread=0），docstring 已聲明對 signals 的影響
    """
    if max_reasonable_iv is None:
        max_reasonable_iv = load_data_source_params()["hkex"]["max_reasonable_iv"]

    as_of_date = raw["report_date"]
    underlying_price = parse_front_settlement(raw["futures_report"])

    options = []
    for line in raw["options_report"].splitlines():
        series = parse_series_line(line)
        if series is None:
            continue

        if series["volume"] == 0 and series["open_interest"] == 0:
            continue
        if series["iv"] <= 0 or series["iv"] > max_reasonable_iv:
            continue

        expiration = second_last_weekday(series["year"], series["month"]).isoformat()
        if expiration < as_of_date:
            continue

        settlement = series["settlement"]
        options.append({
            "expiration": expiration,
            "strike": series["strike"],
            "type": series["type"],
            "bid": settlement,
            "ask": settlement,
            "mid": settlement,
            "iv": series["iv"],
            "iv_source": "exchange_daily_report",
            "volume": series["volume"],
            "open_interest": series["open_interest"],
            "greeks": {"delta": None},
        })

    local_close = datetime.fromisoformat(f"{as_of_date}T16:15:00").replace(
        tzinfo=ZoneInfo("Asia/Hong_Kong")
    )
    timestamp = local_close.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "symbol": raw["symbol"],
        "market": market,
        "underlying_price": underlying_price,
        "timestamp": timestamp,  # 日盤收盤時刻（近似標記，日級精度足夠）
        "options": options,
        "source_metadata": {
            "provider": "HKEX daily derivatives report",
            "analysis_price": {
                "value": underlying_price,
                "source_field": "front_month_futures.settlement",
                "kind": "settlement_proxy",
                "timestamp": timestamp,
                "is_fallback": False,
                "intraday_eligible": False,
                "label": "近月期貨結算價代理",
            },
        },
    }


def fetch_and_convert(symbol: str = "HSI", market: str = "HK_EQUITY") -> dict:
    """一步到位：抓最近交易日的日報 + 轉換成本專案標準 schema"""
    raw = fetch_raw(symbol)
    return convert_to_standard_schema(raw, market)


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    symbol = sys.argv[1] if len(sys.argv) > 1 else "HSI"
    standardized = fetch_and_convert(symbol)
    print(json.dumps(standardized, indent=2, ensure_ascii=False))
