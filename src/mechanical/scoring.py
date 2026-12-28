"""Current mechanical state and separate conditional scenarios."""

import math
from typing import Literal, TypedDict

from mechanical import load_parameters
from mechanical.leverage import current_rebalance, eligible_etf
from mechanical.metrics import risk_state, weighted
from mechanical.price import cta_scenarios


class CurrentState(TypedDict):
    label: str
    score: float | None
    state: str
    components: dict[str, float | None]
    missing_components: list[str]
    uses_conditional_scenario: Literal[False]
    leveraged_etf_rebalance: dict


class Scenario(TypedDict):
    scenario_pct: float
    spot: float
    cta: dict
    leveraged_etf: dict | None
    liquidity_pressure: float | None
    conditional_pre_dealer_risk: float | None
    missing_components: list[str]
    state_kind: Literal["CURRENT", "CONDITIONAL"]
    held_constant: list[str]
    dealer_gamma: dict[str, str]


def build_scenarios(
    prices: list[float], params: dict, etf: dict, leverage_layers: dict, current_state: CurrentState
) -> list[Scenario]:
    """Keep the observed row identical to the current state. Only shocks use conditional weights."""
    eligible = eligible_etf(etf, (leverage_layers.get("leverage_stock") or {}).get("freshness", {}))
    etf_rows = {row["scenario_pct"]: row for row in eligible.get("scenarios", [])}
    components = current_state["components"]
    output: list[Scenario] = []
    for cta in cta_scenarios(prices, params):
        shock = cta["scenario_pct"]
        if shock == 0:
            letf = current_state["leveraged_etf_rebalance"] or None
            letf_pressure = components["leveraged_etf_current_day"]
            score, missing = current_state["score"], current_state["missing_components"]
        else:
            letf = etf_rows.get(shock)
            letf_pressure = (letf or {}).get("historical_percentile")
            known = {
                "cta": cta["sell_pressure_score"],
                "letf": letf_pressure,
                "liquidity": components["liquidity"],
                "momentum": components["momentum_unwind"],
                "leverage_stock": components["leverage_stock"],
            }
            score, missing = weighted(
                known,
                {"cta": 0.30, "letf": 0.25, "liquidity": 0.20, "momentum": 0.15, "leverage_stock": 0.10},
            )
            if current_state["score"] is None:
                score = None
        output.append(
            {
                "scenario_pct": shock,
                "spot": cta["spot"],
                "cta": cta,
                "leveraged_etf": letf,
                "liquidity_pressure": letf_pressure,
                "conditional_pre_dealer_risk": score,
                "missing_components": missing,
                "state_kind": "CURRENT" if shock == 0 else "CONDITIONAL",
                "held_constant": [
                    "momentum",
                    "FINRA retail leverage",
                    "CFTC positioning",
                    "Macro Liquidity & Funding Stress",
                ],
                "dealer_gamma": {"status": "REQUIRES_CURRENT_OPTION_CHAIN_REPRICING"},
            }
        )
    return output


def build_current_mechanical_state(
    cta: dict,
    etf: dict,
    liquidity: dict,
    momentum: dict | None,
    leverage_layers: dict,
    rotation: dict | None = None,
    *,
    weights: dict | None = None,
) -> CurrentState:
    current_letf = current_rebalance(etf, (leverage_layers.get("leverage_stock") or {}).get("freshness", {}))
    if weights is None:
        weights = load_parameters()["composite_weights"]
    values = {
        "cta": cta.get("sell_pressure_score"),
        "leveraged_etf_current_day": current_letf.get("sell_pressure_percentile"),
        "liquidity": liquidity.get("score"),
        "momentum_unwind": momentum.get("score") if momentum else None,
        "leadership_rotation": ((rotation or {}).get("rotation_summary") or {}).get("risk_score"),
        "leverage_stock": (leverage_layers.get("leverage_stock") or {}).get("score"),
        "forced_flow_confirmation": (leverage_layers.get("forced_flow") or {}).get("score"),
    }
    score, missing = weighted(values, weights)
    return {
        "label": "Current Mechanical State",
        "score": score,
        "state": risk_state(score),
        "components": values,
        "missing_components": missing,
        "uses_conditional_scenario": False,
        "leveraged_etf_rebalance": current_letf,
    }


def quote_baseline(snapshot: dict | None) -> dict | None:
    """Preserve the saved score’s available-factor weighting. Never impute a missing factor."""
    if not snapshot or snapshot.get("stale_fallback"):
        return None
    state = snapshot.get("current_mechanical_state")
    if not isinstance(state, dict) or state.get("score") is None:
        return None
    components = state.get("components")
    weights = load_parameters()["composite_weights"]
    if not isinstance(components, dict) or snapshot.get("weights", {}).get("composite") != weights:
        return None
    key = "forced_flow_confirmation"
    values = {k: components.get(k) for k in weights}
    if values[key] is None or any(
        v is not None and (type(v) not in (float, int) or not 0 <= v <= 100) for v in values.values()
    ):
        return None
    score, missing = weighted(values, weights)
    if (
        score is None
        or set(missing) != set(state.get("missing_components", []))
        or not math.isclose(score, state["score"], abs_tol=0.01)
    ):
        return None
    total = sum(w for k, w in weights.items() if k not in missing)
    return {
        "date": snapshot.get("as_of"),
        "score": score,
        "forced": values[key],
        "weight": weights[key] / total,
        "missing": missing,
    }
