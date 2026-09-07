"""Stable agent-facing API builders for the transparent leverage model."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from datetime import date, datetime, timezone
from pathlib import Path
from threading import Lock

from data_sources.leveraged_etf import (enrich_underlying_market_context,
                                        load_leveraged_etf_provider)
from data_sources.publication import is_available_at
from leverage_observation_store import latest_revisions, read_observations
from single_stock_leverage import calculate_dataset, methodology


CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
INPUT_CONFIG = CONFIG_DIR / "leveraged_etf_inputs.json"
EPISODE_CONFIG = CONFIG_DIR / "leverage_episode_params.json"
OBSERVATION_STORE = Path(__file__).resolve().parent.parent / "runtime" / "leveraged_etf_observations.json"
SCHEDULED_OBSERVATION_STORE = Path(__file__).resolve().parent.parent / "runtime" / "leveraged_etf_observations_v1.json"
PROVIDER_HEALTH_STORE = Path(__file__).resolve().parent.parent / "runtime" / "leveraged_etf_provider_health.json"
_OBSERVATION_LOCK = Lock()


def _config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _capture_official_observations(rows: list[dict], path: Path = OBSERVATION_STORE,
                                   *, now: datetime | None = None) -> list[dict]:
    """Accumulate genuine issuer snapshots only after their PIT availability.

    The issuer endpoint can legitimately still expose Friday's trade-date file
    on a weekend or before Monday's file is published.  Persisting that exact
    dated issuer snapshot is not historical reconstruction, so it is allowed
    once ``available_at`` has passed.  We never insert an observation older
    than the newest date already captured for the same ticker.
    """
    now_value = now or datetime.now(timezone.utc)
    with _OBSERVATION_LOCK:
        try:
            history = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        except (OSError, json.JSONDecodeError):
            history = []
        latest_by_ticker: dict[str, str] = {}
        for row in history:
            ticker = str(row.get("ticker") or row.get("symbol") or "").upper()
            observed = str(row.get("observation_date") or "")[:10]
            if ticker and observed and observed > latest_by_ticker.get(ticker, ""):
                latest_by_ticker[ticker] = observed
        current = []
        for row in rows:
            ticker = str(row.get("ticker") or row.get("symbol") or "").upper()
            observed = str(row.get("observation_date") or "")[:10]
            if (row.get("source_quality") != "issuer" or not ticker or not observed
                    or not is_available_at(row.get("available_at"), now_value)):
                continue
            if observed < latest_by_ticker.get(ticker, ""):
                continue
            current.append(row)
        by_key = {(row.get("ticker") or row.get("symbol"), row.get("observation_date")): row
                  for row in history}
        for row in current:
            by_key[(row.get("ticker") or row.get("symbol"), row.get("observation_date"))] = row
        persisted = sorted(by_key.values(), key=lambda row: (
            row.get("observation_date") or "", row.get("ticker") or row.get("symbol") or ""))
        if current:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(persisted, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
            temporary.replace(path)
        # The current issuer response remains usable even if it has not reached
        # its conservative available_at cutoff; it simply is not persisted into
        # the PIT history until that cutoff has passed.
        response = {(row.get("ticker") or row.get("symbol"), row.get("observation_date")): row
                    for row in persisted}
        for row in rows:
            response[(row.get("ticker") or row.get("symbol"), row.get("observation_date"))] = row
        return sorted(response.values(), key=lambda row: (
            row.get("observation_date") or "", row.get("ticker") or row.get("symbol") or ""))


def _fetch_underlying_returns(rows: list[dict], *, timeout: float = 2.0,
                              global_deadline: float = 2.5) -> tuple[dict[str, float], dict]:
    """Compatibility wrapper for callers that only need same-day returns."""
    _rows, returns, diagnostics = enrich_underlying_market_context(
        rows, timeout=timeout, global_deadline=global_deadline)
    return returns, diagnostics


def load_leverage_dataset(*, rows: list[dict] | None = None, as_of: str | None = None,
                          underlying_returns: dict[str, float] | None = None) -> dict:
    if rows is None:
        config = _config(INPUT_CONFIG)
        provider_diagnostics = []
        for item in config.get("providers", []):
            provider_type = item.get("type")
            path = (item.get("csv_path") or item.get("export_path") or item.get("url")
                    or item.get("url_template"))
            provider_diagnostics.append({
                "provider_type": provider_type, "enabled": bool(item.get("enabled")),
                "configured": bool(path) or provider_type == "manual_upload",
                "status": "DISABLED" if not item.get("enabled") else "CONFIGURED" if path else "MISCONFIGURED",
                "reason": ("provider disabled in leveraged_etf_inputs.json" if not item.get("enabled") else
                           None if path else f"{provider_type} enabled without a point-in-time export path"),
                "last_success": None, "latest_observation": None,
                "available_at": None, "last_fetch_error": None,
            })
        scheduled_rows = latest_revisions(read_observations(SCHEDULED_OBSERVATION_STORE))
        if scheduled_rows:
            rows, live_returns, return_diagnostics = enrich_underlying_market_context(scheduled_rows)
            underlying_returns = {**live_returns, **(underlying_returns or {})}
            provider_type = "scheduled_immutable_store"
            stored_health = _config(PROVIDER_HEALTH_STORE)
            provider_diagnostics = stored_health.get("providers", provider_diagnostics)
            result = calculate_dataset(
                rows, as_of=as_of, underlying_returns=underlying_returns,
                episode_config=_config(EPISODE_CONFIG))
            result.update({"provider_type": provider_type,
                           "provider_diagnostics": provider_diagnostics,
                           "underlying_market_context_diagnostics": return_diagnostics,
                           "ingestion": {"mode": "SCHEDULED_IMMUTABLE_STORE",
                                         "api_created_observation": False,
                                         "collector_run_at": stored_health.get("collector_run_at")}})
            return result
        csv_path = os.environ.get("LEVERAGED_ETF_CSV")
        if csv_path:
            provider = {"type": "local_csv", "csv_path": csv_path}
        else:
            provider = next((item for item in config.get("providers", []) if item.get("enabled")), None)
        if not provider:
            result = calculate_dataset([], as_of=as_of)
            result["providers"] = ["issuer_data", "licensed_api", "reliable_api", "local_csv", "manual_upload"]
            result["provider_diagnostics"] = provider_diagnostics
            result["reason"] = "No leveraged-ETF provider is enabled; issuer/licensed/reliable/local/manual inputs are all unavailable"
            return result
        loaded = load_leveraged_etf_provider(provider)
        if loaded.get("status") != "AVAILABLE":
            provider_type = loaded.get("provider_type") or provider.get("type")
            for diagnostic in provider_diagnostics:
                if diagnostic["provider_type"] == provider_type:
                    diagnostic.update({
                        "status": "UNAVAILABLE",
                        "reason": loaded.get("reason") or "provider fetch failed",
                        "last_fetch_error": loaded.get("reason") or "provider fetch failed",
                        "available_tickers": loaded.get("available_tickers", []),
                        "partial_errors": loaded.get("errors", {}),
                        "source_url": loaded.get("source_url") or (
                            provider.get("url") or provider.get("url_template")),
                    })
            result = calculate_dataset([], as_of=as_of)
            result.update({"reason": loaded.get("reason"), "provider_type": provider_type,
                           "provider_diagnostics": provider_diagnostics})
            return result
        rows = loaded["rows"]
        provider_type = loaded.get("provider_type")
        return_diagnostics = None
        if provider_type == "direxion_holdings":
            rows = _capture_official_observations(rows)
            rows, live_returns, return_diagnostics = enrich_underlying_market_context(rows)
            underlying_returns = {**live_returns, **(underlying_returns or {})}
        fetched_at = datetime.now(timezone.utc).isoformat()
        for diagnostic in provider_diagnostics:
            if diagnostic["provider_type"] == provider_type:
                diagnostic.update({
                    "status": loaded.get("provider_health_status", "AVAILABLE"),
                    "reason": ("Some configured tickers failed" if loaded.get("errors") else None),
                    "last_success": fetched_at,
                    "latest_observation": max((row.get("observation_date") or "" for row in rows), default=None),
                    "available_at": max((row.get("available_at") or "" for row in rows), default=None),
                    "last_fetch_error": None,
                    "available_tickers": loaded.get("available_tickers"),
                    "coverage_ratio": loaded.get("coverage_ratio"),
                    "partial_errors": loaded.get("errors", {}),
                })
    else:
        provider_type = "in_memory"
    result = calculate_dataset(
        rows, as_of=as_of, underlying_returns=underlying_returns,
        episode_config=_config(EPISODE_CONFIG))
    result["provider_type"] = provider_type
    if rows is not None and provider_type == "in_memory":
        result["provider_diagnostics"] = [{"provider_type": provider_type, "enabled": True,
                                            "configured": True, "status": "AVAILABLE", "reason": None}]
    elif 'provider_diagnostics' in locals():
        result["provider_diagnostics"] = provider_diagnostics
        if return_diagnostics is not None:
            result["underlying_return_diagnostics"] = return_diagnostics
            result["underlying_market_context_diagnostics"] = return_diagnostics
    result.setdefault("ingestion", {"mode": "LEGACY_LIVE_FALLBACK" if rows is not None else "UNAVAILABLE",
                                    "api_created_observation": provider_type == "direxion_holdings",
                                    "warning": "Run scripts/collect_single_stock_letf.py on a schedule for the production PIT path."})
    return result


def _scenario(row: dict, shock_pct: float) -> dict:
    return next((item for item in row.get("scenarios", [])
                 if item.get("scenario_pct") == shock_pct), {})


def _compact(row: dict) -> dict:
    episode = row.get("episode") or {}
    minus_two = _scenario(row, -2.0)
    return {
        "underlying_key": row["underlying_key"],
        "historical_cost_capital_stock_usd": row["historical_cost_capital_stock_usd"],
        "gross_target_exposure_usd": row["gross_target_exposure_usd"],
        "exposure_footprint": row.get("exposure_footprint"),
        "capital_flow_1d_usd": row["capital_flow_1d_usd"],
        "capital_flow_5d_usd": row["capital_flow_5d_usd"],
        "capital_flow_20d_usd": row["capital_flow_20d_usd"],
        "episode_state": episode.get("episode_state"),
        "deleveraging_progress_pct": episode.get("deleveraging_progress_pct"),
        "remaining_overhang_usd": episode.get("remaining_overhang_usd"),
        "remaining_overhang_percentile": row.get("remaining_overhang_percentile"),
        "progress_velocity_5d_pp": (row.get("progress_velocity") or {}).get("5d_pp"),
        "redemption_intensity_5d": (row.get("redemption_intensity") or {}).get("5d"),
        "flow_acceleration_usd_per_session": row.get("flow_acceleration_usd_per_session"),
        "flow_state": row.get("flow_state"), "flow_regime": row.get("flow_regime"),
        "rebalance_per_1pct_move_usd": row.get("rebalance_per_1pct_move_usd"),
        "stress_distance_50pct_sigma": next((item.get("stress_distance_sigma") for item in row.get("mechanical_stress_distances", []) if item.get("stress_fraction") == .5), None),
        "normalization_state": row.get("normalization_state"),
        "coverage": row.get("coverage"), "agent_event": row.get("agent_event"),
        "minus_2pct_rebalance_usd": minus_two.get("expected_rebalance_usd"),
        "minus_2pct_pressure_ratio": minus_two.get("rebalance_pressure_ratio"),
        "minus_2pct_pressure_percentile": minus_two.get("historical_percentile"),
        "confidence": row.get("confidence"),
    }


def _rank(rows: list[dict], key, *, reverse=True, require=None, limit=5) -> list[dict]:
    eligible = [row for row in rows if (require(row) if require else key(row) is not None)]
    eligible.sort(key=lambda row: key(row) if key(row) is not None else float("-inf"), reverse=reverse)
    return [_compact(row) for row in eligible[:limit]]


def build_summary(dataset: dict) -> dict:
    single = dataset.get("single_stock_etf") or []
    all_rows = dataset.get("underlyings") or []
    total_capital = sum(row["historical_cost_capital_stock_usd"] for row in all_rows) if all_rows else None
    total_gross = sum(row["gross_target_exposure_usd"] for row in all_rows) if all_rows else None
    total_flow = sum(row["capital_flow_1d_usd"] for row in all_rows
                     if row["capital_flow_1d_usd"] is not None) if any(
                         row["capital_flow_1d_usd"] is not None for row in all_rows) else None
    current_rebalance = sum(row["current_day_estimated_rebalance"]["expected_rebalance_usd"]
                            for row in all_rows
                            if row["current_day_estimated_rebalance"]["expected_rebalance_usd"] is not None) if any(
                                row["current_day_estimated_rebalance"]["expected_rebalance_usd"] is not None
                                for row in all_rows) else None
    ranks = {
        "highest_footprint": _rank(single, lambda row: (row.get("exposure_footprint") or {}).get("value")),
        "highest_remaining_overhang": _rank(single, lambda row: (row.get("episode") or {}).get("remaining_overhang_usd")),
        "fastest_deleveraging": _rank(single, lambda row: (row.get("episode") or {}).get("deleveraging_progress_pct")),
        "strongest_releveraging": _rank(single, lambda row: row.get("capital_flow_5d_usd"),
                                          require=lambda row: (row.get("episode") or {}).get("episode_state") == "RELEVERAGING"),
        "largest_5d_redemption": _rank(single, lambda row: row.get("capital_flow_5d_usd"), reverse=False),
        "highest_gross_leverage": _rank(single, lambda row: row.get("gross_target_exposure_usd")),
        "highest_minus_1pct_pressure": _rank(single, lambda row: _scenario(row, -1.0).get("rebalance_pressure_ratio")),
        "highest_minus_2pct_pressure": _rank(single, lambda row: _scenario(row, -2.0).get("rebalance_pressure_ratio")),
        "highest_minus_3pct_pressure": _rank(single, lambda row: _scenario(row, -3.0).get("rebalance_pressure_ratio")),
        "strongest_redemption_acceleration": _rank(single, lambda row: row.get("flow_acceleration_usd_per_session"), reverse=False),
        "nearest_stress_distance": _rank(single, lambda row: next((item.get("stress_distance_sigma") for item in row.get("mechanical_stress_distances", []) if item.get("stress_fraction") == .5), None), reverse=False),
    }
    drivers = []
    for row in single:
        episode = row.get("episode") or {}
        if episode.get("episode_state") in {"DELEVERAGING", "RELEVERAGING"}:
            drivers.append({"underlying_key": row["underlying_key"],
                            "what_changed": episode["episode_state"],
                            "when": row["as_of"],
                            "why": "capital-stock direction and split-adjusted creation/redemption",
                            "formula": "CapitalStock_anchor + sum(Flow_t)",
                            "source": [fund.get("source") for fund in row.get("funds", [])]})
    coverage_values = [row["confidence"]["coverage"] for row in all_rows]
    freshness_values = [row["confidence"]["freshness"] for row in all_rows]
    return {
        "schema_version": "leverage-summary/1.0",
        "as_of": dataset.get("as_of"),
        "status": dataset.get("status"),
        "leverage_stock": {
            "historical_cost_capital_stock_usd": total_capital,
            "gross_target_exposure_usd": total_gross,
            "finra_margin_debt": "AVAILABLE_VIA_LEGACY_US_LEVERAGE_ENDPOINT",
            "cftc_gross_exposure": "AVAILABLE_VIA_LEGACY_US_LEVERAGE_ENDPOINT",
        },
        "leverage_flow": {"letf_capital_flow_1d_usd": total_flow,
                          "missing_is_neutral": False},
        "forced_mechanical_flow": {
            "letf_current_rebalance_usd": current_rebalance,
            "observed_forced_liquidation": None,
            "warning": "Mechanical rebalance is not investor redemption or forced liquidation.",
        },
        "single_stock_etf": ranks,
        "alert": {"level": "warning" if drivers else "normal" if single else "unavailable",
                  "changed": bool(drivers), "drivers": drivers},
        "coverage": {"underlyings": len(all_rows), "single_stock_underlyings": len(single),
                     "capital_flow": sum(coverage_values) / len(coverage_values) if coverage_values else 0.0},
        "freshness": {"score": sum(freshness_values) / len(freshness_values) if freshness_values else 0.0,
                      "published_at": dataset.get("published_at")},
        "survivorship_bias_risk": dataset.get("survivorship_bias_risk", True),
    }


def health(dataset: dict) -> dict:
    rows = dataset.get("underlyings") or []
    stale = [row["underlying_key"] for row in rows if row["confidence"]["freshness"] < 1]
    return {
        "schema_version": "leverage-health/1.0", "status": dataset.get("status"),
        "as_of": dataset.get("as_of"), "published_at": dataset.get("published_at"),
        "provider_type": dataset.get("provider_type"),
        "provider_diagnostics": dataset.get("provider_diagnostics", []),
        "underlying_count": len(rows), "stale_underlyings": stale,
        "survivorship_bias_risk": dataset.get("survivorship_bias_risk", True),
        "point_in_time": dataset.get("point_in_time"),
        "ingestion": dataset.get("ingestion"),
        "reason": dataset.get("reason"),
    }


def agent_manifest() -> dict:
    return {
        "schema_version": "leverage-agent/1.0",
        "name": "US Leveraged ETF Stock, Deleveraging and Mechanical Flow Monitor",
        "language_default": "zh-Hant",
        "endpoints": [
            "/api/v1/leverage/summary", "/api/v1/leverage/single-stock-etf",
            "/api/v1/leverage/single-stock-etf/series", "/api/v1/leverage/health",
            "/api/v1/leverage/events", "/api/v1/leverage/state",
            "/api/v1/leverage/normalization",
            "/api/v1/leverage/agent.json", "/api/v1/leverage/agent.md",
            "/api/v1/leverage/openapi.json",
        ],
        "methodology": methodology(),
        "polling": {"recommended_cadence": "15 minutes after scheduled collection windows",
                    "no_notification": "No event is emitted when state_hash is unchanged.",
                    "deduplication": "Deduplicate by event_id/state_hash."},
        "events": {
            "LEVERAGE_CROWDING_BUILDING": "Leverage stock became historically crowded.",
            "MECHANICAL_DELEVERAGING_STARTED": "Capital flow and mechanical pressure entered deleveraging together.",
            "DELEVERAGING_ACCELERATING": "PIT progress velocity and redemption evidence accelerated.",
            "CROSS_STRATEGY_UNWIND_CONFIRMED": "Multiple independent strategy proxies confirmed transmission.",
            "FLOW_CESSATION_DETECTED": "Previously elevated redemptions returned to a persistent historical-normal range.",
            "DELEVERAGING_NORMALIZATION_CONFIRMED": "Stock, flow and mechanical evidence jointly normalized.",
            "RELEVERAGING_DETECTED": "Net inflow returned while leverage stock rose.",
            "DATA_COVERAGE_DEGRADED": "Observed product coverage declined; economic stress is not reduced.",
            "DATA_RECOVERED": "Previously missing product coverage recovered.",
        },
        "confidence_semantics": "Coverage x freshness x source quality; it is not an economic stress score.",
        "coverage_semantics": "Known active products observed at the PIT timestamp; partial coverage lowers confidence only.",
        "missing_data": "Missing is UNAVAILABLE, never neutral or zero.",
    }


def agent_markdown() -> str:
    return """# 美國槓桿監控 Agent API

