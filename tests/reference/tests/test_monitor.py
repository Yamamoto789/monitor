"""Offline regression cases for the standalone monitor. No market data required."""
import json
import math
import ssl
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

import scheduler
from monitor_api import flow as flow_api, momentum as momentum_api
import market_structure_service as structure
import mechanical_flow_monitor as flow
from cftc_release_calendar import cftc_is_visible, cftc_publication_date
from data_sources.cboe_volatility import select_standard_monthly_vx
from data_sources.fred import parse_fred_payload
from data_sources.http_client import ssl_context
from data_sources.publication import FedH8PublicationPolicy
from data_sources.us_leverage import to_dashboard_payload, five_year_start
from macro import providers
from macro.composite import build_macro_snapshot
from macro.history import ScoreHistoryStore, session_reference
from macro.core import pit
from macro.reserve_liquidity import calculate_reserve_scarcity
from market_calendar import last_completed_us_session
from momentum_rotation import build_rotation_engine
from monitor_cache import SnapshotCache


def fred(name, values):
    csv = f"observation_date,{name}\n" + "".join(f"{day},{v}\n" for day, v in values)
    return parse_fred_payload(name, csv, api_json=False, as_of=date(2026, 12, 28))


class ReleaseTests(unittest.TestCase):
    def test_cot_regime_and_exceptions(self):
        self.assertEqual(cftc_publication_date("2026-12-08"), "2026-12-11")
        self.assertFalse(cftc_is_visible("2026-12-14", "2026-12-16T20:29:59Z"))
        self.assertTrue(cftc_is_visible("2026-12-14", "2026-12-16T20:30:00Z"))
        self.assertEqual(cftc_publication_date("2026-12-16"), "2026-12-18")
        self.assertEqual(cftc_publication_date("2026-12-30"), "2027-01-04")
        self.assertEqual(cftc_publication_date("2025-09-30"), "2025-11-19")
        with self.assertRaises(ValueError):
            cftc_publication_date("2026-12-23")

    def test_unknown_date_isolated(self):
        finra = dict(as_of="2026-10", debit_balance_usd=9e9,
                     cash_free_credit_usd=2e9, margin_free_credit_usd=1e9)
        row = dict(as_of="2026-12-14", open_interest=500, asset_long=20, asset_short=10,
                   asset_spread=2, leveraged_long=15, leveraged_short=12, leveraged_spread=3)
        payload = to_dashboard_payload([finra], [row, {"as_of": "2026-12-23"}], "SPX")
        self.assertEqual(payload["cftc"]["d"], ["2026-12-14"])
        self.assertEqual(payload["finra"]["r2"], [3])
        self.assertTrue(payload["provider_errors"])
        self.assertEqual(five_year_start(["2021-12-01", "2021-12-16", "2026-12-14"], 2), 1)

    def test_fed_publication_times(self):
        h8 = FedH8PublicationPolicy()
        self.assertEqual(h8.resolve_available_at(date(2024, 6, 5)).date(), date(2024, 6, 14))
        for name in ("DTWEXBGS", "DEXJPUS"):
            rows = fred(name, [("2026-01-14", 100)])
            self.assertFalse(pit(rows, "2026-01-20T21:14:59Z"))
            self.assertTrue(pit(rows, "2026-01-20T21:15:00Z"))

    def test_no_mixed_vx_curve(self):
        contracts = [{"expiration": expiry, "observation_date": day, "settlement": 20}
                     for expiry, day in [("2027-01-20", "2026-12-21"),
                                         ("2027-02-17", "2026-12-21"),
                                         ("2027-01-20", "2026-12-22")]]
        contracts.append({**contracts[-1], "expiration": "2027-02-17",
                          "published_at": "2026-12-22T23:00:00Z"})
        result = select_standard_monthly_vx(contracts, "2026-12-22T22:00:00Z")
        self.assertEqual(result, [{**contracts[2], "standard_monthly": True}])

    def test_session_boundaries(self):
        self.assertEqual(last_completed_us_session(datetime.fromisoformat("2026-12-24T17:59:00+00:00")),
                         date(2026, 12, 23))
        self.assertEqual(last_completed_us_session(datetime.fromisoformat("2026-12-24T18:00:00+00:00")),
                         date(2026, 12, 24))
        self.assertEqual(last_completed_us_session(datetime.fromisoformat("2027-01-04T16:00:00+00:00")),
                         date(2026, 12, 31))


