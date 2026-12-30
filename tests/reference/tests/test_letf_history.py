"""Observation store, history priority and scheduled LETF collection."""

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT_DIR / "src"), str(ROOT_DIR / "scripts")]

import collect_single_stock_letf as collector  # noqa: E402
import leverage_api  # noqa: E402
from data_sources import leveraged_etf  # noqa: E402
from leverage_observation_store import (append_observations, latest_revisions,  # noqa: E402
                                        merge_observations, read_observations)
from monitor_cache import SnapshotCache  # noqa: E402

NOW = datetime(2026, 6, 12, 15, tzinfo=timezone.utc)  # Friday, New York session open
PROVIDER = {"type": "direxion_holdings", "enabled": True, "tickers": ["SPXL"],
            "url_template": "https://example.invalid/{ticker}.csv"}


def issuer(day, *, shares=1000.0, seen=None, ticker="SPXL", **extra):
    return {"date": day, "observation_date": day, "symbol": ticker, "ticker": ticker,
            "underlying_key": "SPX", "underlying_class": "index", "leverage": 3.0,
            "nav": 10.0, "shares_outstanding": shares, "published_at": f"{day}T23:00:00Z",
            "available_at": seen or f"{day}T23:30:00Z", "source": "issuer-file",
            "source_quality": "issuer", **extra}


def price_history(symbol="SPX", *_args):
    """Ninety completed daily bars plus an open bar for the current session."""
    days = [date(2026, 6, 12) - timedelta(days=offset) for offset in range(125, -1, -1)]
    days = [day for day in days if day.weekday() < 5]
    return {"symbol": symbol, "timezone": "America/New_York", "source": "synthetic", "candles": [
        {"timestamp": f"{day}T14:30:00Z", "close": 100 + index % 3, "volume": 1000,
         "partial": day == date(2026, 6, 12)} for index, day in enumerate(days)]}


class TemporaryStoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.scheduled = self.root / "scheduled.json"
        self.captured = self.root / "captured.json"
        self.health = self.root / "health.json"
        self.config = self.root / "inputs.json"
        self.config.write_text(json.dumps({"providers": [PROVIDER]}), encoding="utf-8")
        self.fetch = mock.Mock(return_value={"status": "UNAVAILABLE", "reason": "offline"})
        self.prices = mock.Mock(side_effect=price_history)
        for patcher in (
                mock.patch.multiple(leverage_api, SCHEDULED_OBSERVATION_STORE=self.scheduled,
                                    OBSERVATION_STORE=self.captured, PROVIDER_HEALTH_STORE=self.health,
                                    INPUT_CONFIG=self.config, _LIVE_PROVIDER_CACHE=SnapshotCache(),
                                    load_leveraged_etf_provider=self.fetch),
                mock.patch.object(collector, "load_leveraged_etf_provider", self.fetch),
                mock.patch("market_history.fetch_yahoo_history", self.prices),
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("network used")),
                mock.patch.dict(os.environ)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("LEVERAGED_ETF_CSV", None)

    def available(self, *rows):
        self.fetch.return_value = {"status": "AVAILABLE", "provider_type": "direxion_holdings",
                                   "provider_health_status": "AVAILABLE", "rows": list(rows)}


