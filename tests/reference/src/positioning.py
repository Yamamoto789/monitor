"""Market participant, leverage and flow context independent of option-chain math.

This module deliberately does not convert positioning into a directional trading
probability.  It standardises observations, historical context and unwind progress
so that downstream research can test those relationships without look-ahead claims.
"""

from __future__ import annotations

from typing import Any
import math
from market_stats import midrank_ratio
from statistics import mean, median, pstdev


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def historical_statistics(current: float | None, history: list, minimum_history: int = 5) -> dict:
    """Return transparent percentile/z-score statistics without synthetic history."""
    current_value = _number(current)
    values = []
    for item in history or []:
        candidate = item.get("value") if isinstance(item, dict) else item
        candidate = _number(candidate)
        if candidate is not None:
            values.append(candidate)
    result: dict = {
        "sample_size": len(values),
        "minimum_history": minimum_history,
        "status": "insufficient_history",
        "percentile": None,
        "zscore": None,
        "mean": None,
        "standard_deviation": None,
    }
    if current_value is None or not values:
        return result
    result["mean"] = mean(values)
    result["standard_deviation"] = pstdev(values) if len(values) > 1 else 0.0
    if len(values) < minimum_history:
        return result
    result["percentile"] = midrank_ratio(current_value, values)
    if result["standard_deviation"]:
        result["zscore"] = (
            current_value - result["mean"]
        ) / result["standard_deviation"]
    result["status"] = "available"
    return result


def estimate_unwind_progress(peak: float | None, current: float | None, baseline: float | None) -> dict:
    """Estimate distance travelled from a leverage peak to a stated baseline.

    This reproduces the transparent part of the JPM-style framing.  It is not the
    bank's proprietary progress estimate and must not be labelled as such.
    """
    peak_value, current_value, baseline_value = map(_number, (peak, current, baseline))
    if peak_value is None or current_value is None or baseline_value is None:
        return {"status": "unavailable", "progress": None,
                "reason": "peak、current、baseline 必須都是有限數值"}
    distance = peak_value - baseline_value
    if distance <= 0:
        return {"status": "unavailable", "progress": None,
                "reason": "peak 必須高於正常化 baseline"}
    raw = (peak_value - current_value) / distance
    return {
        "status": "available",
        "progress": min(1.0, max(0.0, raw)),
        "raw_progress": raw,
        "peak": peak_value,
        "current": current_value,
        "baseline": baseline_value,
        "method": "(peak-current)/(peak-baseline)",
        "is_jpm_proprietary_estimate": False,
    }


def classify_unwind(progress: float | None, thresholds: dict | None = None) -> str:
    value = _number(progress)
    if value is None:
        return "unknown"
    thresholds = thresholds or {
        "early_deleveraging_max": 0.5,
        "late_deleveraging_min": 0.8,
    }
    if value >= 1.0:
        return "positioning_normalized"
    if value >= thresholds["late_deleveraging_min"]:
        return "late_deleveraging"
    if value > thresholds["early_deleveraging_max"]:
        return "mid_deleveraging"
    if value > 0:
        return "early_deleveraging"
    return "leverage_peak_or_build_up"


def summarize_korea_retail_leverage(observations: list[dict]) -> dict | None:
    """Summarise KimPremium-derived KR metrics without globalising KR thresholds."""
    by_metric = {item.get("metric_id"): item for item in observations}
    relevant_ids = {
        "kr.retail_margin_to_deposits",
        "kr.retail_leverage_thermometer",
        "kr.forced_liquidation_to_unsettled",
        "kr.forced_liquidation_5d_mean",
    }
    if not relevant_ids.intersection(by_metric):
        return None

    def value(metric_id: str) -> float | None:
        return _number(by_metric.get(metric_id, {}).get("value"))

    thermometer = value("kr.retail_leverage_thermometer")
    liquidation_ratio = value("kr.forced_liquidation_to_unsettled")
    level = "normal"
    reasons = []
    if thermometer is not None and thermometer > 0.45:
        level = "critical"
        reasons.append("韓國槓桿溫度計高於 45%")
    elif thermometer is not None and thermometer > 0.40:
        level = "warning"
        reasons.append("韓國槓桿溫度計高於 40%")
    if liquidation_ratio is not None and liquidation_ratio >= 0.10:
        level = "critical"
        reasons.append("強平／未收比率達到 10% 爆倉日門檻")

    r2_observation = by_metric.get("kr.retail_margin_to_deposits", {})
    return {
        "market_scope": "KR_EQUITY_only",
        "status": level,
        "reasons": reasons or ["未觸發 KimPremium 的韓國市場門檻"],
        "metrics": {
            "leverage_thermometer": thermometer,
            "margin_to_deposits": value("kr.retail_margin_to_deposits"),
            "margin_to_deposits_percentile_10y": _number(
                r2_observation.get("provider_percentile_10y")
            ),
            "forced_liquidation_to_unsettled": liquidation_ratio,
            "forced_liquidation_5d_mean_bn_krw": value(
                "kr.forced_liquidation_5d_mean"
            ),
        },
        "thresholds": {
            "thermometer_warning": 0.40,
            "thermometer_critical": 0.45,
            "liquidation_event": 0.10,
        },
        "interpretation": (
            "韓國散戶融資與槓桿 ETF 的市場結構背景；只作 positioning context，"
            "不直接改寫期權方向概率。"
        ),
        "cross_market_limit": (
            "門檻依韓國散戶主導的制度與樣本建立；美國等市場應使用 FINRA、CFTC、"
            "期權客戶分類與 ETF flow 的本地分位，不可照搬。"
        ),
    }


