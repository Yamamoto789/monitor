"""Public macro feeds, per-provider circuit breakers and last successful observations."""
from __future__ import annotations

from collections.abc import Callable
import time
from concurrent.futures import ThreadPoolExecutor, wait
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from threading import Lock

from data_sources.cboe_volatility import (
    fetch_cboe_indices,
    fetch_cboe_vx,
    merge_cboe_volatility,
    unavailable_vx,
)
from data_sources.fred import SERIES_REGISTRY, fetch_fred_series, unavailable_series
from data_sources.japan_rates_fx import (
    fetch_boj_rates,
    fetch_mof_jgb,
    merge_japan_market,
    unavailable_japan_boj,
    unavailable_japan_mof,
)
from data_sources.nyfed import fetch_srf_operations, unavailable_srf


_PROVIDER_STATE: dict[str, dict] = {}
_PROVIDER_LOCK = Lock()


def _load_public_series(timeout: float = 8) -> tuple[dict[str, list[dict]], list[str]]:
    start = (datetime.now(timezone.utc).date() - timedelta(days=3650)).isoformat()
    output, warnings = {}, []
    pool = ThreadPoolExecutor(max_workers=len(SERIES_REGISTRY))
    futures = {pool.submit(fetch_fred_series, name, timeout=timeout, observation_start=start): name
               for name in SERIES_REGISTRY}
    done, pending = wait(futures, timeout=timeout)
    for future in done:
        name = futures[future]
        try:
            rows = future.result()
            if not _has_data(rows):
                raise ValueError("FRED returned no usable observations")
            output[name] = rows
        except Exception as exc:
            output[name] = unavailable_series(name, str(exc))
            warnings.append(f"{name}: {exc}")
    for future in pending:
        name = futures[future]
        future.cancel()
        output[name] = unavailable_series(name, "FRED request exceeded provider deadline")
        warnings.append(f"{name}: provider deadline")
    pool.shutdown(wait=False, cancel_futures=True)
    return output, warnings


def _mark_last_known_good(value: dict | list) -> dict | list:
    copy = deepcopy(value)
    def mark(item: object) -> None:
        if isinstance(item, (list, tuple)):
            for child in item:
                mark(child)
        elif isinstance(item, dict):
            if item.get("status") == "AVAILABLE" and ("series_id" in item or "settlement" in item):
                item["stale"] = True
                item["freshness_score"] = min(float(item.get("freshness_score") or 25), 25)
                item["provider_status"] = "LAST_KNOWN_GOOD"
                item["data_status"] = "STALE"
            for child in item.values():
                mark(child)
    mark(copy)
    return copy


def _provider_fallback(provider_id: str, fallback: Callable, error: str, now: datetime, *,
                       count_failure: bool = True) -> tuple[dict | list, dict]:
    with _PROVIDER_LOCK:
        state = _PROVIDER_STATE.setdefault(provider_id, {})
        if count_failure:
            state["failures"] = int(state.get("failures", 0)) + 1
            state["last_failure"] = now.isoformat()
        state["last_error"] = error
        state["fetched_at"] = now.isoformat()
        if count_failure and (state["failures"] >= 2 or state.get("circuit_state") == "HALF_OPEN"):
            state["circuit_state"] = "OPEN"
            state["open_until"] = time.monotonic() + 60
            state["retry_at"] = (now + timedelta(seconds=60)).isoformat()
        else:
            state.setdefault("circuit_state", "CLOSED")
        state["probe_in_flight"] = False
        last_good = state.get("last_good")
        last_success = state.get("last_success")
        age_seconds = ((now - datetime.fromisoformat(last_success)).total_seconds()
                       if last_success else None)
        health = {
            "provider": provider_id,
            "status": "DEGRADED" if last_good is not None else "UNAVAILABLE",
            "provider_status": "LAST_KNOWN_GOOD" if last_good is not None else "UNAVAILABLE",
            "fetched_at": state["fetched_at"], "last_success": last_success,
            "last_failure": state.get("last_failure"),
            "last_fetch_error": error,
            "circuit_state": state["circuit_state"],
            "circuit_open": state["circuit_state"] == "OPEN",
            "retry_at": state.get("retry_at"),
            "last_known_good_age_seconds": age_seconds,
        }
    return (_mark_last_known_good(last_good) if last_good is not None else fallback(), health)


def _has_data(rows: list) -> bool:
    return any(row.get("status") != "UNAVAILABLE" and row.get("value") is not None
               for row in rows or [])


