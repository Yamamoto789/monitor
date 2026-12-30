"""Shared LETF history and dataset, plus the agent-facing builders on top of it.

The stores, provider and refresh rules are decided here.  The builders are
imported from ``letf`` so that every endpoint has one stable import path.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

from data_sources.leveraged_etf import enrich_underlying_market_context, load_leveraged_etf_provider
from letf.point_in_time import mask_future_context
from data_sources.publication import is_available_at, parse_market_timestamp
from letf.agent_docs import agent_manifest, agent_markdown, openapi_document
from letf.records import row_day, row_ticker
from letf.responses import (build_summary, health, select_events, select_normalization,
                            select_series, select_single_stock, select_state)
from letf.universe import apply_split_events_across_gaps, load_versioned_universe
from leverage_observation_store import append_observations, merge_observations, read_observations
from market_calendar import is_us_session
from monitor_cache import SnapshotCache
from single_stock_leverage import calculate_dataset


__all__ = [
    "agent_manifest", "agent_markdown", "build_summary", "health", "load_leverage_dataset",
    "load_leverage_history", "openapi_document", "select_events", "select_normalization",
    "select_series", "select_single_stock", "select_state",
]

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"
INPUT_CONFIG = CONFIG_DIR / "leveraged_etf_inputs.json"
EPISODE_CONFIG = CONFIG_DIR / "leverage_episode_params.json"
OBSERVATION_STORE = ROOT_DIR / "runtime" / "leveraged_etf_observations.json"
SCHEDULED_OBSERVATION_STORE = ROOT_DIR / "runtime" / "leveraged_etf_observations_v1.json"
PROVIDER_HEALTH_STORE = ROOT_DIR / "runtime" / "leveraged_etf_provider_health.json"
LIVE_PROVIDER_TTL_SECONDS = 300
_LIVE_PROVIDER_CACHE = SnapshotCache(capacity=4)


def _config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def provider_location(provider: dict) -> str | None:
    return (provider.get("csv_path") or provider.get("export_path") or provider.get("url")
            or provider.get("url_template"))


def provider_diagnostics(config: dict) -> list[dict]:
    """Describe every configured provider before anything is fetched."""
    diagnostics = []
    for item in config.get("providers", []):
        provider_type, path = item.get("type"), provider_location(item)
        diagnostics.append({
            "provider_type": provider_type, "enabled": bool(item.get("enabled")),
            "configured": bool(path) or provider_type == "manual_upload",
            "status": "DISABLED" if not item.get("enabled") else "CONFIGURED" if path else "MISCONFIGURED",
            "reason": ("provider disabled in leveraged_etf_inputs.json" if not item.get("enabled") else
                       None if path else f"{provider_type} enabled without a point-in-time export path"),
            "last_success": None, "latest_observation": None,
            "available_at": None, "last_fetch_error": None,
        })
    return diagnostics


def provider_result(provider: dict, loaded: dict) -> dict:
    """Return the diagnostic fields produced by one load attempt."""
    if loaded.get("status") != "AVAILABLE":
        reason = loaded.get("reason") or "provider fetch failed"
        return {"status": "UNAVAILABLE", "reason": reason, "last_fetch_error": reason,
                "available_tickers": loaded.get("available_tickers", []),
                "partial_errors": loaded.get("errors", {}),
                "source_url": loaded.get("source_url") or (
                    provider.get("url") or provider.get("url_template"))}
    rows = loaded["rows"]
    return {"status": loaded.get("provider_health_status", "AVAILABLE"),
            "reason": "Some configured tickers failed" if loaded.get("errors") else None,
            "last_success": datetime.now(timezone.utc).isoformat(),
            "latest_observation": max(map(row_day, rows), default=None),
            "available_at": max((row.get("available_at") or "" for row in rows), default=None),
            "last_fetch_error": None,
            "available_tickers": loaded.get("available_tickers"),
            "coverage_ratio": loaded.get("coverage_ratio"),
            "partial_errors": loaded.get("errors", {})}


def expected_observation_date(now: datetime) -> str:
    """Latest US session whose New York calendar day has fully ended."""
    day = now.astimezone(ZoneInfo("America/New_York")).date() - timedelta(days=1)
    while not is_us_session(day):
        day -= timedelta(days=1)
    return day.isoformat()


def stale_tickers(rows: list[dict], provider: dict | None, now: datetime) -> list[str]:
    """List expected funds without an observation for the latest ended session."""
    expected = expected_observation_date(now)
    latest: dict[str, str] = {}
    for row in rows:
        latest[row_ticker(row)] = max(latest.get(row_ticker(row), ""), row_day(row))
    wanted = {str(item).upper() for item in (provider or {}).get("tickers") or latest}
    terminated = {product["ticker"] for product in load_versioned_universe().get("products", [])
                  if product.get("termination_date") and product["termination_date"] < expected}
    return sorted(ticker for ticker in wanted - terminated if latest.get(ticker, "") < expected)


def _capture_official_observations(rows: list[dict], path: Path) -> None:
    """Accumulate genuine issuer snapshots only after their PIT availability.

    The issuer endpoint can legitimately still expose Friday's trade-date file
    on a weekend or before Monday's file is published.  Persisting that exact
    dated issuer snapshot is not historical reconstruction, so it is allowed
    once ``available_at`` has passed.  The store itself rejects an observation
    older than the newest date already captured for the same ticker, and polling
    an unchanged file keeps the time it was first seen.
    """
    now = datetime.now(timezone.utc)
    known = [row for row in rows if row.get("source_quality") == "issuer"
             and is_available_at(row.get("available_at"), now)]
    if known:
        append_observations(known, path, fetched_at=now)


def _fetch_network_provider(provider: dict) -> dict:
    """Fetch once per TTL, even when several endpoints need the same refresh."""
    def fetch() -> dict:
        loaded = load_leveraged_etf_provider(provider)
        if loaded.get("status") != "AVAILABLE":
            return loaded
        rows, _returns, context = enrich_underlying_market_context(
            loaded["rows"], completed_only=True)
        return {**loaded, "rows": rows, "market_context_diagnostics": context}

    return _LIVE_PROVIDER_CACHE.get(
        json.dumps(provider, sort_keys=True), LIVE_PROVIDER_TTL_SECONDS, fetch)


def _latest_returns(rows: list[dict]) -> dict[str, float]:
    """Return each underlying's move on its own latest observed session."""
    latest: dict[str, tuple[str, float | None]] = {}
    for row in rows:
        key, day, value = row["underlying_key"], row["observation_date"], row.get("underlying_return_today")
        known_day, known_value = latest.get(key, ("", None))
        if day > known_day or (day == known_day and known_value is None):
            latest[key] = (day, value)
    return {key: value for key, (_day, value) in latest.items() if value is not None}


