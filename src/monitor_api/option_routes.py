"""Compatibility endpoints for optional option analytics."""

import json
import re
from datetime import datetime, timezone

from .options import get_intelligence, source_for_query
from .runtime import CALIBRATION_DIR, SNAPSHOTS_DIR, cache_ttl, option_cache


def _query_intelligence(query: dict, params: dict, *, trade_provider: str | None = None) -> dict:
    from dte import query_dte_scope

    return get_intelligence(
        query["symbol"],
        source_for_query(query),
        params,
        query.get("dealer_model"),
        trade_provider=trade_provider,
        dte_scope=query_dte_scope(query),
    )


def _occ_report() -> dict:
    from data_sources.occ import summary
    from market_calendar import last_completed_us_session
    from mechanical.archive import archived_row

    result = summary()
    now = datetime.now(timezone.utc)
    day = last_completed_us_session(now)
    for key in result["errors"]:
        try:
            row = archived_row("occ_" + key, day, now)
        except (OSError, ValueError):
            continue
        if row:
            result[key] = {k: v for k, v in row["data"].items() if k != "series"}
            result[key].update(received_at=row["fetched_at"], archived=True)
            result["status"] = "DEGRADED_STALE_FALLBACK"
    return result


def handle_occ(query: dict, params: dict) -> dict:
    from market_calendar import last_completed_us_session

    if query.get("symbol", "SPX").upper() != "SPX":
        raise ValueError("OCC monitor supports SPX only")
    return option_cache.get(("occ", last_completed_us_session()), 900, _occ_report)


def handle_intelligence(query: dict, params: dict) -> dict:
    return _query_intelligence(query, params, trade_provider=query.get("trade_provider") or None)


def handle_options_v1(query: dict, params: dict) -> dict:
    result = handle_intelligence(query, params)
    return {
        "schema_version": "options-api/1.0",
        "instrument_id": result.get("instrument_id"),
        "underlying_price": result.get("underlying_price"),
        "timestamp": result.get("timestamp"),
        "dte_scope": result.get("dte_scope"),
        "dte_buckets": result.get("dte_buckets"),
        "options_intelligence": result.get("options_intelligence", {}),
    }


def options_section(query: dict, params: dict, key: str) -> dict:
    result = handle_options_v1(query, params)
    intelligence = result["options_intelligence"]
    return {
        name: result.get(name)
        for name in ("schema_version", "instrument_id", "timestamp", "dte_scope", "dte_buckets")
    } | {
        "data_mode": intelligence.get("data_mode"),
        "provider_roles": intelligence.get("provider_roles"),
        "methodology": intelligence.get("methodology"),
        key: intelligence.get(key, {}),
    }


def handle_options_v1_skew(query: dict, params: dict) -> dict:
    return options_section(query, params, "skew")


def handle_options_v1_flow(query: dict, params: dict) -> dict:
    return options_section(query, params, "premium_flow")


def handle_options_v1_positioning(query: dict, params: dict) -> dict:
    return options_section(query, params, "positioning")


def handle_options_v1_earnings(query: dict, params: dict) -> dict:
    return options_section(query, params, "earnings")


def handle_dte_scenarios(query: dict, params: dict) -> dict:
    import math

    from dte_scenarios import time_decay_scenarios

    try:
        hours = [float(value) for value in query.get("hours", "1,6,24").split(",")]
    except (TypeError, ValueError) as exc:
        raise ValueError("hours must be comma-separated numbers") from exc
    if not 1 <= len(hours) <= 6 or any(not math.isfinite(h) or h <= 0 or h > 168 for h in hours):
        raise ValueError("hours must contain 1–6 finite values in (0, 168]")
    report = handle_intelligence(query, params)
    snapshot = report.get("options_intelligence", {}).get("shared_snapshot", {})
    if not snapshot.get("contracts"):
        return {"status": "UNAVAILABLE", "reason": "No eligible raw contracts for repricing", "scenarios": []}
    normalized = {
        "symbol": report["symbol"],
        "market": report["market"],
        "underlying_price": report["underlying_price"],
        "timestamp": report["timestamp"],
        "market_params_used": snapshot.get("market_params_used", {}),
        "options": snapshot["contracts"],
        "dte_scope": report.get("dte_scope"),
    }
    return time_decay_scenarios(
        normalized,
        hours,
        query.get("dealer_model") or report.get("exposure", {}).get("dealer_position_model"),
    )


