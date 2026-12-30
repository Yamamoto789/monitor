"""Shared immutable revision-as-of storage for point-in-time observations."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from data_sources.publication import normalize_utc
from snapshot_io import exclusive_update, write_snapshot

STORAGE_METADATA_FIELDS = frozenset(
    {
        "revision",
        "record_id",
        "supersedes_record_id",
        "fetched_at",
        "payload_hash",
        "storage_schema_version",
        "stored_at",
        "storage_metadata",
    }
)


def normalize_timestamp(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            raise ValueError("timestamp is required")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError("PIT timestamps must include an explicit timezone")
    return parsed.astimezone(timezone.utc)


class PITVersionedObservationStore:
    """Append immutable revisions and query only revisions known at an instant."""

    schema_version = "pit-versioned-observation-store/1.0"

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        identity_fields: tuple[str, ...] = ("dataset", "entity", "observation_date"),
    ):
        self.path = Path(path) if path else None
        self.identity_fields = identity_fields
        self._memory: list[dict] = []

    def _read(self) -> list[dict]:
        if self.path is None:
            return self._memory
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        records = payload.get("records") if isinstance(payload, dict) else payload
        if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
            raise ValueError(f"Invalid observation archive: {self.path}")
        for row in records:
            if any(row.get(field) in (None, "") for field in self.identity_fields):
                raise ValueError(f"Missing identity in {self.path}")
            normalize_timestamp(row.get("fetched_at") or "")
        return records

    @property
    def records(self) -> list[dict]:
        return deepcopy(self._read())

    def append(self, record: dict, *, fetched_at: str | datetime | None = None) -> dict:
        if self.path is None:
            return self._append(record, fetched_at)
        with exclusive_update(self.path):
            return self._append(record, fetched_at)

    def _append(self, record: dict, fetched_at: str | datetime | None) -> dict:
        original = deepcopy(record)
        fetched = normalize_timestamp(fetched_at or datetime.now(timezone.utc))
        for field in self.identity_fields:
            if original.get(field) in (None, ""):
                raise ValueError(f"PIT identity field is required: {field}")
        identity = tuple(str(original[field]) for field in self.identity_fields)
        records = self._read()
        revisions = [
            row for row in records if tuple(str(row.get(field)) for field in self.identity_fields) == identity
        ]
        payload = {key: value for key, value in original.items() if key not in STORAGE_METADATA_FIELDS}
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False).encode()
        ).hexdigest()
        # Idempotency is relative to the latest state, not the full history.
        # A -> B -> A is an economically meaningful reversion and must append a
        # third revision rather than resurrecting revision 1.
        latest = max(revisions, key=lambda row: int(row.get("revision") or 0)) if revisions else None
        if latest and latest.get("payload_hash") == digest:
            return deepcopy(latest)
        revision = max((int(row.get("revision") or 0) for row in revisions), default=0) + 1
        record_id = hashlib.sha256(("|".join(identity) + f"|{revision}|{digest}").encode()).hexdigest()
        stored = {
            **payload,
            "fetched_at": fetched.isoformat(),
            "revision": revision,
            "payload_hash": digest,
            "record_id": record_id,
            "supersedes_record_id": latest.get("record_id") if latest else None,
        }
        if self.path is not None:
            write_snapshot(self.path, {"schema_version": self.schema_version, "records": [*records, stored]})
        else:
            self._memory.append(stored)
        return deepcopy(stored)

    def query_as_of(self, query_as_of: str | datetime, **filters: object) -> list[dict]:
        cutoff = normalize_timestamp(query_as_of)
        eligible = []
        for row in self._read():
            if normalize_timestamp(row["fetched_at"]) > cutoff:
                continue
            if any(
                normalize_utc(row[key]) > cutoff for key in ("available_at", "published_at") if row.get(key)
            ):
                continue
            if any(row.get(key) != value for key, value in filters.items()):
                continue
            eligible.append(row)
        selected: dict = {}
        for row in eligible:
            identity = tuple(str(row.get(field)) for field in self.identity_fields)
            incumbent = selected.get(identity)
            candidate_rank = (normalize_timestamp(row["fetched_at"]), int(row.get("revision") or 0))
            incumbent_rank = (
                (normalize_timestamp(incumbent["fetched_at"]), int(incumbent.get("revision") or 0))
                if incumbent
                else (datetime.min.replace(tzinfo=timezone.utc), 0)
            )
            if candidate_rank > incumbent_rank:
                selected[identity] = row
        return deepcopy(
            sorted(
                selected.values(),
                key=lambda row: tuple(str(row.get(field)) for field in self.identity_fields),
            )
        )

    def current(self, **filters: object) -> list[dict]:
        return self.query_as_of(datetime.max.replace(tzinfo=timezone.utc), **filters)
