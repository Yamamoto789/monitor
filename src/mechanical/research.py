"""Compute the public baseline and research outputs from one batch of inputs."""

from concurrent.futures import ThreadPoolExecutor
import csv
import io
from datetime import datetime, date
from collections.abc import Callable

from mechanical import pages_factors as model
from mechanical.forward_study import study
from mechanical.weight_study import calibration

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


def baseline(download: Callable[[str], str], cutoff: date) -> tuple[list[list], list[dict], dict]:
    with ThreadPoolExecutor(max_workers=3) as pool:
        inputs = dict(zip(model.SOURCES, pool.map(download, model.SOURCES.values())))
    history: list[dict] = []
    try:
        rows = model.scores(inputs, cutoff, count=0, history=history)
    except ValueError:
        # An older data gap must not stop the daily calculation.
        history.clear()
        rows = model.scores(inputs, cutoff, history=history)
    report = study(history)
    report["calibration"] = calibration(history)
    return rows[-model.DAYS :], history, report
