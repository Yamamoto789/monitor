"""Explicit provenance, freshness and option-chain completeness reporting."""

from __future__ import annotations

from datetime import datetime
import math
from datetime import timezone

from market_calendar import parse_timestamp


def assess_data_quality(
    normalized: dict, source: str, params: dict, evaluated_at: str | datetime | None = None
) -> dict:
    options = normalized.get("options", [])
    count = len(options)
    evaluated = parse_timestamp(evaluated_at or normalized["timestamp"])
    observed = parse_timestamp(normalized["timestamp"])
    signed_delay = (evaluated - observed).total_seconds()
    delay = max(0.0, signed_delay)
    future_seconds = max(0.0, -signed_delay)
    thresholds = params["stale_after_seconds"]
    stale_after = thresholds.get(source, thresholds["default"])

    missing_iv = sum(
        not isinstance(opt.get("iv"), (int, float))
        or isinstance(opt.get("iv"), bool)
        or not math.isfinite(opt["iv"])
        or opt["iv"] <= 0
        for opt in options
    )
    missing_oi = sum(
        not isinstance(opt.get("open_interest"), (int, float))
        or isinstance(opt.get("open_interest"), bool)
        or not math.isfinite(opt["open_interest"])
        or opt["open_interest"] < 0
        for opt in options
    )
    missing_quotes = sum(opt.get("bid") is None or opt.get("ask") is None for opt in options)
    invalid_quotes = sum(
        not isinstance(opt.get("bid"), (int, float))
        or isinstance(opt.get("bid"), bool)
        or not isinstance(opt.get("ask"), (int, float))
        or isinstance(opt.get("ask"), bool)
        or not math.isfinite(opt["bid"])
        or not math.isfinite(opt["ask"])
        or opt["bid"] <= 0
        or opt["ask"] <= 0
        or opt["bid"] > opt["ask"]
        for opt in options
    )
    crossed_quotes = sum(
        isinstance(opt.get("bid"), (int, float))
        and not isinstance(opt.get("bid"), bool)
        and isinstance(opt.get("ask"), (int, float))
        and not isinstance(opt.get("ask"), bool)
        and math.isfinite(opt["bid"])
        and math.isfinite(opt["ask"])
        and opt["bid"] > opt["ask"]
        for opt in options
    )
    ratio = lambda value: round(value / count, 4) if count else 1.0
    warnings = []
    if delay > stale_after:
        warnings.append(f"quote timestamp is stale by {delay:.0f}s (threshold {stale_after}s)")
    future_tolerance = params.get("future_timestamp_tolerance_seconds", 5)
    if future_seconds > future_tolerance:
        warnings.append(
            f"quote timestamp is {future_seconds:.0f}s in the future "
            f"(tolerance {future_tolerance}s)"
        )
    if count < params["minimum_contracts"]:
        warnings.append(f"only {count} contracts; minimum quality target is {params['minimum_contracts']}")
    if ratio(missing_iv) > params["maximum_missing_iv_ratio"]:
        warnings.append("missing/invalid IV ratio exceeds configured threshold")
    if ratio(missing_oi) > params["maximum_missing_oi_ratio"]:
        warnings.append("missing OI ratio exceeds configured threshold")
    if ratio(invalid_quotes) > params.get("maximum_invalid_quote_ratio", 0.0):
        warnings.append("invalid/crossed bid-ask ratio exceeds configured threshold")

    price_metadata = (
        normalized.get("context", {}).get("source_metadata", {}).get("analysis_price") or {}
    )
    if price_metadata.get("range_check_status") == "outside_regular_session_range":
        warnings.append(
            "analysis price is outside regular-session high/low; treated as an extended-hours "
            "or mixed-session quote and excluded from intraday probabilities"
        )

    status = "degraded" if warnings else "good"
    if count == 0:
        status = "unavailable"
    return {
        "status": status,
        "source": source,
        "source_timestamp": normalized["timestamp"],
        "evaluated_at": evaluated.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "delay_seconds": round(delay, 2),
        "future_timestamp_seconds": round(future_seconds, 2),
        "stale": delay > stale_after,
        "stale_after_seconds": stale_after,
        "contract_count": count,
        "valid_iv_count": count - missing_iv,
        "missing_iv_ratio": ratio(missing_iv),
        "missing_oi_ratio": ratio(missing_oi),
        "missing_bid_ask_ratio": ratio(missing_quotes),
        "invalid_bid_ask_ratio": ratio(invalid_quotes),
        "crossed_bid_ask_ratio": ratio(crossed_quotes),
        "analysis_price": price_metadata,
        "warnings": warnings,
    }
