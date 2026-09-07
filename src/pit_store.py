"""Shared immutable revision-as-of storage for point-in-time observations."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path


STORAGE_METADATA_FIELDS = frozenset({
    "revision", "record_id", "supersedes_record_id", "fetched_at", "payload_hash",
    "storage_schema_version", "stored_at", "storage_metadata",
})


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

    def __init__(self, path: Path | None = None, *,
                 identity_fields: tuple[str, ...] = ("dataset", "entity", "observation_date")):
        self.path = Path(path) if path else None
        self.identity_fields = identity_fields
        self._records = self._read()

    def _read(self) -> list[dict]:
        if self.path is None:
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        records = payload.get("records", []) if isinstance(payload, dict) else payload
        return deepcopy(records) if isinstance(records, list) else []

    def _write(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(json.dumps({"schema_version": self.schema_version,
                                         "records": self._records},
                                        ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        temporary.replace(self.path)

    @property
    def records(self) -> list[dict]:
        return deepcopy(self._records)

    def append(self, record: dict, *, fetched_at: str | datetime | None = None) -> dict:
        original = deepcopy(record)
        fetched = normalize_timestamp(fetched_at or datetime.now(timezone.utc))
        for field in self.identity_fields:
            if original.get(field) in (None, ""):
                raise ValueError(f"PIT identity field is required: {field}")
        identity = tuple(str(original[field]) for field in self.identity_fields)
        revisions = [row for row in self._records
                     if tuple(str(row.get(field)) for field in self.identity_fields) == identity]
        payload = {key: value for key, value in original.items()
                   if key not in STORAGE_METADATA_FIELDS}
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
        # Idempotency is relative to the latest state, not the full history.
        # A -> B -> A is an economically meaningful reversion and must append a
        # third revision rather than resurrecting revision 1.
        latest = max(revisions, key=lambda row: int(row.get("revision") or 0)) if revisions else None
        if latest and latest.get("payload_hash") == digest:
            return deepcopy(latest)
        revision = max((int(row.get("revision") or 0) for row in revisions), default=0) + 1
        record_id = hashlib.sha256(("|".join(identity) + f"|{revision}|{digest}").encode()).hexdigest()
        stored = {**payload, "fetched_at": fetched.isoformat(), "revision": revision,
                  "payload_hash": digest, "record_id": record_id,
                  "supersedes_record_id": latest.get("record_id") if latest else None}
        self._records.append(stored)
        self._write()
        return deepcopy(stored)

    def query_as_of(self, query_as_of: str | datetime, **filters) -> list[dict]:
        cutoff = normalize_timestamp(query_as_of)
        eligible = []
        for row in self._records:
            if normalize_timestamp(row["fetched_at"]) > cutoff:
                continue
            available_at = row.get("available_at")
            if available_at and normalize_timestamp(available_at) > cutoff:
                continue
            if any(row.get(key) != value for key, value in filters.items()):
                continue
            eligible.append(row)
        selected = {}
        for row in eligible:
            identity = tuple(str(row.get(field)) for field in self.identity_fields)
            incumbent = selected.get(identity)
            candidate_rank = (normalize_timestamp(row["fetched_at"]), int(row.get("revision") or 0))
            incumbent_rank = ((normalize_timestamp(incumbent["fetched_at"]), int(incumbent.get("revision") or 0))
                              if incumbent else (datetime.min.replace(tzinfo=timezone.utc), 0))
            if candidate_rank > incumbent_rank:
                selected[identity] = row
        return deepcopy(sorted(selected.values(), key=lambda row: tuple(
            str(row.get(field)) for field in self.identity_fields)))

    def current(self, **filters) -> list[dict]:
        return self.query_as_of(datetime.max.replace(tzinfo=timezone.utc), **filters)
