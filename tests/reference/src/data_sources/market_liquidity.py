"""Public liquidity enrichments for OKX and Deribit hedge instruments.

These endpoints measure the tradable delta-one market, not the option book.  All
parsers are pure and independently testable; network failures are handled by the
caller as optional enrichment failures.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from data_sources.http_client import urlopen
from datetime import datetime, timedelta, timezone

from liquidity import average_daily_dollar_volume, order_book_depth_within_band


OKX_CANDLES = "https://www.okx.com/api/v5/market/history-candles"
OKX_BOOK = "https://www.okx.com/api/v5/market/books-full"
DERIBIT_CHART = "https://www.deribit.com/api/v2/public/get_tradingview_chart_data"
DERIBIT_BOOK = "https://www.deribit.com/api/v2/public/get_order_book"


def _http_get_json(url: str, timeout: float) -> dict:
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _iso_timestamp(milliseconds: float) -> str:
    return datetime.fromtimestamp(
        int(milliseconds) / 1000, tz=timezone.utc
    ).isoformat().replace("+00:00", "Z")


def parse_okx_market_liquidity(
    candles_payload: dict,
    book_payload: dict,
    symbol: str,
    as_of_timestamp: str,
) -> dict:
    if str(candles_payload.get("code", "0")) != "0" or str(book_payload.get("code", "0")) != "0":
        raise ValueError("OKX liquidity endpoint returned an error")
    instrument = f"{str(symbol).upper()}-USDT"
    candles = []
    for row in candles_payload.get("data") or []:
        if not isinstance(row, list) or len(row) < 9:
            continue
        try:
            opened, high, low, closed = (float(value) for value in row[1:5])
            base_volume, quote_volume = float(row[5]), float(row[7])
        except (TypeError, ValueError):
            continue
        candles.append({
            "timestamp": _iso_timestamp(row[0]),
            "open": opened, "high": high, "low": low, "close": closed,
            "volume": base_volume, "quote_volume": quote_volume,
            "partial": str(row[8]) != "1",
        })
    history = {
        "interval": "1d", "timezone": "UTC", "source": "okx_spot_candles",
        "source_label": f"OKX {instrument} 官方現貨成交 K 線", "candles": candles,
    }
    adv = average_daily_dollar_volume(history, as_of_timestamp)

    books = book_payload.get("data") or []
    if not books:
        raise ValueError("OKX order book is empty")
    book = books[0]
    depth = order_book_depth_within_band(
        book.get("bids") or [], book.get("asks") or [], quantity_unit="base")
    captured_at = _iso_timestamp(book.get("ts")) if book.get("ts") else None
    return {
        "status": "available" if adv.get("status") == "available" or depth.get("status") == "available" else "partial",
        "hedge_instrument": instrument,
        "hedge_instrument_kind": "spot_hedge",
        "hedge_instrument_is_proxy": True,
        "quote_currency": "USDT",
        "usd_notional_basis": "USDT quote notional treated as USD-equivalent",
        "average_daily_dollar_volume_20d": adv.get("average_daily_dollar_volume_20d"),
        "adv_metadata": adv,
        **{key: value for key, value in depth.items() if key not in {"status"}},
        "order_book_status": depth.get("status"),
        "order_book_source": "OKX public full order book",
        "order_book_captured_at": captured_at,
    }


def fetch_okx_market_liquidity(symbol: str, as_of_timestamp: str, timeout: float = 10.0) -> dict:
    instrument = f"{str(symbol).upper()}-USDT"
    candle_query = urllib.parse.urlencode({"instId": instrument, "bar": "1Dutc", "limit": "40"})
    book_query = urllib.parse.urlencode({"instId": instrument, "sz": "5000"})
    candles = _http_get_json(f"{OKX_CANDLES}?{candle_query}", timeout)
    book = _http_get_json(f"{OKX_BOOK}?{book_query}", timeout)
    return parse_okx_market_liquidity(candles, book, symbol, as_of_timestamp)


def parse_deribit_market_liquidity(
    chart_payload: dict,
    book_payload: dict,
    symbol: str,
    as_of_timestamp: str,
) -> dict:
    if chart_payload.get("error") or book_payload.get("error"):
        raise ValueError("Deribit liquidity endpoint returned an error")
    instrument = f"{str(symbol).upper()}-PERPETUAL"
    chart = chart_payload.get("result") or {}
    arrays = {key: chart.get(key) or [] for key in (
        "ticks", "open", "high", "low", "close", "volume", "cost")}
    candles = []
    for index, timestamp in enumerate(arrays["ticks"]):
        try:
            opened, high, low, closed = (
                float(arrays[key][index]) for key in ("open", "high", "low", "close"))
            base_volume = float(arrays["volume"][index])
            quote_volume = float(arrays["cost"][index])
        except (IndexError, TypeError, ValueError):
            continue
        candles.append({
            "timestamp": _iso_timestamp(timestamp),
            "open": opened, "high": high, "low": low, "close": closed,
            "volume": base_volume, "quote_volume": quote_volume, "partial": False,
        })
    history = {
        "interval": "1d", "timezone": "UTC", "source": "deribit_perpetual_candles",
        "source_label": f"Deribit {instrument} 官方永續合約成交 K 線", "candles": candles,
    }
    adv = average_daily_dollar_volume(history, as_of_timestamp)

    book = book_payload.get("result") or {}
    depth = order_book_depth_within_band(
        book.get("bids") or [], book.get("asks") or [], quantity_unit="quote")
    captured_at = _iso_timestamp(book["timestamp"]) if book.get("timestamp") else None
    return {
        "status": "available" if adv.get("status") == "available" or depth.get("status") == "available" else "partial",
        "hedge_instrument": instrument,
        "hedge_instrument_kind": "perpetual_hedge",
        "hedge_instrument_is_proxy": True,
        "quote_currency": "USD",
        "usd_notional_basis": "exchange-reported USD cost and contract amount",
        "average_daily_dollar_volume_20d": adv.get("average_daily_dollar_volume_20d"),
        "adv_metadata": adv,
        **{key: value for key, value in depth.items() if key not in {"status"}},
        "order_book_status": depth.get("status"),
        "order_book_source": "Deribit public perpetual order book",
        "order_book_captured_at": captured_at,
    }


def fetch_deribit_market_liquidity(symbol: str, as_of_timestamp: str, timeout: float = 10.0) -> dict:
    instrument = f"{str(symbol).upper()}-PERPETUAL"
    end = datetime.now(tz=timezone.utc)
    start = end - timedelta(days=40)
    chart_query = urllib.parse.urlencode({
        "instrument_name": instrument,
        "start_timestamp": str(int(start.timestamp() * 1000)),
        "end_timestamp": str(int(end.timestamp() * 1000)),
        "resolution": "1D",
    })
    book_query = urllib.parse.urlencode({"instrument_name": instrument, "depth": "10000"})
    chart = _http_get_json(f"{DERIBIT_CHART}?{chart_query}", timeout)
    book = _http_get_json(f"{DERIBIT_BOOK}?{book_query}", timeout)
    return parse_deribit_market_liquidity(chart, book, symbol, as_of_timestamp)
