"""Archive and point-in-time regression tests, using only isolated synthetic observations."""

import multiprocessing
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from daily_snapshot import combine_daily_snapshot
from market_calendar import is_us_session
from mechanical.archive import capture, inspect_archive
from options_research import OptionsFeatureOutcomeStore, OptionsPITEpisodeStore
from pit_store import PITVersionedObservationStore, normalize_timestamp
from scripts import validation_archive

DAY = "2026-12-24"
CLOSE = normalize_timestamp(DAY + "T18:00:00Z")
NOW = CLOSE + timedelta(minutes=20)


def write_revisions(path, writer, ready):
    store = PITVersionedObservationStore(path)
    ready.wait(timeout=10)
    for number in range(10):
        store.append(
            {"dataset": "test", "entity": "SPX", "observation_date": DAY, "writer": writer, "value": number},
            fetched_at=NOW,
        )


def mechanical(score=57):
    return {
        "symbol": "SPX",
        "status": "AVAILABLE",
        "as_of": DAY,
        "generated_at": NOW.isoformat(),
        "current_mechanical_state": {"score": score},
        "momentum_rotation": {"as_of": DAY, "securities": {"AMD": {"lifecycle": "Early"}}},
        "leveraged_etf": {
            "as_of": DAY,
            "status": "AVAILABLE",
            "funds": [{"observation_date": DAY, "nav": 1.0, "shares_outstanding": 2000}],
        },
    }


