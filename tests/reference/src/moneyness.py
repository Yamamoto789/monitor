"""Shared option moneyness classification.

Moneyness is directional: a low-strike call is ITM while a low-strike put is
OTM.  Keeping this rule in one place prevents tail-flow and snapshot analytics
from drifting away from chain normalization.
"""

from __future__ import annotations


def classify_moneyness_zone(
    option_type: str,
    strike: float,
    underlying_price: float,
    *,
    delta: float | None = None,
    deep_otm_threshold: float = 0.20,
    atm_lower: float = 0.98,
    atm_upper: float = 1.02,
) -> str:
    if option_type not in {"call", "put"}:
        raise ValueError(f"unknown option type: {option_type}")
    if underlying_price <= 0:
        return "UNKNOWN"

    moneyness = strike / underlying_price
    if atm_lower <= moneyness <= atm_upper:
        return "ATM"

    is_otm = (
        (option_type == "call" and moneyness > atm_upper)
        or (option_type == "put" and moneyness < atm_lower)
    )
    if not is_otm:
        return "ITM"

    directional_distance = (
        moneyness - 1.0 if option_type == "call" else 1.0 - moneyness
    )
    if directional_distance >= deep_otm_threshold or (
        delta is not None and abs(delta) < 0.10
    ):
        return "DEEP_OTM"
    return "OTM"