class ObservationStoreTest(TemporaryStoreTest):
    def append(self, row, seen):
        return append_observations([{**row, "available_at": seen}], self.scheduled, fetched_at=seen)

    def test_polling_an_unchanged_file_is_a_duplicate(self):
        self.append(issuer("2026-06-10"), "2026-06-11T01:00:00Z")
        again = self.append(issuer("2026-06-10"), "2026-06-11T05:00:00Z")
        self.assertEqual((again["inserted"], again["duplicate_count"]), ([], 1))
        self.assertEqual(again["observations"][0]["available_at"], "2026-06-11T01:00:00+00:00")

    def test_reverted_value_is_a_third_revision(self):
        for hour, shares in enumerate((1000, 1200, 1000), 1):
            self.append(issuer("2026-06-10", shares=shares), f"2026-06-11T0{hour}:00:00Z")
        rows = read_observations(self.scheduled)
        self.assertEqual([row["revision_number"] for row in rows], [1, 2, 3])
        self.assertEqual(len({row["observation_id"] for row in rows}), 3)
        self.assertEqual(latest_revisions(rows, "2026-06-11T02:30:00Z")[0]["shares_outstanding"], 1200)
        self.assertEqual(latest_revisions(rows, "2026-06-11T01:30:00Z")[0]["shares_outstanding"], 1000)

    def test_liquidity_is_added_later_and_never_erased(self):
        joined = {"adv20_notional_usd": 5e9, "daily_sigma20": .01, "underlying_return_today": .02,
                  "market_context_fetched_at": "2026-06-11T02:00:00Z",
                  "liquidity_available_at": "2026-06-11T02:00:00Z"}
        self.append(issuer("2026-06-10"), "2026-06-11T01:00:00Z")
        self.append(issuer("2026-06-10", **joined), "2026-06-11T02:00:00Z")
        self.assertEqual(self.append(issuer("2026-06-10"), "2026-06-11T03:00:00Z")["inserted"], [])
        self.append(issuer("2026-06-10", shares=1100), "2026-06-11T04:00:00Z")
        rows = read_observations(self.scheduled)
        self.assertEqual([row["revision_status"] for row in rows],
                         ["ORIGINAL", "CONTEXT_SUPPLEMENT", "PROVIDER_REVISION"])
        self.assertEqual((rows[-1]["shares_outstanding"], rows[-1]["adv20_notional_usd"]), (1100, 5e9))

    def test_future_rows_and_backfills_are_rejected(self):
        self.append(issuer("2026-06-10"), "2026-06-11T01:00:00Z")
        for row in (issuer("2026-06-09"), issuer("2026-06-20", seen="2026-06-11T01:00:00Z"),
                    issuer("2026-06-11", seen="2026-06-12T01:00:00Z"),
                    issuer("2026-06-11", seen="2026-06-11T01:00:00Z",
                           market_context_fetched_at="2026-06-13T00:00:00Z")):
            result = append_observations([row], self.scheduled, fetched_at="2026-06-11T02:00:00Z")
            self.assertEqual((result["inserted"], len(result["rejected"])), ([], 1))

    def test_unreadable_store_is_not_overwritten(self):
        self.scheduled.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.append(issuer("2026-06-10"), "2026-06-11T01:00:00Z")
        self.assertEqual(self.scheduled.read_text(encoding="utf-8"), "{broken")

    def test_merge_reads_rows_stored_without_fetched_at(self):
        legacy = [issuer("2026-06-09"), issuer("2026-06-10", shares=900)]
        self.append(issuer("2026-06-10"), "2026-06-11T01:00:00Z")
        merged = merge_observations(read_observations(self.scheduled), legacy, as_of=NOW)
        self.assertEqual([row["shares_outstanding"] for row in merged], [1000, 1000])
        self.assertEqual(merge_observations(legacy, as_of="2026-06-09T12:00:00Z"), [])


