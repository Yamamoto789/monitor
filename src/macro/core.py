"""Shared deterministic statistics for macro stress components."""

from __future__ import annotations

import math
from datetime import date, datetime
from statistics import mean, pstdev

from data_sources.observations import point_in_time_series
from data_sources.publication import normalize_utc
from macro.methodology import component_id, methodology_for


SOURCE_QUALITY_SCORES = {
    "official_public": 1.0,
    "official_public_close": 1.0,
    "official_public_settlement": 1.0,
    "official_public_proxy": 0.85,
    "official_public_current_vintage_release_lag_approximation": 0.8,
    "licensed": 0.9,
    "modeled": 0.6,
    "unknown": 0.5,
}


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return min(high, max(low, value))


def pit(rows: list[dict] | None, as_of: str) -> list[dict]:
    eligible = point_in_time_series(rows or [], as_of)
    as_of_day = calendar_day(as_of)
    output = []
    for row in eligible:
        copy = dict(row)
        fresh_days = (copy.get("metadata") or {}).get("fresh_days")
        if copy.get("published_at") and fresh_days is not None:
            age = (as_of_day - calendar_day(copy["published_at"])).days
            copy["age_days"] = age
            copy["stale"] = age > int(fresh_days)
            copy["freshness_score"] = observation_freshness_score(copy)
        output.append(copy)
    return output


def observation_freshness_score(row: dict) -> float | None:
    """Continuous 0-100 freshness score from explicit provider metadata."""
    explicit = row.get("freshness_score")
    if explicit is None:
        explicit = (row.get("metadata") or {}).get("freshness_score")
    if isinstance(explicit, (int, float)):
        return clamp(float(explicit))
    age = row.get("age_days")
    fresh_days = (row.get("metadata") or {}).get("fresh_days")
    if isinstance(age, (int, float)) and isinstance(fresh_days, (int, float)) and fresh_days > 0:
        if age <= fresh_days:
            return 100.0
        return clamp(100.0 - 50.0 * (float(age) - float(fresh_days)) / float(fresh_days))
    if isinstance(age, (int, float)) and age == 0 and row.get("stale") is False:
        return 100.0
    return None


def freshness_contract(rows: list[dict]) -> dict:
    available = [row for row in rows if row.get("status") == "AVAILABLE"]
    scored = [(row, observation_freshness_score(row)) for row in available]
    scored = [(row, score) for row, score in scored if score is not None]
    if not scored:
        return {"status": "UNAVAILABLE", "score": None, "stale": None,
                "freshest_input": None, "stalest_input": None}
    score = mean(item[1] for item in scored)
    status = "FRESH" if score >= 80 else "WARNING" if score >= 50 else "STALE"
    def detail(item):
        row, row_score = item
        return {"series_id": row.get("series_id"), "score": row_score,
                "age_days": row.get("age_days"),
                "available_at": row.get("available_at") or row.get("published_at")}
    return {
        "status": status, "score": score, "stale": status == "STALE",
        "freshest_input": detail(max(scored, key=lambda item: item[1])),
        "stalest_input": detail(min(scored, key=lambda item: item[1])),
    }


def values(rows: list[dict] | None, as_of: str) -> list[float]:
    return [float(row["value"]) for row in pit(rows, as_of) if row.get("value") is not None]


def percentile(value: float | None, sample: list[float], *, absolute: bool = False) -> float | None:
    if value is None:
        return None
    clean = sorted(abs(float(item)) if absolute else float(item) for item in sample
                   if item is not None and math.isfinite(float(item)))
    if not clean:
        return None
    target = abs(value) if absolute else value
    return 100 * (sum(item < target for item in clean) + .5 * sum(item == target for item in clean)) / len(clean)


def zscore(value: float | None, sample: list[float]) -> float | None:
    if value is None:
        return None
    clean = [float(item) for item in sample if item is not None and math.isfinite(float(item))]
    deviation = pstdev(clean) if len(clean) > 1 else 0.0
    return (value - mean(clean)) / deviation if deviation else 0.0


def change(sample: list[float], sessions: int) -> float | None:
    return sample[-1] - sample[-1 - sessions] if len(sample) > sessions else None


def pct_change(sample: list[float], sessions: int) -> float | None:
    if len(sample) <= sessions or not sample[-1 - sessions]:
        return None
    return sample[-1] / sample[-1 - sessions] - 1


def rolling_mean(sample: list[float], window: int) -> float | None:
    return mean(sample[-window:]) if len(sample) >= window else None


def direction(delta: float | None, *, inverse: bool = False) -> str:
    if delta is None:
        return "UNAVAILABLE"
    signed = -delta if inverse else delta
    return "RISING" if signed > 0 else "FALLING" if signed < 0 else "STABLE"


