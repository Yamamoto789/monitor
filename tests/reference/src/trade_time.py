"""Canonical option-trade timestamp helpers shared by all tape analytics."""

from __future__ import annotations

from typing import Any
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


TRADE_TIME_FIELDS = ("trade_timestamp_utc", "trade_timestamp", "timestamp")


def canonical_trade_time(record: dict) -> Any:
    """Return the highest-priority raw timestamp supplied for a trade."""
    return next((record.get(field) for field in TRADE_TIME_FIELDS
                 if record.get(field) not in (None, "")), None)


def canonical_trade_datetime(record: dict, source_timezone: str | None = None) -> datetime | None:
    value = canonical_trade_time(record)
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        # Option tape adapters and the classifier contract use epoch milliseconds.
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if not source_timezone:
            raise ValueError("timezone-naive trade timestamp requires source_timezone")
        parsed = parsed.replace(tzinfo=ZoneInfo(source_timezone))
    return parsed.astimezone(timezone.utc)


def canonical_trade_time_iso(record: dict, source_timezone: str | None = None) -> str | None:
    parsed = canonical_trade_datetime(record, source_timezone)
    return parsed.isoformat().replace("+00:00", "Z") if parsed else None


def canonical_trade_time_ms(record: dict, source_timezone: str | None = None) -> int | None:
    parsed = canonical_trade_datetime(record, source_timezone)
    return int(parsed.timestamp() * 1000) if parsed else None
