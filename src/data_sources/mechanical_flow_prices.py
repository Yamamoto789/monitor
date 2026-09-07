"""Public daily-price adapters used by the mechanical-flow monitor."""

from __future__ import annotations

import csv
import io
import json
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone


NASDAQ_URL = "https://api.nasdaq.com/api/quote/{symbol}/historical"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
YAHOO_URL = "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
ETF_SYMBOLS = {
    "SPY", "SPHB", "SPLV", "SOXX", "QQQ", "IWM",
    "XLK", "XLC", "XLY", "XLF", "XLV", "XLP", "XLE", "XLI", "XLU", "XLRE", "XLB",
}


def _number(value):
    try:
        return float(str(value).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def parse_nasdaq_json(payload: str | bytes, symbol: str) -> list[dict]:
    data = json.loads(payload)["data"]
    rows = ((data or {}).get("tradesTable") or {}).get("rows") or []
    output = []
    for raw in rows:
        close = _number(raw.get("close"))
        if not close or close <= 0:
            continue
        day = datetime.strptime(raw["date"], "%m/%d/%Y").date().isoformat()
        output.append({
            "date": day,
            "open": _number(raw.get("open")) or close,
            "high": _number(raw.get("high")) or close,
            "low": _number(raw.get("low")) or close,
            "close": close,
            "volume": _number(raw.get("volume")) or 0,
            "symbol": symbol.upper(),
            "source": "Nasdaq public historical endpoint",
        })
    if not output:
        raise ValueError(f"Nasdaq did not return usable history for {symbol}")
    return sorted(output, key=lambda row: row["date"])[-800:]


def fetch_nasdaq_daily(symbol: str, timeout: int = 20, lookback_days: int = 800) -> list[dict]:
    asset_class = "etf" if symbol.upper() in ETF_SYMBOLS else "stocks"
    start = (datetime.now(timezone.utc).date() - timedelta(days=lookback_days)).isoformat()
    query = urllib.parse.urlencode({"assetclass": asset_class, "fromdate": start, "limit": 5000})
    request = urllib.request.Request(
        NASDAQ_URL.format(symbol=urllib.parse.quote(symbol)) + "?" + query,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return parse_nasdaq_json(response.read(), symbol)


def parse_yahoo_json(payload: str | bytes, symbol: str) -> list[dict]:
    document = json.loads(payload)
    chart = document.get("chart") or {}
    if chart.get("error"):
        raise ValueError((chart["error"] or {}).get("description") or "Yahoo chart error")
    results = chart.get("result") or []
    if not results:
        raise ValueError(f"Yahoo did not return usable history for {symbol}")
    result = results[0]
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    output = []
    for index, timestamp in enumerate(timestamps):
        try:
            close = _number((quote.get("close") or [])[index])
            if close is None or close <= 0:
                continue
            field = lambda name: _number((quote.get(name) or [])[index])  # noqa: E731
            output.append({
                "date": datetime.fromtimestamp(timestamp, tz=timezone.utc).date().isoformat(),
                "open": field("open") or close, "high": field("high") or close,
                "low": field("low") or close, "close": close,
                "volume": field("volume") or 0, "symbol": symbol.upper(),
                "source": "Yahoo public chart fallback",
            })
        except (IndexError, TypeError, ValueError):
            continue
    if not output:
        raise ValueError(f"Yahoo did not return usable history for {symbol}")
    return sorted(output, key=lambda row: row["date"])


def fetch_yahoo_daily(symbol: str, timeout: int = 20) -> list[dict]:
    query = urllib.parse.urlencode({"range": "3y", "interval": "1d",
                                    "includePrePost": "false", "events": "div,splits"})
    request = urllib.request.Request(
        YAHOO_URL.format(symbol=urllib.parse.quote(symbol)) + "?" + query,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return parse_yahoo_json(response.read(), symbol)


def parse_fred_csv(text: str, series_id: str, symbol: str) -> list[dict]:
    output = []
    for raw in csv.DictReader(io.StringIO(text)):
        close = _number(raw.get(series_id))
        if close and close > 0:
            output.append({"date": raw["observation_date"], "open": close, "high": close,
                           "low": close, "close": close, "volume": 0, "symbol": symbol,
                           "source": f"FRED {series_id} public daily series"})
    if not output:
        raise ValueError(f"FRED did not return usable history for {series_id}")
    return sorted(output, key=lambda row: row["date"])


def fetch_fred_daily(series_id: str, symbol: str, timeout: int = 20) -> list[dict]:
    request = urllib.request.Request(
        FRED_URL + "?" + urllib.parse.urlencode({"id": series_id}),
        headers={"User-Agent": "options-intelligence-mechanical-flow/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return parse_fred_csv(response.read().decode("utf-8-sig", errors="replace"), series_id, symbol)


def fetch_daily(symbol: str, timeout: int = 20) -> list[dict]:
    normalized = symbol.upper()
    if normalized in {"SPX", "^SPX"}:
        return fetch_fred_daily("SP500", "SPX", timeout)
    if normalized in {"VIX", "^VIX"}:
        return fetch_fred_daily("VIXCLS", "VIX", timeout)
    try:
        return fetch_yahoo_daily(normalized, min(timeout, 5))
    except Exception as yahoo_error:
        try:
            return fetch_nasdaq_daily(normalized, min(timeout, 5))
        except Exception as nasdaq_error:
            raise RuntimeError(
                f"Both Yahoo and Nasdaq daily history failed for {normalized}: "
                f"Yahoo={yahoo_error}; Nasdaq={nasdaq_error}") from nasdaq_error
