"""Market-session and exact expiry-time helpers.

The engine intentionally uses a small configurable session model rather than
pretending to include a complete exchange holiday calendar.  Date-only option
expiries are interpreted at the market's regular close, which keeps same-day
(0DTE) contracts alive before that close.
"""

from __future__ import annotations

import json
from functools import lru_cache
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


SECONDS_PER_YEAR = 365.0 * 24.0 * 60.0 * 60.0
MINUTES_PER_YEAR = 365.0 * 24.0 * 60.0

MARKET_SESSIONS = {
    "US_EQUITY": {"timezone": "America/New_York", "open": "09:30", "close": "16:00", "expiry": "16:00", "days": 252},
    "TW_EQUITY": {"timezone": "Asia/Taipei", "open": "08:45", "close": "13:45", "expiry": "13:30", "days": 252},
    "HK_EQUITY": {"timezone": "Asia/Hong_Kong", "open": "09:30", "close": "16:00", "days": 252},
    "CN_EQUITY": {"timezone": "Asia/Shanghai", "open": "09:30", "close": "15:00", "days": 252},
    "JP_EQUITY": {"timezone": "Asia/Tokyo", "open": "09:00", "close": "15:30", "days": 252},
    "KR_EQUITY": {"timezone": "Asia/Seoul", "open": "09:00", "close": "15:30", "days": 252},
    "PRECIOUS_METAL_COMEX": {"timezone": "America/Chicago", "open": "08:20", "close": "13:30", "days": 252},
    "CRYPTO": {"timezone": "UTC", "open": "00:00", "close": "24:00", "expiry": "08:00", "days": 365},
}

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@lru_cache(maxsize=1)
def load_market_holidays() -> dict:
    path = CONFIG_DIR / "market_holidays.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def calendar_override(market: str, session_date: date) -> dict:
    calendar = load_market_holidays().get(market, {})
    iso_date = session_date.isoformat()
    return {
        "closed": iso_date in calendar.get("closed", []),
        "close": calendar.get("early_close", {}).get(iso_date),
        "covered": session_date.year in calendar.get("years_covered", []),
        "source": calendar.get("source"),
        "source_url": calendar.get("source_url"),
    }


def is_us_session(day: date) -> bool:
    return day.weekday() < 5 and not calendar_override("US_EQUITY", day)["closed"]


def last_completed_us_session(now: datetime | None = None) -> date:
    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    day = local.date()
    close = calendar_override("US_EQUITY", day)["close"] or "16:00"
    if local.time() < time.fromisoformat(close):
        day -= timedelta(days=1)
    while not is_us_session(day):
        day -= timedelta(days=1)
    return day


