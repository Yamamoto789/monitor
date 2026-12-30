"""Delta-based skew and constant-maturity term structure."""

from __future__ import annotations

from typing import Any
from datetime import date, datetime, timezone
import math
from zoneinfo import ZoneInfo

from market_sessions import session_cutoff
from market_calendar import listed_expiry_date, year_fraction_to_expiry, session_spec


TARGET_MATURITIES = (7, 30, 90)


def _as_datetime(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("skew timestamps must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def _iv_at_delta(options: list[dict], option_type: str, target_abs_delta: float,
                 *, allow_extrapolation: bool = False,
                 near_exact_tolerance: float = .01) -> dict:
    points = []
    for option in options:
        if option.get("type") != option_type:
            continue
        iv = option.get("iv")
        delta = (option.get("greeks") or {}).get("delta")
        if not isinstance(iv, (int, float)) or not isinstance(delta, (int, float)) or iv <= 0:
            continue
        points.append((abs(float(delta)), float(iv)))
    if not points:
        return {"value": None, "status": "UNAVAILABLE", "bracket": None, "confidence": "NONE"}
    points.sort()
    nearest = min(points, key=lambda point: abs(point[0] - target_abs_delta))
    distance = abs(nearest[0] - target_abs_delta)
    if distance <= 1e-12:
        return {"value": nearest[1], "status": "EXACT", "bracket": [nearest[0], nearest[0]], "confidence": "HIGH"}
    if distance <= near_exact_tolerance:
        return {"value": nearest[1], "status": "NEAR_EXACT", "bracket": [nearest[0], nearest[0]], "confidence": "MEDIUM"}
    if target_abs_delta < points[0][0] or target_abs_delta > points[-1][0]:
        return {"value": nearest[1] if allow_extrapolation else None,
                "status": "EXTRAPOLATED" if allow_extrapolation else "UNAVAILABLE",
                "bracket": None, "confidence": "LOW" if allow_extrapolation else "NONE"}
    for left, right in zip(points, points[1:]):
        if left[0] <= target_abs_delta <= right[0]:
            width = right[0] - left[0]
            if width == 0:
                return {"value": (left[1] + right[1]) / 2, "status": "NEAR_EXACT",
                        "bracket": [left[0], right[0]], "confidence": "MEDIUM"}
            weight = (target_abs_delta - left[0]) / width
            return {"value": left[1] + weight * (right[1] - left[1]),
                    "status": "INTERPOLATED", "bracket": [left[0], right[0]], "confidence": "MEDIUM"}
    return {"value": None, "status": "UNAVAILABLE", "bracket": None, "confidence": "NONE"}


def _expiry_node(expiration: str, options: list[dict], as_of: datetime,
                 allow_delta_extrapolation: bool = False,
                 delta_target_tolerance: float = .01,
                 market: str = "US_EQUITY") -> dict | None:
    remaining_dte = year_fraction_to_expiry(as_of, expiration, market) * 365.0
    if remaining_dte <= 0:
        return None
    expiry_date = (options[0].get("listed_expiry_date") if options else None) or listed_expiry_date(expiration, market).isoformat()
    local_as_of_date = as_of.astimezone(ZoneInfo(session_spec(market)["timezone"])).date()
    calendar_dte = ((date.fromisoformat(str(expiry_date)) - local_as_of_date).days
                    if expiry_date else 0)
    # Constant-maturity interpolation historically uses listed calendar DTE.
    # Retain that stable integer tenor for future expiries, while preserving a
    # positive fractional life for an active same-day (0DTE) node.
    dte = remaining_dte if calendar_dte == 0 else calendar_dte
    samples = {
        name: _iv_at_delta(options, option_type, target, allow_extrapolation=allow_delta_extrapolation,
                           near_exact_tolerance=delta_target_tolerance)
        for name, option_type, target in (("call_10d", "call", .10), ("put_10d", "put", .10),
                                          ("call_25d", "call", .25), ("put_25d", "put", .25),
                                          ("call_atm", "call", .50), ("put_atm", "put", .50))
    }
    c10, p10 = samples["call_10d"]["value"], samples["put_10d"]["value"]
    c25, p25 = samples["call_25d"]["value"], samples["put_25d"]["value"]
    catm, patm = samples["call_atm"]["value"], samples["put_atm"]["value"]
    atm_values = [value for value in (catm, patm) if value is not None]
    atm = sum(atm_values) / len(atm_values) if atm_values else None
    return {
        "expiration": expiration,
        "dte": dte,
        "calendar_dte": calendar_dte,
        "call_10d_iv": c10,
        "put_10d_iv": p10,
        "call_25d_iv": c25,
        "put_25d_iv": p25,
        "atm_iv": atm,
        "rr10": c10 - p10 if c10 is not None and p10 is not None else None,
        "rr25": c25 - p25 if c25 is not None and p25 is not None else None,
        "bf25": (c25 + p25) / 2 - atm
        if c25 is not None and p25 is not None and atm is not None else None,
        "delta_interpolation": samples,
        "rr25_interpolation_status": (
            "UNAVAILABLE" if c25 is None or p25 is None else
            "+".join(sorted({samples["call_25d"]["status"], samples["put_25d"]["status"]}))
        ),
    }


def _constant_iv(nodes: list[dict], field: str, target_dte: int) -> tuple[float | None, str]:
    valid = sorted((node for node in nodes if node.get(field) is not None), key=lambda node: node["dte"])
    if not valid:
        return None, "UNAVAILABLE"
    before = [node for node in valid if node["dte"] <= target_dte]
    after = [node for node in valid if node["dte"] >= target_dte]
    if not before or not after:
        return None, "UNAVAILABLE_NOT_BRACKETED"
    left, right = before[-1], after[0]
    if left["dte"] == right["dte"]:
        return left[field], "EXACT_TENOR"
    # Interpolate total variance, then return the constant-maturity IV.
    t0, t1, target = left["dte"] / 365, right["dte"] / 365, target_dte / 365
    w0, w1 = left[field] ** 2 * t0, right[field] ** 2 * t1
    weight = (target - t0) / (t1 - t0)
    variance = (w0 + weight * (w1 - w0)) / target
    return math.sqrt(max(variance, 0)), "TOTAL_VARIANCE_INTERPOLATED"


def _constant_node(nodes: list[dict], dte: int) -> dict:
    values: dict = {}
    methods = set()
    for field in ("call_10d_iv", "put_10d_iv", "call_25d_iv", "put_25d_iv", "atm_iv"):
        values[field], method = _constant_iv(nodes, field, dte)
        methods.add(method)
    c10, p10 = values["call_10d_iv"], values["put_10d_iv"]
    c25, p25, atm = values["call_25d_iv"], values["put_25d_iv"], values["atm_iv"]
    nearest_candidates = [node for node in nodes if isinstance(node.get("atm_iv"), (int, float))]
    nearest = min(nearest_candidates, key=lambda node: abs(node["dte"] - dte)) if nearest_candidates else None
    unavailable = not any(isinstance(values.get(field), (int, float)) for field in (
        "call_10d_iv", "put_10d_iv", "call_25d_iv", "put_25d_iv", "atm_iv"))
    values.update({
        "dte": dte,
        "rr10": c10 - p10 if c10 is not None and p10 is not None else None,
        "rr25": c25 - p25 if c25 is not None and p25 is not None else None,
        "bf25": (c25 + p25) / 2 - atm
        if c25 is not None and p25 is not None and atm is not None else None,
        "interpolation_method": "+".join(sorted(methods)),
        "status": "UNAVAILABLE_NOT_BRACKETED" if unavailable and nearest else
                  "UNAVAILABLE" if unavailable else "AVAILABLE",
        "reason": "TENOR_NOT_BRACKETED" if unavailable and nearest else
                  "NO_ELIGIBLE_EXPIRIES" if unavailable else None,
        "nearest_expiry_iv": nearest.get("atm_iv") if nearest else None,
        "nearest_expiry_dte": nearest.get("dte") if nearest else None,
        "nearest_expiry_distance_days": abs(nearest["dte"] - dte) if nearest else None,
        "nearest_expiry_status": "APPROXIMATION_ONLY_NOT_CONSTANT_MATURITY" if nearest else "UNAVAILABLE",
    })
    return values


def _percentile(value: float | None, values: list[float], minimum_history: int) -> dict:
    if value is None or len(values) < minimum_history:
        return {"value": None, "status": "INSUFFICIENT_HISTORY", "observations": len(values)}
    rank = sum(candidate <= value for candidate in values) / len(values)
    return {"value": round(rank * 100, 2), "status": "AVAILABLE", "observations": len(values)}


def _zscore(value: float | None, values: list[float], minimum_history: int) -> dict:
    if value is None or len(values) < minimum_history:
        return {"value": None, "status": "INSUFFICIENT_HISTORY", "observations": len(values)}
    mean = sum(values) / len(values)
    variance = sum((candidate - mean) ** 2 for candidate in values) / max(len(values) - 1, 1)
    return {"value": (value - mean) / math.sqrt(variance) if variance > 0 else 0.0,
            "status": "AVAILABLE", "observations": len(values)}


def _relative_context(constant: dict, items: list[dict], as_of: datetime,
                      context_type: str) -> dict:
    candidates = []
    for item in items:
        try:
            observed = _as_datetime(item.get("benchmark_as_of") or item["as_of"])
            available = _as_datetime(item.get("available_at") or item.get("fetched_at") or
                                     item.get("benchmark_as_of") or item["as_of"])
            if (str(item.get("benchmark_type") or item.get("context_type") or "").upper() == context_type
                    and observed <= as_of and available <= as_of):
                candidates.append(item)
        except (KeyError, TypeError, ValueError):
            continue
    if not candidates:
        return {"status": "UNAVAILABLE", "symbol": None, "type": context_type,
                "as_of": None, "coverage": 0, "constant_maturity": {}}
    benchmark = max(candidates, key=lambda item: _as_datetime(
        item.get("benchmark_as_of") or item["as_of"]))
    output = {}
    populated = 0
    for dte in TARGET_MATURITIES:
        key = str(dte)
        own, peer = constant[key].get("rr25"), benchmark.get("constant_maturity", {}).get(key, {}).get("rr25")
        value = own - peer if isinstance(own, (int, float)) and isinstance(peer, (int, float)) else None
        output[key] = {"rr25": value}
        populated += value is not None
    return {"status": "AVAILABLE" if populated else "UNAVAILABLE", "symbol": benchmark.get("symbol"),
            "type": context_type, "as_of": benchmark.get("as_of"),
            "coverage": populated / len(TARGET_MATURITIES), "constant_maturity": output}


def _single_peer_context(constant: dict, items: list[dict], as_of: datetime) -> dict:
    peers = [item for item in items
             if str(item.get("benchmark_type") or item.get("context_type") or "").upper() == "PEER"]
    primary = [item for item in peers if item.get("is_primary_peer") is True or
               str(item.get("benchmark_role") or "").upper() == "PRIMARY_PEER"]
    selected = primary if primary else peers if len(peers) == 1 else []
    return _relative_context(constant, selected, as_of, "PEER")


def _peer_basket_context(constant: dict, items: list[dict], as_of: datetime) -> dict:
    constituents = [item for item in items if str(
        item.get("benchmark_type") or item.get("context_type") or "").upper()
        in {"PEER_BASKET_CONSTITUENT", "PEER_BASKET"}]
    if not constituents:
        return {"status": "UNAVAILABLE", "type": "PEER_BASKET", "constituents": [],
                "eligible_constituents": [], "aggregation_method": None,
                "coverage": 0, "as_of": None, "constant_maturity": {}}
    output, eligible_symbols = {}, set()
    for dte in TARGET_MATURITIES:
        key = str(dte)
        peer_values = []
        for item in constituents:
            value = item.get("constant_maturity", {}).get(key, {}).get("rr25")
            if isinstance(value, (int, float)):
                peer_values.append(float(value))
                eligible_symbols.add(item.get("symbol"))
        aggregate = sum(peer_values) / len(peer_values) if peer_values else None
        own = constant[key].get("rr25")
        output[key] = {"rr25": own - aggregate
                       if isinstance(own, (int, float)) and aggregate is not None else None,
                       "peer_basket_rr25": aggregate,
                       "eligible_constituent_count": len(peer_values)}
    populated = sum(isinstance(row["rr25"], (int, float)) for row in output.values())
    return {"status": "AVAILABLE" if populated else "UNAVAILABLE", "type": "PEER_BASKET",
            "constituents": [item.get("symbol") for item in constituents],
            "eligible_constituents": sorted(symbol for symbol in eligible_symbols if symbol),
            "aggregation_method": "EQUAL_WEIGHTED_MEAN_RR25",
            "coverage": len(eligible_symbols) / len(constituents) if constituents else 0,
            "as_of": max((item["as_of"] for item in constituents if item.get("as_of")), default=None),
            "constant_maturity": output}


def compute_skew(snapshot: dict, minimum_history: int = 20,
                 allow_delta_extrapolation: bool = False,
                 delta_target_tolerance: float = .01,
                 market_holidays: list[str] | None = None) -> dict:
    grouped: dict = {}
    for contract in snapshot.get("contracts", []):
        grouped.setdefault(contract["expiration"], []).append(contract)
    as_of = _as_datetime(snapshot["as_of"])
    market = snapshot.get("market", "US_EQUITY")
    expiry_nodes = [node for expiration, options in sorted(grouped.items())
                    if (node := _expiry_node(expiration, options, as_of, allow_delta_extrapolation,
                                             delta_target_tolerance, market)) is not None]
    constant = {str(dte): _constant_node(expiry_nodes, dte) for dte in TARGET_MATURITIES}

    history = []
    for item in snapshot.get("historical_options", []):
        try:
            known_at = _as_datetime(item.get("available_at") or item.get("fetched_at") or item["as_of"])
            if _as_datetime(item["as_of"]) <= as_of and known_at <= as_of:
                history.append(item)
        except (KeyError, TypeError, ValueError):
            continue
    percentiles: dict = {}
    historical_metrics = {}
    for dte in TARGET_MATURITIES:
        key = str(dte)
        percentiles[key] = {}
        for metric in ("rr10", "rr25", "bf25", "atm_iv"):
            samples = [row.get("constant_maturity", {}).get(key, {}).get(metric) for row in history]
            samples = [float(value) for value in samples if isinstance(value, (int, float))]
            percentiles[key][metric] = _percentile(constant[key].get(metric), samples, minimum_history)
        rr_samples = [row.get("constant_maturity", {}).get(key, {}).get("rr25") for row in history]
        rr_samples = [float(value) for value in rr_samples if isinstance(value, (int, float))]
        dated = []
        for row in history:
            value = row.get("constant_maturity", {}).get(key, {}).get("rr25")
            if isinstance(value, (int, float)):
                dated.append((_as_datetime(row["as_of"]), float(value)))
        dated.sort(key=lambda item: item[0])
        deltas = {}
        holidays = {date.fromisoformat(str(value)[:10]) for value in (market_holidays or [])}
        for days in (1, 5, 20):
            cutoff = session_cutoff(as_of.date(), days, holidays)
            eligible_dates = [item for item in dated if item[0].date() <= cutoff]
            prior = eligible_dates[-1][1] if eligible_dates else None
            value = constant[key]["rr25"] - prior if prior is not None and constant[key].get("rr25") is not None else None
            deltas[f"delta_{days}d"] = value
            deltas[f"rr25_delta_{days}d"] = value
        historical_metrics[key] = {**deltas, "z_score": _zscore(constant[key].get("rr25"), rr_samples, minimum_history),
                                   "percentile": percentiles[key]["rr25"]}

    benchmark = None
    eligible = []
    for item in snapshot.get("benchmark_snapshots", []):
        try:
            observed = _as_datetime(item.get("benchmark_as_of") or item["as_of"])
            available = _as_datetime(item.get("available_at") or item.get("fetched_at") or
                                     item.get("benchmark_as_of") or item["as_of"])
            if observed <= as_of and available <= as_of:
                eligible.append(item)
        except (KeyError, TypeError, ValueError):
            continue
    if eligible:
        benchmark = max(eligible, key=lambda item: _as_datetime(
            item.get("benchmark_as_of") or item["as_of"]))
    relative: dict = {"status": "UNAVAILABLE", "benchmark": None, "constant_maturity": {}}
    if benchmark:
        relative.update({"status": "AVAILABLE", "benchmark": benchmark.get("symbol")})
        for dte in TARGET_MATURITIES:
            key = str(dte)
            relative["constant_maturity"][key] = {}
            peer = benchmark.get("constant_maturity", {}).get(key, {})
            for metric in ("rr10", "rr25", "bf25", "atm_iv"):
                own, other = constant[key].get(metric), peer.get(metric)
                relative["constant_maturity"][key][metric] = (
                    own - other if isinstance(own, (int, float)) and isinstance(other, (int, float)) else None
                )

    relative_contexts = {
        "rr25_vs_index": _relative_context(constant, eligible, as_of, "INDEX"),
        "rr25_vs_sector": _relative_context(constant, eligible, as_of, "SECTOR"),
        "rr25_vs_peer": _single_peer_context(constant, eligible, as_of),
        "rr25_vs_peer_basket": _peer_basket_context(constant, eligible, as_of),
    }

    return {
        "definition": {
            "rr10": "10-delta Call IV - 10-delta Put IV",
            "rr25": "25-delta Call IV - 25-delta Put IV",
            "bf25": "(25-delta Call IV + 25-delta Put IV) / 2 - ATM IV",
            "constant_maturity": "total-variance interpolation",
            "delta_surface": "bracketed interpolation only by default; extrapolation must be explicitly enabled",
        },
        "expiry_nodes": expiry_nodes,
        "constant_maturity": constant,
        "historical_percentiles": percentiles,
        "rr25_history": historical_metrics,
        "relative_skew": relative,
        "relative_contexts": relative_contexts,
        "allow_delta_extrapolation": allow_delta_extrapolation,
        "delta_target_tolerance": delta_target_tolerance,
        "coverage": {"expiry_count": len(expiry_nodes), "history_count": len(history)},
        "history_horizon_unit": "COMPLETED_TRADING_SESSIONS",
    }
