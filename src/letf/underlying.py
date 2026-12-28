"""Current report of one underlying, built from its replayed sessions."""

from __future__ import annotations

from letf.methodology import episode_parameters
from letf.rebalance import (current_pressure_percentiles, mechanical_rebalance,
                            mechanical_stress_distance, signed_pressure)
from letf.records import source_quality_score
from letf.replay import FLOW_SESSIONS, replay_sessions
from letf.session import Session, build_session
from letf.windows import (PERCENTILE_WINDOW_YEARS, change, direction, field_percentile,
                          percent_change, percentile, window_percentile)


SIGMA_MULTIPLES = (-2.0, -1.5, -1.0, -.5, .5, 1.0, 1.5, 2.0)
STRESS_FRACTIONS = (.25, .50, 1.0)
MONTH_SESSIONS, QUARTER_SESSIONS = 21, 63

# Fields of the latest session that the report repeats at its top level.
_SESSION_FIELDS = (
    "long_capital_stock_usd", "inverse_capital_stock_usd", "aum_usd",
    "gross_target_exposure_usd", "net_directional_exposure_usd", "mechanical_beta_usd",
    *(f"{name}_{sessions}d_usd" for sessions in FLOW_SESSIONS for name in (
        "capital_flow", "long_flow", "inverse_flow", "gross_capital_flow",
        "net_directional_capital_flow")),
    "redemption_intensity", "redemption_intensity_5d_percentile",
    "redemption_intensity_reference", "flow_acceleration_usd_per_session",
    "flow_state", "flow_regime", "episode", "peak_reduction", "progress_velocity",
    "mechanical_beta_change_20d_pct", "normalization", "normalization_state",
    "normalization_transition", "agent_event",
)
_FUND_FIELDS = (
    "ticker", "symbol", "fund_name", "issuer", "observation_date", "underlying", "underlying_key",
    "underlying_class", "underlying_group", "leverage", "direction", "aum_usd", "nav",
    "shares_outstanding", "shares_change", "expected_shares_after_split", "economic_shares_change",
    "split_adjustment_factor", "split_adjustment", "split_event_effective_date",
    "split_event_first_adjusted_trading_date", "split_event_source",
    "reported_net_creation_redemption_usd", "gap_flow_usd", "estimated_net_capital_flow_usd",
    "capital_flow_method", "aum_change_usd", "estimated_market_effect_usd", "aum_attribution",
    "aum_attribution_residual_usd", "capital_stock_usd", "source", "source_quality",
    "published_at", "available_at", "stale", "revision_status", "capital_stock_anchor_method",
    "carried_forward",
)
_REPORTED_ANCHOR = {
    "historical_cost_capital_label": "Historical-Cost Capital Stock",
    "historical_cost_capital_label_zh_hant": "歷史成本資本存量",
    "anchor_method": "PROVIDER_REPORTED_CAPITAL_STOCK",
    "anchor_quality": "PROVIDER_REPORTED",
    "anchor_limitation": None,
}
_PROXY_ANCHOR = {
    "historical_cost_capital_label": "Historical-Cost Capital Proxy",
    "historical_cost_capital_label_zh_hant": "歷史成本資本存量代理",
    "anchor_method": "FIRST_OBSERVED_AUM_PROXY",
    "anchor_quality": "PROXY_FIRST_OBSERVED_AUM",
    "anchor_limitation": "第一筆 AUM 含市場價格效果，因此不是嚴格歷史成本。",
}
_UNKNOWN_TRANSMISSION = {
    "momentum_unwind": "UNAVAILABLE", "high_beta_unwind": "UNAVAILABLE",
    "breadth": "UNAVAILABLE", "dealer_gamma": "UNAVAILABLE", "cta": "UNAVAILABLE",
    "public_hf_deleveraging_proxy": "UNAVAILABLE",
    "limitation": "Public proxies are not prime-broker gross leverage.",
}


def _confidence(session: Session) -> dict:
    rows, product_ratio = session.rows, session.coverage["coverage_ratio"]
    flow_coverage = sum(row["estimated_net_capital_flow_usd"] is not None for row in rows) / len(rows)
    freshness = sum(not row["stale"] for row in rows) / len(rows)
    source_quality = source_quality_score(rows)
    coverage = flow_coverage * product_ratio
    return {"coverage": coverage, "flow_coverage": flow_coverage,
            "product_coverage": product_ratio,
            "freshness": freshness, "source_quality": source_quality,
            "confidence": coverage * freshness * source_quality,
            "model_calibration": "HEURISTIC_UNCALIBRATED"}


def _flow_signal(series: list[dict], minimum_history: int) -> float | None:
    """Rank the size of the five-session flow and keep its sign."""
    flow = series[-1]["capital_flow_5d_usd"]
    history = [abs(row["capital_flow_5d_usd"]) for row in series
               if row["capital_flow_5d_usd"] is not None]
    # With N complete daily flows there are N-4 overlapping five-session sums.
    magnitude = percentile(None if flow is None else abs(flow), history, max(1, minimum_history - 4))
    if magnitude is None:
        return None
    return magnitude if flow > 0 else -magnitude if flow < 0 else 0.0