def chain():
    return {
        "symbol": "SPX",
        "timestamp": CLOSE.isoformat(),
        "underlying_price": 100,
        "options": [
            {"type": side, "strike": 100, "bid": 1, "ask": 2, "iv": 0.25, "volume": 5, "open_interest": 50}
            for side in ("call", "put")
        ],
        "source_metadata": {"provider": "Cboe delayed quotes"},
    }


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_early_close_and_delayed_capture(self):
        capture("options", chain(), NOW, self.root)
        first = capture("mechanical", mechanical(), NOW, self.root)
        self.assertEqual(first, capture("mechanical", mechanical(), NOW + timedelta(minutes=1), self.root))
        self.assertEqual(inspect_archive(CLOSE, self.root)["status"], "EMPTY")
        self.assertEqual(inspect_archive(NOW, self.root)["coverage"]["complete"], 1)
        self.assertEqual(inspect_archive(NOW + timedelta(days=2), self.root)["through_session"], DAY)

    def test_unusable_or_forward_dated_inputs_never_enter_history(self):
        for payload in (
            mechanical(None),
            mechanical(float("nan")),
            mechanical(True),
            {**mechanical(), "stale_fallback": True},
            {**mechanical(), "symbol": "SPX-DEMO"},
            {**mechanical(), "generated_at": (NOW + timedelta(seconds=1)).isoformat()},
            {**mechanical(), "leveraged_etf": {"published_at": "2026-12-25"}},
        ):
            with self.assertRaises(ValueError):
                capture("mechanical", payload, NOW, self.root)
        for bad in (
            {"timestamp": (CLOSE - timedelta(seconds=1)).isoformat()},
            {"source_metadata": {"provider": "demo"}},
            {"options": []},
        ):
            with self.assertRaises(ValueError):
                capture("options", {**chain(), **bad}, NOW, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_future_cutoff_is_rejected_by_cli(self):
        with (
            patch.object(sys, "argv", ["archive", "inspect", "--as-of", "2999-01-01T00:00:00Z"]),
            patch("sys.stderr"),
            self.assertRaises(SystemExit) as exc,
        ):
            validation_archive.main()
        self.assertEqual(exc.exception.code, 2)

    def test_invalid_nav_does_not_count_as_coverage(self):
        payload = mechanical()
        payload["leveraged_etf"]["funds"][0]["nav"] = -1
        capture("mechanical", payload, NOW, self.root)
        self.assertEqual(inspect_archive(NOW, self.root)["coverage"]["etf"], 0)

    def test_stale_fund_is_not_a_full_session(self):
        payload = mechanical()
        payload["leveraged_etf"]["funds"][0]["carried_forward"] = True
        capture("mechanical", payload, NOW, self.root)
        capture("options", chain(), NOW, self.root)
        self.assertEqual(inspect_archive(NOW, self.root)["incomplete_sessions"], [DAY])

    def test_first_forward_window_starts_next_close_and_requires_contiguous_prices(self):
        capture("mechanical", mechanical(10), NOW, self.root)
        capture("mechanical", mechanical(81), NOW + timedelta(minutes=1), self.root)
        bars = []
        day = date.fromisoformat(DAY)
        while len(bars) < 21:
            day += timedelta(days=1)
            if is_us_session(day):
                bars.append(
                    {"symbol": "SPY", "date": str(day), "close": 100 + len(bars), "low": 98, "high": 125}
                )
        cutoff = normalize_timestamp(str(day) + "T22:00:00Z")
        result = inspect_archive(cutoff, self.root, prices=bars)["evaluation"]
        self.assertEqual(result["observations"], 1)
        self.assertAlmostEqual(result["buckets"][-1]["next_20d_return_pct"], 20)
        for missing in (bars[:-1], bars[1:], bars[:8] + bars[9:]):
            self.assertEqual(
                inspect_archive(cutoff, self.root, prices=missing)["evaluation"]["observations"], 0
            )
        self.assertEqual(
            inspect_archive(cutoff - timedelta(hours=3), self.root, prices=bars)["evaluation"][
                "observations"
            ],
            0,
        )

    def test_provider_failure_isolated_and_capture_time_follows_fetch(self):
        with (
            patch("data_sources.occ.fetch_series", side_effect=TimeoutError("offline")),
            patch("data_sources.occ.fetch_volume", side_effect=TimeoutError("offline")),
            patch("data_sources.cboe.fetch_and_convert", side_effect=RuntimeError("403")),
            patch("monitor_api.flow.handle_mechanical_flow", return_value=mechanical()),
            patch.object(validation_archive, "datetime") as clock,
            patch.object(
                validation_archive, "capture", side_effect=lambda k, d, t: capture(k, d, t, self.root)
            ),
        ):
            clock.now.return_value = NOW
            report = validation_archive.collect("cboe")
        self.assertEqual(report["options"]["error"], "403")
        self.assertEqual(report["mechanical"]["observation_date"], DAY)

    @unittest.skipIf(sys.platform == "win32", "Cross-process locking uses POSIX flock")
    def test_processes_preserve_each_others_revisions(self):
        path = self.root / "shared.json"
        reader = PITVersionedObservationStore(path)
        context = multiprocessing.get_context("spawn")
        ready = context.Barrier(2)
        workers = [context.Process(target=write_revisions, args=(path, i, ready)) for i in range(2)]
        for worker in workers:
            worker.start()
        try:
            for worker in workers:
                worker.join(timeout=15)
                self.assertEqual(worker.exitcode, 0)
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
        rows = reader.records
        self.assertEqual([r["revision"] for r in rows], list(range(1, 21)))
        self.assertEqual(
            {(r["writer"], r["value"]) for r in rows}, {(w, n) for w in range(2) for n in range(10)}
        )
        self.assertEqual(reader.current(), [rows[-1]])

    def test_concurrent_updates_and_reversions(self):
        path = self.root / "history.json"
        stores = [PITVersionedObservationStore(path) for _ in range(8)]
        row = {"dataset": "test", "observation_date": DAY, "entity": "SPX"}
        with ThreadPoolExecutor(max_workers=8) as pool:
            revisions = list(
                pool.map(lambda i: stores[i].append({**row, "value": i}, fetched_at=NOW), range(8))
            )
        self.assertEqual(sorted(r["revision"] for r in revisions), list(range(1, 9)))
        store = PITVersionedObservationStore(path)
        initial = store.current()[0]
        store.append({**row, "value": -1}, fetched_at=NOW + timedelta(seconds=1))
        last = store.append(initial, fetched_at=NOW + timedelta(seconds=2))
        self.assertEqual(last["revision"], 10)
        for reader in stores:
            self.assertEqual(reader.current(), [last])
            self.assertEqual(len(reader.records), 10)
        self.assertEqual(store.query_as_of(NOW), [initial])

    def test_broken_store_and_failed_write_preserve_previous_bytes(self):
        path = self.root / "p.json"
        store = PITVersionedObservationStore(path)
        row = {"dataset": "a", "entity": "b", "observation_date": DAY}
        store.append(row, fetched_at=NOW)
        old = path.read_bytes()
        with patch("pit_store.write_snapshot", side_effect=OSError("full")), self.assertRaises(OSError):
            store.append({**row, "value": 1}, fetched_at=NOW)
        self.assertEqual(path.read_bytes(), old)
        self.assertEqual(len(store.records), 1)
        for data in ("{", '{"invalid":true}', '{"records":[{}]}'):
            path.write_text(data)
            with self.assertRaises(ValueError):
                store.append(row)
            self.assertEqual(path.read_text(), data)

    def test_timezone_offsets_and_late_revisions(self):
        future = {"published_at": "2026-12-24T16:10:00-05:00"}
        with self.assertRaises(ValueError):
            combine_daily_snapshot(future, None, NOW.isoformat())
        store = PITVersionedObservationStore()
        store.append({**future, "dataset": "a", "entity": "x", "observation_date": DAY}, fetched_at=NOW)
        self.assertEqual(store.query_as_of(NOW), [])
        self.assertEqual(len(store.current()), 1)

    def test_transition_is_not_inferred_from_same_day_retry_or_later_episode(self):
        store = OptionsPITEpisodeStore()
        signal = {"regime": "UP"}
        snapshot = {"instrument_id": "SPX", "as_of": NOW.isoformat()}
        store.append_observation({**snapshot, "as_of": (NOW + timedelta(days=1)).isoformat()}, signal)
        first = store.append_observation(snapshot, signal)
        self.assertTrue(first["options_transition"])
        self.assertEqual(store.append_observation(snapshot, signal), first)

    def test_late_outcomes_do_not_rewrite_past_features(self):
        store = OptionsFeatureOutcomeStore()
        stamp = NOW.isoformat()
        store.append_feature({"instrument_id": "SPX", "feature_as_of": stamp})
        store.attach_outcome("SPX", stamp, {"available_at": stamp}, (NOW + timedelta(days=1)).isoformat())
        self.assertNotIn("outcome", store.query_as_of(NOW)[0])
        self.assertIn("outcome", store.current()[0])