class HistoryPriorityTest(TemporaryStoreTest):
    def store(self, *rows, path=None):
        for row in rows:
            append_observations([row], path or self.scheduled, fetched_at=row["available_at"])

    def load(self, **kwargs):
        return leverage_api.load_leverage_history(now=NOW, **kwargs)

    def test_late_market_context_cannot_reenter_rebalance(self):
        row = issuer("2025-01-06", market_context_fetched_at="2025-01-10T00:00:00Z",
                     underlying_return_today=-0.2)
        self.scheduled.write_text(json.dumps([row]), encoding="utf-8")
        for cutoff, expected in [("2025-01-07", None), ("2025-01-10", -0.2)]:
            history = self.load(as_of=f"{cutoff}T00:00:00Z")
            self.assertEqual(history["underlying_returns"].get("SPX"), expected)
            dataset = leverage_api.load_leverage_dataset(history=history)
            current = dataset["underlyings"][0]["current_day_estimated_rebalance"]
            self.assertEqual(current["underlying_return"], expected)
        self.fetch.assert_not_called()

    def test_expected_session_skips_weekends_and_holidays(self):
        expected = leverage_api.expected_observation_date
        self.assertEqual(expected(NOW), "2026-06-11")
        self.assertEqual(expected(datetime(2026, 6, 22, 12, tzinfo=timezone.utc)), "2026-06-18")
        self.assertEqual(expected(datetime(2026, 6, 12, 3, tzinfo=timezone.utc)), "2026-06-10")

    def test_fresh_store_is_not_refetched(self):
        self.store(issuer("2026-06-11"))
        history = self.load()
        self.fetch.assert_not_called()
        self.assertEqual(history["provider_type"], "scheduled_immutable_store")
        self.assertEqual(history["ingestion"]["stale_tickers"], [])

    def test_stopped_store_triggers_a_fetch_and_keeps_history(self):
        self.store(issuer("2026-05-01"))
        self.store(issuer("2026-05-04", shares=1010), path=self.captured)
        self.available(issuer("2026-06-11", shares=1020))
        history = self.load()
        self.assertEqual([row["observation_date"] for row in history["rows"]],
                         ["2026-05-01", "2026-05-04", "2026-06-11"])
        self.assertEqual(len(read_observations(self.scheduled)), 1)
        self.assertEqual(len(read_observations(self.captured)), 2)
        self.load()
        self.fetch.assert_called_once()

    def test_failed_refresh_keeps_stored_history(self):
        self.store(issuer("2026-05-01"))
        dataset = leverage_api.load_leverage_dataset(history=self.load())
        self.assertEqual((dataset["status"], dataset["as_of"]), ("AVAILABLE", "2026-05-01"))
        self.assertEqual(dataset["ingestion"]["live_refresh"], "UNAVAILABLE")
        self.assertEqual(dataset["ingestion"]["stale_tickers"], ["SPXL"])
        self.assertEqual(dataset["provider_diagnostics"][0]["last_fetch_error"], "offline")

    def test_past_as_of_uses_the_revision_known_then_without_network(self):
        self.store(issuer("2026-06-10"), issuer("2026-06-10", shares=1500, seen="2026-06-12T01:00:00Z"))
        dataset = leverage_api.load_leverage_dataset(history=self.load(as_of="2026-06-11T12:00:00Z"))
        self.assertEqual(dataset["underlyings"][0]["aum_usd"], 10000)
        self.assertEqual(dataset["point_in_time"]["requested_as_of"], "2026-06-11T12:00:00Z")
        self.fetch.assert_not_called()
        self.prices.assert_not_called()

    def test_future_as_of_is_clamped_to_now(self):
        self.store(issuer("2026-06-11"))
        self.assertEqual(self.load(as_of="2099-12-31")["as_of"], NOW.isoformat())

    def test_explicit_csv_is_used_alone(self):
        self.store(issuer("2026-06-11"))
        path = self.root / "own.csv"
        path.write_text("date,published_at,symbol,underlying,leverage,nav,shares_outstanding\n"
                        "2026-06-10,2026-06-10,OWN,SPX,2,10,50\n"
                        "2026-06-20,2026-06-20,OWN,SPX,2,10,70\n", encoding="utf-8")
        os.environ["LEVERAGED_ETF_CSV"] = str(path)
        self.fetch.side_effect = leveraged_etf.load_leveraged_etf_provider
        history = self.load()
        self.assertEqual([(row["ticker"], row["observation_date"]) for row in history["rows"]],
                         [("OWN", "2026-06-10")])
        path.unlink()
        self.assertEqual(self.load()["status"], "UNAVAILABLE")

    def test_monitor_and_api_share_history_and_spx_return(self):
        self.store(issuer("2026-06-10"), issuer("2026-06-11", shares=1010))
        history = self.load()
        dataset = leverage_api.load_leverage_dataset(history=history)
        view = leveraged_etf.leveraged_etf_view(dataset, target_underlying="SPX")
        direct = leveraged_etf.calculate_leveraged_etf(
            history["rows"], as_of=history["as_of"], underlying_returns=history["underlying_returns"])
        self.assertIn("SPX", history["underlying_returns"])
        self.assertEqual(view["current_day_estimated_rebalance"],
                         direct["current_day_estimated_rebalance"])
        self.assertEqual(view["current_day_estimated_rebalance"]["status"], "AVAILABLE")
        self.assertEqual(view["estimated_net_capital_flow_usd"], 100)


