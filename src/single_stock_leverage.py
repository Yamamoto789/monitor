"""Transparent point-in-time leveraged-ETF stock, flow and rebalance model.

The module intentionally keeps investor capital flow, market-value change,
daily-reset rebalancing and forced liquidation as different concepts.  It does
not fetch data and never manufactures unavailable observations.
"""

from __future__ import annotations

import math
import hashlib
import json
from collections import defaultdict
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from statistics import median

from data_sources.publication import is_available_at, parse_market_timestamp


LIQUIDITY_FIELDS = (
    ("closing_auction_notional_usd", "closing_auction_volume"),
    ("last_30m_notional_usd", "last_30_minutes_turnover"),
    ("last_60m_notional_usd", "last_60_minutes_turnover"),
    ("adv20_notional_usd", "20_session_ADV_fallback"),
)

INDEX_KEYS = {
    "SPX": "SPX", "SPY": "SPX", "S&P 500": "SPX", "ES": "SPX",
    "NDX": "NDX", "QQQ": "NDX", "NASDAQ-100": "NDX",
    "SOX": "SOX", "SOXX": "SOX", "SEMICONDUCTORS": "SOX",
}

SOURCE_QUALITY = {
    "official": 1.0,
    "issuer": 1.0,
    "licensed": .9,
    "reliable_api": .85,
    "local_csv": .7,
    "user_supplied": .65,
    "manual": .55,
    "unknown": .4,
}

DEFAULT_EPISODE_CONFIG = {
    "methodology_version": "single-stock-letf-episode/2.0",
    "baseline_lookback_sessions": 20,
    "minimum_history_sessions": 20,
    "building_percentile": 80.0,
    "minimum_drawup_from_baseline_pct": 25.0,
    "peak_tolerance_pct": 2.0,
    "complete_progress_pct": 95.0,
    "releveraging_flow_sessions": 5,
    "calibration_status": "HEURISTIC_UNCALIBRATED",
    "flow_heavy_percentile": 80.0,
    "flow_normal_percentile": 40.0,
    "flow_cessation_persistence_sessions": 3,
    "percentile_minimum_history": 20,
    "flow_regime_minimum_history": 20,
    "velocity_minimum_history": 20,
    "footprint_minimum_history": 20,
    "acceleration_percentile_threshold": 80.0,
    "normalization_percentile": 40.0,
    "crowding_percentile": 80.0,
    "stress_approaching_sigma": 1.0,
}

METHODOLOGY = {
    "methodology_version": "us-letf-leverage/3.0",
    "formulae": [
        {"id": "estimated_net_capital_flow", "expression": "Flow_t = ReportedNetCreationRedemption_t; otherwise DeltaShares_adjusted * NAV_t", "units": "USD"},
        {"id": "capital_flow", "expression": "Flow_t = ReportedNetCreationRedemption_t; otherwise (Shares_t - Shares_(t-1) * SplitAdjustmentFactor_t) * NAV_t", "units": "USD"},
        {"id": "historical_cost_capital_stock", "expression": "CapitalStock_t = CapitalStock_anchor + sum(Flow_tau)", "units": "USD"},
        {"id": "gross_leveraged_exposure", "expression": "GrossExposure_u = sum(AUM_i * abs(L_i))", "units": "USD"},
        {"id": "gross_target_exposure", "expression": "GrossExposure_u = sum(AUM_i * abs(L_i))", "units": "USD"},
        {"id": "net_directional_exposure", "expression": "NetExposure_u = sum(AUM_i * L_i)", "units": "USD"},
        {"id": "structural_progress", "expression": "StructuralProgress = 100 * (Peak - Current) / (Peak - Baseline), when Peak > Baseline", "units": "%"},
        {"id": "deleveraging_progress", "expression": "StructuralProgress = 100 * (Peak - Current) / (Peak - Baseline), when Peak > Baseline", "units": "%"},
        {"id": "leverage_footprint", "expression": "CapitalFootprint = GrossCapitalStock / FreeFloatMarketCap", "units": "ratio"},
        {"id": "exposure_footprint", "expression": "ExposureFootprint = GrossTargetExposure / FreeFloatMarketCap", "units": "ratio"},
        {"id": "peak_reduction", "expression": "PeakReduction_h = 100 * (max(CapitalStock over PIT window h) - Current) / max(CapitalStock over PIT window h)", "units": "%"},
        {"id": "progress_velocity", "expression": "ProgressVelocity_h = StructuralProgress_t - StructuralProgress_(t-h)", "units": "percentage_points"},
        {"id": "redemption_intensity", "expression": "RedemptionIntensity_h = max(-CapitalFlow_h, 0) / BeginningOfWindowCapitalStock", "units": "ratio"},
        {"id": "flow_acceleration", "expression": "FlowAcceleration = CapitalFlow_5D / 5 - CapitalFlow_20D / 20", "units": "USD_per_session"},
        {"id": "remaining_overhang", "expression": "RemainingOverhang = max(Current - Baseline, 0)", "units": "USD"},
        {"id": "mechanical_beta", "expression": "MechanicalBeta_u = sum(AUM_i * (L_i^2 - L_i))", "units": "USD"},
        {"id": "mechanical_rebalance", "expression": "Rebalance_i = AUM_i * (L_i^2 - L_i) * r_underlying", "units": "USD"},
        {"id": "sigma_scenario", "expression": "r_sigma = sigma_multiple * DailySigma20; ExpectedRebalance = MechanicalBeta * r_sigma", "units": "USD"},
        {"id": "mechanical_pressure", "expression": "MechanicalPressure = abs(MechanicalBeta * r_underlying) / SameUnderlyingLiquidityCapacity", "units": "ratio"},
        {"id": "mechanical_stress_distance", "expression": "abs(r*_q) = q * SameUnderlyingLiquidityCapacity / abs(MechanicalBeta)", "units": "return_ratio"},
        {"id": "stress_distance_sigma", "expression": "StressDistanceSigma_q = abs(r*_q) / DailySigma", "units": "sigma"},
        {"id": "rebalance_pressure", "expression": "Pressure = abs(ExpectedRebalance_u) / LiquidityCapacity_u", "units": "ratio"},
        {"id": "liquidity_pressure", "expression": "Pressure = abs(ExpectedRebalance_u) / LiquidityCapacity_u", "units": "ratio"},
        {"id": "aum_identity", "expression": "DeltaAUM = MarketReturnEffect + CapitalCreationRedemption", "units": "USD"},
    ],
    "sign_convention": "positive rebalance is BUY; negative rebalance is SELL",
    "liquidity_priority": [label for _field, label in LIQUIDITY_FIELDS],
    "semantic_warnings": [
        "ETF investor redemption is not broker forced liquidation.",
        "Leveraged-ETF daily rebalancing is not investor redemption.",
        "An AUM decline does not prove capital withdrawal.",
        "High deleveraging progress does not imply low remaining mechanical selling.",
        "Historical-Cost Capital Proxy uses first observed AUM when no true capital-stock anchor exists; that AUM already contains market-price effects.",
        "High leverage footprint is not the same as high current mechanical pressure.",
        "Mechanical Stress Distance is not a broker margin-call or liquidation price.",
        "Public hedge-fund proxies are not prime-broker gross leverage.",
    ],
}

HORIZON_SESSIONS = {"1m": 21, "3m": 63, "6m": 126, "all": None}
SIGMA_MULTIPLES = (-2.0, -1.5, -1.0, -.5, .5, 1.0, 1.5, 2.0)
STRESS_FRACTIONS = (.25, .50, 1.0)


def methodology() -> dict:
    output = deepcopy(METHODOLOGY)
    for formula in output["formulae"]:
        formula.setdefault("explanation_zh", f"{formula['id']} 的後端實際計算式。")
        formula.setdefault("explanation_en", f"Backend runtime calculation for {formula['id']}.")
        formula.setdefault("assumptions", [])
        formula.setdefault("limitations", [])
        formula.setdefault("source_fields", [])
        formula.setdefault("methodology_version", output["methodology_version"])
    return output


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _iso_day(value) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None


def percentile(value: float | None, sample: list[float | None],
               minimum_history: int = 1) -> float | None:
    clean = sorted(float(item) for item in sample if item is not None and math.isfinite(float(item)))
    if value is None or len(clean) < minimum_history:
        return None
    return 100.0 * (sum(item < value for item in clean) + .5 * sum(item == value for item in clean)) / len(clean)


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


def capital_footprint(gross_capital_stock_usd: float | None,
                      free_float_market_cap_usd: float | None = None,
                      full_market_cap_usd: float | None = None) -> dict:
    return calculate_footprint(
        gross_capital_stock_usd,
        free_float_market_cap_usd=free_float_market_cap_usd,
        full_market_cap_usd=full_market_cap_usd)


def exposure_footprint(gross_target_exposure_usd: float | None,
                       free_float_market_cap_usd: float | None = None,
                       full_market_cap_usd: float | None = None) -> dict:
    return calculate_footprint(
        gross_target_exposure_usd,
        free_float_market_cap_usd=free_float_market_cap_usd,
        full_market_cap_usd=full_market_cap_usd)


def peak_reduction(values: list[float | None], sessions: int | None = None) -> float | None:
    clean = [value for value in (values[-sessions:] if sessions else values)
             if value is not None and math.isfinite(value)]
    if not clean or clean[-1] is None:
        return None
    peak = max(clean)
    return 100.0 * (peak - clean[-1]) / peak if peak > 0 else None


def progress_velocity(progress_values: list[float | None], sessions: int) -> float | None:
    if sessions < 1 or len(progress_values) <= sessions:
        return None
    current, prior = progress_values[-1], progress_values[-sessions - 1]
    return current - prior if current is not None and prior is not None else None


