"""User/licensed positioning history CSV adapter."""

from __future__ import annotations

from typing import Any
import csv
from pathlib import Path


NUMERIC_FIELDS = ("value", "numerator", "denominator", "peak", "baseline")


def _float_or_none(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return float(value)


def load_positioning_csv(path: str | Path) -> list[dict]:
    """Load latest observation per metric and attach earlier values as history.

    Required columns: metric_id, participant, channel, value, as_of.  Dates should
    use ISO order (YYYY-MM-DD or YYYY-MM) so latest-row selection is deterministic.
    """
    csv_path = Path(path)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    required = {"metric_id", "participant", "channel", "value", "as_of"}
    if not rows:
        raise ValueError("positioning CSV 沒有資料列")
    missing = required - set(rows[0])
    if missing:
        raise ValueError(f"positioning CSV 缺少欄位: {', '.join(sorted(missing))}")

    grouped: dict = {}
    for row in rows:
        grouped.setdefault(row["metric_id"], []).append(row)

    observations = []
    for metric_id, series in grouped.items():
        series.sort(key=lambda item: item["as_of"])
        latest = dict(series[-1])
        for field in NUMERIC_FIELDS:
            if field in latest:
                latest[field] = _float_or_none(latest[field])
        latest["source_id"] = latest.get("source_id") or "user_supplied_csv"
        latest["frequency"] = latest.get("frequency") or "unknown"
        latest["unit"] = latest.get("unit") or "ratio"
        latest["observed_or_proxy"] = latest.get("observed_or_proxy") or "user_supplied"
        latest["risk_direction"] = latest.get("risk_direction") or "context_only"
        latest["limitations"] = [
            item for item in (latest.get("limitations") or "").split("|") if item
        ]
        latest["history"] = [float(item["value"]) for item in series[:-1]
                             if item.get("value") not in (None, "")]
        observations.append(latest)
    return observations
