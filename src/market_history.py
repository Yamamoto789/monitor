"""Provider-scoped OHLC history for the dashboard market review chart.

The option-chain analysis price remains independent from this series.  History
is fetched through a dedicated contract so a daily close or chart bar can never
silently replace the current analysis anchor.
"""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from data_sources.http_client import urlopen
from datetime import tzinfo, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


TIMEFRAMES = {
    "4h": {
        "range": "3mo", "provider_interval": "1h", "interval": "4h",
        "lookback_label": "約 3 個月", "max_candles": 140,
    },
    "1d": {
        "range": "6mo", "provider_interval": "1d", "interval": "1d",
        "lookback_label": "約 6 個月", "max_candles": 140,
    },
    "1w": {
        "range": "2y", "provider_interval": "1wk", "interval": "1w",
        "lookback_label": "約 2 年", "max_candles": 120,
    },
}

YAHOO_CHART_ENDPOINT = "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
OKX_INDEX_CANDLES_ENDPOINT = "https://www.okx.com/api/v5/market/history-index-candles"
DERIBIT_CHART_ENDPOINT = (
    "https://www.deribit.com/api/v2/public/get_tradingview_chart_data"
)
_YAHOO_INDEX_SYMBOLS = {
    "SPX": "^SPX", "SPXW": "^SPX", "NDX": "^NDX", "RUT": "^RUT",
    "VIX": "^VIX", "OEX": "^OEX",
}
_OKX_BARS = {"4h": "4H", "1d": "1Dutc", "1w": "1Wutc"}
_CRYPTO_LOOKBACK_LABELS = {
    "4h": "約 23 日", "1d": "約 4.5 個月", "1w": "約 2.3 年",
}
_REALIZED_RETURN_WINDOWS = {"CRYPTO": 30}


def timeframe_config(timeframe: str) -> dict:
    key = str(timeframe or "1d").lower()
    if key not in TIMEFRAMES:
        raise ValueError("timeframe 必須是 4h、1d 或 1w")
    return {"timeframe": key, **TIMEFRAMES[key]}


