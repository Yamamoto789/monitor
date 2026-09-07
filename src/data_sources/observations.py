"""Provider-neutral observations with explicit point-in-time availability."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from data_sources.publication import is_available_at, normalize_utc


def _iso(value: str | date | datetime | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


@dataclass(frozen=True)
class Observation:
    """One value and the timestamp at which a historical model may use it."""

    value: float | None
    observation_date: str | None
    published_at: str | None
    frequency: str
    units: str
    source: str
    series_id: str
    source_url: str | None = None
    stale: bool | None = None
    age_days: int | None = None
    quality: str = "official_public"
    status: str = "AVAILABLE"
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        output = asdict(self)
        # Provider-neutral alias used by strict point-in-time consumers.  For
        # daily public data the first usable timestamp is the publication time.
        output["available_at"] = output["published_at"]
        output["publication_quality"] = self.metadata.get("publication_quality", "UNKNOWN")
        output["publication_policy"] = self.metadata.get("publication_policy")
        return output


def unavailable_observation(series_id: str, *, source: str, frequency: str,
                            units: str, reason: str, source_url: str | None = None,
                            metadata: dict[str, Any] | None = None) -> dict:
    return Observation(
        value=None, observation_date=None, published_at=None,
        frequency=frequency, units=units, source=source, series_id=series_id,
        source_url=source_url, stale=None, age_days=None, quality="unavailable",
        status="UNAVAILABLE", metadata={"reason": reason, **(metadata or {})},
    ).as_dict()


def available_at(observation: dict, timestamp: str | date | datetime) -> bool:
    """True only when publication time is known and not later than timestamp."""
    published = observation.get("available_at") or observation.get("published_at")
    return is_available_at(published, timestamp)


def point_in_time_series(observations: list[dict], timestamp: str | date | datetime) -> list[dict]:
    return sorted(
        (row for row in observations if row.get("status") == "AVAILABLE" and available_at(row, timestamp)),
        key=lambda row: (
            str(row.get("observation_date") or ""),
            normalize_utc(row.get("available_at") or row.get("published_at")).timestamp()),
    )


def latest_point_in_time(observations: list[dict], timestamp: str | date | datetime) -> dict | None:
    eligible = point_in_time_series(observations, timestamp)
    return eligible[-1] if eligible else None