def _latest_day(rows: list[dict]) -> str | None:
    return max(map(row_day, rows), default=None)


class _Selection(NamedTuple):
    """Rows chosen from one input path and how they were obtained."""

    rows: list[dict]
    provider_type: str | None
    reason: str | None
    diagnostics: list[dict]
    ingestion: dict
    context: dict | None = None


def _select_user_csv(csv_path: str, config: dict, cutoff: Callable[[], datetime]) -> _Selection:
    provider = {"type": "local_csv", "csv_path": csv_path}
    loaded = load_leveraged_etf_provider(provider)
    return _Selection(
        rows=merge_observations(loaded.get("rows") or [], as_of=cutoff()),
        provider_type="local_csv", reason=loaded.get("reason"),
        diagnostics=[*provider_diagnostics(config), {
            "provider_type": "local_csv", "enabled": True, "configured": True,
            "source": "LEVERAGED_ETF_CSV", **provider_result(provider, loaded)}],
        ingestion={"mode": "USER_CSV"})


def _updated_diagnostics(diagnostics: list[dict], provider: dict, loaded: dict) -> list[dict]:
    result = provider_result(provider, loaded)
    return [{**item, **result} if item.get("provider_type") == provider.get("type") else item
            for item in diagnostics]


def _select_stored(config: dict, *, live: bool, clock: Callable[[], datetime],
                   cutoff: Callable[[], datetime]) -> _Selection:
    """Merge both stores and refresh them when a live query still misses a session."""
    provider = next((item for item in config.get("providers", []) if item.get("enabled")), None)
    scheduled = read_observations(SCHEDULED_OBSERVATION_STORE)
    captured = read_observations(OBSERVATION_STORE)
    rows = merge_observations(scheduled, captured, as_of=cutoff())
    collector_health = _config(PROVIDER_HEALTH_STORE)
    diagnostics = collector_health.get("providers") or provider_diagnostics(config)
    ingestion = {
        "mode": "SCHEDULED_IMMUTABLE_STORE" if scheduled else "LEGACY_LIVE_FALLBACK",
        "collector_run_at": collector_health.get("collector_run_at"),
        "scheduled_latest_observation": _latest_day(scheduled),
        "captured_latest_observation": _latest_day(captured)}
    provider_type, reason, context = (provider or {}).get("type"), None, None
    if rows:
        provider_type = "scheduled_immutable_store" if scheduled else "captured_observation_store"
    is_file = bool(provider and (provider.get("csv_path") or provider.get("export_path")))
    if provider is None:
        reason = ("No leveraged-ETF provider is enabled; issuer/licensed/reliable/local/manual "
                  "inputs are all unavailable")
    elif is_file or (live and (not rows or stale_tickers(rows, provider, clock()))):
        loaded = load_leveraged_etf_provider(provider) if is_file else _fetch_network_provider(provider)
        reason, context = loaded.get("reason"), loaded.get("market_context_diagnostics")
        ingestion["live_refresh"] = loaded.get("status")
        diagnostics = _updated_diagnostics(diagnostics, provider, loaded)
        if loaded.get("status") == "AVAILABLE":
            if not is_file:
                try:
                    _capture_official_observations(loaded["rows"], OBSERVATION_STORE)
                    ingestion["api_created_observation"] = provider["type"] == "direxion_holdings"
                except (OSError, ValueError) as exc:
                    ingestion["capture_error"] = str(exc)
            rows = merge_observations(scheduled, captured, loaded["rows"], as_of=cutoff())
            provider_type = loaded.get("provider_type", provider["type"])
    if live:
        ingestion["stale_tickers"] = stale_tickers(rows, provider, clock())
    if not scheduled or ingestion.get("stale_tickers"):
        ingestion["warning"] = ("Run scripts/collect_single_stock_letf.py on a schedule for the "
                                "production PIT path.")
    return _Selection(rows, provider_type, reason, diagnostics, ingestion, context)


