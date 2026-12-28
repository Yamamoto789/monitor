"""FRED/ALFRED-aware macro provider with explicit units and release timing."""

from __future__ import annotations

import csv
import io
import json
import math
import os
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from data_sources.http_client import urlopen
from data_sources.observations import Observation, unavailable_observation
from data_sources.publication import (
    NEW_YORK,
    UTC,
    FedH8PublicationPolicy,
    UsFederalCalendar,
)

FRED_API = "https://api.stlouisfed.org/fred/series/observations"
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"

SERIES_REGISTRY: dict[str, dict] = {
    "SOFR": {"units": "percent", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 3},
    "IORB": {"units": "percent", "frequency": "daily", "release_lag_business_days": 0, "fresh_days": 3},
    "EFFR": {"units": "percent", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 3},
    "TGCRRATE": {"units": "percent", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 3},
    "WALCL": {"units": "USD millions", "frequency": "weekly", "release_lag_business_days": 1, "fresh_days": 10},
    "WRESBAL": {"units": "USD millions", "frequency": "weekly", "release_lag_business_days": 1, "fresh_days": 10},
    "WDTGAL": {"units": "USD millions", "frequency": "weekly", "release_lag_business_days": 1, "fresh_days": 10},
    "RRPONTSYD": {"units": "USD billions", "frequency": "daily", "release_lag_business_days": 0, "fresh_days": 3},
    "TLAACBW027SBOG": {"units": "USD billions", "frequency": "weekly", "release_lag_business_days": 2,
                       "fresh_days": 12, "publication_policy": "FED_H8"},
    "DGS10": {"units": "percent", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 4},
    "DGS5": {"units": "percent", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 4},
    "DGS30": {"units": "percent", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 4},
    "DFII10": {"units": "percent", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 4},
    "T10YIE": {"units": "percent", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 4},
    "DGS2": {"units": "percent", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 4},
    "DTWEXBGS": {"units": "index", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 4},
    "DCOILWTICO": {"units": "USD per barrel", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 5},
    "DEXJPUS": {"units": "JPY per USD", "frequency": "daily", "release_lag_business_days": 1, "fresh_days": 4},
}
H8_POLICY = FedH8PublicationPolicy()


def _business_day_add(day: date, count: int) -> date:
    result = day
    added = 0
    while added < count:
        result += timedelta(days=1)
        if UsFederalCalendar().is_business_day(result):
            added += 1
    return result


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _observation(series_id: str, raw_date: str, value: float, *, realtime_start: str | None,
                 as_of: date) -> dict:
    spec = SERIES_REGISTRY[series_id]
    observed = datetime.strptime(raw_date, "%Y-%m-%d").date()
    # The standard FRED API's realtime_start describes the requested current
    # vintage, not the observation's first historical release. Until an ALFRED
    # vintage endpoint is configured, both API and CSV use the conservative lag.
    if spec.get("publication_policy") == "FED_H8":
        timing = H8_POLICY.resolve(observed)
        published = timing.require_available_at()
        publication_quality = timing.publication_quality
        publication_policy = (
            "verified Federal Reserve H.8 actual-release exceptions first; "
            "otherwise following week Friday 16:15 America/New_York rule with holiday adjustment")
    elif series_id in {"DTWEXBGS", "DEXJPUS"}:
        monday = observed + timedelta(days=7 - observed.weekday())
        release = _business_day_add(monday - timedelta(days=1), 1)
        published = datetime.combine(release, time(16, 15), NEW_YORK)
        publication_quality = "OFFICIAL_RULE"
        publication_policy = "Fed H.10, following Monday 16:15 ET or next business day"
    else:
        published_day = _business_day_add(observed, spec["release_lag_business_days"])
        published = datetime.combine(published_day, datetime.max.time(), UTC)
        publication_quality = "CONSERVATIVE_ESTIMATE"
        publication_policy = (
            f"observation date + {spec['release_lag_business_days']} business-day documented lag; "
            "date-only fallback is explicit end-of-day UTC")
    age = (as_of - published.date()).days
    output = Observation(
        value=value, observation_date=observed.isoformat(), published_at=published.isoformat(),
        frequency=spec["frequency"], units=spec["units"], source="Federal Reserve Bank of St. Louis (FRED)",
        series_id=series_id, source_url=f"https://fred.stlouisfed.org/series/{series_id}",
        stale=age > spec["fresh_days"], age_days=age,
        quality="official_public_current_vintage_release_lag_approximation",
        metadata={"fred_api_key_used": bool(realtime_start), "fred_realtime_start": realtime_start,
                  "release_date": published.date().isoformat(),
                  "available_at": published.isoformat(),
                  "publication_quality": publication_quality,
                  "publication_policy": publication_policy,
                  "publication_calendar": H8_POLICY.release_calendar.coverage()
                  if spec.get("publication_policy") == "FED_H8" else None,
                  "alfred_vintage": False, "historical_revision_risk": True,
                  "fresh_days": spec["fresh_days"]},
    ).as_dict()
    output["release_date"] = published.date().isoformat()
    output["publication_quality"] = publication_quality
    return output


def parse_fred_payload(series_id: str, payload: str | bytes, *, api_json: bool,
                       as_of: date | None = None) -> list[dict]:
    if series_id not in SERIES_REGISTRY:
        raise KeyError(f"unregistered FRED series: {series_id}")
    as_of = as_of or datetime.now(timezone.utc).date()
    rows = []
    if api_json:
        raw_rows = json.loads(payload)["observations"]
        for raw in raw_rows:
            value = _number(raw.get("value"))
            if value is not None:
                rows.append(_observation(series_id, raw["date"], value,
                                         realtime_start=raw.get("realtime_start"), as_of=as_of))
    else:
        text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
        for raw in csv.DictReader(io.StringIO(text)):
            value = _number(raw.get(series_id))
            if value is not None:
                rows.append(_observation(series_id, raw["observation_date"], value,
                                         realtime_start=None, as_of=as_of))
    return sorted(rows, key=lambda row: row["observation_date"])


def fetch_fred_series(series_id: str, *, timeout: float = 10,
                      observation_start: str | None = None) -> list[dict]:
    if series_id not in SERIES_REGISTRY:
        raise KeyError(f"unregistered FRED series: {series_id}")
    api_key = os.getenv("FRED_API_KEY")
    if api_key:
        query = {"series_id": series_id, "api_key": api_key, "file_type": "json",
                 "sort_order": "asc"}
        if observation_start:
            query["observation_start"] = observation_start
        request = urllib.request.Request(FRED_API + "?" + urllib.parse.urlencode(query),
                                         headers={"User-Agent": "options-intelligence-macro/1.0"})
        with urlopen(request, timeout=timeout) as response:
            return parse_fred_payload(series_id, response.read(), api_json=True)
    query = {"id": series_id}
    if observation_start:
        query["cosd"] = observation_start
    request = urllib.request.Request(FRED_CSV + "?" + urllib.parse.urlencode(query),
                                     headers={"User-Agent": "options-intelligence-macro/1.0"})
    with urlopen(request, timeout=timeout) as response:
        return parse_fred_payload(series_id, response.read(), api_json=False)


def unavailable_series(series_id: str, reason: str) -> list[dict]:
    spec = SERIES_REGISTRY[series_id]
    return [unavailable_observation(series_id, source="FRED", frequency=spec["frequency"],
                                    units=spec["units"], reason=reason,
                                    source_url=f"https://fred.stlouisfed.org/series/{series_id}")]
