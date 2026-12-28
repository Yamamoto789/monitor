"""OCC batch reports. Series OI and account-side volume are independent of quote chains."""

from __future__ import annotations

import csv
import io
from collections import Counter
from datetime import date, datetime, timezone
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import Request

from data_sources.http_client import urlopen
from market_calendar import last_completed_us_session

BASE = "https://marketdata.theocc.com/"
ROOTS = ("SPX", "SPXW")
SERIES = BASE + "series-search?symbolType=U&symbol=SPX"


def _download(url: str) -> str:
    request = Request(url, headers={"User-Agent": "Macro-Monitor/1.0 (OCC batch reports)", "Accept": "*/*"})
    with urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8-sig")


def _count(value: str) -> int:
    if not value.isascii() or not value.isdecimal():
        raise ValueError("Invalid OCC contract count")
    return int(value)


def parse_series(text: str, session: date) -> dict:
    """Keep OCC's expiration and strike detail. The report has no settlement date field."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "Series Search Results for SPX":
        raise ValueError("Expected OCC SPX series report")
    header = next((i for i, line in enumerate(lines) if line.startswith("ProductSymbol")), None)
    if header is None or lines[header].split()[:9] != [
        "ProductSymbol",
        "year",
        "Month",
        "Day",
        "Integer",
        "Dec",
        "C/P",
        "Call",
        "Put",
    ]:
        raise ValueError("Unrecognized OCC series header")
    rows = []
    seen = set()
    calls: Counter[float] = Counter()
    puts: Counter[float] = Counter()
    for line in lines[header + 1 :]:
        if not line.strip():
            continue
        fields = line.split(maxsplit=1)
        root = fields[0]
        if root not in ROOTS:
            continue
        parts = [field.strip() for field in line.split("\t") if field.strip()]
        if len(parts) != 10 or parts[6].split() not in (["C"], ["P"], ["C", "P"]) or len(parts[5]) != 3:
            raise ValueError("Malformed OCC SPX series")
        expiry = date(*map(int, parts[1:4]))
        if expiry <= session:
            continue
        strike = _count(parts[4]) + _count(parts[5]) / 1000
        key = (root, expiry, strike)
        if strike <= 0 or key in seen:
            raise ValueError("Invalid or duplicate OCC SPX series")
        seen.add(key)
        call, put = _count(parts[7]), _count(parts[8])
        rows.append(
            {
                "root": root,
                "expiration": str(expiry),
                "strike": strike,
                "rights": "".join(parts[6].split()),
                "call_oi": call,
                "put_oi": put,
            }
        )
        calls[strike] += call
        puts[strike] += put
    if {row["root"] for row in rows} != set(ROOTS) or not (sum(calls.values()) and sum(puts.values())):
        raise ValueError("Incomplete OCC SPX/SPXW series report")
    return {
        "source": "OCC Series Search",
        "symbol": "SPX",
        "settlement_date": None,
        "excluded_expirations_through": str(session),
        "series_count": len(rows),
        "call_oi": sum(calls.values()),
        "put_oi": sum(puts.values()),
        "top_calls": calls.most_common(3),
        "top_puts": puts.most_common(3),
        "series": rows,
    }


def parse_volume(text: str, session: date) -> dict:
    """Report the original account quantities, never label their sum as trades."""
    accounts = {key: {"call": 0, "put": 0} for key in ("C", "F", "M")}
    seen = set()
    for row in csv.DictReader(io.StringIO(text)):
        if row.get("underlying") != "SPX" or row.get("actdate") != session.strftime("%m/%d/%Y"):
            raise ValueError("OCC underlying or trading date mismatch")
        if row["symbol"] not in ROOTS:
            continue
        account, side = row["actype"], row["porc"]
        key = (row["symbol"], account, side, row["exchange"])
        if key in seen or account not in accounts or side not in ("C", "P"):
            raise ValueError("Invalid or duplicate OCC volume row")
        seen.add(key)
        accounts[account]["call" if side == "C" else "put"] += _count(row["quantity"])
    if {(r, s) for r, _, s, _ in seen} != {(r, s) for r in ROOTS for s in ("C", "P")}:
        raise ValueError("Incomplete OCC SPX/SPXW volume report")
    return {
        "source": "OCC Volume Query",
        "symbol": "SPX",
        "session": str(session),
        "account_quantities": accounts,
    }


def fetch_series() -> dict:
    session = last_completed_us_session()
    return parse_series(_download(SERIES), session)


def fetch_volume() -> dict:
    session = last_completed_us_session()
    query = urlencode(
        dict(
            reportDate=session.strftime("%Y%m%d"),
            format="csv",
            volumeQueryType="O",
            symbolType="U",
            symbol="SPX",
            reportType="D",
            accountType="ALL",
            productKind="OIND",
            porc="BOTH",
        )
    )
    return parse_volume(_download(BASE + "volume-query?" + query), session)


def summary() -> dict:
    result: dict = {"symbol": "SPX", "roots": ROOTS, "errors": {}}
    for key, load in (("oi", fetch_series), ("volume", fetch_volume)):
        try:
            data = load()
            result[key] = {k: v for k, v in data.items() if k != "series"}
            result[key]["received_at"] = datetime.now(timezone.utc).isoformat()
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, csv.Error) as exc:
            result["errors"][key] = str(exc)
    result["status"] = ("AVAILABLE", "PARTIAL", "UNAVAILABLE")[len(result["errors"])]
    return result
