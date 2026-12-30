"""
src/data_sources/deribit.py
---------------------------
Deribit 公開 API 的資料源 adapter：把 Deribit 回傳的原始 JSON 轉換成本專案標準的
input schema（normalize.py 吃的格式）。

端點（公開、即時、免 API 金鑰）：
- https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency={BTC|ETH}&kind=option
  一次回傳該幣種全部期權合約的即時報價快照（bid/ask/mark_iv/volume/open_interest）
- https://www.deribit.com/api/v2/public/get_index_price?index_name={btc_usd|eth_usd}
  現貨指數價，作為頂層 underlying_price（book summary 裡每張合約的 underlying_price
  是該到期日的合成期貨價，不適合當統一的現貨基準）

對應 market = "CRYPTO"（config/market_params.json）。

職責分離（呼應 CLAUDE.md「不硬編碼任何單一交易所的特定接口邏輯到核心運算模組」）：
- fetch_raw()：只負責 HTTP 請求，回傳 Deribit 原始 dict
- parse_instrument_name() / convert_to_standard_schema()：純函數，不依賴網路，方便單元測試

已知限制與格式細節：
- book summary 端點不含 greeks（Deribit 只在逐合約的 public/ticker 提供 delta，
  全鏈逐張抓要近千次請求，不划算），因此 greeks.delta 一律填 null，
  交給 normalize.py 依 CRYPTO 市場設定用 BSM fallback 計算，delta_source 會標示來源
- bid_price / ask_price / mark_price 以幣本位計價（BTC 期權報價單位是 BTC）。
  metrics/signals 用到價格的地方只有 (ask-bid)/mid 相對價差，量綱不影響結果
- mark_iv 是百分比數值（33.78 代表 33.78%），需除以 100 對齊本專案 0~1 的 iv 慣例
- volume 是 24 小時累計成交量（幣本位、可能是小數），不是美股的當日成交口數；
  跨合約相對比較（signals.py 的正規化邏輯）不受影響
- 深度價外合約 bid 常為 null（無買方報價），與 cboe.py 的 zero-bid 過濾理由相同，預設濾掉
"""

import json
import math
import re
import urllib.request
from data_sources.http_client import urlopen
from datetime import datetime, timezone
from pathlib import Path

from market_calendar import year_fraction_to_expiry

CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"

BOOK_SUMMARY_ENDPOINT = (
    "https://www.deribit.com/api/v2/public/get_book_summary_by_currency"
    "?currency={currency}&kind=option"
)
INDEX_PRICE_ENDPOINT = (
    "https://www.deribit.com/api/v2/public/get_index_price?index_name={index_name}"
)

# Deribit 期權代碼格式，例如 "BTC-31JUL26-70000-C"：
# 幣種 - 到期日(日無前導零+3碼月份縮寫+2碼年) - 履約價(小數點寫成d，如 2d05) - C/P
_INSTRUMENT_RE = re.compile(
    r"^(?P<root>[A-Z0-9_]+)-(?P<day>\d{1,2})(?P<month>[A-Z]{3})(?P<year>\d{2})"
    r"-(?P<strike>\d+(?:d\d+)?)-(?P<type>[CP])$"
)

_MONTHS = {
    "JAN": "01", "FEB": "02", "MAR": "03", "APR": "04", "MAY": "05", "JUN": "06",
    "JUL": "07", "AUG": "08", "SEP": "09", "OCT": "10", "NOV": "11", "DEC": "12",
}


