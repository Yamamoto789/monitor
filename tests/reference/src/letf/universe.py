"""Versioned product registry: definitions, verified splits and coverage."""

from __future__ import annotations

import json
import math
from pathlib import Path

from letf.records import number, row_day, row_ticker


UNIVERSE_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "leveraged_etf_universe.json"
_DEFINITION_FIELDS = (
    "fund_name", "issuer", "underlying_key", "underlying_class", "leverage", "direction",
    "inception_date", "termination_date", "effective_from", "effective_to")


def load_versioned_universe(path: str | Path | None = None) -> dict:
    return json.loads(Path(path or UNIVERSE_PATH).read_text(encoding="utf-8"))


def configured_products() -> list[dict]:
    """Registered products, or none when the registry cannot be read."""
    try:
        return load_versioned_universe().get("products", [])
    except (OSError, json.JSONDecodeError):
        return []


def universe_valid(record: dict, day: str) -> bool:
    """Return whether a product belonged to the known universe on ``day``."""
    first = max(record.get("inception_date") or "", record.get("effective_from") or "")
    ends = [record[field] for field in ("termination_date", "effective_to") if record.get(field)]
    return first <= day and all(day <= end for end in ends)


def product_coverage(underlying_key: str, day: str, observed_rows: list[dict],
                     known_products: list[dict] | None = None) -> dict:
    registry = known_products if known_products is not None else configured_products()
    known_rows = [row for row in registry
                  if str(row.get("underlying_key") or "").upper() == underlying_key
                  and universe_valid(row, day)] or observed_rows
    known, observed = ({row_ticker(row) for row in rows} for rows in (known_rows, observed_rows))
    ratio = len(known & observed) / len(known) if known else 0.0
    return {
        "known_active_products": sorted(known),
        "observed_products": sorted(observed),
        "known_product_count": len(known),
        "observed_product_count": len(known & observed),
        "coverage_ratio": ratio,
        "missing_products": sorted(known - observed),
        "known_issuers": sorted({str(row.get("issuer") or "UNKNOWN") for row in known_rows}),
        "observed_issuers": sorted({str(row.get("issuer") or "UNKNOWN") for row in observed_rows}),
        "status": "COMPLETE" if ratio == 1 else "PARTIAL" if ratio > 0 else "UNAVAILABLE",
        "economic_stress_adjusted": False,
    }


def _split_fields(events: list[dict], method: str) -> dict:
    """Describe verified corporate actions as one share-count adjustment.

    ``split_adjustment_factor`` converts the prior observation's share count
    into the share count expected before economic creations/redemptions.  A
    1-for-10 reverse split is 0.1; a 2-for-1 forward split is 2.0.
    """
    factors = [number(event.get("split_adjustment_factor")) for event in events]
    if any(factor is None or factor <= 0 for factor in factors):
        raise ValueError(f"invalid verified split factor for {row_ticker(events[-1])} on "
                         f"{events[-1].get('first_adjusted_trading_date')}")
    factor = math.prod(value for value in factors if value is not None)
    return {
        "split_adjustment_factor": factor,
        "split_factor": factor,
        "split_adjustment": method,
        "split_event_effective_date": events[-1].get("effective_date"),
        "split_event_first_adjusted_trading_date": events[-1].get("first_adjusted_trading_date"),
        "split_event_source": events[-1].get("source"),
    }


def _split_events(universe: dict, ticker: str) -> list[tuple[str, dict]]:
    """Return one fund's verified splits with their first adjusted session."""
    return [(str(event.get("first_adjusted_trading_date") or "")[:10], event)
            for event in universe.get("split_events", []) if row_ticker(event) == ticker]


def apply_versioned_universe(rows: list[dict], universe: dict | None = None) -> list[dict]:
    """Attach the product definition valid on each observation date."""
    universe = universe or load_versioned_universe()
    output = []
    for raw in rows:
        ticker, day = row_ticker(raw), row_day(raw)
        versions = [product for product in universe.get("products", []) if product["ticker"] == ticker]
        if not versions:
            output.append(raw)
            continue
        # Consecutive versions share one boundary date, owned by the newer one.
        valid = [product for product in versions
                 if universe_valid(product, day) and day != product.get("effective_to")]
        if not valid:
            continue
        selected = max(valid, key=lambda item: item.get("effective_from") or "")
        # Daily provider fields (NAV, shares, AUM, timestamps, source) remain
        # observation-authoritative.  Product identity and target leverage are
        # registry-authoritative so a stale/incorrect provider-side metadata
        # value cannot silently change the PIT product definition.
        merged = {**raw,
                  "universe_version": universe.get("schema_version"),
                  "universe_source": selected.get("source"),
                  **{field: selected[field] for field in _DEFINITION_FIELDS if field in selected}}
        splits = [event for first_adjusted, event in _split_events(universe, ticker) if first_adjusted == day]
        if splits:
            merged.update(_split_fields(splits[-1:], "verified_issuer_corporate_action"),
                          split_event_source_quality=splits[-1].get("source_quality", "issuer"))
        output.append(merged)
    return output


def apply_split_events_across_gaps(rows: list[dict], universe: dict | None = None) -> list[dict]:
    """Attach verified splits whose first adjusted session was never captured.

    Without this, the first snapshot after a collection outage would read a
    share-count split as investor creations or redemptions.
    """
    universe = universe or load_versioned_universe()
    previous_day: dict[str, str] = {}
    output = []
    for row in sorted(rows, key=row_day):
        ticker, day = row_ticker(row), row_day(row)
        since = previous_day.get(ticker)
        missed = [event for first_adjusted, event in _split_events(universe, ticker)
                  if since is not None and since < first_adjusted < day]
        previous_day[ticker] = day
        if missed and (number(row.get("split_adjustment_factor")) or 1.0) == 1.0:
            row = {**row, **_split_fields(missed, "verified_issuer_corporate_action_across_gap")}
        output.append(row)
    return output
