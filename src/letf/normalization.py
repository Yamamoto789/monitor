"""Four-dimension evidence matrix, its state machine and agent events."""

from __future__ import annotations

from letf.methodology import METHODOLOGY, episode_parameters
from letf.records import payload_hash


FLOW_DIMENSION = {
    "REDEMPTION_ACCELERATING": "ACCELERATING", "HEAVY_REDEMPTION": "HEAVY",
    "REDEMPTION_DECELERATING": "DECELERATING", "FLOW_CESSATION": "CESSATION",
    "NET_INFLOW": "INFLOW_RETURNED",
}
CONFIRMING_STATES = {"CONFIRMED", "ELEVATED", "DETERIORATING", "SHORT_GAMMA", "LONG_BUT_WEAKENING"}
CONFIRMING_CHANNELS = ("momentum_unwind", "high_beta_unwind", "breadth", "dealer_gamma", "cta")
STABILIZING_STATES = {"STABILIZING", "IMPROVING", "NORMALIZED"}
EVENT_BY_STATE = {
    "LEVERAGE_BUILDING": "LEVERAGE_CROWDING_BUILDING",
    "CROWDED": "LEVERAGE_CROWDING_BUILDING",
    "MECHANICAL_DELEVERAGING": "MECHANICAL_DELEVERAGING_STARTED",
    "CROSS_STRATEGY_UNWIND": "CROSS_STRATEGY_UNWIND_CONFIRMED",
    "NORMALIZED": "DELEVERAGING_NORMALIZATION_CONFIRMED",
    "RELEVERAGING": "RELEVERAGING_DETECTED",
}
HIGH_SEVERITY_EVENTS = {
    "DELEVERAGING_ACCELERATING", "CROSS_STRATEGY_UNWIND_CONFIRMED", "DATA_COVERAGE_DEGRADED"}


def _stock_state(progress: float | None, overhang: float | None, overhang_percentile: float | None,
                 footprint_percentile: float | None, params: dict) -> str:
    normal_cutoff = float(params["normalization_percentile"])
    if progress is None and footprint_percentile is None:
        return "UNAVAILABLE"
    episode_complete = (progress is not None and overhang == 0
                        and progress >= float(params["complete_progress_pct"]))
    small_overhang = overhang in (None, 0) or (
        overhang_percentile is not None and overhang_percentile <= normal_cutoff)
    small_footprint = footprint_percentile is not None and footprint_percentile <= normal_cutoff
    if episode_complete or (small_footprint and small_overhang):
        return "NORMALIZED"
    if progress is not None and progress > 0:
        return "NORMALIZING"
    if footprint_percentile is not None and footprint_percentile >= float(params["crowding_percentile"]):
        return "ELEVATED"
    return "MIDRANGE"


def _mechanical_state(beta_change_pct: float | None, pressure_1sigma: float | None,
                      pressure_2sigma: float | None, stress_sigma: float | None, params: dict) -> str:
    if pressure_1sigma is None and stress_sigma is None:
        return "UNAVAILABLE"
    if ((stress_sigma is not None and stress_sigma <= float(params["stress_approaching_sigma"]))
            or (pressure_2sigma is not None and pressure_2sigma >= .5)):
        return "HIGH"
    return "FALLING" if beta_change_pct is not None and beta_change_pct < 0 else "NORMALIZED"


def _market_state(transmission: dict) -> str:
    if all(value in (None, "UNAVAILABLE") for value in transmission.values()):
        return "UNAVAILABLE"
    confirmed = sum(str(transmission.get(channel, "")).upper() in CONFIRMING_STATES
                    for channel in CONFIRMING_CHANNELS)
    stabilizing = sum(str(value).upper() in STABILIZING_STATES for value in transmission.values())
    if confirmed >= 2:
        return "CONTAGION"
    if stabilizing >= 2:
        return "STABILIZING"
    return "NORMALIZED" if confirmed == 0 and stabilizing else "MIXED"


def build_normalization(*, episode: dict, exposure_footprint_percentile: float | None,
                        remaining_overhang_percentile: float | None, flow_state: str,
                        mechanical_beta_change_20d_pct: float | None,
                        pressure_1sigma: float | None, pressure_2sigma: float | None,
                        stress_distance_50_sigma: float | None,
                        cross_strategy: dict | None = None, config: dict | None = None) -> dict:
    params = episode_parameters(config)
    progress = episode.get("deleveraging_progress_pct")
    overhang = episode.get("remaining_overhang_usd")
    transmission = cross_strategy or {}
    return {
        "leverage_stock": {
            "state": _stock_state(progress, overhang, remaining_overhang_percentile,
                                  exposure_footprint_percentile, params),
            "evidence": {
                "structural_progress_pct": progress, "remaining_overhang_usd": overhang,
                "remaining_overhang_percentile": remaining_overhang_percentile,
                "exposure_footprint_percentile": exposure_footprint_percentile}},
        "capital_flow": {"state": FLOW_DIMENSION.get(flow_state, "UNAVAILABLE"),
                         "evidence": {"flow_state": flow_state}},
        "mechanical_channel": {
            "state": _mechanical_state(mechanical_beta_change_20d_pct, pressure_1sigma,
                                       pressure_2sigma, stress_distance_50_sigma, params),
            "evidence": {
                "mechanical_beta_change_20d_pct": mechanical_beta_change_20d_pct,
                "pressure_1sigma_ratio": pressure_1sigma, "pressure_2sigma_ratio": pressure_2sigma,
                "stress_distance_50pct_sigma": stress_distance_50_sigma}},
        "market_outcome": {"state": _market_state(transmission), "evidence": transmission},
        "calibration_status": params["calibration_status"],
    }