def load_leverage_history(*, as_of: str | None = None, now: datetime | None = None) -> dict:
    """Load the one point-in-time LETF history shared by every consumer.

    Priority: an explicit ``LEVERAGED_ETF_CSV`` is used alone.  Otherwise the
    scheduled and API-captured stores are merged, and the configured provider
    is asked only for sessions they still miss.  A failed refresh keeps the
    stored history.  A past ``as_of`` never triggers a network request.
    """
    requested = parse_market_timestamp(as_of) if as_of is not None else None

    def clock() -> datetime:
        return now or datetime.now(timezone.utc)

    # Read again after a fetch: rows fetched just now are known only from then on.
    def cutoff() -> datetime:
        return clock() if requested is None else min(requested, clock())

    live = requested is None or requested >= clock()
    config = _config(INPUT_CONFIG)
    csv_path = os.environ.get("LEVERAGED_ETF_CSV")
    selection = (_select_user_csv(csv_path, config, cutoff) if csv_path else
                 _select_stored(config, live=live, clock=clock, cutoff=cutoff))
    rows, context = selection.rows, selection.context
    if rows:
        rows = apply_split_events_across_gaps(rows)
        if live and context is None:
            rows, _returns, context = enrich_underlying_market_context(rows, fetched_at=now)
    effective_cutoff = cutoff()
    rows = [mask_future_context(row, effective_cutoff) for row in rows]
    return {
        "status": "AVAILABLE" if rows else "UNAVAILABLE",
        "reason": None if rows else (
            selection.reason or "No point-in-time eligible leveraged-ETF observations"),
        "rows": rows, "underlying_returns": _latest_returns(rows),
        "as_of": effective_cutoff.isoformat(), "requested_as_of": as_of,
        "provider_type": selection.provider_type,
        "provider_diagnostics": selection.diagnostics,
        "market_context_diagnostics": context,
        "ingestion": {
            "api_created_observation": False, "live_refresh": "NOT_REQUIRED",
            "priority": ["LEVERAGED_ETF_CSV", "scheduled + captured stores", "configured provider"],
            **selection.ingestion},
    }


def load_leverage_dataset(*, rows: list[dict] | None = None, as_of: str | None = None,
                          underlying_returns: dict[str, float] | None = None,
                          history: dict | None = None) -> dict:
    """Calculate every underlying from ``rows`` or from the shared history.

    Pass the result to ``leveraged_etf_view`` for a single-target projection
    built from the same observations.
    """
    if rows is not None:
        return {
            **calculate_dataset(rows, as_of=as_of, underlying_returns=underlying_returns,
                                episode_config=_config(EPISODE_CONFIG)),
            "provider_type": "in_memory",
            "provider_diagnostics": [{"provider_type": "in_memory", "enabled": True,
                                      "configured": True, "status": "AVAILABLE", "reason": None}],
            "ingestion": {"mode": "IN_MEMORY", "api_created_observation": False}}
    history = history or load_leverage_history(as_of=as_of)
    overrides = {key: value for key, value in (underlying_returns or {}).items() if value is not None}
    result = calculate_dataset(
        history["rows"], as_of=history["as_of"],
        underlying_returns={**history["underlying_returns"], **overrides},
        episode_config=_config(EPISODE_CONFIG))
    if result["status"] != "AVAILABLE":
        result["reason"] = history["reason"] or result["reason"]
        result["providers"] = ["issuer_data", "licensed_api", "reliable_api", "local_csv", "manual_upload"]
    else:
        result["point_in_time"]["requested_as_of"] = history["requested_as_of"]
    result.update({key: history[key] for key in ("provider_type", "provider_diagnostics", "ingestion")})
    if history["market_context_diagnostics"] is not None:
        result["underlying_return_diagnostics"] = history["market_context_diagnostics"]
        result["underlying_market_context_diagnostics"] = history["market_context_diagnostics"]
    return result
