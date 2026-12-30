"""Separate, partial SPX gamma scenario. Never construct a pseudo quote chain."""

import math
from datetime import datetime
from functools import lru_cache

from data_sources.spx_surface import Surface
from exposure import bs_gamma, load_exposure_params
from market_calendar import last_completed_us_session, year_fraction_to_expiry
from normalize import load_market_params


def estimate(surface: Surface | None, oi: dict, now: datetime) -> dict:
    day = last_completed_us_session(now).isoformat()
    if (
        oi.get("symbol") != "SPX"
        or oi.get("source") != "OCC Series Search"
        or oi.get("excluded_expirations_through") != day
    ):
        raise ValueError("OCC report does not match the latest completed session")
    spot = surface.spot if surface else None
    rate = load_market_params()["US_EQUITY"]["risk_free_rate"]
    multiplier = load_exposure_params()["contract_multiplier"]["US_EQUITY"]

    @lru_cache(maxsize=512)
    def tenor(root: str, expiry: str) -> float:
        assert surface is not None
        return year_fraction_to_expiry(surface.as_of, expiry, "US_EQUITY", root=root)

    total_oi = used_oi = used_rows = 0
    call_gex = put_gex = 0.0
    nearest = None
    by_expiry: dict[str, list[dict]] = {}
    for row in oi["series"]:
        root, strike, expiry = row["root"], row["strike"], row["expiration"]
        calls, puts = row["call_oi"], row["put_oi"]
        if (
            root not in {"SPX", "SPXW"}
            or expiry <= day
            or not math.isfinite(strike)
            or strike <= 0
            or any(type(value) is not int or value < 0 for value in (calls, puts))
        ):
            raise ValueError("Invalid OCC contract series")
        total_oi += calls + puts
        iv = gamma = unit = None
        if surface is not None and spot is not None:
            t = tenor(root, expiry)
            iv = surface.interpolate(t, math.log(strike / spot))
            if iv is not None:
                gamma = bs_gamma(spot, strike, t, iv, rate)
                unit = gamma * multiplier * spot**2 * 0.01
        by_expiry.setdefault(expiry, []).append(
            {
                "root": root,
                "strike": strike,
                "call_oi": calls,
                "put_oi": puts,
                "estimated_iv": iv,
                "estimated_gamma": gamma,
                "estimated_gex_usd_per_pct": None if unit is None else round(unit * (calls - puts)),
            }
        )
        if unit is None or calls + puts == 0:
            continue
        call_gex += unit * calls
        put_gex += unit * puts
        used_rows += 1
        used_oi += calls + puts
        nearest = min(nearest or expiry, expiry)
    if not total_oi or (surface is not None and not (call_gex > 0 and put_gex > 0)):
        raise ValueError("No two-sided GEX coverage inside the SPX surface")
    return {
        "symbol": "SPX",
        "status": "PARTIAL",
        "kind": "MODEL_ESTIMATE" if surface else "OI_ONLY",
        "quote_chain": False,
        "model": "heuristic_dealer_long_call_short_put",
        "rate": rate,
        "dividend_yield": 0.0,
        "spot": spot,
        "surface_source": "FlashAlpha",
        "surface_as_of": surface.as_of.isoformat() if surface else None,
        "grid_size": len(surface.years) if surface else None,
        "oi_source": oi["source"],
        "oi_settlement_date": oi.get("settlement_date"),
        "excluded_expirations_through": day,
        "nearest_included_expiry": nearest,
        "by_expiry": by_expiry,
        "series_used": used_rows,
        "series_total": len(oi["series"]),
        "oi_used": used_oi,
        "oi_total": total_oi,
        "oi_coverage": used_oi / total_oi,
        "estimated_gex_usd_per_pct": round(call_gex - put_gex) if surface else None,
    }
