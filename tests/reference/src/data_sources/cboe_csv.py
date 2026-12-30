"""Read a manually exported Cboe quote table. Never request the dashboard."""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

from data_sources.option_contracts import parse_occ_symbol

MAX_BYTES = 12 * 1024 * 1024
NY = ZoneInfo("America/New_York")
_SIDE = ["last sale", "net", "bid", "ask", "volume", "iv", "delta", "gamma", "open interest"]
_COLUMNS = ["expiration date", "calls", *_SIDE, "strike", "puts", *_SIDE]
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def _date(text: str) -> date:
    # Keep English month names independent of the machine's locale.
    parts = text.replace(",", " ").split()
    if len(parts) == 4:
        parts = parts[1:]
    if len(parts) != 3:
        raise ValueError("Unrecognized Cboe date")
    month, day, year = parts
    return date(int(year), _MONTHS.index(month[:3].lower()) + 1, int(day))


def _timestamp(text: str) -> datetime:
    match = re.fullmatch(r"Date:\s*(.+?),?\s+(\d{1,2}:\d\d(?::\d\d)?)\s*(AM|PM)?\s+(ET|EST|EDT)", text, re.I)
    if not match:
        raise ValueError("Expected a Cboe Date header with Eastern time")
    day, clock, meridiem, zone = match.groups()
    hour, minute, *seconds = map(int, clock.split(":"))
    if meridiem:
        if not 1 <= hour <= 12:
            raise ValueError("Invalid Cboe clock")
        hour = hour % 12 + (12 if meridiem.upper() == "PM" else 0)
    local = datetime.combine(_date(day), datetime.min.time(), NY).replace(
        hour=hour, minute=minute, second=seconds[0] if seconds else 0
    )
    if zone.upper() != "ET" and zone.upper() != local.tzname():
        raise ValueError("Cboe timezone conflicts with export date")
    return local


def _number(text: str) -> float | None:
    if text in {"", "-", "--", "N/A"}:
        return None
    if "," in text and not re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", text):
        raise ValueError("Invalid thousands separator")
    return float(text.replace(",", ""))


def parse_spx_csv(body: bytes) -> dict:
    """Validate paired OCC identifiers before mapping fields into the local JSON adapter."""
    if not 0 < len(body) <= MAX_BYTES:
        raise ValueError("Expected a nonempty SPX CSV up to 12 MiB")
    rows = (row for row in csv.reader(io.StringIO(body.decode("utf-8-sig")), strict=True) if any(row))
    try:
        title, stamp, columns = next(rows), next(rows), next(rows)
        if not re.search(r"\bSPX\b|\b(?:S&P|Standard & Poor'?s) 500\b", title[0], re.I):
            raise ValueError("Expected SPX index export")
        last = next(cell for cell in title if cell.strip().startswith("Last:"))
        price = _number(last.split(":", 1)[1].strip())
        timestamp = _timestamp(stamp[0].strip())
        if [name.strip().lower() for name in columns] != _COLUMNS:
            raise ValueError("Expected Cboe Calls / Strike / Puts quotation columns")
        options = []
        expiry_date = lru_cache(maxsize=512)(_date)
        for line, row in enumerate(rows, 5):
            if len(row) != len(_COLUMNS):
                raise ValueError(f"Malformed Cboe CSV row {line}")
            row = [field.strip() for field in row]
            expiry = expiry_date(row[0]).isoformat()
            strike = _number(row[11])
            for start, side in ((1, "call"), (12, "put")):
                contract = row[start]
                parsed = parse_occ_symbol(contract)
                if (parsed["type"], parsed["strike"], parsed["expiration"]) != (side, strike, expiry):
                    raise ValueError(f"Contract and quote row disagree at row {line}")
                bid, ask, volume, iv = row[start + 3 : start + 7]
                options.append(
                    {
                        "option": contract,
                        "bid": _number(bid),
                        "ask": _number(ask),
                        "volume": _number(volume),
                        "open_interest": _number(row[start + 9]),
                        "iv": float(iv[:-1]) / 100 if iv.endswith("%") else _number(iv),
                    }
                )
    except (StopIteration, csv.Error) as exc:
        raise ValueError("Incomplete Cboe quote table") from exc
    return {
        "timestamp": timestamp.isoformat(),
        "data": {"symbol": "SPX", "current_price": price, "options": options},
    }
