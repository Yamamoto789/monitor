#!/usr/bin/env python3
"""Collect leveraged-ETF issuer snapshots into the immutable observation store.

Every enabled network provider in ``config/leveraged_etf_inputs.json`` is
fetched once.  Same-session return, 20D volatility and 20D dollar ADV are saved
with each issuer row, using completed market bars only.  Re-running is safe: an
unchanged file is a duplicate, a changed one becomes a new revision.

Usage:
    python3 scripts/collect_single_stock_letf.py              # fetch now
    python3 scripts/collect_single_stock_letf.py --if-stale   # fetch only when a session is missing

cron example (hourly on weekdays and Saturday morning, local time):
    15 * * * 1-6 cd /path/to/monitor && python3 scripts/collect_single_stock_letf.py --if-stale

Exit status is 0 when the store holds this run's data, 1 when every provider
failed or the store could not be written.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "src"))

import leverage_api  # noqa: E402
from data_sources.leveraged_etf import (MARKET_CONTEXT_REQUIRED,  # noqa: E402
                                        enrich_underlying_market_context,
                                        load_leveraged_etf_provider)
from leverage_observation_store import (append_observations, latest_revisions,  # noqa: E402
                                        read_observations)

HEALTH_SCHEMA_VERSION = "leveraged-etf-provider-health/1.0"


def is_due(rows: list[dict], provider: dict, now: datetime) -> bool:
    """Return whether a session or its market context is still missing."""
    if not rows or leverage_api.stale_tickers(rows, provider, now):
        return True
    latest = {row["ticker"]: row for row in rows}
    return any(row.get(field) is None for row in latest.values() for field in MARKET_CONTEXT_REQUIRED)


def _write_health(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def collect(*, config: dict | None = None, store: Path | None = None, health: Path | None = None,
            if_stale: bool = False, now: datetime | None = None) -> dict:
    """Run one collection and return the same report that is written to disk."""
    config = config if config is not None else leverage_api._config(leverage_api.INPUT_CONFIG)
    store = store or leverage_api.SCHEDULED_OBSERVATION_STORE
    health = health or leverage_api.PROVIDER_HEALTH_STORE
    started = now or datetime.now(timezone.utc)
    previous = {item.get("provider_type"): item
                for item in leverage_api._config(health).get("providers", [])}
    # User exports are read directly by the API and carry their own history.
    providers = [item for item in config.get("providers", []) if item.get("enabled")
                 and not (item.get("csv_path") or item.get("export_path"))
                 and item.get("type") != "manual_upload"]
    stored = latest_revisions(read_observations(store))
    if if_stale and providers and not any(is_due(stored, item, started) for item in providers):
        return {"status": "UP_TO_DATE", "collector_run_at": started.isoformat(),
                "latest_observation": max(row["observation_date"] for row in stored)}

    diagnostics = {item["provider_type"]: item for item in leverage_api.provider_diagnostics(config)}
    totals: dict = {"inserted": 0, "duplicate_count": 0, "rejected": []}
    contexts, succeeded = {}, 0
    for provider in providers:
        provider_type = provider["type"]
        try:
            loaded = load_leveraged_etf_provider(provider)
            result = leverage_api.provider_result(provider, loaded)
            if loaded.get("status") == "AVAILABLE":
                rows, _returns, contexts[provider_type] = enrich_underlying_market_context(
                    loaded["rows"], completed_only=True)
                written = append_observations(rows, store, fetched_at=now)
                totals["inserted"] += len(written["inserted"])
                totals["duplicate_count"] += written["duplicate_count"]
                totals["rejected"].extend(written["rejected"])
                succeeded += written["status"] == "AVAILABLE"
        except Exception as exc:  # one provider must not stop the others
            result = {"status": "UNAVAILABLE", "reason": str(exc), "last_fetch_error": str(exc)}
        # A failed run keeps what the last successful run established.
        last_known = {key: (previous.get(provider_type) or {}).get(key)
                      for key in ("last_success", "latest_observation", "available_at")}
        diagnostics[provider_type] = {**diagnostics[provider_type], **last_known, **result}

    observations = read_observations(store)
    degraded = any(diagnostics[item["type"]]["status"] != "AVAILABLE" for item in providers)
    report = {
        "schema_version": HEALTH_SCHEMA_VERSION,
        "collector_run_at": started.isoformat(),
        "status": "UNAVAILABLE" if not succeeded else "DEGRADED" if degraded else "AVAILABLE",
        "providers": list(diagnostics.values()),
        "market_context": contexts,
        **totals,
        "observation_count": len(observations),
        "latest_observation": max(
            (row.get("observation_date") or "" for row in observations), default=None),
    }
    _write_health(health, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect leveraged-ETF issuer snapshots.")
    parser.add_argument("--if-stale", action="store_true",
                        help="skip the network when the latest ended session is already complete")
    report = collect(if_stale=parser.parse_args(argv).if_stale)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["status"] == "UNAVAILABLE" else 0


if __name__ == "__main__":
    raise SystemExit(main())
