"""HTTP route table. Each entry pairs a handler with its symbol requirement."""

from collections.abc import Callable
from . import flow, leverage, macro, momentum, option_routes, spx, structure

ROUTES = {
    "/api/options/spx-estimate": (spx.handle_estimate, False),
    "/api/options/occ": (option_routes.handle_occ, False),
    "/api/options/intelligence": (option_routes.handle_intelligence, True),
    "/api/v1/options": (option_routes.handle_options_v1, True),
    "/api/v1/options/skew": (option_routes.handle_options_v1_skew, True),
    "/api/v1/options/flow": (option_routes.handle_options_v1_flow, True),
    "/api/v1/options/positioning": (option_routes.handle_options_v1_positioning, True),
    "/api/v1/options/earnings": (option_routes.handle_options_v1_earnings, True),
    "/api/v1/momentum": (momentum.handle_momentum_v1, False),
    "/api/v1/momentum/forward-options": (momentum.handle_momentum_forward, False),
    "/api/v1/momentum/leadership": (momentum.handle_momentum_leadership, False),
    "/api/v1/momentum/sectors": (momentum.handle_momentum_sectors, False),
    "/api/v1/momentum/events": (momentum.handle_momentum_events, False),
    "/api/v1/market-structure/evidence": (momentum.handle_market_structure_evidence, True),
    "/api/options/dte-scenarios": (option_routes.handle_dte_scenarios, True),
    "/api/options/levels": (option_routes.handle_levels, True),
    "/api/options/fingerprint": (option_routes.handle_fingerprint, True),
    "/api/options/similar": (option_routes.handle_similar, True),
    "/api/options/diff": (option_routes.handle_diff, True),
    "/api/options/export": (option_routes.handle_export, True),
    "/api/options/calibration": (option_routes.handle_calibration, True),
    "/api/options/forecast": (option_routes.handle_forecast, True),
    "/api/options/market-history": (option_routes.handle_market_history, True),
    "/api/options/positioning": (flow.handle_positioning, False),
    "/api/options/leverage-series": (leverage.handle_leverage_series, False),
    "/api/options/mechanical-flow": (flow.handle_mechanical_flow, False),
    "/api/options/macro-liquidity": (macro.handle_macro_liquidity, False),
    "/api/v1/leverage/summary": (leverage.handle_leverage_v1_summary, False),
    "/api/v1/leverage/single-stock-etf": (leverage.handle_leverage_v1_single_stock, False),
    "/api/v1/leverage/single-stock-etf/series": (leverage.handle_leverage_v1_series, False),
    "/api/v1/leverage/health": (leverage.handle_leverage_v1_health, False),
    "/api/v1/leverage/events": (leverage.handle_leverage_v1_events, False),
    "/api/v1/leverage/state": (leverage.handle_leverage_v1_state, False),
    "/api/v1/leverage/normalization": (leverage.handle_leverage_v1_normalization, False),
    "/api/v1/leverage/agent.json": (leverage.handle_leverage_agent_json, False),
    "/api/v1/leverage/agent.md": (leverage.handle_leverage_agent_md, False),
    "/api/v1/leverage/openapi.json": (leverage.handle_leverage_openapi, False),
    "/api/market-structure/summary": (structure.handle_market_structure_summary, False),
    "/api/market-structure/channels": (structure.handle_market_structure_channels, False),
    "/api/market-structure/narrative": (structure.handle_market_structure_narrative, False),
    "/api/market-structure/data-health": (structure.handle_market_structure_health, False),
    **structure.group_routes(),
}


def resolve(path: str, query: dict) -> tuple[Callable, bool] | None:
    if path.startswith("/api/market-structure/channel/"):
        query["channel_id"] = path.rsplit("/", 1)[-1]
        return structure.handle_market_structure_channel, False
    return ROUTES.get(path)
