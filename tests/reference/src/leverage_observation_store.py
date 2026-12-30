"""Immutable, revision-aware storage for point-in-time LETF observations."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from snapshot_io import exclusive_update

from data_sources.publication import is_available_at, normalize_utc, parse_market_timestamp
from letf.methodology import METHODOLOGY
from letf.records import MARKET_CONTEXT_VALUE_FIELDS, normalize_record, payload_hash


SCHEMA_VERSION = "leveraged-etf-observation-store/1.0"
REQUIRED_FIELDS = (
    "ticker", "underlying_key", "observation_date", "available_at", "published_at",
    "nav", "shares_outstanding", "aum_usd", "leverage", "split_adjustment_factor",
    "source", "source_quality",
)
# Describes when or how a row was stored, not what the provider reported.
_STORAGE_FIELDS = {
    "fetched_at", "revision_number", "revision_status", "supersedes_observation_id",
    "observation_id", "payload_hash", "schema_version", "methodology_version",
    "raw_provider_identifier", "available_at", "first_observed_at",
}
_CONTEXT_FIELDS = {
    *MARKET_CONTEXT_VALUE_FIELDS, "volatility_as_of", "latest_completed_session",
    "volatility_source", "liquidity_observation_date", "liquidity_available_at",
    "liquidity_source", "market_context_symbol", "market_context_fetched_at",
}
_CONTEXT_STAMPS = ("market_context_fetched_at", "liquidity_available_at")
_EPOCH = "1970-01-01T00:00:00Z"


def _payload_hash(row: dict) -> str:
    """Hash provider content, so polling an unchanged file is not a revision."""
    joined = bool(row.get("market_context_fetched_at"))
    return payload_hash({
        key: value for key, value in row.items()
        if value is not None and key not in _STORAGE_FIELDS
        and not (key in _CONTEXT_FIELDS and (joined or key == "volatility_as_of"))})


def _has_new_context(row: dict, stored: dict) -> bool:
    return any(row.get(field) is not None and stored.get(field) is None
               for field in MARKET_CONTEXT_VALUE_FIELDS)


def _keep_context(row: dict, *others: dict) -> dict:
    """Fill market context missing from ``row`` with context of the same session."""
    for other in others:
        if not other.get("market_context_fetched_at") or not _has_new_context(other, row):
            continue
        merged = {**row, **{field: other[field] for field in _CONTEXT_FIELDS
                            if row.get(field) is None and other.get(field) is not None}}
        if row.get("daily_sigma20") is None:
            merged["volatility_as_of"] = other.get("volatility_as_of")
        for stamp in _CONTEXT_STAMPS:
            known = [item[stamp] for item in (row, other) if item.get(stamp)]
            merged[stamp] = max(known, key=normalize_utc, default=None)
        row = merged
    return row


def _parse_store(text: str) -> list[dict]:
    payload = json.loads(text)
    rows = payload.get("observations", []) if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("observation store has no observation list")
    return rows


def read_observations(path: Path) -> list[dict]:
    try:
        return _parse_store(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def append_observations(rows: list[dict], path: Path, *,
                        fetched_at: str | datetime | None = None) -> dict:
    """Append unseen observations and genuine revisions; never rewrite a row.

    An unreadable store raises instead of being replaced by today's rows.
    """
    with exclusive_update(path):
        return _append_locked(rows, path, fetched_at or datetime.now(timezone.utc))


def _timing_error(row: dict, fetched_at: datetime) -> str | None:
    """Explain why a row could not have been known when it was fetched."""
    if not is_available_at(row["available_at"], fetched_at):
        return "available_at is later than fetched_at"
    if row["observation_date"] > fetched_at.date().isoformat():
        return "observation_date is later than fetched_at"
    if any(row.get(stamp) and not is_available_at(row[stamp], fetched_at) for stamp in _CONTEXT_STAMPS):
        return "market context is later than fetched_at"
    return None


def _revision_status(row: dict, previous: dict | None) -> str | None:
    """Classify a row against the latest revision only; ``None`` is a duplicate.

    A provider that reverts to an earlier value has published another revision.
    """
    if previous is None:
        return "ORIGINAL"
    if _payload_hash(row) != _payload_hash(previous):
        return "PROVIDER_REVISION"
    return "CONTEXT_SUPPLEMENT" if _has_new_context(row, previous) else None


def _storage_fields(row: dict, previous: dict | None) -> dict:
    """Identify one revision by its content and its position in the chain."""
    digest = _payload_hash(row)
    revision = _revision_number(previous) + 1 if previous else 1
    identity = f"{row['ticker']}|{row['source']}|{row['observation_date']}|{digest}"
    if revision > 1:
        identity = f"{identity}|{revision}"
    return {"schema_version": SCHEMA_VERSION,
            "methodology_version": METHODOLOGY["methodology_version"],
            "payload_hash": digest,
            "observation_id": hashlib.sha256(identity.encode()).hexdigest(),
            "revision_number": revision,
            "supersedes_observation_id": previous.get("observation_id") if previous else None}


def _write_store(path: Path, observations: list[dict]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"schema_version": SCHEMA_VERSION,
                                 "observations": observations}, ensure_ascii=False, indent=2) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def _append_locked(rows: list[dict], path: Path, fetched_at: str | datetime) -> dict:
    fetched_dt = parse_market_timestamp(fetched_at)
    try:
        output = _parse_store(path.read_text(encoding="utf-8")) if path.exists() else []
    except ValueError as exc:
        raise ValueError(f"observation store {path} is unreadable; refusing to overwrite it") from exc
    newest: dict[tuple, dict] = {}
    latest_dates: dict[str, str] = {}

    def index(item: dict) -> None:
        ticker, observed = item.get("ticker"), str(item.get("observation_date") or "")
        if not ticker or not observed:
            return
        key = (ticker, item.get("source"), observed)
        if key not in newest or _revision_number(item) > _revision_number(newest[key]):
            newest[key] = item
        latest_dates[ticker] = max(observed, latest_dates.get(ticker, ""))

    for item in output:
        index(item)
    inserted, rejected, normalized, duplicate_count = [], [], [], 0
    for raw in rows:
        try:
            normalized.append((normalize_record(raw), raw))
        except ValueError as exc:
            rejected.append({"ticker": raw.get("ticker") or raw.get("symbol"), "reason": str(exc)})
    normalized.sort(key=lambda pair: (pair[0]["observation_date"], pair[0]["ticker"]))
    for row, raw in normalized:
        ticker, observed = row["ticker"], row["observation_date"]
        previous = newest.get((ticker, row["source"], observed))
        reason = _timing_error(row, fetched_dt)
        if reason is None and previous is None and observed < latest_dates.get(ticker, ""):
            reason = "current snapshot cannot backfill an older PIT date"
        if reason:
            rejected.append({"ticker": ticker, "reason": reason})
            continue
        comparable = normalize_record(previous) if previous else None
        status = _revision_status(row, comparable)
        if status is None:
            duplicate_count += 1
            continue
        if comparable:
            row = _keep_context(row, comparable)
        stored = {**row, **_storage_fields(row, previous), "revision_status": status,
                  "raw_provider_identifier": raw.get("raw_provider_identifier") or ticker,
                  "fetched_at": fetched_dt.isoformat()}
        if any(stored.get(field) is None for field in REQUIRED_FIELDS):
            rejected.append({"ticker": ticker, "reason": "normalized observation is incomplete"})
            continue
        output.append(stored)
        index(stored)
        inserted.append(stored["observation_id"])
    output.sort(key=lambda item: (item.get("observation_date") or "", item.get("ticker") or "",
                                  int(item.get("revision_number") or 0)))
    if inserted:
        _write_store(path, output)
    return {"status": "AVAILABLE" if inserted or duplicate_count else "UNAVAILABLE",
            "inserted": inserted, "duplicate_count": duplicate_count, "rejected": rejected,
            "observation_count": len(output), "observations": output}


def _revision_number(row: dict) -> int:
    return int(row.get("revision_number") or 1)


def _known_at(row: dict) -> datetime:
    """When this system could first use a row; older stores lack ``fetched_at``."""
    return normalize_utc(row.get("fetched_at") or row.get("available_at") or _EPOCH)


def latest_revisions(rows: list[dict], as_of: str | datetime | None = None) -> list[dict]:
    """Select the latest revision known as-of without mutating stored history."""
    cutoff = parse_market_timestamp(as_of) if as_of is not None else None
    latest_by_source: dict[tuple, tuple[tuple[datetime, int], dict]] = {}
    for row in rows:
        if cutoff is not None:
            if not (row.get("fetched_at") or row.get("available_at")) or _known_at(row) > cutoff:
                continue
            if row.get("available_at") and not is_available_at(row["available_at"], cutoff):
                continue
        key = (row.get("ticker"), row.get("source"), row.get("observation_date"))
        candidate = (_known_at(row), _revision_number(row))
        incumbent = latest_by_source.get(key)
        if incumbent is None or candidate > incumbent[0]:
            latest_by_source[key] = (candidate, row)
    quality_rank = {"official": 5, "issuer": 5, "licensed": 4, "reliable_api": 3,
                    "local_csv": 2, "user_supplied": 1, "manual": 1, "unknown": 0}
    selected: dict[tuple, tuple[tuple[int, datetime], dict]] = {}
    for (known_at, _revision), row in latest_by_source.values():
        identity = (row.get("ticker"), row.get("observation_date"))
        rank = (quality_rank.get(str(row.get("source_quality") or "unknown").lower(), 0), known_at)
        if identity not in selected or rank > selected[identity][0]:
            selected[identity] = (rank, row)
    return sorted((row for _rank, row in selected.values()), key=lambda row: (
        row.get("observation_date") or "", row.get("ticker") or ""))


def merge_observations(*groups: list[dict], as_of: str | datetime) -> list[dict]:
    """Merge histories into one row per fund and session as known at ``as_of``.

    The latest known issuer revision wins whichever history holds it.  Market
    context stored with another revision of the same session is kept.
    """
    cutoff = parse_market_timestamp(as_of)
    normalized = [normalize_record(row) for group in groups for row in group]
    contexts: dict[tuple, list[dict]] = {}
    for row in normalized:
        if row.get("market_context_fetched_at") and _known_at(row) <= cutoff and is_available_at(
                row["market_context_fetched_at"], cutoff):
            contexts.setdefault((row["ticker"], row["observation_date"]), []).append(row)
    return [_keep_context(row, *sorted(contexts.get((row["ticker"], row["observation_date"]), []),
                                       key=_known_at, reverse=True))
            for row in latest_revisions(normalized, cutoff)]
