"""Provider selection, data quality and publication boundaries. No network access."""

import json
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cross_strategy import build_momentum_agent_event
from mechanical_flow_backtest import point_in_time_value
from data_sources import mechanical_flow_prices as feeds
from data_sources.market_structure_csv import load_market_structure_csv
from market_stats import percentile
from market_structure_service import build_market_structure
from structure.catalog import US_CHANNELS
from structure.us import mechanical_snapshot_channels
from structure.configured import visible_rows


class PriceTests(unittest.TestCase):
    def setUp(self):
        clock = patch("market_calendar.last_completed_us_session", return_value=date(2026, 12, 24))
        clock.start()
        self.addCleanup(clock.stop)

    def test_completed_index_uses_fred_only(self):
        primary = [{"date": "2026-12-24", "close": 15}]
        with (
            patch.object(feeds, "fetch_fred_daily", return_value=primary),
            patch.object(feeds, "fetch_yahoo_daily", side_effect=AssertionError),
        ):
            self.assertEqual(feeds.fetch_daily("VIX"), primary)

    def test_timeout_uses_same_index_and_omits_unfinished_session(self):
        with (
            patch.object(feeds, "fetch_fred_daily", side_effect=TimeoutError),
            patch.object(
                feeds, "fetch_yahoo_daily", return_value=[{"date": "2026-12-24"}, {"date": "2026-12-28"}]
            ) as yahoo,
        ):
            rows = feeds.fetch_daily("SPX")
        self.assertEqual(yahoo.call_args.args[0], "^GSPC")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["symbol"], "SPX")
        self.assertIn("^GSPC", rows[0]["source"])

    def test_stale_backup_never_displaces_newer_primary_history(self):
        primary = [{"date": "2026-12-23", "close": 18}]
        with (
            patch.object(feeds, "fetch_fred_daily", return_value=primary),
            patch.object(feeds, "fetch_yahoo_daily", return_value=[{"date": "2026-12-22"}]),
        ):
            self.assertEqual(feeds.fetch_daily("^VIX"), primary)

    def test_rejects_missing_mismatched_and_nonfinite_observations(self):
        text = "observation_date,SP500\n2026-12-23,inf\n2026-12-24,2\n"
        self.assertEqual(len(feeds.parse_fred_csv(text, "SP500", "SPX")), 1)
        with self.assertRaisesRegex(ValueError, "returned SPY"):
            feeds.parse_yahoo_json(json.dumps({"chart": {"result": [{"meta": {"symbol": "SPY"}}]}}), "^GSPC")


class PublicationTests(unittest.TestCase):
    def test_csv_to_channel_retains_release_time_with_utc_offset(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.csv"
            path.write_text(
                "market,channel_id,metric,as_of,value,published_at\n"
                "US_EQUITY,us_fund_flows,net_flow,2026-12-22,5,\n"
                "US_EQUITY,us_fund_flows,net_flow,2026-12-23,99,2026-12-23T21:00:00-05:00\n"
                "US_EQUITY,us_short_interest,interest,2026-12-22,7,invalid\n"
            )
            inputs = load_market_structure_csv(path)
        self.assertIn("us_short_interest", inputs["errors"])
        payload = inputs["channels"]["us_fund_flows"]
        cutoff = datetime(2026, 12, 24, 1, 59, tzinfo=timezone.utc)
        self.assertEqual(len(visible_rows(payload, cutoff.date(), cutoff=cutoff)), 1)
        for day, expected in [("2026-12-23", 5), ("2026-12-24", 99)]:
            result = build_market_structure(
                "US_EQUITY", fetch_public=False, configured_inputs=inputs, as_of=day
            )
            channel = next(row for row in result["data"]["channels"] if row["channel_id"] == "us_fund_flows")
            self.assertEqual(channel["current_value"], expected)

    def test_cta_signal_and_sell_pressure_have_opposite_ranks(self):
        signals = [-1, 0, 0.5, 0.5, 1]
        pressure = [(1 - signal) * 50 for signal in signals]
        for signal, score in zip(signals, pressure):
            cta = {"aggregate_signal": signal, "historical_percentile": percentile(score, pressure)}
            channel = mechanical_snapshot_channels({"cta": cta}, US_CHANNELS, "SPX")["us_cta"]
            self.assertAlmostEqual(channel["percentile"], percentile(signal, signals) / 100)
        missing = {"cta": {"aggregate_signal": 0.2}}
        self.assertIsNone(mechanical_snapshot_channels(missing, US_CHANNELS, "SPX")["us_cta"]["percentile"])

    def test_midrank_filters_invalid_history_before_applying_minimum(self):
        sample = [-1, 1, 2, None, float("nan")]
        self.assertAlmostEqual(percentile(-1, sample, absolute=True), 100 / 3)
        self.assertIsNone(percentile(1, sample, minimum_history=4))
        self.assertIsNone(percentile(float("nan"), sample))

    def test_aum_never_uses_a_conditional_pressure_rank(self):
        for rank in (None, 24.0):
            etf = {
                "status": "AVAILABLE",
                "aum_usd": 100,
                "aum_percentile": rank,
                "rebalance_pressure_percentile": 95,
                "as_of": "2026-12-24",
            }
            channel = mechanical_snapshot_channels({"leveraged_etf": etf}, US_CHANNELS, "SPX")[
                "us_leveraged_etfs"
            ]
            self.assertEqual(channel["percentile"], None if rank is None else 0.24)
            self.assertEqual(channel["derived_metrics"]["minus_1pct_rebalance_pressure_percentile"], 95)


class VisibilityTests(unittest.TestCase):
    def test_missing_event_identity_or_date_suppresses_signal(self):
        for symbol, day, emits in (
            ("SPX", None, False),
            (None, "2026-12-23", False),
            ("SPX", "2026-12-23", True),
        ):
            event = build_momentum_agent_event(
                event="LEADERSHIP_BROADENING",
                underlying=symbol,
                sector=None,
                previous_state="WATCH",
                current_state="EXPANSION",
                evidence={},
                drivers=[],
                contrary_evidence=[],
                coverage=None,
                confidence=None,
                as_of=day,
            )
            self.assertEqual(event["emitted"], emits)

    def test_publication_order_respects_offsets_and_ignores_undated_rows(self):
        rows = [
            {"value": 999},
            {"available_at": "2026-12-23T21:00:00-05:00", "value": 3},
            {"published_at": "2026-12-23T23:45:00Z", "value": 2},
            {"publication_date": "2026-12-22", "value": 1},
        ]
        self.assertEqual(point_in_time_value(rows, "2026-12-23", "value"), 2)
        self.assertEqual(point_in_time_value(rows, "2026-12-24", "value"), 3)
        self.assertIsNone(point_in_time_value(rows, "2026-12-21", "value"))
