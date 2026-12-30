"""Shared point-in-time input contract for every options analytics module.

The snapshot is deliberately provider-neutral.  Adapters may fetch however they
need to, but analytics receive one normalized chain and explicit provenance.
"""

from __future__ import annotations

from typing import Any
from datetime import datetime, timezone
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

from trade_time import canonical_trade_time_iso


ROLE_NAMES = (
    "chain", "quotes", "trades", "underlying", "open_interest", "daily_oi",
    "open_close", "corporate_actions", "earnings_calendar", "event",
    "consensus", "peer",
)

LIVE_DESCRIPTIVE = "LIVE_DESCRIPTIVE"
STRICT_RESEARCH_PIT = "STRICT_RESEARCH_PIT"
PIT_MODES = {LIVE_DESCRIPTIVE, STRICT_RESEARCH_PIT}


def _aware_iso(value: Any, source_timezone: str | None = None) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        # Milliseconds are the common options-tape convention.
        seconds = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if not source_timezone:
            raise ValueError("timezone-naive source timestamp requires source_timezone")
        parsed = parsed.replace(tzinfo=ZoneInfo(source_timezone))
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _required_timestamp(value: Any, source_timezone: str | None) -> str:
    timestamp = _aware_iso(value, source_timezone)
    if timestamp is None:
        raise ValueError("Snapshot timestamp is required")
    return timestamp


def provider_roles(raw: dict | None) -> dict:
    raw = raw or {}
    roles = {}
    for role in ROLE_NAMES:
        item = raw.get(role)
        if isinstance(item, str):
            item = {"provider": item, "status": "AVAILABLE"}
        roles[role] = {**(item or {}),
            "provider": (item or {}).get("provider"),
            "status": (item or {}).get("status", "UNAVAILABLE"),
            "mode": (item or {}).get("mode"),
        }
    return roles


def _known_by_cutoff(record: dict, cutoff_dt: datetime,
                     source_timezone: str | None) -> bool:
    """Reception/publication timestamps are knowledge-time constraints."""
    for field in ("published_at", "available_at", "fetched_at"):
        value = record.get(field)
        if value and datetime.fromisoformat(
                _required_timestamp(value, source_timezone).replace("Z", "+00:00")) > cutoff_dt:
            return False
    return True


def _economic_time(record: dict, fields: tuple[str, ...],
                   source_timezone: str | None) -> str | None:
    value = next((record.get(field) for field in fields if record.get(field) not in (None, "")), None)
    return _aware_iso(value, source_timezone) if value is not None else None


def _pit_eligible_records(records: list, cutoff: str, source_timezone: str | None,
                          *, economic_fields: tuple[str, ...] = ("as_of", "timestamp"),
                          require_economic_time: bool = False) -> list:
    cutoff_dt = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    eligible = []
    for record in records:
        try:
            if not _known_by_cutoff(record, cutoff_dt, source_timezone):
                continue
            observed = _economic_time(record, economic_fields, source_timezone)
            if require_economic_time and observed is None:
                continue
            if observed and datetime.fromisoformat(observed.replace("Z", "+00:00")) > cutoff_dt:
                continue
        except (TypeError, ValueError):
            continue
        eligible.append(record)
    return eligible


def canonical_trade_time(record: dict, source_timezone: str | None = None) -> str | None:
    """Return the sole trade-time representation used by PIT and enrichment."""
    return canonical_trade_time_iso(record, source_timezone)


def _oi_available_at(record: dict) -> object | None:
    return record.get("open_interest_available_at") or record.get("oi_available_at")


def _sanitize_oi_record(record: dict, cutoff_dt: datetime, source_timezone: str | None,
                        strict: bool) -> dict | None:
    """Apply OI knowledge-time rules to a contract or direct OI observation."""
    output = dict(record)
    known = _oi_available_at(output)
    try:
        if known and datetime.fromisoformat(
                _required_timestamp(known, source_timezone).replace("Z", "+00:00")) > cutoff_dt:
            output["open_interest"] = None
            output["oi_pit_status"] = "NOT_YET_AVAILABLE"
        elif output.get("open_interest") is not None:
            output["oi_pit_status"] = "PIT_VERIFIED" if known else "PIT_AVAILABILITY_UNVERIFIED"
            if strict and not known:
                output["open_interest"] = None
                output["oi_pit_exclusion_reason"] = "PIT_AVAILABILITY_UNVERIFIED"
    except (TypeError, ValueError):
        return None
    return output


