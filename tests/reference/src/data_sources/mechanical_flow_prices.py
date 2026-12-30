"""Public daily-price adapters used by the mechanical-flow monitor."""

from __future__ import annotations

import csv
import io
import json
import math
import urllib.parse
import urllib.request
from data_sources.http_client import urlopen
from market_types import DailyBar
from datetime import datetime, timedelta, timezone


NASDAQ_URL = "https://api.nasdaq.com/api/quote/{symbol}/historical"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
YAHOO_URL = "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
ETF_SYMBOLS = {
    "SPY",
    "SPHB",
    "SPLV",
    "SOXX",
    "QQQ",
    "IWM",
    "XLK",
    "XLC",
    "XLY",
    "XLF",
    "XLV",
    "XLP",
    "XLE",
    "XLI",
    "XLU",
    "XLRE",
    "XLB",
}


def _number(value: object) -> float | None:
    try:
        number = float(str(value).replace("$", "").replace(",", "").strip())
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def parse_nasdaq_json(payload: str | bytes, symbol: str) -> list[DailyBar]:
    data = json.loads(payload)["data"]
    rows = ((data or {}).get("tradesTable") or {}).get("rows") or []
    output: list[DailyBar] = []
    for raw in rows:
        close = _number(raw.get("close"))
        if not close or close <= 0:
            continue
        day = datetime.strptime(raw["date"], "%m/%d/%Y").date().isoformat()
        output.append(
            {
                "date": day,
                "open": _number(raw.get("open")) or close,
                "high": _number(raw.get("high")) or close,
                "low": _number(raw.get("low")) or close,
                "close": close,
                "volume": _number(raw.get("volume")) or 0,
                "symbol": symbol.upper(),
                "source": "Nasdaq public historical endpoint",
            }
        )
    if not output:
        raise ValueError(f"Nasdaq did not return usable history for {symbol}")
    return sorted(output, key=lambda row: row["date"])[-800:]


def fetch_nasdaq_daily(symbol: str, timeout: int = 20, lookback_days: int = 800) -> list[DailyBar]:
    asset_class = "etf" if symbol.upper() in ETF_SYMBOLS else "stocks"
    start = (datetime.now(timezone.utc).date() - timedelta(days=lookback_days)).isoformat()
    query = urllib.parse.urlencode({"assetclass": asset_class, "fromdate": start, "limit": 5000})
    request = urllib.request.Request(
        NASDAQ_URL.format(symbol=urllib.parse.quote(symbol)) + "?" + query,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
    )
    with urlopen(request, timeout=timeout) as response:
        return parse_nasdaq_json(response.read(), symbol)


def parse_yahoo_json(payload: str | bytes, symbol: str) -> list[DailyBar]:
    document = json.loads(payload)
    chart = document.get("chart") or {}
    if chart.get("error"):
        raise ValueError((chart["error"] or {}).get("description") or "Yahoo chart error")
    results = chart.get("result") or []
    if not results:
        raise ValueError(f"Yahoo did not return usable history for {symbol}")
    result = results[0]
    returned = (result.get("meta") or {}).get("symbol")
    if returned and returned.upper() != symbol.upper():
        raise ValueError(f"Yahoo returned {returned} for {symbol}")
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    output: list[DailyBar] = []
    for index, timestamp in enumerate(timestamps):
        try:
            close = _number((quote.get("close") or [])[index])
            if close is None or close <= 0:
                continue
            field = lambda name: _number((quote.get(name) or [])[index])  # noqa: E731
            output.append(
                {
                    "date": datetime.fromtimestamp(timestamp, tz=timezone.utc).date().isoformat(),
                    "open": field("open") or close,
                    "high": field("high") or close,
                    "low": field("low") or close,
                    "close": close,
                    "volume": field("volume") or 0,
                    "symbol": symbol.upper(),
                    "source": "Yahoo public daily chart",
                }
            )
        except (IndexError, TypeError, ValueError):
            continue
    if not output:
        raise ValueError(f"Yahoo did not return usable history for {symbol}")
    return sorted(output, key=lambda row: row["date"])