def load_data_source_params() -> dict:
    with open(CONFIG_DIR / "data_source_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _http_get_json(url: str, timeout: float) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_raw(currency: str, timeout: float = 15.0) -> dict:
    """打 Deribit 公開 API，回傳 {"summaries": [...], "index_price": float}"""
    currency = currency.upper()
    book = _http_get_json(BOOK_SUMMARY_ENDPOINT.format(currency=currency), timeout)
    index = _http_get_json(
        INDEX_PRICE_ENDPOINT.format(index_name=f"{currency.lower()}_usd"), timeout
    )
    return {
        "currency": currency,
        "summaries": book["result"],
        "index_price": index["result"]["index_price"],
    }


def parse_instrument_name(instrument_name: str) -> dict:
    """解析 Deribit 期權代碼，回傳 {root, expiration, type, strike}"""
    match = _INSTRUMENT_RE.match(instrument_name)
    if not match:
        raise ValueError(f"無法解析的 Deribit 期權代碼: {instrument_name}")

    month = _MONTHS.get(match.group("month"))
    if month is None:
        raise ValueError(f"無法解析的 Deribit 到期月份: {instrument_name}")

    expiration = f"20{match.group('year')}-{month}-{int(match.group('day')):02d}"
    option_type = "call" if match.group("type") == "C" else "put"
    strike = float(match.group("strike").replace("d", "."))

    return {
        "root": match.group("root"),
        "expiration": expiration,
        "type": option_type,
        "strike": strike,
    }


def _convert_option(summary: dict) -> dict:
    parsed = parse_instrument_name(summary["instrument_name"])
    bid = summary.get("bid_price") or 0.0
    ask = summary.get("ask_price") or 0.0
    mid = (bid + ask) / 2 if (bid or ask) else 0.0

    mark_iv = summary.get("mark_iv")
    iv = (mark_iv / 100.0) if mark_iv is not None else None  # Deribit 回傳百分比數值

    return {
        "expiration": parsed["expiration"],
        "strike": parsed["strike"],
        "type": parsed["type"],
        "bid": bid,
        "ask": ask,
        "mid": round(mid, 8),
        "iv": iv,
        "volume": float(summary.get("volume") or 0.0),
        "open_interest": float(summary.get("open_interest") or 0.0),
        "synthetic_forward_price": (
            float(summary["underlying_price"])
            if isinstance(summary.get("underlying_price"), (int, float))
            and summary["underlying_price"] > 0
            else None
        ),
        "greeks": {"delta": None},  # book summary 不含 greeks，交給 normalize.py fallback
    }


def convert_to_standard_schema(
    raw: dict,
    market: str = "CRYPTO",
    skip_zero_iv: bool = True,
    max_reasonable_iv: float | None = None,
    skip_zero_bid: bool = True,
) -> dict:
    """
    把 fetch_raw() 的回傳轉成本專案 normalize.py 吃的標準 input schema（純函數，不打網路）。
    - skip_zero_iv=True 時濾掉 iv<=0 的合約（無可信隱含波動率的殘值）
    - max_reasonable_iv 為 None 時讀 config/data_source_params.json 的 deribit 門檻；
      加密市場常態 IV 遠高於美股，門檻獨立設定（預設 5.0 = 500%）
    - skip_zero_bid=True 時濾掉無買方報價的合約，理由同 cboe.py：bid=0 時
      (ask-bid)/mid 恆等於 2.0，會讓整批深度價外合約被誤判成流動性異常
    - Deribit 只回傳未到期合約，不需要像 cboe.py 額外做過期過濾
    """
    if max_reasonable_iv is None:
        max_reasonable_iv = load_data_source_params()["deribit"]["max_reasonable_iv"]

    latest_ts_ms = max(
        (s.get("creation_timestamp") or 0) for s in raw["summaries"]
    ) if raw["summaries"] else 0
    if latest_ts_ms:
        ts = datetime.fromtimestamp(latest_ts_ms / 1000.0, tz=timezone.utc)
    else:
        ts = datetime.now(tz=timezone.utc)
    timestamp = ts.strftime("%Y-%m-%dT%H:%M:%SZ")

    options = []
    for summary in raw["summaries"]:
        try:
            opt = _convert_option(summary)
        except ValueError:
            continue  # 代碼格式無法解析的合約直接跳過(防禦性處理)

        if skip_zero_bid and (
            opt["bid"] <= 0 or opt["ask"] <= 0 or opt["ask"] < opt["bid"]
        ):
            continue

        if skip_zero_iv and (opt["iv"] is None or opt["iv"] <= 0):
            continue

        if opt["iv"] is not None and opt["iv"] > max_reasonable_iv:
            continue

        options.append(opt)

    index_price = raw.get("index_price")
    if not isinstance(index_price, (int, float)) or isinstance(index_price, bool) or index_price <= 0:
        raise ValueError("Deribit index price is unavailable; no close-price fallback is allowed")
    for opt in options:
        forward = opt.get("synthetic_forward_price")
        t = year_fraction_to_expiry(timestamp, opt["expiration"], market)
        if forward and t > 0:
            opt["risk_free_rate"] = math.log(forward / index_price) / t
            opt["carry_source"] = "deribit_synthetic_forward"

    return {
        "symbol": raw["currency"],
        "market": market,
        "underlying_price": index_price,
        "timestamp": timestamp,
        "options": options,
        "source_metadata": {
            "provider": "Deribit public index",
            "analysis_price": {
                "value": index_price,
                "source_field": "get_index_price.index_price",
                "kind": "index_quote",
                "timestamp": timestamp,
                "is_fallback": False,
                "intraday_eligible": True,
                "label": "Deribit 現貨指數價",
            },
        },
    }


def fetch_and_convert(currency: str, market: str = "CRYPTO") -> dict:
    """一步到位：抓資料 + 轉換成本專案標準 schema"""
    raw = fetch_raw(currency)
    return convert_to_standard_schema(raw, market)


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    currency = sys.argv[1] if len(sys.argv) > 1 else "BTC"
    standardized = fetch_and_convert(currency)
    print(json.dumps(standardized, indent=2, ensure_ascii=False))
