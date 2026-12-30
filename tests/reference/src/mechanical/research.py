"""Compute the public baseline and research outputs from one batch of inputs."""

from concurrent.futures import ThreadPoolExecutor
import csv
import io
import math
import subprocess
from datetime import datetime, date, timedelta
from collections.abc import Callable

from mechanical import pages_factors as model
from mechanical.forward_study import study
from mechanical.weight_study import calibration
from market_calendar import is_us_session

TENORS = ("1 Mo", "3 Mo", "6 Mo", "1 Yr", "2 Yr", "3 Yr", "5 Yr", "7 Yr", "10 Yr", "20 Yr", "30 Yr")


def curves(csv_text: str, cutoff: date) -> list[list]:
    result = {}
    for row in csv.DictReader(io.StringIO(csv_text)):
        d = datetime.strptime(row["Date"], "%m/%d/%Y").date()
        if d > cutoff or any(row.get(k) in (None, "", "N/A", ".") for k in TENORS):
            continue
        rates = [float(row[k]) for k in TENORS]
        if d in result or not all(-10 < x < 50 for x in rates):
            raise ValueError("Invalid Treasury curve")
        result[d] = [d.isoformat(), *rates]
    return [result[d] for d in sorted(result)[-30:]]


def complete_closes(
    inputs: dict[str, str], cutoff: date, download: Callable[[str], str]
) -> dict[str, list[str]]:
    """Extend trailing gaps one completed session at a time. Never overwrite FRED."""
    if not is_us_session(cutoff):
        return {}
    day = cutoff.isoformat()
    data = model.series(inputs["market"], ("SP500", "VIXCLS"))
    filled: dict[str, list[str]] = {}
    for field, symbol, column in (("SP500", "SPX", "SPX"), ("VIXCLS", "VIX", "CLOSE")):
        if day in data[field]:
            continue
        try:
            url = f"https://cdn.cboe.com/api/global/us_indices/daily_prices/{symbol}_History.csv"
            text = download(url)
            prior = max(d for d in data[field] if d < day)
            if (cutoff - date.fromisoformat(prior)).days > 7:
                continue
            closes = {}
            for row in csv.DictReader(io.StringIO(text)):
                d = datetime.strptime(row["DATE"], "%m/%d/%Y").date().isoformat()
                if not prior <= d <= day:
                    continue
                value = float(row[column])
                if d in closes or not math.isfinite(value) or value <= 0:
                    raise ValueError("Invalid Cboe close")
                closes[d] = value
            if abs(closes[prior] - data[field][prior]) > 0.011:
                raise ValueError("Inconsistent overlap")
            cursor = date.fromisoformat(prior)
            while cursor < cutoff:
                cursor += timedelta(days=1)
                if not is_us_session(cursor):
                    continue
                key = cursor.isoformat()
                if key not in closes:
                    break
                data[field][key] = closes[key]
                filled.setdefault(key, []).append(symbol)
        except (OSError, subprocess.CalledProcessError, KeyError, ValueError, TypeError, csv.Error):
            continue
    if filled:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["observation_date", *data])
        for d in sorted(set().union(*data.values())):
            writer.writerow([d, *(series.get(d, "") for series in data.values())])
        inputs["market"] = out.getvalue()
    return filled


def baseline(
    download: Callable[[str], str], cutoff: date, *, intraday: dict | None = None
) -> tuple[list[list], list[dict], dict]:
    with ThreadPoolExecutor(max_workers=3) as pool:
        inputs = dict(zip(model.SOURCES, pool.map(download, model.SOURCES.values())))
    history: list[dict] = []
    filled = complete_closes(inputs, cutoff, download)
    try:
        rows = model.scores(inputs, cutoff, count=0, history=history, intraday=intraday)
    except ValueError:
        # An older data gap must not stop the daily calculation.
        history.clear()
        rows = model.scores(inputs, cutoff, history=history, intraday=intraday)
    report = study(history)
    for item in history:
        if item["day"] in filled:
            item["cboeCloses"] = filled[item["day"]]
    if report["end"] in filled:
        report["cboeCloses"] = filled[report["end"]]
    report["calibration"] = calibration(history)
    return rows[-model.DAYS :], history, report
