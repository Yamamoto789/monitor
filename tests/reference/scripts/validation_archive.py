"""Collect live session snapshots, inspect local coverage, or evaluate mature scores."""

import argparse
import json
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from market_calendar import last_completed_us_session
from mechanical.archive import archived_row, capture, inspect_archive
from pit_store import normalize_timestamp


def collect(chain: str | None = None, *, missing_only: bool = False) -> dict:
    from data_sources.occ import fetch_series, fetch_volume
    from monitor_api.flow import handle_mechanical_flow
    from monitor_api.runtime import load_server_params

    loaders: dict[str, Callable[[], dict]] = {
        "occ_oi": fetch_series,
        "occ_volume": fetch_volume,
        "mechanical": lambda: handle_mechanical_flow(
            {"symbol": "SPX", "refresh": "sync"}, load_server_params()
        ),
    }
    if chain:
        from data_sources import cboe, marketdata

        provider = {"cboe": cboe.fetch_and_convert, "marketdata": marketdata.fetch_and_convert}[chain]
        loaders["options"] = lambda: provider("SPX")
    report: dict = {}
    for kind, load in loaders.items():
        try:
            now = datetime.now(timezone.utc)
            row = archived_row(kind, last_completed_us_session(now), now) if missing_only else None
            if row is None:
                row = capture(kind, load(), datetime.now(timezone.utc))
            report[kind] = {key: row[key] for key in ("observation_date", "revision", "fetched_at")}
        except Exception as exc:
            report[kind] = {"error": str(exc)}
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    collector = commands.add_parser("collect", help="Archive public data for the last completed session")
    collector.add_argument("--missing-only", action="store_true", help="Retry only missing datasets")
    collector.add_argument(
        "--chain", choices=("cboe", "marketdata"), help="Also collect an authorized quote chain"
    )
    commands.add_parser("inspect", help="Offline coverage report").add_argument(
        "--as-of", type=normalize_timestamp
    )
    commands.add_parser("evaluate", help="Read SPY prices and evaluate actual historical captures")
    if (args := parser.parse_args()).command == "collect":
        report = collect(args.chain, missing_only=args.missing_only)
        success = all("error" not in row for row in report.values())
    elif args.command == "inspect":
        now = datetime.now(timezone.utc)
        if args.as_of and args.as_of > now:
            parser.error("--as-of cannot be in the future")
        report = inspect_archive(args.as_of or now)
        success = True
    else:
        from data_sources.mechanical_flow_prices import fetch_daily

        report = inspect_archive(datetime.now(timezone.utc), prices=fetch_daily("SPY"))
        success = bool(report["evaluation"]["observations"])
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
