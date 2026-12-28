"""Fail-closed CFTC TFF report-date to publication-time calendar."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "cftc_release_calendar.json"


def load_cftc_release_calendar(path: Path = CONFIG_PATH) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != "cftc-release-calendar/1.0":
        raise ValueError("unsupported CFTC release calendar schema")
    return payload


def cftc_frequency(observation_date: str) -> str:
    start = load_cftc_release_calendar()["semiweekly_start"]
    return "semiweekly" if observation_date >= start else "weekly"


def _in_protected_window(day: date, calendar: dict) -> bool:
    return any(date.fromisoformat(row["start"]) <= day <= date.fromisoformat(row["end"])
               for row in calendar.get("protected_exception_windows", []))


def cftc_publication_datetime(observation_date: str, calendar: dict | None = None) -> datetime:
    calendar = calendar or load_cftc_release_calendar()
    observed = date.fromisoformat(observation_date)
    exceptions = calendar.get("exceptions", {})
    release = exceptions.get(observation_date)
    if release is None:
        if _in_protected_window(observed, calendar):
            raise ValueError(f"CFTC protected exception date is unmapped: {observation_date}")
        semiweekly = observed >= date.fromisoformat(calendar.get("semiweekly_start", "2026-12-14"))
        if observed.weekday() not in ((0, 2) if semiweekly else (1,)):
            raise ValueError(f"CFTC observation requires an explicit release mapping: {observation_date}")
        release = (observed + timedelta(days=2 if semiweekly else 3)).isoformat()
    release_day = date.fromisoformat(release)
    release_time = time.fromisoformat(calendar.get("normal_release_time", "15:30:00"))
    return datetime.combine(release_day, release_time, ZoneInfo(calendar.get("timezone", "America/New_York")))


def cftc_publication_date(observation_date: str, calendar: dict | None = None) -> str:
    return cftc_publication_datetime(observation_date, calendar).date().isoformat()


def cftc_is_visible(observation_date: str, model_timestamp: str,
                    calendar: dict | None = None) -> bool:
    publication = cftc_publication_datetime(observation_date, calendar)
    model_time = datetime.fromisoformat(model_timestamp.replace("Z", "+00:00"))
    if model_time.tzinfo is None:
        raise ValueError("model timestamp must include a timezone")
    return model_time >= publication