class ServiceTests(unittest.TestCase):
    def test_cache_producers_are_independent(self):
        cache = SnapshotCache()
        entered, finish = Event(), Event()
        def load():
            entered.set()
            self.assertTrue(finish.wait(3))
            return 42
        with ThreadPoolExecutor(3) as pool:
            producer = pool.submit(cache.get, "A", 5, load)
            self.assertTrue(entered.wait(1))
            waiter = pool.submit(cache.get, "A", 5, self.fail)
            try:
                self.assertEqual(pool.submit(cache.get, "B", 5, lambda: 7).result(1), 7)
            finally:
                finish.set()
            self.assertEqual((producer.result(), waiter.result()), (42, 42))
        with self.assertRaises(ValueError):
            cache.get("A", 5, lambda: int("X"), refresh=True)
        self.assertEqual(cache.get("A", 5, lambda: 11), 11)

    def test_stale_fallback(self):
        old = {"cta": {"score": 80}, "current_mechanical_state": {"score": 90},
               "data_quality": {"indicators": [{"status": "FRESH"}]}}
        with patch.object(flow_api.snapshots, "read_last_successful_snapshot", return_value=old), \
             patch.object(flow, "build_mechanical_flow_snapshot", side_effect=RuntimeError("offline")), \
             patch.object(flow_api, "handle_leverage_series", return_value={}):
            result = flow_api._load_mechanical({}, True)
        self.assertIsNone(result["current_mechanical_state"]["score"])
        self.assertTrue(result["data_quality"]["indicators"][0]["stale"])
        self.assertEqual(old["current_mechanical_state"]["score"], 90)

    def test_no_option_batch_on_read(self):
        with patch.object(momentum_api, "handle_mechanical_flow", return_value={}), \
             patch.object(momentum_api, "_momentum_forward_batch", side_effect=AssertionError):
            self.assertEqual(momentum_api.handle_momentum_events({}, {})["events"], [])

    def test_tls(self):
        self.assertTrue(ssl_context().check_hostname)
        self.assertEqual(ssl_context().verify_mode, ssl.CERT_REQUIRED)

    def test_scheduler_utc(self):
        job = {"symbol": "TEST", "source": "fixture", "after_utc": "20:00", "weekdays": [0]}
        now = datetime(2026, 12, 28, 21, tzinfo=timezone.utc)
        with patch.object(scheduler, "load_schedule", return_value={"jobs": [job]}), \
             patch.object(scheduler, "snapshot_exists_on", return_value=True) as exists:
            self.assertEqual(scheduler.run_once(now)["skipped"], ["TEST@fixture"])
            self.assertEqual(exists.call_args.args[-1], "20261228")


class MacroTests(unittest.TestCase):
    def test_reserve_units_and_low_coverage(self):
        series = {"WRESBAL": fred("WRESBAL", [("2026-12-09", 2000000), ("2026-12-16", 2010000)])}
        series["TLAACBW027SBOG"] = fred("TLAACBW027SBOG", [("2026-12-09", 22000)])
        result = calculate_reserve_scarcity(series, "2026-12-22")
        self.assertEqual(result["metrics"]["reserve_changes_usd_bn"]["1w"], 10)
        macro = build_macro_snapshot(series=series, fetch_public=False, as_of="2026-12-22")
        self.assertIsNone(macro["score"])
        self.assertLessEqual(macro["confidence"]["overall_confidence"], macro["confidence"]["data_coverage"])

    def test_fallback_persists_and_is_marked(self):
        good = fred("SOFR", [("2026-12-15", 3.2)])
        with patch.dict(providers._PROVIDER_STATE, {}, clear=True):
            call = providers._resilient_provider_call
            call("fred", lambda: ({"SOFR": good}, []), lambda: None)
            result, health = call("fred", lambda: ({"SOFR": []}, ["offline"]), lambda: None)
            row = pit(result[0]["SOFR"], "2026-12-17")[-1]
            self.assertTrue(row["stale"])
            self.assertLessEqual(row["freshness_score"], 25)
            self.assertEqual(health["status"], "DEGRADED")
            _, health = call("japan_mof", lambda: {"status": "UNAVAILABLE"}, lambda: {})
            self.assertEqual(health["status"], "UNAVAILABLE")

    def test_history_gaps_and_corruption(self):
        rows = [{"date": "2026-12-18", "score": 32}, {"date": "2026-12-28", "score": 60}]
        self.assertEqual(session_reference(rows, "2026-12-28", 5), 32)
        self.assertIsNone(session_reference(rows[1:], "2026-12-28", 5))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "history.json"
            path.write_text("{")
            with self.assertRaises(ValueError):
                ScoreHistoryStore(path).load()
            self.assertEqual(path.read_text(), "{")


