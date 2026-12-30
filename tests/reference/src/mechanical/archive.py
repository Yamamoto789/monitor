"""Session archives for observations captured live. No synthetic backfill."""

from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from data_sources.option_contracts import valid_chain
from data_sources.publication import normalize_utc
from market_calendar import calendar_override, is_us_session, last_completed_us_session
from market_types import DailyBar
from mechanical_flow_backtest import backtest_mechanical_scores
from pit_store import PITVersionedObservationStore, normalize_timestamp

ROOT = Path(__file__).resolve().parents[2] / "runtime" / "validation"
DATASETS = ("mechanical", "options", "occ_oi", "occ_volume")
NY = ZoneInfo("America/New_York")
FLOW_FIELDS = (
    "schema_version",
    "daily_price_sources",
    "current_mechanical_state",
    "cta",
    "momentum_rotation",
    "momentum",
    "momentum_errors",
    "warnings",
    "momentum_combined",
    "liquidity",
    "leverage_layers",
    "weights",
    "confidence",
    "status",
)
ETF_FIELDS = (
    "status",
    "as_of",
    "published_at",
    "target_underlying_key",
    "provider_type",
    "funds",
    "aum_usd",
    "current_day_estimated_rebalance",
    "rebalance_pressure_percentile",
)


def _positive(value: object) -> bool:
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0
    )


def _score(payload: dict) -> float:
    score = (payload.get("current_mechanical_state") or {}).get("score")
    if (
        isinstance(score, bool)
        or not isinstance(score, (float, int))
        or not math.isfinite(score)
        or not 0 <= score <= 100
    ):
        raise ValueError("No valid current mechanical score")
    return score


def _close(day: date) -> datetime:
    override = calendar_override("US_EQUITY", day)
    if not override["covered"]:
        raise ValueError(f"US session calendar does not cover {day.year}")
    return datetime.combine(day, time.fromisoformat(override["close"] or "16:00"), NY)


def capture(kind: str, payload: dict, received: datetime, root: Path = ROOT) -> dict:
    """Capture each source independently. A later retry cannot backdate a revision."""
    received = normalize_timestamp(received)
    day = last_completed_us_session(received)
    if kind == "mechanical":
        if (
            payload.get("symbol") != "SPX"
            or payload.get("as_of") != day.isoformat()
            or payload.get("stale_fallback")
            or payload.get("status") not in {"AVAILABLE", "DEGRADED"}
        ):
            raise ValueError("Expected a fresh SPX mechanical snapshot")
        _score(payload)
        observed = normalize_timestamp(payload["generated_at"])
        data = {key: payload.get(key) for key in FLOW_FIELDS}
        etf = payload.get("leveraged_etf") or {}
        for row in [etf, *(etf.get("funds") or [])]:
            if any(
                normalize_utc(row[key]) > received for key in ("available_at", "published_at") if row.get(key)
            ):
                raise ValueError("ETF data not yet available when captured")
        data["leveraged_etf"] = {key: etf.get(key) for key in ETF_FIELDS}
    elif kind in ("occ_oi", "occ_volume"):
        is_oi = kind == "occ_oi"
        session = payload.get("excluded_expirations_through" if is_oi else "session")
        source = "OCC Series Search" if is_oi else "OCC Volume Query"
        if (
            payload.get("symbol") != "SPX"
            or session != str(day)
            or payload.get("source") != source
            or not payload.get("series" if is_oi else "account_quantities")
        ):
            raise ValueError("Invalid OCC report or US session changed during download")
        # OI is indexed by collection session. The file does not identify its settlement date.
        observed = received
        data = payload
    elif kind == "options":
        observed = normalize_timestamp(payload["timestamp"])
        if (
            payload.get("symbol") != "SPX"
            or observed.astimezone(NY).date() != day
            or not valid_chain(payload)
            or (payload.get("source_metadata") or {}).get("timestamp_kind") == "export_header"
            or (payload.get("source_metadata") or {}).get("provider")
            not in {"Cboe delayed quotes", "Market Data"}
        ):
            raise ValueError("Expected a completed SPX quote chain")
        data = payload
    else:
        raise ValueError(f"Unknown dataset {kind}")
    if not _close(day) <= observed <= received:
        raise ValueError("Input is pre-close or dated after collection")
    store = PITVersionedObservationStore(root / kind / f"{day}.json")
    return store.append(
        {"dataset": kind, "entity": "SPX", "observation_date": day.isoformat(), "data": data},
        fetched_at=received,
    )


