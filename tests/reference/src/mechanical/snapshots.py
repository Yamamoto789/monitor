"""Persistence and explicit degradation policy for mechanical snapshots."""

import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from snapshot_io import write_snapshot

SNAPSHOT_PATH = Path(__file__).resolve().parents[2] / "runtime" / "mechanical_flow_last_success.json"


def read_last_successful_snapshot(path: Path = SNAPSHOT_PATH) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not payload.get("cta"):
        return None
    for row in (payload.get("data_quality") or {}).get("indicators") or []:
        if row.get("indicator") in {"Momentum 2.0", "Momentum 3.0"}:
            row["indicator"] = "Momentum"
    return payload


def persist_successful_snapshot(payload: dict, path: Path = SNAPSHOT_PATH) -> None:
    """Atomically retain the last real snapshot for provider-outage degradation."""
    write_snapshot(path, payload)


def unavailable_snapshot(fallback: dict | None, exc: Exception) -> dict:
    if not fallback:
        return {
            "schema_version": "mechanical-flow/1.0",
            "status": "UNAVAILABLE",
            "reason": str(exc),
            "warnings": ["Upstream public proxy is unavailable; no neutral value was substituted."],
        }
    result = deepcopy(fallback)
    result.update(
        {
            "status": "DEGRADED_STALE_FALLBACK",
            "live_refresh_failed_at": datetime.now(timezone.utc).isoformat(),
            "live_refresh_error": str(exc),
            "stale_fallback": True,
        }
    )
    result["current_mechanical_state"] = {"state": "UNAVAILABLE", "score": None}
    result["cross_strategy_evidence"] = {}
    for field in ("scenarios", "conditional_amplification", "cta_scenarios"):
        result[field] = []
    result["momentum_rotation"] = {"status": "UNAVAILABLE", "reason": "Stale fallback"}
    result["confidence"] = {}
    quality = result.setdefault("data_quality", {})
    quality["status"] = result["status"]
    for item in quality.get("indicators", []):
        item.update(
            status="STALE_FALLBACK",
            stale=True,
            age_days=None,
            score=None,
            effective_weight_multiplier=0,
        )
    result["warnings"] = list(result.get("warnings") or []) + [
        "Live refresh failed; the last successful real snapshot is shown and explicitly marked stale."
    ]
    return result