def _resilient_provider_call(
    provider_id: str, fetcher: Callable, fallback: Callable, deadline: float | None = None
) -> tuple[dict | list, dict] | None:
    now = datetime.now(timezone.utc)
    with _PROVIDER_LOCK:
        state = _PROVIDER_STATE.setdefault(provider_id, {"circuit_state": "CLOSED"})
        current = state.get("circuit_state", "CLOSED")
        blocked = False
        if current == "OPEN":
            if float(state.get("open_until", 0)) <= time.monotonic():
                state["circuit_state"] = "HALF_OPEN"
                state["probe_in_flight"] = True
            else:
                blocked = True
        elif current == "HALF_OPEN":
            if state.get("probe_in_flight"):
                blocked = True
            else:
                state["probe_in_flight"] = True
    if blocked:
        return _provider_fallback(
            provider_id, fallback, "provider circuit breaker open", now,
            count_failure=False)
    try:
        payload = fetcher()
        if provider_id == "fred":
            series, errors = payload
            if not any(map(_has_data, series.values())):
                raise ValueError("; ".join(errors) or "No usable FRED observations")
            previous = state.get("last_good")
            if previous:
                for name, rows in previous[0].items():
                    if not _has_data(series.get(name)) and _has_data(rows):
                        series[name] = _mark_last_known_good(rows)
                        errors.append(f"{name}: last known good")
        elif isinstance(payload, dict):
            if not payload or payload.get("status") == "UNAVAILABLE":
                raise ValueError(payload.get("reason") or f"{provider_id} unavailable")
        elif isinstance(payload, list) and not _has_data(payload):
            raise ValueError(f"{provider_id} has no observations")
    except Exception as exc:
        if deadline is not None and time.monotonic() >= deadline:
            return None
        return _provider_fallback(provider_id, fallback, str(exc), now)
    if deadline is not None and time.monotonic() >= deadline:
        return None
    now = datetime.now(timezone.utc)
    with _PROVIDER_LOCK:
        state = _PROVIDER_STATE.setdefault(provider_id, {})
        state.update({"last_good": deepcopy(payload), "last_success": now.isoformat(),
                      "fetched_at": now.isoformat(), "last_error": None,
                      "failures": 0, "open_until": 0, "retry_at": None,
                      "circuit_state": "CLOSED", "probe_in_flight": False})
    warning = payload[1] if provider_id == "fred" and isinstance(payload, tuple) else []
    if isinstance(payload, dict) and payload.get("status") in {"PARTIAL", "DEGRADED"}:
        warning = [payload.get("reason") or "partial data"]
    return payload, {
        "provider": provider_id,
        "status": "DEGRADED" if warning else "HEALTHY",
        "provider_status": "HEALTHY" if not warning else "DEGRADED",
        "fetched_at": now.isoformat(), "last_success": now.isoformat(),
        "last_failure": state.get("last_failure"),
        "last_fetch_error": "; ".join(warning) or None, "circuit_state": "CLOSED",
        "circuit_open": False, "retry_at": None,
        "last_known_good_age_seconds": 0.0,
    }


