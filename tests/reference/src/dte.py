"""Shared DTE scope and expiry eligibility semantics.

The listed expiry date is useful for reporting buckets, while pricing and
eligibility must use the exchange-local expiry instant.  Keeping those two
concepts separate avoids treating a same-day option as expired before close
and avoids retaining it after the actual settlement time.
"""

from __future__ import annotations

from typing import Any
import json
import math
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from market_calendar import expiration_datetime, session_spec, year_fraction_to_expiry


CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "dte_params.json"
DEFAULT_BUCKETS: tuple[dict, ...] = (
    {"id": "0", "label": "0DTE", "minimum_dte": 0, "maximum_dte": 0},
    {"id": "1-7", "label": "1–7 DTE", "minimum_dte": 1, "maximum_dte": 7},
    {"id": "8-30", "label": "8–30 DTE", "minimum_dte": 8, "maximum_dte": 30},
    {"id": "31-90", "label": "31–90 DTE", "minimum_dte": 31, "maximum_dte": 90},
    {"id": "91+", "label": "91+ DTE", "minimum_dte": 91, "maximum_dte": None},
)


def load_dte_params() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {"default_buckets": [dict(bucket) for bucket in DEFAULT_BUCKETS]}


def dte_buckets(params: dict | None = None) -> list[dict]:
    rows = (params or load_dte_params()).get("default_buckets")
    if not isinstance(rows, list) or not rows:
        rows = DEFAULT_BUCKETS
    output = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        try:
            minimum = int(row["minimum_dte"])
            maximum = row.get("maximum_dte")
            maximum = None if maximum is None else int(maximum)
            if minimum < 0 or (maximum is not None and maximum < minimum):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        output.append({"id": str(row["id"]), "label": str(row.get("label") or row["id"]),
                       "minimum_dte": minimum, "maximum_dte": maximum})
    return output or [dict(bucket) for bucket in DEFAULT_BUCKETS]


