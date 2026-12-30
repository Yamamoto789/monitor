"""Conservative multi-leg structure and opening/closing intent inference."""

from __future__ import annotations

from typing import Any
from collections import defaultdict
from datetime import datetime, timezone

from classify import classify_trades
from trade_time import canonical_trade_datetime, canonical_trade_time


CLUSTER_WINDOW_MS = 100


def _dt(value: Any) -> datetime:
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(seconds, timezone.utc)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("intent timestamps must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def classify_structure(legs: list[dict]) -> tuple[str, float]:
    if len(legs) < 2:
        return "SINGLE_LEG", .5
    if len(legs) != 2:
        return "UNKNOWN_MULTI_LEG", .1
    expiries = {leg.get("expiration") for leg in legs}
    if any(leg.get("strike") is None or not leg.get("expiration") for leg in legs):
        return "UNKNOWN_MULTI_LEG", .1
    strikes = {float(leg["strike"]) for leg in legs}
    types = {leg.get("type") for leg in legs}
    sides = {leg.get("side") for leg in legs}
    if types == {"call", "put"} and len(expiries) == 1 and len(strikes) == 1:
        return "STRADDLE", .9
    if types == {"call", "put"} and len(expiries) == 1 and len(strikes) > 1:
        if len(sides) > 1:
            return "RISK_REVERSAL", .85
        return "STRANGLE", .85
    if len(types) == 1 and len(expiries) == 1 and len(strikes) > 1:
        return "VERTICAL", .9
    if len(types) == 1 and len(expiries) > 1 and len(strikes) == 1:
        return "CALENDAR", .9
    if len(types) == 1 and len(expiries) > 1 and len(strikes) > 1:
        return "DIAGONAL", .8
    return "UNKNOWN_MULTI_LEG", .25


def _intent_for_group(group: list[dict], open_close: dict | None,
                      structure: str) -> tuple[str, float, str]:
    if open_close:
        values = {str(open_close.get(str(leg.get("trade_id")), "")).upper() for leg in group}
        values.discard("")
        if values == {"OPEN"}:
            return "OPENING", 1.0, "PROVIDER_OPEN_CLOSE"
        if values == {"CLOSE"}:
            return "CLOSING", 1.0, "PROVIDER_OPEN_CLOSE"
        if values == {"OPEN", "CLOSE"} and structure in {"CALENDAR", "DIAGONAL"}:
            return "ROLL", 1.0, "PROVIDER_CLOSE_OPEN"
        if values:
            return "MIXED", .9, "PROVIDER_OPEN_CLOSE"
    if structure in {"CALENDAR", "DIAGONAL"}:
        return "POSSIBLE_ROLL", .35, "GEOMETRY_ONLY_NOT_POSITION_INTENT"
    # Without participant open/close flags, side is activity—not inventory intent.
    return "UNKNOWN", 0.0, "NOT_IDENTIFIABLE_FROM_TRADE_SIDE"


def _oi_validation(group: list[dict], history: list[dict], as_of: datetime,
                   strict_pit: bool = False) -> dict:
    changes = []
    validations = []
    availability_unverified = False
    for leg in group:
        trade_time = canonical_trade_datetime(leg)
        if trade_time is None:
            continue
        before: list = []
        after: list = []
        for row in history:
            if (str(row.get("expiration")) == str(leg.get("expiration"))
                    and float(row.get("strike", -1)) == float(leg.get("strike", -2))
                    and row.get("type") == leg.get("type")):
                try:
                    observed = _dt(row["as_of"])
                    availability = row.get("oi_available_at") or row.get("open_interest_available_at")
                    if strict_pit and not availability:
                        availability_unverified = True
                        continue
                    available = _dt(availability or row["as_of"])
                    if available > as_of:
                        continue
                    if not isinstance(row.get("open_interest"), (int, float)):
                        continue
                    if strict_pit and row.get("oi_pit_status") not in {None, "PIT_VERIFIED"}:
                        availability_unverified = True
                        continue
                    if observed <= trade_time:
                        if available > trade_time:
                            continue
                        target = before
                    else:
                        # A later OI publication is validation only; it cannot
                        # have been visible in the original live signal.
                        if available <= trade_time:
                            continue
                        target = after
                    target.append((observed, available, row))
                except (KeyError, TypeError, ValueError):
                    continue
        before.sort(key=lambda item: item[0])
        after.sort(key=lambda item: item[0])
        if before and after:
            change = float(after[0][2].get("open_interest", 0)) - float(before[-1][2].get("open_interest", 0))
            changes.append(change)
            validations.append({
                "trade_timestamp": trade_time.isoformat(),
                "pre_trade_observation": before[-1][0].isoformat(),
                "post_trade_observation": after[0][0].isoformat(),
                "post_trade_available_at": after[0][1].isoformat(),
                "open_interest_change": change,
            })
    if not changes:
        if strict_pit and availability_unverified:
            return {"status": "PIT_AVAILABILITY_UNVERIFIED",
                    "reason": "OI publication timing is missing or not PIT-verified",
                    "live_intent_changed": False, "validations": []}
        return {"status": "PENDING", "reason": "a PIT-eligible OI observation does not bracket the trade",
                "live_intent_changed": False, "validations": []}
    return {
        "status": "OBSERVED",
        "net_oi_change": sum(changes),
        "live_intent_changed": False,
        "validations": validations,
        "interpretation": "supports opening" if sum(changes) > 0 else "supports closing" if sum(changes) < 0 else "inconclusive",
    }


def _compatible_size(left: dict, right: dict) -> bool:
    a, b = float(left.get("amount") or 0), float(right.get("amount") or 0)
    if a <= 0 or b <= 0:
        return False
    ratio = max(a, b) / min(a, b)
    return abs(ratio - round(ratio)) <= .05 and round(ratio) in {1, 2, 3, 4}


def _candidate_pair(left: dict, right: dict) -> tuple[bool, list[str]]:
    left_time, right_time = canonical_trade_datetime(left), canonical_trade_datetime(right)
    if left_time is None or right_time is None:
        return False, []
    if abs((right_time - left_time).total_seconds() * 1000) > CLUSTER_WINDOW_MS:
        return False, []
    if (left["expiration"], left["strike"], left["type"]) == (right["expiration"], right["strike"], right["type"]):
        return False, []
    if not _compatible_size(left, right):
        return False, []
    structure, _ = classify_structure([left, right])
    if structure in {"SINGLE_LEG", "UNKNOWN_MULTI_LEG"}:
        return False, []
    if structure in {"VERTICAL", "CALENDAR", "DIAGONAL", "RISK_REVERSAL"} and left.get("side") == right.get("side"):
        return False, []
    evidence = ["timestamp_within_100ms", "compatible_integer_size_ratio",
                "recognized_two_leg_pattern"]
    if any("MULTI_LEG" in (row.get("conditions") or []) for row in (left, right)):
        evidence.append("provider_multileg_condition")
    return True, evidence


def cluster_candidate_legs(pairs: list[tuple[dict, dict]]) -> list[dict]:
    """Conservatively cluster provider groups, then unambiguous two-leg patterns."""
    provider_groups = defaultdict(list)
    ungrouped = []
    for source, trade in pairs:
        key = source.get("complex_order_id") or source.get("group_id") or source.get("order_id")
        if key:
            provider_groups[str(key)].append((source, trade))
        else:
            ungrouped.append((source, trade))
    groups = [{"group_id": key, "pairs": value, "clustering_method": "PROVIDER_GROUP_ID",
               "evidence": ["provider-supplied complex/order group identifier"]}
              for key, value in provider_groups.items()]
    ungrouped.sort(key=lambda pair: canonical_trade_datetime(pair[1]) or datetime.min.replace(tzinfo=timezone.utc))
    used = set()
    for index, (_, left) in enumerate(ungrouped):
        if index in used:
            continue
        matched = None
        for candidate in range(index + 1, len(ungrouped)):
            if candidate in used:
                continue
            compatible, evidence = _candidate_pair(left, ungrouped[candidate][1])
            if compatible:
                # More than one viable neighbour is ambiguous; keep all as singles.
                if matched is not None:
                    matched = None
                    break
                matched = (candidate, evidence)
        if matched:
            candidate, evidence = matched
            used.update({index, candidate})
            groups.append({"group_id": f"candidate:{index}:{candidate}",
                           "pairs": [ungrouped[index], ungrouped[candidate]],
                           "clustering_method": "CONSERVATIVE_TAPE_CANDIDATE", "evidence": evidence})
    for index, pair in enumerate(ungrouped):
        if index not in used:
            groups.append({"group_id": f"single:{canonical_trade_time(pair[1])}:{index}", "pairs": [pair],
                           "clustering_method": "NO_CLUSTER", "evidence": ["no unique compatible leg candidate"]})
    return groups


def infer_trade_intent(snapshot: dict) -> dict:
    raw = snapshot.get("trades", [])
    if not raw:
        return {"status": "UNAVAILABLE", "groups": [], "coverage": {"trade_count": 0}}
    classification = classify_trades(raw)
    # Classifier output intentionally preserves only stable fields, so rebuild group
    # membership by the classifier's deterministic contract/time ordering.
    ordered_raw = sorted(raw, key=lambda t: (
        (t["expiration"], t["strike"], t["type"]),
        canonical_trade_datetime(t) or datetime.min.replace(tzinfo=timezone.utc)))
    ordered_classified = classification["all_trades"]
    pairs = []
    for index, trade in enumerate(ordered_classified):
        source = ordered_raw[index] if index < len(ordered_raw) else {}
        trade = {**trade, "trade_id": source.get("trade_id")}
        pairs.append((source, trade))

    oc_map = {}
    for item in snapshot.get("open_close", []):
        if item.get("trade_id") is not None:
            oc_map[str(item["trade_id"])] = item.get("open_close") or item.get("intent")
    as_of = _dt(snapshot["as_of"])
    results = []
    clustered = cluster_candidate_legs(pairs)
    for cluster in clustered:
        group_id = cluster["group_id"]
        legs = [pair[1] for pair in cluster["pairs"]]
        legacy_structure, structure_confidence = classify_structure(legs)
        structure = {"SINGLE_LEG": "SINGLE", "UNKNOWN_MULTI_LEG": "UNKNOWN_COMPLEX"}.get(
            legacy_structure, legacy_structure)
        intent, intent_confidence, method = _intent_for_group(legs, oc_map, structure)
        validation = _oi_validation(
            legs, snapshot.get("oi_history", []), as_of,
            snapshot.get("pit_mode") == "STRICT_RESEARCH_PIT")
        results.append({
            "group_id": group_id,
            "structure": structure,
            "legacy_structure": legacy_structure,
            "structure_confidence": structure_confidence,
            "intent": intent,
            "intent_confidence": intent_confidence,
            "intent_method": method,
            "possible_roll": intent == "POSSIBLE_ROLL",
            "roll_confirmed": intent == "ROLL",
            "live_position_effect_inference": {"state": intent, "confidence": intent_confidence,
                                                "method": method, "uses_future_oi": False},
            "clustering_method": cluster["clustering_method"],
            "clustering_confidence": (1.0 if cluster["clustering_method"] == "PROVIDER_GROUP_ID" else
                                      .8 if "provider_multileg_condition" in cluster["evidence"] else
                                      .65 if cluster["clustering_method"] == "CONSERVATIVE_TAPE_CANDIDATE" else 0.0),
            "evidence": cluster["evidence"],
            "leg_count": len(legs),
            "legs": legs,
            "oi_validation": validation,
            "post_trade_oi_validation": validation,
        })
    identified = sum(group["structure"] not in {"SINGLE", "UNKNOWN_COMPLEX"} for group in results)
    return {
        "status": "AVAILABLE",
        "implementation_status": "PARTIAL",
        "data_mode": snapshot.get("data_mode"),
        "groups": results,
        "coverage": {
            "trade_count": len(ordered_classified),
            "group_count": len(results),
            "identified_multi_leg_groups": identified,
            "provider_open_close_coverage": sum(group["intent_method"] == "PROVIDER_OPEN_CLOSE" for group in results) / len(results) if results else None,
            "candidate_clustered_group_count": sum(group["clustering_method"] == "CONSERVATIVE_TAPE_CANDIDATE" for group in results),
        },
        "interpretation_limit": "Trade side alone cannot establish opening versus closing inventory intent.",
    }
