"""Backfill daily research, archive SPX chains and run the local collection schedule."""

import argparse
import json
import shutil
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from datetime import time as clock
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
from data_sources import dxfeed_demo
from market_calendar import calendar_override, is_us_session
from mechanical import research_store as archive
from mechanical import snapshots
from scripts.build_market import (
    collect,
    download,
    last_completed_us_session,
    research,
    validate,
)
from scripts.sync_spx import save
from snapshot_io import write_snapshot

NY = ZoneInfo("America/New_York")
STATE = archive.DATA / "research-status.json"
CHAIN = ROOT / "runtime/spx/dx-demo-verified.json"
MIN_FREE = 4 * 1024**3


def collect_daily() -> dict:
    now = datetime.now(timezone.utc)
    rows, history, report = research.baseline(download, last_completed_us_session(now))
    validate("seven", rows, now)
    delta = archive.append(
        [("seven", r["day"], r, None) for r in history] + [("study", report["end"], report, None)]
    )
    if report.get("calibration"):
        archive.forecast(report["end"], rows[-1][1], report["calibration"])
    return dict(observed=report["end"], added=delta, forecast=bool(report.get("calibration")))


def collect_extended() -> dict:
    from monitor_api.flow import handle_mechanical_flow
    from monitor_api.runtime import load_server_params

    result = handle_mechanical_flow({"symbol": "SPX", "refresh": "true"}, load_server_params())
    if result.get("stale_fallback") or result.get("current_mechanical_state", {}).get("score") is None:
        raise ValueError("No fresh local score")
    # The UI tolerates archive errors. For the scheduler, verify persistence via the same idempotent write.
    archive.local(result)
    return dict(observed=result["as_of"], quality=result["status"])


def curves() -> list:
    extra: dict = {}
    try:
        collect("rates", datetime.now(timezone.utc), extra)
    except Exception as exc:
        print("曲線更新失敗", type(exc).__name__, file=sys.stderr)
    if extra.get("curves"):
        return extra["curves"]
    try:
        market = json.loads((ROOT / "docs/market.json").read_text())
        return (market.get("rates") or {}).get("curves") or []
    except (OSError, ValueError):
        return []


def collect_chain() -> dict:
    snapshot = dxfeed_demo.fetch_chain(strict=True)
    stamp = datetime.fromisoformat(snapshot["timestamp"])
    age = datetime.now(timezone.utc) - stamp
    if stamp.astimezone(NY).time() < clock(9, 30):
        raise ValueError("Pre-market chain")
    if not -timedelta(seconds=5) <= age <= timedelta(minutes=30):
        raise ValueError("Stale chain")
    if CHAIN.exists() and stamp < datetime.fromisoformat(json.loads(CHAIN.read_text())["timestamp"]):
        raise ValueError("Older chain")
    added = archive.quotes(snapshot, curves())
    save(snapshot, CHAIN)
    return dict(observed=snapshot["timestamp"], added=added, contracts=snapshot["coverage"]["priced"])


def evaluate() -> dict:
    from scripts.evaluate_models import evaluate as report

    result = report(None)
    write_snapshot(archive.DATA / "model-study.json", result)
    return dict(
        observed=result["baselineEnd"],
        native_days=result["native"]["days"],
        forecasts=result["prospective"]["logged"],
    )


def quote_slot(now: datetime) -> str | None:
    """Use NY exchange dates, including early closes. Allow the delayed feed to enter the session."""
    local = now.astimezone(NY)
    day = local.date()
    if not is_us_session(day):
        return None
    close = clock.fromisoformat(calendar_override("US_EQUITY", day)["close"] or "16:00")
    minute = local.hour * 60 + local.minute
    end = close.hour * 60 + close.minute
    if not 9 * 60 + 45 <= minute < end:
        return None
    # One extra chance at the final five minutes, before OCC drops expiring contracts.
    return f"{day}/{minute // 15}" if minute < end - 5 else f"{day}/last"