def _eligible_oi_history(records: list[dict], cutoff: str, source_timezone: str | None,
                         strict: bool) -> list[dict]:
    """PIT-filter historical snapshots and their nested OI observations."""
    cutoff_dt = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    eligible = _pit_eligible_records(records, cutoff, source_timezone)
    output = []
    for source in eligible:
        item = dict(source)
        nested_key = "contracts" if isinstance(item.get("contracts"), list) else (
            "options" if isinstance(item.get("options"), list) else None)
        if nested_key:
            nested = []
            for row in item[nested_key]:
                candidate = dict(row)
                parent_known = _oi_available_at(item)
                if parent_known and not _oi_available_at(candidate):
                    candidate["oi_available_at"] = parent_known
                sanitized = _sanitize_oi_record(candidate, cutoff_dt, source_timezone, strict)
                if sanitized is not None:
                    nested.append(sanitized)
            item[nested_key] = nested
            if strict and not any(row.get("open_interest") is not None for row in nested):
                item["oi_pit_status"] = "PIT_AVAILABILITY_UNVERIFIED"
        else:
            sanitized = _sanitize_oi_record(item, cutoff_dt, source_timezone, strict)
            if sanitized is None:
                continue
            item = sanitized
            if strict and item.get("open_interest") is None:
                continue
        output.append(item)
    return output


def _eligible_trades(records: list[dict], cutoff: str,
                     source_timezone: str | None) -> list[dict]:
    return _pit_eligible_records(
        records, cutoff, source_timezone,
        economic_fields=("trade_timestamp_utc", "trade_timestamp", "timestamp"),
        require_economic_time=True,
    )


def _eligible_open_close(records: list[dict], cutoff: str,
                         source_timezone: str | None) -> list[dict]:
    return _pit_eligible_records(
        records, cutoff, source_timezone,
        economic_fields=("economic_timestamp", "observation_timestamp", "as_of", "timestamp"),
        require_economic_time=True,
    )


def _eligible_benchmarks(records: list[dict], cutoff: str,
                         source_timezone: str | None) -> list[dict]:
    return _pit_eligible_records(
        records, cutoff, source_timezone,
        economic_fields=("benchmark_as_of", "as_of", "timestamp"),
        require_economic_time=True,
    )


def _eligible_scheduled_events(records: list[dict], cutoff: str,
                               source_timezone: str | None) -> list[dict]:
    """Future event time is valid; only when the schedule became known matters."""
    cutoff_dt = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    eligible = []
    for source in records:
        record = dict(source)
        try:
            known = record.get("published_at") or record.get("available_at") or record.get("fetched_at")
            if known and datetime.fromisoformat(
                    _required_timestamp(known, source_timezone).replace("Z", "+00:00")) > cutoff_dt:
                continue
        except (TypeError, ValueError):
            continue
        record["pit_status"] = ("PIT_VERIFIED" if known else
                                "PIT_AVAILABILITY_UNVERIFIED")
        eligible.append(record)
    return eligible


