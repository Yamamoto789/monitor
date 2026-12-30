"""Small shared trading-session helpers for historical feature horizons."""

from __future__ import annotations

from datetime import date, timedelta


def is_trading_session(value: date, holidays: set[date] | None = None) -> bool:
    return value.weekday() < 5 and value not in (holidays or set())


def session_cutoff(value: date, sessions: int,
                   holidays: set[date] | None = None) -> date:
    if sessions < 0:
        raise ValueError("sessions must be non-negative")
    cursor = value
    remaining = sessions
    while remaining:
        cursor -= timedelta(days=1)
        if is_trading_session(cursor, holidays):
            remaining -= 1
    return cursor