def redemption_intensity(capital_flow_usd: float | None,
                         beginning_capital_stock_usd: float | None) -> float | None:
    if capital_flow_usd is None or beginning_capital_stock_usd in (None, 0):
        return None
    if beginning_capital_stock_usd < 0:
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
    params = {**DEFAULT_EPISODE_CONFIG, **(config or {})}
    if flow_5d_usd is None:
        return "UNAVAILABLE"
    if flow_5d_usd > 0:
        return "NET_INFLOW"
    if prior_elevated and cessation_persistent and redemption_percentile is not None and redemption_percentile <= float(params["flow_normal_percentile"]):
        return "FLOW_CESSATION"
    if redemption_percentile is not None and redemption_percentile >= float(params["flow_heavy_percentile"]):
        if acceleration_usd_per_session is not None and acceleration_usd_per_session < 0:
            return "REDEMPTION_ACCELERATING"
        return "HEAVY_REDEMPTION"
    if flow_5d_usd < 0 and acceleration_usd_per_session is not None and acceleration_usd_per_session >= 0:
        return "REDEMPTION_DECELERATING"
    return "REDEMPTION_DECELERATING" if prior_elevated else "INSUFFICIENT_HISTORY"


def mechanical_beta(rows: list[dict]) -> float | None:
    values = []
    for row in rows:
        aum, leverage = _number(row.get("aum_usd")), _number(row.get("leverage"))
        if aum is None or leverage is None:
            continue
        values.append(aum * (leverage ** 2 - leverage))
    return sum(values) if values else None


def mechanical_stress_distance(beta_usd: float | None, liquidity_capacity_usd: float | None,
                               fraction: float, daily_sigma: float | None = None) -> dict:
    magnitude = abs(beta_usd) if beta_usd is not None and beta_usd > 0 else None
    if magnitude in (None, 0) or liquidity_capacity_usd in (None, 0) or liquidity_capacity_usd < 0:
        return {"status": "UNAVAILABLE", "stress_fraction": fraction,
                "stress_return": None, "stress_return_pct": None,
                "stress_distance_sigma": None,
                "reason": "Mechanical Beta or same-underlying liquidity is unavailable"}
    stress_return = fraction * liquidity_capacity_usd / magnitude
    return {"status": "AVAILABLE", "stress_fraction": fraction,
            "stress_return": stress_return, "stress_return_pct": stress_return * 100,
            "stress_distance_sigma": stress_return / daily_sigma if daily_sigma not in (None, 0) else None,
            "reason": None if daily_sigma not in (None, 0) else "Daily volatility is unavailable"}


def aum_attribution(current: dict, previous: dict | None, investor_flow_usd: float | None,
                    expected_shares: float | None = None) -> dict:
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


def underlying_identity(row: dict) -> tuple[str, str]:
    raw_key = str(row.get("underlying_key") or row.get("underlying") or "").strip().upper()
    explicit_class = str(row.get("underlying_class") or "").strip().lower()
    key = INDEX_KEYS.get(raw_key, raw_key)
    if explicit_class in {"index", "single-stock", "other"}:
        underlying_class = explicit_class
    elif key in {"SPX", "NDX", "SOX"}:
        underlying_class = "index"
    elif key:
        underlying_class = "single-stock"
    else:
        underlying_class = "other"
    return underlying_class, key or "OTHER"


def normalize_record(row: dict) -> dict:
    """Normalize provider rows while preserving their original safe fields."""
    item = dict(row)
    observation_date = _iso_day(item.get("observation_date") or item.get("date"))
    published_raw = str(item.get("published_at") or "").strip()
    available_raw = str(item.get("available_at") or published_raw).strip()
    symbol = str(item.get("ticker") or item.get("symbol") or "").strip().upper()
    underlying_class, underlying_key = underlying_identity(item)
    leverage = _number(item.get("leverage"))
    nav = _number(item.get("nav"))
    shares = _number(item.get("shares_outstanding"))
    if not observation_date or not published_raw or not available_raw:
        raise ValueError("observation_date/date, published_at and available_at must be valid")
    try:
        published_at = parse_market_timestamp(published_raw).isoformat()
        available_at = parse_market_timestamp(available_raw).isoformat()
    except ValueError as exc:
        raise ValueError("published_at and available_at must be timezone-aware compatible timestamps") from exc
    if not symbol or not underlying_key or leverage in (None, 0) or nav is None or nav <= 0 or shares is None or shares < 0:
        raise ValueError("ticker, underlying_key, leverage, NAV and shares must be valid")
    aum = _number(item.get("aum_usd"))
    if aum is None:
        aum = nav * shares
    split_factor = _number(item.get("split_adjustment_factor"))
    if split_factor is None:
        split_factor = 1.0
    if split_factor <= 0:
        raise ValueError("split_adjustment_factor must be positive")
    inception = _iso_day(item.get("inception_date"))
    termination = _iso_day(item.get("termination_date"))
    effective_from = _iso_day(item.get("effective_from")) or inception or observation_date
    effective_to = _iso_day(item.get("effective_to"))
    source_quality = str(item.get("source_quality") or "unknown").strip().lower()
    survivorship_risk = item.get("survivorship_bias_risk")
    if survivorship_risk is None:
        survivorship_risk = True
    item.update({
        "date": observation_date,
        "observation_date": observation_date,
        "published_at": published_at,
        "available_at": available_at,
        "symbol": symbol,
        "ticker": symbol,
        "fund_name": item.get("fund_name"),
        "issuer": item.get("issuer"),
        "underlying": underlying_key,
        "underlying_key": underlying_key,
        "underlying_class": underlying_class,
        "underlying_group": f"{underlying_key}-linked" if underlying_class == "index" else underlying_class,
        "leverage": leverage,
        "direction": "long" if leverage > 0 else "inverse",
        "nav": nav,
        "shares_outstanding": shares,
        "aum_usd": aum,
        "split_adjustment_factor": split_factor,
        "split_adjustment": item.get("split_adjustment") or ("none" if split_factor == 1 else "provider_reported_factor"),
        "net_creation_redemption_usd": _number(item.get("net_creation_redemption_usd")),
        "reported_net_creation_redemption_usd": _number(item.get("reported_net_creation_redemption_usd") if "reported_net_creation_redemption_usd" in item else item.get("net_creation_redemption_usd")),
        "underlying_return_today": _number(item.get("underlying_return_today")),
        "free_float_market_cap_usd": _number(item.get("free_float_market_cap_usd")),
        "full_market_cap_usd": _number(item.get("full_market_cap_usd") if item.get("full_market_cap_usd") is not None else item.get("market_cap_usd")),
        "rv20_annualized": _number(item.get("rv20_annualized")),
        "daily_sigma20": _number(item.get("daily_sigma20") if item.get("daily_sigma20") is not None else item.get("sigma_daily")),
        "volatility_as_of": _iso_day(item.get("volatility_as_of")) or observation_date,
        "volatility_source": item.get("volatility_source"),
        "market_cap_as_of": _iso_day(item.get("market_cap_as_of")) or observation_date,
        "liquidity_observation_date": _iso_day(item.get("liquidity_observation_date")),
        "liquidity_available_at": item.get("liquidity_available_at"),
        "liquidity_source": item.get("liquidity_source"),
        "market_context_symbol": item.get("market_context_symbol"),
        "market_context_fetched_at": item.get("market_context_fetched_at"),
        "capital_stock_anchor_usd": _number(item.get("capital_stock_anchor_usd")),
        "inception_date": inception,
        "termination_date": termination,
        "effective_from": effective_from,
        "effective_to": effective_to,
        "source": item.get("source") or item.get("source_name") or "User-supplied ETF dataset",
        "source_name": item.get("source_name") or item.get("source") or "User-supplied ETF dataset",
        "source_quality": source_quality,
        "frequency": item.get("frequency") or "daily",
        "stale": bool(item.get("stale", False)),
        "revision_status": item.get("revision_status") or "as_reported",
        "survivorship_bias_risk": bool(survivorship_risk),
    })
    for field, _label in LIQUIDITY_FIELDS:
        item[field] = _number(item.get(field))
    return item


def universe_valid(record: dict, day: str) -> bool:
    """Return whether a product belonged to the known universe on ``day``."""
    if record.get("inception_date") and day < record["inception_date"]:
        return False
    if record.get("termination_date") and day > record["termination_date"]:
        return False
    if record.get("effective_from") and day < record["effective_from"]:
        return False
    if record.get("effective_to") and day > record["effective_to"]:
        return False
    return True


def _configured_universe() -> list[dict]:
    path = Path(__file__).resolve().parent.parent / "config" / "leveraged_etf_universe.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("products", [])
    except (OSError, json.JSONDecodeError):
        return []


def product_coverage(underlying_key: str, day: str, observed_rows: list[dict],
                     known_products: list[dict] | None = None) -> dict:
    registry = known_products if known_products is not None else _configured_universe()
    known_rows = [row for row in registry
                  if str(row.get("underlying_key") or "").upper() == underlying_key
                  and universe_valid(row, day)]
    known_tickers = sorted({str(row.get("ticker") or "").upper() for row in known_rows})
    observed_tickers = sorted({str(row.get("ticker") or row.get("symbol") or "").upper()
                               for row in observed_rows})
    if not known_tickers:
        known_tickers = observed_tickers[:]
        known_rows = observed_rows
    missing = sorted(set(known_tickers) - set(observed_tickers))
    known_issuers = sorted({str(row.get("issuer") or "UNKNOWN") for row in known_rows})
    observed_issuers = sorted({str(row.get("issuer") or "UNKNOWN") for row in observed_rows})
    ratio = len(set(observed_tickers) & set(known_tickers)) / len(known_tickers) if known_tickers else 0.0
    return {
        "known_active_products": known_tickers,
        "observed_products": observed_tickers,
        "known_product_count": len(known_tickers),
        "observed_product_count": len(set(observed_tickers) & set(known_tickers)),
        "coverage_ratio": ratio,
        "missing_products": missing,
        "known_issuers": known_issuers,
        "observed_issuers": observed_issuers,
        "status": "COMPLETE" if ratio == 1 else "PARTIAL" if ratio > 0 else "UNAVAILABLE",
        "economic_stress_adjusted": False,
    }


