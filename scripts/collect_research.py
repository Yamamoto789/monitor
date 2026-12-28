"""Backfill the public seven-factor study, save private inputs and replay local quotes."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_market import download, last_completed_us_session, research, collect, validate
from mechanical import research_store as archive, snapshots
from data_sources import dxfeed_demo
from scripts.sync_spx import save


def collect_daily() -> None:
    now = datetime.now(timezone.utc)
    rows, history, report = research.baseline(download, last_completed_us_session(now))
    validate("seven", rows, now)
    if report.get("calibration"):
        archive.forecast(report["end"], rows[-1][1], report["calibration"])
    delta = archive.append(
        [("seven", r["day"], r, None) for r in history] + [("study", report["end"], report, None)]
    )
    print("七因子新增紀錄", delta, report["start"], report["end"], flush=True)
    for horizon in report["horizons"]:
        print(horizon["days"], horizon["total"], flush=True)


def run(live: bool, daily: bool) -> bool:
    path = ROOT / "runtime/spx/dx-demo-verified.json"
    archive.local(snapshots.read_last_successful_snapshot())
    if daily:
        try:
            collect_daily()
        except Exception as exc:
            print("七因子歷史更新失敗", type(exc).__name__, file=sys.stderr)
            if not live:
                raise
            daily = False
    extra: dict = {}
    try:
        collect("rates", datetime.now(timezone.utc), extra)
    except Exception as exc:
        print("曲線更新失敗", type(exc).__name__, file=sys.stderr)
    rates = extra.get("curves") or []
    if not rates:
        try:
            market = json.loads((ROOT / "docs/market.json").read_text())
            rates = (market.get("rates") or {}).get("curves") or []
        except (OSError, ValueError):
            rates = []
    if path.exists():
        previous = json.loads(path.read_text())
        archive.quotes(previous, rates)
    if live:
        snapshot = dxfeed_demo.fetch_chain(strict=True)
        archive.quotes(snapshot, rates)
        save(snapshot, path)
    print(archive.inventory(), flush=True)
    return daily


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="取得並保存新的 dxFeed 延遲測試鏈")
    parser.add_argument("--watch", action="store_true", help="前景每 15 分鐘收集，六小時更新日線")
    parser.add_argument("--status", action="store_true", help="只查本機紀錄")
    parser.add_argument("--replay", help="以歷史報價和當時曲線重新定價，指定完整 UTC 時間戳")
    args = parser.parse_args()
    if args.replay:
        result = archive.replay(args.replay)
        print(result)
        sys.exit(0 if result["identical"] else 1)
    if args.status:
        print(archive.inventory())
        sys.exit()
    due = 0.0
    while True:
        try:
            start = time.monotonic()
            if run(args.live or args.watch, start >= due):
                due = time.monotonic() + 21600
        except Exception as exc:
            print("收集失敗", type(exc).__name__, file=sys.stderr)
            if not args.watch:
                sys.exit(1)
        if not args.watch:
            break
        time.sleep(max(1, 900 - (time.monotonic() - start)))