def _canonical_contract(option: dict, symbol: str, market: str) -> tuple[dict | None, str | None]:
    try:
        expiration = str(option["expiration"])
        strike = float(option["strike"])
        option_type = str(option["type"]).lower()
    except (KeyError, TypeError, ValueError):
        return None, "invalid_identity"
    if strike <= 0 or option_type not in {"call", "put"}:
        return None, "invalid_identity"

    adjusted = bool(option.get("adjusted") or option.get("is_adjusted")
                    or option.get("adjustment_id") or option.get("deliverable_id"))
    supplied_multiplier = option.get("multiplier", option.get("contract_multiplier"))
    if adjusted and supplied_multiplier is None:
        return None, "adjusted_contract_missing_multiplier"
    if adjusted and (option.get("multiplier_reliable") is False
                     or option.get("adjusted_contract_reliable") is False):
        return None, "adjusted_contract_unreliable_multiplier"
    if supplied_multiplier is None and market == "US_EQUITY":
        multiplier = 100.0
        multiplier_source = "US_STANDARD_CONTRACT_CONVENTION"
    elif supplied_multiplier is None:
        return None, "missing_multiplier"
    else:
        multiplier = supplied_multiplier
        multiplier_source = (option.get("multiplier_source") or
                             ("PROVIDER_NORMALIZED" if adjusted else "PROVIDER_OR_CHAIN"))
    try:
        multiplier = float(multiplier)
    except (TypeError, ValueError):
        return None, "invalid_multiplier"
    if multiplier <= 0:
        return None, "invalid_multiplier"
    adjustment_id = option.get("adjustment_id") or option.get("deliverable_id")
    if adjusted and not adjustment_id:
        return None, "adjusted_contract_missing_deliverable"

    contract = dict(option)
    contract.update({
        "underlying": symbol,
        "market": market,
        "expiration": expiration,
        "strike": strike,
        "type": option_type,
        "multiplier": multiplier,
        "multiplier_source": multiplier_source,
        "multiplier_verified": True,
        "adjusted": adjusted,
        "adjusted_contract_reliable": True if adjusted else None,
        "adjustment_id": adjustment_id,
    })
    identity = [symbol, expiration, strike, option_type, multiplier, adjustment_id]
    if symbol == "SPX" and contract.get("root") in ("SPX", "SPXW"):
        identity.append(contract["root"])
    contract["contract_id"] = sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:24]
    return contract, None


def _contract_key(row: dict, symbol: str) -> tuple | None:
    try:
        option_type = str(row.get("type") or row.get("option_type") or row.get("right")).lower()
        option_type = {"c": "call", "p": "put"}.get(option_type, option_type)
        return (str(row.get("underlying") or row.get("symbol") or symbol).upper(),
                str(row["expiration"])[:10], float(row["strike"]), option_type,
                row.get("adjustment_id") or row.get("deliverable_id"))
    except (KeyError, TypeError, ValueError):
        return None


def _row_time(row: dict, fallback: str, source_timezone: str | None) -> str | None:
    value = (row.get("greeks_as_of") or row.get("greeks_timestamp") or
             row.get("quote_as_of") or row.get("timestamp") or fallback)
    try:
        return _aware_iso(value, source_timezone)
    except (TypeError, ValueError):
        return None


def _trade_time(trade: dict, source_timezone: str | None) -> str | None:
    try:
        return canonical_trade_time(trade, source_timezone)
    except (TypeError, ValueError):
        return None


