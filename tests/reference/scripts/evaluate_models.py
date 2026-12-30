"""Read local archived factors and an optional personal historical GEX CSV, without networking."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from mechanical import gamma_study, research_store, weight_study
from snapshot_io import write_snapshot


def evaluate(file: Path | None, split: Path | None = None) -> dict:
    db = research_store.DB
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        history = [
            json.loads(row[0])
            for row in conn.execute("""
            SELECT metrics FROM observations WHERE id IN
            (SELECT MAX(id) FROM observations WHERE series='seven' GROUP BY observed)
            ORDER BY observed""")
        ]
        chain = conn.execute(
            "SELECT observed,archived,metrics FROM observations WHERE series='spx' ORDER BY id"
        ).fetchall()
        forecasts = []
        for day, stamp, encoded in conn.execute(
            "SELECT observed,archived,metrics FROM observations WHERE series='forecast' ORDER BY id"
        ):
            m = json.loads(encoded)
            forecasts.append((day, stamp, m["base"], m["candidate"]))
    if not history:
        raise ValueError("Run collect_research.py to backfill daily inputs")
    signals = gamma_study.native_signals(chain)
    report = dict(
        baselineEnd=history[-1]["day"],
        calibration=weight_study.calibration(history),
        native=dict(days=len(signals), paired=gamma_study.comparison(history, signals)),
    )
    report["prospective"] = weight_study.prospective(history, forecasts)
    if file:
        report["externalNet"] = gamma_study.net_study(file.read_text(encoding="utf-8-sig"), history)
    if split:
        ratios = gamma_study.split_csv(split.read_text(encoding="utf-8-sig"))
        report["externalSplit"] = dict(days=len(ratios), paired=gamma_study.comparison(history, ratios))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--net-csv", type=Path, help="Personal date,price,gex CSV for offline research")
    parser.add_argument("--split-csv", type=Path, help="Personal date,available_at,call_gex,put_gex CSV")
    args = parser.parse_args()
    result = evaluate(args.net_csv, args.split_csv)
    out = (
        (ROOT / "runtime" if args.split_csv or args.net_csv else research_store.DATA)
        / (
            "split-study.json"
            if args.split_csv
            else "net-study.json"
            if args.net_csv
            else "model-study.json"
        )
    )
    write_snapshot(out, result)
    print(out, result["baselineEnd"], "native sessions", result["native"]["days"])
