"""One underlying on one session: totals over its fund rows."""

from __future__ import annotations

from dataclasses import dataclass

from letf.rebalance import (liquidity_capacity, mechanical_beta, observed_return,
                            rebalance_snapshot, volatility_snapshot)
from letf.records import source_quality_score
from letf.universe import product_coverage


@dataclass(frozen=True)
class Session:
    """Fund rows of one session with everything derived from them alone."""

    rows: list[dict]
    liquidity: dict
    volatility: dict
    coverage: dict
    capital_footprint: dict
    exposure_footprint: dict
    totals: dict

    def rebalance(self, underlying_return: float | None) -> dict:
        return rebalance_snapshot(self.rows, underlying_return, self.liquidity)


def calculate_footprint(numerator: float | None, *, free_float_market_cap_usd: float | None = None,
                        full_market_cap_usd: float | None = None) -> dict:
    """Return a footprint without silently relabelling a full-cap fallback."""
    denominator = free_float_market_cap_usd
    quality = "FREE_FLOAT_MARKET_CAP"
    if denominator in (None, 0):
        denominator = full_market_cap_usd
        quality = "FULL_MARKET_CAP_PROXY" if denominator not in (None, 0) else "UNAVAILABLE"
    value = (numerator / denominator
             if numerator is not None and denominator is not None and denominator > 0 else None)
    return {
        "value": value, "numerator_usd": numerator, "denominator_usd": denominator,
        "denominator_quality": quality,
        "status": "AVAILABLE" if value is not None else "UNAVAILABLE",
        "reason": None if value is not None else "Free-float and full market cap are unavailable",
    }


def _flow_total(rows: list[dict]) -> float | None:
    flows = [row["estimated_net_capital_flow_usd"] for row in rows
             if row["estimated_net_capital_flow_usd"] is not None]
    return sum(flows) if flows else None


def build_session(key: str, day: str, rows: list[dict], known_products: list[dict]) -> Session:
    """Aggregate one session.  Carried-forward funds add balances, never flow or returns."""
    observed = [row for row in rows if not row.get("carried_forward")]
    long_rows = [row for row in rows if row["leverage"] > 0]
    inverse_rows = [row for row in rows if row["leverage"] < 0]
    capital_stock = sum(row["capital_stock_usd"] for row in rows)
    gross_exposure = sum(row["aum_usd"] * abs(row["leverage"]) for row in rows)
    market_caps = {field: max((row[field] for row in rows if row.get(field)), default=None)
                   for field in ("free_float_market_cap_usd", "full_market_cap_usd")}
    capital_footprint = calculate_footprint(capital_stock, **market_caps)
    exposure_footprint = calculate_footprint(gross_exposure, **market_caps)
    liquidity, volatility = liquidity_capacity(rows), volatility_snapshot(rows)
    coverage = product_coverage(key, day, observed, known_products)
    rebalance = rebalance_snapshot(rows, observed_return(observed), liquidity)
    totals = {
        "date": day,
        "capital_stock_usd": capital_stock,
        "long_capital_stock_usd": sum(row["capital_stock_usd"] for row in long_rows),
        "inverse_capital_stock_usd": sum(row["capital_stock_usd"] for row in inverse_rows),
        "capital_flow_usd": _flow_total(rows),
        "long_capital_flow_usd": _flow_total(long_rows),
        "inverse_capital_flow_usd": _flow_total(inverse_rows),
        "aum_usd": sum(row["aum_usd"] for row in rows),
        "gross_target_exposure_usd": gross_exposure,
        "net_directional_exposure_usd": sum(row["aum_usd"] * row["leverage"] for row in rows),
        "mechanical_beta_usd": mechanical_beta(rows),
        "capital_footprint": capital_footprint["value"],
        "exposure_footprint": exposure_footprint["value"],
        "market_cap_denominator_usd": exposure_footprint["denominator_usd"],
        "denominator_quality": exposure_footprint["denominator_quality"],
        "liquidity_capacity_usd": liquidity["selected_capacity_usd"],
        "liquidity_denominator_type": liquidity["denominator_type"],
        "sigma_daily": volatility["sigma_daily"],
        "underlying_return": rebalance["underlying_return"],
        "rebalance_usd": rebalance["expected_rebalance_usd"],
        "rebalance_pressure_ratio": rebalance["rebalance_pressure_ratio"],
        "carried_forward_products": sorted(row["ticker"] for row in rows if row.get("carried_forward")),
        "product_coverage_ratio": coverage["coverage_ratio"],
        "source_quality_score": source_quality_score(rows),
    }
    return Session(rows=rows, liquidity=liquidity, volatility=volatility, coverage=coverage,
                   capital_footprint=capital_footprint, exposure_footprint=exposure_footprint,
                   totals=totals)