def calculate_capital_flow(current: dict, previous: dict | None) -> dict:
    """Calculate investor capital flow without ever using delta AUM."""
    reported = current.get("reported_net_creation_redemption_usd")
    if reported is not None:
        economic_change = None
        expected_shares = None if previous is None else previous["shares_outstanding"] * current["split_adjustment_factor"]
        method = "reported_net_creation_redemption"
        flow = reported
    elif previous is not None:
        expected_shares = previous["shares_outstanding"] * current["split_adjustment_factor"]
        economic_change = current["shares_outstanding"] - expected_shares
        flow = economic_change * current["nav"]
        method = ("delta_shares_times_current_nav" if current["split_adjustment_factor"] == 1
                  else "split_adjusted_shares_change_times_nav")
    else:
        expected_shares = None
        economic_change = None
        flow = None
        method = "unavailable_no_prior_observation"
    shares_change = None if previous is None else current["shares_outstanding"] - previous["shares_outstanding"]
    aum_change = None if previous is None else current["aum_usd"] - previous["aum_usd"]
    market_effect = (None if previous is None else
                     expected_shares * (current["nav"] - previous["nav"] / current["split_adjustment_factor"]))
    attribution = aum_attribution(current, previous, flow, expected_shares)
    return {
        "reported_net_creation_redemption_usd": reported,
        "shares_change": shares_change,
        "expected_shares_after_split": expected_shares,
        "economic_shares_change": economic_change,
        "split_adjustment_factor": current["split_adjustment_factor"],
        "estimated_net_capital_flow_usd": flow,
        "capital_flow_method": method,
        "aum_change_usd": aum_change,
        "estimated_market_effect_usd": market_effect,
        "aum_attribution": attribution,
        "aum_attribution_residual_usd": attribution["residual_usd"],
    }


def deleveraging_progress(baseline: float | None, peak: float | None, current: float | None) -> float | None:
    if baseline is None or peak is None or current is None or peak <= baseline:
        return None
    return min(100.0, max(0.0, 100.0 * (peak - current) / (peak - baseline)))


def remaining_overhang(baseline: float | None, current: float | None) -> float | None:
    if baseline is None or current is None:
        return None
    return max(current - baseline, 0.0)


def mechanical_rebalance(aum_usd: float, leverage: float, underlying_return: float) -> float:
    return aum_usd * (leverage ** 2 - leverage) * underlying_return


def _rolling_sum(rows: list[dict], sessions: int) -> float | None:
    if len(rows) < sessions:
        return None
    values = [row.get("capital_flow_usd") for row in rows[-sessions:]]
    return sum(values) if all(value is not None for value in values) else None


def detect_episode(history: list[dict], *, underlying_key: str, config: dict | None = None) -> dict:
    """Detect a reproducible episode using only observations available so far."""
    params = {**DEFAULT_EPISODE_CONFIG, **(config or {})}
    values = [row["capital_stock_usd"] for row in history]
    if not values:
        return {"episode_state": "UNAVAILABLE", "deleveraging_progress_pct": None,
                "baseline_method": f"TRAILING_MEDIAN_{int(params['baseline_lookback_sessions'])}D",
                "baseline_window_start": None, "baseline_window_end": None,
                "baseline_value": None, "baseline_observation_count": 0,
                "baseline_methodology_version": params["methodology_version"],
                "methodology_version": params["methodology_version"],
                "calibration_status": params["calibration_status"]}
    peak_all = max(values)
    peak_all_index = values.index(peak_all)
    fallback_reduction = 100.0 * (peak_all - values[-1]) / peak_all if peak_all > 0 else None
    minimum = int(params["minimum_history_sessions"])
    lookback = int(params["baseline_lookback_sessions"])
    start_index = None
    baseline_value = None
    baseline_index = None
    for index in range(minimum, len(values)):
        prior = values[max(0, index - lookback):index]
        if not prior:
            continue
        candidate = median(prior)
        rank = percentile(values[index], values[:index + 1])
        drawup = (values[index] / candidate - 1) * 100 if candidate > 0 else None
        if rank is not None and rank >= float(params["building_percentile"]) and drawup is not None and drawup >= float(params["minimum_drawup_from_baseline_pct"]):
            start_index = index
            baseline_value = candidate
            baseline_index = index - 1
            break
    if start_index is None:
        return {
            "episode_id": None,
            "underlying_key": underlying_key,
            "episode_state": "NORMAL" if len(values) >= minimum else "UNAVAILABLE",
            "baseline_date": None, "baseline_method": f"TRAILING_MEDIAN_{lookback}D",
            "baseline_window_start": None, "baseline_window_end": None,
            "baseline_value": None, "baseline_observation_count": 0,
            "baseline_methodology_version": params["methodology_version"],
            "peak_date": history[peak_all_index]["date"], "peak_value": peak_all,
            "current_value": values[-1], "deleveraging_progress_pct": None,
            "peak_to_current_reduction_pct": fallback_reduction,
            "remaining_overhang_usd": None,
            "remaining_overhang_pct_of_peak_excess": None,
            "methodology_version": params["methodology_version"],
            "calibration_status": params["calibration_status"],
            "baseline_status": "UNAVAILABLE_NOT_DEFENSIBLE",
        }
    episode_values = values[start_index:]
    peak_value = max(episode_values)
    peak_index = start_index + episode_values.index(peak_value)
    current = values[-1]
    progress = deleveraging_progress(baseline_value, peak_value, current)
    overhang = remaining_overhang(baseline_value, current)
    denominator = peak_value - baseline_value
    overhang_pct = 100.0 * overhang / denominator if overhang is not None and denominator > 0 else None
    recent = history[-int(params["releveraging_flow_sessions"]):]
    recent_values = [row.get("capital_flow_usd") for row in recent
                     if row.get("capital_flow_usd") is not None]
    recent_flow = sum(recent_values) if recent_values else None
    prior_current = values[-2] if len(values) > 1 else None
    rising = prior_current is not None and current > prior_current
    peak_tolerance = float(params["peak_tolerance_pct"]) / 100
    if progress is not None and progress >= float(params["complete_progress_pct"]) and overhang == 0:
        state = "COMPLETE"
    elif peak_index < len(values) - 1 and rising and recent_flow is not None and recent_flow > 0:
        state = "RELEVERAGING"
    elif current < peak_value * (1 - peak_tolerance) and recent_flow is not None and recent_flow < 0:
        state = "DELEVERAGING"
    elif current >= peak_value * (1 - peak_tolerance):
        state = "PEAKED" if peak_index < len(values) - 1 else "BUILDING"
    else:
        state = "PEAKED"
    peak_versions = []
    running_peak = None
    for index in range(start_index, len(values)):
        if running_peak is None or values[index] > running_peak:
            running_peak = values[index]
            peak_versions.append({"version": len(peak_versions) + 1,
                                  "peak_date": history[index]["date"], "peak_value": running_peak})
    return {
        "episode_id": f"{underlying_key}-{history[start_index]['date']}",
        "underlying_key": underlying_key,
        "episode_start": history[start_index]["date"],
        "episode_state": state,
        # Kept for response compatibility, deliberately null because the
        # baseline is a window statistic rather than one day's observation.
        "baseline_date": None,
        "baseline_method": f"TRAILING_MEDIAN_{lookback}D",
        "baseline_window_start": history[max(0, start_index - lookback)]["date"],
        "baseline_window_end": history[start_index - 1]["date"],
        "baseline_value": baseline_value,
        "baseline_observation_count": len(history[max(0, start_index - lookback):start_index]),
        "baseline_methodology_version": params["methodology_version"],
        "peak_date": history[peak_index]["date"],
        "peak_value": peak_value,
        "peak_versions": peak_versions,
        "current_value": current,
        "deleveraging_progress_pct": progress,
        "peak_to_current_reduction_pct": 100.0 * (peak_value - current) / peak_value if peak_value > 0 else None,
        "remaining_overhang_usd": overhang,
        "remaining_overhang_pct_of_peak_excess": overhang_pct,
        "methodology_version": params["methodology_version"],
        "calibration_status": params["calibration_status"],
        "baseline_status": "FIXED_FOR_EPISODE",
        "heuristic_parameters": {key: value for key, value in params.items() if key not in {"methodology_version", "calibration_status"}},
    }


def _prepare_histories(rows: list[dict], as_of: str | None) -> tuple[dict[str, list[dict]], list[dict]]:
    cutoff = as_of or "2099-12-31T23:59:59Z"
    normalized = [normalize_record(row) for row in rows]
    eligible = [row for row in normalized
                if is_available_at(row["available_at"], cutoff)
                and row["observation_date"] <= parse_market_timestamp(cutoff).date().isoformat()
                and universe_valid(row, row["observation_date"])]
    histories: dict[str, list[dict]] = defaultdict(list)
    for row in sorted(eligible, key=lambda item: (item["symbol"], item["date"], item["available_at"])):
        histories[row["symbol"]].append(row)
    calculated = []
    for symbol, history in histories.items():
        capital_stock = None
        previous = None
        anchor_method = None
        for index, row in enumerate(history):
            flow = calculate_capital_flow(row, previous)
            if index == 0:
                capital_stock = row.get("capital_stock_anchor_usd")
                if capital_stock is None:
                    capital_stock = row["aum_usd"]
                anchor_method = ("PROVIDER_REPORTED_CAPITAL_STOCK"
                                 if row.get("capital_stock_anchor_usd") is not None
                                 else "FIRST_OBSERVED_AUM_PROXY")
            elif flow["estimated_net_capital_flow_usd"] is not None:
                capital_stock += flow["estimated_net_capital_flow_usd"]
            calculated_row = {**row, **flow,
                              "capital_stock_usd": capital_stock,
                              "capital_stock_anchor_method": anchor_method}
            calculated.append(calculated_row)
            previous = row
    return histories, sorted(calculated, key=lambda item: (item["date"], item["symbol"]))