def _fetch_public_bundle(as_of: str, *, timeout: int, global_deadline: float,
                         need: set[str]) -> tuple[dict, dict, list[str]]:
    expanded_need = set(need)
    if "cboe_volatility" in expanded_need:
        expanded_need.remove("cboe_volatility")
        expanded_need.update({"cboe_indices", "cboe_vx"})
    if "japan_rates" in expanded_need:
        expanded_need.remove("japan_rates")
        expanded_need.update({"japan_mof", "japan_boj"})
    tasks = {
        "fred": (lambda: _load_public_series(min(timeout, global_deadline * .8)),
                 lambda: ({name: unavailable_series(name, "Macro global deadline")
                           for name in SERIES_REGISTRY}, ["FRED: global deadline"])),
        "cboe_indices": (lambda: fetch_cboe_indices(as_of=as_of, timeout=timeout),
                         lambda: {**unavailable_vx("Cboe indices: macro global deadline"),
                                  "status": "UNAVAILABLE"}),
        "cboe_vx": (lambda: fetch_cboe_vx(as_of=as_of, timeout=timeout),
                    lambda: {"status": "UNAVAILABLE",
                             "reason": "Cboe VX: macro global deadline",
                             "vx_contracts": [],
                             "historical_roll_rule": "UNAVAILABLE_NOT_INFERRED"}),
        "nyfed_srf": (lambda: fetch_srf_operations(timeout=timeout),
                      lambda: unavailable_srf("Macro global deadline")),
        "japan_mof": (lambda: fetch_mof_jgb(as_of=as_of, timeout=timeout),
                      lambda: unavailable_japan_mof("Macro global deadline")),
        "japan_boj": (lambda: fetch_boj_rates(as_of=as_of, timeout=timeout),
                      lambda: unavailable_japan_boj("Macro global deadline")),
    }
    pool = ThreadPoolExecutor(max_workers=len(expanded_need))
    deadline = time.monotonic() + global_deadline
    futures = {
        pool.submit(_resilient_provider_call, provider_id, tasks[provider_id][0],
                    tasks[provider_id][1], deadline): provider_id
        for provider_id in expanded_need
    }
    done, pending = wait(futures, timeout=global_deadline)
    values: dict = {}
    health: dict[str, dict] = {}
    warnings: list[str] = []
    for future in done:
        provider_id = futures[future]
        response = future.result()
        if response is None:
            pending.add(future)
            continue
        payload, provider_health = response
        values[provider_id] = payload
        health[provider_id] = provider_health
    now = datetime.now(timezone.utc)
    for future in pending:
        provider_id = futures[future]
        future.cancel()
        payload, provider_health = _provider_fallback(
            provider_id, tasks[provider_id][1], "macro global deadline exceeded", now)
        values[provider_id] = payload
        health[provider_id] = provider_health
        warnings.append(f"{provider_id}: macro global deadline exceeded")
    pool.shutdown(wait=False, cancel_futures=True)
    if "cboe_volatility" in need:
        indices = values.pop("cboe_indices")
        vx = values.pop("cboe_vx")
        values["cboe_volatility"] = merge_cboe_volatility(indices, vx)
        child_health = [health["cboe_indices"], health["cboe_vx"]]
        errors = [row["last_fetch_error"] for row in child_health
                  if row.get("last_fetch_error")]
        successes = [row["last_success"] for row in child_health if row.get("last_success")]
        states = {row.get("circuit_state") for row in child_health}
        health["cboe_volatility"] = {
            "provider": "cboe_volatility",
            "status": "HEALTHY" if all(row.get("status") == "HEALTHY" for row in child_health)
                      else "DEGRADED" if any(row.get("status") in {"HEALTHY", "DEGRADED"}
                                             for row in child_health) else "UNAVAILABLE",
            "provider_status": values["cboe_volatility"]["status"],
            "fetched_at": now.isoformat(),
            "last_success": max(successes) if successes else None,
            "last_failure": max((row["last_failure"] for row in child_health
                                 if row.get("last_failure")), default=None),
            "last_fetch_error": "; ".join(errors) if errors else None,
            "circuit_state": "OPEN" if "OPEN" in states else
                             "HALF_OPEN" if "HALF_OPEN" in states else "CLOSED",
            "circuit_open": "OPEN" in states,
            "retry_at": max((row["retry_at"] for row in child_health
                             if row.get("retry_at")), default=None),
            "subproviders": {key: health[key] for key in ("cboe_indices", "cboe_vx")},
        }
    if "japan_rates" in need:
        mof = values.pop("japan_mof")
        boj = values.pop("japan_boj")
        values["japan_rates"] = merge_japan_market(mof, boj)
        child_keys = ("japan_mof", "japan_boj")
        child_health = [health[key] for key in child_keys]
        upstream = values["japan_rates"]["provider_health"]
        outer_errors = [row["last_fetch_error"] for row in child_health
                        if row.get("last_fetch_error")]
        upstream_errors = list((upstream.get("errors") or {}).values())
        successes = [row["last_success"] for row in child_health if row.get("last_success")]
        states = {row.get("circuit_state") for row in child_health}
        aggregate_status = values["japan_rates"]["status"]
        health["japan_rates"] = {
            "provider": "japan_rates",
            "status": "HEALTHY" if aggregate_status == "AVAILABLE" and not outer_errors else
                      "UNAVAILABLE" if aggregate_status == "UNAVAILABLE" else "DEGRADED",
            "provider_status": aggregate_status,
            "fetched_at": now.isoformat(),
            "last_success": max(successes) if successes else None,
            "last_failure": max((row["last_failure"] for row in child_health
                                 if row.get("last_failure")), default=None),
            "last_fetch_error": "; ".join(outer_errors + upstream_errors) or None,
            "circuit_state": "OPEN" if "OPEN" in states else
                             "HALF_OPEN" if "HALF_OPEN" in states else "CLOSED",
            "circuit_open": "OPEN" in states,
            "retry_at": max((row["retry_at"] for row in child_health
                             if row.get("retry_at")), default=None),
            "subproviders": {key: health[key] for key in child_keys},
        }
    return values, health, warnings
