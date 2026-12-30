"""Daily-reset trading demand and the liquidity available to absorb it."""

from __future__ import annotations

import math

from letf.records import LIQUIDITY_FIELDS, number
from letf.windows import percentile


def _reset_beta(aum_usd: float, leverage: float) -> float:
    """Dollar trade a daily-reset fund needs per unit of underlying return."""
    return aum_usd * (leverage ** 2 - leverage)


def mechanical_rebalance(aum_usd: float, leverage: float, underlying_return: float) -> float:
    return _reset_beta(aum_usd, leverage) * underlying_return


def mechanical_beta(rows: list[dict]) -> float | None:
    pairs = [(number(row.get("aum_usd")), number(row.get("leverage"))) for row in rows]
    values = [_reset_beta(aum, leverage) for aum, leverage in pairs
              if aum is not None and leverage is not None]
    return sum(values) if values else None


def mechanical_stress_distance(beta_usd: float | None, liquidity_capacity_usd: float | None,
                               fraction: float, daily_sigma: float | None = None) -> dict:
    """Move at which daily resets would use ``fraction`` of the liquidity."""
    if (beta_usd is None or beta_usd <= 0
            or liquidity_capacity_usd is None or liquidity_capacity_usd <= 0):
        return {"status": "UNAVAILABLE", "stress_fraction": fraction,
                "stress_return": None, "stress_return_pct": None,
                "stress_distance_sigma": None,
                "reason": "Mechanical Beta or same-underlying liquidity is unavailable"}
    stress_return = fraction * liquidity_capacity_usd / beta_usd
    distance = stress_return / daily_sigma if daily_sigma else None
    return {"status": "AVAILABLE", "stress_fraction": fraction,
            "stress_return": stress_return, "stress_return_pct": stress_return * 100,
            "stress_distance_sigma": distance,
            "reason": None if distance is not None else "Daily volatility is unavailable"}


def volatility_snapshot(rows: list[dict]) -> dict:
    explicit = [row["daily_sigma20"] for row in rows if row.get("daily_sigma20") is not None]
    annualized = [row["rv20_annualized"] for row in rows if row.get("rv20_annualized") is not None]
    annualization: str | int | None
    if explicit:
        sigma, definition, annualization = (
            explicit[-1], "DAILY_REALIZED_VOLATILITY_20D", "already_daily_not_divided")
    elif annualized:
        sigma, definition, annualization = (
            annualized[-1] / math.sqrt(252), "RV20_ANNUALIZED_DIVIDED_BY_SQRT_252", 252)
    else:
        sigma, definition, annualization = None, "UNAVAILABLE", None
    return {"status": "AVAILABLE" if sigma not in (None, 0) else "UNAVAILABLE",
            "volatility_definition": definition, "lookback": 20,
            "annualization": annualization, "sigma_daily": sigma,
            "as_of": max((row.get("volatility_as_of") or "" for row in rows), default=None) or None}


def liquidity_capacity(rows: list[dict]) -> dict:
    """Select the preferred same-underlying liquidity measure that is available."""
    capacities = {label: max((row[field] for row in rows if row.get(field) is not None and row[field] > 0),
                             default=None)
                  for field, label in LIQUIDITY_FIELDS}
    field, selected = next((pair for pair in LIQUIDITY_FIELDS if capacities[pair[1]] is not None),
                           (None, None))
    capacity = capacities[selected] if selected is not None else None
    source_row = max((row for row in rows if field and row.get(field) == capacity),
                     key=lambda row: row.get("available_at") or "", default=None)
    source = source_row or {}
    return {"capacities_usd": capacities,
            "selected_capacity_usd": capacity,
            "denominator_type": selected,
            "denominator_underlying_key": rows[0]["underlying_key"] if rows else None,
            "denominator_source": source.get("liquidity_source") or source.get("source"),
            "denominator_observation_date": (
                source.get("liquidity_observation_date") or source.get("observation_date")),
            "denominator_available_at": source.get("liquidity_available_at") or source.get("available_at"),
            "denominator_freshness": ("UNAVAILABLE" if source_row is None else
                                      "STALE" if source.get("stale") else "FRESH")}


def observed_return(rows: list[dict]) -> float | None:
    """Return the session move only when every reporting fund agrees on it."""
    values = [row["underlying_return_today"] for row in rows
              if row.get("underlying_return_today") is not None]
    if values and all(abs(value - values[0]) < 1e-12 for value in values):
        return values[0]
    return None


def rebalance_snapshot(rows: list[dict], underlying_return: float | None, liquidity: dict) -> dict:
    """Estimate each fund's reset trade for one move of the underlying."""
    funds = [{"ticker": row["ticker"],
              "expected_rebalance_usd": None if underlying_return is None else mechanical_rebalance(
                  row["aum_usd"], row["leverage"], underlying_return)}
             for row in rows]
    total = None if underlying_return is None else sum(fund["expected_rebalance_usd"] for fund in funds)
    size = None if total is None else abs(total)
    ratios = {label: size / capacity if size is not None and capacity else None
              for label, capacity in liquidity["capacities_usd"].items()}
    capacity, method = liquidity["selected_capacity_usd"], liquidity["denominator_type"]
    return {
        "underlying_return": underlying_return,
        "expected_rebalance_usd": total,
        "direction": ("UNAVAILABLE" if total is None else
                      "BUY" if total > 0 else "SELL" if total < 0 else "FLAT"),
        "liquidity_capacity_usd": capacity,
        "numerator_usd": size,
        "denominator_usd": capacity,
        "liquidity_denominator_type": method,
        "liquidity_method": method,
        "liquidity_capacities_usd": liquidity["capacities_usd"],
        "liquidity_observation_date": liquidity["denominator_observation_date"],
        "liquidity_available_at": liquidity["denominator_available_at"],
        "liquidity_freshness": liquidity["denominator_freshness"],
        "liquidity_source": liquidity["denominator_source"],
        "rebalance_pressure_ratio": ratios.get(method),
        "liquidity_ratios": ratios,
        "funds": funds,
    }


def signed_pressure(rebalance_usd: float | None, pressure_ratio: float | None) -> float | None:
    """Return the pressure ratio, negative when the reset trade is a sale."""
    if rebalance_usd is None or pressure_ratio is None:
        return None
    return -pressure_ratio if rebalance_usd < 0 else pressure_ratio


def current_pressure_percentiles(signed_history: list[float | None], minimum_history: int) -> dict:
    """Rank today's observed rebalance pressure against observed sessions only."""
    current = signed_history[-1]
    sample = [value for value in signed_history if value is not None]
    ranked = percentile(None if current is None else abs(current),
                        [abs(value) for value in sample], minimum_history)
    sell_ranked = percentile(None if current is None else max(-current, 0.0),
                             [max(-value, 0.0) for value in sample], minimum_history)
    return {
        "historical_percentile": ranked,
        "historical_percentile_basis": "ABS_PRESSURE_RATIO",
        "sell_pressure_percentile": 0.0 if sell_ranked is not None and current is not None and current >= 0 else sell_ranked,
        "historical_percentile_observations": len(sample),
        "historical_percentile_reason": None if ranked is not None else (
            "Current return or same-underlying liquidity is unavailable" if current is None else
            f"Fewer than {minimum_history} sessions have an observed return and liquidity"),
    }
