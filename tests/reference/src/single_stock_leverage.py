"""Transparent point-in-time leveraged-ETF stock, flow and rebalance model.

The model intentionally keeps investor capital flow, market-value change,
daily-reset rebalancing and forced liquidation as different concepts.  It does
not fetch data and never manufactures unavailable observations.  This module is
its entry point; the calculations live in the ``letf`` package.
"""

from __future__ import annotations

from datetime import datetime, timezone

from data_sources.publication import parse_market_timestamp
from letf.episode import detect_episode
from letf.methodology import METHODOLOGY, methodology
from letf.point_in_time import build_snapshots
from letf.rebalance import observed_return
from letf.records import canonical_key
from letf.underlying import build_underlying
from letf.universe import configured_products
from letf.windows import percentile


__all__ = ["calculate_dataset", "detect_episode", "methodology", "percentile"]

SCHEMA_VERSION = "leverage-api/1.0"
DEFAULT_SCENARIOS = (-.03, -.02, -.01, 0.0, .01, .02, .03)


def _unavailable(reason: str) -> dict:
    return {"schema_version": SCHEMA_VERSION, "status": "UNAVAILABLE",
            "as_of": None, "underlyings": [], "methodology": methodology(),
            "survivorship_bias_risk": True, "reason": reason}


def calculate_dataset(rows: list[dict], *, as_of: str | None = None,
                      underlying_returns: dict[str, float] | None = None,
                      scenarios: list[float] | None = None,
                      episode_config: dict | None = None,
                      known_products: list[dict] | None = None,
                      cross_strategy: dict[str, dict] | None = None) -> dict:
    """Calculate every underlying independently from a point-in-time universe."""
    if not rows:
        return _unavailable("No leveraged-ETF observations are configured")
    cutoff = (parse_market_timestamp(as_of) if as_of is not None
              else datetime.now(timezone.utc))
    snapshots = build_snapshots(rows, cutoff)
    if not snapshots:
        return _unavailable("No point-in-time eligible leveraged-ETF observations")
    returns = {canonical_key(name): value for name, value in (underlying_returns or {}).items()
               if value is not None}
    products = known_products if known_products is not None else configured_products()
    underlyings = []
    for key, sessions in sorted(snapshots.items()):
        actual_return = returns.get(key)
        if actual_return is None:
            actual_return = observed_return(sessions[max(sessions)])
        underlyings.append(build_underlying(
            key, sessions, scenarios=list(DEFAULT_SCENARIOS if scenarios is None else scenarios),
            actual_return=actual_return, episode_config=episode_config, known_products=products,
            cross_strategy=(cross_strategy or {}).get(key)))
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "AVAILABLE",
        "as_of": max(row["as_of"] for row in underlyings),
        "published_at": max(row["published_at"] for row in underlyings),
        "underlyings": underlyings,
        "single_stock_etf": [row for row in underlyings if row["underlying_class"] == "single-stock"],
        "index_letf": [row for row in underlyings if row["underlying_class"] == "index"],
        "methodology": methodology(),
        "survivorship_bias_risk": any(row["survivorship_bias_risk"] for row in underlyings),
        "point_in_time": {"availability_cutoff": cutoff.isoformat(), "requested_as_of": as_of,
                          "uses_available_at": True,
                          "uses_versioned_universe": True, "future_funds_excluded": True,
                          "historical_states_use_only_available_inputs": True,
                          "methodology_version": METHODOLOGY["methodology_version"]},
    }
