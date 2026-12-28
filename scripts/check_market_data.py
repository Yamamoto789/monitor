"""Read-only check of public prices and price-only historical validation. No snapshot writes."""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from data_sources.mechanical_flow_prices import fetch_daily
from market_calendar import last_completed_us_session
from mechanical import load_parameters
from mechanical.liquidity import liquidity_series
from mechanical.price import cta_series
from mechanical.validation import build_historical_validation


def check_prices() -> dict:
    expected = last_completed_us_session().isoformat()
    report = {}
    prices = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = {symbol: pool.submit(fetch_daily, symbol, timeout=12) for symbol in ("SPX", "SPY", "VIX")}
        for symbol, task in tasks.items():
            try:
                rows = task.result()
                latest = rows[-1]
                complete = latest["date"] == expected
                if symbol == "SPY":
                    complete &= latest["volume"] > 0
                report[symbol] = {
                    "source": latest["source"],
                    "as_of": latest["date"],
                    "rows": len(rows),
                    "status": "CURRENT" if complete else "INCOMPLETE",
                }
                prices[symbol] = rows
            except (OSError, ValueError, RuntimeError) as exc:
                report[symbol] = {"status": "UNAVAILABLE", "error": str(exc)}
    result: dict = {"expected_session": expected, "prices": report, "validation": None}
    if "SPX" in prices and "SPY" in prices:
        params = load_parameters()["cta"]
        spx, spy = prices["SPX"], prices["SPY"]
        validation = build_historical_validation(
            spx, spy, params, None, cta_scores=cta_series(spx, params), liquidity=liquidity_series(spy)
        )
        result["validation"] = {
            "scope": "SPX CTA and SPY liquidity only",
            **{
                key: validation[key]
                for key in (
                    "observations",
                    "history_start",
                    "history_end",
                    "rejected_lookahead_rows",
                    "calibration_status",
                )
            },
        }
    return result


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    report = check_prices()
    print(json.dumps(report, indent=2, allow_nan=False))
    if (
        not all(row["status"] == "CURRENT" for row in report["prices"].values())
        or not report["validation"]["observations"]
    ):
        raise SystemExit(1)
