"""Backtest and calibration metrics for saved intraday outlook observations."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def calibration_metrics(observations: list[dict], include_regimes: bool = True) -> dict:
    valid = [row for row in observations if isinstance(row.get("actual_close"), (int, float))]
    if not valid:
        return {
            "observations": 0, "range_90_coverage": None, "range_50_coverage": None,
            "touch_brier_score": None, "most_likely_close_mae": None,
            "stale_quote_ratio": None, "missing_chain_ratio": None, "by_regime": {},
        }
    brier = []
    for row in valid:
        outcomes = row.get("touch_outcomes", {})
        for key, probability in row.get("touch_probabilities", {}).items():
            if key in outcomes and isinstance(probability, (int, float)):
                outcome = 1.0 if outcomes[key] else 0.0
                brier.append((probability - outcome) ** 2)
    in_range = lambda row, key: (
        isinstance(row.get(key), (list, tuple)) and len(row[key]) == 2
        and row[key][0] <= row["actual_close"] <= row[key][1]
    )
    likely_errors = [
        abs(row["most_likely_close"] - row["actual_close"])
        for row in valid if isinstance(row.get("most_likely_close"), (int, float))
    ]
    output: dict = {
        "observations": len(valid),
        "range_90_coverage": _mean([float(in_range(row, "range_90")) for row in valid]),
        "range_50_coverage": _mean([float(in_range(row, "range_50")) for row in valid]),
        "touch_brier_score": _mean(brier),
        "most_likely_close_mae": _mean(likely_errors),
        "stale_quote_ratio": _mean([float(bool(row.get("quote_stale"))) for row in valid]),
        "missing_chain_ratio": _mean([float(bool(row.get("chain_missing"))) for row in valid]),
        "by_regime": {},
        "targets": {"range_90_coverage": 0.90, "range_50_coverage": 0.50, "touch_brier_score": "lower_is_better"},
    }
    if include_regimes:
        for regime in sorted({row.get("regime", "unknown") for row in valid}):
            nested = calibration_metrics([row for row in valid if row.get("regime", "unknown") == regime], False)
            nested.pop("by_regime", None)
            output["by_regime"][regime] = nested
    return output


def load_observations(path: Path) -> list[dict]:
    if not path.exists():
        return []
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return payload
    if str(payload.get("schema_version", "")).startswith("forecast-observation/"):
        return [payload]
    return payload.get("observations", [])


def calibrate_file(path: Path) -> dict:
    return {"source_file": str(path), **calibration_metrics(load_observations(path))}


def _contains(value: float, interval: list | tuple | None) -> bool | None:
    if not (isinstance(interval, (list, tuple)) and len(interval) == 2):
        return None
    low, high = interval
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        return None
    return low <= value <= high


def settled_review(observation: dict, base_review: dict) -> dict:
    """Summarize one settled forecast for the dashboard's post-close review."""
    actual_close = observation.get("actual_close")
    if not isinstance(actual_close, (int, float)) or actual_close <= 0:
        return base_review
    most_likely = observation.get("most_likely_close")
    error = (
        actual_close - most_likely
        if isinstance(most_likely, (int, float))
        else None
    )
    probabilities = observation.get("touch_probabilities", {})
    outcomes = observation.get("touch_outcomes", {})
    scored = [
        (float(probability), 1.0 if outcomes[key] else 0.0)
        for key, probability in probabilities.items()
        if key in outcomes and isinstance(probability, (int, float))
    ]
    forecast = {
        "available": True,
        "status": "settled",
        "timestamp": observation.get("forecast_timestamp"),
        "spot_at_forecast": observation.get("spot_at_forecast"),
        "range_90": observation.get("range_90"),
        "range_50": observation.get("range_50"),
        "most_likely_close": most_likely,
        "inside_range_90": _contains(actual_close, observation.get("range_90")),
        "inside_range_50": _contains(actual_close, observation.get("range_50")),
        "error_points": round(error, 6) if error is not None else None,
        "absolute_error_points": round(abs(error), 6) if error is not None else None,
        "error_percent": round(error / actual_close, 8) if error is not None else None,
        "post_forecast_high": observation.get("actual_post_forecast_high"),
        "post_forecast_low": observation.get("actual_post_forecast_low"),
        "touch_evaluated": len(scored),
        "touch_hit_count": sum(int(outcome) for _, outcome in scored),
        "touch_brier_score": (
            round(sum((probability - outcome) ** 2 for probability, outcome in scored) / len(scored), 8)
            if scored else None
        ),
        "settled_at": observation.get("settled_at"),
        "message": "已以實際收盤與收盤後高低價結算最後一次盤中預測。",
    }
    actual = {**base_review.get("actual", {}), "close": actual_close}
    return {
        **base_review,
        "status": "settled",
        "actual": actual,
        "forecast": forecast,
        "message": "今日交易已結束；以收盤前最後預測與實際收盤進行日終回顧。",
    }


