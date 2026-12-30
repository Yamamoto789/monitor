"""Percentiles, sums and changes over trailing sessions.

``series`` is always ordered oldest to newest and ends at the session being
judged.  A window that history does not fully cover is ``None``, never a
shorter window under the same label.
"""

from __future__ import annotations

from datetime import date, timedelta

from market_stats import percentile as percentile


PERCENTILE_WINDOW_YEARS = (5, 10)


def field_percentile(series: list[dict], field: str, minimum_history: int = 1) -> float | None:
    """Rank the latest value of ``field`` inside its whole history."""
    return percentile(series[-1].get(field), [row.get(field) for row in series], minimum_history)


def window_percentile(series: list[dict], field: str, years: int,
                      minimum_history: int = 1) -> dict:
    """Rank the latest value inside a calendar window that history really reaches.

    A window longer than the shortest one is reported only when history extends
    past the next shorter window; otherwise both would be the same number under
    two different labels.
    """
    end = date.fromisoformat(series[-1]["date"])

    def window_start(length: int) -> str:
        return (end - timedelta(days=round(365.25 * length))).isoformat()

    start = window_start(years)
    shorter = max((item for item in PERCENTILE_WINDOW_YEARS if item < years), default=None)
    first = series[0]["date"]
    sample = [row.get(field) for row in series if row["date"] >= start]
    reaches = shorter is None or first < window_start(shorter)
    value = percentile(series[-1].get(field), sample, minimum_history) if reaches else None
    return {
        "value": value, "window_years": years, "sessions": len(sample),
        "window_start": max(first, start), "full_window": first <= start,
        "reason": None if value is not None else (
            f"History does not extend beyond {shorter} years" if not reaches else
            f"Fewer than {minimum_history} sessions are available"),
    }


def rolling_sum(series: list[dict], field: str, sessions: int) -> float | None:
    if len(series) < sessions:
        return None
    values = [row[field] for row in series[-sessions:] if row.get(field) is not None]
    return sum(values) if len(values) == sessions else None


def _endpoints(series: list[dict], field: str, sessions: int) -> tuple[float | None, float | None]:
    prior = series[-sessions - 1].get(field) if len(series) > sessions else None
    return series[-1].get(field), prior


def change(series: list[dict], field: str, sessions: int) -> float | None:
    current, prior = _endpoints(series, field, sessions)
    return current - prior if current is not None and prior is not None else None


def percent_change(series: list[dict], field: str, sessions: int) -> float | None:
    current, prior = _endpoints(series, field, sessions)
    return (current / prior - 1) * 100 if current is not None and prior not in (None, 0) else None


def direction(series: list[dict], field: str) -> str:
    step = change(series, field, 1)
    if step is None:
        return "UNAVAILABLE"
    return "RISING" if step > 0 else "FALLING" if step < 0 else "STABLE"
