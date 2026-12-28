"""Build the self-contained demo from deterministic synthetic inputs, with no provider access."""

from __future__ import annotations

import json
import math
import random
import sys
from inspect import signature
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mechanical_flow_monitor import build_current_mechanical_state, build_scenarios, calculate_cta

PARAMS = json.loads((ROOT / "config/mechanical_flow_params.json").read_text())["cta"]
WEIGHTS = {
    "cta": 25,
    "leveraged_etf_current_day": 20,
    "liquidity": 20,
    "momentum_unwind": 10,
    "leadership_rotation": 5,
    "leverage_stock": 10,
    "forced_flow_confirmation": 10,
}


def bounded(value: float) -> float:
    return round(max(0, min(100, value)), 2)


def score_value(value: float | None) -> float:
    if value is None or not math.isfinite(value):
        raise ValueError("Missing or invalid demo score")
    return round(value, 2)


def simulate(regime: int) -> dict:
    rng = random.Random(1024)
    prices = [6100.0]
    history = []
    macro = []
    pressure = 0.0
    for i in range(378):
        shift = regime * min(1, max(0, (i - 328) / 46))
        pressure = 0.87 * pressure + rng.gauss(0, 4)
        cycle = 12 * math.sin((i - 2) / 10) + 6 * math.cos(i / 4) + pressure + 29 * shift
        change = 0.0005 - cycle * 0.00013 + rng.gauss(0, 0.006)
        prices.append(round(prices[-1] * math.exp(change), 2))
        if i < 252:
            continue
        inputs = [
            bounded(center + cycle + 5 * math.sin(i / 6 + k) + rng.gauss(0, 2))
            for k, center in enumerate([52, 45, 59, 42, 48, 33])
        ]
        rebalance, liquidity, unwind, rotation, stock, forced = inputs
        cta = calculate_cta(prices, PARAMS)
        etf: dict = {
            "status": "AVAILABLE",
            "current_day_estimated_rebalance": {
                "status": "AVAILABLE",
                "sell_pressure_percentile": rebalance,
                "historical_percentile": rebalance,
            },
        }
        layers = {"leverage_stock": {"score": stock}, "forced_flow": {"score": forced}}
        cash, momentum = {"score": liquidity}, {"score": unwind}
        state = build_current_mechanical_state(
            cta, etf, cash, momentum, layers, {"rotation_summary": {"risk_score": rotation}}
        )
        if state["missing_components"]:
            raise ValueError("Incomplete demo factors")
        components = [score_value(state["components"][k]) for k in WEIGHTS]
        score = score_value(state["score"])
        if abs(sum(a * b for a, b in zip(components, WEIGHTS.values())) / 100 - score) > 0.011:
            raise ValueError("Update the demo weight labels to match the model")
        history.append([prices[-1], score, *components])
        assets = round(6840 + 32 * math.sin(i / 18) - 1.1 * (i - 252) - 80 * shift)
        treasury = round(742 + 2.4 * cycle + 28 * math.sin(i / 7) + 44 * shift)
        reverse_repo = round(105 + 1.25 * cycle + 12 * math.sin(i / 5))
        macro.append([assets - treasury - reverse_repo, assets, treasury, reverse_repo])
    etf["scenarios"] = [
        {"scenario_pct": i, "historical_percentile": bounded(rebalance - 16 * i)} for i in range(-3, 4)
    ]
    # Support the original standalone release as well as the split scoring module.
    context: dict = {"leverage_layers": layers}
    if "current_state" in signature(build_scenarios).parameters:
        context["current_state"] = state
    else:
        context.update(liquidity=cash, momentum=momentum)
    rows = build_scenarios(prices, PARAMS, etf, **context)
    shocks = []
    for row in rows:
        pct = row["scenario_pct"]
        shocks.append(
            [
                int(pct),
                round(row["spot"], 2),
                round(row["cta"]["sell_pressure_score"], 2),
                row["liquidity_pressure"],
                score_value(row["conditional_pre_dealer_risk"]) if pct else score,
            ]
        )
    return {"history": history, "macro": macro, "shocks": shocks, "oi": oi_samples(prices[-1], regime)}


def oi_samples(spot: float, regime: int) -> list:
    rng = random.Random(52)
    center = round(spot / 50) * 50
    rows = []
    for i in range(-12, 13):
        row = [center + i * 50]
        for j in range(3):
            for side in (1, -1):
                peak = side * (2 + j)
                size = math.exp(-(((i - peak) / (4 + j)) ** 2)) * rng.uniform(0.55, 1.35)
                row.append(round(1000 * (size + 0.06) * (32 + 7 * j) * (1 - 0.24 * side * regime)))
        rows.append(row)
    return rows


if __name__ == "__main__":
    payload = {
        "synthetic": True,
        "weights": list(WEIGHTS.values()),
        "cases": [simulate(n) for n in (0, -1, 1)],
    }
    body = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    (ROOT / "docs/samples.js").write_text("const samples = " + body + ";\n", encoding="utf-8")