def parse_timestamp(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _clock(value: str) -> time:
    if value == "24:00":
        return time(0, 0)
    hour, minute = (int(part) for part in value.split(":"))
    return time(hour, minute)


def session_spec(market: str) -> dict:
    return MARKET_SESSIONS.get(market, MARKET_SESSIONS["US_EQUITY"])


def expiration_datetime(expiration: str, market: str) -> datetime:
    """Parse an ISO expiry; date-only values settle at regular market close."""
    spec = session_spec(market)
    tz = ZoneInfo(spec["timezone"])
    if "T" in expiration or " " in expiration:
        parsed = datetime.fromisoformat(expiration.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed
    expiry_date = date.fromisoformat(expiration)
    scheduled_close = (
        calendar_override(market, expiry_date).get("close")
        or spec.get("expiry")
        or spec["close"]
    )
    if scheduled_close == "24:00":
        return datetime.combine(expiry_date + timedelta(days=1), time(0, 0), tzinfo=tz)
    return datetime.combine(expiry_date, _clock(scheduled_close), tzinfo=tz)


def expiration_date(expiration: str) -> date:
    """Return the listed calendar date for an expiry, including timestamp forms."""
    value = str(expiration)
    if "T" in value or " " in value:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.date()
    return date.fromisoformat(value)


def listed_expiry_date(expiration: str, market: str) -> date:
    """Return an expiry's listed calendar date in the market timezone."""
    tz = ZoneInfo(session_spec(market)["timezone"])
    return expiration_datetime(str(expiration), market).astimezone(tz).date()


def contract_settlement(expiration: str, market: str, root: str | None = None) -> datetime:
    """Date-only SPX is AM-settled. SPXW follows the exchange close, including short days."""
    instant = expiration_datetime(expiration, market)
    if root == "SPX" and market == "US_EQUITY" and len(expiration) == 10:
        return instant.replace(hour=9, minute=30)
    return instant


def year_fraction_to_expiry(
    as_of: str | datetime, expiration: str, market: str, *, root: str | None = None
) -> float:
    # Convert both instants to UTC before subtraction.  Python's aware
    # datetime subtraction preserves wall-clock arithmetic when both values
    # share a ZoneInfo object, which is wrong across a DST boundary (one hour
    # is then silently gained/lost from the option's actual remaining life).
    expiry = contract_settlement(expiration, market, root).astimezone(timezone.utc)
    current = parse_timestamp(as_of).astimezone(timezone.utc)
    seconds = (expiry - current).total_seconds()
    return max(seconds, 0.0) / SECONDS_PER_YEAR


def session_status(as_of: str | datetime, market: str) -> dict:
    now = parse_timestamp(as_of)
    spec = session_spec(market)
    tz = ZoneInfo(spec["timezone"])
    local = now.astimezone(tz)

    if market == "CRYPTO":
        close = datetime.combine(local.date() + timedelta(days=1), time(0, 0), tzinfo=tz)
        minutes = max(0.0, (close - local).total_seconds() / 60.0)
        return {
            "state": "open",
            "timezone": spec["timezone"],
            "session_date": local.date().isoformat(),
            "minutes_to_close": round(minutes, 2),
            "wall_clock_minutes_to_close": round(minutes, 2),
            "scheduled_close_at": close.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "regular_session_minutes": 1440,
            "calendar_limit": "24/7 market; daily boundary uses 00:00 UTC",
        }

    opened = datetime.combine(local.date(), _clock(spec["open"]), tzinfo=tz)
    override = calendar_override(market, local.date())
    close_clock = override.get("close") or spec["close"]
    closed = datetime.combine(local.date(), _clock(close_clock), tzinfo=tz)
    regular_close = datetime.combine(local.date(), _clock(spec["close"]), tzinfo=tz)
    regular_minutes = int((regular_close - opened).total_seconds() / 60)
    scheduled_minutes = int((closed - opened).total_seconds() / 60)
    if override["closed"]:
        state, minutes, wall_clock_minutes = "holiday", 0.0, 0.0
    elif local.weekday() >= 5:
        state, minutes, wall_clock_minutes = "weekend", 0.0, 0.0
    elif local < opened:
        # The model horizon is the tradable session length; the UI countdown is
        # wall-clock time from the snapshot to the scheduled close.
        state, minutes = "pre_market", float(scheduled_minutes)
        wall_clock_minutes = max(0.0, (closed - local).total_seconds() / 60.0)
    elif local >= closed:
        state, minutes, wall_clock_minutes = "closed", 0.0, 0.0
    else:
        state = "open"
        minutes = max(0.0, (closed - local).total_seconds() / 60.0)
        wall_clock_minutes = minutes
    return {
        "state": state,
        "timezone": spec["timezone"],
        "session_date": local.date().isoformat(),
        "minutes_to_close": round(minutes, 2),
        "wall_clock_minutes_to_close": round(wall_clock_minutes, 2),
        "scheduled_close_at": closed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "regular_session_minutes": regular_minutes,
        "scheduled_session_minutes": scheduled_minutes,
        "scheduled_close": close_clock,
        "calendar_source": override["source"] if override["covered"] else None,
        "calendar_source_url": override["source_url"] if override["covered"] else None,
        "calendar_limit": (
            f"Official configured schedule for {local.year}"
            if override["covered"] else
            "Regular session model; this year is not covered by the configured official holiday schedule"
        ),
    }


def remaining_session_horizon(as_of: str | datetime, market: str) -> dict:
    """Return a horizon on the same ACT/365 clock used by option expiry.

    During pre-market the stochastic horizon starts at the scheduled open, so
    non-trading waiting time is not silently injected into the path variance.
    This is a unit-consistent baseline, not an empirically calibrated
    intraday-seasonality curve.
    """
    status = session_status(as_of, market)
    if status["state"] == "pre_market":
        minutes = float(status.get("scheduled_session_minutes") or 0.0)
        scope = "scheduled_open_to_close"
    else:
        minutes = float(status.get("wall_clock_minutes_to_close") or 0.0)
        scope = "snapshot_to_scheduled_close"
    if minutes <= 0:
        minutes = 0.0
    return {
        "years": minutes / MINUTES_PER_YEAR,
        "minutes": minutes,
        "day_count": "ACT/365",
        "scope": scope,
        "intraday_variance_curve": "not_calibrated",
        "note": (
            "Uses the same ACT/365 time unit as option expiry; no empirical "
            "open/close or overnight variance seasonality is assumed."
        ),
    }


def remaining_session_years(as_of: str | datetime, market: str) -> float:
    return remaining_session_horizon(as_of, market)["years"]