def handle_levels(query: dict, params: dict) -> dict:
    result = _query_intelligence(query, params)
    return {
        "instrument_id": result.get("instrument_id"),
        "underlying_price": result.get("underlying_price"),
        "timestamp": result.get("timestamp"),
        "dte_scope": result.get("dte_scope"),
        "levels": result.get("levels", []),
    }


def handle_fingerprint(query: dict, params: dict) -> dict:
    from fingerprint import build_fingerprint, historical_context

    result = get_intelligence(query["symbol"], source_for_query(query), params, query.get("dealer_model"))
    return {
        "fingerprint": build_fingerprint(result),
        "historical_context": historical_context(query["symbol"].upper(), SNAPSHOTS_DIR),
    }


def handle_similar(query: dict, params: dict) -> dict:
    from fingerprint import find_similar

    return find_similar(query["symbol"].upper(), SNAPSHOTS_DIR, top_n=int(query.get("top", 5)))


def handle_diff(query: dict, params: dict) -> dict:
    from timeseries import analyze_series

    return analyze_series(query["symbol"].upper(), SNAPSHOTS_DIR)


def handle_export(query: dict, params: dict) -> dict:
    from exporters import export_html, export_json, export_levels_csv

    report = _query_intelligence(query, params)
    export_format = query.get("format", "json").lower()
    exporters = {
        "json": ("application/json; charset=utf-8", export_json, "json"),
        "csv": ("text/csv; charset=utf-8", export_levels_csv, "csv"),
        "html": ("text/html; charset=utf-8", export_html, "html"),
    }
    if export_format not in exporters:
        raise ValueError("format 必須是 json、csv 或 html")
    content_type, exporter, extension = exporters[export_format]
    return {
        "_raw_response": exporter(report).encode("utf-8"),
        "content_type": content_type,
        "filename": f"{report['symbol']}-options-report.{extension}",
    }


def handle_calibration(query: dict, params: dict) -> dict:
    from calibration import calibrate_file

    symbol = query["symbol"].upper()
    if not re.fullmatch(r"[A-Z0-9_.-]+", symbol):
        raise ValueError("symbol 含不允許的字元")
    return calibrate_file(CALIBRATION_DIR / f"{symbol}.jsonl")


def handle_forecast(query: dict, params: dict) -> dict:
    from calibration import observation_from_report
    from dte import query_dte_scope

    requested_scope = query_dte_scope(query)
    # Forecast calibration retains its nearest-active-expiry semantics and is
    # deliberately independent of a structural DTE selection.
    report = get_intelligence(query["symbol"], source_for_query(query), params, query.get("dealer_model"))
    observation = observation_from_report(report)
    observation["forecast_scope"] = {
        "mode": "full_active_chain",
        "requested_structural_scope": requested_scope,
        "label": "Forecast uses full active chain and nearest active expiry semantics.",
    }
    body = json.dumps(observation, ensure_ascii=False, indent=2).encode("utf-8")
    return {
        "_raw_response": body,
        "content_type": "application/json; charset=utf-8",
        "filename": f"{report['symbol']}-forecast.json",
    }


def handle_market_history(query: dict, params: dict) -> dict:
    """Return OHLC history without allowing it to replace the analysis price."""
    from market_history import (
        fetch_deribit_history,
        fetch_okx_history,
        fetch_yahoo_history,
        synthetic_demo_history,
        timeframe_config,
    )
    from source_compatibility import validate_source_symbol

    symbol, source = validate_source_symbol(query["symbol"], source_for_query(query))
    timeframe = timeframe_config(query.get("timeframe", "1d"))["timeframe"]
    key = ("market-history", symbol, source, timeframe)

    def load() -> dict:
        if source == "demo":
            report = get_intelligence(symbol, source, params, query.get("dealer_model"))
            result = synthetic_demo_history(
                symbol, timeframe, report["underlying_price"], report["timestamp"]
            )
        elif source in ("cboe", "marketdata", "ibkr", "futu"):
            # ibkr is a US_EQUITY source like cboe, and market history is explicitly
            # independent from the option-chain analysis anchor -- reuse the same
            # Yahoo Finance chart fetch, no IBKR-specific historical bar endpoint needed.
            result = fetch_yahoo_history(symbol, timeframe)
        elif source == "okx":
            result = fetch_okx_history(symbol, timeframe)
        elif source == "deribit":
            result = fetch_deribit_history(symbol, timeframe)
        else:
            raise ValueError(f"{source} 尚未接入行情 K 線；目前支援 IBKR、Cboe、OKX、Deribit 與 Demo")
        return result

    return option_cache.get(key, min(cache_ttl(source, params), 300), load)