def enrich_observation(observation: dict, minimum_history: int = 5) -> dict:
    required = ("metric_id", "participant", "channel", "as_of", "source_id")
    missing = [field for field in required if not observation.get(field)]
    if missing:
        raise ValueError(f"positioning observation 缺少欄位: {', '.join(missing)}")

    result = dict(observation)
    value = _number(result.get("value"))
    numerator = _number(result.get("numerator"))
    denominator = _number(result.get("denominator"))
    if value is None and numerator is not None and denominator not in (None, 0):
        value = numerator / denominator
        result["value_method"] = "numerator/denominator"
    result["value"] = value

    history = result.pop("history", []) or []
    if history:
        result["history_statistics"] = historical_statistics(
            value, history, minimum_history)
        prior = history[-1].get("value") if isinstance(history[-1], dict) else history[-1]
        prior = _number(prior)
        result["change_from_prior"] = (
            value - prior if value is not None and prior is not None else None
        )
    else:
        result.setdefault("history_statistics", {
            "status": "not_supplied", "sample_size": 0,
            "minimum_history": minimum_history, "percentile": None, "zscore": None,
        })

    if result.get("peak") is not None or result.get("baseline") is not None:
        result["unwind"] = estimate_unwind_progress(
            result.get("peak"), value, result.get("baseline"))

    result.setdefault("unit", "ratio")
    result.setdefault("frequency", "unknown")
    result.setdefault("observed_or_proxy", "proxy")
    result.setdefault("risk_direction", "context_only")
    result.setdefault("limitations", [])
    return result


def build_positioning_context(
    market: str,
    symbol: str | None,
    observations: list[dict],
    source_statuses: list[dict],
    *,
    minimum_history: int = 5,
    unwind_thresholds: dict | None = None,
) -> dict:
    enriched = [enrich_observation(item, minimum_history) for item in observations]
    participants: dict[str, list] = {}
    channels: dict[str, list] = {}
    for item in enriched:
        participants.setdefault(item["participant"], []).append(item["metric_id"])
        channels.setdefault(item["channel"], []).append(item["metric_id"])

    progresses = [
        item.get("unwind", {}).get("progress")
        for item in enriched
        if item.get("unwind", {}).get("status") == "available"
    ]
    progresses = [value for value in progresses if value is not None]
    implemented = sum(
        status.get("implementation_status") == "implemented"
        for status in source_statuses
    )
    available_sources = sum(status.get("runtime_status") == "available"
                            for status in source_statuses)
    coverage_ratio = available_sources / len(source_statuses) if source_statuses else 0.0
    stale_sources = sum(status.get("runtime_status") == "stale" for status in source_statuses)
    error_sources = sum(status.get("runtime_status") == "unavailable" for status in source_statuses)
    aggregate_allowed = (
        coverage_ratio >= 0.70 and available_sources >= 4 and stale_sources == 0
    )
    aggregate_progress = median(progresses) if progresses and aggregate_allowed else None
    if enriched and available_sources:
        status = "DEGRADED" if stale_sources or error_sources else (
            "COMPLETE" if available_sources == len(source_statuses) else "PARTIAL"
        )
    else:
        status = "UNAVAILABLE"

    as_of_values = sorted(str(item["as_of"]) for item in enriched if item.get("as_of"))
    result = {
        "schema_version": "positioning-context/1.0",
        "market": market,
        "symbol": symbol,
        "as_of": as_of_values[-1] if as_of_values else None,
        "status": status,
        "state_summary": {
            "deleveraging_state": classify_unwind(
                aggregate_progress, unwind_thresholds),
            "median_unwind_progress": aggregate_progress,
            "progress_metric_count": len(progresses),
            "aggregate_allowed": aggregate_allowed,
            "interpretation": (
                "覆蓋未達 70%、少於 4 個 live 核心渠道或有 stale 時，"
                "不產生全市場去槓桿完成百分比；此層也不是價格方向或勝率預測。"
            ),
        },
        "participants": participants,
        "transmission_channels": channels,
        "observations": enriched,
        "source_coverage": {
            "configured": len(source_statuses),
            "implemented": implemented,
            "available_now": available_sources,
            "available_channels": available_sources,
            "total_channels": len(source_statuses),
            "coverage_ratio": coverage_ratio,
            "confidence": "high" if status == "COMPLETE" else (
                "medium" if aggregate_allowed else ("low" if available_sources else "none")
            ),
            "stale_channels": stale_sources,
            "sources": source_statuses,
        },
        "model_boundaries": [
            "不同頻率的資料保留各自 as_of，不做偽同步。",
            "私有資料的公開代理必須標成 proxy，不能標成原始觀測。",
            "positioning context 不直接改寫期權日內概率；需另行歷史校準。",
        ],
    }
    korea_retail = summarize_korea_retail_leverage(enriched)
    if korea_retail is not None:
        result["korea_retail_leverage"] = korea_retail
    return result