def _snapshots(calculated: list[dict]) -> dict[str, list[dict]]:
    by_symbol: dict[str, list[dict]] = defaultdict(list)
    for row in calculated:
        by_symbol[row["symbol"]].append(row)
    dates = sorted({row["date"] for row in calculated})
    snapshots = {}
    for day in dates:
        rows = []
        for history in by_symbol.values():
            known = [row for row in history if row["date"] <= day and universe_valid(row, day)]
            if known:
                rows.append(known[-1])
        snapshots[day] = rows
    return snapshots


def _liquidity(rows: list[dict]) -> dict:
    capacities = {}
    for field, label in LIQUIDITY_FIELDS:
        values = [row.get(field) for row in rows if row.get(field) is not None and row[field] > 0]
        capacities[label] = max(values) if values else None
    selected = next((label for _field, label in LIQUIDITY_FIELDS if capacities[label] is not None), None)
    selected_field = next((field for field, label in LIQUIDITY_FIELDS if label == selected), None)
    source_row = max(
        (row for row in rows if selected_field and row.get(selected_field) == capacities.get(selected)),
        key=lambda row: row.get("available_at") or "", default=None)
    return {"capacities_usd": capacities,
            "selected_capacity_usd": capacities.get(selected) if selected else None,
            "denominator_type": selected,
            "denominator_underlying_key": rows[0]["underlying_key"] if rows else None,
            "denominator_source": (source_row.get("liquidity_source") or source_row.get("source")) if source_row else None,
            "denominator_observation_date": (source_row.get("liquidity_observation_date") or source_row.get("observation_date")) if source_row else None,
            "denominator_available_at": (source_row.get("liquidity_available_at") or source_row.get("available_at")) if source_row else None,
            "denominator_freshness": "STALE" if source_row and source_row.get("stale") else
                                     "FRESH" if source_row else "UNAVAILABLE"}


def _rebalance_snapshot(rows: list[dict], underlying_return: float | None) -> dict:
    liquidity = _liquidity(rows)
    if underlying_return is None:
        total = None
        funds = [{"ticker": row["ticker"], "expected_rebalance_usd": None} for row in rows]
    else:
        funds = [{"ticker": row["ticker"],
                  "expected_rebalance_usd": mechanical_rebalance(row["aum_usd"], row["leverage"], underlying_return)}
                 for row in rows]
        total = sum(row["expected_rebalance_usd"] for row in funds)
    capacity = liquidity["selected_capacity_usd"]
    pressure = abs(total) / capacity if total is not None and capacity else None
    return {
        "underlying_return": underlying_return,
        "expected_rebalance_usd": total,
        "direction": "BUY" if total is not None and total > 0 else "SELL" if total is not None and total < 0 else "FLAT" if total == 0 else "UNAVAILABLE",
        "liquidity_capacity_usd": capacity,
        "numerator_usd": abs(total) if total is not None else None,
        "denominator_usd": capacity,
        "liquidity_denominator_type": liquidity["denominator_type"],
        "liquidity_method": liquidity["denominator_type"],
        "liquidity_capacities_usd": liquidity["capacities_usd"],
        "liquidity_observation_date": liquidity["denominator_observation_date"],
        "liquidity_available_at": liquidity["denominator_available_at"],
        "liquidity_freshness": liquidity["denominator_freshness"],
        "liquidity_source": liquidity["denominator_source"],
        "rebalance_pressure_ratio": pressure,
        "liquidity_ratios": {
            name: (abs(total) / capacity if total is not None and capacity else None)
            for name, capacity in liquidity["capacities_usd"].items()
        },
        "funds": funds,
    }


def _quality(rows: list[dict], product_coverage_ratio: float = 1.0) -> dict:
    if not rows:
        return {"coverage": 0.0, "freshness": 0.0, "source_quality": 0.0, "confidence": 0.0}
    flow_coverage = sum(row.get("estimated_net_capital_flow_usd") is not None for row in rows) / len(rows)
    freshness = sum(not row.get("stale", False) for row in rows) / len(rows)
    qualities = [SOURCE_QUALITY.get(str(row.get("source_quality") or "unknown").lower(), SOURCE_QUALITY["unknown"]) for row in rows]
    source_quality = sum(qualities) / len(qualities)
    combined_coverage = flow_coverage * product_coverage_ratio
    return {"coverage": combined_coverage, "flow_coverage": flow_coverage,
            "product_coverage": product_coverage_ratio,
            "freshness": freshness, "source_quality": source_quality,
            "confidence": combined_coverage * freshness * source_quality,
            "model_calibration": "HEURISTIC_UNCALIBRATED"}


def _daily_sigma(rows: list[dict]) -> dict:
    explicit = [row.get("daily_sigma20") for row in rows if row.get("daily_sigma20") is not None]
    annualized = [row.get("rv20_annualized") for row in rows if row.get("rv20_annualized") is not None]
    if explicit:
        sigma = explicit[-1]
        definition = "DAILY_REALIZED_VOLATILITY_20D"
        annualization = "already_daily_not_divided"
    elif annualized:
        sigma = annualized[-1] / math.sqrt(252)
        definition = "RV20_ANNUALIZED_DIVIDED_BY_SQRT_252"
        annualization = 252
    else:
        sigma = None
        definition = "UNAVAILABLE"
        annualization = None
    return {"status": "AVAILABLE" if sigma not in (None, 0) else "UNAVAILABLE",
            "volatility_definition": definition, "lookback": 20,
            "annualization": annualization, "sigma_daily": sigma,
            "as_of": max((row.get("volatility_as_of") or "" for row in rows), default=None) or None}


def build_normalization(*, episode: dict, exposure_footprint_percentile: float | None,
                        remaining_overhang_percentile: float | None, flow_state: str,
                        mechanical_beta_change_20d_pct: float | None,
                        pressure_1sigma: float | None, pressure_2sigma: float | None,
                        stress_distance_50_sigma: float | None,
                        cross_strategy: dict | None = None, config: dict | None = None) -> dict:
    params = {**DEFAULT_EPISODE_CONFIG, **(config or {})}
    progress = episode.get("deleveraging_progress_pct")
    overhang = episode.get("remaining_overhang_usd")
    normal_cutoff = float(params["normalization_percentile"])
    crowd_cutoff = float(params["crowding_percentile"])
    if progress is None and exposure_footprint_percentile is None:
        stock_state = "UNAVAILABLE"
    elif ((progress is not None and progress >= float(params["complete_progress_pct"]) and overhang == 0)
          or (exposure_footprint_percentile is not None and exposure_footprint_percentile <= normal_cutoff
              and (overhang in (None, 0) or (remaining_overhang_percentile is not None and remaining_overhang_percentile <= normal_cutoff)))):
        stock_state = "NORMALIZED"
    elif progress is not None and progress > 0:
        stock_state = "NORMALIZING"
    elif exposure_footprint_percentile is not None and exposure_footprint_percentile >= crowd_cutoff:
        stock_state = "ELEVATED"
    else:
        stock_state = "MIDRANGE"
    flow_map = {"REDEMPTION_ACCELERATING": "ACCELERATING", "HEAVY_REDEMPTION": "HEAVY",
                "REDEMPTION_DECELERATING": "DECELERATING", "FLOW_CESSATION": "CESSATION",
                "NET_INFLOW": "INFLOW_RETURNED", "UNAVAILABLE": "UNAVAILABLE",
                "INSUFFICIENT_HISTORY": "UNAVAILABLE"}
    flow_dimension = flow_map.get(flow_state, "UNAVAILABLE")
    if pressure_1sigma is None and stress_distance_50_sigma is None:
        mechanical_state = "UNAVAILABLE"
    elif ((stress_distance_50_sigma is not None and stress_distance_50_sigma <= float(params["stress_approaching_sigma"]))
          or (pressure_2sigma is not None and pressure_2sigma >= .5)):
        mechanical_state = "HIGH"
    elif mechanical_beta_change_20d_pct is not None and mechanical_beta_change_20d_pct < 0:
        mechanical_state = "FALLING"
    else:
        mechanical_state = "NORMALIZED"
    transmission = cross_strategy or {}
    confirmed = sum(str(transmission.get(key, "")).upper() in {
        "CONFIRMED", "ELEVATED", "DETERIORATING", "SHORT_GAMMA", "LONG_BUT_WEAKENING"
    } for key in ("momentum_unwind", "high_beta_unwind", "breadth", "dealer_gamma", "cta"))
    stabilizing = sum(str(value).upper() in {"STABILIZING", "IMPROVING", "NORMALIZED"}
                      for value in transmission.values())
    if not transmission or all(value in (None, "UNAVAILABLE") for value in transmission.values()):
        market_state = "UNAVAILABLE"
    elif confirmed >= 2:
        market_state = "CONTAGION"
    elif stabilizing >= 2:
        market_state = "STABILIZING"
    elif confirmed == 0 and stabilizing:
        market_state = "NORMALIZED"
    else:
        market_state = "MIXED"
    return {
        "leverage_stock": {"state": stock_state, "evidence": {
            "structural_progress_pct": progress, "remaining_overhang_usd": overhang,
            "remaining_overhang_percentile": remaining_overhang_percentile,
            "exposure_footprint_percentile": exposure_footprint_percentile}},
        "capital_flow": {"state": flow_dimension, "evidence": {"flow_state": flow_state}},
        "mechanical_channel": {"state": mechanical_state, "evidence": {
            "mechanical_beta_change_20d_pct": mechanical_beta_change_20d_pct,
            "pressure_1sigma_ratio": pressure_1sigma, "pressure_2sigma_ratio": pressure_2sigma,
            "stress_distance_50pct_sigma": stress_distance_50_sigma}},
        "market_outcome": {"state": market_state, "evidence": transmission},
        "calibration_status": params["calibration_status"],
    }