def realized_close_context(
    history: dict,
    market: str,
    as_of_timestamp: str,
    *,
    include_as_of_date: bool = False,
    return_window: int | None = None,
) -> tuple[list[float], dict]:
    """Extract completed daily closes and auditable RV-window metadata.

    A current local-date bar is excluded while its session is active.  These
    closes are context inputs only and must never replace the independently
    validated analysis price.
    """
    if history.get("interval") != "1d":
        raise ValueError("realized volatility requires 1d market history")
    try:
        as_of = datetime.fromisoformat(str(as_of_timestamp).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid realized-volatility as-of timestamp") from exc
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    market_timezone: tzinfo
    try:
        market_timezone = ZoneInfo(str(history.get("timezone") or "UTC"))
    except (ZoneInfoNotFoundError, ValueError):
        market_timezone = timezone.utc
    as_of_date = as_of.astimezone(market_timezone).date()
    target_returns = int(return_window or _REALIZED_RETURN_WINDOWS.get(market, 20))
    if target_returns < 2:
        raise ValueError("realized-volatility return window must be at least 2")

    completed = []
    excluded_partial = 0
    excluded_current_date = 0
    for candle in sorted(
        history.get("candles") or [], key=lambda row: str(row.get("timestamp") or "")
    ):
        close = candle.get("close")
        if (
            not isinstance(close, (int, float)) or isinstance(close, bool)
            or not math.isfinite(close) or close <= 0
        ):
            continue
        if candle.get("partial") is True:
            excluded_partial += 1
            continue
        try:
            instant = datetime.fromisoformat(str(candle.get("timestamp")).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        candle_date = instant.astimezone(market_timezone).date()
        if candle_date > as_of_date or (
            candle_date == as_of_date and not include_as_of_date
        ):
            excluded_current_date += 1
            continue
        completed.append((instant, float(close)))

    selected = completed[-(target_returns + 1):]
    closes = [close for _instant, close in selected]
    periods_per_year = 365 if market == "CRYPTO" else 252
    metadata = {
        "status": "available" if len(closes) >= 3 else "insufficient_history",
        "source": history.get("source"),
        "source_label": history.get("source_label") or history.get("source"),
        "interval": "1d",
        "timezone": str(history.get("timezone") or "UTC"),
        "target_return_window": target_returns,
        "return_count": max(0, len(closes) - 1),
        "observations": len(closes),
        "periods_per_year": periods_per_year,
        "annualization": f"sqrt({periods_per_year})",
        "as_of": selected[-1][0].isoformat().replace("+00:00", "Z") if selected else None,
        "analysis_timestamp": as_of.isoformat().replace("+00:00", "Z"),
        "excluded_partial_bars": excluded_partial,
        "excluded_current_date_bars": excluded_current_date,
        "analysis_price_isolated": True,
    }
    return closes, metadata


def yahoo_symbol(symbol: str) -> str:
    root = str(symbol).strip().upper().lstrip("_^")
    return _YAHOO_INDEX_SYMBOLS.get(root, root)


def _iso_timestamp(value: int | float) -> str:
    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _aggregate_four_hour(candles: list[dict], timezone_name: str) -> list[dict]:
    """Build exchange-session 4H candles from Yahoo's regular-session 1H bars."""
    exchange_timezone: tzinfo
    try:
        exchange_timezone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        exchange_timezone = timezone.utc
    sessions: dict[str, list[dict]] = {}
    for candle in candles:
        instant = datetime.fromisoformat(candle["timestamp"].replace("Z", "+00:00"))
        session_key = instant.astimezone(exchange_timezone).date().isoformat()
        sessions.setdefault(session_key, []).append(candle)
    aggregated = []
    for session in sessions.values():
        session.sort(key=lambda row: row["timestamp"])
        for offset in range(0, len(session), 4):
            chunk = session[offset:offset + 4]
            volumes = [row["volume"] for row in chunk if row["volume"] is not None]
            aggregated.append({
                "timestamp": chunk[0]["timestamp"],
                "open": chunk[0]["open"],
                "high": max(row["high"] for row in chunk),
                "low": min(row["low"] for row in chunk),
                "close": chunk[-1]["close"],
                "volume": sum(volumes) if volumes else None,
                "partial": len(chunk) < 4,
            })
    return aggregated


def _aggregate_continuous(candles: list[dict], timeframe: str) -> list[dict]:
    """Aggregate a 24/7 hourly/daily series into UTC 4H or calendar-week bars."""
    groups: dict[str | int, list[dict]] = {}
    expected = 4 if timeframe == "4h" else 7
    for candle in candles:
        instant = datetime.fromisoformat(candle["timestamp"].replace("Z", "+00:00"))
        if timeframe == "4h":
            key: str | int = int(instant.timestamp()) // (4 * 3600)
        elif timeframe == "1w":
            key = (instant.date() - timedelta(days=instant.weekday())).isoformat()
        else:
            raise ValueError("continuous aggregation only supports 4h or 1w")
        groups.setdefault(key, []).append(candle)
    aggregated = []
    for group in groups.values():
        group.sort(key=lambda row: row["timestamp"])
        volumes = [row["volume"] for row in group if row.get("volume") is not None]
        aggregated.append({
            "timestamp": group[0]["timestamp"],
            "open": group[0]["open"],
            "high": max(row["high"] for row in group),
            "low": min(row["low"] for row in group),
            "close": group[-1]["close"],
            "volume": round(sum(volumes), 8) if volumes else None,
            "partial": len(group) < expected or any(row.get("partial", False) for row in group),
        })
    return aggregated


def _valid_ohlc(opened: float, high: float, low: float, closed: float) -> bool:
    values = (opened, high, low, closed)
    return (
        all(isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0 for value in values)
        and high >= max(opened, closed)
        and low <= min(opened, closed)
        and high >= low
    )


def parse_yahoo_chart(payload: dict, symbol: str, timeframe: str) -> dict:
    """Convert Yahoo chart JSON into the dashboard's provider-neutral candle schema."""
    config = timeframe_config(timeframe)
    chart = payload.get("chart") or {}
    if chart.get("error"):
        description = (chart["error"] or {}).get("description") or "unknown chart error"
        raise ValueError(f"行情走勢資料不可用：{description}")
    results = chart.get("result") or []
    if not results:
        raise ValueError("行情走勢資料不可用：上游沒有回傳 K 線")
    result = results[0]
    timestamps = result.get("timestamp") or []
    quotes = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    fields = {name: quotes.get(name) or [] for name in ("open", "high", "low", "close", "volume")}
    candles: list[dict] = []
    for index, raw_timestamp in enumerate(timestamps):
        values = {
            name: series[index] if index < len(series) else None
            for name, series in fields.items()
        }
        o, h, low, c = (values[name] for name in ("open", "high", "low", "close"))
        if o is None or h is None or low is None or c is None or not _valid_ohlc(o, h, low, c):
            continue
        volume = values["volume"]
        candles.append({
            "timestamp": _iso_timestamp(raw_timestamp),
            "open": round(float(o), 8),
            "high": round(float(h), 8),
            "low": round(float(low), 8),
            "close": round(float(c), 8),
            "volume": int(volume) if isinstance(volume, (int, float)) and volume >= 0 else None,
            "partial": False,
        })
    if not candles:
        raise ValueError("行情走勢資料不可用：沒有完整 OHLC K 線")
    meta = result.get("meta") or {}
    timezone_name = meta.get("exchangeTimezoneName") or "UTC"
    if config["timeframe"] == "1d" and candles:
        regular_market_time = meta.get("regularMarketTime")
        regular_end = ((meta.get("currentTradingPeriod") or {}).get("regular") or {}).get("end")
        if isinstance(regular_market_time, (int, float)) and isinstance(regular_end, (int, float)):
            candles[-1]["partial"] = regular_market_time < regular_end
    if config["timeframe"] == "4h":
        candles = _aggregate_four_hour(candles, timezone_name)
    candles = candles[-config["max_candles"]:]
    return {
        "status": "available",
        "symbol": str(symbol).upper(),
        "timeframe": config["timeframe"],
        "interval": config["interval"],
        "provider_interval": config["provider_interval"],
        "lookback_label": config["lookback_label"],
        "timezone": timezone_name,
        "currency": meta.get("currency"),
        "source": "yahoo_chart",
        "source_label": "Yahoo Finance 公開圖表資料（非官方保證介面）",
        "price_scope": "正常交易時段；與期權分析價格分開",
        "candles": candles,
        "updated_at": candles[-1]["timestamp"],
    }


def parse_okx_index_candles(payload: dict, symbol: str, timeframe: str) -> dict:
    """Convert OKX BTC/ETH USD index candles into the shared OHLC contract."""
    config = timeframe_config(timeframe)
    if str(payload.get("code", "0")) != "0":
        raise ValueError(
            f"OKX 行情走勢資料不可用：{payload.get('msg') or payload.get('code')}"
        )
    by_timestamp = {}
    for row in payload.get("data") or []:
        if not isinstance(row, list) or len(row) < 6:
            continue
        try:
            timestamp_ms = int(row[0])
            opened, high, low, closed = (float(value) for value in row[1:5])
        except (TypeError, ValueError):
            continue
        if not _valid_ohlc(opened, high, low, closed):
            continue
        by_timestamp[timestamp_ms] = {
            "timestamp": _iso_timestamp(timestamp_ms / 1000),
            "open": round(opened, 8), "high": round(high, 8),
            "low": round(low, 8), "close": round(closed, 8),
            "volume": None, "partial": str(row[5]) == "0",
        }
    candles = [by_timestamp[key] for key in sorted(by_timestamp)][-config["max_candles"]:]
    if not candles:
        raise ValueError("OKX 行情走勢資料不可用：沒有完整指數 OHLC K 線")
    instrument = f"{str(symbol).upper()}-USD"
    return {
        "status": "available", "symbol": str(symbol).upper(),
        "timeframe": config["timeframe"], "interval": config["interval"],
        "provider_interval": _OKX_BARS[config["timeframe"]],
        "lookback_label": _CRYPTO_LOOKBACK_LABELS[config["timeframe"]],
        "timezone": "UTC", "currency": "USD", "source": "okx_index_candles",
        "source_label": f"OKX {instrument} 官方指數 K 線",
        "price_scope": "OKX 指數價；與期權分析價格同源但獨立載入",
        "candles": candles, "updated_at": candles[-1]["timestamp"],
    }


def parse_deribit_chart(payload: dict, symbol: str, timeframe: str) -> dict:
    """Convert Deribit perpetual TradingView data into the shared OHLC contract."""
    config = timeframe_config(timeframe)
    if payload.get("error"):
        error = payload["error"] or {}
        raise ValueError(
            f"Deribit 行情走勢資料不可用：{error.get('message') or error.get('code')}"
        )
    result = payload.get("result") or {}
    if result.get("status") not in (None, "ok"):
        raise ValueError("Deribit 行情走勢資料不可用：上游沒有回傳 K 線")
    arrays = {name: result.get(name) or [] for name in (
        "ticks", "open", "high", "low", "close", "volume")}
    candles: list[dict] = []
    for index, raw_timestamp in enumerate(arrays["ticks"]):
        try:
            opened = float(arrays["open"][index])
            high = float(arrays["high"][index])
            low = float(arrays["low"][index])
            closed = float(arrays["close"][index])
        except (IndexError, TypeError, ValueError):
            continue
        if not _valid_ohlc(opened, high, low, closed):
            continue
        volume = arrays["volume"][index] if index < len(arrays["volume"]) else None
        candles.append({
            "timestamp": _iso_timestamp(int(raw_timestamp) / 1000),
            "open": round(opened, 8), "high": round(high, 8),
            "low": round(low, 8), "close": round(closed, 8),
            "volume": round(float(volume), 8) if isinstance(volume, (int, float)) else None,
            "partial": False,
        })
    candles.sort(key=lambda row: row["timestamp"])
    if config["timeframe"] in {"4h", "1w"}:
        candles = _aggregate_continuous(candles, config["timeframe"])
    candles = candles[-config["max_candles"]:]
    if not candles:
        raise ValueError("Deribit 行情走勢資料不可用：沒有完整 OHLC K 線")
    instrument = f"{str(symbol).upper()}-PERPETUAL"
    provider_interval = "60" if config["timeframe"] == "4h" else "1D"
    return {
        "status": "available", "symbol": str(symbol).upper(),
        "timeframe": config["timeframe"], "interval": config["interval"],
        "provider_interval": provider_interval,
        "lookback_label": _CRYPTO_LOOKBACK_LABELS[config["timeframe"]],
        "timezone": "UTC", "currency": "USD", "source": "deribit_tradingview",
        "source_label": f"Deribit {instrument} 官方成交 K 線",
        "price_scope": "永續合約成交價；可能與 Deribit 指數存在小幅基差",
        "candles": candles, "updated_at": candles[-1]["timestamp"],
    }


def fetch_yahoo_history(symbol: str, timeframe: str, timeout: float = 10.0) -> dict:
    config = timeframe_config(timeframe)
    chart_symbol = yahoo_symbol(symbol)
    query = urllib.parse.urlencode({
        "range": config["range"],
        "interval": config["provider_interval"],
        "includePrePost": "false",
        "events": "div,splits",
    })
    url = f"{YAHOO_CHART_ENDPOINT.format(symbol=urllib.parse.quote(chart_symbol, safe=''))}?{query}"
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"行情走勢上游暫時不可用：{exc}") from exc
    return parse_yahoo_chart(payload, symbol, timeframe)


def fetch_okx_history(symbol: str, timeframe: str, timeout: float = 10.0) -> dict:
    """Fetch enough native OKX index candles to fill the shared chart contract."""
    config = timeframe_config(timeframe)
    rows: list = []
    after = None
    while len(rows) < config["max_candles"]:
        limit = min(100, config["max_candles"] - len(rows))
        query = {
            "instId": f"{str(symbol).upper()}-USD",
            "bar": _OKX_BARS[config["timeframe"]], "limit": str(limit),
        }
        if after is not None:
            query["after"] = after
        url = f"{OKX_INDEX_CANDLES_ENDPOINT}?{urllib.parse.urlencode(query)}"
        request = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"OKX 行情走勢上游暫時不可用：{exc}") from exc
        if str(payload.get("code", "0")) != "0":
            raise ValueError(
                f"OKX 行情走勢資料不可用：{payload.get('msg') or payload.get('code')}"
            )
        page = payload.get("data") or []
        if not page:
            break
        rows.extend(page)
        next_after = str(page[-1][0])
        if len(page) < limit or next_after == after:
            break
        after = next_after
    return parse_okx_index_candles({"code": "0", "data": rows}, symbol, timeframe)


