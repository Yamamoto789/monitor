"""Collect only the public series for Pages. No credentials, local snapshots or option quotes."""

from __future__ import annotations

import csv
import io
import json
import math
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from data_sources import cftc_tff

PREVIOUS = "https://yamamoto789.github.io/monitor/market.json"
FED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=WALCL,WDTGAL,WLRRAOL"
TREASURY = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)
CONTRACTS = ("SPX", "NDX", "DJIA", "VIX")
LENGTHS = {"rates": 126, "liquidity": 52, "positions": 1}


def download(url: str) -> str:
    # The public CSV endpoints can close urllib connections without a response.
    return subprocess.check_output(
        [
            "curl",
            "-fsSL",
            "--proto",
            "=https",
            "--max-time",
            "25",
            "--max-filesize",
            "2000000",
            url,
        ]
    ).decode("utf-8-sig")


def parse_series(text: str, group: str) -> list[list]:
    rates = group == "rates"
    fields = ("2 Yr", "10 Yr", "30 Yr") if rates else ("WALCL", "WDTGAL", "WLRRAOL")
    result = []
    for row in csv.DictReader(io.StringIO(text)):
        if any(row[k] in ("", ".", "N/A") for k in fields):
            continue
        day = (
            datetime.strptime(row["Date"], "%m/%d/%Y").date()
            if rates
            else date.fromisoformat(row["observation_date"])
        )
        values = [float(row[k]) for k in fields]
        if not rates and day.weekday() != 2:
            raise ValueError("Not a Wednesday observation")
        result.append([day.isoformat(), *values])
    return sorted(result)


def positions(text: str) -> list[list]:
    rows = [cftc_tff.parse_tff_csv(text, cftc_tff.SYMBOL_QUERIES[s]) for s in CONTRACTS]
    dates = {r["report_date"] for r in rows}
    if len(dates) != 1:
        raise ValueError("Mixed CFTC dates")
    data = [dates.pop()]
    for row in rows:
        data.extend(
            [
                row["open_interest"],
                row["asset_long"] - row["asset_short"],
                row["leveraged_long"] - row["leveraged_short"],
            ]
        )
    return [data]


def collect(group: str, now: datetime) -> list[list]:
    if group == "liquidity":
        return parse_series(download(FED), group)
    if group == "positions":
        return positions(download(cftc_tff.TFF_URL))
    rows = parse_series(download(TREASURY.format(year=now.year)), group)
    if len(rows) < LENGTHS[group]:
        rows = parse_series(download(TREASURY.format(year=now.year - 1)), group) + rows
    return rows


def validate(group: str, rows: list[list], now: datetime) -> list[list]:
    if not isinstance(rows, list) or len(rows) < LENGTHS[group]:
        raise ValueError("Incomplete series")
    rows = rows[-LENGTHS[group] :]
    previous = date.min
    for row in rows:
        day = date.fromisoformat(row[0])
        if not previous < day <= now.date() or day.isoformat() != row[0]:
            raise ValueError("Future, duplicate or unordered date")
        previous = day
        values = row[1:]
        if len(values) != (12 if group == "positions" else 3) or not all(
            type(v) in (int, float) and math.isfinite(v) for v in values
        ):
            raise ValueError("Incomplete numeric fields")
        if group == "positions":
            for i in range(0, len(values), 3):
                oi, asset, fund = values[i : i + 3]
                if oi <= 0 or max(abs(asset), abs(fund)) > oi:
                    raise ValueError("Invalid positions")
        if group == "liquidity" and (
            day.weekday() != 2 or min(values) < 0 or values[0] <= sum(values[1:])
        ):
            raise ValueError("Invalid Fed balance sheet")
        if group == "rates" and any(not -10 < value < 50 for value in values):
            raise ValueError("Invalid yield")
    return rows


def build(now: datetime, previous: dict) -> dict:
    result: dict = {"checked": now.isoformat(timespec="seconds"), "version": 1}
    for group in LENGTHS:
        backup: dict | None = None
        try:
            prior = previous[group]
            stamp = datetime.fromisoformat(prior["fetched"])
            if stamp.tzinfo and stamp <= now:
                backup = {
                    "rows": validate(group, prior["rows"], stamp),
                    "fetched": stamp.isoformat(),
                    "fallback": True,
                }
        except (KeyError, ValueError, TypeError, IndexError):
            pass
        for attempt in range(2):
            try:
                rows = validate(group, collect(group, now), now)
                if backup and rows[-1][0] < backup["rows"][-1][0]:
                    raise ValueError("Source date regressed")
                result[group] = {
                    "rows": rows,
                    "fetched": result["checked"],
                    "fallback": False,
                }
                print(group, rows[-1][0], len(rows))
                break
            except (
                OSError,
                subprocess.CalledProcessError,
                ValueError,
                KeyError,
                TypeError,
                csv.Error,
            ) as exc:
                if not attempt:
                    time.sleep(2)
                    continue
                print(
                    f"::warning::{group} unavailable ({type(exc).__name__}), prior snapshot: {bool(backup)}"
                )
                result[group] = backup
    if not any(result[g] and not result[g]["fallback"] for g in LENGTHS):
        raise RuntimeError("No fresh downloads. Keep the previous deployment.")
    return result


if __name__ == "__main__":
    try:
        old = json.loads(download(PREVIOUS))
    except (OSError, subprocess.CalledProcessError, ValueError):
        old = {}
    payload = build(datetime.now(timezone.utc), old)
    (ROOT / "docs/market.json").write_text(
        json.dumps(payload, allow_nan=False, separators=(",", ":")) + "\n"
    )
