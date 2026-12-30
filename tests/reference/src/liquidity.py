"""Provider-neutral market-liquidity calculations.

The option engine models hedge sensitivity in USD per 1% underlying move.  This
module supplies compatible denominators without letting option OI or option
volume masquerade as executable liquidity:

* 20-session average daily dollar turnover of the underlying/hedge instrument;
* directional bid/ask notional available within 1% of the live book midpoint.
"""

from __future__ import annotations

from typing import Any
import math
from datetime import tzinfo, datetime, timezone
from statistics import mean
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


US_HEDGE_INSTRUMENTS = {
    "SPX": "SPY", "SPXW": "SPY", "XSP": "SPY",
    "NDX": "QQQ", "RUT": "IWM", "OEX": "SPY",
}


def hedge_instrument(symbol: str, source: str) -> dict:
    """Resolve the tradable instrument used to measure hedge liquidity."""
    root = str(symbol).strip().upper().lstrip("_^")
    if source in {"cboe","marketdata"}:
        instrument = US_HEDGE_INSTRUMENTS.get(root, root)
        return {
            "symbol": instrument,
            "kind": "etf_proxy" if instrument != root else "underlying_equity",
            "is_proxy": instrument != root,
        }
    if source == "okx":
        return {"symbol": f"{root}-USDT", "kind": "spot_hedge", "is_proxy": True}
    if source == "deribit":
        return {"symbol": f"{root}-PERPETUAL", "kind": "perpetual_hedge", "is_proxy": True}
    return {"symbol": root, "kind": "underlying", "is_proxy": False}


def _instant(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _positive(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def average_daily_dollar_volume(
    history: dict,
    as_of_timestamp: str,
    *,
    window: int = 20,
    include_as_of_date: bool = False,
) -> dict:
    """Compute average dollar turnover from completed daily candles.

    Exact quote-currency volume is preferred.  Equity histories generally only
    expose share volume, so close × volume is retained as an explicitly labelled
    proxy rather than presented as trade-by-trade dollar turnover.
    """
    if history.get("interval") != "1d":
        raise ValueError("ADV requires 1d market history")
    if window < 1:
        raise ValueError("ADV window must be positive")
    as_of = _instant(as_of_timestamp)
    if as_of is None:
        raise ValueError("invalid ADV as-of timestamp")
    market_timezone: tzinfo
    try:
        market_timezone = ZoneInfo(str(history.get("timezone") or "UTC"))
    except (ZoneInfoNotFoundError, ValueError):
        market_timezone = timezone.utc
    as_of_date = as_of.astimezone(market_timezone).date()

    observations = []
    excluded_partial = 0
    for candle in sorted(history.get("candles") or [], key=lambda row: str(row.get("timestamp") or "")):
        if candle.get("partial") is True:
            excluded_partial += 1
            continue
        instant = _instant(candle.get("timestamp"))
        if instant is None:
            continue
        candle_date = instant.astimezone(market_timezone).date()
        if candle_date > as_of_date or (candle_date == as_of_date and not include_as_of_date):
            continue
        quote_volume = _positive(candle.get("quote_volume"))
        if quote_volume is not None:
            dollar_volume, method = quote_volume, "reported_quote_volume"
        else:
            close, volume = _positive(candle.get("close")), _positive(candle.get("volume"))
            if close is None or volume is None:
                continue
            dollar_volume, method = close * volume, "close_times_volume_proxy"
        observations.append((instant, dollar_volume, method))

    selected = observations[-window:]
    if len(selected) < window:
        return {
            "status": "insufficient_history",
            "average_daily_dollar_volume_20d": None,
            "window_sessions": window,
            "observations": len(selected),
            "excluded_partial_bars": excluded_partial,
            "source": history.get("source"),
            "source_label": history.get("source_label") or history.get("source"),
        }
    methods = {method for _instant_, _value, method in selected}
    method = next(iter(methods)) if len(methods) == 1 else "mixed_quote_volume_and_proxy"
    return {
        "status": "available",
        "average_daily_dollar_volume_20d": round(
            mean(value for _instant_, value, _method in selected), 2),
        "window_sessions": window,
        "observations": len(selected),
        "method": method,
        "as_of": selected[-1][0].isoformat().replace("+00:00", "Z"),
        "excluded_partial_bars": excluded_partial,
        "source": history.get("source"),
        "source_label": history.get("source_label") or history.get("source"),
    }


def order_book_depth_within_band(
    bids: list,
    asks: list,
    *,
    band: float = 0.01,
    quantity_unit: str = "base",
    reference_price: float | None = None,
) -> dict:
    """Aggregate executable bid/ask notional and verify ±band coverage.

    ``quantity_unit='base'`` converts size with price × size.  ``quote`` is used
    when an exchange already reports contract amounts in USD/quote currency.
    A truncated book remains a lower bound and is not promoted to the legacy
    combined depth denominator.
    """
    if not 0 < band < 1:
        raise ValueError("order-book band must be between 0 and 1")
    if quantity_unit not in {"base", "quote"}:
        raise ValueError("quantity_unit must be base or quote")

    def levels(rows: list) -> list[tuple[float, float]]:
        parsed = []
        for row in rows or []:
            try:
                price, size = float(row[0]), float(row[1])
            except (IndexError, TypeError, ValueError):
                continue
            if price > 0 and size > 0 and math.isfinite(price) and math.isfinite(size):
                parsed.append((price, size))
        return parsed

    bid_levels, ask_levels = levels(bids), levels(asks)
    best_bid = max((price for price, _size in bid_levels), default=None)
    best_ask = min((price for price, _size in ask_levels), default=None)
    if reference_price is None and best_bid and best_ask:
        reference_price = (best_bid + best_ask) / 2
    reference = _positive(reference_price)
    if reference is None:
        return {"status": "unavailable", "reason": "order book has no valid reference price"}

    lower, upper = reference * (1 - band), reference * (1 + band)

    def notional(price: float, size: float) -> float:
        return price * size if quantity_unit == "base" else size

    bid_depth = sum(notional(price, size) for price, size in bid_levels if lower <= price <= reference)
    ask_depth = sum(notional(price, size) for price, size in ask_levels if reference <= price <= upper)
    bid_complete = bool(bid_levels) and min(price for price, _size in bid_levels) <= lower
    ask_complete = bool(ask_levels) and max(price for price, _size in ask_levels) >= upper
    complete = bid_complete and ask_complete
    combined = min(bid_depth, ask_depth) if complete and bid_depth > 0 and ask_depth > 0 else None
    asymmetry = ask_depth / bid_depth if bid_depth > 0 else None
    return {
        "status": "available" if complete else "partial_lower_bound",
        "reference_price": round(reference, 8),
        "band_percent": round(band * 100, 4),
        "bid_depth_usd_down_1pct": round(bid_depth, 2),
        "ask_depth_usd_up_1pct": round(ask_depth, 2),
        "order_book_depth_usd_1pct": round(combined, 2) if combined is not None else None,
        "combined_depth_method": "minimum_of_directional_sides" if combined is not None else None,
        "ask_to_bid_depth_ratio": round(asymmetry, 6) if asymmetry is not None else None,
        "bid_band_coverage_complete": bid_complete,
        "ask_band_coverage_complete": ask_complete,
        "quantity_unit": quantity_unit,
        "bid_levels_received": len(bid_levels),
        "ask_levels_received": len(ask_levels),
    }