def _transition(stock: str, flow: str, mechanical: str, market: str, *,
                capital_direction: str, flow_regime: str) -> tuple[str, list[str]]:
    """Return the first matching state; the order of the tests is the priority."""
    redeeming = flow in {"ACCELERATING", "HEAVY"}
    if flow == "INFLOW_RETURNED" and capital_direction == "RISING":
        return "RELEVERAGING", ["net inflow returned", "capital stock is rising"]
    if market == "CONTAGION" and redeeming:
        return "CROSS_STRATEGY_UNWIND", ["cross-strategy contagion confirmed",
                                         f"capital flow is {flow.lower()}"]
    if mechanical == "HIGH" and redeeming:
        return "MECHANICAL_DELEVERAGING", ["mechanical channel is high", f"capital flow is {flow.lower()}"]
    if mechanical == "HIGH":
        return "TRIGGERED", ["mechanical channel is high"]
    if flow == "DECELERATING":
        return "FLOW_DECELERATING", ["redemption rate is decelerating"]
    if (stock == "NORMALIZED" and flow in {"CESSATION", "INFLOW_RETURNED"}
            and mechanical in {"FALLING", "NORMALIZED"}):
        return "NORMALIZED", ["leverage stock normalized", "flow pressure faded",
                              "mechanical channel is not high"]
    if stock in {"NORMALIZING", "NORMALIZED"} and flow in {"CESSATION", "INFLOW_RETURNED"}:
        return "NORMALIZING", ["leverage stock is normalizing", "capital-flow pressure is fading"]
    if stock == "ELEVATED" and capital_direction == "RISING":
        return "LEVERAGE_BUILDING", ["leverage stock is elevated and rising"]
    if stock == "ELEVATED":
        return "CROWDED", ["leverage stock remains elevated"]
    if stock == flow == mechanical == "UNAVAILABLE":
        return "UNAVAILABLE", ["required leverage, flow and mechanical evidence are unavailable"]
    if flow_regime in {"BEARISH_ROTATION", "BULLISH_ROTATION", "MIXED"}:
        return "MIXED", [f"capital flow regime is {flow_regime}"]
    return "NORMAL", ["no deterministic stress transition is active"]


def determine_normalization_state(matrix: dict, *, capital_direction: str,
                                  flow_regime: str) -> tuple[str, list[str], list[str]]:
    stock, flow, mechanical, market = (matrix[dimension]["state"] for dimension in (
        "leverage_stock", "capital_flow", "mechanical_channel", "market_outcome"))
    state, drivers = _transition(stock, flow, mechanical, market,
                                 capital_direction=capital_direction, flow_regime=flow_regime)
    contrary = []
    if market == "UNAVAILABLE":
        contrary.append("cross-strategy confirmation unavailable")
    elif market not in {"CONTAGION", "MIXED"} and state == "MECHANICAL_DELEVERAGING":
        contrary.append(f"market outcome is {market}")
    if flow == "INFLOW_RETURNED" and state not in {"RELEVERAGING", "NORMALIZED", "NORMALIZING"}:
        contrary.append("net inflow has returned")
    return state, drivers, contrary


def build_agent_event(*, underlying: str, previous_state: str | None, current_state: str,
                      evidence: dict, drivers: list[str], contrary_evidence: list[str],
                      as_of: str, confidence: float, coverage: float,
                      previous_coverage: float | None = None,
                      previous_flow_state: str | None = None,
                      previous_evidence: dict | None = None) -> dict | None:
    """Return an event only when a state or an evidence threshold was crossed.

    A coverage change outranks every economic event of the same session.
    """
    crossed = None
    if previous_coverage is not None and coverage < previous_coverage and coverage < 1:
        crossed = "DATA_COVERAGE_DEGRADED"
    elif previous_coverage is not None and coverage > previous_coverage and coverage >= 1:
        crossed = "DATA_RECOVERED"
    elif evidence.get("flow_state") == "FLOW_CESSATION" and previous_flow_state != "FLOW_CESSATION":
        crossed = "FLOW_CESSATION_DETECTED"
    elif (evidence.get("progress_velocity_regime") == "ELEVATED"
          and (previous_evidence or {}).get("progress_velocity_regime") != "ELEVATED"):
        crossed = "DELEVERAGING_ACCELERATING"
    event = crossed or (EVENT_BY_STATE.get(current_state) if previous_state != current_state else None)
    if event is None:
        return None
    state_hash = payload_hash({
        "underlying": underlying, "previous_state": previous_state,
        "current_state": current_state, "as_of": as_of,
        "methodology_version": METHODOLOGY["methodology_version"], "evidence": evidence})
    return {"schema_version": "1.0", "event_id": f"{underlying}-{as_of}-{state_hash[:12]}",
            "event": event, "underlying": underlying,
            "severity": "HIGH" if event in HIGH_SEVERITY_EVENTS else "MEDIUM", "changed": True,
            "previous_state": previous_state, "current_state": current_state,
            "evidence": evidence, "drivers": drivers, "contrary_evidence": contrary_evidence,
            "data_as_of": as_of, "confidence": confidence, "coverage": coverage,
            "state_hash": state_hash}