def _as_of_datetime(as_of: str | datetime) -> datetime:
    if isinstance(as_of, datetime):
        value = as_of
    else:
        value = datetime.fromisoformat(str(as_of).replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("DTE as_of timestamp must include a timezone")
    return value


def listed_expiry_date(expiration: str, market: str) -> date:
    """Return the expiry's listed date in the market's local timezone."""
    tz = ZoneInfo(session_spec(market)["timezone"])
    return expiration_datetime(str(expiration), market).astimezone(tz).date()


def expiry_info(as_of: str | datetime, expiration: str, market: str) -> dict:
    """Return exact remaining life and the calendar DTE used for buckets."""
    current = _as_of_datetime(as_of)
    listed_date = listed_expiry_date(expiration, market)
    local_date = current.astimezone(ZoneInfo(session_spec(market)["timezone"])).date()
    remaining_years = year_fraction_to_expiry(current, str(expiration), market)
    expiry_at = expiration_datetime(str(expiration), market)
    return {
        "expiration": str(expiration),
        "expiration_at": expiry_at.astimezone(current.tzinfo).isoformat(),
        "listed_expiry_date": listed_date.isoformat(),
        "calendar_dte": (listed_date - local_date).days,
        "remaining_dte": remaining_years * 365.0,
        "is_active": remaining_years > 0.0,
    }


def _bucket_for(calendar_dte: int, buckets: list[dict]) -> dict | None:
    for row in buckets:
        maximum = row.get("maximum_dte")
        if calendar_dte >= row["minimum_dte"] and (maximum is None or calendar_dte <= maximum):
            return row
    return None


def resolve_dte_scope(
    scope: str | dict | None = None, *, as_of: str | datetime, market: str, params: dict | None = None
) -> dict:
    """Canonicalize API/CLI scope forms into one serializable contract."""
    buckets = dte_buckets(params)
    if scope is None or scope == "" or scope == "all":
        return {"mode": "all", "label": "All active expiries", "minimum_dte": 0,
                "maximum_dte": None, "expiration": None, "bucket": None,
                "market": market, "as_of": _as_of_datetime(as_of).isoformat(),
                "buckets": buckets}
    if isinstance(scope, str):
        value = scope.strip()
        if value.startswith("{"):
            try:
                scope = json.loads(value)
            except ValueError as exc:
                raise ValueError("invalid dte scope JSON") from exc
        elif value in {row["id"] for row in buckets}:
            scope = {"bucket": value}
        elif value.lower().startswith("dte:"):
            scope = {"bucket": value.split(":", 1)[1]}
        else:
            scope = {"expiration": value}
    if not isinstance(scope, dict):
        raise ValueError("dte scope must be all, a bucket, expiry, or object")
    exact = scope.get("expiration") or scope.get("exact_expiry") or scope.get("exact_expiration")
    has_range = any(key in scope for key in ("minimum_dte", "maximum_dte", "min_dte", "max_dte"))
    has_bucket = scope.get("bucket") is not None or scope.get("dte_bucket") is not None or scope.get("dte") is not None
    if (exact and (has_range or has_bucket)) or (has_range and has_bucket):
        raise ValueError("dte scope cannot combine exact expiry, bucket, and range")
    if exact:
        exact = str(exact)
        # Validate early so malformed requests return a clear API error.
        exact_at = expiration_datetime(exact, market)
        is_date = "T" not in exact and " " not in exact
        return {"mode": "exact_expiration", "label": f"Expiry {exact}",
                "minimum_dte": None, "maximum_dte": None, "expiration": exact,
                "exact_date": exact if is_date else None,
                "exact_at_utc": exact_at.astimezone(ZoneInfo("UTC")).isoformat() if not is_date else None,
                "bucket": None, "market": market, "as_of": _as_of_datetime(as_of).isoformat(),
                "buckets": buckets}
    bucket_id = scope.get("bucket") or scope.get("dte_bucket") or scope.get("dte")
    if bucket_id is not None:
        bucket_id = str(bucket_id)
        if bucket_id.lower() == "all":
            return {"mode": "all", "label": "All active expiries", "minimum_dte": 0,
                    "maximum_dte": None, "expiration": None, "bucket": None,
                    "market": market, "as_of": _as_of_datetime(as_of).isoformat(),
                    "buckets": buckets}
        match = next((row for row in buckets if row["id"] == bucket_id), None)
        if match is None:
            raise ValueError(f"unknown dte bucket: {bucket_id}")
        return {"mode": "bucket", "label": match["label"],
                "minimum_dte": match["minimum_dte"], "maximum_dte": match["maximum_dte"],
                "expiration": None, "bucket": match["id"], "market": market,
                "as_of": _as_of_datetime(as_of).isoformat(), "buckets": buckets}
    minimum = scope.get("minimum_dte", scope.get("min_dte"))
    maximum = scope.get("maximum_dte", scope.get("max_dte"))
    def integer(value: Any, name: str) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
            raise ValueError(f"{name} must be an integer")
        return int(value)
    try:
        minimum = integer(minimum, "min_dte")
        minimum = 0 if minimum is None else minimum
        maximum = integer(maximum, "max_dte")
    except (TypeError, ValueError) as exc:
        raise ValueError("custom DTE range must use integer min_dte/max_dte") from exc
    if minimum < 0 or (maximum is not None and maximum < minimum):
        raise ValueError("custom DTE range is invalid")
    return {"mode": "range", "label": f"{minimum}–{maximum if maximum is not None else '+'} DTE",
            "minimum_dte": minimum, "maximum_dte": maximum, "expiration": None,
            "bucket": None, "market": market, "as_of": _as_of_datetime(as_of).isoformat(),
            "buckets": buckets}


def scope_normalized_chain(normalized: dict, scope: str | dict | None = None) -> tuple[dict, dict]:
    """Filter active contracts using one DTE scope and return audit metadata."""
    as_of, market = normalized["timestamp"], normalized.get("market", "US_EQUITY")
    resolved = resolve_dte_scope(scope, as_of=as_of, market=market)
    options = normalized.get("options") or []
    selected, active_expiries = [], set()
    expired_count, out_of_scope_count, malformed_count = 0, 0, 0
    for option in options:
        expiration = option.get("expiration")
        try:
            info = expiry_info(as_of, expiration, market)
        except (TypeError, ValueError, KeyError):
            malformed_count += 1
            continue
        candidate = dict(option)
        candidate.update({"calendar_dte": info["calendar_dte"],
                          "dte": round(info["remaining_dte"], 8),
                          "is_expired": not info["is_active"],
                          "listed_expiry_date": info["listed_expiry_date"],
                          "expiry_at": info["expiration_at"],
                          "dte_bucket": (_bucket_for(info["calendar_dte"], resolved["buckets"]) or {}).get("id")})
        if not info["is_active"]:
            expired_count += 1
            continue
        if resolved["mode"] == "exact_expiration":
            if resolved.get("exact_date"):
                in_scope = info["listed_expiry_date"] == resolved["exact_date"]
            else:
                contract_at = expiration_datetime(str(expiration), market).astimezone(ZoneInfo("UTC"))
                in_scope = contract_at.isoformat() == resolved.get("exact_at_utc")
        else:
            minimum, maximum = resolved["minimum_dte"], resolved["maximum_dte"]
            in_scope = info["calendar_dte"] >= minimum and (maximum is None or info["calendar_dte"] <= maximum)
        if not in_scope:
            out_of_scope_count += 1
            continue
        selected.append(candidate)
        active_expiries.add(str(expiration))
    scoped = deepcopy(normalized)
    scoped["options"] = selected
    metadata = {**resolved, "status": "AVAILABLE" if selected else "UNAVAILABLE",
                "input_contract_count": len(options), "eligible_contract_count": len(selected),
                "active_expiration_count": len(active_expiries),
                "active_expirations": sorted(active_expiries),
                "excluded_expired_count": expired_count,
                "excluded_out_of_scope_count": out_of_scope_count,
                "malformed_expiration_count": malformed_count,
                "scope_applies_to": ["metrics", "exposure", "matrix", "signals", "summary",
                                     "options_intelligence", "levels", "export"],
                "intraday_scope": "full_active_chain",
                "historical_comparisons": {
                    "status": "UNAVAILABLE_SCOPE_NOT_REPLAYED",
                    "reason": "Historical snapshots are retained only for PIT eligibility; they are not retroactively re-bucketed by current DTE scope.",
                }}
    scoped["dte_scope"] = metadata
    return scoped, metadata


def record_in_scope(record: dict, metadata: dict, *, as_of: str | datetime, market: str) -> bool:
    """Apply the resolved contract scope to trade/open-close rows."""
    expiration = record.get("expiration")
    if not expiration:
        # Rows without an option identity cannot be attributed to a selected
        # expiry; retaining them would leak flow from other maturities.
        return False
    try:
        info = expiry_info(as_of, str(expiration), market)
    except (TypeError, ValueError, KeyError):
        return False
    if not info["is_active"]:
        return False
    if metadata.get("mode") == "exact_expiration":
        exact_date = metadata.get("exact_date")
        if exact_date:
            return info["listed_expiry_date"] == exact_date
        return expiration_datetime(str(expiration), market).astimezone(ZoneInfo("UTC")).isoformat() == metadata.get("exact_at_utc")
    minimum, maximum = metadata.get("minimum_dte", 0), metadata.get("maximum_dte")
    return info["calendar_dte"] >= minimum and (maximum is None or info["calendar_dte"] <= maximum)


def query_dte_scope(query: dict) -> dict | str | None:
    """Read the stable query aliases accepted by all options endpoints."""
    exact_values = [query.get(key) for key in ("expiration", "exact_expiry", "exact_expiration")
                    if query.get(key) not in (None, "")]
    bucket_values = [query.get(key) for key in ("dte_bucket", "dte")
                     if query.get(key) not in (None, "")]
    range_values = [query.get(key) for key in ("min_dte", "max_dte")
                    if query.get(key) not in (None, "")]
    active_forms = sum(bool(values) for values in (exact_values, bucket_values, range_values))
    if active_forms > 1 or len(exact_values) > 1 or len(bucket_values) > 1:
        raise ValueError("DTE query cannot combine exact expiry, bucket, and range")
    if exact_values:
        return {"expiration": exact_values[0]}
    if bucket_values:
        return {"bucket": bucket_values[0]}
    if range_values:
        return {"min_dte": query.get("min_dte"), "max_dte": query.get("max_dte")}
    return None


def summarize_dte_buckets(normalized: dict, exposure: dict | None = None) -> list[dict]:
    """Full active-chain context; sum observed values with field-level coverage.

    GEX uses the engine's per-expiry rounded values; IV/skew remain per expiry.
    Missing observations are not observations of zero.
    """
    def number(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    buckets = dte_buckets()
    output = []
    for bucket in buckets:
        contracts = []
        for option in normalized.get("options") or []:
            try:
                info = expiry_info(normalized["timestamp"], option["expiration"], normalized.get("market", "US_EQUITY"))
            except (KeyError, TypeError, ValueError):
                continue
            if info["is_active"] and (_bucket_for(info["calendar_dte"], buckets) or {}).get("id") == bucket["id"]:
                contracts.append(option)
        expirations = sorted({row["expiration"] for row in contracts})
        result = {"bucket": bucket["id"], "label": bucket["label"],
                  "minimum_dte": bucket["minimum_dte"], "maximum_dte": bucket["maximum_dte"],
                  "contract_count": len(contracts), "expiration_count": len(expirations),
                  "expirations": expirations, "scope": "FULL_ACTIVE_CHAIN_CONTEXT",
                  "status": "AVAILABLE" if contracts else "EMPTY", "coverage": {},
                  "iv_skew_aggregation": "PER_EXPIRY_ONLY_NO_CROSS_MATURITY_AVERAGE"}
        def coverage(field: str, eligible: int, total: int) -> None:
            result["coverage"][field] = {"eligible": eligible, "total": total,
                "ratio": eligible / total if total else None,
                "status": "UNAVAILABLE" if not eligible else "AVAILABLE" if eligible == total else "PARTIAL"}
        for side in (None, "call", "put"):
            rows = contracts if side is None else [row for row in contracts if row.get("type") == side]
            for field in ("open_interest", "volume"):
                key = field if side is None else f"{side}_{field}"
                values = [float(row[field]) for row in rows if number(row.get(field)) and row[field] >= 0]
                result[key] = round(sum(values), 6) if values else None
                coverage(key, len(values), len(rows))
        expiry_rows = [row for row in (exposure or {}).get("per_expiration", []) if row.get("expiration") in expirations]
        for field in ("net_gex_usd_per_pct", "absolute_gex_usd_per_pct"):
            observations = [row for row in expiry_rows if number(row.get(field))]
            eligible = sum(max(int(row.get("contract_count") or 1), 0) for row in observations)
            result[field] = round(sum(row[field] for row in observations), 6) if eligible else None
            coverage(field, eligible, len(contracts))
        if contracts and any(item["status"] != "AVAILABLE" for key, item in result["coverage"].items()
                             if key in ("open_interest", "volume", "net_gex_usd_per_pct")):
            result["status"] = "PARTIAL"
        output.append(result)
    return output
