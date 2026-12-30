"""Projections of a calculated dataset for each consumer.

Nothing here recalculates a metric: every figure is read from the dataset
returned by ``single_stock_leverage.calculate_dataset``.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import date
from typing import NamedTuple

from letf.records import LIQUIDITY_FIELDS, canonical_key


class _Ranking(NamedTuple):
    key: Callable[[dict], float | None]
    descending: bool = True
    # Rows are eligible when this holds; by default, when the key is known.
    eligible: Callable[[dict], bool] | None = None


def _scenario(row: dict, shock_pct: float) -> dict:
    return next((item for item in row["scenarios"] if item["scenario_pct"] == shock_pct), {})


def _pressure(shock_pct: float) -> Callable[[dict], float | None]:
    return lambda row: _scenario(row, shock_pct).get("rebalance_pressure_ratio")


def _half_liquidity_sigma(row: dict) -> float | None:
    return next((item["stress_distance_sigma"] for item in row["mechanical_stress_distances"]
                 if item["stress_fraction"] == .5), None)


RANKINGS = {
    "highest_footprint": _Ranking(lambda row: row["exposure_footprint"]["value"]),
    "highest_remaining_overhang": _Ranking(lambda row: row["episode"]["remaining_overhang_usd"]),
    "fastest_deleveraging": _Ranking(lambda row: row["episode"]["deleveraging_progress_pct"]),
    "strongest_releveraging": _Ranking(
        lambda row: row["capital_flow_5d_usd"],
        eligible=lambda row: row["episode"]["episode_state"] == "RELEVERAGING"),
    "largest_5d_redemption": _Ranking(lambda row: row["capital_flow_5d_usd"], descending=False),
    "highest_gross_leverage": _Ranking(lambda row: row["gross_target_exposure_usd"]),
    "highest_minus_1pct_pressure": _Ranking(_pressure(-1.0)),
    "highest_minus_2pct_pressure": _Ranking(_pressure(-2.0)),
    "highest_minus_3pct_pressure": _Ranking(_pressure(-3.0)),
    "strongest_redemption_acceleration": _Ranking(
        lambda row: row["flow_acceleration_usd_per_session"], descending=False),
    "nearest_stress_distance": _Ranking(_half_liquidity_sigma, descending=False),
}


def _compact(row: dict) -> dict:
    episode, minus_two = row["episode"], _scenario(row, -2.0)
    return {
        **{field: row[field] for field in (
            "underlying_key", "as_of", "historical_cost_capital_stock_usd",
            "gross_target_exposure_usd", "exposure_footprint", "capital_flow_1d_usd",
            "capital_flow_5d_usd", "capital_flow_20d_usd", "remaining_overhang_percentile",
            "flow_acceleration_usd_per_session", "flow_state", "flow_regime",
            "rebalance_per_1pct_move_usd", "normalization_state", "coverage", "agent_event",
            "confidence")},
        **{field: episode[field] for field in (
            "episode_state", "deleveraging_progress_pct", "remaining_overhang_usd")},
        "progress_velocity_5d_pp": row["progress_velocity"]["5d_pp"],
        "redemption_intensity_5d": row["redemption_intensity"]["5d"],
        "stress_distance_50pct_sigma": _half_liquidity_sigma(row),
        "minus_2pct_rebalance_usd": minus_two.get("expected_rebalance_usd"),
        "minus_2pct_pressure_ratio": minus_two.get("rebalance_pressure_ratio"),
        "minus_2pct_pressure_percentile": minus_two.get("historical_percentile"),
    }


def _rank(rows: list[dict], ranking: _Ranking, limit: int = 5) -> list[dict]:
    scored = [(ranking.key(row), row) for row in rows
              if ranking.eligible is None or ranking.eligible(row)]
    if ranking.eligible is None:
        scored = [(value, row) for value, row in scored if value is not None]
    scored.sort(key=lambda pair: float("-inf") if pair[0] is None else pair[0],
                reverse=ranking.descending)
    return [_compact(row) for _value, row in scored[:limit]]


def _total(values: list[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _average(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def build_summary(dataset: dict) -> dict:
    single = dataset.get("single_stock_etf") or []
    all_rows = dataset.get("underlyings") or []
    # One-day figures of an underlying whose latest session is older belong to
    # that older session and cannot be added to the current one.
    current_rows = [row for row in all_rows if row["as_of"] == dataset.get("as_of")]
    drivers = [{"underlying_key": row["underlying_key"],
                "what_changed": row["episode"]["episode_state"],
                "when": row["as_of"],
                "why": "capital-stock direction and split-adjusted creation/redemption",
                "formula": "CapitalStock_anchor + sum(Flow_t)",
                "source": [fund["source"] for fund in row["funds"]]}
               for row in single
               if row["episode"]["episode_state"] in {"DELEVERAGING", "RELEVERAGING"}]
    return {
        "schema_version": "leverage-summary/1.0",
        "as_of": dataset.get("as_of"),
        "status": dataset.get("status"),
        "leverage_stock": {
            "historical_cost_capital_stock_usd": _total(
                [row["historical_cost_capital_stock_usd"] for row in all_rows]),
            "gross_target_exposure_usd": _total([row["gross_target_exposure_usd"] for row in all_rows]),
            "finra_margin_debt": "AVAILABLE_VIA_LEGACY_US_LEVERAGE_ENDPOINT",
            "cftc_gross_exposure": "AVAILABLE_VIA_LEGACY_US_LEVERAGE_ENDPOINT",
        },
        "leverage_flow": {
            "letf_capital_flow_1d_usd": _total([row["capital_flow_1d_usd"] for row in current_rows]),
            "missing_is_neutral": False},
        "forced_mechanical_flow": {
            "letf_current_rebalance_usd": _total(
                [row["current_day_estimated_rebalance"]["expected_rebalance_usd"] for row in current_rows]),
            "observed_forced_liquidation": None,
            "warning": "Mechanical rebalance is not investor redemption or forced liquidation.",
        },
        "single_stock_etf": {name: _rank(single, ranking) for name, ranking in RANKINGS.items()},
        "alert": {"level": "warning" if drivers else "normal" if single else "unavailable",
                  "changed": bool(drivers), "drivers": drivers},
        "coverage": {"underlyings": len(all_rows), "single_stock_underlyings": len(single),
                     "capital_flow": _average([row["confidence"]["coverage"] for row in all_rows])},
        "freshness": {"score": _average([row["confidence"]["freshness"] for row in all_rows]),
                      "published_at": dataset.get("published_at")},
        "survivorship_bias_risk": dataset.get("survivorship_bias_risk", True),
    }


def health(dataset: dict) -> dict:
    rows = dataset.get("underlyings") or []
    return {
        "schema_version": "leverage-health/1.0",
        **{field: dataset.get(field) for field in (
            "status", "as_of", "published_at", "provider_type", "point_in_time", "ingestion", "reason")},
        "provider_diagnostics": dataset.get("provider_diagnostics", []),
        "underlying_count": len(rows),
        "stale_underlyings": [row["underlying_key"] for row in rows
                              if row["confidence"]["freshness"] < 1 or row["as_of"] != dataset.get("as_of")],
        "survivorship_bias_risk": dataset.get("survivorship_bias_risk", True),
    }


def _find(dataset: dict, underlying: str) -> tuple[dict, dict]:
    """Return one single-stock row, empty when unknown, and its lookup status."""
    key = underlying.upper()
    row = next((item for item in dataset.get("single_stock_etf") or [] if item["underlying_key"] == key), None)
    return row or {}, {"status": "AVAILABLE" if row else "UNAVAILABLE",
                       "reason": None if row else f"No point-in-time data for {key}"}


def select_single_stock(dataset: dict, underlying: str | None = None) -> dict:
    common = {"schema_version": "single-stock-etf/1.0", "as_of": dataset.get("as_of"),
              "methodology": dataset.get("methodology")}
    if underlying:
        row, lookup = _find(dataset, underlying)
        return {**common, **lookup, "underlying": row or None}
    return {**common, "status": dataset.get("status"),
            "data": dataset.get("single_stock_etf") or [], "sort_options": list(RANKINGS)}


def select_series(dataset: dict, underlying: str, since: str | None = None) -> dict:
    row, lookup = _find(dataset, underlying)
    series = row.get("series", [])
    if since:
        date.fromisoformat(since)
        series = [item for item in series if item["date"] >= since]
    return {"schema_version": "single-stock-etf-series/1.0", **lookup,
            "underlying_key": underlying.upper(), "as_of": row.get("as_of"),
            "data": deepcopy(series), "point_in_time": dataset.get("point_in_time")}


def select_events(dataset: dict, underlying: str | None = None) -> dict:
    rows = dataset.get("single_stock_etf") or []
    unique = {event["state_hash"]: event for row in rows for event in row["events"]
              if not underlying or row["underlying_key"] == underlying.upper()}
    events = sorted(unique.values(), key=lambda item: (item["data_as_of"], item["underlying"]))
    return {"schema_version": "leverage-events/1.0", "status": "AVAILABLE" if events else "UNAVAILABLE",
            "as_of": dataset.get("as_of"), "data": events,
            "deduplication": "state_hash", "no_notification": not events}


def select_state(dataset: dict, underlying: str) -> dict:
    row, lookup = _find(dataset, underlying)
    transition = row.get("normalization_transition")
    return {"schema_version": "leverage-state/1.0", **lookup,
            "underlying_key": underlying.upper(), "as_of": row.get("as_of"),
            "state": transition, "state_timestamp": row.get("as_of"),
            "input_snapshot_hash": (transition or {}).get("input_snapshot_hash"),
            "methodology_version": (dataset.get("methodology") or {}).get("methodology_version")}


def select_normalization(dataset: dict, underlying: str) -> dict:
    row, lookup = _find(dataset, underlying)
    return {"schema_version": "leverage-normalization/1.0", **lookup,
            "underlying_key": underlying.upper(), "as_of": row.get("as_of"),
            "normalization_state": row.get("normalization_state"),
            "evidence_matrix": row.get("normalization"),
            "transition": row.get("normalization_transition")}


def _leverage_stock(target: dict) -> dict:
    windows = target["percentile_windows"]
    ranks = {f"{name}_percentile_{span}": window["value"]
             for name, spans in windows.items() for span, window in spans.items()}
    return {
        **{field: target[field] for field in (
            "historical_cost_capital_stock_usd", "long_capital_stock_usd",
            "inverse_capital_stock_usd", "gross_capital_stock_usd", "gross_target_exposure_usd",
            "net_directional_exposure_usd", "capital_stock_percentile",
            "gross_exposure_percentile", "percentile_windows", "history_sessions")},
        "total_aum_usd": target["aum_usd"],
        "gross_leveraged_exposure_usd": target["gross_target_exposure_usd"],
        "change_1m_pct": target["capital_stock_change_1m_pct"],
        "change_3m_pct": target["capital_stock_change_3m_pct"],
        "direction": target["capital_stock_direction"],
        **ranks,
        # The unprefixed pair ranks gross exposure, the quantity in ``formula``.
        "percentile_5y": ranks["gross_exposure_percentile_5y"],
        "percentile_10y": ranks["gross_exposure_percentile_10y"],
        "percentile_basis": "gross_target_exposure_usd",
        "formula": "sum(AUM_i * abs(L_i))",
    }


def leveraged_etf_view(dataset: dict, *, target_underlying: str = "SPX") -> dict:
    """Project an already calculated dataset onto one target underlying."""
    if dataset["status"] != "AVAILABLE":
        return {**dataset, "target_underlying_key": target_underlying.upper()}
    key = canonical_key(target_underlying or "SPX")
    underlyings = dataset["underlyings"]
    target = next((row for row in underlyings if row["underlying_key"] == key), None)
    if target is None:
        return {
            "schema_version": dataset["schema_version"], "status": "UNAVAILABLE",
            "reason": f"No {key} leveraged ETFs are available",
            "target_underlying_key": key,
            "available_underlyings": [row["underlying_key"] for row in underlyings],
            "underlyings": underlyings, "methodology": dataset["methodology"],
        }
    scenarios = [{**row, "label": "Conditional Scenario Rebalance"} for row in target["scenarios"]]
    return {
        **dataset,
        "implementation": "versioned_per_underlying_core_v2",
        **{field: target[field] for field in (
            "as_of", "published_at", "aum_usd", "historical_cost_capital_stock_usd",
            "capital_flow_signal", "funds", "episode", "history_sessions")},
        "target_underlying_key": key,
        "target_underlying_group": f"{key}-linked" if target["underlying_class"] == "index" else key,
        "group_coverage": {
            **{f"{index}-linked": sum(row["underlying_key"] == index for row in underlyings)
               for index in ("SPX", "NDX", "SOX")},
            **{name: sum(row["underlying_class"] == name for row in underlyings)
               for name in ("single-stock", "other")}},
        "leverage_stock": _leverage_stock(target),
        "gross_leveraged_exposure_usd": target["gross_target_exposure_usd"],
        "estimated_net_capital_flow_usd": target["capital_flow_1d_usd"],
        "capital_flow_coverage": target["confidence"]["coverage"],
        "current_day_estimated_rebalance": {
            **target["current_day_estimated_rebalance"],
            "label": "Observed / Current-Day Estimated Rebalance"},
        "scenarios": scenarios,
        "aum_percentile": target.get("aum_percentile"),
        "rebalance_pressure_percentile": _scenario(target, -1.0).get("historical_percentile"),
        "liquidity_priority": [label for _field, label in LIQUIDITY_FIELDS],
        "limitations": [
            "AUM change is never treated as investor capital flow.",
            "Current-day rebalance uses the actual return of the same underlying.",
            "Scenario rebalance and liquidity capacity are isolated by underlying_key.",
            "Forced liquidation is unavailable unless a provider reports it explicitly.",
        ],
    }