def determine_normalization_state(matrix: dict, *, capital_direction: str,
                                  flow_regime: str) -> tuple[str, list[str], list[str]]:
    stock = matrix["leverage_stock"]["state"]
    flow = matrix["capital_flow"]["state"]
    mech = matrix["mechanical_channel"]["state"]
    market = matrix["market_outcome"]["state"]
    drivers, contrary = [], []
    if flow == "INFLOW_RETURNED" and capital_direction == "RISING":
        state = "RELEVERAGING"; drivers = ["net inflow returned", "capital stock is rising"]
    elif market == "CONTAGION" and flow in {"ACCELERATING", "HEAVY"}:
        state = "CROSS_STRATEGY_UNWIND"; drivers = ["cross-strategy contagion confirmed", f"capital flow is {flow.lower()}"]
    elif mech == "HIGH" and flow in {"ACCELERATING", "HEAVY"}:
        state = "MECHANICAL_DELEVERAGING"; drivers = ["mechanical channel is high", f"capital flow is {flow.lower()}"]
    elif mech == "HIGH":
        state = "TRIGGERED"; drivers = ["mechanical channel is high"]
    elif flow == "DECELERATING":
        state = "FLOW_DECELERATING"; drivers = ["redemption rate is decelerating"]
    elif stock == "NORMALIZED" and flow in {"CESSATION", "INFLOW_RETURNED"} and mech in {"FALLING", "NORMALIZED"}:
        state = "NORMALIZED"; drivers = ["leverage stock normalized", "flow pressure faded", "mechanical channel is not high"]
    elif stock in {"NORMALIZING", "NORMALIZED"} and flow in {"DECELERATING", "CESSATION", "INFLOW_RETURNED"}:
        state = "NORMALIZING"; drivers = ["leverage stock is normalizing", "capital-flow pressure is fading"]
    elif stock == "ELEVATED" and capital_direction == "RISING":
        state = "LEVERAGE_BUILDING"; drivers = ["leverage stock is elevated and rising"]
    elif stock == "ELEVATED":
        state = "CROWDED"; drivers = ["leverage stock remains elevated"]
    elif stock == "UNAVAILABLE" and flow == "UNAVAILABLE" and mech == "UNAVAILABLE":
        state = "UNAVAILABLE"; drivers = ["required leverage, flow and mechanical evidence are unavailable"]
    elif flow_regime in {"BEARISH_ROTATION", "BULLISH_ROTATION", "MIXED"}:
        state = "MIXED"; drivers = [f"capital flow regime is {flow_regime}"]
    else:
        state = "NORMAL"; drivers = ["no deterministic stress transition is active"]
    if market == "UNAVAILABLE":
        contrary.append("cross-strategy confirmation unavailable")
    elif market not in {"CONTAGION", "MIXED"} and state in {"MECHANICAL_DELEVERAGING", "CROSS_STRATEGY_UNWIND"}:
        contrary.append(f"market outcome is {market}")
    if flow == "INFLOW_RETURNED" and state not in {"RELEVERAGING", "NORMALIZED", "NORMALIZING"}:
        contrary.append("net inflow has returned")
    return state, drivers, contrary


EVENT_BY_STATE = {
    "LEVERAGE_BUILDING": "LEVERAGE_CROWDING_BUILDING",
    "CROWDED": "LEVERAGE_CROWDING_BUILDING",
    "MECHANICAL_DELEVERAGING": "MECHANICAL_DELEVERAGING_STARTED",
    "CROSS_STRATEGY_UNWIND": "CROSS_STRATEGY_UNWIND_CONFIRMED",
    "NORMALIZED": "DELEVERAGING_NORMALIZATION_CONFIRMED",
    "RELEVERAGING": "RELEVERAGING_DETECTED",
}


def build_agent_event(*, underlying: str, previous_state: str | None, current_state: str,
                      evidence: dict, drivers: list[str], contrary_evidence: list[str],
                      as_of: str, confidence: float, coverage: float,
                      previous_coverage: float | None = None,
                      previous_flow_state: str | None = None,
                      previous_evidence: dict | None = None) -> dict | None:
    event = EVENT_BY_STATE.get(current_state)
    threshold_changed = False
    if (evidence.get("flow_state") == "FLOW_CESSATION"
            and previous_flow_state != "FLOW_CESSATION"):
        event = "FLOW_CESSATION_DETECTED"
        threshold_changed = True
    elif (evidence.get("progress_velocity_regime") == "ELEVATED"
          and (previous_evidence or {}).get("progress_velocity_regime") != "ELEVATED"):
        event = "DELEVERAGING_ACCELERATING"
        threshold_changed = True
    if previous_coverage is not None and coverage < previous_coverage and coverage < 1:
        event = "DATA_COVERAGE_DEGRADED"
        threshold_changed = True
    elif previous_coverage is not None and coverage > previous_coverage and coverage >= 1:
        event = "DATA_RECOVERED"
        threshold_changed = True
    changed = previous_state != current_state or threshold_changed
    if not event or not changed:
        return None
    state_payload = {"underlying": underlying, "previous_state": previous_state,
                     "current_state": current_state, "as_of": as_of,
                     "methodology_version": METHODOLOGY["methodology_version"],
                     "evidence": evidence}
    state_hash = hashlib.sha256(json.dumps(state_payload, sort_keys=True, default=str).encode()).hexdigest()
    severity = "HIGH" if event in {"DELEVERAGING_ACCELERATING", "CROSS_STRATEGY_UNWIND_CONFIRMED", "DATA_COVERAGE_DEGRADED"} else "MEDIUM"
    return {"schema_version": "1.0", "event_id": f"{underlying}-{as_of}-{state_hash[:12]}",
            "event": event, "underlying": underlying, "severity": severity, "changed": True,
            "previous_state": previous_state, "current_state": current_state,
            "evidence": evidence, "drivers": drivers, "contrary_evidence": contrary_evidence,
            "data_as_of": as_of, "confidence": confidence, "coverage": coverage,
            "state_hash": state_hash}


def _rolling_field(rows: list[dict], field: str, sessions: int) -> float | None:
    if len(rows) < sessions:
        return None
    values = [row.get(field) for row in rows[-sessions:]]
    return sum(values) if all(value is not None for value in values) else None


def _beginning_stock(rows: list[dict], sessions: int) -> float | None:
    return rows[-sessions - 1].get("capital_stock_usd") if len(rows) > sessions else None


