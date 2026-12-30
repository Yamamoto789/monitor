"""Replay the sessions of one underlying, each judged only with its own past.

Every helper receives ``seen``: the sessions known so far, ending with the one
being judged.  Results are written back to that session, so later sessions read
them instead of recomputing the history.
"""

from __future__ import annotations

from itertools import islice

from letf.episode import detect_episode, peak_reduction, progress_velocity
from letf.flows import (classify_flow_regime, classify_flow_state, flow_acceleration,
                        redemption_intensity)
from letf.methodology import METHODOLOGY, episode_parameters
from letf.normalization import (build_agent_event, build_normalization,
                                determine_normalization_state)
from letf.rebalance import mechanical_stress_distance
from letf.records import payload_hash
from letf.windows import direction, field_percentile, percent_change, percentile, rolling_sum


FLOW_SESSIONS = (1, 5, 20)
HORIZON_SESSIONS = {"1m": 21, "3m": 63, "6m": 126, "all": None}
PRIOR_REDEMPTION_SESSIONS = 20


def _capital_flows(seen: list[dict]) -> dict:
    output = {}
    for sessions in FLOW_SESSIONS:
        net, long, inverse = (rolling_sum(seen, field, sessions) for field in (
            "capital_flow_usd", "long_capital_flow_usd", "inverse_capital_flow_usd"))
        gross = directional = None
        if long is not None and inverse is not None:
            gross = abs(long) + abs(inverse)
            directional = long - inverse
        output.update({
            f"capital_flow_{sessions}d_usd": net,
            f"long_flow_{sessions}d_usd": long,
            f"inverse_flow_{sessions}d_usd": inverse,
            f"gross_capital_flow_{sessions}d_usd": gross,
            f"net_directional_capital_flow_{sessions}d_usd": directional,
        })
    return output


def _redemptions(seen: list[dict], params: dict) -> dict:
    """Rank the redemption rate and classify the flow state behind it."""
    current, past = seen[-1], seen[:-1]
    minimum_history = int(params["percentile_minimum_history"])
    persistence = int(params["flow_cessation_persistence_sessions"])
    intensities = {
        f"{sessions}d": redemption_intensity(
            current[f"capital_flow_{sessions}d_usd"],
            seen[-sessions - 1]["capital_stock_usd"] if len(seen) > sessions else None)
        for sessions in FLOW_SESSIONS}
    history = [row["redemption_intensity"]["5d"] for row in past] + [intensities["5d"]]
    rank = percentile(intensities["5d"], history, minimum_history)
    prior_ranks = islice((row["redemption_intensity_5d_percentile"] for row in reversed(past)
                          if row["redemption_intensity"]["5d"] is not None), PRIOR_REDEMPTION_SESSIONS)
    recent_ranks = [percentile(value, history, minimum_history) for value in history[-persistence:]]
    acceleration = flow_acceleration(current["capital_flow_5d_usd"], current["capital_flow_20d_usd"])
    return {
        "redemption_intensity": intensities,
        "redemption_intensity_5d_percentile": rank,
        "redemption_intensity_reference": "BEGINNING_OF_WINDOW_CAPITAL_STOCK",
        "flow_acceleration_usd_per_session": acceleration,
        "flow_state": classify_flow_state(
            flow_5d_usd=current["capital_flow_5d_usd"], acceleration_usd_per_session=acceleration,
            redemption_percentile=rank,
            prior_elevated=any(value is not None and value >= float(params["flow_heavy_percentile"])
                               for value in prior_ranks),
            cessation_persistent=len(recent_ranks) == persistence and all(
                value is not None and value <= float(params["flow_normal_percentile"])
                for value in recent_ranks),
            config=params),
        "flow_regime": classify_flow_regime(current["long_flow_5d_usd"], current["inverse_flow_5d_usd"]),
    }


def _mechanical_channel(seen: list[dict]) -> dict:
    current = seen[-1]
    beta, sigma = current["mechanical_beta_usd"], current["sigma_daily"]
    capacity = current["liquidity_capacity_usd"]
    known = beta is not None and sigma not in (None, 0) and capacity not in (None, 0)
    pressure = abs(beta * sigma) / capacity if known else None
    return {
        "mechanical_beta_change_20d_pct": percent_change(seen, "mechanical_beta_usd", 20),
        "pressure_1sigma_ratio": pressure,
        "pressure_2sigma_ratio": pressure * 2 if pressure is not None else None,
        "stress_distance_50pct_sigma": mechanical_stress_distance(
            beta, capacity, .5, sigma)["stress_distance_sigma"],
    }


