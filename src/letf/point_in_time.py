"""Rebuild what was known at a cutoff: fund histories, then daily snapshots."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

from data_sources.publication import is_available_at, normalize_utc
from letf.flows import calculate_capital_flow
from letf.records import LIQUIDITY_FIELDS, MARKET_CONTEXT_VALUE_FIELDS, normalize_record
from letf.universe import universe_valid
from market_calendar import is_us_session


def _mask_future_context(row: dict, cutoff: datetime) -> dict:
    """Drop joined market data that was not yet known at the cutoff."""
    masked = {}
    if row.get("market_context_fetched_at") and not is_available_at(
            row["market_context_fetched_at"], cutoff):
        masked.update(dict.fromkeys(MARKET_CONTEXT_VALUE_FIELDS))
    if row.get("liquidity_available_at") and not is_available_at(
            row["liquidity_available_at"], cutoff):
        masked.update({field: None for field, _label in LIQUIDITY_FIELDS})
    return {**row, **masked} if masked else row


def _known_histories(rows: list[dict], cutoff: datetime) -> dict[str, list[dict]]:
    """Return each fund's sessions as known at the cutoff, oldest first.

    One session contributes one observation: the latest revision known at the
    cutoff.  Treating two revisions as two sessions would invent capital flow.
    """
    eligible = [_mask_future_context(row, cutoff) for row in map(normalize_record, rows)
                if is_available_at(row["available_at"], cutoff)
                and row["observation_date"] <= cutoff.date().isoformat()
                and universe_valid(row, row["observation_date"])]
    eligible.sort(key=lambda row: (row["date"], normalize_utc(row["available_at"]),
                                   int(row.get("revision_number") or 1)))
    histories: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in eligible:
        histories[row["symbol"]][row["date"]] = row
    return {symbol: list(sessions.values()) for symbol, sessions in histories.items()}


def _missed_session(previous_day: str, day: str) -> bool:
    """Return whether a US session lies strictly between two observations."""
    candidate, end = date.fromisoformat(previous_day) + timedelta(days=1), date.fromisoformat(day)
    while candidate < end:
        if is_us_session(candidate):
            return True
        candidate += timedelta(days=1)
    return False


def _with_capital(history: list[dict]) -> list[dict]:
    """Add daily capital flow and the cumulative capital stock to one fund."""
    anchor = history[0].get("capital_stock_anchor_usd")
    capital_stock = history[0]["aum_usd"] if anchor is None else anchor
    anchor_method = "FIRST_OBSERVED_AUM_PROXY" if anchor is None else "PROVIDER_REPORTED_CAPITAL_STOCK"
    output, previous = [], None
    for row in history:
        flow = calculate_capital_flow(row, previous)
        if previous is not None:
            capital_stock += flow["estimated_net_capital_flow_usd"]
            # A share delta spanning a missing session contributes to the balance
            # but cannot be attributed to a single day.
            if (flow["reported_net_creation_redemption_usd"] is None
                    and _missed_session(previous["date"], row["date"])):
                flow.update(gap_flow_usd=flow["estimated_net_capital_flow_usd"],
                            estimated_net_capital_flow_usd=None,
                            capital_flow_method="multi_session_change")
        output.append({**row, **flow, "capital_stock_usd": capital_stock,
                       "capital_stock_anchor_method": anchor_method})
        previous = row
    return output


def _carried_forward(row: dict) -> dict:
    """Keep a silent fund's balances without re-dating its flow or market data."""
    return {**row, **dict.fromkeys(MARKET_CONTEXT_VALUE_FIELDS),
            "estimated_net_capital_flow_usd": None,
            "stale": True, "carried_forward": True}


def build_snapshots(rows: list[dict], cutoff: datetime) -> dict[str, dict[str, list[dict]]]:
    """Return ``{underlying: {session: fund rows}}`` as known at the cutoff.

    An underlying has a snapshot only on dates it was observed: a newer session
    of one underlying never creates a date for another.  Inside one underlying,
    a fund missing that day keeps its last balances and is flagged stale.
    """
    by_day: dict[str, list[dict]] = defaultdict(list)
    for _symbol, history in sorted(_known_histories(rows, cutoff).items()):
        for row in _with_capital(history):
            by_day[row["date"]].append(row)
    latest: dict[str, dict] = {}
    snapshots: dict[str, dict[str, list[dict]]] = defaultdict(dict)
    for day in sorted(by_day):
        latest.update({row["symbol"]: row for row in by_day[day]})
        for key in {row["underlying_key"] for row in by_day[day]}:
            snapshots[key][day] = [
                row if row["date"] == day else _carried_forward(row)
                for row in latest.values()
                if row["underlying_key"] == key and universe_valid(row, day)]
    return snapshots
