"""Market positioning and mechanical flow refresh policy."""

import sqlite3

from mechanical import research_store, snapshots

from .leverage import handle_leverage_series, leverage_dataset
from .runtime import monitor_cache


def handle_positioning(query: dict, params: dict) -> dict:
    """Return a context layer; never silently convert it into a price forecast."""
    from positioning_service import build_market_positioning

    market = query.get("market")
    if not market:
        raise ValueError("缺少必要參數 market")
    market_cap = query.get("market_cap_usd")
    fetch_public = query.get("fetch", "true").lower() not in ("0", "false", "no")
    return build_market_positioning(
        market,
        query.get("symbol"),
        market_cap_usd=float(market_cap) if market_cap is not None else None,
        fetch_public=fetch_public,
    )


def handle_mechanical_flow(query: dict, params: dict) -> dict:
    """Return public mechanical-flow proxies; unavailable inputs stay unavailable."""
    symbol = query.get("symbol", "SPX").upper()
    if symbol not in {"SPX", "SPY", "ES"}:
        return {
            "schema_version": "mechanical-flow/1.0",
            "status": "not_applicable",
            "symbol": symbol,
            "reason": "機械性資金流模型目前以 SPX / 美國股票市場為範圍。",
        }
    key = ("mechanical-flow", "SPX")
    refresh = query.get("refresh", "").lower() in {"1", "true", "sync"}
    return monitor_cache.get(key, 1800, lambda: _load_mechanical(params, refresh), refresh=refresh)


def _load_mechanical(params: dict, refresh: bool) -> dict:
    from mechanical_flow_monitor import build_mechanical_flow_snapshot

    last_success = snapshots.read_last_successful_snapshot()

    try:
        leverage = handle_leverage_series(
            {"market": "US_EQUITY", "symbol": "SPX", "refresh": str(refresh)}, params
        )
    except Exception as exc:
        leverage = {"status": "UNAVAILABLE", "provider_errors": [str(exc)]}
    try:
        result = build_mechanical_flow_snapshot(
            leverage=leverage, previous_snapshot=last_success, dataset_loader=lambda: leverage_dataset({})
        )
    except Exception as exc:
        result = snapshots.unavailable_snapshot(last_success, exc)
    else:
        if result["current_mechanical_state"]["score"] is not None:
            try:
                snapshots.persist_successful_snapshot(result)
            except OSError as exc:
                # A disk error must not replace a valid live score with yesterday's state.
                result["status"] = result["data_quality"]["status"] = "DEGRADED"
                result["warnings"].append(f"Snapshot not saved: {exc}")
            try:
                research_store.local(result)
            except (sqlite3.Error, ValueError, OSError, TypeError) as exc:
                result["warnings"].append(f"Local archive unavailable: {type(exc).__name__}")
    result["symbol"] = "SPX"
    return result