def _velocity_evidence(seen: list[dict], params: dict) -> dict:
    velocities = [row["progress_velocity"]["5d_pp"] for row in seen]
    rank = percentile(velocities[-1], velocities, int(params["velocity_minimum_history"]))
    return {
        "progress_velocity_5d_pp": velocities[-1],
        "progress_velocity_5d_percentile": rank,
        "progress_velocity_regime": (
            "INSUFFICIENT_HISTORY" if rank is None else
            "ELEVATED" if rank >= float(params["acceleration_percentile_threshold"]) else "NORMAL"),
    }


def _as_percent(ratio: float | None) -> float | None:
    return ratio * 100 if ratio is not None else None


def replay_sessions(series: list[dict], *, key: str, episode_config: dict | None,
                    cross_strategy: dict | None) -> None:
    """Add episode, flow, state and event fields to each session total in place."""
    params = episode_parameters(episode_config)
    version = METHODOLOGY["methodology_version"]
    episode_scan: dict = {}
    seen: list[dict] = []
    stock, progress, overhang = [], [], []
    previous: dict = {}
    previous_evidence: dict | None = None
    for current in series:
        seen.append(current)
        episode = detect_episode(seen, underlying_key=key, config=params, scan=episode_scan)
        current["episode"] = episode
        stock.append(current["capital_stock_usd"])
        progress.append(episode["deleveraging_progress_pct"])
        overhang.append(episode["remaining_overhang_usd"])
        current["peak_reduction"] = {name: peak_reduction(stock, sessions)
                                     for name, sessions in HORIZON_SESSIONS.items()}
        current["progress_velocity"] = {f"{sessions}d_pp": progress_velocity(progress, sessions)
                                        for sessions in FLOW_SESSIONS}
        current.update(_capital_flows(seen))
        current.update(_redemptions(seen, params))
        current.update(_mechanical_channel(seen))
        overhang_percentile = percentile(
            overhang[-1], overhang, int(params["percentile_minimum_history"]))
        footprint_percentile = field_percentile(
            seen, "exposure_footprint", int(params["footprint_minimum_history"]))
        matrix = build_normalization(
            episode=episode, exposure_footprint_percentile=footprint_percentile,
            remaining_overhang_percentile=overhang_percentile, flow_state=current["flow_state"],
            mechanical_beta_change_20d_pct=current["mechanical_beta_change_20d_pct"],
            pressure_1sigma=current["pressure_1sigma_ratio"],
            pressure_2sigma=current["pressure_2sigma_ratio"],
            stress_distance_50_sigma=current["stress_distance_50pct_sigma"],
            cross_strategy=cross_strategy, config=params)
        state, drivers, contrary = determine_normalization_state(
            matrix, capital_direction=direction(seen, "capital_stock_usd"),
            flow_regime=current["flow_regime"])
        evidence = {
            "structural_progress_pct": progress[-1],
            **_velocity_evidence(seen, params),
            "redemption_intensity_5d_pct": _as_percent(current["redemption_intensity"]["5d"]),
            "remaining_overhang_percentile": overhang_percentile,
            "exposure_footprint_percentile": footprint_percentile,
            "rebalance_pressure_1sigma_pct": _as_percent(current["pressure_1sigma_ratio"]),
            "stress_distance_50pct_sigma": current["stress_distance_50pct_sigma"],
            "momentum_unwind": (cross_strategy or {}).get("momentum_unwind", "UNAVAILABLE"),
            "flow_state": current["flow_state"],
        }
        previous_state = previous.get("normalization_state")
        coverage = current["product_coverage_ratio"]
        confidence = coverage * current["source_quality_score"]
        current.update({
            "normalization": matrix, "normalization_state": state,
            "normalization_transition": {
                "previous_state": previous_state, "current_state": state,
                "changed": previous_state != state,
                "drivers": drivers, "contrary_evidence": contrary, "confidence": confidence,
                "as_of": current["date"], "state_timestamp": current["date"],
                "methodology_version": version,
                "input_snapshot_hash": payload_hash({
                    "underlying": key, "as_of": current["date"], "state": state,
                    "evidence": evidence, "methodology_version": version})},
            "agent_event": build_agent_event(
                underlying=key, previous_state=previous_state, current_state=state,
                evidence=evidence, drivers=drivers, contrary_evidence=contrary,
                as_of=current["date"], confidence=confidence, coverage=coverage,
                previous_coverage=previous.get("product_coverage_ratio"),
                previous_flow_state=previous.get("flow_state"),
                previous_evidence=previous_evidence),
        })
        previous, previous_evidence = current, evidence
