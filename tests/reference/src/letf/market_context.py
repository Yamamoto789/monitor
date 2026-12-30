"""Same-session price, volatility and ADV context joined to issuer rows.

The caller supplies price bars; nothing here fetches them.  Issuer fields are
never altered.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone, tzinfo
from statistics import mean, pstdev
from zoneinfo import ZoneInfo

from letf.records import number, row_day, row_ticker


# Exchange-traded proxies for indices that have no traded volume of their own.
MARKET_CONTEXT_SYMBOLS = {"SPX": "SPY", "NDX": "QQQ", "SOX": "SOXX"}
MARKET_CONTEXT_REQUIRED = ("underlying_return_today", "daily_sigma20", "adv20_notional_usd")
LOOKBACK_SESSIONS = 20


def market_symbol(underlying_key: str) -> str:
    return MARKET_CONTEXT_SYMBOLS.get(underlying_key, underlying_key)


def key_and_day(row: dict) -> tuple[str, str]:
    return str(row.get("underlying_key") or "").upper(), row_day(row)


def latest_row_indexes(rows: list[dict]) -> set[int]:
    """Locate each fund's newest usable row; the later of two equal days wins."""
    latest: dict[str, tuple[str, int]] = {}
    for index, row in enumerate(rows):
        key, day = key_and_day(row)
        if key and day and day >= latest.get(row_ticker(row), ("", 0))[0]:
            latest[row_ticker(row)] = (day, index)
    return {index for _day, index in latest.values()}


def _daily_bars(history: dict) -> list[dict]:
    market_timezone: tzinfo
    try:
        market_timezone = ZoneInfo(str(history.get("timezone") or "UTC"))
    except (ValueError, KeyError):
        market_timezone = timezone.utc
    bars = []
    for candle in sorted(history.get("candles") or [], key=lambda row: row.get("timestamp") or ""):
        close = number(candle.get("close"))
        if close is None or close <= 0:
            continue
        try:
            instant = datetime.fromisoformat(str(candle.get("timestamp")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        bars.append({"date": instant.astimezone(market_timezone).date().isoformat(),
                     "close": close, "volume": number(candle.get("volume")),
                     "partial": candle.get("partial") is True})
    return bars


def derive_market_context(history: dict, *, underlying_key: str, fetched_at: datetime,
                          session_date: str, completed_only: bool = False) -> dict:
    """Derive current return, 20D daily sigma and 20D dollar ADV from real bars.

    Every bar after ``session_date`` is ignored, so an issuer file published
    after the next session opened still joins its own session.
    """
    bars = [bar for bar in _daily_bars(history)
            if bar["date"] <= session_date and not (completed_only and bar["partial"])]
    if len(bars) < 2:
        raise ValueError("fewer than two usable daily bars")
    if bars[-1]["date"] != session_date:
        raise ValueError(f"no market bar for observation date {session_date}")
    completed = [bar for bar in bars if not bar["partial"]]
    log_returns = [math.log(bar["close"] / previous["close"])
                   for previous, bar in zip(completed, completed[1:])]
    dollar_volume = [bar["close"] * bar["volume"] for bar in completed[-LOOKBACK_SESSIONS:]
                     if bar["volume"] is not None and bar["volume"] > 0]
    return {
        "underlying_key": underlying_key,
        "market_symbol": history.get("symbol") or market_symbol(underlying_key),
        "as_of": session_date,
        "latest_completed_session": completed[-1]["date"] if completed else None,
        "underlying_return_today": bars[-1]["close"] / bars[-2]["close"] - 1,
        "daily_sigma20": (pstdev(log_returns[-LOOKBACK_SESSIONS:])
                          if len(log_returns) >= LOOKBACK_SESSIONS else None),
        "adv20_notional_usd": mean(dollar_volume) if len(dollar_volume) == LOOKBACK_SESSIONS else None,
        "source": history.get("source_label") or history.get("source") or "Yahoo chart",
        "fetched_at": fetched_at.astimezone(timezone.utc).isoformat(),
        "history_observations": len(bars),
        "completed_history_observations": len(completed),
    }


def join_market_context(row: dict, context: dict) -> dict:
    """Fill the context missing from ``row``; context already stored is kept."""
    joins = {
        "underlying_return_today": context["underlying_return_today"],
        "daily_sigma20": context["daily_sigma20"],
        "volatility_as_of": context["latest_completed_session"],
        "latest_completed_session": context["latest_completed_session"],
        "volatility_source": context["source"],
        "adv20_notional_usd": context["adv20_notional_usd"],
        "liquidity_observation_date": context["latest_completed_session"],
        "liquidity_available_at": context["fetched_at"],
        "liquidity_source": context["source"],
        "market_context_symbol": context["market_symbol"],
        "market_context_fetched_at": context["fetched_at"],
    }
    joined = dict(row)
    # A newly joined value was only known at this fetch, so its timestamp
    # replaces an older one kept with the row.
    if any(row.get(field) is None and joins[field] is not None for field in MARKET_CONTEXT_REQUIRED):
        joined["market_context_fetched_at"] = None
        if row.get("adv20_notional_usd") is None:
            joined["liquidity_available_at"] = None
    joined.update({field: value for field, value in joins.items()
                   if joined.get(field) is None and value is not None})
    return joined