class MarketContextTest(TemporaryStoreTest):
    def test_issuer_row_joins_its_own_session_after_the_next_one_opened(self):
        rows, returns, diagnostics = leveraged_etf.enrich_underlying_market_context(
            [issuer("2026-06-10"), issuer("2026-06-11")])
        closes = {candle["timestamp"][:10]: candle["close"] for candle in price_history()["candles"]}
        self.assertAlmostEqual(returns["SPX"], closes["2026-06-11"] / closes["2026-06-10"] - 1)
        self.assertEqual(rows[1]["liquidity_observation_date"], "2026-06-11")
        self.assertIsNone(rows[0].get("adv20_notional_usd"))
        self.assertEqual(diagnostics["status"], "AVAILABLE")

    def test_complete_context_needs_no_request(self):
        rows, _returns, _diagnostics = leveraged_etf.enrich_underlying_market_context([issuer("2026-06-11")])
        self.prices.reset_mock()
        _rows, returns, diagnostics = leveraged_etf.enrich_underlying_market_context(rows)
        self.prices.assert_not_called()
        self.assertEqual((list(returns), diagnostics["status"]), (["SPX"], "NOT_REQUIRED"))

    def test_open_bar_is_not_saved(self):
        rows, _returns, diagnostics = leveraged_etf.enrich_underlying_market_context(
            [issuer("2026-06-12")], completed_only=True)
        self.assertIsNone(rows[0].get("underlying_return_today"))
        self.assertIn("SPX", diagnostics["errors"])


class CollectorTest(TemporaryStoreTest):
    def collect(self, **kwargs):
        # Stored timestamps come from the real clock because the join does too.
        return collector.collect(config={"providers": [PROVIDER]}, **kwargs)

    def test_saves_liquidity_and_health_and_is_idempotent(self):
        self.available(issuer("2026-06-11"))
        first, second = self.collect(), self.collect()
        self.assertEqual((first["status"], first["inserted"]), ("AVAILABLE", 1))
        self.assertEqual((second["inserted"], second["duplicate_count"]), (0, 1))
        stored = read_observations(self.scheduled)
        self.assertEqual(len(stored), 1)
        for field in (*leveraged_etf.MARKET_CONTEXT_REQUIRED, "liquidity_available_at"):
            self.assertIsNotNone(stored[0][field])
        saved = json.loads(self.health.read_text(encoding="utf-8"))
        self.assertEqual(saved["providers"][0]["latest_observation"], "2026-06-11")

    def test_if_stale_skips_the_network_when_complete(self):
        self.available(issuer("2026-06-11"))
        self.collect()
        self.fetch.reset_mock()
        self.assertEqual(self.collect(if_stale=True, now=NOW)["status"], "UP_TO_DATE")
        self.fetch.assert_not_called()
        self.collect(if_stale=True)
        self.fetch.assert_called_once()

    def test_failure_is_reported_and_keeps_the_last_success(self):
        self.available(issuer("2026-06-11"))
        succeeded = self.collect()["providers"][0]["last_success"]
        self.fetch.side_effect = OSError("offline")
        report = self.collect()
        self.assertEqual(report["status"], "UNAVAILABLE")
        self.assertEqual(report["providers"][0]["last_success"], succeeded)
        self.assertEqual(report["providers"][0]["last_fetch_error"], "offline")
        self.assertEqual(len(read_observations(self.scheduled)), 1)


if __name__ == "__main__":
    unittest.main()
