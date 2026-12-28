"""Shared leverage datasets and their API views."""

import os

from letf import agent_docs, responses

from .runtime import monitor_cache


def handle_leverage_series(query: dict, params: dict) -> dict:
    """Return market-scoped leverage history without sharing thresholds."""
    market = query.get("market", "KR_EQUITY").upper()
    if market not in ("KR_EQUITY", "US_EQUITY"):
        return {
            "schema_version": "leverage-dashboard/1.0",
            "status": "not_applicable",
            "market": market,
            "reason": "此市場尚未建立可重現的槓桿歷史圖表資料。",
        }
    symbol = query.get("symbol", "SPX").upper()
    key = ("leverage-series", market, symbol if market == "US_EQUITY" else None)
    if market == "KR_EQUITY":
        from data_sources.kimpremium import fetch_dashboard_payload as fetch_korea

        return monitor_cache.get(key, 600, fetch_korea)
    from data_sources.us_leverage import fetch_dashboard_payload

    return monitor_cache.get(
        key,
        3600,
        lambda: fetch_dashboard_payload(symbol),
        refresh=query.get("refresh", "").lower() in {"1", "true", "sync"},
    )


def leverage_dataset(query: dict) -> dict:
    from leverage_api import load_leverage_dataset

    as_of = query.get("as_of")
    key = ("leverage-v1", as_of, os.environ.get("LEVERAGED_ETF_CSV"))
    return monitor_cache.get(key, 300, lambda: load_leverage_dataset(as_of=as_of))


def _required_underlying(query: dict) -> str:
    if not query.get("underlying"):
        raise ValueError("missing required parameter underlying")
    return query["underlying"]


def handle_leverage_v1_summary(query: dict, params: dict) -> dict:
    return responses.build_summary(leverage_dataset(query))


def handle_leverage_v1_single_stock(query: dict, params: dict) -> dict:
    return responses.select_single_stock(leverage_dataset(query), query.get("underlying"))


def handle_leverage_v1_series(query: dict, params: dict) -> dict:
    underlying = _required_underlying(query)
    return responses.select_series(leverage_dataset(query), underlying, query.get("since"))


def handle_leverage_v1_health(query: dict, params: dict) -> dict:
    return responses.health(leverage_dataset(query))


def handle_leverage_v1_events(query: dict, params: dict) -> dict:
    return responses.select_events(leverage_dataset(query), query.get("underlying"))


def handle_leverage_v1_state(query: dict, params: dict) -> dict:
    underlying = _required_underlying(query)
    return responses.select_state(leverage_dataset(query), underlying)


def handle_leverage_v1_normalization(query: dict, params: dict) -> dict:
    underlying = _required_underlying(query)
    return responses.select_normalization(leverage_dataset(query), underlying)


def handle_leverage_agent_json(query: dict, params: dict) -> dict:
    return agent_docs.agent_manifest()


def handle_leverage_agent_md(query: dict, params: dict) -> dict:
    return {
        "_raw_response": agent_docs.agent_markdown().encode("utf-8"),
        "content_type": "text/markdown; charset=utf-8",
    }


def handle_leverage_openapi(query: dict, params: dict) -> dict:
    return agent_docs.openapi_document()