本 API 將槓桿存量、投資者申贖、去槓桿週期、機械性再平衡、剩餘超額槓桿與流動性承接分開輸出。

- `GET /api/v1/leverage/summary`：適合輪詢的精簡摘要
- `GET /api/v1/leverage/single-stock-etf?underlying=NVDA`：單一標的詳情
- `GET /api/v1/leverage/single-stock-etf/series?underlying=NVDA&since=YYYY-MM-DD`：PIT 序列
- `GET /api/v1/leverage/health`：覆蓋率、時效與 survivorship-bias 狀態
- `GET /api/v1/leverage/events?underlying=NVDA`：只在狀態改變或覆蓋跨越時產生、以 state_hash 去重的事件
- `GET /api/v1/leverage/state?underlying=NVDA`：目前狀態、前一狀態、驅動與反證
- `GET /api/v1/leverage/normalization?underlying=NVDA`：四維正常化證據矩陣

建議在排程收集完成後每 15 分鐘輪詢；相同 `state_hash` 不通知。覆蓋率只降低信心，不降低經濟壓力。缺失資料一律為 `UNAVAILABLE`，不當成中性或零。

重要：ETF 贖回不等於券商強制平倉；每日再平衡不等於投資者贖回；AUM 下跌不證明資金撤出。
"""


def openapi_document() -> dict:
    paths = {
        "/api/v1/leverage/summary": {"get": {"summary": "Compact leverage summary"}},
        "/api/v1/leverage/single-stock-etf": {"get": {"summary": "Single-stock LETF table or underlying detail",
                                                        "parameters": [{"name": "underlying", "in": "query", "schema": {"type": "string"}}]}},
        "/api/v1/leverage/single-stock-etf/series": {"get": {"summary": "Point-in-time underlying series",
                                                               "parameters": [{"name": "underlying", "in": "query", "required": True, "schema": {"type": "string"}},
                                                                              {"name": "since", "in": "query", "schema": {"type": "string", "format": "date"}}]}},
        "/api/v1/leverage/health": {"get": {"summary": "Coverage and freshness health"}},
        "/api/v1/leverage/events": {"get": {"summary": "Deduplicated state-transition events"}},
        "/api/v1/leverage/state": {"get": {"summary": "Explainable normalization state transition"}},
        "/api/v1/leverage/normalization": {"get": {"summary": "Four-dimension normalization evidence matrix"}},
        "/api/v1/leverage/agent.json": {"get": {"summary": "Agent manifest"}},
        "/api/v1/leverage/agent.md": {"get": {"summary": "Human-readable agent documentation"}},
        "/api/v1/leverage/openapi.json": {"get": {"summary": "This OpenAPI document"}},
    }
    return {"openapi": "3.1.0", "info": {"title": "Leverage Monitor API", "version": "1.0.0"},
            "paths": paths}


def select_single_stock(dataset: dict, underlying: str | None = None) -> dict:
    rows = dataset.get("single_stock_etf") or []
    if underlying:
        key = underlying.upper()
        row = next((item for item in rows if item["underlying_key"] == key), None)
        return {"schema_version": "single-stock-etf/1.0", "status": "AVAILABLE" if row else "UNAVAILABLE",
                "as_of": dataset.get("as_of"), "underlying": row,
                "reason": None if row else f"No point-in-time data for {key}",
                "methodology": dataset.get("methodology")}
    return {"schema_version": "single-stock-etf/1.0", "status": dataset.get("status"),
            "as_of": dataset.get("as_of"), "data": rows,
            "sort_options": ["highest_footprint", "highest_remaining_overhang", "fastest_deleveraging", "strongest_releveraging",
                             "largest_5d_redemption", "highest_gross_leverage", "highest_minus_1pct_pressure",
                             "highest_minus_2pct_pressure", "highest_minus_3pct_pressure",
                             "strongest_redemption_acceleration", "nearest_stress_distance"],
            "methodology": dataset.get("methodology")}


def select_series(dataset: dict, underlying: str, since: str | None = None) -> dict:
    key = underlying.upper()
    row = next((item for item in dataset.get("single_stock_etf") or [] if item["underlying_key"] == key), None)
    series = row.get("series", []) if row else []
    if since:
        date.fromisoformat(since)
        series = [item for item in series if item["date"] >= since]
    return {"schema_version": "single-stock-etf-series/1.0",
            "status": "AVAILABLE" if row else "UNAVAILABLE", "underlying_key": key,
            "as_of": row.get("as_of") if row else None, "data": deepcopy(series),
            "point_in_time": dataset.get("point_in_time"),
            "reason": None if row else f"No point-in-time data for {key}"}


def select_events(dataset: dict, underlying: str | None = None) -> dict:
    rows = dataset.get("single_stock_etf") or []
    if underlying:
        rows = [row for row in rows if row["underlying_key"] == underlying.upper()]
    events, seen = [], set()
    for row in rows:
        for event in row.get("events", []):
            if event["state_hash"] not in seen:
                seen.add(event["state_hash"])
                events.append(event)
    events.sort(key=lambda item: (item["data_as_of"], item["underlying"]))
    return {"schema_version": "leverage-events/1.0", "status": "AVAILABLE" if events else "UNAVAILABLE",
            "as_of": dataset.get("as_of"), "data": events,
            "deduplication": "state_hash", "no_notification": not bool(events)}


def select_state(dataset: dict, underlying: str) -> dict:
    key = underlying.upper()
    row = next((item for item in dataset.get("single_stock_etf") or [] if item["underlying_key"] == key), None)
    return {"schema_version": "leverage-state/1.0", "status": "AVAILABLE" if row else "UNAVAILABLE",
            "underlying_key": key, "as_of": row.get("as_of") if row else None,
            "state": row.get("normalization_transition") if row else None,
            "state_timestamp": row.get("as_of") if row else None,
            "input_snapshot_hash": ((row.get("normalization_transition") or {}).get("input_snapshot_hash")
                                    if row else None),
            "methodology_version": (dataset.get("methodology") or {}).get("methodology_version"),
            "reason": None if row else f"No point-in-time data for {key}"}


def select_normalization(dataset: dict, underlying: str) -> dict:
    key = underlying.upper()
    row = next((item for item in dataset.get("single_stock_etf") or [] if item["underlying_key"] == key), None)
    return {"schema_version": "leverage-normalization/1.0",
            "status": "AVAILABLE" if row else "UNAVAILABLE", "underlying_key": key,
            "as_of": row.get("as_of") if row else None,
            "normalization_state": row.get("normalization_state") if row else None,
            "evidence_matrix": row.get("normalization") if row else None,
            "transition": row.get("normalization_transition") if row else None,
            "reason": None if row else f"No point-in-time data for {key}"}