def _enrich_series(series: list[dict], *, key: str, episode_config: dict | None,
                   cross_strategy: dict | None) -> list[dict]:
    params = {**DEFAULT_EPISODE_CONFIG, **(episode_config or {})}
    redemption_history: list[float | None] = []
    progress_history: list[float | None] = []
    state_history: list[str] = []
    coverage_history: list[float] = []
    evidence_history: list[dict] = []
    for index, row in enumerate(series):
        pit = series[:index + 1]
        episode = detect_episode(pit, underlying_key=key, config=params)
        progress_history.append(episode.get("deleveraging_progress_pct"))
        flows = {sessions: _rolling_field(pit, "capital_flow_usd", sessions)
                 for sessions in (1, 5, 20)}
        long_flows = {sessions: _rolling_field(pit, "long_capital_flow_usd", sessions)
                      for sessions in (1, 5, 20)}
        inverse_flows = {sessions: _rolling_field(pit, "inverse_capital_flow_usd", sessions)
                         for sessions in (1, 5, 20)}
        intensities = {sessions: redemption_intensity(flows[sessions], _beginning_stock(pit, sessions))
                       for sessions in (1, 5, 20)}
        redemption_history.append(intensities[5])
        minimum_history = int(params["percentile_minimum_history"])
        intensity_percentile = percentile(intensities[5], redemption_history, minimum_history)
        acceleration = flow_acceleration(flows[5], flows[20])
        prior_percentiles = [percentile(value, redemption_history[:i + 1], minimum_history)
                             for i, value in enumerate(redemption_history[:-1]) if value is not None]
        prior_elevated = any(value is not None and value >= float(params["flow_heavy_percentile"])
                             for value in prior_percentiles[-20:])
        persistence = int(params["flow_cessation_persistence_sessions"])
        recent_percentiles = [percentile(value, redemption_history, minimum_history)
                              for value in redemption_history[-persistence:] if value is not None]
        cessation_persistent = len(recent_percentiles) == persistence and all(
            value is not None and value <= float(params["flow_normal_percentile"])
            for value in recent_percentiles)
        flow_state = classify_flow_state(
            flow_5d_usd=flows[5], acceleration_usd_per_session=acceleration,
            redemption_percentile=intensity_percentile, prior_elevated=prior_elevated,
            cessation_persistent=cessation_persistent, config=params)
        flow_regime = classify_flow_regime(long_flows[5], inverse_flows[5])
        beta_values = [item.get("mechanical_beta_usd") for item in pit]
        beta_change = ((beta_values[-1] / beta_values[-21] - 1) * 100
                       if len(beta_values) >= 21 and beta_values[-21] not in (None, 0)
                       and beta_values[-1] is not None else None)
        sigma = row.get("sigma_daily")
        capacity = row.get("liquidity_capacity_usd")
        pressure_1 = abs(row["mechanical_beta_usd"] * sigma) / capacity if (
            row.get("mechanical_beta_usd") is not None and sigma not in (None, 0)
            and capacity not in (None, 0)) else None
        pressure_2 = pressure_1 * 2 if pressure_1 is not None else None
        stress50 = mechanical_stress_distance(row.get("mechanical_beta_usd"), capacity, .5, sigma)
        footprint_values = [item.get("exposure_footprint") for item in pit]
        footprint_pctl = percentile(
            row.get("exposure_footprint"), footprint_values,
            int(params["footprint_minimum_history"]))
        overhang_values = []
        for cutoff in range(len(pit)):
            historical_episode = detect_episode(pit[:cutoff + 1], underlying_key=key, config=params)
            overhang_values.append(historical_episode.get("remaining_overhang_usd"))
        overhang_pctl = percentile(
            episode.get("remaining_overhang_usd"), overhang_values, minimum_history)
        matrix = build_normalization(
            episode=episode, exposure_footprint_percentile=footprint_pctl,
            remaining_overhang_percentile=overhang_pctl, flow_state=flow_state,
            mechanical_beta_change_20d_pct=beta_change, pressure_1sigma=pressure_1,
            pressure_2sigma=pressure_2,
            stress_distance_50_sigma=stress50.get("stress_distance_sigma"),
            cross_strategy=cross_strategy, config=params)
        capital_direction = ("RISING" if len(pit) > 1 and pit[-1]["capital_stock_usd"] > pit[-2]["capital_stock_usd"]
                             else "FALLING" if len(pit) > 1 and pit[-1]["capital_stock_usd"] < pit[-2]["capital_stock_usd"]
                             else "STABLE" if len(pit) > 1 else "UNAVAILABLE")
        state, drivers, contrary = determine_normalization_state(
            matrix, capital_direction=capital_direction, flow_regime=flow_regime)
        velocity_5d = progress_velocity(progress_history, 5)
        velocity_history = [progress_velocity(progress_history[:end], 5)
                            for end in range(6, len(progress_history) + 1)]
        velocity_percentile = percentile(
            velocity_5d, velocity_history, int(params["velocity_minimum_history"]))
        evidence = {
            "structural_progress_pct": episode.get("deleveraging_progress_pct"),
            "progress_velocity_5d_pp": velocity_5d,
            "progress_velocity_5d_percentile": velocity_percentile,
            "progress_velocity_regime": (
                "ELEVATED" if velocity_percentile is not None and
                velocity_percentile >= float(params["acceleration_percentile_threshold"])
                else "NORMAL" if velocity_percentile is not None else "INSUFFICIENT_HISTORY"),
            "redemption_intensity_5d_pct": intensities[5] * 100 if intensities[5] is not None else None,
            "remaining_overhang_percentile": overhang_pctl,
            "exposure_footprint_percentile": footprint_pctl,
            "rebalance_pressure_1sigma_pct": pressure_1 * 100 if pressure_1 is not None else None,
            "stress_distance_50pct_sigma": stress50.get("stress_distance_sigma"),
            "momentum_unwind": (cross_strategy or {}).get("momentum_unwind", "UNAVAILABLE"),
            "flow_state": flow_state,
        }
        coverage = float(row.get("product_coverage_ratio") or 0)
        event = build_agent_event(
            underlying=key, previous_state=state_history[-1] if state_history else None,
            current_state=state, evidence=evidence, drivers=drivers,
            contrary_evidence=contrary, as_of=row["date"],
            confidence=coverage * float(row.get("source_quality_score") or 0),
            coverage=coverage, previous_coverage=coverage_history[-1] if coverage_history else None,
            previous_flow_state=series[index - 1].get("flow_state") if index else None,
            previous_evidence=evidence_history[-1] if evidence_history else None)
        snapshot_payload = {"underlying": key, "as_of": row["date"], "state": state,
                            "evidence": evidence,
                            "methodology_version": METHODOLOGY["methodology_version"]}
        input_snapshot_hash = hashlib.sha256(
            json.dumps(snapshot_payload, sort_keys=True, default=str).encode()).hexdigest()
        row.update({
            "episode": episode,
            "peak_reduction": {name: peak_reduction(
                [item["capital_stock_usd"] for item in pit], sessions)
                for name, sessions in HORIZON_SESSIONS.items()},
            "progress_velocity": {f"{sessions}d_pp": progress_velocity(progress_history, sessions)
                                  for sessions in (1, 5, 20)},
            "capital_flow_1d_usd": flows[1], "capital_flow_5d_usd": flows[5],
            "capital_flow_20d_usd": flows[20],
            "long_flow_1d_usd": long_flows[1], "long_flow_5d_usd": long_flows[5],
            "long_flow_20d_usd": long_flows[20],
            "inverse_flow_1d_usd": inverse_flows[1], "inverse_flow_5d_usd": inverse_flows[5],
            "inverse_flow_20d_usd": inverse_flows[20],
            **{f"gross_capital_flow_{sessions}d_usd": (
                abs(long_flows[sessions]) + abs(inverse_flows[sessions])
                if long_flows[sessions] is not None and inverse_flows[sessions] is not None else None)
               for sessions in (1, 5, 20)},
            **{f"net_directional_capital_flow_{sessions}d_usd": (
                long_flows[sessions] - inverse_flows[sessions]
                if long_flows[sessions] is not None and inverse_flows[sessions] is not None else None)
               for sessions in (1, 5, 20)},
            "redemption_intensity": {f"{sessions}d": intensities[sessions] for sessions in (1, 5, 20)},
            "redemption_intensity_5d_percentile": intensity_percentile,
            "redemption_intensity_reference": "BEGINNING_OF_WINDOW_CAPITAL_STOCK",
            "flow_acceleration_usd_per_session": acceleration,
            "flow_state": flow_state, "flow_regime": flow_regime,
            "mechanical_beta_change_20d_pct": beta_change,
            "pressure_1sigma_ratio": pressure_1, "pressure_2sigma_ratio": pressure_2,
            "stress_distance_50pct_sigma": stress50.get("stress_distance_sigma"),
            "normalization": matrix, "normalization_state": state,
            "normalization_transition": {"previous_state": state_history[-1] if state_history else None,
                "current_state": state, "changed": not state_history or state_history[-1] != state,
                "drivers": drivers, "contrary_evidence": contrary,
                "confidence": coverage * float(row.get("source_quality_score") or 0),
                "as_of": row["date"], "state_timestamp": row["date"],
                "methodology_version": METHODOLOGY["methodology_version"],
                "input_snapshot_hash": input_snapshot_hash},
            "agent_event": event,
        })
        state_history.append(state)
        coverage_history.append(coverage)
        evidence_history.append(evidence)
    return series


