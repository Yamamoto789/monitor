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
from market_calendar import last_completed_us_session
from mechanical import pages_factors, research
from mechanical.pages_pressure import DAYS, SHOCKS, pressure

PREVIOUS = "https://yamamoto789.github.io/monitor/market.json"
FED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=WALCL,WDTGAL,WLRRAOL"
TREASURY = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)
CONTRACTS = ("SPX", "NDX", "DJIA", "VIX")
LENGTHS = {
    "rates": 126,
    "liquidity": 52,
    "positions": 1,
    "combined": 1,
    "pressure": DAYS,
    "seven": DAYS,
}
COMBINED = "https://www.cftc.gov/dea/newcot/FinComWk.txt"
CLOSES = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500"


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


def collect(group: str, now: datetime, extra: dict | None = None) -> list[list]:
    if group == "liquidity":
        return parse_series(download(FED), group)
    if group == "pressure":
        return pressure(download(CLOSES), now.date())
    if group == "seven":
        intraday: dict = {}
        rows, _, report = research.baseline(download, last_completed_us_session(now), intraday=intraday)
        if extra is not None:
            extra["study"] = report
            if intraday:
                extra["intraday"] = intraday
        return rows
    if group in ("positions", "combined"):
        return positions(
            download(COMBINED if group == "combined" else cftc_tff.TFF_URL)
        )
    text = download(TREASURY.format(year=now.year))
    rows = parse_series(text, group)
    texts = [text]
    if len(rows) < LENGTHS[group]:
        previous = download(TREASURY.format(year=now.year - 1))
        rows = parse_series(previous, group) + rows
        texts.insert(0,previous)
    if extra is not None:
        try:
            extra["curves"] = [r for source in texts for r in research.curves(source, now.date())][-30:]
        except (KeyError, ValueError, csv.Error):
            print("::warning::Treasury curve unavailable")
    return rows


def validate(group: str, rows: list[list], now: datetime) -> list[list]:
    if not isinstance(rows, list) or len(rows) < LENGTHS[group]:
        raise ValueError("Incomplete series")
    rows = rows[-LENGTHS[group] :]
    previous = date.min
    for index, row in enumerate(rows):
        day = date.fromisoformat(row[0])
        if not previous < day <= now.date() or day.isoformat() != row[0]:
            raise ValueError("Future, duplicate or unordered date")
        previous = day
        values = row[1:]
        width = 12 if group in ("positions", "combined") else 3
        stride = 8 if group == "seven" else 5
        if group in ("pressure", "seven"):
            width = stride * (1 + (len(SHOCKS) if index == DAYS - 1 else 0))
        if len(values) != width or not all(
            type(v) in (int, float) and math.isfinite(v) for v in values
        ):
            raise ValueError("Incomplete numeric fields")
        if group in ("pressure", "seven"):
            if any(not 0 <= v <= 100 for v in values):
                raise ValueError("Bad factor")
            start = (SHOCKS.index(0) + 1) * stride
            if index == DAYS - 1 and values[:stride] != values[start : start + stride]:
                raise ValueError("Zero shock mismatch")
        if group == "seven":
            for i in range(0, len(values), stride):
                total = sum(
                    w * v
                    for w, v in zip(pages_factors.WEIGHTS, values[i + 1 : i + stride])
                )
                if abs(total - values[i]) > 0.011:
                    raise ValueError("Inconsistent seven factor score")
        if group in ("positions", "combined"):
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


def build(now: datetime, previous: dict, *, include_research: bool = False) -> dict:
    result: dict = {"checked": now.isoformat(timespec="seconds"), "version": 1}
    result["completedSession"] = last_completed_us_session(now).isoformat()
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
        except (KeyError, ValueError, TypeError, IndexError, OverflowError):
            pass
        for attempt in range(2):
            try:
                extra: dict = {}
                raw = collect(group, now, extra) if include_research else collect(group, now)
                rows = validate(group, raw, now)
                if backup and rows[-1][0] < backup["rows"][-1][0]:
                    raise ValueError("Source date regressed")
                result[group] = {
                    "rows": rows,
                    "fetched": result["checked"],
                    "fallback": False,
                    **extra,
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
                IndexError,
                ArithmeticError,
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
    payload = build(datetime.now(timezone.utc), old, include_research=True)
    (ROOT / "docs/market.json").write_text(
        json.dumps(payload, allow_nan=False, separators=(",", ":")) + "\n"
    )