def due(name: str, previous: dict, now: datetime) -> bool:
    if name == "spx":
        slot = quote_slot(now)
        return slot is not None and slot != previous.get("slot")
    if not previous.get("attempt"):
        return True
    elapsed = now - datetime.fromisoformat(previous["attempt"])
    period = timedelta(hours=12 if name == "extended" else 6)
    if previous.get("running"):
        return True
    if previous.get("error"):
        period = timedelta(minutes=30)
    return elapsed < timedelta() or elapsed >= period


def scheduled(state_path: Path = STATE) -> bool:
    tasks: dict[str, Callable[[], dict]] = {
        "spx": collect_chain,
        "daily": collect_daily,
        "extended": collect_extended,
        "evaluation": evaluate,
    }
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    state["checked"] = datetime.now(timezone.utc).isoformat()
    state["free_bytes"] = shutil.disk_usage(state_path.parent).free
    if state["free_bytes"] < MIN_FREE:
        state["paused"] = "low_disk"
        write_snapshot(state_path, state)
        return False
    state.pop("paused", None)
    write_snapshot(state_path, state)
    success = True
    for name, collect_task in tasks.items():
        now = datetime.now(timezone.utc)
        entry = state.setdefault(name, {})
        if not due(name, entry, now):
            continue
        entry["attempt"] = now.isoformat()
        entry["running"] = True
        write_snapshot(state_path, state)
        try:
            result = collect_task()
        except Exception as exc:
            entry["error"] = type(exc).__name__
            success = False
        else:
            entry.pop("error", None)
            entry["success"] = datetime.now(timezone.utc).isoformat()
            entry["result"] = result
            if name == "spx":
                entry["slot"] = quote_slot(now)
        entry.pop("running")
        write_snapshot(state_path, state)
    return success


def run(live: bool, daily: bool) -> bool:
    archive.local(snapshots.read_last_successful_snapshot())
    if daily:
        try:
            print("七因子", collect_daily(), flush=True)
        except Exception as exc:
            print("七因子歷史更新失敗", type(exc).__name__, file=sys.stderr)
            if not live:
                raise
            daily = False
    rates = curves()
    if CHAIN.exists():
        archive.quotes(json.loads(CHAIN.read_text()), rates)
    if live:
        snapshot = dxfeed_demo.fetch_chain(strict=True)
        archive.quotes(snapshot, rates)
        save(snapshot, CHAIN)
    print(archive.inventory(), flush=True)
    return daily


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="取得並保存新的 dxFeed 延遲測試鏈")
    mode.add_argument("--watch", action="store_true", help="前景每 15 分鐘收集，六小時更新日線")
    mode.add_argument("--scheduled", action="store_true", help="只執行到期的背景收集工作")
    mode.add_argument("--status", action="store_true", help="只查本機紀錄")
    mode.add_argument("--replay", help="以歷史報價和當時曲線重新定價，指定完整 UTC 時間戳")
    args = parser.parse_args()
    if args.replay:
        result = archive.replay(args.replay)
        print(result)
        sys.exit(0 if result["identical"] else 1)
    if args.status:
        print(archive.DB)
        print(archive.inventory())
        if STATE.exists():
            print(json.dumps(json.loads(STATE.read_text()), indent=2))
        sys.exit()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    due_at = 0.0
    while True:
        try:
            start = time.monotonic()
            with STATE.with_suffix(".lock").open("a") as lock:
                if sys.platform != "win32":
                    import fcntl

                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        print("已有收集工作執行中，略過本輪。", file=sys.stderr)
                        sys.exit(0 if args.scheduled else 1)
                if args.scheduled:
                    sys.exit(0 if scheduled() else 1)
                if run(args.live or args.watch, start >= due_at):
                    due_at = time.monotonic() + 21600
        except Exception as exc:
            print("收集失敗", type(exc).__name__, file=sys.stderr)
            if not args.watch:
                sys.exit(1)
        if not args.watch:
            break
        time.sleep(max(1, 900 - (time.monotonic() - start)))
