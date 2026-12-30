"""Leakage-resistant feature/outcome records and same-time anomaly scoring."""

from __future__ import annotations

from typing import Any
from pathlib import Path
from datetime import datetime, timezone
import math
from zoneinfo import ZoneInfo

from pit_store import PITVersionedObservationStore


class OptionsPITEpisodeStore(PITVersionedObservationStore):
    """Persist immutable options/price regime observations for lead-day studies.

    A row is a PIT observation, not a retroactive label.  Callers may append a
    row after each verified snapshot and query it with the later cutoff used by
    the analysis.  The default in-memory mode keeps pure/unit-test callers from
    writing to the checkout.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(path, identity_fields=("instrument_id", "episode_as_of"))

    def append_episode(self, episode: dict, fetched_at: str | None = None) -> dict:
        payload = dict(episode)
        if payload.get("episode_as_of") in (None, ""):
            payload["episode_as_of"] = payload.get("as_of")
        if payload.get("instrument_id") in (None, ""):
            market = payload.get("market")
            symbol = payload.get("symbol")
            if market and symbol:
                payload["instrument_id"] = f"{market}:{symbol}"
        payload.setdefault("schema_version", "options-pit-episode/1.0")
        return self.append(payload, fetched_at=fetched_at or payload.get("available_at")
                           or payload.get("episode_as_of"))

    def query_episodes_as_of(self, cutoff: str, instrument_id: str | None = None) -> list[dict]:
        filters = {"instrument_id": instrument_id} if instrument_id else {}
        return self.query_as_of(cutoff, **filters)

    def append_observation(self, snapshot: dict, analytics: dict,
                           fetched_at: str | None = None) -> dict:
        """Capture one current snapshot with explicit transition markers."""
        instrument_id = snapshot.get("instrument_id") or (
            f"{snapshot.get('market')}:{snapshot.get('symbol')}"
            if snapshot.get("market") and snapshot.get("symbol") else None)
        as_of = snapshot.get("as_of") or snapshot.get("timestamp")
        if not instrument_id or not as_of:
            raise ValueError("options PIT episode requires instrument_id and as_of")
        # Exclude the same instant on retries, later sessions and revisions learned later.
        observed = _dt(as_of)
        history = self.query_as_of(observed, instrument_id=instrument_id)
        earlier = (row for row in history if _dt(row["episode_as_of"]) < observed)
        previous = max(earlier, key=lambda row: _dt(row["episode_as_of"]), default=None)
        forward = analytics.get("forward_options") or analytics
        options_regime = forward.get("regime")
        price_regime = (snapshot.get("price_momentum_regime")
                        or (snapshot.get("price_momentum") or {}).get("regime"))
        options_changed = previous is None or options_regime != previous.get("options_regime")
        price_changed = previous is None or price_regime != previous.get("price_momentum_regime")
        event_date = _dt(as_of).date().isoformat()
        return self.append_episode({
            "instrument_id": instrument_id,
            "episode_as_of": as_of,
            "available_at": fetched_at or snapshot.get("fetched_at") or as_of,
            "symbol": snapshot.get("symbol"), "market": snapshot.get("market"),
            "options_regime": options_regime,
            "price_momentum_regime": price_regime,
            "options_transition": bool(options_changed),
            "price_transition": bool(price_changed),
            "options_transition_date": event_date if options_changed else None,
            "price_transition_date": event_date if price_changed else None,
        }, fetched_at=fetched_at or snapshot.get("fetched_at") or as_of)


# Short alias for callers that prefer the generic PIT terminology.
OptionsLeadDaysStore = OptionsPITEpisodeStore


def capture_options_episode(result: dict, store: OptionsPITEpisodeStore) -> dict:
    """Persist one completed report into an explicitly supplied PIT store."""
    if not hasattr(store, "append_observation"):
        raise TypeError("store must be an OptionsPITEpisodeStore")
    analytics = result.get("options_intelligence") or {}
    shared = analytics.get("shared_snapshot") or {}
    snapshot = {
        "instrument_id": result.get("instrument_id"),
        "symbol": result.get("symbol") or shared.get("symbol"),
        "market": result.get("market") or shared.get("market"),
        "as_of": result.get("timestamp") or shared.get("as_of"),
        "fetched_at": shared.get("fetched_at") or result.get("timestamp"),
        "price_momentum_regime": shared.get("price_momentum_regime"),
    }
    return store.append_observation(snapshot, analytics)


class OptionsFeatureOutcomeStore(PITVersionedObservationStore):
    """Immutable feature revisions; outcomes attach only as later revisions."""

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(path, identity_fields=("instrument_id", "feature_as_of"))

    def append_feature(self, feature_record: dict, fetched_at: str | None = None) -> dict:
        return self.append(feature_record, fetched_at=fetched_at or feature_record["feature_as_of"])

    def attach_outcome(self, instrument_id: str, feature_as_of: str, outcome: dict,
                       cutoff: str) -> dict | None:
        current = self.query_as_of(cutoff, instrument_id=instrument_id,
                                   feature_as_of=feature_as_of)
        if not current or not outcome.get("available_at") or _dt(outcome["available_at"]) > _dt(cutoff):
            return None
        updated = {**current[0], "outcome": dict(outcome),
                   "outcome_available_at": outcome["available_at"]}
        return self.append(updated, fetched_at=cutoff)


def _dt(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("research timestamps must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def build_feature_record(snapshot: dict, analytics: dict) -> dict:
    skew30 = analytics.get("skew", {}).get("constant_maturity", {}).get("30", {})
    flow = analytics.get("premium_flow", {}).get("classifier_side", {}).get("session", {})
    forward = analytics.get("forward_options", {})
    oi_rows = [row for row in snapshot.get("contracts", [])
               if row.get("open_interest") is not None]
    oi_verified = bool(oi_rows) and all(
        row.get("oi_pit_status") == "PIT_VERIFIED" or
        row.get("oi_available_at") or row.get("open_interest_available_at")
        for row in oi_rows)
    unverified = [] if oi_verified else ["oi"]
    excluded = [] if oi_verified else ["forward_long_oi", "oi_gex", "oi_expansion"]
    verified = []
    if isinstance(skew30.get("rr25"), (int, float)) or isinstance(skew30.get("bf25"), (int, float)):
        verified.append("skew")
    if isinstance(flow.get("ncp_usd"), (int, float)) or isinstance(flow.get("npp_usd"), (int, float)):
        verified.append("trade_premium")
    if snapshot.get("spot") is not None:
        verified.append("price")
    if snapshot.get("earnings_event") is not None:
        verified.append("event_calendar")
    if oi_verified:
        verified.append("oi")
    return {
        "schema_version": "options-feature/2.0",
        "instrument_id": f"{snapshot.get('market')}:{snapshot.get('symbol')}",
        "feature_as_of": snapshot["as_of"],
        "features": {
            "rr25_30d": skew30.get("rr25"),
            "bf25_30d": skew30.get("bf25"),
            "ncp_session": flow.get("ncp_usd"),
            "npp_session": flow.get("npp_usd"),
            "forward_long_oi": (forward.get("long_dated", {}).get("total", {}).get("open_interest")
                                if oi_verified else None),
            "oi_gex": (analytics.get("positioning", {}).get("oi_gex", {}).get("total_usd_per_pct")
                       if oi_verified else None),
        },
        "pit_mode": "STRICT_RESEARCH_PIT",
        "pit_verified": oi_verified,
        "verified_components": verified,
        "unverified_components": unverified,
        "excluded_components": excluded,
        "outcome": None,
        "outcome_available_at": None,
    }


def attach_matured_outcome(feature_record: dict, outcome: dict, cutoff: str) -> dict:
    available_at = outcome.get("available_at")
    if not available_at or _dt(available_at) > _dt(cutoff):
        return dict(feature_record)
    result = dict(feature_record)
    result["outcome"] = dict(outcome)
    result["outcome_available_at"] = available_at
    return result


def same_time_anomaly(feature_record: dict, peers: list[dict], minimum_peers: int = 5) -> dict:
    as_of = feature_record["feature_as_of"]
    eligible = [peer for peer in peers if peer.get("feature_as_of") == as_of]
    scores: dict[str, float | None] = {}
    for name, value in feature_record.get("features", {}).items():
        samples = [peer.get("features", {}).get(name) for peer in eligible]
        samples = [float(item) for item in samples if isinstance(item, (int, float))]
        if not isinstance(value, (int, float)) or len(samples) < minimum_peers:
            scores[name] = None
            continue
        mean = sum(samples) / len(samples)
        variance = sum((item - mean) ** 2 for item in samples) / max(len(samples) - 1, 1)
        scores[name] = (float(value) - mean) / math.sqrt(variance) if variance > 0 else 0.0
    return {
        "status": "AVAILABLE" if len(eligible) >= minimum_peers else "INSUFFICIENT_CROSS_SECTION",
        "comparison_as_of": as_of,
        "peer_count": len(eligible),
        "z_scores": scores,
        "same_timestamp_enforced": True,
    }


def same_time_history_anomaly(feature_record: dict, history: list[dict],
                              bucket_minutes: int = 30,
                              minimum_history: int = 20,
                              timezone_name: str = "America/New_York") -> dict:
    """Compare a ticker with its own prior equivalent time-of-day buckets."""
    if bucket_minutes <= 0:
        raise ValueError("bucket_minutes must be positive")
    cutoff = _dt(feature_record["feature_as_of"])
    zone = ZoneInfo(timezone_name)
    local = cutoff.astimezone(zone)
    bucket = (local.hour * 60 + local.minute) // bucket_minutes
    eligible = []
    for row in history:
        try:
            observed = _dt(row["feature_as_of"])
            known = _dt(row.get("available_at") or row.get("fetched_at") or row["feature_as_of"])
            row_local = observed.astimezone(zone)
            row_bucket = (row_local.hour * 60 + row_local.minute) // bucket_minutes
            if observed < cutoff and known <= cutoff and row_bucket == bucket:
                eligible.append(row)
        except (KeyError, TypeError, ValueError):
            continue
    scores: dict[str, float | None] = {}
    for name, value in feature_record.get("features", {}).items():
        samples = [row.get("features", {}).get(name) for row in eligible]
        samples = [float(item) for item in samples if isinstance(item, (int, float))]
        if not isinstance(value, (int, float)) or len(samples) < minimum_history:
            scores[name] = None
            continue
        mean = sum(samples) / len(samples)
        variance = sum((item - mean) ** 2 for item in samples) / max(len(samples) - 1, 1)
        scores[name] = (float(value) - mean) / math.sqrt(variance) if variance > 0 else 0.0
    return {
        "status": "AVAILABLE" if len(eligible) >= minimum_history else "INSUFFICIENT_HISTORY",
        "bucket_minutes": bucket_minutes,
        "timezone": timezone_name,
        "bucket": bucket,
        "history_count": len(eligible),
        "z_scores": scores,
        "same_time_of_day_enforced": True,
    }
