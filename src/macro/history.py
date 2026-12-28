"""Append-only, point-in-time score history for live macro snapshots."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
import os
from datetime import date, datetime, timedelta, timezone
from market_calendar import is_us_session
from pathlib import Path
from snapshot_io import write_snapshot
from threading import Lock


DEFAULT_PATH = Path(__file__).resolve().parent.parent.parent / "runtime" / "macro_score_history.json"
_LOCK = Lock()
_REQUIRED_FIELDS = {
    "timestamp", "date", "score", "level", "effective_coverage", "confidence",
    "methodology_version", "input_snapshot_hash",
}


def input_snapshot_hash(payload: dict) -> str:
    """Hash the economic inputs, excluding volatile delivery diagnostics."""
    components = payload.get("components") or {}
    canonical = {
        name: {
            "score": item.get("score"),
            "observation_date": item.get("observation_date"),
            "available_at": item.get("available_at") or item.get("published_at"),
            "publication_quality": item.get("publication_quality"),
            "metrics": item.get("metrics"),
        }
        for name, item in sorted(components.items())
    }
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class ScoreHistoryStore:
    """Small JSON store whose records are genuine live captures, never reconstructions."""

    def __init__(self, path: str | Path | None = None):
        configured = path or os.getenv("MACRO_SCORE_HISTORY_PATH")
        self.path = Path(configured) if configured else DEFAULT_PATH

    def _read_unlocked(self) -> dict[str, list[dict]]:
        if not self.path.exists():
            return {"macro_score_history": [], "yen_carry_score_history": []}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        for name in ("macro_score_history", "yen_carry_score_history"):
            if not isinstance(data, dict) or not isinstance(data.get(name), list) or any(
                    not isinstance(row, dict) or not row.get("date") for row in data[name]):
                raise ValueError("Invalid score history, file preserved")
        return {
            "macro_score_history": list(data.get("macro_score_history") or []),
            "yen_carry_score_history": list(data.get("yen_carry_score_history") or []),
        }

    def load(self) -> dict[str, list[dict]]:
        with _LOCK:
            return self._read_unlocked()

    @staticmethod
    def _record(snapshot: dict, component: dict | None = None) -> dict | None:
        source = component if component is not None else snapshot
        score = source.get("score")
        if score is None:
            return None
        method = (source.get("methodology") or {}).get("methodology_version")
        confidence = source.get("confidence") or snapshot.get("confidence") or {}
        coverage = (confidence.get("effective_weighted_coverage")
                    if component is None else confidence.get("component_completeness"))
        if coverage is None:
            coverage = confidence.get("data_coverage")
        timestamp = snapshot.get("generated_at") or snapshot.get("as_of_timestamp")
        return {
            "timestamp": timestamp,
            "date": str(snapshot.get("as_of_timestamp") or snapshot.get("as_of"))[:10],
            "score": float(score),
            "level": source.get("level"),
            "effective_coverage": coverage,
            "confidence": confidence.get("overall_confidence"),
            "methodology_version": method,
            "input_snapshot_hash": input_snapshot_hash(
                snapshot if component is None else {"components": component.get("subcomponents") or {}}),
        }

    def capture_live(self, snapshot: dict, *, now: datetime | None = None) -> bool:
        """Persist only a live-today capture; historical as-of calls fail closed."""
        now = now or datetime.now(timezone.utc)
        snapshot_date = str(snapshot.get("as_of_timestamp") or snapshot.get("as_of"))[:10]
        if snapshot_date != now.astimezone(timezone.utc).date().isoformat():
            return False
        macro = self._record(snapshot)
        yen = self._record(snapshot, (snapshot.get("components") or {}).get("yen_carry"))
        if macro is None and yen is None:
            return False
        with _LOCK:
            data = self._read_unlocked()
            changed = False
            for key, record in (("macro_score_history", macro),
                                ("yen_carry_score_history", yen)):
                if record is None or not _REQUIRED_FIELDS <= record.keys():
                    continue
                rows = data[key]
                if rows and rows[-1].get("date") == record["date"]:
                    if rows[-1].get("input_snapshot_hash") == record["input_snapshot_hash"]:
                        continue
                    if (rows[-1].get("effective_coverage") or 0) > (record.get("effective_coverage") or 0):
                        continue
                    rows[-1] = record
                else:
                    rows.append(record)
                data[key] = rows[-2520:]
                changed = True
            if changed:
                write_snapshot(self.path, data, indent=2)
            return changed


def daily_history(rows: list[dict]) -> list[dict]:
    """Return the latest genuine capture for each date in chronological order."""
    by_date = {row["date"]: row for row in rows if row.get("date") and row.get("score") is not None}
    return [by_date[key] for key in sorted(by_date)]


def session_reference(rows: Sequence[float | dict], as_of: str, sessions: int) -> float | None:
    """Use the exact earlier session. Missing captures never shorten the horizon."""
    day = date.fromisoformat(str(as_of)[:10])
    while sessions:
        day -= timedelta(days=1)
        if is_us_session(day):
            sessions -= 1
    for row in reversed(rows):
        if isinstance(row, dict) and row.get("date") == day.isoformat() and row.get("score") is not None:
            return float(row["score"])
    return None