def _sessions(start: date, end: date) -> Iterator[date]:
    while start <= end:
        if is_us_session(start):
            yield start
        start += timedelta(days=1)


def _component_coverage(flow: dict, day: str) -> tuple[bool, bool]:
    rotation = flow.get("momentum_rotation") or {}
    etf = flow.get("leveraged_etf") or {}
    momentum = bool(rotation.get("securities") and rotation.get("as_of") == day)
    funds = bool(
        etf.get("status") == "AVAILABLE"
        and etf.get("funds")
        and etf.get("as_of") == day
        and all(
            fund.get("observation_date") == day
            and not fund.get("carried_forward")
            and not fund.get("stale")
            and _positive(fund.get("nav"))
            and _positive(fund.get("shares_outstanding"))
            for fund in etf["funds"]
        )
    )
    return momentum, funds


def _evaluate(signals: list[dict], prices: list[DailyBar], sessions: list[date]) -> dict:
    dates = [str(day) for day in sessions]
    session_dates = set(dates)
    bars = {bar["date"]: bar for bar in prices if bar["date"] in session_dates and bar["symbol"] == "SPY"}
    # A missing close must not silently stretch a 20-session outcome window.
    eligible = {day for i, day in enumerate(dates[:-20]) if all(d in bars for d in dates[i : i + 21])}
    evaluation = backtest_mechanical_scores(
        [row for row in signals if row["date"] in eligible], list(bars.values())
    )
    evaluation["scope"] = "Captured scores vs SPY from next close, excluding dealer gamma"
    return evaluation


def archived_row(kind: str, session: date, cutoff: datetime, root: Path = ROOT) -> dict | None:
    if kind not in DATASETS:
        raise ValueError("Unsupported validation dataset")
    store = PITVersionedObservationStore(root / kind / f"{session}.json")
    rows = store.query_as_of(cutoff, dataset=kind, entity="SPX", observation_date=str(session))
    return rows[0] if rows else None


def inspect_archive(cutoff: datetime, root: Path = ROOT, *, prices: list[DailyBar] | None = None) -> dict:
    """Freeze each session at its next close, the earliest permitted outcome baseline."""
    cutoff = normalize_timestamp(cutoff)
    last = last_completed_us_session(cutoff)
    days = sorted(
        {
            date.fromisoformat(path.stem)
            for kind in DATASETS
            for path in (root / kind).glob("????-??-??.json")
            if path.stem <= last.isoformat()
        }
    )
    counts = dict.fromkeys((*DATASETS, "momentum", "etf", "complete"), 0)
    missing: list[str] = []
    signals: list[dict] = []
    sessions = list(_sessions(days[0], last)) if days else []
    for day in sessions:
        baseline = day + timedelta(days=1)
        while not is_us_session(baseline):
            baseline += timedelta(days=1)
        deadline = _close(baseline)
        inputs: dict[str, dict] = {}
        for kind in DATASETS:
            row = archived_row(kind, day, min(deadline, cutoff), root)
            if row:
                inputs[kind] = row
                counts[kind] += 1
        if not inputs and not any(counts.values()):
            continue
        flow = inputs.get("mechanical", {}).get("data", {})
        momentum, funds = _component_coverage(flow, str(day))
        counts["momentum"] += int(momentum)
        counts["etf"] += int(funds)
        if "options" in inputs and momentum and funds:
            counts["complete"] += 1
        else:
            missing.append(str(day))
        if flow and deadline <= cutoff:
            signals.append(
                {
                    "date": str(baseline),
                    "score": _score(flow),
                    "available_at": inputs["mechanical"]["fetched_at"],
                }
            )
    status = "PARTIAL" if missing else "CAPTURED"
    if not any(counts.values()):
        status = "EMPTY"
    result: dict = {
        "as_of": cutoff.isoformat(),
        "through_session": str(last),
        "coverage": counts,
        "incomplete_sessions": missing,
        "status": status,
    }
    if prices is not None:
        result["evaluation"] = _evaluate(signals, prices, sessions)
    return result
