"""Local CSV option-chain adapter for fixtures and licensed vendor exports."""

from __future__ import annotations

import csv
from pathlib import Path

from data_sources.base import validate_standard_snapshot


REQUIRED_COLUMNS = {
    "symbol", "market", "underlying_price", "timestamp",
    "expiration", "strike", "type", "bid", "ask", "iv",
    "volume", "open_interest",
}


def _number(value: str | None, *, integer: bool = False) -> float | None:
    if value is None or not str(value).strip():
        return None
    parsed = float(value)
    return int(parsed) if integer else parsed


def load_csv(path: str | Path) -> dict:
    path = Path(path)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = set(reader.fieldnames or [])
        missing = sorted(REQUIRED_COLUMNS - columns)
        if missing:
            raise ValueError(f"CSV missing columns: {', '.join(missing)}")
        rows = list(reader)
    if not rows:
        raise ValueError("CSV contains no option rows")
    header = rows[0]
    identity = (header["symbol"], header["market"], header["underlying_price"], header["timestamp"])
    if any((row["symbol"], row["market"], row["underlying_price"], row["timestamp"]) != identity for row in rows):
        raise ValueError("CSV rows must share symbol, market, underlying_price and timestamp")
    options = []
    for row in rows:
        option_type = row["type"].strip().lower()
        if option_type not in {"call", "put"}:
            raise ValueError("CSV type must be call or put")
        option = {
            "expiration": row["expiration"].strip(),
            "strike": _number(row["strike"]),
            "type": option_type,
            "bid": _number(row["bid"]),
            "ask": _number(row["ask"]),
            "iv": _number(row["iv"]),
            "volume": _number(row["volume"], integer=True),
            "open_interest": _number(row["open_interest"], integer=True),
            "greeks": {"delta": _number(row.get("delta"))},
        }
        dealer_sign = _number(row.get("dealer_sign"), integer=True)
        if dealer_sign is not None:
            option["dealer_sign"] = dealer_sign
        options.append(option)
    snapshot = {
        "symbol": header["symbol"].strip().upper(),
        "market": header["market"].strip(),
        "underlying_price": _number(header["underlying_price"]),
        "timestamp": header["timestamp"].strip(),
        "source": "local_csv",
        "source_metadata": {"provider": "local CSV", "path": str(path.resolve())},
        "options": options,
    }
    return validate_standard_snapshot(snapshot)


fetch_and_convert = load_csv