def fetch_yahoo_daily(symbol: str, timeout: int = 20) -> list[DailyBar]:
    query = urllib.parse.urlencode(
        {"range": "3y", "interval": "1d", "includePrePost": "false", "events": "div,splits"}
    )
    request = urllib.request.Request(
        YAHOO_URL.format(symbol=urllib.parse.quote(symbol)) + "?" + query,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
    )
    with urlopen(request, timeout=timeout) as response:
        return parse_yahoo_json(response.read(), symbol)


def parse_fred_csv(text: str, series_id: str, symbol: str) -> list[DailyBar]:
    output: list[DailyBar] = []
    for raw in csv.DictReader(io.StringIO(text)):
        close = _number(raw.get(series_id))
        if close and close > 0:
            output.append(
                {
                    "date": raw["observation_date"],
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 0,
                    "symbol": symbol,
                    "source": f"FRED {series_id} public daily series",
                }
            )
    if not output:
        raise ValueError(f"FRED did not return usable history for {series_id}")
    return sorted(output, key=lambda row: row["date"])


def fetch_fred_daily(series_id: str, symbol: str, timeout: int = 20) -> list[DailyBar]:
    request = urllib.request.Request(
        FRED_URL + "?" + urllib.parse.urlencode({"id": series_id}),
        headers={"User-Agent": "options-intelligence-mechanical-flow/1.0"},
    )
    with urlopen(request, timeout=timeout) as response:
        return parse_fred_csv(response.read().decode("utf-8-sig", errors="replace"), series_id, symbol)


INDEX_FEEDS = {"SPX": ("SP500", "^GSPC"), "VIX": ("VIXCLS", "^VIX")}


def fetch_daily(symbol: str, timeout: int = 20) -> list[DailyBar]:
    """Keep a single provider per history, retain provenance and exclude unfinished sessions."""
    from market_calendar import last_completed_us_session

    cutoff = last_completed_us_session().isoformat()
    key = symbol.upper()
    if key in {"^SPX", "^VIX"}:
        key = key[1:]
    rows = _index_history(key, timeout, cutoff) if key in INDEX_FEEDS else _security_history(key, timeout)
    completed = {row["date"]: row for row in rows if row["date"] <= cutoff}
    if not completed:
        raise ValueError(f"{symbol} has no completed daily bars")
    return [completed[day] for day in sorted(completed)]


def _index_history(symbol: str, timeout: int, cutoff: str) -> list[DailyBar]:
    series, ticker = INDEX_FEEDS[symbol]
    primary = []
    try:
        primary = fetch_fred_daily(series, symbol, timeout)
        if any(row["date"] == cutoff for row in primary):
            return primary
        reason = f"missing completed session {cutoff}"
    except (OSError, ValueError, KeyError) as exc:
        reason = str(exc)
    try:
        backup = fetch_yahoo_daily(ticker, min(timeout, 8))
    except (OSError, ValueError, KeyError) as exc:
        if primary:
            return primary
        raise RuntimeError(f"{symbol} unavailable: FRED={reason}; Yahoo={exc}") from exc
    primary_day = max((row["date"] for row in primary if row["date"] <= cutoff), default="")
    backup_day = max((row["date"] for row in backup if row["date"] <= cutoff), default="")
    if primary_day >= backup_day:
        return primary
    for row in backup:
        row["symbol"] = symbol
        row["source"] = f"Yahoo {ticker} (FRED {series} fallback)"
    return backup


def _security_history(normalized: str, timeout: int) -> list[DailyBar]:
    try:
        ticker = {"BRK.B": "BRK-B", "BRK.A": "BRK-A"}.get(normalized, normalized)
        history = fetch_yahoo_daily(ticker, min(timeout, 5))
        if ticker != normalized:
            for row in history:
                row["symbol"] = normalized
                row["source"] = f"Yahoo {ticker} public daily chart"
        return history
    except (OSError, ValueError, KeyError) as yahoo_error:
        try:
            return fetch_nasdaq_daily(normalized, min(timeout, 5))
        except (OSError, ValueError, KeyError) as nasdaq_error:
            raise RuntimeError(
                f"Both Yahoo and Nasdaq daily history failed for {normalized}: "
                f"Yahoo={yahoo_error}; Nasdaq={nasdaq_error}"
            ) from nasdaq_error
