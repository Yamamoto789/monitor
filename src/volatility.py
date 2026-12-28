"""Auditable volatility inputs for the intraday model.

The functions in this module are deliberately provider-agnostic.  Optional
VIX/VIX1D and realised-price history arrive through the normalized snapshot;
missing inputs remain missing rather than being fabricated.
"""

from __future__ import annotations

from typing import Any
import math


def _decimal_vol(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    value = float(value)
    # Values above 300% are treated as percentage points (for example VIX=18).
    # Keeping 1.20 as 120% matters for high-volatility crypto markets.
    return value / 100.0 if value > 3.0 else value


def interpolated_atm_iv(
    options: list[dict], spot: float, expiration: str, *, nearest_contracts: int = 6
) -> float | None:
    """Inverse-distance interpolation across the nearest valid IV contracts."""
    candidates = [
        option for option in options
        if option.get("expiration") == expiration
        and isinstance(option.get("strike"), (int, float))
        and isinstance(option.get("iv"), (int, float))
        and option["strike"] > 0 and option["iv"] > 0
    ]
    if not candidates or spot <= 0:
        return None
    candidates.sort(key=lambda option: abs(option["strike"] - spot))
    selected = candidates[:max(1, nearest_contracts)]
    exact = [option["iv"] for option in selected if abs(option["strike"] - spot) < 1e-12]
    if exact:
        return sum(exact) / len(exact)
    weighted = [
        (1.0 / abs(option["strike"] - spot), option["iv"])
        for option in selected
    ]
    denominator = sum(weight for weight, _value in weighted)
    return sum(weight * value for weight, value in weighted) / denominator if denominator else None


def realized_volatility(closes: list | tuple | None, periods_per_year: int = 252) -> float | None:
    """Annualized sample volatility of consecutive log returns."""
    if not closes or periods_per_year <= 0:
        return None
    clean = [float(value) for value in closes if isinstance(value, (int, float)) and value > 0]
    if len(clean) < 3:
        return None
    returns = [math.log(current / previous) for previous, current in zip(clean, clean[1:])]
    if len(returns) < 2:
        return None
    average = sum(returns) / len(returns)
    variance = sum((value - average) ** 2 for value in returns) / (len(returns) - 1)
    return math.sqrt(max(0.0, variance) * periods_per_year)


def volatility_risk_premium(implied_vol: float | None, realized_vol: float | None) -> dict:
    if implied_vol is None or realized_vol is None:
        return {"iv_minus_rv": None, "variance_spread": None}
    return {
        "iv_minus_rv": implied_vol - realized_vol,
        "variance_spread": implied_vol * implied_vol - realized_vol * realized_vol,
    }


def select_annual_volatility(normalized: dict, expiration: str) -> dict:
    """Named hierarchy: interpolated chain IV, VIX1D, then VIX."""
    context = normalized.get("context", {})
    chain_iv = interpolated_atm_iv(
        normalized.get("options", []), normalized["underlying_price"], expiration
    )
    if chain_iv is not None:
        return {
            "annualized_iv": chain_iv,
            "source": "nearest-expiry inverse-distance ATM IV",
            "fallback": False,
        }
    vix1d = _decimal_vol(context.get("vix1d"))
    if vix1d is not None:
        return {"annualized_iv": vix1d, "source": "VIX1D fallback", "fallback": True}
    vix = _decimal_vol(context.get("vix"))
    if vix is not None:
        return {"annualized_iv": vix, "source": "VIX fallback", "fallback": True}
    return {"annualized_iv": None, "source": "unavailable", "fallback": True}


def realized_volatility_from_context(normalized: dict) -> tuple[float | None, str]:
    context = normalized.get("context", {})
    supplied = _decimal_vol(context.get("realized_volatility"))
    if supplied is not None:
        return supplied, "provided annualized realized volatility"
    periods = 365 if normalized.get("market") == "CRYPTO" else 252
    calculated = realized_volatility(context.get("realized_closes"), periods)
    if calculated is None:
        return None, "unavailable"
    history = (context.get("source_metadata") or {}).get("realized_close_history") or {}
    label = history.get("source_label") or history.get("source") or "realized_closes"
    returns = history.get("return_count")
    source = (
        f"{label} · {returns} 期完整日線對數報酬"
        if isinstance(returns, int) else "log returns from realized_closes"
    )
    return calculated, source
