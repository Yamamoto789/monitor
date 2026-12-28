"""Canonical combined point-in-time snapshot schema for validation archives."""

from __future__ import annotations

from data_sources.publication import normalize_utc


SNAPSHOT_FIELDS = (
    "date", "spot", "cta_score", "cta_percentile", "momentum_unwind", "momentum_3m",
    "momentum_12m", "momentum_acceleration", "rotation_state", "retail_leverage",
    "cftc_gross", "cftc_long_reduction", "cftc_short_build", "letf_stock", "letf_flow",
    "letf_rebalance", "dealer_gamma", "gamma_flip", "liquidity", "funding_stress",
    "reserve_scarcity", "fed_liquidity_trend", "vol_term_stress", "rate_stress",
    "dollar_stress", "yen_carry_stress", "macro_stress", "current_mechanical_risk",
    "confidence",
)


def _validate_published(row: dict | None, timestamp: str, name: str) -> None:
    if not row:
        return
    for key in ("published_at", "available_at", "fetched_at"):
        known = row.get(key)
        if known and normalize_utc(known) > normalize_utc(timestamp):
            raise ValueError(f"{name} {key} {known} is after snapshot {timestamp}")


def combine_daily_snapshot(mechanical: dict | None, macro: dict | None, timestamp: str) -> dict:
    """Merge independent stored states without inventing unavailable fields."""
    mechanical, macro = mechanical or {}, macro or {}
    _validate_published(mechanical, timestamp, "mechanical")
    _validate_published(macro, timestamp, "macro")
    row: dict = {field: None for field in SNAPSHOT_FIELDS}
    for field in SNAPSHOT_FIELDS:
        if field in mechanical:
            row[field] = mechanical[field]
        if field in macro:
            row[field] = macro[field]
    row["date"] = timestamp[:10]
    row["schema_version"] = "combined-pit-snapshot/1.0"
    row["published_at"] = timestamp
    row["lookahead_prohibited"] = True
    row["unavailable_is_not_neutral"] = True
    return row