def _scenarios(sessions: list[Session], moves: list[float], minimum_history: int) -> list[dict]:
    """Rank each fixed move against the same move applied to every past session."""
    output = []
    for move in moves:
        history = [session.rebalance(move)["rebalance_pressure_ratio"] for session in sessions]
        output.append({**sessions[-1].rebalance(move), "scenario_pct": move * 100,
                       "historical_percentile": percentile(history[-1], history, minimum_history)})
    return output


def _sigma_scenarios(session: Session) -> list[dict]:
    sigma = session.volatility["sigma_daily"]
    output = []
    for multiple in SIGMA_MULTIPLES:
        move = multiple * sigma if sigma is not None else None
        output.append({**session.rebalance(move),
                       "sigma_multiple": multiple, "scenario_return": move,
                       "scenario_pct": move * 100 if move is not None else None,
                       "status": "AVAILABLE" if move is not None else "UNAVAILABLE",
                       "volatility": session.volatility})
    return output


def _stress_distances(session: Session) -> list[dict]:
    liquidity, volatility = session.liquidity, session.volatility
    return [{**mechanical_stress_distance(
                session.totals["mechanical_beta_usd"], liquidity["selected_capacity_usd"],
                fraction, volatility["sigma_daily"]),
             "liquidity_denominator": liquidity["denominator_type"],
             "liquidity_as_of": liquidity["denominator_observation_date"],
             "volatility_as_of": volatility["as_of"]} for fraction in STRESS_FRACTIONS]


def _fund_details(row: dict, actual_return: float | None, moves: list[float]) -> dict:
    def trade(move: float) -> float:
        return mechanical_rebalance(row["aum_usd"], row["leverage"], move)

    return {**{field: row.get(field) for field in _FUND_FIELDS},
            "current_rebalance_usd": trade(actual_return) if actual_return is not None else None,
            "scenario_rebalance": {f"{move * 100:+g}%": trade(move) for move in moves}}


def _footprint_report(footprint: dict, series: list[dict], field: str, minimum_history: int) -> dict:
    return {**footprint,
            "historical_percentile": field_percentile(series, field, minimum_history),
            "change_1m": change(series, field, MONTH_SESSIONS),
            "change_3m": change(series, field, QUARTER_SESSIONS)}


def _shrinkage_state(changes: tuple[float | None, ...], redemption_percentile: float | None,
                     params: dict) -> str:
    """Confirm a shrinking balance sheet that is not driven by heavy redemptions."""
    confirmed = (all(value is not None and value < 0 for value in changes)
                 and redemption_percentile is not None
                 and redemption_percentile <= float(params["flow_normal_percentile"]))
    return "SELF_CORRECTING_BALANCE_SHEET_SHRINKAGE" if confirmed else "NOT_CONFIRMED"


def _metric(value: float | None, reason: str | None) -> dict:
    available = value is not None
    return {"status": "AVAILABLE" if available else "UNAVAILABLE",
            "reason": None if available else reason}


def _metric_availability(current: dict, session: Session, rebalance: dict,
                         stress_distances: list[dict], provider_anchored: bool) -> dict:
    half_liquidity = next(row for row in stress_distances if row["stress_fraction"] == .5)
    return {
        "historical_cost_capital_stock": {
            "status": "AVAILABLE",
            "reason": ("provider capital-stock anchor plus split-adjusted capital flows"
                       if provider_anchored else
                       "FIRST_OBSERVED_AUM_PROXY plus subsequent split-adjusted capital flows; "
                       "first AUM includes price effects")},
        "capital_flow_1d": _metric(
            current["capital_flow_1d_usd"],
            "No split-adjusted share-change or issuer creation/redemption observation"),
        "capital_flow_5d": _metric(current["capital_flow_5d_usd"],
                                   "Fewer than 5 sessions with capital-flow observations"),
        "capital_flow_20d": _metric(current["capital_flow_20d_usd"],
                                    "Fewer than 20 sessions with capital-flow observations"),
        "deleveraging_progress": _metric(current["episode"]["deleveraging_progress_pct"],
                                         current["episode"]["baseline_status"]),
        **{name: {field: footprint[field] for field in ("status", "reason")}
           for name, footprint in (("capital_footprint", session.capital_footprint),
                                   ("exposure_footprint", session.exposure_footprint))},
        "progress_velocity_5d": _metric(current["progress_velocity"]["5d_pp"],
                                        "Both PIT-valid progress endpoints are required"),
        "sigma_scenarios": _metric(session.volatility["sigma_daily"] or None,
                                   "20-session daily volatility is unavailable"),
        "mechanical_stress_distance": {field: half_liquidity[field] for field in ("status", "reason")},
        "current_rebalance": _metric(rebalance["underlying_return"],
                                     "Current same-underlying return is unavailable"),
        "rebalance_pressure": _metric(
            rebalance["rebalance_pressure_ratio"],
            "Same-underlying liquidity capacity or current return is unavailable"),
    }


