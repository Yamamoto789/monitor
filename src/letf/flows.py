"""Investor creations and redemptions, kept apart from market-value change."""

from __future__ import annotations

from letf.methodology import episode_parameters


def aum_attribution(current: dict, previous: dict | None, investor_flow_usd: float | None) -> dict:
    """Split an AUM change into investor flow, market return and a residual."""
    if previous is None:
        return {"aum_change_usd": None, "investor_capital_flow_usd": investor_flow_usd,
                "market_return_effect_usd": None, "residual_usd": None,
                "residual_label": "fees / distributions / timing / data residual",
                "status": "UNAVAILABLE"}
    aum_change = current["aum_usd"] - previous["aum_usd"]
    nav_return = (current["nav"] * (current.get("split_adjustment_factor") or 1.0) / previous["nav"] - 1
                  if previous["nav"] else None)
    market_effect = previous["aum_usd"] * nav_return if nav_return is not None else None
    residual = (aum_change - investor_flow_usd - market_effect
                if investor_flow_usd is not None and market_effect is not None else None)
    return {"aum_change_usd": aum_change, "investor_capital_flow_usd": investor_flow_usd,
            "fund_nav_return": nav_return, "market_return_effect_usd": market_effect,
            "residual_usd": residual,
            "residual_label": "fees / distributions / timing / data residual",
            "status": "AVAILABLE" if residual is not None else "PARTIAL"}


def calculate_capital_flow(current: dict, previous: dict | None) -> dict:
    """Calculate investor capital flow without ever using delta AUM."""
    reported = current.get("reported_net_creation_redemption_usd")
    split_factor = current["split_adjustment_factor"]
    shares_change = expected_shares = economic_change = market_effect = None
    if previous is not None:
        shares_change = current["shares_outstanding"] - previous["shares_outstanding"]
        expected_shares = previous["shares_outstanding"] * split_factor
        market_effect = expected_shares * (current["nav"] - previous["nav"] / split_factor)
    if reported is not None:
        flow, method = reported, "reported_net_creation_redemption"
    elif previous is not None:
        economic_change = current["shares_outstanding"] - expected_shares
        flow = economic_change * current["nav"]
        method = ("delta_shares_times_current_nav" if split_factor == 1
                  else "split_adjusted_shares_change_times_nav")
    else:
        flow, method = None, "unavailable_no_prior_observation"
    attribution = aum_attribution(current, previous, flow)
    return {
        "reported_net_creation_redemption_usd": reported,
        "shares_change": shares_change,
        "expected_shares_after_split": expected_shares,
        "economic_shares_change": economic_change,
        "split_adjustment_factor": split_factor,
        "estimated_net_capital_flow_usd": flow,
        "capital_flow_method": method,
        "aum_change_usd": attribution["aum_change_usd"],
        "estimated_market_effect_usd": market_effect,
        "aum_attribution": attribution,
        "aum_attribution_residual_usd": attribution["residual_usd"],
    }


def redemption_intensity(capital_flow_usd: float | None,
                         beginning_capital_stock_usd: float | None) -> float | None:
    if capital_flow_usd is None or beginning_capital_stock_usd is None or beginning_capital_stock_usd <= 0:
        return None
    return max(-capital_flow_usd, 0.0) / beginning_capital_stock_usd


def flow_acceleration(capital_flow_5d_usd: float | None,
                      capital_flow_20d_usd: float | None) -> float | None:
    if capital_flow_5d_usd is None or capital_flow_20d_usd is None:
        return None
    return capital_flow_5d_usd / 5.0 - capital_flow_20d_usd / 20.0


def classify_flow_regime(long_flow_usd: float | None, inverse_flow_usd: float | None) -> str:
    if long_flow_usd is None or inverse_flow_usd is None:
        return "UNAVAILABLE"
    if long_flow_usd < 0 and inverse_flow_usd > 0:
        return "BEARISH_ROTATION"
    if long_flow_usd > 0 and inverse_flow_usd < 0:
        return "BULLISH_ROTATION"
    if long_flow_usd < 0 and inverse_flow_usd < 0:
        return "GROSS_DELEVERAGING"
    if long_flow_usd > 0 and inverse_flow_usd > 0:
        return "GROSS_RELEVERAGING"
    return "MIXED"


def classify_flow_state(*, flow_5d_usd: float | None, acceleration_usd_per_session: float | None,
                        redemption_percentile: float | None, prior_elevated: bool = False,
                        cessation_persistent: bool = False, config: dict | None = None) -> str:
    params = episode_parameters(config)
    if flow_5d_usd is None:
        return "UNAVAILABLE"
    if flow_5d_usd > 0:
        return "NET_INFLOW"
    if (prior_elevated and cessation_persistent and redemption_percentile is not None
            and redemption_percentile <= float(params["flow_normal_percentile"])):
        return "FLOW_CESSATION"
    if redemption_percentile is not None and redemption_percentile >= float(params["flow_heavy_percentile"]):
        if acceleration_usd_per_session is not None and acceleration_usd_per_session < 0:
            return "REDEMPTION_ACCELERATING"
        return "HEAVY_REDEMPTION"
    if flow_5d_usd < 0 and acceleration_usd_per_session is not None and acceleration_usd_per_session >= 0:
        return "REDEMPTION_DECELERATING"
    return "REDEMPTION_DECELERATING" if prior_elevated else "INSUFFICIENT_HISTORY"
