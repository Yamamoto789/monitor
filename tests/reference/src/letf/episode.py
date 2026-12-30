"""Reproducible leverage episodes: baseline, peak and deleveraging progress."""

from __future__ import annotations

import math
from statistics import median

from letf.methodology import episode_parameters
from letf.windows import percentile


def deleveraging_progress(baseline: float | None, peak: float | None, current: float | None) -> float | None:
    if baseline is None or peak is None or current is None or peak <= baseline:
        return None
    return min(100.0, max(0.0, 100.0 * (peak - current) / (peak - baseline)))


def remaining_overhang(baseline: float | None, current: float | None) -> float | None:
    if baseline is None or current is None:
        return None
    return max(current - baseline, 0.0)


def peak_reduction(values: list[float | None], sessions: int | None = None) -> float | None:
    clean = [value for value in (values[-sessions:] if sessions else values)
             if value is not None and math.isfinite(value)]
    peak = max(clean, default=0)
    return 100.0 * (peak - clean[-1]) / peak if peak > 0 else None


def progress_velocity(progress_values: list[float | None], sessions: int) -> float | None:
    if sessions < 1 or len(progress_values) <= sessions:
        return None
    current, prior = progress_values[-1], progress_values[-sessions - 1]
    return current - prior if current is not None and prior is not None else None


def _find_start(values: list[float], params: dict, scan: dict) -> tuple[int | None, float | None]:
    """Return the first session of the episode and its fixed baseline."""
    minimum, lookback = int(params["minimum_history_sessions"]), int(params["baseline_lookback_sessions"])
    if "start_index" not in scan:
        for index in range(scan.get("next_index", minimum), len(values)):
            scan["next_index"] = index + 1
            prior = values[max(0, index - lookback):index]
            baseline = median(prior) if prior else 0
            if baseline <= 0:
                continue
            drawup = (values[index] / baseline - 1) * 100
            if drawup < float(params["minimum_drawup_from_baseline_pct"]):
                continue
            rank = percentile(values[index], values[:index + 1])
            if rank is not None and rank >= float(params["building_percentile"]):
                scan.update(start_index=index, baseline_value=baseline)
                break
    return scan.get("start_index"), scan.get("baseline_value")


def _peak_versions(history: list[dict], values: list[float], start: int) -> list[dict]:
    """List every new high since the episode started."""
    versions: list[dict] = []
    highest = -math.inf
    for index in range(start, len(values)):
        if values[index] > highest:
            highest = values[index]
            versions.append({"version": len(versions) + 1,
                             "peak_date": history[index]["date"], "peak_value": highest})
    return versions


def _episode_state(history: list[dict], values: list[float], *, peak_value: float, after_peak: bool,
                   progress: float | None, overhang: float, params: dict) -> str:
    current = values[-1]
    flows = [row["capital_flow_usd"] for row in history[-int(params["releveraging_flow_sessions"]):]
             if row.get("capital_flow_usd") is not None]
    recent_flow = sum(flows)
    rising = len(values) > 1 and current > values[-2]
    peak_floor = peak_value * (1 - float(params["peak_tolerance_pct"]) / 100)
    if progress is not None and progress >= float(params["complete_progress_pct"]) and overhang == 0:
        return "COMPLETE"
    if after_peak and rising and recent_flow > 0:
        return "RELEVERAGING"
    if current < peak_floor and recent_flow < 0:
        return "DELEVERAGING"
    return "BUILDING" if current >= peak_floor and not after_peak else "PEAKED"


def detect_episode(history: list[dict], *, underlying_key: str, config: dict | None = None,
                   scan: dict | None = None) -> dict:
    """Detect a reproducible episode using only observations available so far.

    ``scan`` is an optional memo for callers that replay growing prefixes of one
    history: the start test of a session never depends on later sessions.
    """
    params = episode_parameters(config)
    lookback = int(params["baseline_lookback_sessions"])
    values = [row["capital_stock_usd"] for row in history]
    output = {
        "baseline_method": f"TRAILING_MEDIAN_{lookback}D",
        "baseline_window_start": None, "baseline_window_end": None,
        "baseline_value": None, "baseline_observation_count": 0,
        "baseline_methodology_version": params["methodology_version"],
        "deleveraging_progress_pct": None,
        "methodology_version": params["methodology_version"],
        "calibration_status": params["calibration_status"],
    }
    if not values:
        return {**output, "episode_state": "UNAVAILABLE"}
    start, baseline = _find_start(values, params, {} if scan is None else scan)
    episode_values = values[start or 0:]
    current, peak_value = values[-1], max(episode_values)
    peak_index = (start or 0) + episode_values.index(peak_value)
    output.update({
        "underlying_key": underlying_key,
        # Kept for response compatibility, deliberately null because the
        # baseline is a window statistic rather than one day's observation.
        "baseline_date": None,
        "peak_date": history[peak_index]["date"],
        "peak_value": peak_value,
        "current_value": current,
        "peak_to_current_reduction_pct": peak_reduction(episode_values),
    })
    if start is None:
        enough = len(values) >= int(params["minimum_history_sessions"])
        return {**output,
                "episode_id": None,
                "episode_state": "NORMAL" if enough else "UNAVAILABLE",
                "remaining_overhang_usd": None,
                "remaining_overhang_pct_of_peak_excess": None,
                "baseline_status": "UNAVAILABLE_NOT_DEFENSIBLE"}
    window = history[max(0, start - lookback):start]
    progress = deleveraging_progress(baseline, peak_value, current)
    overhang = remaining_overhang(baseline, current)
    if overhang is None:
        raise ValueError("An active episode requires a baseline and current exposure")
    peak_excess = peak_value - baseline
    return {**output,
            "episode_id": f"{underlying_key}-{history[start]['date']}",
            "episode_start": history[start]["date"],
            "episode_state": _episode_state(
                history, values, peak_value=peak_value, after_peak=peak_index < len(values) - 1,
                progress=progress, overhang=overhang, params=params),
            "baseline_window_start": window[0]["date"],
            "baseline_window_end": window[-1]["date"],
            "baseline_value": baseline,
            "baseline_observation_count": len(window),
            "peak_versions": _peak_versions(history, values, start),
            "deleveraging_progress_pct": progress,
            "remaining_overhang_usd": overhang,
            "remaining_overhang_pct_of_peak_excess": (
                100.0 * overhang / peak_excess if peak_excess > 0 else None),
            "baseline_status": "FIXED_FOR_EPISODE",
            "heuristic_parameters": {key: value for key, value in params.items()
                                     if key not in {"methodology_version", "calibration_status"}}}
