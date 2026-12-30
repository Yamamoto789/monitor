"""Date-aligned CSV ingestion for licensed or user-supplied market-structure data.

The adapter is deliberately long-form.  Every row belongs to one channel and
one metric, so independently licensed datasets can be appended without forcing
unrelated channels onto a shared date or frequency.
"""

from __future__ import annotations

from typing import Any
import csv
import math
from pathlib import Path

from data_sources.publication import normalize_utc
from market_structure import parse_as_of
from structure.contracts import ConfiguredInputs, ConfiguredPayload, InputRow


REQUIRED_FIELDS = {"market", "channel_id", "metric", "as_of", "value"}
SUPPORTED_MARKETS = {"US_EQUITY", "KR_EQUITY"}


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def load_market_structure_csv(path: str | Path) -> ConfiguredInputs:
    """Load valid channels while retaining channel-local validation errors.

    Required columns are ``market,channel_id,metric,as_of,value``. Optional
    columns: ``published_at,entity,unit,source_name,frequency,methodology_type,limitations``.
    Duplicate channel/entity/metric/date rows are rejected within that channel.
    """
    csv_path = Path(path)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("market-structure CSV 沒有表頭")
        missing = REQUIRED_FIELDS - set(reader.fieldnames)
        if missing:
            raise ValueError(f"market-structure CSV 缺少欄位: {', '.join(sorted(missing))}")
        source_rows = list(reader)
    if not source_rows:
        raise ValueError("market-structure CSV 沒有資料列")

    grouped: dict[str, list[InputRow]] = {}
    errors: dict[str, list[str]] = {}
    seen: dict[str, set[tuple[str, str, str]]] = {}
    for line_number, row in enumerate(source_rows, start=2):
        channel_id = _clean_text(row.get("channel_id")) or "_unscoped"
        try:
            market = _clean_text(row.get("market")).upper()
            metric = _clean_text(row.get("metric"))
            as_of = _clean_text(row.get("as_of"))
            entity = _clean_text(row.get("entity")) or "aggregate"
            if market not in SUPPORTED_MARKETS:
                raise ValueError(f"unsupported market {market or 'blank'}")
            if not metric:
                raise ValueError("metric is blank")
            if parse_as_of(as_of) is None:
                raise ValueError(f"invalid as_of {as_of or 'blank'}")
            published = _clean_text(row.get("published_at"))
            if published:
                try:
                    normalize_utc(published)
                except ValueError as exc:
                    raise ValueError(f"invalid published_at {published}") from exc
            value = float(row.get("value", ""))
            if not math.isfinite(value):
                raise ValueError("value must be finite")
            identity = (entity, metric, as_of)
            if identity in seen.setdefault(channel_id, set()):
                raise ValueError(f"duplicate entity/metric/as_of {identity}")
            seen[channel_id].add(identity)
            observation: InputRow = {
                "market": market,
                "channel_id": channel_id,
                "metric": metric,
                "as_of": as_of,
                "value": value,
                "entity": entity,
                "unit": _clean_text(row.get("unit")) or None,
                "source_name": _clean_text(row.get("source_name")) or "User-supplied market-structure CSV",
                "frequency": _clean_text(row.get("frequency")) or "daily",
                "methodology_type": _clean_text(row.get("methodology_type")) or "user_supplied_observed",
                "limitations": [item.strip() for item in _clean_text(row.get("limitations")).split("|") if item.strip()],
            }
            if published:
                observation["published_at"] = published
            grouped.setdefault(channel_id, []).append(observation)
        except (TypeError, ValueError) as exc:
            errors.setdefault(channel_id, []).append(f"line {line_number}: {exc}")

    channels: dict[str, ConfiguredPayload] = {}
    for channel_id, rows in grouped.items():
        if channel_id in errors:
            continue
        markets = {row["market"] for row in rows}
        if len(markets) != 1:
            errors[channel_id] = ["channel rows must share one market"]
            continue
        frequencies = {row["frequency"] for row in rows}
        if len(frequencies) != 1:
            errors[channel_id] = ["channel rows must share one native frequency"]
            continue
        rows.sort(key=lambda item: (item["as_of"], item["entity"], item["metric"]))
        latest = rows[-1]
        channels[channel_id] = {
            "channel_id": channel_id,
            "market": latest["market"],
            "source_name": latest["source_name"],
            "frequency": latest["frequency"],
            "methodology_type": latest["methodology_type"],
            "limitations": list(dict.fromkeys(
                limitation for row in rows for limitation in row["limitations"]
            )),
            "rows": rows,
        }
    return {
        "schema_version": "market-structure-input/1.0",
        "path": str(csv_path.resolve()),
        "channels": channels,
        "errors": errors,
    }