def _aggregate_underlying(key: str, snapshots: dict[str, list[dict]], *, scenarios: list[float],
                          actual_return: float | None, episode_config: dict | None,
                          known_products: list[dict] | None = None,
                          cross_strategy: dict | None = None) -> dict:
    history_params = {**DEFAULT_EPISODE_CONFIG, **(episode_config or {})}
    minimum_history = int(history_params["percentile_minimum_history"])
    footprint_minimum = int(history_params["footprint_minimum_history"])
    series = []
    pressure_history: dict[float, list[float]] = defaultdict(list)
    latest_rows = []
    for day, snapshot in snapshots.items():
        rows = [row for row in snapshot if row["underlying_key"] == key]
        if not rows:
            continue
        latest_rows = rows
        flows_today = [row["estimated_net_capital_flow_usd"] for row in rows if row["date"] == day and row["estimated_net_capital_flow_usd"] is not None]
        long_flows_today = [row["estimated_net_capital_flow_usd"] for row in rows if row["date"] == day and row["leverage"] > 0 and row["estimated_net_capital_flow_usd"] is not None]
        inverse_flows_today = [row["estimated_net_capital_flow_usd"] for row in rows if row["date"] == day and row["leverage"] < 0 and row["estimated_net_capital_flow_usd"] is not None]
        capital_stock = sum(row["capital_stock_usd"] for row in rows)
        gross_exposure = sum(row["aum_usd"] * abs(row["leverage"]) for row in rows)
        free_float_values = [row["free_float_market_cap_usd"] for row in rows if row.get("free_float_market_cap_usd") not in (None, 0)]
        full_cap_values = [row["full_market_cap_usd"] for row in rows if row.get("full_market_cap_usd") not in (None, 0)]
        free_float = max(free_float_values) if free_float_values else None
        full_cap = max(full_cap_values) if full_cap_values else None
        beta = mechanical_beta(rows)
        liquidity = _liquidity(rows)
        volatility = _daily_sigma(rows)
        coverage = product_coverage(key, day, rows, known_products)
        footprint_capital = capital_footprint(capital_stock, free_float, full_cap)
        footprint_exposure = exposure_footprint(gross_exposure, free_float, full_cap)
        series.append({
            "date": day,
            "capital_stock_usd": capital_stock,
            "long_capital_stock_usd": sum(row["capital_stock_usd"] for row in rows if row["leverage"] > 0),
            "inverse_capital_stock_usd": sum(row["capital_stock_usd"] for row in rows if row["leverage"] < 0),
            "capital_flow_usd": sum(flows_today) if flows_today else None,
            "long_capital_flow_usd": sum(long_flows_today) if long_flows_today else None,
            "inverse_capital_flow_usd": sum(inverse_flows_today) if inverse_flows_today else None,
            "aum_usd": sum(row["aum_usd"] for row in rows),
            "gross_target_exposure_usd": gross_exposure,
            "net_directional_exposure_usd": sum(row["aum_usd"] * row["leverage"] for row in rows),
            "mechanical_beta_usd": beta,
            "capital_footprint": footprint_capital["value"],
            "exposure_footprint": footprint_exposure["value"],
            "market_cap_denominator_usd": footprint_exposure["denominator_usd"],
            "denominator_quality": footprint_exposure["denominator_quality"],
            "liquidity_capacity_usd": liquidity["selected_capacity_usd"],
            "liquidity_denominator_type": liquidity["denominator_type"],
            "sigma_daily": volatility["sigma_daily"],
            "product_coverage_ratio": coverage["coverage_ratio"],
            "source_quality_score": sum(SOURCE_QUALITY.get(str(row.get("source_quality") or "unknown").lower(), .4) for row in rows) / len(rows),
        })
        for shock in scenarios:
            pressure = _rebalance_snapshot(rows, shock)["rebalance_pressure_ratio"]
            if pressure is not None:
                pressure_history[shock].append(pressure)
    series = _enrich_series(series, key=key, episode_config=episode_config,
                            cross_strategy=cross_strategy)
    current = series[-1]
    episode = current["episode"]
    current_values = [row["capital_stock_usd"] for row in series]
    exposure_values = [row["gross_target_exposure_usd"] for row in series]
    current_rebalance = _rebalance_snapshot(latest_rows, actual_return)
    current_rebalance.update({"status": "AVAILABLE" if actual_return is not None else "UNAVAILABLE",
                              "historical_percentile": None})
    scenarios_output = []
    for shock in scenarios:
        item = _rebalance_snapshot(latest_rows, shock)
        item.update({"scenario_pct": shock * 100,
                     "historical_percentile": percentile(
                         item["rebalance_pressure_ratio"], pressure_history[shock], minimum_history)})
        scenarios_output.append(item)
    volatility = _daily_sigma(latest_rows)
    sigma_scenarios = []
    for multiple in SIGMA_MULTIPLES:
        shock = multiple * volatility["sigma_daily"] if volatility["sigma_daily"] is not None else None
        item = _rebalance_snapshot(latest_rows, shock)
        item.update({"sigma_multiple": multiple, "scenario_return": shock,
                     "scenario_pct": shock * 100 if shock is not None else None,
                     "status": "AVAILABLE" if shock is not None else "UNAVAILABLE",
                     "volatility": volatility})
        sigma_scenarios.append(item)
    liquidity = _liquidity(latest_rows)
    beta = mechanical_beta(latest_rows)
    stress_distances = []
    for fraction in STRESS_FRACTIONS:
        item = mechanical_stress_distance(beta, liquidity["selected_capacity_usd"], fraction,
                                          volatility["sigma_daily"])
        item.update({"liquidity_denominator": liquidity["denominator_type"],
                     "liquidity_as_of": liquidity["denominator_observation_date"],
                     "volatility_as_of": volatility["as_of"]})
        stress_distances.append(item)
    fund_details = []
    for row in latest_rows:
        current_fund_rebalance = mechanical_rebalance(row["aum_usd"], row["leverage"], actual_return) if actual_return is not None else None
        fund_details.append({key_name: row.get(key_name) for key_name in (
            "ticker", "symbol", "fund_name", "issuer", "observation_date", "underlying", "underlying_key", "underlying_class", "underlying_group", "leverage", "direction",
            "aum_usd", "nav", "shares_outstanding", "shares_change", "expected_shares_after_split",
            "economic_shares_change", "split_adjustment_factor", "split_adjustment",
            "split_event_effective_date", "split_event_first_adjusted_trading_date", "split_event_source",
            "reported_net_creation_redemption_usd",
            "estimated_net_capital_flow_usd", "capital_flow_method", "aum_change_usd", "estimated_market_effect_usd", "aum_attribution", "aum_attribution_residual_usd", "capital_stock_usd", "source",
            "source_quality", "published_at", "available_at", "stale", "revision_status",
            "capital_stock_anchor_method")})
        fund_details[-1]["current_rebalance_usd"] = current_fund_rebalance
        fund_details[-1]["scenario_rebalance"] = {
            f"{shock * 100:+g}%": mechanical_rebalance(row["aum_usd"], row["leverage"], shock)
            for shock in scenarios
        }
    one_month = current_values[-22] if len(current_values) >= 22 else None
    three_month = current_values[-64] if len(current_values) >= 64 else None
    overhang_history = [max(value - episode["baseline_value"], 0) for value in current_values] if episode.get("baseline_value") is not None else []
    flow_history = [abs(row["capital_flow_usd"]) for row in series if row["capital_flow_usd"] is not None]
    flow_5d = _rolling_sum(series, 5)
    flow_signal = None
    if flow_5d is not None and flow_history:
        magnitude = percentile(abs(flow_5d), flow_history, minimum_history)
        flow_signal = magnitude if flow_5d > 0 else -magnitude if flow_5d < 0 else 0.0
    footprint_capital_values = [row.get("capital_footprint") for row in series]
    footprint_exposure_values = [row.get("exposure_footprint") for row in series]
    cap_footprint = capital_footprint(current["capital_stock_usd"],
                                      max((row.get("free_float_market_cap_usd") or 0 for row in latest_rows), default=0) or None,
                                      max((row.get("full_market_cap_usd") or 0 for row in latest_rows), default=0) or None)
    exp_footprint = exposure_footprint(current["gross_target_exposure_usd"],
                                       max((row.get("free_float_market_cap_usd") or 0 for row in latest_rows), default=0) or None,
                                       max((row.get("full_market_cap_usd") or 0 for row in latest_rows), default=0) or None)
    coverage = product_coverage(key, current["date"], latest_rows, known_products)
    first_dates = [row.get("observation_date") for row in latest_rows if row.get("observation_date")]
    beta_change_20d = current.get("mechanical_beta_change_20d_pct")
    redemption_5d = current["redemption_intensity"]["5d"]
    aum_change_20d = ((current["aum_usd"] / series[-21]["aum_usd"] - 1) * 100
                      if len(series) >= 21 and series[-21]["aum_usd"] else None)
    exposure_change_20d = ((current["gross_target_exposure_usd"] / series[-21]["gross_target_exposure_usd"] - 1) * 100
                           if len(series) >= 21 and series[-21]["gross_target_exposure_usd"] else None)
    flow_normal_cutoff = float({**DEFAULT_EPISODE_CONFIG, **(episode_config or {})}["flow_normal_percentile"])
    balance_sheet_state = ("SELF_CORRECTING_BALANCE_SHEET_SHRINKAGE"
                           if beta_change_20d is not None and beta_change_20d < 0
                           and aum_change_20d is not None and aum_change_20d < 0
                           and exposure_change_20d is not None and exposure_change_20d < 0
                           and redemption_5d is not None
                           and current["redemption_intensity_5d_percentile"] is not None
                           and current["redemption_intensity_5d_percentile"] <= flow_normal_cutoff
                           else "NOT_CONFIRMED")
    output = {
        "underlying_key": key,
        "underlying_class": latest_rows[0]["underlying_class"],
        "as_of": current["date"],
        "published_at": max(row["published_at"] for row in latest_rows),
        "historical_cost_capital_stock_usd": current["capital_stock_usd"],
        "historical_cost_capital_label": (
            "Historical-Cost Capital Stock" if all(
                row.get("capital_stock_anchor_method") == "PROVIDER_REPORTED_CAPITAL_STOCK"
                for row in latest_rows) else "Historical-Cost Capital Proxy"),
        "historical_cost_capital_label_zh_hant": (
            "歷史成本資本存量" if all(
                row.get("capital_stock_anchor_method") == "PROVIDER_REPORTED_CAPITAL_STOCK"
                for row in latest_rows) else "歷史成本資本存量代理"),
        "anchor_method": ("PROVIDER_REPORTED_CAPITAL_STOCK" if all(
            row.get("capital_stock_anchor_method") == "PROVIDER_REPORTED_CAPITAL_STOCK"
            for row in latest_rows) else "FIRST_OBSERVED_AUM_PROXY"),
        "anchor_date": min(first_dates) if first_dates else None,
        "anchor_quality": ("PROVIDER_REPORTED" if all(
            row.get("capital_stock_anchor_method") == "PROVIDER_REPORTED_CAPITAL_STOCK"
            for row in latest_rows) else "PROXY_FIRST_OBSERVED_AUM"),
        "anchor_limitation": (None if all(
            row.get("capital_stock_anchor_method") == "PROVIDER_REPORTED_CAPITAL_STOCK"
            for row in latest_rows) else
            "第一筆 AUM 含市場價格效果，因此不是嚴格歷史成本。"),
        "long_capital_stock_usd": current["long_capital_stock_usd"],
        "inverse_capital_stock_usd": current["inverse_capital_stock_usd"],
        "gross_capital_stock_usd": current["long_capital_stock_usd"] + current["inverse_capital_stock_usd"],
        "aum_usd": current["aum_usd"],
        "gross_target_exposure_usd": current["gross_target_exposure_usd"],
        "net_directional_exposure_usd": current["net_directional_exposure_usd"],
        "capital_footprint": {**cap_footprint,
            "historical_percentile": percentile(
                current.get("capital_footprint"), footprint_capital_values, footprint_minimum),
            "change_1m": (current.get("capital_footprint") - series[-22].get("capital_footprint")
                          if len(series) >= 22 and current.get("capital_footprint") is not None and series[-22].get("capital_footprint") is not None else None),
            "change_3m": (current.get("capital_footprint") - series[-64].get("capital_footprint")
                          if len(series) >= 64 and current.get("capital_footprint") is not None and series[-64].get("capital_footprint") is not None else None)},
        "exposure_footprint": {**exp_footprint,
            "historical_percentile": percentile(
                current.get("exposure_footprint"), footprint_exposure_values, footprint_minimum),
            "change_1m": (current.get("exposure_footprint") - series[-22].get("exposure_footprint")
                          if len(series) >= 22 and current.get("exposure_footprint") is not None and series[-22].get("exposure_footprint") is not None else None),
            "change_3m": (current.get("exposure_footprint") - series[-64].get("exposure_footprint")
                          if len(series) >= 64 and current.get("exposure_footprint") is not None and series[-64].get("exposure_footprint") is not None else None)},
        "capital_stock_percentile": percentile(
            current["capital_stock_usd"], current_values, minimum_history),
        "gross_exposure_percentile": percentile(
            current["gross_target_exposure_usd"], exposure_values, minimum_history),
        "capital_stock_change_1m_pct": (current["capital_stock_usd"] / one_month - 1) * 100 if one_month not in (None, 0) else None,
        "capital_stock_change_3m_pct": (current["capital_stock_usd"] / three_month - 1) * 100 if three_month not in (None, 0) else None,
        "capital_stock_direction": "RISING" if len(current_values) > 1 and current_values[-1] > current_values[-2] else "FALLING" if len(current_values) > 1 and current_values[-1] < current_values[-2] else "STABLE" if len(current_values) > 1 else "UNAVAILABLE",
        "capital_flow_1d_usd": _rolling_sum(series, 1),
        "capital_flow_5d_usd": flow_5d,
        "capital_flow_20d_usd": _rolling_sum(series, 20),
        "capital_flow_signal": flow_signal,
        "long_flow_1d_usd": current["long_flow_1d_usd"],
        "long_flow_5d_usd": current["long_flow_5d_usd"],
        "long_flow_20d_usd": current["long_flow_20d_usd"],
        "inverse_flow_1d_usd": current["inverse_flow_1d_usd"],
        "inverse_flow_5d_usd": current["inverse_flow_5d_usd"],
        "inverse_flow_20d_usd": current["inverse_flow_20d_usd"],
        "gross_capital_flow_1d_usd": current["gross_capital_flow_1d_usd"],
        "gross_capital_flow_5d_usd": current["gross_capital_flow_5d_usd"],
        "gross_capital_flow_20d_usd": current["gross_capital_flow_20d_usd"],
        "net_directional_capital_flow_1d_usd": current["net_directional_capital_flow_1d_usd"],
        "net_directional_capital_flow_5d_usd": current["net_directional_capital_flow_5d_usd"],
        "net_directional_capital_flow_20d_usd": current["net_directional_capital_flow_20d_usd"],
        "redemption_intensity": current["redemption_intensity"],
        "redemption_intensity_5d_percentile": current["redemption_intensity_5d_percentile"],
        "redemption_intensity_reference": current["redemption_intensity_reference"],
        "flow_acceleration_usd_per_session": current["flow_acceleration_usd_per_session"],
        "flow_state": current["flow_state"], "flow_regime": current["flow_regime"],
        "episode": episode,
        "peak_reduction": current["peak_reduction"],
        "progress_velocity": current["progress_velocity"],
        "mechanical_beta_usd": beta,
        "rebalance_per_1pct_move_usd": beta * .01 if beta is not None else None,
        "mechanical_beta_change_20d_pct": beta_change_20d,
        "aum_change_20d_pct": aum_change_20d,
        "gross_target_exposure_change_20d_pct": exposure_change_20d,
        "balance_sheet_shrinkage_state": balance_sheet_state,
        "current_day_estimated_rebalance": current_rebalance,
        "scenarios": scenarios_output,
        "sigma_scenarios": sigma_scenarios,
        "volatility": volatility,
        "mechanical_stress_distances": stress_distances,
        "liquidity": liquidity,
        "cross_strategy_transmission": cross_strategy or {
            "momentum_unwind": "UNAVAILABLE", "high_beta_unwind": "UNAVAILABLE",
            "breadth": "UNAVAILABLE", "dealer_gamma": "UNAVAILABLE", "cta": "UNAVAILABLE",
            "public_hf_deleveraging_proxy": "UNAVAILABLE",
            "limitation": "Public proxies are not prime-broker gross leverage."},
        "normalization": current["normalization"],
        "normalization_state": current["normalization_state"],
        "normalization_transition": current["normalization_transition"],
        "agent_event": current["agent_event"],
        "events": [row["agent_event"] for row in series if row.get("agent_event")],
        "coverage": coverage,
        "funds": fund_details,
        "series": series,
        "history_sessions": len(series),
        "remaining_overhang_percentile": percentile(episode.get("remaining_overhang_usd"), overhang_history),
        "confidence": _quality(latest_rows, coverage["coverage_ratio"]),
        "survivorship_bias_risk": any(row.get("survivorship_bias_risk") for row in latest_rows),
        "metric_availability": {
            "historical_cost_capital_stock": {"status": "AVAILABLE",
                "reason": ("provider capital-stock anchor plus split-adjusted capital flows"
                           if all(row.get("capital_stock_anchor_method") == "PROVIDER_REPORTED_CAPITAL_STOCK"
                                  for row in latest_rows) else
                           "FIRST_OBSERVED_AUM_PROXY plus subsequent split-adjusted capital flows; first AUM includes price effects")},
            "capital_flow_1d": {"status": "AVAILABLE" if _rolling_sum(series, 1) is not None else "UNAVAILABLE",
                "reason": None if _rolling_sum(series, 1) is not None else "No split-adjusted share-change or issuer creation/redemption observation"},
            "capital_flow_5d": {"status": "AVAILABLE" if flow_5d is not None else "UNAVAILABLE",
                "reason": None if flow_5d is not None else "Fewer than 5 sessions with capital-flow observations"},
            "capital_flow_20d": {"status": "AVAILABLE" if _rolling_sum(series, 20) is not None else "UNAVAILABLE",
                "reason": None if _rolling_sum(series, 20) is not None else "Fewer than 20 sessions with capital-flow observations"},
            "deleveraging_progress": {"status": "AVAILABLE" if episode.get("deleveraging_progress_pct") is not None else "UNAVAILABLE",
                "reason": None if episode.get("deleveraging_progress_pct") is not None else episode.get("baseline_status")},
            "capital_footprint": {"status": cap_footprint["status"], "reason": cap_footprint["reason"]},
            "exposure_footprint": {"status": exp_footprint["status"], "reason": exp_footprint["reason"]},
            "progress_velocity_5d": {"status": "AVAILABLE" if current["progress_velocity"]["5d_pp"] is not None else "UNAVAILABLE",
                "reason": None if current["progress_velocity"]["5d_pp"] is not None else "Both PIT-valid progress endpoints are required"},
            "sigma_scenarios": {"status": volatility["status"], "reason": None if volatility["status"] == "AVAILABLE" else "20-session daily volatility is unavailable"},
            "mechanical_stress_distance": {"status": next(row for row in stress_distances if row["stress_fraction"] == .5)["status"],
                "reason": next(row for row in stress_distances if row["stress_fraction"] == .5)["reason"]},
            "current_rebalance": {"status": current_rebalance["status"],
                "reason": None if current_rebalance["status"] == "AVAILABLE" else "Current same-underlying return is unavailable"},
            "rebalance_pressure": {"status": "AVAILABLE" if current_rebalance["rebalance_pressure_ratio"] is not None else "UNAVAILABLE",
                "reason": None if current_rebalance["rebalance_pressure_ratio"] is not None else "Same-underlying liquidity capacity or current return is unavailable"},
        },
    }
    return output