def _enrich_trades(trades: list[dict], contracts: list[dict], symbol: str,
                   chain_as_of: str, source_timezone: str | None,
                   maximum_greek_age_seconds: float) -> tuple[list[dict], dict]:
    observations: dict[tuple, list[tuple[datetime, dict]]] = {}
    for contract in contracts:
        key = _contract_key(contract, symbol)
        observed_at = _row_time(contract, chain_as_of, source_timezone)
        if key and observed_at:
            observations.setdefault(key, []).append(
                (datetime.fromisoformat(observed_at.replace("Z", "+00:00")), contract))
    for rows in observations.values():
        rows.sort(key=lambda item: item[0])
    diagnostics: dict = {
        "trade_count": len(trades), "matched_contract_count": 0,
        "greek_enriched_trade_count": 0, "future_greek_rejected_count": 0,
        "stale_greek_rejected_count": 0, "standard_contract_count": 0,
        "adjusted_contract_count": 0, "missing_multiplier_count": 0,
        "maximum_trade_greek_age_seconds": maximum_greek_age_seconds,
    }
    output = []
    for source in trades:
        trade = dict(source)
        traded_at = _trade_time(trade, source_timezone)
        traded_dt = datetime.fromisoformat(traded_at.replace("Z", "+00:00")) if traded_at else None
        key = _contract_key(trade, symbol)
        candidates = observations.get(key, []) if key else []
        valid = [item for item in candidates if traded_dt and item[0] <= traded_dt]
        future = [item for item in candidates if traded_dt and item[0] > traded_dt]
        if future and not valid:
            diagnostics["future_greek_rejected_count"] += 1
        match_time, match = valid[-1] if valid else (None, None)
        if match:
            diagnostics["matched_contract_count"] += 1
        adjusted = bool(trade.get("adjusted") or trade.get("is_adjusted") or
                        (match or {}).get("adjusted"))
        diagnostics["adjusted_contract_count" if adjusted else "standard_contract_count"] += 1
        multiplier = trade.get("multiplier", trade.get("contract_multiplier"))
        multiplier_source = trade.get("multiplier_source")
        if multiplier is None and match:
            multiplier = match.get("multiplier")
            multiplier_source = match.get("multiplier_source") or "CHAIN_SNAPSHOT"
        if multiplier is None and not adjusted:
            multiplier, multiplier_source = 100, "US_STANDARD_CONTRACT_CONVENTION"
        try:
            multiplier = float(multiplier) if multiplier is not None else None
            if multiplier is not None and multiplier <= 0:
                multiplier = None
        except (TypeError, ValueError):
            multiplier = None
        if adjusted and (multiplier is None or not match and trade.get("multiplier") is None
                         and trade.get("contract_multiplier") is None):
            multiplier = None
        if multiplier is None:
            diagnostics["missing_multiplier_count"] += 1
            trade.update({"multiplier": None, "multiplier_verified": False,
                          "notional_status": "UNAVAILABLE",
                          "notional_reason": "UNKNOWN_CONTRACT_MULTIPLIER"})
        else:
            trade.update({"multiplier": multiplier, "multiplier_source": multiplier_source,
                          "multiplier_verified": True, "notional_status": "AVAILABLE"})
        age = (traded_dt - match_time).total_seconds() if traded_dt and match_time else None
        stale = age is not None and age > maximum_greek_age_seconds
        if stale:
            diagnostics["stale_greek_rejected_count"] += 1
        enriched_any = False
        for name, aliases in {
            "delta": ("delta",), "gamma": ("gamma",), "vega": ("vega",),
            "iv": ("iv", "implied_vol"),
        }.items():
            direct = (trade.get("greeks") or {}).get(name, trade.get(name))
            if isinstance(direct, (int, float)):
                trade[f"{name}_source"] = trade.get(f"{name}_source") or "TRADE_PROVIDER"
                trade[f"{name}_as_of"] = traded_at
                trade[f"{name}_age_seconds"] = 0.0
                trade[f"{name}_quality"] = "EXACT_TRADE_TIME"
                continue
            value = None
            if match and not stale:
                for alias in aliases:
                    value = (match.get("greeks") or {}).get(alias, match.get(alias))
                    if isinstance(value, (int, float)):
                        break
            if isinstance(value, (int, float)) and match_time is not None:
                trade[name] = value
                trade[f"{name}_source"] = "CHAIN_SNAPSHOT"
                trade[f"{name}_as_of"] = match_time.isoformat().replace("+00:00", "Z")
                trade[f"{name}_age_seconds"] = age
                trade[f"{name}_quality"] = "SNAPSHOT_APPROXIMATION"
                enriched_any = True
            elif match and stale:
                trade[f"{name}_quality"] = "STALE_SNAPSHOT_EXCLUDED"
                trade[f"{name}_age_seconds"] = age
        if match and trade.get("underlying_price") is None:
            trade["underlying_price"] = match.get("underlying_price") or match.get("spot")
        if match and trade.get("vega_unit") is None:
            trade["vega_unit"] = match.get("vega_unit")
        if enriched_any and match_time is not None:
            diagnostics["greek_enriched_trade_count"] += 1
            trade["greeks_source"] = "CHAIN_SNAPSHOT"
            trade["greeks_as_of"] = match_time.isoformat().replace("+00:00", "Z")
            trade["greeks_age_seconds"] = age
            trade["greeks_quality"] = "SNAPSHOT_APPROXIMATION"
        elif any(isinstance((trade.get("greeks") or {}).get(name, trade.get(name)), (int, float))
                 for name in ("delta", "gamma", "vega", "iv")):
            trade["greeks_source"] = trade.get("greeks_source") or "TRADE_PROVIDER"
            trade["greeks_as_of"] = trade.get("greeks_as_of") or traded_at
            trade["greeks_age_seconds"] = 0.0
            trade["greeks_quality"] = trade.get("greeks_quality") or "EXACT_TRADE_TIME"
        output.append(trade)
    eligible_multiplier = len(trades) - diagnostics["missing_multiplier_count"]
    diagnostics["multiplier_coverage"] = eligible_multiplier / len(trades) if trades else None
    return output, diagnostics


