"""OI, activity and directionalized gamma positioning on one canonical chain."""

from __future__ import annotations

from datetime import datetime

from classify import classify_trades
from exposure import bs_gamma
from market_calendar import year_fraction_to_expiry


def gex_model_confidence(gamma_flips: dict[str, float | None], spot: float,
                         unstable_threshold_pct: float = 5.0) -> dict:
    valid = {name: float(value) for name, value in gamma_flips.items() if isinstance(value, (int, float))}
    if len(valid) < 2:
        return {"state": "INSUFFICIENT_MODELS", "confidence": "LOW", "dispersion_pct": None}
    dispersion = (max(valid.values()) - min(valid.values())) / spot * 100
    return {
        "state": "GAMMA_REGIME_UNSTABLE" if dispersion > unstable_threshold_pct else "MODEL_AGREEMENT",
        "confidence": "LOW" if dispersion > unstable_threshold_pct else "MEDIUM",
        "dispersion_pct": dispersion,
    }


def cluster_wall_zones(rows: list[dict], minimum_peak_share: float = .5) -> list[dict]:
    positive = sorted((float(row["strike"]), float(row.get("gex_usd_per_pct") or 0))
                      for row in rows if (row.get("gex_usd_per_pct") or 0) > 0)
    if len(positive) < 2:
        return []
    peak = max(value for _, value in positive)
    selected = [(strike, value) for strike, value in positive if value >= peak * minimum_peak_share]
    if len(selected) < 2:
        return []
    spacings = sorted(b - a for (a, _), (b, _) in zip(positive, positive[1:]) if b > a)
    adjacency = spacings[len(spacings) // 2] * 1.5 if spacings else 0
    clusters = []
    current: list = []
    for point in selected:
        if current and point[0] - current[-1][0] > adjacency:
            if len(current) >= 2:
                clusters.append(current)
            current = []
        current.append(point)
    if len(current) >= 2:
        clusters.append(current)
    return [{
        "low": cluster[0][0], "high": cluster[-1][0],
        "peak": max(cluster, key=lambda item: item[1])[0],
        "strike_count": len(cluster),
    } for cluster in clusters]


def _strike_rows(values: dict[float, float], *, descending: bool = False) -> list[dict]:
    return [{"strike": strike, "value": round(value, 2)}
            for strike, value in sorted(
                values.items(), key=(lambda item: abs(item[1])) if descending else (lambda item: item[0]),
                reverse=descending)]


def compute_options_positioning(snapshot: dict, exposure: dict, display_count: int = 15) -> dict:
    spot = float(snapshot["spot"])
    as_of = datetime.fromisoformat(snapshot["as_of"].replace("Z", "+00:00"))
    market = snapshot.get("market", "US_EQUITY")
    params = snapshot.get("market_params_used", {})
    r = params.get("risk_free_rate", .04)
    black76 = params.get("pricing_model") == "black_76"

    oi_call: dict[float, float] = {}
    oi_put: dict[float, float] = {}
    chain_volume_gex: dict[float, float] = {}
    for contract in snapshot.get("contracts", []):
        strike = float(contract["strike"])
        oi = float(contract.get("open_interest") or 0)
        volume = float(contract.get("volume") or 0)
        if oi > 0:
            target = oi_call if contract["type"] == "call" else oi_put
            target[strike] = target.get(strike, 0) + oi
        t = year_fraction_to_expiry(as_of, contract["expiration"], market)
        gamma = bs_gamma(spot, strike, t, float(contract.get("iv") or 0),
                         float(contract.get("risk_free_rate", r)),
                         float(contract.get("dividend_yield", 0)), black76)
        multiplier = contract.get("multiplier")
        if multiplier is None:
            continue
        magnitude = gamma * volume * float(multiplier) * spot * spot * .01
        chain_volume_gex[strike] = chain_volume_gex.get(strike, 0) + magnitude

    classified = classify_trades(snapshot.get("trades", [])) if snapshot.get("trades") else {"all_trades": []}
    taker_gamma_flow: dict[float, float] = {}
    tape_volume_gex: dict[float, float] = {}
    gamma_directional_eligible = 0
    gamma_directional_denominator = 0
    for trade in classified["all_trades"]:
        if trade.get("side") not in {"buy", "sell"}:
            continue
        gamma_directional_denominator += 1
        key = (str(trade["expiration"]), float(trade["strike"]), trade["type"])
        gamma = trade.get("gamma")
        if not isinstance(gamma, (int, float)):
            continue
        sign = 1 if trade["side"] == "buy" else -1
        multiplier = trade.get("multiplier")
        if multiplier is None:
            continue
        unsigned_value = abs(float(gamma)) * float(trade["amount"]) * float(multiplier) * spot * spot * .01
        tape_volume_gex[key[1]] = tape_volume_gex.get(key[1], 0) + unsigned_value
        gamma_directional_eligible += 1
        value = sign * gamma * float(trade["amount"]) * float(multiplier) * spot * spot * .01
        taker_gamma_flow[key[1]] = taker_gamma_flow.get(key[1], 0) + value
    dealer_directionalized = {strike: -value for strike, value in taker_gamma_flow.items()}
    gamma_flow_coverage = (gamma_directional_eligible / gamma_directional_denominator
                           if gamma_directional_denominator else None)
    gamma_flow_status = ("AVAILABLE" if gamma_flow_coverage == 1 else
                         "PARTIAL" if isinstance(gamma_flow_coverage, (int, float))
                         and gamma_flow_coverage > 0 else "UNAVAILABLE")
    volume_gex = tape_volume_gex if snapshot.get("trades") else chain_volume_gex
    volume_coverage = (len(tape_volume_gex) / len(classified["all_trades"])
                       if classified["all_trades"] else None)

    formal_gex = exposure.get("gex_by_strike", [])
    all_strikes = sorted({*oi_call, *oi_put, *(row["strike"] for row in formal_gex)})
    positive_above = [row for row in formal_gex
                      if row["strike"] > spot and (row.get("gex_usd_per_pct") or 0) > 0]
    positive_below = [row for row in formal_gex
                      if row["strike"] < spot and (row.get("gex_usd_per_pct") or 0) > 0]
    call_wall = max(positive_above, key=lambda row: row["gex_usd_per_pct"])["strike"] if positive_above else None
    put_wall = max(positive_below, key=lambda row: row["gex_usd_per_pct"])["strike"] if positive_below else None
    magnet = max(formal_gex, key=lambda row: abs(row.get("gex_usd_per_pct") or 0))["strike"] if formal_gex else None
    zones = []
    for strike in all_strikes:
        labels = []
        if strike == call_wall:
            labels.append("CALL_GEX_WALL")
        if strike == put_wall:
            labels.append("PUT_GEX_WALL")
        if strike == magnet:
            labels.append("GAMMA_MAGNET")
        if labels:
            zones.append({"strike": strike, "distance_pct": (strike / spot - 1) * 100, "labels": labels})

    activity_sorted = sorted(volume_gex.items(), key=lambda item: abs(item[1]), reverse=True)
    taker_sorted = sorted(taker_gamma_flow.items(), key=lambda item: abs(item[1]), reverse=True)
    dealer_sorted = sorted(dealer_directionalized.items(), key=lambda item: abs(item[1]), reverse=True)
    return {
        "oi_gex": {
            "total_usd_per_pct": exposure.get("total_gex_usd_per_pct"),
            "by_strike": formal_gex,
            "dealer_position_model": exposure.get("dealer_position_model"),
            "dealer_gamma_regime": exposure.get("dealer_gamma_regime"),
        },
        "volume_gex": {
            "status": ("AVAILABLE" if tape_volume_gex and volume_coverage == 1 else
                       "PARTIAL" if tape_volume_gex else
                       "PROVIDER_REQUIRED" if not snapshot.get("trades") else "UNAVAILABLE"),
            "coverage": volume_coverage,
            "definition": "unsigned traded-contract gamma activity; not dealer inventory",
            "by_strike": _strike_rows(volume_gex),
            "top_display": [{"strike": k, "value": round(v, 2)} for k, v in activity_sorted[:display_count]],
            "source": "TRADE_TAPE" if snapshot.get("trades") else
                      "CHAIN_VOLUME_COMPATIBILITY_DIAGNOSTIC",
        },
        "taker_gamma_flow": {
            "status": gamma_flow_status,
            "coverage": gamma_flow_coverage,
            "definition": "classified taker buy positive / sell negative gamma flow; not open interest",
            "by_strike": _strike_rows(taker_gamma_flow),
            "top_display": [{"strike": k, "value": round(v, 2)} for k, v in taker_sorted[:display_count]],
        },
        "dealer_directionalized_gex": {
            "status": gamma_flow_status,
            "coverage": gamma_flow_coverage,
            "eligible_trade_count": gamma_directional_eligible,
            "classified_directional_trade_count": gamma_directional_denominator,
            "definition": "inferred dealer-side gamma flow; opposite the classified taker sign and not observed inventory",
            "by_strike": _strike_rows(dealer_directionalized),
            "top_display": [{"strike": k, "value": round(v, 2)} for k, v in dealer_sorted[:display_count]],
            "perspective": "DEALER",
            "confidence_type": "MODEL_INFERENCE",
        },
        "directionalized_volume_gex": {
            "definition": "DEPRECATED alias of dealer_directionalized_gex",
            "by_strike": _strike_rows(dealer_directionalized),
            "top_display": [{"strike": k, "value": round(v, 2)} for k, v in dealer_sorted[:display_count]],
        },
        "walls_and_magnets": {
            "call_wall": call_wall,
            "put_wall": put_wall,
            "call_wall_method": "NET_GEX_BY_STRIKE",
            "put_wall_method": "NET_GEX_BY_STRIKE",
            "legacy_oi_wall_labels": {"status": "DEPRECATED", "semantics": "GEX_NOT_RAW_OI"},
            "gamma_magnet": magnet,
            "zones": zones,
            "clustered_zones": cluster_wall_zones(formal_gex),
            "oi_concentration_call": max(oi_call, key=oi_call.__getitem__) if oi_call else None,
            "oi_concentration_put": max(oi_put, key=oi_put.__getitem__) if oi_put else None,
            "formal_calculation_strike_count": len(all_strikes),
            "display_count": display_count,
            "display_count_affects_formal_calculation": False,
        },
        "sensitivity": {
            "gamma_flip_level": exposure.get("gamma_flip_level"),
            "spot_scenario_curve": exposure.get("gex_scenario_curve", []),
            "opex_rolloff": exposure.get("opex_rolloff"),
            "models": {exposure.get("dealer_position_model", "configured"): exposure.get("gamma_flip_level")},
            "model_confidence": gex_model_confidence(
                {exposure.get("dealer_position_model", "configured"): exposure.get("gamma_flip_level")}, spot),
        },
        "interpretation_limit": "Walls, magnets and signed GEX are model outputs, not observed support/resistance or dealer inventory.",
    }