def fetch_deribit_history(symbol: str, timeframe: str, timeout: float = 10.0) -> dict:
    """Fetch Deribit perpetual candles, aggregating unsupported 4H/1W periods."""
    config = timeframe_config(timeframe)
    timeframe_seconds = {"4h": 4 * 3600, "1d": 24 * 3600, "1w": 7 * 24 * 3600}[
        config["timeframe"]]
    end_ms = int(datetime.now(tz=timezone.utc).timestamp() * 1000)
    start_ms = end_ms - (config["max_candles"] + 2) * timeframe_seconds * 1000
    resolution = "60" if config["timeframe"] == "4h" else "1D"
    query = urllib.parse.urlencode({
        "instrument_name": f"{str(symbol).upper()}-PERPETUAL",
        "start_timestamp": str(start_ms), "end_timestamp": str(end_ms),
        "resolution": resolution,
    })
    request = urllib.request.Request(
        f"{DERIBIT_CHART_ENDPOINT}?{query}",
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Deribit 行情走勢上游暫時不可用：{exc}") from exc
    return parse_deribit_chart(payload, symbol, timeframe)


def synthetic_demo_history(symbol: str, timeframe: str, anchor_price: float,
                           anchor_timestamp: str) -> dict:
    """Deterministic candles for UI verification; never presented as market data."""
    config = timeframe_config(timeframe)
    interval_seconds = {"4h": 4 * 3600, "1d": 24 * 3600, "1w": 7 * 24 * 3600}[
        config["interval"]]
    count = min(96, config["max_candles"])
    end = datetime.fromisoformat(anchor_timestamp.replace("Z", "+00:00"))
    start = end - timedelta(seconds=interval_seconds * (count - 1))
    price = float(anchor_price) * 0.992
    candles: list[dict] = []
    for index in range(count):
        opened = price
        drift = math.sin(index * 0.63) * 0.0012 + math.cos(index * 0.21) * 0.00055
        closed = max(0.01, opened * (1 + drift))
        spread = opened * (0.0007 + abs(math.sin(index * 0.37)) * 0.0005)
        high = max(opened, closed) + spread
        low = max(0.01, min(opened, closed) - spread)
        candles.append({
            "timestamp": (start + timedelta(seconds=index * interval_seconds)).astimezone(
                timezone.utc).isoformat().replace("+00:00", "Z"),
            "open": round(opened, 4), "high": round(high, 4),
            "low": round(low, 4), "close": round(closed, 4),
            "volume": 1000 + (index % 11) * 137,
        })
        price = closed
    return {
        "status": "available", "symbol": symbol, "timeframe": config["timeframe"],
        "interval": config["interval"], "provider_interval": "synthetic",
        "lookback_label": config["lookback_label"],
        "timezone": "UTC", "currency": "USD",
        "source": "synthetic_demo", "source_label": "合成示範 K 線",
        "price_scope": "僅供介面測試，不是市場行情", "candles": candles,
        "updated_at": candles[-1]["timestamp"],
    }