def level(score: float | None) -> str:
    if score is None:
        return "UNAVAILABLE"
    return "LOW" if score < 25 else "MEDIUM" if score < 50 else "HIGH" if score < 75 else "EXTREME"


def window_label(count: int, frequency: str = "daily") -> str:
    years = count / (252 if frequency == "daily" else 52 if frequency == "weekly" else 12)
    for target in (10, 5, 3, 1):
        if years >= target:
            return f"{target}Y"
    return f"{count} observations"


def metric(value: float | None, sample: list[float], *, units: str, direction_delta: float | None,
           frequency: str = "daily", inverse_stress: bool = False) -> dict:
    rank = percentile(value, sample)
    stress_rank = (100 - rank) if inverse_stress and rank is not None else rank
    return {
        "value": value, "units": units, "direction": direction(direction_delta, inverse=inverse_stress),
        "historical_percentile": rank, "stress_percentile": stress_rank,
        "z_score": zscore(value, sample), "historical_window": window_label(len(sample), frequency),
        "observations": len(sample),
    }


def weighted_score(components: dict[str, float | None], weights: dict[str, float]) -> tuple[float | None, dict]:
    available = {name: float(value) for name, value in components.items()
                 if value is not None and name in weights}
    denominator = sum(weights[name] for name in available)
    score = (sum(available[name] * weights[name] for name in available) / denominator
             if denominator else None)
    return score, {
        "configured_weights": weights,
        "effective_weights": {name: weights[name] / denominator for name in available} if denominator else {},
        "available_components": sorted(available),
        "missing_components": [name for name in weights if name not in available],
    }


def component(name: str, score: float | None, *, direction_value: str, metrics: dict,
              observations: list[dict], assumptions: list[str], limitations: list[str],
              status: str | None = None) -> dict:
    latest = max((row for row in observations if row.get("status") == "AVAILABLE"
                  and (row.get("available_at") or row.get("published_at"))),
                 key=lambda row: normalize_utc(
                     row.get("available_at") or row.get("published_at")).timestamp(),
                 default=None)
    status = status or ("AVAILABLE" if score is not None else "UNAVAILABLE")
    method = methodology_for(name)
    expected = sorted({series_id for formula in method.get("formulae", [])
                       for series_id in formula.get("series", [])})
    observed = {str(row.get("series_id")) for row in observations
                if row.get("status") == "AVAILABLE" and row.get("series_id")}
    freshness = freshness_contract(observations)
    stale = {str(row.get("series_id")) for row in observations
             if row.get("status") == "AVAILABLE"
             and observation_freshness_score(row) is not None
             and observation_freshness_score(row) < 50 and row.get("series_id")}
    available_count = len(set(expected) & observed) if expected else len(observed)
    expected_count = len(expected) if expected else len(observed)
    completeness = available_count / expected_count if expected_count else (1.0 if score is not None else 0.0)
    available_rows = [row for row in observations if row.get("status") == "AVAILABLE"]
    source_quality_score = (100 * mean(SOURCE_QUALITY_SCORES.get(
        str(row.get("quality") or "unknown"), SOURCE_QUALITY_SCORES["unknown"])
        for row in available_rows) if available_rows else None)
    missing = [series_id for series_id in expected if series_id not in observed]
    availability = "AVAILABLE" if completeness == 1 and score is not None else "PARTIAL" if score is not None else "UNAVAILABLE"
    return {
        "id": component_id(name), "name": name, "status": status,
        "availability": availability,
        "score": score, "level": level(score),
        "direction": direction_value, "metrics": metrics,
        "observation_date": latest.get("observation_date") if latest else None,
        "published_at": latest.get("published_at") if latest else None,
        "available_at": ((latest.get("available_at") or latest.get("published_at"))
                         if latest else None),
        "publication_quality": ((latest.get("publication_quality")
                                 or (latest.get("metadata") or {}).get("publication_quality"))
                                if latest else "UNKNOWN"),
        "publication_policy": ((latest.get("metadata") or {}).get("publication_policy")
                               if latest else None),
        "source": latest.get("source") if latest else None,
        "source_url": latest.get("source_url") if latest else None,
        "frequency": latest.get("frequency") if latest else None,
        "units": sorted({row.get("units") for row in observations if row.get("units")}),
        "assumptions": assumptions, "limitations": limitations,
        "heuristic_status": "HEURISTIC_UNCALIBRATED" if score is not None else "NOT_SCORED",
        "methodology": method,
        "completeness": completeness * 100,
        "source_quality": source_quality_score,
        "input_counts": {"expected": expected_count, "available": available_count,
                         "missing": len(missing), "stale": len(stale)},
        "missing_inputs": missing, "stale_inputs": sorted(stale),
        "freshness": {**freshness, "age_days": latest.get("age_days") if latest else None},
        "unavailable_is_not_neutral": True,
    }


def calendar_day(value: str) -> date:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
