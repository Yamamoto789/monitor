"""New York Fed Standing Repo Facility provider and daily aggregator."""

from __future__ import annotations

import json
import math
import urllib.request
from data_sources.http_client import urlopen
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

from data_sources.observations import Observation, unavailable_observation


NYFED_SRF_URL = "https://markets.newyorkfed.org/api/rp/repo/all/results/last/250.json"
NEW_YORK = ZoneInfo("America/New_York")


def _published_at(raw: dict, operation_date: str) -> str | None:
    value = raw.get("lastUpdated") or raw.get("published_at")
    if value:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=NEW_YORK)
            return parsed.isoformat()
        except ValueError:
            pass
    release = raw.get("releaseTime")
    if release and operation_date:
        try:
            if "T" in str(release):
                parsed = datetime.fromisoformat(str(release).replace("Z", "+00:00"))
                return parsed.isoformat()
            return datetime.fromisoformat(f"{operation_date}T{str(release)[:5]}:00").replace(
                tzinfo=NEW_YORK).isoformat()
        except ValueError:
            return None
    return None


def parse_srf_operations(rows: list[dict]) -> list[dict]:
    """Aggregate all same-day SRF operations and convert API dollars to USD mn."""
    grouped: dict[str, list[dict]] = defaultdict(list)
    for raw in rows:
        operation_date = str(raw.get("operationDate") or raw.get("operation_date") or "")[:10]
        try:
            if raw.get("totalAmtAccepted") is None:
                continue
            amount_usd = float(raw["totalAmtAccepted"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(amount_usd) or amount_usd < 0:
            continue
        published = _published_at(raw, operation_date)
        if operation_date and published:
            grouped[operation_date].append({**raw, "_amount_usd": amount_usd, "_published": published})
    output = []
    for operation_date, operations in grouped.items():
        total_usd = sum(row["_amount_usd"] for row in operations)
        published = max(row["_published"] for row in operations)
        output.append(Observation(
            value=total_usd / 1_000_000, observation_date=operation_date,
            published_at=published, frequency="daily aggregate", units="USD millions",
            source="Federal Reserve Bank of New York", series_id="SRF_TAKEUP",
            source_url=NYFED_SRF_URL, stale=False, age_days=None,
            quality="official_public", metadata={
                "operation_count": len(operations), "amount_input_units": "USD",
                "aggregation": "sum(totalAmtAccepted) across all repo operations by operationDate",
                "operation_ids": [row.get("operationId") for row in operations],
                "fresh_days": 4,
            },
        ).as_dict())
    return sorted(output, key=lambda row: row["observation_date"])


def parse_srf_payload(payload: str | bytes) -> list[dict]:
    data = json.loads(payload)
    operations = (data.get("repo") or {}).get("operations")
    if not isinstance(operations, list):
        raise ValueError("NY Fed repo payload did not contain repo.operations")
    return parse_srf_operations(operations)


def fetch_srf_operations(*, timeout: int = 10) -> list[dict]:
    request = urllib.request.Request(NYFED_SRF_URL, headers={"User-Agent": "options-intelligence-macro/1.0"})
    with urlopen(request, timeout=timeout) as response:
        return parse_srf_payload(response.read())


def unavailable_srf(reason: str = "NY Fed SRF operation feed not fetched") -> list[dict]:
    return [unavailable_observation("SRF_TAKEUP", source="Federal Reserve Bank of New York",
                                    frequency="daily aggregate", units="USD millions", reason=reason,
                                    source_url=NYFED_SRF_URL)]