def build_underlying(key: str, snapshots: dict[str, list[dict]], *, scenarios: list[float],
                     actual_return: float | None, episode_config: dict | None,
                     known_products: list[dict], cross_strategy: dict | None = None) -> dict:
    """Report one underlying from its ``{session: fund rows}`` snapshots.

    ``actual_return`` replaces the latest observed move of the underlying.
    """
    params = episode_parameters(episode_config)
    minimum_history = int(params["percentile_minimum_history"])
    footprint_minimum = int(params["footprint_minimum_history"])
    sessions = [build_session(key, day, rows, known_products) for day, rows in snapshots.items()]
    series = [session.totals for session in sessions]
    replay_sessions(series, key=key, episode_config=episode_config, cross_strategy=cross_strategy)
    latest, current = sessions[-1], series[-1]
    episode = current["episode"]

    rebalance = latest.rebalance(actual_return)
    pressures = [signed_pressure(row["rebalance_usd"], row["rebalance_pressure_ratio"])
                 for row in series[:-1]]
    pressures.append(signed_pressure(rebalance["expected_rebalance_usd"],
                                     rebalance["rebalance_pressure_ratio"]))
    rebalance.update(status="AVAILABLE" if actual_return is not None else "UNAVAILABLE",
                     **current_pressure_percentiles(pressures, minimum_history))
    stress_distances = _stress_distances(latest)
    provider_anchored = all(row["capital_stock_anchor_method"] == "PROVIDER_REPORTED_CAPITAL_STOCK"
                            for row in latest.rows)
    baseline = episode["baseline_value"]
    overhangs = ([max(row["capital_stock_usd"] - baseline, 0) for row in series]
                 if baseline is not None else [])
    beta = current["mechanical_beta_usd"]
    aum_change = percent_change(series, "aum_usd", 20)
    exposure_change = percent_change(series, "gross_target_exposure_usd", 20)
    return {
        **{field: current[field] for field in _SESSION_FIELDS},
        "underlying_key": key,
        "underlying_class": latest.rows[0]["underlying_class"],
        "as_of": current["date"],
        "published_at": max(row["published_at"] for row in latest.rows),
        "historical_cost_capital_stock_usd": current["capital_stock_usd"],
        **(_REPORTED_ANCHOR if provider_anchored else _PROXY_ANCHOR),
        "anchor_date": series[0]["date"],
        "gross_capital_stock_usd": (
            current["long_capital_stock_usd"] + current["inverse_capital_stock_usd"]),
        "capital_footprint": _footprint_report(
            latest.capital_footprint, series, "capital_footprint", footprint_minimum),
        "exposure_footprint": _footprint_report(
            latest.exposure_footprint, series, "exposure_footprint", footprint_minimum),
        "aum_percentile": field_percentile(series, "aum_usd", minimum_history),
        "capital_stock_percentile": field_percentile(series, "capital_stock_usd", minimum_history),
        "gross_exposure_percentile": field_percentile(
            series, "gross_target_exposure_usd", minimum_history),
        "percentile_windows": {
            name: {f"{years}y": window_percentile(series, field, years, minimum_history)
                   for years in PERCENTILE_WINDOW_YEARS}
            for name, field in (("capital_stock", "capital_stock_usd"),
                                ("gross_exposure", "gross_target_exposure_usd"))},
        "capital_stock_change_1m_pct": percent_change(series, "capital_stock_usd", MONTH_SESSIONS),
        "capital_stock_change_3m_pct": percent_change(series, "capital_stock_usd", QUARTER_SESSIONS),
        "capital_stock_direction": direction(series, "capital_stock_usd"),
        "capital_flow_signal": _flow_signal(series, minimum_history),
        "rebalance_per_1pct_move_usd": beta * .01 if beta is not None else None,
        "aum_change_20d_pct": aum_change,
        "gross_target_exposure_change_20d_pct": exposure_change,
        "balance_sheet_shrinkage_state": _shrinkage_state(
            (current["mechanical_beta_change_20d_pct"], aum_change, exposure_change),
            current["redemption_intensity_5d_percentile"], params),
        "current_day_estimated_rebalance": rebalance,
        "scenarios": _scenarios(sessions, scenarios, minimum_history),
        "sigma_scenarios": _sigma_scenarios(latest),
        "volatility": latest.volatility,
        "mechanical_stress_distances": stress_distances,
        "liquidity": latest.liquidity,
        "cross_strategy_transmission": cross_strategy or dict(_UNKNOWN_TRANSMISSION),
        "events": [row["agent_event"] for row in series if row["agent_event"]],
        "coverage": latest.coverage,
        "funds": [_fund_details(row, actual_return, scenarios) for row in latest.rows],
        "series": series,
        "history_sessions": len(series),
        "remaining_overhang_percentile": percentile(episode["remaining_overhang_usd"], overhangs),
        "confidence": _confidence(latest),
        "survivorship_bias_risk": any(row["survivorship_bias_risk"] for row in latest.rows),
        "metric_availability": _metric_availability(
            current, latest, rebalance, stress_distances, provider_anchored),
    }