def build_options_analytics_snapshot(normalized: dict, raw: dict | None = None, *,
                                     maximum_trade_greek_age_seconds: float = 300,
                                     pit_mode: str = LIVE_DESCRIPTIVE) -> dict:
    """Build the only input object consumed by the new options engines."""
    raw = raw or {}
    pit_mode = str(raw.get("pit_mode") or pit_mode).upper()
    if pit_mode not in PIT_MODES:
        raise ValueError(f"unsupported PIT mode: {pit_mode}")
    symbol = normalized["symbol"]
    market = normalized.get("market", "US_EQUITY")
    source_timezone = (raw.get("source_timezone")
                       or (raw.get("source_metadata") or {}).get("source_timezone")
                       or (raw.get("source_metadata") or {}).get("timezone"))
    as_of = _required_timestamp(normalized["timestamp"], source_timezone)
    fetched_at = _aware_iso(
        raw.get("fetched_at") or (raw.get("source_metadata") or {}).get("fetched_at") or as_of,
        source_timezone,
    )

    cutoff_dt = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    contracts = []
    exclusions: dict = {}
    for original in normalized.get("options", []):
        option = dict(original)
        try:
            revision_known = option.get("fetched_at")
            if revision_known and datetime.fromisoformat(_required_timestamp(revision_known, source_timezone).replace("Z", "+00:00")) > cutoff_dt:
                exclusions["revision_after_cutoff"] = exclusions.get("revision_after_cutoff", 0) + 1
                continue
            sanitized = _sanitize_oi_record(
                option, cutoff_dt, source_timezone, pit_mode == STRICT_RESEARCH_PIT)
            if sanitized is None:
                raise ValueError("invalid OI availability timestamp")
        except (TypeError, ValueError):
            exclusions["invalid_contract_timestamp"] = exclusions.get("invalid_contract_timestamp", 0) + 1
            continue
        contract, reason = _canonical_contract(sanitized, symbol, market)
        if contract is None:
            exclusions[reason] = exclusions.get(reason, 0) + 1
        else:
            contracts.append(contract)

    trades = _eligible_trades(
        list(raw.get("trades") or raw.get("enriched_trades") or []), as_of, source_timezone)
    trades, trade_enrichment = _enrich_trades(
        trades, contracts, symbol, as_of, source_timezone,
        float(maximum_trade_greek_age_seconds))
    open_close = _eligible_open_close(list(raw.get("open_close") or []), as_of, source_timezone)
    if open_close:
        mode = "DIRECTIONAL_OPEN_CLOSE_MODE"
    elif trades:
        mode = "TRADE_LEVEL_INFERRED_MODE"
    elif contracts:
        mode = "PUBLIC_ACTIVITY_MODE"
    else:
        mode = "UNAVAILABLE"
    roles = provider_roles(raw.get("provider_roles"))
    default_provider = raw.get("source") or (raw.get("source_metadata") or {}).get("provider")
    if roles["chain"]["status"] == "UNAVAILABLE" and normalized.get("options"):
        roles["chain"] = {"provider": default_provider, "status": "AVAILABLE", "mode": "SNAPSHOT"}
    if roles["underlying"]["status"] == "UNAVAILABLE" and normalized.get("underlying_price") is not None:
        roles["underlying"] = {"provider": default_provider, "status": "AVAILABLE", "mode": "SNAPSHOT"}
    if roles["quotes"]["status"] == "UNAVAILABLE" and any(
            option.get("bid") is not None and option.get("ask") is not None for option in normalized.get("options", [])):
        roles["quotes"] = {"provider": default_provider, "status": "AVAILABLE", "mode": "CHAIN_NBBO"}
    verified_oi = any(option.get("open_interest") is not None and
                      option.get("oi_pit_status") == "PIT_VERIFIED" for option in contracts)
    unverified_oi = any(option.get("oi_pit_status") == "PIT_AVAILABILITY_UNVERIFIED"
                        for option in contracts)
    if roles["open_interest"]["status"] == "UNAVAILABLE" and verified_oi:
        roles["open_interest"] = {"provider": default_provider, "status": "AVAILABLE", "mode": "PROVIDER_OBSERVATION"}
    elif pit_mode == STRICT_RESEARCH_PIT and unverified_oi:
        roles["open_interest"] = {"provider": default_provider,
                                  "status": "PIT_AVAILABILITY_UNVERIFIED",
                                  "mode": "STRICT_RESEARCH_EXCLUDED"}
    elif roles["open_interest"]["status"] == "UNAVAILABLE" and unverified_oi:
        roles["open_interest"] = {"provider": default_provider, "status": "PARTIAL",
                                  "mode": "LIVE_UNVERIFIED_OBSERVATION"}
    if roles["daily_oi"]["status"] == "UNAVAILABLE":
        roles["daily_oi"] = dict(roles["open_interest"])
    if roles["trades"]["status"] == "UNAVAILABLE" and trades:
        roles["trades"] = {"provider": trades[0].get("provider") or default_provider,
                            "status": "AVAILABLE", "mode": "TRADE_TAPE"}
    if roles["open_close"]["status"] == "UNAVAILABLE" and open_close:
        roles["open_close"] = {"provider": open_close[0].get("provider") or default_provider,
                                "status": "AVAILABLE", "mode": "DIRECTIONAL"}
    if raw.get("earnings_event") and roles["earnings_calendar"]["status"] == "UNAVAILABLE":
        roles["earnings_calendar"] = {
            "provider": raw["earnings_event"].get("provider"),
            "status": "AVAILABLE", "mode": "SCHEDULED_EVENT"}
    if roles["event"]["status"] == "UNAVAILABLE":
        roles["event"] = dict(roles["earnings_calendar"])
    if raw.get("consensus") and roles["consensus"]["status"] == "UNAVAILABLE":
        roles["consensus"] = {"provider": raw["consensus"].get("provider"),
                              "status": "AVAILABLE", "mode": "CONSENSUS"}
    source_metadata = raw.get("source_metadata") or {}
    chain_received = source_metadata.get("received_at_utc") or source_metadata.get("fetched_at") or fetched_at
    chain_source_as_of = source_metadata.get("source_timestamp_utc") or as_of
    timestamps = [trade.get("trade_timestamp_utc") or _trade_time(trade, source_timezone)
                   for trade in trades]
    trade_times = [value for value in timestamps if value]
    open_close_times = []
    for row in open_close:
        try:
            value = _aware_iso(row.get("timestamp") or row.get("as_of"), source_timezone)
            if value:
                open_close_times.append(value)
        except (TypeError, ValueError):
            continue
    inferred_role_timing = {
        "chain": {"as_of": chain_source_as_of, "received_at_utc": chain_received,
                  "fetched_at": chain_received,
                  "observed_latency_seconds": source_metadata.get("observed_latency_seconds")},
        "quotes": {"as_of": chain_source_as_of, "received_at_utc": chain_received,
                   "fetched_at": chain_received,
                   "observed_latency_seconds": source_metadata.get("observed_latency_seconds")},
        "trades": {
            "as_of": max(trade_times, default=None),
            "received_at_utc": max((trade["received_at_utc"] for trade in trades
                                    if trade.get("received_at_utc")), default=None),
            "fetched_at": max((trade["received_at_utc"] for trade in trades
                               if trade.get("received_at_utc")), default=None),
            "observed_latency_seconds": max((trade["observed_latency_seconds"] for trade in trades
                                             if isinstance(trade.get("observed_latency_seconds"), (int, float))),
                                            default=None),
        },
        "open_interest": {
            "observation_date": max((str(row.get("oi_observation_date") or
                                         row.get("open_interest_observation_date"))
                                    for row in contracts if row.get("oi_observation_date") or
                                    row.get("open_interest_observation_date")), default=None),
            "available_at": max((str(row.get("oi_available_at") or row.get("open_interest_available_at"))
                                 for row in contracts if row.get("oi_available_at") or
                                 row.get("open_interest_available_at")), default=None),
            "fetched_at": max((str(row.get("fetched_at")) for row in contracts if row.get("fetched_at")),
                              default=None),
        },
        "open_close": {
            "as_of": max(open_close_times, default=None),
            "available_at": max((str(row.get("available_at")) for row in open_close
                                 if row.get("available_at")), default=None),
            "fetched_at": max((str(row.get("fetched_at")) for row in open_close
                               if row.get("fetched_at")), default=None),
        },
    }
    component_freshness = {}
    for role, details in roles.items():
        supplied = {key: value for key, value in details.items()
                    if key not in {"provider", "status", "mode"} and value is not None}
        timing = {**inferred_role_timing.get(role, {}), **supplied}
        component_freshness[role] = {
            "status": details["status"], "provider": details["provider"], **timing,
        }

    return {
        "schema_version": "options-analytics-snapshot/1.0",
        "symbol": symbol,
        "market": market,
        "market_params_used": dict(normalized.get("market_params_used") or {}),
        "spot": normalized["underlying_price"],
        "as_of": as_of,
        "fetched_at": fetched_at,
        "source_timezone": source_timezone or "UTC",
        "timestamp_provenance": {
            "market_data_as_of": as_of,
            "fetched_at": fetched_at,
            "chain_timestamp_source": "normalized.timestamp",
            "timezone_normalized_to": "UTC",
        },
        "provider_roles": roles,
        "component_freshness": component_freshness,
        "data_mode": mode,
        "pit_mode": pit_mode,
        "directional_scope": dict(raw.get("directional_scope") or raw.get("open_close_metadata") or {}),
        "contracts": contracts,
        "trades": trades,
        "open_close": open_close,
        "oi_history": _eligible_oi_history(
            list(raw.get("oi_history") or []), as_of, source_timezone,
            pit_mode == STRICT_RESEARCH_PIT),
        "historical_options": _eligible_oi_history(
            list(raw.get("historical_options") or []), as_of, source_timezone,
            pit_mode == STRICT_RESEARCH_PIT),
        "historical_directional": _pit_eligible_records(list(raw.get("historical_directional") or []), as_of, source_timezone),
        "earnings_event": next(iter(_eligible_scheduled_events(
            [raw["earnings_event"]], as_of, source_timezone)), None)
        if raw.get("earnings_event") else None,
        "earnings_history": _pit_eligible_records(list(raw.get("earnings_history") or []), as_of, source_timezone),
        "consensus": (_pit_eligible_records([raw["consensus"]], as_of, source_timezone) or [None])[0] if raw.get("consensus") else None,
        "benchmark_snapshots": _eligible_benchmarks(
            list(raw.get("benchmark_snapshots") or []), as_of, source_timezone),
        "underlying_history": _pit_eligible_records(list(raw.get("underlying_history") or []), as_of, source_timezone),
        "current_return": raw.get("current_return"),
        "price_momentum_regime": raw.get("price_momentum_regime"),
        "research_peers": list(raw.get("research_peers") or []),
        "research_history": _pit_eligible_records(
            list(raw.get("research_history") or []), as_of, source_timezone),
        "coverage": {
            "input_contract_count": len(normalized.get("options", [])),
            "eligible_contract_count": len(contracts),
            "excluded_contract_count": sum(exclusions.values()),
            "exclusions": exclusions,
            "trade_count": len(trades),
            "trade_enrichment": trade_enrichment,
        },
    }
