"""Exercise the real scheduler loop, on-disk snapshots and overlapping invocations without a provider."""

import io
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

import scheduler
from timeseries import load_series

MONDAY = datetime(2026, 12, 28, 21, tzinfo=timezone.utc)
JOB = {"symbol": "TEST", "source": "fixture", "after_utc": "20:00", "weekdays": list(range(7))}


def quote(symbol, source):
    return {
        "symbol": symbol,
        "source": source,
        "market": "US_EQUITY",
        "intraday_outlook": {"session": {"state": "closed"}},
    }


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(scheduler, "SNAPSHOTS_DIR", self.directory))
        self.jobs = [JOB]
        stack.enter_context(patch.object(scheduler, "load_schedule", return_value={"jobs": self.jobs}))
        stack.enter_context(redirect_stderr(io.StringIO()))

    def test_non_object_does_not_block_the_next_job(self):
        self.jobs.insert(0, None)
        with patch("main.run_live", side_effect=quote):
            result = scheduler.run_once(MONDAY)
        self.assertEqual(result["failed"][0]["job"], "jobs[0]")
        self.assertEqual(result["ran"], ["TEST@fixture"])

    def test_overlap_allows_one_fetch_and_one_publication(self):
        started, release = Event(), Event()

        def blocked(symbol, source):
            started.set()
            self.assertTrue(release.wait(5))
            return quote(symbol, source)

        with patch("main.run_live", side_effect=blocked) as live, ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(scheduler.run_once, MONDAY)
            try:
                self.assertTrue(started.wait(2))
                other = pool.submit(scheduler.run_once, MONDAY).result(2)
                self.assertEqual(other["skipped"], ["TEST@fixture"])
            finally:
                release.set()
            self.assertEqual(first.result(2)["ran"], ["TEST@fixture"])
            live.assert_called_once()
        self.assertEqual(len(load_series("TEST", self.directory)), 1)

    def test_30_days_hourly_is_idempotent(self):
        with patch("main.run_live", side_effect=quote) as live:
            for hour in range(30 * 24):
                result = scheduler.run_once(MONDAY.replace(hour=0) + timedelta(hours=hour))
                self.assertFalse(result["failed"])
            self.assertEqual(live.call_count, 30)
        series = load_series("TEST", self.directory, max_snapshots=1000)
        self.assertEqual(len(series), 30)
        self.assertTrue(all(row["run"].endswith("_200000") for row in series))

    def test_broken_job_and_failed_write_do_not_poison_retry(self):
        self.jobs.insert(0, {**JOB, "symbol": "BAD", "after_utc": "25:00"})
        with patch("main.run_live", return_value={**quote("TEST", "fixture"), "value": float("nan")}):
            self.assertEqual(len(scheduler.run_once(MONDAY)["failed"]), 2)
        self.assertFalse(list(self.directory.rglob("*.json")))
        self.assertFalse(list(self.directory.rglob("*.tmp")))
        with patch("main.run_live", side_effect=quote):
            result = scheduler.run_once(MONDAY)
        self.assertEqual(result["ran"], ["TEST@fixture"])
        self.assertEqual(result["failed"][0]["job"], "BAD@fixture")

    def test_invalid_loop_interval_never_calls_the_provider(self):
        with (
            patch.object(sys, "argv", ["scheduler.py", "--loop", "0"]),
            patch.object(scheduler, "run_once", side_effect=AssertionError),
            self.assertRaises(SystemExit),
        ):
            scheduler.main()