def calculate_dataset(rows: list[dict], *, as_of: str | None = None,
                      underlying_returns: dict[str, float] | None = None,
                      scenarios: list[float] | None = None,
                      episode_config: dict | None = None,
                      known_products: list[dict] | None = None,
                      cross_strategy: dict[str, dict] | None = None) -> dict:
    """Calculate every underlying independently from a point-in-time universe."""
    scenarios = scenarios if scenarios is not None else [-.03, -.02, -.01, 0.0, .01, .02, .03]
    returns = {}
    for raw_key, value in (underlying_returns or {}).items():
        key = str(raw_key).upper().replace("-LINKED", "")
        returns[INDEX_KEYS.get(key, key)] = value
    if not rows:
        return {"schema_version": "leverage-api/1.0", "status": "UNAVAILABLE",
                "as_of": None, "underlyings": [], "methodology": methodology(),
                "survivorship_bias_risk": True,
                "reason": "No leveraged-ETF observations are configured"}
    _histories, calculated = _prepare_histories(rows, as_of)
    if not calculated:
        return {"schema_version": "leverage-api/1.0", "status": "UNAVAILABLE",
                "as_of": None, "underlyings": [], "methodology": methodology(),
                "survivorship_bias_risk": True,
                "reason": "No point-in-time eligible leveraged-ETF observations"}
    snapshots = _snapshots(calculated)
    keys = sorted({row["underlying_key"] for row in calculated})
    underlyings = []
    for key in keys:
        actual_return = returns.get(key)
        if actual_return is None:
            values = [row["underlying_return_today"] for row in snapshots[max(snapshots)]
                      if row["underlying_key"] == key and row.get("underlying_return_today") is not None]
            if values and all(abs(value - values[0]) < 1e-12 for value in values):
                actual_return = values[0]
        underlyings.append(_aggregate_underlying(key, snapshots, scenarios=scenarios,
                                                actual_return=actual_return,
                                                episode_config=episode_config,
                                                known_products=known_products,
                                                cross_strategy=(cross_strategy or {}).get(key)))
    return {
        "schema_version": "leverage-api/1.0",
        "status": "AVAILABLE",
        "as_of": max(row["as_of"] for row in underlyings),
        "published_at": max(row["published_at"] for row in underlyings),
        "underlyings": underlyings,
        "single_stock_etf": [row for row in underlyings if row["underlying_class"] == "single-stock"],
        "index_letf": [row for row in underlyings if row["underlying_class"] == "index"],
        "methodology": methodology(),
        "survivorship_bias_risk": any(row["survivorship_bias_risk"] for row in underlyings),
        "point_in_time": {"availability_cutoff": as_of, "uses_available_at": True,
                          "uses_versioned_universe": True, "future_funds_excluded": True,
                          "historical_states_use_only_available_inputs": True,
                          "methodology_version": METHODOLOGY["methodology_version"]},
    }
