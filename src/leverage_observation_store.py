"""Immutable, revision-aware storage for point-in-time LETF observations."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from data_sources.publication import is_available_at, parse_market_timestamp
from single_stock_leverage import normalize_record


SCHEMA_VERSION = "leveraged-etf-observation-store/1.0"
METHODOLOGY_VERSION = "us-letf-leverage/3.0"
REQUIRED_FIELDS = (
    "ticker", "underlying_key", "observation_date", "available_at", "published_at",
    "nav", "shares_outstanding", "aum_usd", "leverage", "split_adjustment_factor",
    "source", "source_quality",
)


def _payload_hash(row: dict) -> str:
    payload = {key: row.get(key) for key in sorted(row) if key not in {
        "fetched_at", "revision_number", "revision_status", "supersedes_observation_id",
        "observation_id", "payload_hash",
    }}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def read_observations(path: Path) -> list[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return payload.get("observations", []) if isinstance(payload, dict) else payload


def append_observations(rows: list[dict], path: Path, *,
                        fetched_at: str | datetime | None = None) -> dict:
    fetched = fetched_at or datetime.now(timezone.utc)
    fetched_dt = parse_market_timestamp(fetched)
    fetched_iso = fetched_dt.isoformat()
    existing = read_observations(path)
    output = list(existing)
    inserted, duplicate, rejected = [], [], []
    for raw in rows:
        try:
            row = normalize_record(raw)
        except ValueError as exc:
            rejected.append({"ticker": raw.get("ticker") or raw.get("symbol"), "reason": str(exc)})
            continue
        if not is_available_at(row["available_at"], fetched_dt):
            rejected.append({"ticker": row["ticker"], "reason": "available_at is later than fetched_at"})
            continue
        key = (row["ticker"], row["source"], row["observation_date"])
        same_key = [item for item in output if (
            item.get("ticker"), item.get("source"), item.get("observation_date")) == key]
        digest = _payload_hash(row)
        if any(item.get("payload_hash") == digest for item in same_key):
            duplicate.append(row["ticker"])
            continue
        latest_date = max((str(item.get("observation_date") or "") for item in output
                           if item.get("ticker") == row["ticker"]), default="")
        if latest_date and row["observation_date"] < latest_date and not same_key:
            rejected.append({"ticker": row["ticker"],
                             "reason": "current snapshot cannot backfill an older PIT date"})
            continue
        revision = len(same_key) + 1
        observation_id = hashlib.sha256(
            f"{row['ticker']}|{row['source']}|{row['observation_date']}|{digest}".encode()).hexdigest()
        stored = {**row, "schema_version": SCHEMA_VERSION,
                  "methodology_version": METHODOLOGY_VERSION,
                  "raw_provider_identifier": raw.get("raw_provider_identifier") or row["ticker"],
                  "fetched_at": fetched_iso, "payload_hash": digest,
                  "observation_id": observation_id, "revision_number": revision,
                  "revision_status": "ORIGINAL" if revision == 1 else "PROVIDER_REVISION",
                  "supersedes_observation_id": same_key[-1].get("observation_id") if same_key else None}
        if not all(stored.get(field) is not None for field in REQUIRED_FIELDS):
            rejected.append({"ticker": row["ticker"], "reason": "normalized observation is incomplete"})
            continue
        output.append(stored)
        inserted.append(observation_id)
    output.sort(key=lambda item: (item.get("observation_date") or "", item.get("ticker") or "",
                                  item.get("revision_number") or 0))
    if inserted:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps({"schema_version": SCHEMA_VERSION,
                                         "observations": output}, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        temporary.replace(path)
    return {"status": "AVAILABLE" if inserted or duplicate else "UNAVAILABLE",
            "inserted": inserted, "duplicate_count": len(duplicate), "rejected": rejected,
            "observation_count": len(output), "observations": output}


def latest_revisions(rows: list[dict], as_of: str | datetime | None = None) -> list[dict]:
    """Select the latest revision known as-of without mutating stored history."""
    cutoff = parse_market_timestamp(as_of) if as_of is not None else None
    latest_by_source = {}
    for row in rows:
        if cutoff is not None:
            fetched_at = row.get("fetched_at")
            if not fetched_at or parse_market_timestamp(fetched_at) > cutoff:
                continue
            if row.get("available_at") and not is_available_at(row["available_at"], cutoff):
                continue
        key = (row.get("ticker"), row.get("source"), row.get("observation_date"))
        candidate = (parse_market_timestamp(row.get("fetched_at") or "1970-01-01T00:00:00Z"),
                     int(row.get("revision_number") or 1))
        incumbent = latest_by_source.get(key)
        incumbent_rank = ((parse_market_timestamp(incumbent.get("fetched_at") or "1970-01-01T00:00:00Z"),
                           int(incumbent.get("revision_number") or 1))
                          if incumbent else (datetime.min.replace(tzinfo=timezone.utc), 0))
        if candidate > incumbent_rank:
            latest_by_source[key] = row
    quality_rank = {"official": 5, "issuer": 5, "licensed": 4, "reliable_api": 3,
                    "local_csv": 2, "user_supplied": 1, "manual": 1, "unknown": 0}
    selected = {}
    for row in latest_by_source.values():
        key = (row.get("ticker"), row.get("observation_date"))
        candidate = (quality_rank.get(str(row.get("source_quality") or "unknown").lower(), 0),
                     row.get("fetched_at") or "")
        incumbent = selected.get(key)
        incumbent_rank = ((quality_rank.get(str(incumbent.get("source_quality") or "unknown").lower(), 0),
                           incumbent.get("fetched_at") or "") if incumbent else (-1, ""))
        if candidate > incumbent_rank:
            selected[key] = row
    return sorted(selected.values(), key=lambda row: (
        row.get("observation_date") or "", row.get("ticker") or ""))