class MechanicalTests(unittest.TestCase):
    def test_missing_values_and_score(self):
        result = flow.build_current_mechanical_state({"sell_pressure_score": 98}, {}, {"score": 20},
                                                     None, {"forced_flow": {"score": 0}})
        self.assertAlmostEqual(result["score"], 51.81818, places=4)
        self.assertEqual(result["state"], "HIGH")
        self.assertIn("leveraged_etf_current_day", result["missing_components"])

    def test_future_and_expired(self):
        leverage = {"summary": {"cftc_leveraged_funds": {"published_at": "2000-01-01"}},
                    "cftc": {"leveragedLongChange": [-50], "leveragedGrossChange": [0]}}
        etf = {"status": "AVAILABLE", "published_at": "2099-01-01",
               "leverage_stock": {"gross_exposure_percentile": 33},
               "current_day_estimated_rebalance": {"status": "AVAILABLE", "historical_percentile": 80}}
        layers = flow.calculate_leverage_layers(leverage, etf, {})
        self.assertIsNone(layers["forced_flow"]["score"])
        self.assertIsNone(layers["leverage_stock"]["score"])
        self.assertEqual(layers["leverage_flow"]["components"]["cftc_gross_change"], 0)
        self.assertIsNone(flow.build_current_mechanical_state({}, etf, {}, None, layers)["score"])

    def test_market_structure_source(self):
        etf = {"provider_type": "local_csv", "status": "AVAILABLE", "aum_usd": 42}
        result = structure._mechanical_snapshot_channels({"leveraged_etf": etf}, structure.US_CHANNELS, "SPX")
        self.assertEqual(result["us_leveraged_etfs"]["source_type"], "user_supplied")
        self.assertNotEqual(result["us_leveraged_etfs"]["status"], "live")

    def test_insufficient_momentum_history(self):
        params = json.loads((ROOT / "config/mechanical_flow_params.json").read_text())
        with self.assertRaises(ValueError):
            flow.calculate_momentum({"A": {str(i): i + 1 for i in range(253)}}, params["momentum"], {})
        universe = {"market_benchmark": "SPY", "sectors": [], "semiconductor_classifications": []}
        result = build_rotation_engine({"SPY": {"2026-12-28": {}}}, universe, {})
        self.assertEqual(result["status"], "UNAVAILABLE")

    def test_semiconductor_strength_uses_soxx(self):
        def history(rate):
            return {str(date(2025, 1, 1) + timedelta(days=i)):
                    {"close": 100 * math.exp(rate * i / 63 + .01 * math.sin(i)), "volume": 100}
                    for i in range(260)}
        universe = json.loads((ROOT / "config/momentum_rotation_universes.json").read_text())
        params = json.loads((ROOT / "config/mechanical_flow_params.json").read_text())
        histories = {name: history(rate) for name, rate in
                     {"SPY": 0, "SPX": .3, "SOXX": -.1, "XLK": .1, "NVDA": .02}.items()}
        rotation = build_rotation_engine(histories, universe, params["momentum"]["lifecycle"])
        category = rotation["semiconductor_rotation"][0]
        self.assertGreater(category["rs_vs_soxx"], 0)
        self.assertEqual(category["market_benchmark"], "SPY")
        self.assertGreater(category["rs_vs_market"], 0)
        self.assertEqual(category["rs_vs_spx"], category["rs_vs_market"])
        self.assertTrue(rotation["methodology"]["formulae"])
        self.assertLess(rotation["securities"]["NVDA"]["sector_relative_strength_3m"], 0)

    def test_effective_rotation_constituents(self):
        days = [str(date(2025, 1, 1) + timedelta(days=i)) for i in range(260)]
        histories = {symbol: {day: {"close": 100 + i + math.sin(i), "volume": 100}
                              for i, day in enumerate(days)} for symbol in ("SPY", "XLK", "XLE", "NVDA", "SOXX")}
        universe = json.loads((ROOT / "config/momentum_rotation_universes.json").read_text())
        config = json.loads((ROOT / "config/mechanical_flow_params.json").read_text())["momentum"]["lifecycle"]
        chip = next(row for row in universe["semiconductor_classifications"] if row["ticker"] == "NVDA")
        chip["effective_date"] = days[-2]
        for day in days[-3:]:
            result = build_rotation_engine(histories, universe, config, as_of=day)
            self.assertEqual(result["as_of"], day)
            self.assertEqual(result["securities"]["NVDA"]["sector"], "Technology")
            self.assertEqual(bool(result["semiconductor_rotation"]), day >= days[-2])
            energy = next(row for row in result["sector_rotation"] if row["benchmark"] == "XLE")
            self.assertIsNone(energy["breadth"])
            self.assertEqual(energy["members_observed"], 0)
        universe["effective_date"] = days[-2]
        before = build_rotation_engine(histories, universe, config, as_of=days[-3])
        self.assertEqual(before["membership_scope"], "NO_EFFECTIVE_SAMPLE")
        self.assertFalse(before["securities"])
        universe["semiconductor_classifications"].append({**chip, "category": "New", "effective_date": days[-1]})
        universe["sectors"].append({
            "name": "Technology", "benchmark": "XLK", "tickers": [], "effective_date": days[-1],
        })
        result = build_rotation_engine(histories, universe, config)
        self.assertEqual([r["category"] for r in result["semiconductor_rotation"]], ["New"])
        self.assertEqual(result["securities"]["NVDA"]["sector"], "Semiconductors")
        self.assertEqual(len([s for s in result["sector_rotation"] if s["benchmark"] == "XLK"]), 1)
        universe["semiconductor_classifications"][-1]["end_date"] = days[-1]
        chip["end_date"] = days[-1]
        self.assertNotIn("NVDA", build_rotation_engine(histories, universe, config)["securities"])

    def test_buy_rebalance_does_not_create_sell_pressure(self):
        current = {"status": "AVAILABLE", "historical_percentile": 98, "sell_pressure_percentile": 0}
        etf = {"status": "AVAILABLE", "published_at": last_completed_us_session().isoformat(),
               "current_day_estimated_rebalance": current, "leverage_stock": {"gross_exposure_percentile": 26}}
        layers = flow.calculate_leverage_layers({}, etf, {})
        self.assertEqual(layers["leverage_stock"]["score"], 26)
        self.assertEqual(layers["forced_flow"]["score"], 0)
        score = flow.build_current_mechanical_state({}, etf, {}, None, layers)
        self.assertEqual(score["components"]["leveraged_etf_current_day"], 0)

    def test_missing_finra_and_future_config(self):
        result = structure.build_market_structure("US_EQUITY", fetchers={
            "us_margin": lambda: [], "us_cftc_equity_futures": lambda: [],
        }, configured_inputs={})
        channels = {item["channel_id"]: item for item in result["data"]["channels"]}
        self.assertEqual(channels["us_margin"]["status"], "error")
        future = {"market": "KR_EQUITY", "rows": [
            {"as_of": "2030-01-01", "metric": "net_flow", "value": 100}]}
        result = structure.build_market_structure("KR_EQUITY", fetch_public=False, as_of="2026-12-28",
            configured_inputs={"channels": {"kr_foreign_flows": future}})
        channel = next(row for row in result["data"]["channels"] if row["channel_id"] == "kr_foreign_flows")
        self.assertIsNone(channel["current_value"])
        self.assertEqual(channel["status"], "error")
        self.assertEqual(len(future["rows"]), 1)

    def test_offline_macro_providers(self):
        with patch.dict(providers._PROVIDER_STATE, {}, clear=True), \
             patch("urllib.request.urlopen", side_effect=OSError("offline")):
            result = build_macro_snapshot(timeout=.5, global_deadline=1)
        self.assertIsNone(result["score"])
        for provider in result["data_diagnostics"]["providers"].values():
            self.assertEqual(provider["status"], "UNAVAILABLE")
        json.dumps(result, allow_nan=False)
