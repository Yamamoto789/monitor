"""Point-in-time earnings event options analytics without pseudo-probabilities."""

from __future__ import annotations

from typing import Any
from datetime import date, datetime, timezone


def _dt(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("earnings timestamps must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def _mid(contract: dict) -> float | None:
    bid, ask = contract.get("bid"), contract.get("ask")
    if isinstance(bid, (int, float)) and isinstance(ask, (int, float)) and 0 <= bid <= ask:
        return (bid + ask) / 2
    mark = contract.get("mark")
    return float(mark) if isinstance(mark, (int, float)) and mark >= 0 else None


def compute_earnings_intelligence(snapshot: dict) -> dict:
    event = snapshot.get("earnings_event")
    if not event:
        return {
            "engine_version": "EARNINGS_V0",
            "implementation_status": "PROVIDER_REQUIRED",
            "status": "UNAVAILABLE",
            "reason": "earnings event provider unavailable",
            "consensus": {"status": "UNAVAILABLE"},
            "historical_report": {"status": "UNAVAILABLE", "events": []},
        }
    as_of = _dt(snapshot["as_of"])
    try:
        available = _dt(event.get("available_at") or event.get("fetched_at") or snapshot["as_of"])
    except (TypeError, ValueError):
        available = as_of
    if available > as_of:
        return {"engine_version": "EARNINGS_V0", "implementation_status": "PROVIDER_REQUIRED",
                "status": "UNAVAILABLE", "reason": "event was not available at analysis cutoff"}
    event_time_value = event.get("earnings_timestamp") or event.get("timestamp")
    event_date = date.fromisoformat(str(event.get("event_date") or event.get("date") or event_time_value)[:10])
    if event_time_value:
        event_time = _dt(event_time_value)
        # Listed US equity options cease regular trading at 16:00 ET on expiry;
        # an AMC event on expiry Friday therefore belongs to the next expiry.
        from zoneinfo import ZoneInfo
        event_local = event_time.astimezone(ZoneInfo("America/New_York"))
        expiry_is_eligible = lambda expiration: (
            date.fromisoformat(str(expiration)[:10]) > event_local.date()
            or (date.fromisoformat(str(expiration)[:10]) == event_local.date()
                and (event_local.hour, event_local.minute) < (16, 0))
        )
    else:
        expiry_is_eligible = lambda expiration: date.fromisoformat(str(expiration)[:10]) >= event_date
    expirations = sorted({contract["expiration"] for contract in snapshot.get("contracts", [])
                          if expiry_is_eligible(contract["expiration"])})
    event_expiry = expirations[0] if expirations else None
    event_contracts = [contract for contract in snapshot.get("contracts", [])
                       if contract["expiration"] == event_expiry]
    spot = float(snapshot["spot"])
    strikes = sorted({float(contract["strike"]) for contract in event_contracts})
    atm_strike = min(strikes, key=lambda strike: abs(strike - spot)) if strikes else None
    call = next((contract for contract in event_contracts
                 if float(contract["strike"]) == atm_strike and contract["type"] == "call"), None)
    put = next((contract for contract in event_contracts
                if float(contract["strike"]) == atm_strike and contract["type"] == "put"), None)
    call_mid, put_mid = _mid(call or {}), _mid(put or {})
    straddle = call_mid + put_mid if call_mid is not None and put_mid is not None else None
    implied_move = straddle / spot if straddle is not None and spot else None
    event_oi = sum(float(contract.get("open_interest") or 0) for contract in event_contracts)

    consensus = snapshot.get("consensus")
    if consensus and isinstance(consensus.get("revisions"), list):
        eligible_revisions = []
        for revision in consensus["revisions"]:
            try:
                if _dt(revision.get("available_at") or revision["fetched_at"]) <= as_of:
                    eligible_revisions.append(revision)
            except (KeyError, TypeError, ValueError):
                continue
        consensus = max(eligible_revisions, key=lambda row: _dt(row.get("available_at") or row["fetched_at"])) if eligible_revisions else None
    consensus_block = {"status": "UNAVAILABLE", "reason": "consensus provider unavailable"}
    if consensus:
        try:
            consensus_available = _dt(consensus.get("available_at") or consensus.get("fetched_at") or snapshot["as_of"])
            if consensus_available <= as_of:
                consensus_block = {"status": "AVAILABLE", "data": consensus}
        except (TypeError, ValueError):
            pass

    guidance = event.get("guidance")
    guidance_block = {"status": "UNAVAILABLE", "reason": "guidance not yet available or not supplied"}
    if guidance:
        try:
            guidance_known = _dt(guidance.get("available_at") or guidance.get("fetched_at") or snapshot["as_of"])
            if guidance_known <= as_of:
                guidance_block = {"status": "AVAILABLE", "data": guidance}
        except (TypeError, ValueError):
            pass

    history = []
    for record in snapshot.get("earnings_history", []):
        try:
            record_available = _dt(record.get("available_at") or record["as_of"])
            if record_available <= as_of:
                history.append(record)
        except (KeyError, TypeError, ValueError):
            continue
    history.sort(key=lambda record: str(record.get("event_date", "")))
    moves = [abs(float(record["realized_move"])) for record in history
             if isinstance(record.get("realized_move"), (int, float))]
    return {
        "engine_version": "EARNINGS_V0",
        "implementation_status": "PARTIAL",
        "status": "AVAILABLE" if event_expiry else "PARTIAL",
        "event": event,
        "event_expiry": event_expiry,
        "event_expiry_selection": "first listed expiration on or after event date",
        "atm_strike": atm_strike,
        "event_straddle": {
            "premium_usd": straddle,
            "unsigned_implied_move_pct": implied_move * 100 if implied_move is not None else None,
            "direction": None,
            "definition": "ATM call mid + ATM put mid divided by spot; magnitude only",
        },
        "event_open_interest": event_oi,
        "consensus": consensus_block,
        "guidance": guidance_block,
        "historical_report": {
            "status": "AVAILABLE" if history else "INSUFFICIENT_HISTORY",
            "event_count": len(history),
            "events": history,
            "median_absolute_realized_move_pct": sorted(moves)[len(moves) // 2] * 100 if moves else None,
            "probability_estimate": None,
        },
        "models": {
            "direction_model": {"status": "UNAVAILABLE", "probability": None},
            "magnitude_model": {"status": "DESCRIPTIVE_ONLY", "event_implied_move_pct": implied_move * 100 if implied_move is not None else None},
            "strategy_ev_model": {"status": "UNAVAILABLE", "expected_value": None},
        },
        "capabilities": {
            "event_rr25": "NOT_IMPLEMENTED",
            "peer_confirmation": "PROVIDER_REQUIRED",
            "historical_implied_vs_realized": "PARTIAL" if history else "PROVIDER_REQUIRED",
            "consensus_revisions": consensus_block["status"],
            "direction_probability": "NOT_IMPLEMENTED",
        },
        "interpretation_limit": "The straddle implies magnitude, not direction or probability; history is descriptive and point-in-time filtered.",
    }
