"""Forward options positioning, kept independent from price momentum."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
from typing import Any, TypeGuard

from market_sessions import session_cutoff


FILTER_REASONS = (
    "missing_oi", "low_oi", "missing_multiplier", "low_volume", "invalid_iv", "missing_delta",
    "missing_vega", "missing_vega_unit", "wide_spread", "zero_quote",
    "stale_quote", "adjusted_contract_unreliable",
)

DEFAULT_ELIGIBILITY: dict = {
    "minimum_dte": 270,
    "minimum_oi": 1,
    "minimum_volume": 1,
    "maximum_bid_ask_width_pct": .5,
    "maximum_bid_ask_width_abs": 5.0,
    "maximum_quote_age_seconds": 900,
    "exclude_adjusted_contracts_if_unreliable": True,
    "metric_requirements": {
        "oi": {"require_oi": True, "require_multiplier": True,
               "require_volume": False, "require_nonzero_quote": False,
               "enforce_quote_quality": False},
        "delta": {"require_oi": True, "require_multiplier": True,
                  "require_delta": True, "require_volume": False,
                  "require_nonzero_quote": False, "enforce_quote_quality": False},
        "vega": {"require_oi": True, "require_multiplier": True,
                 "require_vega": True, "require_vega_unit": True,
                 "require_volume": False, "require_nonzero_quote": False,
                 "enforce_quote_quality": False},
        "iv": {"require_oi": False, "require_multiplier": False,
               "require_valid_iv": True, "require_delta": True,
               "require_volume": False, "require_nonzero_quote": True,
               "enforce_quote_quality": True},
    },
}


def _dt(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("forward-options timestamps must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def _dte(expiration: str, as_of: datetime) -> int:
    return (date.fromisoformat(str(expiration)[:10]) - as_of.date()).days


def _vega_per_point(contract: dict) -> float | None:
    vega = (contract.get("greeks") or {}).get("vega", contract.get("vega"))
    if not isinstance(vega, (int, float)):
        return None
    unit = str(contract.get("vega_unit") or "").upper()
    if unit == "PER_1_IV_UNIT":
        return float(vega) / 100
    if unit == "PER_1_VOL_POINT":
        return float(vega)
    return None


def _number(value: Any) -> TypeGuard[float]:
    return isinstance(value, (int, float)) and math.isfinite(float(value))


class ForwardOptionsEligibilityFilter:
    """Metric-specific long-dated eligibility with observable exclusions."""

    def __init__(self, config: dict | None = None):
        supplied = config or {}
        self.config = {**DEFAULT_ELIGIBILITY, **supplied}
        defaults = DEFAULT_ELIGIBILITY["metric_requirements"]
        supplied_metrics = supplied.get("metric_requirements", {})
        self.metric_requirements = {
            name: {**defaults.get(name, {}), **supplied_metrics.get(name, {})}
            for name in defaults
        }

    def _quote_age_seconds(self, row: dict, as_of: datetime) -> float | None:
        if _number(row.get("quote_age_ms")):
            return float(row["quote_age_ms"]) / 1000
        if _number(row.get("quote_age_seconds")):
            return float(row["quote_age_seconds"])
        stamp = row.get("quote_as_of") or row.get("quote_timestamp")
        if stamp is None:
            return None
        try:
            return max((as_of - _dt(stamp)).total_seconds(), 0)
        except (TypeError, ValueError):
            return None

    def reasons(self, row: dict, metric: str, as_of: datetime) -> list[str]:
        requirements = self.metric_requirements[metric]
        reasons: list[str] = []
        if requirements.get("require_oi"):
            oi = row.get("open_interest")
            if not _number(oi):
                reasons.append("missing_oi")
            elif float(oi) < float(self.config.get("minimum_oi", 0)):
                reasons.append("low_oi")
        if requirements.get("require_multiplier"):
            multiplier = row.get("multiplier", row.get("contract_multiplier"))
            if not _number(multiplier) or float(multiplier) <= 0:
                reasons.append("missing_multiplier")
        if requirements.get("require_volume"):
            volume = row.get("volume")
            if not _number(volume) or float(volume) < float(self.config.get("minimum_volume", 0)):
                reasons.append("low_volume")
        if requirements.get("require_valid_iv") and (not _number(row.get("iv")) or float(row["iv"]) <= 0):
            reasons.append("invalid_iv")
        delta = (row.get("greeks") or {}).get("delta", row.get("delta"))
        if requirements.get("require_delta") and not _number(delta):
            reasons.append("missing_delta")
        vega = (row.get("greeks") or {}).get("vega", row.get("vega"))
        if requirements.get("require_vega") and not _number(vega):
            reasons.append("missing_vega")
        if requirements.get("require_vega_unit") and _number(vega) and _vega_per_point(row) is None:
            reasons.append("missing_vega_unit")
        if self.config.get("exclude_adjusted_contracts_if_unreliable") and row.get("adjusted") is True:
            multiplier = row.get("multiplier", row.get("contract_multiplier"))
            if row.get("adjusted_contract_reliable") is not True or not _number(multiplier) or float(multiplier) <= 0:
                reasons.append("adjusted_contract_unreliable")
        if requirements.get("enforce_quote_quality") or requirements.get("require_nonzero_quote"):
            bid, ask = row.get("bid"), row.get("ask")
            valid_quote = _number(bid) and _number(ask) and bid >= 0 and ask >= bid
            if requirements.get("require_nonzero_quote") and (
                    not valid_quote or (bid == 0 and ask == 0)):
                reasons.append("zero_quote")
            if valid_quote and bid is not None and ask is not None and requirements.get("enforce_quote_quality"):
                width = float(ask) - float(bid)
                midpoint = (float(ask) + float(bid)) / 2
                max_abs = self.config.get("maximum_bid_ask_width_abs")
                max_pct = self.config.get("maximum_bid_ask_width_pct")
                if ((max_abs is not None and width > float(max_abs)) or
                        (max_pct is not None and midpoint > 0 and width / midpoint > float(max_pct))):
                    reasons.append("wide_spread")
                max_age = self.config.get("maximum_quote_age_seconds")
                age = self._quote_age_seconds(row, as_of)
                if max_age is not None and age is not None and age > float(max_age):
                    reasons.append("stale_quote")
        return list(dict.fromkeys(reasons))

    def apply(self, contracts: list[dict], as_of: datetime) -> dict:
        minimum_dte = int(self.config.get("minimum_dte", 270))
        candidates = []
        for row in contracts:
            try:
                if _dte(row["expiration"], as_of) >= minimum_dte:
                    candidates.append(row)
            except (KeyError, TypeError, ValueError):
                continue
        eligible: dict = {}
        metric_reasons = {}
        for metric in self.metric_requirements:
            eligible[metric] = []
            metric_reasons[metric] = {reason: 0 for reason in FILTER_REASONS}
            for row in candidates:
                reasons = self.reasons(row, metric, as_of)
                if reasons:
                    for reason in reasons:
                        metric_reasons[metric][reason] += 1
                else:
                    eligible[metric].append(row)
        reported = {reason: max(metric_reasons[name][reason] for name in metric_reasons)
                    for reason in FILTER_REASONS}
        total = len(candidates)
        oi_count = len(eligible["oi"])
        return {
            "minimum_dte": minimum_dte,
            "candidates": candidates,
            "eligible": eligible,
            "diagnostics": {
                "input_contracts_total": len(contracts),
                "short_dated_or_invalid_expiry_excluded": len(contracts) - total,
                "contracts_total": total,
                "contracts_eligible": oi_count,
                "contracts_filtered": total - oi_count,
                "coverage_ratio": oi_count / total if total else 0.0,
                "filtered_reasons": reported,
                "metric_coverage": {
                    name: {
                        "contracts_total": total,
                        "contracts_eligible": len(rows),
                        "contracts_filtered": total - len(rows),
                        "coverage_ratio": len(rows) / total if total else 0.0,
                        "filtered_reasons": metric_reasons[name],
                    } for name, rows in eligible.items()
                },
                "iv_eligible_contracts": len(eligible["iv"]),
                "oi_eligible_contracts": len(eligible["oi"]),
                "delta_oi_eligible_contracts": len(eligible["delta"]),
                "vega_oi_eligible_contracts": len(eligible["vega"]),
            },
        }


def _delta(row: dict) -> float:
    value = (row.get("greeks") or {}).get("delta", row.get("delta"))
    if not _number(value):
        raise ValueError("Eligible delta contract requires a finite delta")
    return float(value)


def _aggregate(rows: list[dict], spot: float, delta_rows: list[dict] | None = None,
               vega_contracts: list[dict] | None = None) -> dict:
    delta_rows = rows if delta_rows is None else delta_rows
    vega_contracts = rows if vega_contracts is None else vega_contracts
    oi = sum(float(row["open_interest"]) for row in rows)
    call_oi = sum(float(row["open_interest"]) for row in rows if row["type"] == "call")
    valid_spot = _number(spot) and float(spot) > 0
    delta_equivalent = sum(abs(_delta(row))
                           * float(row.get("open_interest") or 0)
                           * float(row["multiplier"]) * float(spot) for row in delta_rows) if valid_spot else None
    vega_rows = [(row, vega) for row in vega_contracts if (vega := _vega_per_point(row)) is not None]
    vega = sum(vega * float(row.get("open_interest") or 0) * float(row.get("multiplier", 100))
               for row, vega in vega_rows)
    return {
        "open_interest": oi,
        "call_open_interest": call_oi,
        "put_open_interest": oi - call_oi,
        "delta_equivalent_notional_usd": delta_equivalent if delta_rows and valid_spot else None,
        "vega_oi_per_vol_point": vega if vega_rows else None,
        "contract_count": len(rows),
        "delta_eligible_contract_count": len(delta_rows),
        "delta_missing_contract_count": max(len(rows) - len(delta_rows), 0),
        "delta_coverage": len(delta_rows) / len(rows) if rows else None,
        "vega_coverage": len(vega_rows) / len(rows) if rows else None,
        "vega_eligible_contract_count": len(vega_rows),
        "vega_missing_unit_or_value_count": len(rows) - len(vega_rows),
    }


def long_dated_footprint(contracts: list[dict], spot: float, as_of: str | datetime,
                         minimum_dte: int = 270, eligibility_config: dict | None = None) -> dict:
    as_of_dt = _dt(as_of) if not isinstance(as_of, datetime) else as_of
    configured = {**(eligibility_config or {}), "minimum_dte": minimum_dte}
    result = ForwardOptionsEligibilityFilter(configured).apply(contracts, as_of_dt)
    eligible = result["eligible"]
    oi_rows, delta_rows, vega_rows = eligible["oi"], eligible["delta"], eligible["vega"]
    buckets = {
        "270_364d": [row for row in oi_rows if minimum_dte <= _dte(row["expiration"], as_of_dt) < 365],
        "365d_plus": [row for row in oi_rows if _dte(row["expiration"], as_of_dt) >= 365],
    }
    def metric_bucket(metric_rows: list, bucket_rows: list) -> list[dict]:
        keys = {(row.get("expiration"), row.get("strike"), row.get("type")) for row in bucket_rows}
        return [row for row in metric_rows
                if (row.get("expiration"), row.get("strike"), row.get("type")) in keys]
    return {
        "minimum_dte": minimum_dte,
        "total": _aggregate(oi_rows, spot, delta_rows, vega_rows),
        "buckets": {name: _aggregate(rows, spot, metric_bucket(delta_rows, rows),
                                             metric_bucket(vega_rows, rows))
                    for name, rows in buckets.items()},
        "eligibility": result["diagnostics"],
        "iv_eligible_contracts": eligible["iv"],
        "vega_unit": "PER_1_VOL_POINT after explicit provider-unit normalization; missing unit is excluded",
        "delta_definition": "OI × multiplier × spot × abs(delta); exposure footprint, not directional delta",
    }


def opening_directional_delta(records: list[dict]) -> float | None:
    return opening_directional_delta_details(records)["value"]


PARTICIPANT_ALIASES = {
    "CUSTOMER": "CUSTOMER", "CUSTOMER_ACCOUNT": "CUSTOMER",
    "PROFESSIONAL_CUSTOMER": "PROFESSIONAL_CUSTOMER", "PRO_CUSTOMER": "PROFESSIONAL_CUSTOMER",
    "BROKER_DEALER": "BROKER_DEALER", "BROKER-DEALER": "BROKER_DEALER",
    "MARKET_MAKER": "MARKET_MAKER", "MARKET-MAKER": "MARKET_MAKER",
}


def _participant(row: dict) -> str | None:
    supplied = row.get("participant_class") or row.get("participant")
    if supplied is None:
        return None
    return PARTICIPANT_ALIASES.get(str(supplied).strip().upper().replace(" ", "_"))


def _opening_directional_details(records: list[dict], metric: str,
                                 data_mode: str = "DIRECTIONAL_OPEN_CLOSE_MODE") -> dict:
    unit = "SHARES" if metric == "delta" else "USD_PER_1_VOL_POINT"
    missing_key = f"missing_{metric}_records"
    if data_mode != "DIRECTIONAL_OPEN_CLOSE_MODE":
        result: dict = {"value": None, "partial_value": None, "total": None,
                "status": "UNAVAILABLE", "reason": "DIRECTIONAL_OPEN_CLOSE_MODE_REQUIRED",
                "eligible_records": 0, missing_key: 0, "coverage": None,
                "by_participant": {}, "participant_coverage": None, "unit": unit}
        result.update({f"{metric}_directional_trade_count": 0,
                       f"{metric}_directional_eligible_count": 0,
                       f"{metric}_directional_coverage": None,
                       f"opening_directional_{metric}": None,
                       f"{metric}_unit": unit})
        return result
    counts = {
        "total_relevant_records": len(records), "eligible_records": 0,
        "excluded_missing_side": 0, "excluded_missing_open_close": 0,
        "excluded_invalid_size": 0, "excluded_missing_delta": 0,
        "excluded_missing_multiplier": 0, "excluded_missing_vega": 0,
        "excluded_missing_vega_unit": 0, "excluded_stale_quote": 0,
        "excluded_other": 0,
    }
    opening_candidates = []
    missing_open_close = 0
    for row in records:
        open_close = str(row.get("open_close") or row.get("intent") or "").upper()
        if not open_close:
            counts["excluded_missing_open_close"] += 1
            missing_open_close += 1
            continue
        if open_close != "OPEN":
            counts["excluded_other"] += 1
            continue
        opening_candidates.append(row)
    denominator = len(opening_candidates) + missing_open_close
    if not opening_candidates:
        result = {"value": None, "partial_value": None, "total": None,
                "status": "UNAVAILABLE", "reason": "NO_OPENING_TRADES",
                "eligible_records": 0, missing_key: 0, "coverage": None,
                "by_participant": {}, "participant_coverage": None, "unit": unit,
                **counts}
        result.update({f"{metric}_directional_trade_count": 0,
                       f"{metric}_directional_eligible_count": 0,
                       f"{metric}_directional_coverage": None,
                       f"opening_directional_{metric}": None,
                       f"{metric}_unit": unit})
        return result
    total = 0.0
    eligible = 0
    missing = 0
    participant_eligible = 0
    by_participant: dict[str, float] = {}
    by_option_type: dict[str, float] = {}
    for row in opening_candidates:
        side = str(row.get("side") or "").lower()
        if side not in {"buy", "sell"}:
            counts["excluded_missing_side"] += 1
            continue
        value = ((row.get("greeks") or {}).get("delta", row.get("delta"))
                 if metric == "delta" else _vega_per_point(row))
        if not _number(value):
            missing += 1
            if metric == "delta":
                counts["excluded_missing_delta"] += 1
            elif not _number((row.get("greeks") or {}).get("vega", row.get("vega"))):
                counts["excluded_missing_vega"] += 1
            else:
                counts["excluded_missing_vega_unit"] += 1
            continue
        contracts = row.get("contracts", row.get("amount", row.get("size")))
        if not _number(contracts) or float(contracts) <= 0:
            counts["excluded_invalid_size"] += 1
            continue
        adjusted = bool(row.get("adjusted") or row.get("is_adjusted"))
        multiplier = row.get("multiplier", row.get("contract_multiplier"))
        if multiplier is None and not adjusted:
            multiplier = 100
        if not _number(multiplier) or float(multiplier) <= 0:
            counts["excluded_missing_multiplier"] += 1
            continue
        if (_number(row.get("quote_age_ms")) and
                float(row["quote_age_ms"]) > float(row.get("maximum_quote_age_ms", 2000))):
            counts["excluded_stale_quote"] += 1
            continue
        eligible += 1
        counts["eligible_records"] += 1
        sign = 1 if side == "buy" else -1
        contribution = sign * float(value) * float(contracts) * float(multiplier)
        total += contribution
        option_type = str(row.get("type") or row.get("option_type") or "UNKNOWN").upper()
        by_option_type[option_type] = by_option_type.get(option_type, 0.0) + contribution
        participant = _participant(row)
        if participant:
            participant_eligible += 1
            by_participant[participant] = by_participant.get(participant, 0.0) + contribution
    coverage = eligible / denominator if denominator else None
    total_records = len(records)
    known_open_close = total_records - counts["excluded_missing_open_close"]
    side_known = sum(str(row.get("side") or "").lower() in {"buy", "sell"}
                     for row in opening_candidates)
    sizes = (row.get("contracts", row.get("amount", row.get("size"))) for row in opening_candidates)
    valid_sizes = sum(_number(size) and size > 0 for size in sizes)
    coverage_components = {
        "open_close_coverage": known_open_close / total_records if total_records else None,
        "side_classification_coverage": side_known / denominator if denominator else None,
        "size_coverage": valid_sizes / denominator if denominator else None,
        f"{metric}_coverage": coverage,
        "multiplier_coverage": (denominator - counts["excluded_missing_multiplier"]) / denominator
        if denominator else None,
        "directional_notional_coverage": coverage,
        "denominator": "OPENING_RECORDS_PLUS_RECORDS_MISSING_OPEN_CLOSE",
    }
    result = {
        "value": total if eligible and eligible == denominator else None,
        "partial_value": total if eligible else None,
        "total": total if eligible and not missing else None,
        "status": "AVAILABLE" if eligible and eligible == denominator else
                  "INSUFFICIENT_GREEK_COVERAGE" if missing else
                  "PARTIAL_COVERAGE" if eligible else "UNAVAILABLE",
        "reason": None if eligible and eligible == denominator else
                  "MISSING_GREEK_OR_UNIT" if missing else
                  "EXCLUDED_DIRECTIONAL_RECORDS" if denominator else "NO_ELIGIBLE_OPENING_TRADES",
        "eligible_records": eligible, missing_key: missing, "coverage": coverage,
        "by_participant": by_participant,
        "participant_classified_records": participant_eligible,
        "participant_unclassified_records": eligible - participant_eligible,
        "participant_coverage": participant_eligible / eligible if eligible else None,
        "by_option_type": by_option_type,
        "unit": unit,
        "coverage_components": coverage_components,
        **counts,
    }
    result.update({f"{metric}_directional_trade_count": eligible + missing,
                   f"{metric}_directional_eligible_count": eligible,
                   f"{metric}_directional_coverage": coverage,
                   f"opening_directional_{metric}": result["value"],
                   f"{metric}_unit": unit})
    return result


def opening_directional_delta_details(records: list[dict],
                                      data_mode: str = "DIRECTIONAL_OPEN_CLOSE_MODE") -> dict:
    return _opening_directional_details(records, "delta", data_mode)


def opening_directional_vega_details(records: list[dict],
                                     data_mode: str = "DIRECTIONAL_OPEN_CLOSE_MODE") -> dict:
    return _opening_directional_details(records, "vega", data_mode)


def opening_directional_vega(records: list[dict],
                             data_mode: str = "DIRECTIONAL_OPEN_CLOSE_MODE") -> float | None:
    return opening_directional_vega_details(records, data_mode)["value"]


def price_options_regime(price_regime: str, options_regime: str) -> str:
    price, options = str(price_regime).upper(), str(options_regime).upper()
    mapping = {
        ("EARLY", "POSITIONING_BUILDING"): "PRE_MOMENTUM_WATCH",
        ("EARLY", "CONFIRMED_ACCUMULATION"): "OPTIONS_LED_EARLY_MOMENTUM",
        ("ACCELERATING", "CONFIRMED_ACCUMULATION"): "ACCELERATING_CONFIRMED",
        ("MATURE", "CONFIRMED_ACCUMULATION"): "CROWDED_CONTINUATION",
        ("DECELERATING", "UNWINDING"): "EXHAUSTION_RISK",
        ("STRONG", "QUIET"): "PRICE_ONLY_MOMENTUM",
        ("EARLY", "HEDGING_DOMINATED"): "DEFENSIVE_OPTIONS_ACTIVITY",
        ("WEAK", "HEDGING_DOMINATED"): "DEFENSIVE_OPTIONS_ACTIVITY",
    }
    return mapping.get((price, options), "MIXED_WATCH")


def options_breadth(rows: list[dict]) -> dict:
    universe = [row for row in rows if (
        row.get("eligible_options_universe") is True or row.get("universe_eligible") is True
    ) and str(row.get("universe_type") or "").upper() in {"SECTOR", "SECTOR_ELIGIBLE_OPTIONS"}]
    eligible = [row for row in universe if row.get("options_coverage") not in {None, 0, False, "UNAVAILABLE"}]
    positive_states = {"POSITIONING_BUILDING", "CONFIRMED_ACCUMULATION"}
    numerator = sum(str(row.get("forward_options_regime")).upper() in positive_states for row in eligible)
    denominator = len(eligible)
    return {
        "value": numerator / denominator if denominator else None,
        "numerator": numerator,
        "denominator": denominator,
        "excluded_missing_coverage": len(universe) - denominator,
        "input_record_count": len(rows),
        "eligible_universe_record_count": len(universe),
        "universe_type": "SECTOR_ELIGIBLE_OPTIONS" if universe else None,
        "status": "AVAILABLE" if denominator and universe else
                  "INSUFFICIENT_COVERAGE" if universe else "PROVIDER_REQUIRED",
        "reason": None if denominator and universe else
                  "eligible sector records lack options coverage" if universe else
                  "real eligible sector options universe was not supplied",
        "eligible_count": denominator,
        "qualifying_count": numerator,
        "coverage": denominator / len(universe) if universe else None,
        "excluded_missing_data": len(universe) - denominator,
    }


def options_lead_days(options_signal_date: str, price_signal_date: str) -> int:
    start, end = date.fromisoformat(options_signal_date[:10]), date.fromisoformat(price_signal_date[:10])
    sign = 1 if end >= start else -1
    cursor, days = start, 0
    while cursor != end:
        cursor += timedelta(days=sign)
        if cursor.weekday() < 5:
            days += sign
    return days


def compute_options_lead_days(history: list[dict] | None, *, cutoff: str | None = None,
                              minimum_matches: int = 1) -> dict:
    """Measure trading days from a PIT options transition to a later price transition.

    The episode store contains transition markers and publication timestamps;
    this function only consumes rows known by ``cutoff`` and never infers a
    transition from today's fixture or from a future available-at timestamp.
    """
    rows = list(history or [])
    if cutoff is not None:
        cutoff_dt = _dt(cutoff)
        eligible = []
        for row in rows:
            try:
                available = _dt(row.get("available_at") or row.get("fetched_at")
                                or row.get("episode_as_of") or row.get("as_of"))
            except (TypeError, ValueError):
                continue
            if available <= cutoff_dt:
                eligible.append(row)
        rows = eligible
    rows.sort(key=lambda row: str(row.get("episode_as_of") or row.get("as_of") or ""))
    option_dates, price_dates = [], []

    def transition_date(row: dict, kind: str) -> str | None:
        explicit = (row.get(f"{kind}_transition_date")
                    or row.get(f"{kind}_signal_date"))
        if explicit:
            return str(explicit)[:10]
        if row.get(f"{kind}_transition") is True:
            stamp = row.get("episode_as_of") or row.get("as_of")
            if stamp:
                try:
                    return _dt(stamp).date().isoformat()
                except (TypeError, ValueError):
                    return None
        return None

    for row in rows:
        option_date = transition_date(row, "options")
        price_date = transition_date(row, "price")
        if option_date:
            option_dates.append(option_date)
        if price_date:
            price_dates.append(price_date)
    matches = []
    for option_date in option_dates:
        later = [item for item in price_dates if item >= option_date]
        if not later:
            continue
        price_date = min(later)
        matches.append({"options_signal_date": option_date,
                        "price_signal_date": price_date,
                        "lead_days": options_lead_days(option_date, price_date)})
    if len(matches) < max(int(minimum_matches), 1):
        return {"value": None, "status": "INSUFFICIENT_HISTORY",
                "reason": "A persisted PIT options transition and later price transition are required.",
                "match_count": len(matches), "observation_count": len(rows),
                "matches": matches, "cutoff": cutoff,
                "method": "TRADING_DAYS_OPTIONS_TRANSITION_TO_LATER_PRICE_TRANSITION"}
    return {"value": matches[-1]["lead_days"], "status": "AVAILABLE", "reason": None,
            "match_count": len(matches), "observation_count": len(rows),
            "matches": matches, "cutoff": cutoff,
            "method": "TRADING_DAYS_OPTIONS_TRANSITION_TO_LATER_PRICE_TRANSITION"}


# Public descriptive alias used by capture/research callers.
build_options_lead_days = compute_options_lead_days


def _atm_iv_at_expiry(contracts: list[dict], expiration: str, *,
                      target_delta: float = .5,
                      tolerance: float = .01) -> dict:
    points = []
    for row in contracts:
        if row["expiration"] != expiration or not isinstance(row.get("iv"), (int, float)):
            continue
        delta = (row.get("greeks") or {}).get("delta")
        if isinstance(delta, (int, float)):
            points.append((abs(float(delta)), float(row["iv"])))
    if not points:
        return {"value": None, "method": "UNAVAILABLE_ATM_NOT_BRACKETED"}
    points.sort()
    nearest = min(points, key=lambda point: abs(point[0] - target_delta))
    if abs(nearest[0] - target_delta) <= tolerance:
        method = "EXACT" if nearest[0] == target_delta else "NEAR_EXACT"
        return {"value": nearest[1], "method": method,
                "lower_delta": nearest[0], "upper_delta": nearest[0]}
    lower = [point for point in points if point[0] < target_delta]
    upper = [point for point in points if point[0] > target_delta]
    if not lower or not upper:
        return {"value": None, "method": "UNAVAILABLE_ATM_NOT_BRACKETED"}
    left, right = lower[-1], upper[0]
    weight = (target_delta - left[0]) / (right[0] - left[0])
    return {"value": left[1] + weight * (right[1] - left[1]),
            "method": "INTERPOLATED", "lower_delta": left[0],
            "upper_delta": right[0]}


def constant_one_year_atm_iv_details(contracts: list[dict], as_of: datetime, *,
                                     target_dte: int = 365,
                                     atm_delta_target: float = .5,
                                     atm_delta_tolerance: float = .01) -> dict:
    nodes = []
    for expiration in {row["expiration"] for row in contracts}:
        dte = _dte(expiration, as_of)
        atm = _atm_iv_at_expiry(
            contracts, expiration, target_delta=atm_delta_target,
            tolerance=atm_delta_tolerance)
        if dte > 0 and atm["value"] is not None:
            nodes.append((dte, atm["value"], atm["method"], expiration))
    nodes.sort()
    nearest = min(nodes, key=lambda node: abs(node[0] - target_dte)) if nodes else None
    diagnostic = {
        "nearest_atm_iv": nearest[1] if nearest else None,
        "nearest_expiry_dte": nearest[0] if nearest else None,
        "distance_from_1y_days": abs(nearest[0] - target_dte) if nearest else None,
    }
    if not nodes:
        return {"value": None, "method": "UNAVAILABLE_ATM_NOT_BRACKETED", **diagnostic}
    before = [node for node in nodes if node[0] <= target_dte]
    after = [node for node in nodes if node[0] >= target_dte]
    if not before or not after:
        return {"value": None, "method": "UNAVAILABLE_TENOR_NOT_BRACKETED", **diagnostic}
    left, right = before[-1], after[0]
    if left[0] == right[0]:
        return {"value": left[1], "method": "EXACT_TENOR",
                "atm_method": left[2], **diagnostic}
    t0, t1, target = left[0] / 365, right[0] / 365, target_dte / 365
    weight = (target - t0) / (t1 - t0)
    variance = left[1] ** 2 * t0 + weight * (right[1] ** 2 * t1 - left[1] ** 2 * t0)
    return {"value": math.sqrt(max(variance, 0)),
            "method": "TOTAL_VARIANCE_INTERPOLATED",
            "lower_dte": left[0], "upper_dte": right[0], **diagnostic}


def constant_one_year_atm_iv(contracts: list[dict], as_of: datetime, **kwargs: Any) -> float | None:
    return constant_one_year_atm_iv_details(contracts, as_of, **kwargs)["value"]


def oi_session_identity(record: dict, contracts: list[dict] | None = None) -> str | None:
    """Return the publication/session identity for one OI observation."""
    direct = record.get("oi_observation_date") or record.get("open_interest_observation_date")
    if direct:
        return str(direct)[:10]
    identities = sorted({str(row.get("oi_observation_date") or
                              row.get("open_interest_observation_date"))[:10]
                         for row in (contracts or [])
                         if row.get("oi_observation_date") or
                         row.get("open_interest_observation_date")})
    return identities[-1] if identities else None


def _historical_footprints(snapshot: dict, as_of: datetime,
                           eligibility_config: dict | None = None) -> tuple[list[tuple], int, int]:
    rows = []
    missing_spot = 0
    for item in snapshot.get("historical_options", []):
        try:
            observed = _dt(item["as_of"])
            historical_spot = item.get("spot", item.get("underlying_price"))
            if not isinstance(historical_spot, (int, float)) or historical_spot <= 0:
                missing_spot += 1
                continue
            if observed <= as_of and isinstance(item.get("contracts"), list):
                footprint = long_dated_footprint(
                    item["contracts"], historical_spot, observed,
                    minimum_dte=int((eligibility_config or {}).get("minimum_dte", 270)),
                    eligibility_config=eligibility_config)
                oi_session = oi_session_identity(item, item["contracts"])
                if oi_session is None:
                    oi_session = observed.date().isoformat()
                rows.append((observed, footprint,
                             constant_one_year_atm_iv(footprint["iv_eligible_contracts"], observed),
                             oi_session))
        except (KeyError, TypeError, ValueError):
            continue
    snapshot_count = len(rows)
    by_oi_session = {}
    for row in sorted(rows, key=lambda item: item[0]):
        by_oi_session[row[3]] = row
    deduped = list(by_oi_session.values())
    return sorted(deduped, key=lambda item: item[0]), missing_spot, snapshot_count


def _change(current: float | None, prior: float | None) -> tuple[float | None, float | None, str | None]:
    if not _number(current) or not _number(prior):
        return None, None, "UNAVAILABLE"
    absolute = float(current) - float(prior)
    if float(prior) == 0:
        return absolute, None, "UNDEFINED_BASE"
    return absolute, float(current) / float(prior) - 1, None


def _prior(
    rows: list[tuple], as_of: datetime, sessions: int, holidays: set[date] | None = None
) -> tuple | None:
    cutoff = session_cutoff(as_of.date(), sessions, holidays)
    eligible = [row for row in rows if row[0].date() <= cutoff]
    return eligible[-1] if eligible else None


def _directional_windows(snapshot: dict, as_of: datetime,
                         current_details: dict) -> list[dict]:
    windows: list[dict] = []
    for item in snapshot.get("historical_directional", []):
        try:
            observed = _dt(item["as_of"])
            available = _dt(item.get("available_at") or item.get("fetched_at") or item["as_of"])
            if observed > as_of or available > as_of:
                continue
            details = opening_directional_delta_details(
                item.get("open_close") or item.get("records") or [],
                "DIRECTIONAL_OPEN_CLOSE_MODE")
            value = details.get("value")
            if isinstance(value, (int, float)):
                windows.append({"as_of": observed, "available_at": available,
                                "value": value, "details": details})
        except (KeyError, TypeError, ValueError):
            continue
    if isinstance(current_details.get("value"), (int, float)):
        windows.append({"as_of": as_of, "available_at": as_of,
                        "value": current_details["value"], "details": current_details})
    # At most one window per session; latest PIT-known observation wins.
    by_session = {}
    for item in sorted(windows, key=lambda row: (row["as_of"], row["available_at"])):
        by_session[item["as_of"].date()] = item
    return sorted(by_session.values(), key=lambda row: row["as_of"])


def compute_forward_options(snapshot: dict, minimum_history: int = 5,
                            regime_params: dict | None = None,
                            lead_days_history: list[dict] | None = None) -> dict:
    rules = regime_params or {}
    minimum_support = int(rules.get("minimum_independent_expansion_signals", 2))
    minimum_persistence = int(rules.get("minimum_persistent_observations", 2))
    minimum_directional_records = int(rules.get("minimum_directional_records", 2))
    minimum_directional_sessions = int(rules.get("minimum_directional_persistence_sessions", 2))
    minimum_directional_coverage = float(rules.get("minimum_directional_coverage", 1.0))
    minimum_metric_coverage = float(rules.get("minimum_metric_coverage", .5))
    hedging_minimum_signals = int(rules.get("hedging_minimum_volatility_signals", 2))
    eligibility_config = rules.get("eligibility") or {}
    minimum_dte = int(eligibility_config.get("minimum_dte", 270))
    as_of = _dt(snapshot["as_of"])
    holiday_dates = {date.fromisoformat(str(value)[:10])
                     for value in rules.get("market_holidays", [])}
    source_data_mode = ("DIRECTIONAL_OPEN_CLOSE_MODE" if snapshot.get("open_close")
                        else snapshot.get("data_mode", "UNAVAILABLE"))
    footprint = long_dated_footprint(snapshot.get("contracts", []), snapshot["spot"], as_of,
                                    minimum_dte=minimum_dte,
                                    eligibility_config=eligibility_config)
    current = footprint["total"]
    atm_details = constant_one_year_atm_iv_details(
        footprint["iv_eligible_contracts"], as_of,
        target_dte=int(rules.get("atm_1y_target_dte", 365)),
        atm_delta_target=float(rules.get("atm_delta_target", .5)),
        atm_delta_tolerance=float(rules.get("atm_delta_tolerance", .01)))
    atm_1y_iv = atm_details["value"]
    history, history_missing_spot, history_snapshot_count = _historical_footprints(
        snapshot, as_of, eligibility_config)
    current_oi_session = oi_session_identity(snapshot, snapshot.get("contracts", []))
    oi_history = [row for row in history
                  if row[1]["eligibility"]["oi_eligible_contracts"] > 0]
    iv_history = [row for row in history if isinstance(row[2], (int, float))]
    if current_oi_session:
        oi_history = [row for row in oi_history if row[3] != current_oi_session]
    expansion = {}
    iv_momentum = {}
    for window in (5, 20, 60):
        prior = _prior(oi_history, as_of, window, holiday_dates)
        iv_prior = _prior(iv_history, as_of, window, holiday_dates)
        previous = prior[1]["total"] if prior else None
        oi_abs, oi_pct, oi_reason = _change(
            current["open_interest"], previous["open_interest"] if previous else None)
        delta_abs, delta_pct, delta_reason = _change(
            current["delta_equivalent_notional_usd"],
            previous["delta_equivalent_notional_usd"] if previous else None)
        vega_abs, vega_pct, vega_reason = _change(
            current["vega_oi_per_vol_point"],
            previous["vega_oi_per_vol_point"] if previous else None)
        expansion[f"{window}d"] = {
            "oi": oi_abs,
            "oi_change_abs": oi_abs,
            "oi_growth_pct": oi_pct,
            "oi_growth_status": oi_reason,
            "delta_equivalent_notional_usd": delta_abs,
            "delta_oi_change_abs": delta_abs,
            "delta_oi_growth_pct": delta_pct,
            "delta_oi_growth_status": delta_reason,
            "vega_oi_per_vol_point": vega_abs,
            "vega_change_abs": vega_abs,
            "vega_growth_pct": vega_pct,
            "vega_growth_status": vega_reason,
            "horizon_unit": "TRADING_SESSIONS",
        }
        iv_momentum[f"{window}d"] = (
            atm_1y_iv - iv_prior[2]
            if iv_prior and atm_1y_iv is not None and iv_prior[2] is not None else None)

    directional_details = opening_directional_delta_details(
        snapshot.get("open_close", []), source_data_mode)
    directional_vega_details = opening_directional_vega_details(
        snapshot.get("open_close", []), source_data_mode)
    directional_delta = directional_details["value"]
    directional = directional_details["status"] == "AVAILABLE"
    recent: dict = expansion["5d"]
    evidence_fields = ("oi_growth_pct", "delta_oi_growth_pct", "vega_growth_pct")
    expansion_support = sum(isinstance(recent.get(name), (int, float)) and recent[name] > 0
                            for name in evidence_fields)
    unwind_support = sum(isinstance(recent.get(name), (int, float)) and recent[name] < 0
                         for name in evidence_fields)
    current_has_oi = footprint["eligibility"]["oi_eligible_contracts"] > 0
    distinct_oi_observations = len(oi_history) + (
        1 if current_has_oi and current_oi_session else 0)
    history_sufficient = distinct_oi_observations >= minimum_history
    sequence = [item[1]["total"] for item in oi_history[-minimum_history:]]
    if current_has_oi:
        sequence.append(current)
    oi_changes = [right["open_interest"] - left["open_interest"] for left, right in zip(sequence, sequence[1:])]
    positive_persistence = sum(value > 0 for value in oi_changes[-3:]) >= minimum_persistence
    negative_persistence = sum(value < 0 for value in oi_changes[-3:]) >= minimum_persistence
    building = history_sufficient and expansion_support >= minimum_support and positive_persistence
    unwinding = history_sufficient and unwind_support >= minimum_support and negative_persistence
    directional_sample_adequate = (
        directional
        and (directional_details.get("coverage") or 0) >= minimum_directional_coverage
        and directional_details.get("eligible_records", 0) >= minimum_directional_records
    )
    directional_windows = _directional_windows(snapshot, as_of, directional_details)
    recent_directional = directional_windows[-minimum_directional_sessions:]
    positive_directional_persistence = (
        len(recent_directional) >= minimum_directional_sessions
        and all(item["value"] > 0 for item in recent_directional))
    negative_directional_persistence = (
        len(recent_directional) >= minimum_directional_sessions
        and all(item["value"] < 0 for item in recent_directional))
    volatility_demand_signals = sum((
        isinstance(recent.get("vega_oi_per_vol_point"), (int, float))
        and recent["vega_oi_per_vol_point"] > 0,
        _number(iv_change := iv_momentum.get("5d")) and iv_change > 0,
        isinstance(directional_vega_details.get("value"), (int, float))
        and directional_vega_details["value"] > 0,
    ))
    price_regime = str(snapshot.get("price_momentum_regime") or "UNAVAILABLE")
    clean_directional_accumulation = (
        directional_sample_adequate and positive_directional_persistence and directional_delta > 0
        and price_regime.upper() in {"EARLY", "ACCELERATING", "STRONG"}
    )
    hedging_dominated = (
        history_sufficient and volatility_demand_signals >= hedging_minimum_signals
        and not clean_directional_accumulation
    )
    if (directional_sample_adequate and positive_directional_persistence
            and directional_delta > 0 and building):
        regime = "CONFIRMED_ACCUMULATION"
    elif (directional_sample_adequate and negative_directional_persistence
          and directional_delta < 0 and building):
        regime = "CONFIRMED_DISTRIBUTION"
    elif unwinding:
        regime = "UNWINDING"
    elif hedging_dominated:
        regime = "HEDGING_DOMINATED"
    elif directional_sample_adequate and isinstance(directional_delta, (int, float)):
        regime = "DIRECTIONAL_OPENING_ACTIVITY"
    elif building:
        regime = "POSITIONING_BUILDING"
    elif not history_sufficient:
        regime = "INSUFFICIENT_HISTORY"
    else:
        regime = "QUIET"

    valid_benchmarks = [row for row in snapshot.get("benchmark_snapshots", [])
                        if isinstance(row.get("atm_1y_iv_change_20d"), (int, float))]
    benchmark_record = max(
        valid_benchmarks,
        key=lambda row: _dt(row.get("benchmark_as_of") or row["as_of"]),
        default=None,
    )
    peer_iv = benchmark_record.get("atm_1y_iv_change_20d") if benchmark_record else None
    relative_iv = iv_momentum["20d"] - peer_iv if iv_momentum["20d"] is not None and peer_iv is not None else None
    eligibility = footprint["eligibility"]
    oi_coverage = eligibility["metric_coverage"]["oi"]["coverage_ratio"]
    iv_eligible_count = eligibility["iv_eligible_contracts"]
    if current_has_oi and oi_coverage >= minimum_metric_coverage:
        status = "AVAILABLE"
    elif iv_eligible_count:
        status = "PARTIAL"
    else:
        status = "UNAVAILABLE"
    if not current_has_oi:
        regime = "UNAVAILABLE"
    history_status = "SUFFICIENT" if history_sufficient else "INSUFFICIENT_HISTORY"
    scope = snapshot.get("directional_scope") or {}
    provider_roles = snapshot.get("provider_roles") or {}
    open_close_provider = (provider_roles.get("open_close") or {}).get("provider")
    contracts = footprint["eligibility"]["contracts_total"]
    chain_as_of = snapshot.get("timestamp_provenance", {}).get("market_data_as_of") or snapshot.get("as_of")
    oi_dates = sorted({str(row.get("oi_observation_date") or row.get("open_interest_observation_date"))
                       for row in snapshot.get("contracts", [])
                       if row.get("oi_observation_date") or row.get("open_interest_observation_date")})
    oi_available = sorted({str(row.get("oi_available_at") or row.get("open_interest_available_at"))
                           for row in snapshot.get("contracts", [])
                           if row.get("oi_available_at") or row.get("open_interest_available_at")})
    greeks_sources = sorted({str(row.get("greeks_source")) for row in snapshot.get("contracts", [])
                             if row.get("greeks_source")})
    revision_states = sorted({str(row.get("revision_status")) for row in snapshot.get("contracts", [])
                              if row.get("revision_status")})
    missing_fields = [name for name, value in (
        ("oi_observation_date", oi_dates), ("oi_available_at", oi_available),
        ("greeks_source", greeks_sources)) if not value]
    diagnostics = {
        "provider": open_close_provider or (provider_roles.get("chain") or {}).get("provider"),
        "data_mode": source_data_mode,
        "underlying": snapshot.get("symbol"),
        "spot_as_of": snapshot.get("as_of"),
        "chain_as_of": chain_as_of,
        "oi_observation_date": oi_dates[-1] if oi_dates else None,
        "oi_available_at": oi_available[-1] if oi_available else None,
        "iv_as_of": chain_as_of if atm_1y_iv is not None else None,
        "greeks_source": greeks_sources if greeks_sources else None,
        "contracts_total": contracts,
        "contracts_eligible": eligibility["contracts_eligible"],
        "contracts_filtered": eligibility["contracts_filtered"],
        "long_dated_eligible_contracts": eligibility["contracts_eligible"],
        "iv_eligible_contracts": eligibility["iv_eligible_contracts"],
        "oi_eligible_contracts": eligibility["oi_eligible_contracts"],
        "delta_oi_eligible_contracts": eligibility["delta_oi_eligible_contracts"],
        "vega_oi_eligible_contracts": eligibility["vega_oi_eligible_contracts"],
        "coverage": oi_coverage,
        "metric_coverage": eligibility["metric_coverage"],
        "filtered_reasons": eligibility["filtered_reasons"],
        "stale_fields": ["quotes"] if eligibility["filtered_reasons"]["stale_quote"] else [],
        "missing_fields": missing_fields,
        "revision_status": revision_states[-1] if revision_states else "NOT_REPORTED",
        "history_status": history_status,
        "historical_snapshot_count": history_snapshot_count,
        "distinct_oi_session_count": distinct_oi_observations,
        "verified_iv_session_count": len(iv_history),
        "verified_oi_session_count": len(oi_history),
        "current_oi_session_identity": current_oi_session,
        "venue_coverage": scope.get("venue_coverage"),
        "participant_coverage": directional_details.get("participant_coverage"),
        "provider_scope": scope.get("provider_scope"),
        "venues_observed": sorted({str(row.get("venue") or row.get("exchange"))
                                    for row in snapshot.get("open_close", [])
                                    if row.get("venue") or row.get("exchange")}),
    }
    quality = ("INSUFFICIENT_COVERAGE" if status == "UNAVAILABLE" else
               "PARTIAL_COVERAGE" if oi_coverage < 1 else "FULL_COVERAGE")
    lead_days = (compute_options_lead_days(lead_days_history, cutoff=snapshot.get("as_of"))
                 if lead_days_history is not None else {
                     "value": None, "status": "NOT_IMPLEMENTED",
                     "reason": "No persisted PIT episode store was supplied.",
                     "match_count": 0, "observation_count": 0,
                     "matches": [], "cutoff": snapshot.get("as_of"),
                     "method": "TRADING_DAYS_OPTIONS_TRANSITION_TO_LATER_PRICE_TRANSITION",
                 })
    return {
        "status": status,
        "reason": ("INSUFFICIENT_OI_COVERAGE" if status == "PARTIAL" else
                   "INSUFFICIENT_COVERAGE" if status == "UNAVAILABLE" else None),
        "data_mode": source_data_mode,
        "long_dated": footprint,
        "expansion": expansion,
        "atm_1y_iv": atm_1y_iv,
        "atm_1y_iv_details": atm_details,
        "nearest_atm_iv": atm_details.get("nearest_atm_iv"),
        "nearest_expiry_dte": atm_details.get("nearest_expiry_dte"),
        "distance_from_1y_days": atm_details.get("distance_from_1y_days"),
        "iv_momentum": iv_momentum,
        "relative_iv_momentum_20d": relative_iv,
        "relative_iv_benchmark": benchmark_record.get("symbol") if benchmark_record else None,
        "relative_iv_benchmark_type": benchmark_record.get("benchmark_type") if benchmark_record else None,
        "relative_iv_benchmark_as_of": benchmark_record.get("as_of") if benchmark_record else None,
        "relative_iv_benchmark_coverage": benchmark_record.get("coverage") if benchmark_record else None,
        "opening_directional_delta_shares": directional_delta,
        "opening_directional_delta": directional_details,
        "opening_directional_vega": directional_vega_details,
        "opening_directional_vega_usd_per_vol_point": directional_vega_details.get("value"),
        "regime": regime,
        "quality": quality,
        "directional_interpretation": ("RISK_TRANSFER_OR_PROTECTION_NOT_DIRECTIONAL_FORECAST"
                                       if regime == "HEDGING_DOMINATED" else
                                       "NON_DIRECTIONAL" if regime == "POSITIONING_BUILDING" else None),
        "hedging_evidence": {
            "volatility_demand_signal_count": volatility_demand_signals,
            "minimum_required": hedging_minimum_signals,
            "clean_directional_accumulation": clean_directional_accumulation,
            "is_bearish_forecast": False,
        },
        "price_options_matrix": {
            "price_regime": price_regime,
            "options_regime": regime,
            "state": price_options_regime(price_regime, regime),
        },
        "breadth": options_breadth(snapshot.get("benchmark_snapshots", [])),
        "lead_days": lead_days,
        "coverage": {"history_count": len(oi_history), "minimum_history": minimum_history,
                     "history_status": history_status,
                     "verified_iv_session_count": len(iv_history),
                     "verified_oi_session_count": len(oi_history),
                     "historical_rows_excluded_missing_spot": history_missing_spot,
                     "expansion_support_count": expansion_support,
                     "minimum_independent_expansion_signals": minimum_support,
                     "minimum_persistent_observations": minimum_persistence,
                     "minimum_directional_coverage": minimum_directional_coverage,
                     "minimum_directional_records": minimum_directional_records,
                     "minimum_directional_persistence_sessions": minimum_directional_sessions,
                     "directional_persistence_observations": directional_details.get("eligible_records", 0),
                     "directional_window_count": len(directional_windows),
                     "verified_directional_session_count": len(directional_windows),
                     "positive_directional_persistence": positive_directional_persistence,
                     "negative_directional_persistence": negative_directional_persistence,
                     "directional_windows": [{"as_of": item["as_of"].isoformat(),
                                              "available_at": item["available_at"].isoformat(),
                                              "sign": 1 if item["value"] > 0 else -1 if item["value"] < 0 else 0}
                                             for item in directional_windows],
                     "positive_persistence": positive_persistence, **current},
        "diagnostics": diagnostics,
        "calibration_status": rules.get("calibration_status", "HEURISTIC_UNCALIBRATED"),
        "interpretation_limit": "Public OI can emit POSITIONING_BUILDING, never confirmed accumulation/distribution; HEDGING_DOMINATED means risk transfer/protection rather than a bearish forecast; directional claims require provider Open-Close data.",
    }
