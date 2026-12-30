"""US cash hours, including configured holidays and early closes."""

from datetime import datetime, time
from zoneinfo import ZoneInfo

from market_calendar import calendar_override, is_us_session

_MARKET_TZ = ZoneInfo("America/New_York")


def is_us_equity_market_open(now: datetime | None = None) -> bool:
    now = now or datetime.now(_MARKET_TZ)
    if now.tzinfo is None:
        raise ValueError("US market clock needs a timezone")
    local = now.astimezone(_MARKET_TZ)
    close = calendar_override("US_EQUITY", local.date())["close"] or "16:00"
    return is_us_session(local.date()) and time(9, 30) <= local.time() < time.fromisoformat(close)


def default_options_source(now: datetime | None = None) -> str:
    """Local exports by default. Remote credits require an explicit source selection."""
    return "cboe"
