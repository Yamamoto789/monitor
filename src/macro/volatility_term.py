"""SPX implied-volatility term ratios and actual standard-month VX curve."""

from __future__ import annotations

from statistics import mean

from data_sources.cboe_volatility import select_standard_monthly_vx
from macro.core import clamp, component, direction, percentile, pit


def calculate_volatility_term(volatility: dict, as_of: str) -> dict:
    vix_rows, vix3m_rows = pit(volatility.get("vix", []), as_of), pit(volatility.get("vix3m", []), as_of)
    vix_by_day = {row["observation_date"]: row for row in vix_rows}
    vix3m_by_day = {row["observation_date"]: row for row in vix3m_rows}
    common = sorted(set(vix_by_day) & set(vix3m_by_day))
    ratios = [float(vix_by_day[day]["value"]) / float(vix3m_by_day[day]["value"])
              for day in common if float(vix3m_by_day[day]["value"])]
    contracts = select_standard_monthly_vx(volatility.get("vx_contracts", []), as_of)
    metrics: dict[str, dict] = {}
    source_rows, scores = [], []
    if ratios:
        ratio = ratios[-1]
        metrics["vix_vix3m"] = {
            "value": ratio, "inverted": ratio > 1, "days_above_one_20": sum(value > 1 for value in ratios[-20:]),
            "consecutive_days_above_one": next((index for index, value in enumerate(reversed(ratios), 1)
                                                 if value <= 1), len(ratios) + 1) - 1,
            "historical_percentile": percentile(ratio, ratios[-2520:]),
            "formula": "VIX / VIX3M", "interpretation": "SPX implied-volatility term structure only",
        }
        scores.append(metrics["vix_vix3m"]["historical_percentile"])
        source_rows.extend([vix_rows[-1], vix3m_rows[-1]])
    else:
        metrics["vix_vix3m"] = {"status": "UNAVAILABLE"}
    if len(contracts) >= 3:
        vx1, vx2, vx3 = (row["settlement"] for row in contracts[:3])
        ratio13 = vx1 / vx3 if vx3 else None
        curve_score = clamp(50 + ((ratio13 if ratio13 is not None else 1) - 1) * 1000)
        metrics["vx_curve"] = {
            "vx1": vx1, "vx2": vx2, "vx3": vx3, "vx1_vx2": vx1 / vx2 if vx2 else None,
            "vx1_vx3": ratio13, "slope_vx3_minus_vx1": vx3 - vx1,
            "state": "BACKWARDATION" if vx1 > vx2 > vx3 else "CONTANGO" if vx1 < vx2 < vx3 else "FLAT_OR_MIXED",
            "contracts": contracts, "standard_monthly_only": True,
            "historical_roll_rule": volatility.get("historical_roll_rule") or "UNAVAILABLE_NOT_INFERRED",
        }
        scores.append(curve_score)
        # Formula diagnostics use stable VX1/VX2/VX3 roles while preserving
        # the actual CFE symbols in metadata and in the displayed curve.
        source_rows.extend([
            {**row, "series_id": f"VX{index}",
             "metadata": {**(row.get("metadata") or {}), "actual_contract_symbol": row.get("symbol")}}
            for index, row in enumerate(contracts[:3], 1)
        ])
    else:
        metrics["vx_curve"] = {"status": "UNAVAILABLE",
                               "reason": "Three actual standard-month VX contracts were not supplied"}
    score = mean(scores) if scores else None
    ratio_delta = ratios[-1] - ratios[-6] if len(ratios) >= 6 else None
    return component("Volatility Term Stress", score, direction_value=direction(ratio_delta),
                     metrics=metrics, observations=source_rows,
                     assumptions=["VIX/VIX3M and VX futures term structure are separate signals."],
                     limitations=["Inversion is a stress state, not a guaranteed market bottom.",
                                  "Historical VX uses actual requested-date CFE settlements; continuous-futures rolls are not inferred."],
                     status="PARTIAL" if score is not None and len(scores) < 2 else None)
