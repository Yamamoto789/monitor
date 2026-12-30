"""UTC snapshot scheduler. Use --list to inspect, --once to collect or --loop [seconds]."""

from collections.abc import Iterator
import argparse
from contextlib import contextmanager
from typing import TypedDict
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR / "src"))

CONFIG_DIR = ROOT_DIR / "config"
SNAPSHOTS_DIR = ROOT_DIR / "snapshots"


class Job(TypedDict):
    symbol: str
    source: str
    after_utc: str
    weekdays: list[int]


@contextmanager
def _job_lock(symbol: str) -> Iterator[bool]:
    """A kernel lock survives neither a crash nor a restart. Never unlink a locked inode."""
    import fcntl

    directory = SNAPSHOTS_DIR / "_scheduler"
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"{symbol}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def load_schedule() -> dict:
    with open(CONFIG_DIR / "snapshot_schedule.json", "r", encoding="utf-8") as f:
        return json.load(f)


def parse_job(raw: object) -> Job:
    if not isinstance(raw, dict):
        raise ValueError("expected a job object")
    symbol, source = raw.get("symbol"), raw.get("source")
    if not isinstance(symbol, str) or not symbol or Path(symbol).name != symbol or symbol == "..":
        raise ValueError("invalid job symbol")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("invalid job source")
    weekdays, after = raw.get("weekdays"), raw.get("after_utc")
    if not isinstance(weekdays, list) or any(type(day) is not int or not 0 <= day <= 6 for day in weekdays):
        raise ValueError("weekdays must contain integers from 0 to 6")
    if not isinstance(after, str):
        raise ValueError("missing UTC schedule")
    datetime.strptime(after, "%H:%M")
    return Job(symbol=symbol, source=source, weekdays=weekdays, after_utc=after)


def snapshot_exists_on(symbol: str, snapshots_dir: Path, date_compact: str) -> bool:
    """該日期(YYYYMMDD)是否已有這個標的的快照(冪等判斷)"""
    root = Path(snapshots_dir)
    if not root.is_dir():
        return False
    return any(
        p.name.startswith(date_compact) and (p / f"{symbol}.json").is_file()
        for p in root.iterdir()
        if p.is_dir()
    )


def is_due(job: Job, now_utc: datetime, has_snapshot_today: bool) -> bool:
    """任務是否到期(純函數,方便單元測試):
    今天是任務定義的星期 且 已過 after_utc 且 今天還沒抓過"""
    if has_snapshot_today:
        return False
    if now_utc.weekday() not in job["weekdays"]:
        return False
    scheduled = datetime.strptime(job["after_utc"], "%H:%M")
    hh, mm = scheduled.hour, scheduled.minute
    return (now_utc.hour, now_utc.minute) >= (hh, mm)


def validate_snapshot_session(result: dict) -> None:
    """Do not archive a holiday/weekend/pre-close quote as a daily close."""
    if result.get("market") == "CRYPTO":
        return
    state = result.get("intraday_outlook", {}).get("session", {}).get("state")
    if state != "closed":
        raise RuntimeError(f"post-close snapshot requires session state=closed, got {state or 'missing'}")


def run_job(job: Job, now_utc: datetime | None = None) -> Path:
    """執行單一任務:完整分析 + 存快照,回傳快照路徑"""
    from main import run_live  # 延遲 import,--list 不需要載入整個引擎
    from timeseries import save_snapshot

    result = run_live(job["symbol"], source=job["source"])
    validate_snapshot_session(result)
    return save_snapshot(result, SNAPSHOTS_DIR, now_fn=lambda: now_utc or datetime.now(timezone.utc))


def run_once(now_utc: datetime | None = None) -> dict:
    """同一輪的到期判斷、快照檔名及查重都使用 UTC。"""
    now_utc = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    date_compact = now_utc.strftime("%Y%m%d")
    stats: dict[str, list] = {"ran": [], "skipped": [], "failed": []}

    for index, raw in enumerate(load_schedule()["jobs"]):
        name = (
            f"{raw.get('symbol', '?')}@{raw.get('source', '?')}"
            if isinstance(raw, dict)
            else f"jobs[{index}]"
        )
        try:
            job = parse_job(raw)
            symbol = job["symbol"]
            if not is_due(job, now_utc, snapshot_exists_on(symbol, SNAPSHOTS_DIR, date_compact)):
                stats["skipped"].append(name)
                continue
            with _job_lock(symbol) as acquired:
                # A second process may have published between the due check and this lock.
                if not acquired or snapshot_exists_on(symbol, SNAPSHOTS_DIR, date_compact):
                    stats["skipped"].append(name)
                    continue
                path = run_job(job, now_utc)
            stats["ran"].append(name)
            print(f"[{now_utc.isoformat()}] {name} -> {path}", file=sys.stderr)
        except Exception as exc:  # 失敗隔離:單一資料源掛掉不影響其他任務
            stats["failed"].append({"job": name, "error": str(exc)})
            print(f"[{now_utc.isoformat()}] {name} FAILED: {exc}", file=sys.stderr)

    return stats


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", type=int, nargs="?", const=1800, metavar="SECONDS")
    args = parser.parse_args()

    if args.list:
        now_utc = datetime.now(timezone.utc)
        date_compact = now_utc.strftime("%Y%m%d")
        errors = False
        for index, raw in enumerate(load_schedule()["jobs"]):
            try:
                job = parse_job(raw)
            except ValueError as exc:
                print(f"jobs[{index}]: {exc}", file=sys.stderr)
                errors = True
                continue
            has_today = snapshot_exists_on(job["symbol"], SNAPSHOTS_DIR, date_compact)
            due = is_due(job, now_utc, has_today)
            state = "今日已抓" if has_today else ("到期,待執行" if due else "未到期")
            print(
                f"{job['symbol']:>8} @{job['source']:<8} after {job['after_utc']} UTC "
                f"weekdays={job['weekdays']} -> {state}"
            )
        if errors:
            raise SystemExit(1)
        return

    if args.loop is not None:
        if args.loop <= 0:
            parser.error("--loop requires a positive number of seconds")
        while True:
            run_once()
            time.sleep(args.loop)

    # 預設 --once
    stats = run_once()
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    if stats["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