def latest_settled_observation(
    calibration_dir: Path, symbol: str, session_date: str | None
) -> dict | None:
    if not session_date:
        return None
    settled_path = calibration_dir / "settled" / f"{symbol.upper()}-{session_date}.json"
    if settled_path.exists():
        rows = load_observations(settled_path)
        if rows:
            return rows[-1]
    rows = [
        row for row in load_observations(calibration_dir / f"{symbol.upper()}.jsonl")
        if str(row.get("forecast_timestamp", ""))[:10] == session_date
        and isinstance(row.get("actual_close"), (int, float))
    ]
    return rows[-1] if rows else None


def attach_post_close_review(report: dict, calibration_dir: Path) -> dict:
    """Attach a matching settled forecast when the report represents a closed session."""
    outlook = report.get("intraday_outlook", {})
    if outlook.get("session", {}).get("state") != "closed":
        return report
    base = outlook.get("post_close_review") or {
        "status": "close_only",
        "session_date": outlook.get("session", {}).get("session_date"),
        "snapshot_timestamp": report.get("timestamp"),
        "actual": {
            "close": report.get("underlying_price"),
            "high": outlook.get("session", {}).get("high"),
            "low": outlook.get("session", {}).get("low"),
            "previous_close": outlook.get("session", {}).get("previous_close"),
            "source": "post_close_underlying_snapshot",
            "label": (
                report.get("provenance", {}).get("analysis_price", {}).get("label")
                or "收盤快照價"
            ),
        },
        "forecast": {"available": False, "status": "not_matched"},
    }
    observation = latest_settled_observation(
        calibration_dir, str(report.get("symbol", "")), base.get("session_date"))
    outlook["post_close_review"] = settled_review(observation, base) if observation else base
    return report


def observation_from_report(report: dict) -> dict:
    """Freeze a schema-v2 forecast before its session outcome is known."""
    outlook = report.get("intraday_outlook", {})
    if outlook.get("status") != "available":
        raise ValueError("intraday_outlook is unavailable; no forecast can be recorded")
    probabilities, touch_levels = {}, {}
    for index, row in enumerate(outlook.get("level_probabilities", [])):
        # Whole-session settlement high/low can score a future touch safely only
        # when the level had not already been touched at forecast time.
        if row.get("already_touched_in_session") is True:
            continue
        key = f"{row.get('type', 'level')}:{row.get('price')}:{index}"
        probabilities[key] = row.get("future_touch_probability", row.get("touch_probability"))
        touch_levels[key] = {
            "type": row.get("type"), "label": row.get("label"), "price": row.get("price")
        }
    quality = report.get("data_quality", {})
    return {
        "schema_version": "forecast-observation/1.0",
        "instrument_id": report.get("instrument_id"),
        "symbol": report.get("symbol"),
        "forecast_timestamp": report.get("timestamp"),
        "recorded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "spot_at_forecast": report.get("underlying_price"),
        "range_90": outlook.get("range_90"),
        "range_50": outlook.get("range_50"),
        "most_likely_close": outlook.get("most_likely_close"),
        "touch_probabilities": probabilities,
        "touch_levels": touch_levels,
        "regime": outlook.get("simulation", {}).get("dealer_gamma_regime", "unknown"),
        "quote_stale": bool(quality.get("stale")),
        "chain_missing": not bool(quality.get("contract_count")),
        "actual_close": None,
        "actual_post_forecast_high": None,
        "actual_post_forecast_low": None,
        "touch_outcomes": {},
        "settled_at": None,
    }


def settle_observation(
    observation: dict, *, actual_close: float, post_forecast_high: float, post_forecast_low: float
) -> dict:
    """Attach the close and post-snapshot extrema for future-touch scoring."""
    if (actual_close <= 0 or post_forecast_high <= 0 or post_forecast_low <= 0
            or post_forecast_low > post_forecast_high):
        raise ValueError("actual close/post-forecast high/low must be positive and low <= high")
    spot = observation.get("spot_at_forecast")
    if not isinstance(spot, (int, float)) or spot <= 0:
        raise ValueError("forecast observation is missing spot_at_forecast")
    outcomes = {}
    for key, level in observation.get("touch_levels", {}).items():
        price = level.get("price")
        if isinstance(price, (int, float)):
            outcomes[key] = post_forecast_high >= price if price >= spot else post_forecast_low <= price
    return {
        **observation,
        "actual_close": actual_close,
        "actual_post_forecast_high": post_forecast_high,
        "actual_post_forecast_low": post_forecast_low,
        "touch_outcomes": outcomes,
        "settled_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def write_observation(path: Path, observation: dict, *, append: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(observation, ensure_ascii=False)
    if append:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(payload + "\n")
    else:
        path.write_text(payload + "\n", encoding="utf-8")
    return path
