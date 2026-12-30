"""Automated intraday forecast collection and post-close settlement.

Run every 10-15 minutes from cron/launchd.  The configured local exchange
timezone handles daylight saving time.  Each session is idempotent: one frozen
forecast, one settled archive and one JSONL calibration observation.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = ROOT_DIR / "config" / "calibration_schedule.json"
CALIBRATION_DIR = ROOT_DIR / "calibration"
sys.path.insert(0, str(ROOT_DIR / "src"))


def load_schedule() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _minutes(value: str) -> int:
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def job_state(job: dict, now_utc: datetime, pending_exists: bool, settled_exists: bool) -> str:
    """Return record/settle/skip for an idempotent scheduled job."""
    local = now_utc.astimezone(ZoneInfo(job["timezone"]))
    if local.weekday() not in job["weekdays"] or settled_exists:
        return "skip"
    current = local.hour * 60 + local.minute
    record_at = _minutes(job["record_after_local"])
    settle_at = _minutes(job["settle_after_local"])
    if pending_exists and current >= settle_at:
        return "settle"
    if not pending_exists and record_at <= current < settle_at:
        return "record"
    return "skip"


def session_date(job: dict, now_utc: datetime) -> str:
    return now_utc.astimezone(ZoneInfo(job["timezone"])).date().isoformat()


def collection_paths(job: dict, now_utc: datetime, root: Path = CALIBRATION_DIR) -> dict:
    symbol = job["symbol"].upper()
    day = session_date(job, now_utc)
    return {
        "pending": root / "pending" / f"{symbol}-{day}.json",
        "settled": root / "settled" / f"{symbol}-{day}.json",
        "series": root / f"{symbol}.jsonl",
    }


def record_job(job: dict, path: Path) -> dict:
    from calibration import observation_from_report, write_observation
    from main import run_live

    report = run_live(
        job["symbol"], source=job["source"],
        dealer_position_model=job.get("dealer_model"),
    )
    if report.get("intraday_outlook", {}).get("status") != "available":
        raise RuntimeError("intraday outlook unavailable; forecast was not recorded")
    if report.get("data_quality", {}).get("stale"):
        raise RuntimeError("source quote is stale; forecast was not recorded")
    observation = observation_from_report(report)
    write_observation(path, observation)
    return observation


def settle_job(job: dict, pending_path: Path, settled_path: Path, series_path: Path) -> dict:
    from calibration import settle_observation, write_observation
    from main import _fetch_standardized

    observation = json.loads(pending_path.read_text(encoding="utf-8"))
    raw = _fetch_standardized(job["symbol"], job["source"])
    session = raw.get("session") or {}
    actual_close = raw.get("underlying_price")
    high, low = session.get("high"), session.get("low")
    forecast_date = str(observation.get("forecast_timestamp", ""))[:10]
    source_date = str(raw.get("timestamp", ""))[:10]
    if not forecast_date or source_date != forecast_date:
        raise RuntimeError(
            f"settlement source date {source_date or 'missing'} does not match forecast {forecast_date or 'missing'}")
    if actual_close is None or high is None or low is None:
        raise ValueError("Missing settlement close or post-forecast range")
    settled = settle_observation(
        observation, actual_close=actual_close,
        post_forecast_high=high, post_forecast_low=low,
    )
    write_observation(series_path, settled, append=True)
    write_observation(settled_path, settled)
    pending_path.unlink()
    return settled


def run_once(now_utc: datetime | None = None, root: Path = CALIBRATION_DIR) -> dict:
    now_utc = now_utc or datetime.now(timezone.utc)
    stats: dict[str, list] = {"recorded": [], "settled": [], "skipped": [], "failed": []}
    for job in load_schedule()["jobs"]:
        name = f"{job['symbol']}@{job['source']}"
        paths = collection_paths(job, now_utc, root)
        state = job_state(job, now_utc, paths["pending"].exists(), paths["settled"].exists())
        if state == "skip":
            stats["skipped"].append(name)
            continue
        try:
            if state == "record":
                record_job(job, paths["pending"])
                stats["recorded"].append(name)
            else:
                settle_job(job, paths["pending"], paths["settled"], paths["series"])
                stats["settled"].append(name)
        except Exception as exc:
            stats["failed"].append({"job": name, "action": state, "error": str(exc)})
            print(f"[{now_utc.isoformat()}] {name} {state.upper()} FAILED: {exc}", file=sys.stderr)
    return stats


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if "--list" in sys.argv:
        now = datetime.now(timezone.utc)
        rows = []
        for job in load_schedule()["jobs"]:
            paths = collection_paths(job, now)
            rows.append({
                "job": f"{job['symbol']}@{job['source']}",
                "session_date": session_date(job, now),
                "state": job_state(job, now, paths["pending"].exists(), paths["settled"].exists()),
                "pending": paths["pending"].exists(),
                "settled": paths["settled"].exists(),
            })
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    if "--loop" in sys.argv:
        index = sys.argv.index("--loop")
        interval = int(sys.argv[index + 1]) if index + 1 < len(sys.argv) else 600
        while True:
            print(json.dumps(run_once(), ensure_ascii=False))
            time.sleep(interval)
    print(json.dumps(run_once(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
