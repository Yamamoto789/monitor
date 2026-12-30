"""Market structure views over one cached snapshot."""

from collections.abc import Callable
from .runtime import monitor_cache


def _market_structure_payload(query: dict) -> dict:
    from market_structure_service import build_market_structure

    market = query.get("market", "US_EQUITY").upper()
    symbol = query.get("symbol") or ("SPX" if market == "US_EQUITY" else "KOSPI")
    fetch_public = query.get("fetch", "true").lower() not in ("0", "false", "no")
    key = ("market-structure", market, symbol.upper(), fetch_public)
    return monitor_cache.get(
        key,
        600 if market == "KR_EQUITY" else 1800,
        lambda: build_market_structure(market, symbol, fetch_public=fetch_public),
    )


def handle_market_structure_summary(query: dict, params: dict) -> dict:
    return _market_structure_payload(query)


def _project(payload: dict, data: dict | list, *, metadata: dict | None = None) -> dict:
    fields = ("status", "source", "as_of", "warnings", "limitations", "errors")
    return {
        **{key: payload[key] for key in fields},
        "metadata": payload["metadata"] if metadata is None else metadata,
        "data": data,
    }


def handle_market_structure_channels(query: dict, params: dict) -> dict:
    payload = _market_structure_payload(query)
    return _project(payload, payload["data"]["channels"])


def handle_market_structure_channel(query: dict, params: dict) -> dict:
    from market_structure_service import select_channel

    channel_id = query.get("channel_id")
    if not channel_id:
        raise ValueError("missing channel_id")
    return select_channel(_market_structure_payload(query), channel_id)


def handle_market_structure_narrative(query: dict, params: dict) -> dict:
    payload = _market_structure_payload(query)
    return _project(payload, payload["narrative"])


def handle_market_structure_health(query: dict, params: dict) -> dict:
    payload = _market_structure_payload(query)
    scope = {"market": payload["market"], "symbol": payload["symbol"]}
    return _project(payload, payload["metadata"], metadata=scope)


def _channel_group(query: dict, ids: set[str], market: str) -> dict:
    scoped = dict(query)
    scoped["market"] = market
    payload = _market_structure_payload(scoped)
    channels = [item for item in payload["data"]["channels"] if item["channel_id"] in ids]
    return {
        "data": channels,
        "status": payload["status"],
        "metadata": payload["metadata"],
        "source": list(
            dict.fromkeys(
                item["source_name"]
                for item in channels
                if item["status"] in {"live", "delayed", "proxy", "stale"}
            )
        ),
        "as_of": payload["as_of"],
        "warnings": payload["warnings"],
        "limitations": [limit for item in channels for limit in item["limitations"]],
        "errors": payload["errors"],
    }


def group_routes() -> dict:
    """Build market-specific views over the shared channel snapshot."""
    groups = {
        "/api/market-structure/us/leverage": (
            "US_EQUITY",
            {
                "us_margin",
                "us_cftc_equity_futures",
                "us_leveraged_etfs",
                "us_occ_retail_options",
                "us_cta",
                "us_risk_parity",
                "us_balanced_funds",
                "us_fund_flows",
                "us_short_interest",
                "us_long_term_ledger",
            },
        ),
        "/api/market-structure/us/cftc": ("US_EQUITY", {"us_cftc_equity_futures"}),
        "/api/market-structure/us/margin": ("US_EQUITY", {"us_margin"}),
        "/api/market-structure/us/leveraged-etfs": ("US_EQUITY", {"us_leveraged_etfs"}),
        "/api/market-structure/us/cta": ("US_EQUITY", {"us_cta"}),
        "/api/market-structure/us/risk-parity": ("US_EQUITY", {"us_risk_parity"}),
        "/api/market-structure/us/balanced-funds": ("US_EQUITY", {"us_balanced_funds"}),
        "/api/market-structure/us/flows": ("US_EQUITY", {"us_fund_flows", "us_long_term_ledger"}),
        "/api/market-structure/kr/leverage": ("KR_EQUITY", {"kr_margin", "kr_capacity"}),
        "/api/market-structure/kr/leveraged-etfs": ("KR_EQUITY", {"kr_leveraged_etfs"}),
        "/api/market-structure/kr/stress-events": ("KR_EQUITY", {"kr_stress_events"}),
        "/api/market-structure/kr/foreign-flows": ("KR_EQUITY", {"kr_foreign_flows"}),
        "/api/market-structure/kr/cross-checks": (
            "KR_EQUITY",
            {
                "kr_single_stock_futures",
                "kr_vkospi_vix",
                "kr_hf_public_proxy",
                "kr_breadth",
                "kr_fundamentals",
            },
        ),
    }

    def view(market: str, ids: set[str]) -> Callable:
        def handle(query: dict, params: dict) -> dict:
            return _channel_group(query, ids, market)

        return handle

    return {path: (view(market, ids), False) for path, (market, ids) in groups.items()}
