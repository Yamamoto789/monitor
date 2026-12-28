"""Offline provider and point-in-time tests. Never use the user's feeds or archive."""

import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from data_sources import cboe, marketdata, mechanical_flow_prices, occ
from data_sources.us_leverage import to_dashboard_payload
from market_hours import is_us_equity_market_open
from mechanical.archive import archived_row, capture, inspect_archive
from mechanical_flow_monitor import _momentum_by_universe, load_parameters
from monitor_api.option_cache import load_disk_cache, save_disk_cache
from monitor_api.option_routes import handle_occ
from monitor_cache import SnapshotCache
from scripts import validation_archive

DAY = date(2026, 12, 24)
NOW = datetime(2026, 12, 24, 18, 20, tzinfo=timezone.utc)
SERIES = """Series Search Results for SPX
ProductSymbol year Month Day Integer Dec C/P Call Put Position Limit
SPXW\t\t2026\t12\t24\t7000\t000\tC P\t77\t12\t0
SPXW\t\t2026\t12\t28\t7000\t125\tC P\t0\t42\t0
SPX\t\t2027\t01\t15\t7000\t125\tC P\t13\t32\t0
2SPX\t\t2027\t01\t15\t7000\t125\tC P\t55\t12\t0
"""
VOLUME = """quantity,underlying,symbol,actype,porc,exchange,actdate
12,SPX,SPX,C,C,CBOE,12/24/2026,
17,SPX,SPX,F,P,CBOE,12/24/2026,
23,SPX,SPXW,M,C,CBOE,12/24/2026,
24,SPX,SPXW,C,P,CBOE,12/24/2026,
36,SPX,SPXO,C,P,CBOE,12/24/2026,
"""


class Reports(unittest.TestCase):
    def test_oi_filters_products_and_expired_series(self):
        data = occ.parse_series(SERIES, DAY)
        self.assertEqual(data["top_puts"], [(7000.125, 74)])
        self.assertEqual(data["call_oi"], 13)
        self.assertEqual(data["series_count"], 2)
        self.assertIsNone(data["settlement_date"])
        for malformed in (
            SERIES.replace("SPXW", "SPXO"),
            SERIES + SERIES.splitlines()[3],
            "<html>blocked</html>",
        ):
            with self.assertRaises(ValueError):
                occ.parse_series(malformed, DAY)

    def test_no_cross_day_or_double_counted_volume(self):
        data = occ.parse_volume(VOLUME, DAY)
        self.assertEqual(data["account_quantities"]["C"], {"call": 12, "put": 24})
        for malformed in (
            VOLUME.replace("12/24/2026", "12/23/2026"),
            VOLUME + VOLUME.splitlines()[1],
            VOLUME.replace("17,", "-1,"),
        ):
            with self.assertRaises(ValueError):
                occ.parse_volume(malformed, DAY)

    def test_archived_oi_never_counts_as_quote_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            capture("occ_oi", occ.parse_series(SERIES, DAY), NOW, root)
            capture("occ_volume", occ.parse_volume(VOLUME, DAY), NOW, root)
            self.assertEqual(inspect_archive(NOW - timedelta(seconds=1), root)["status"], "EMPTY")
            coverage = inspect_archive(NOW, root)["coverage"]
            self.assertEqual(
                (coverage["occ_oi"], coverage["occ_volume"], coverage["options"], coverage["complete"]),
                (1, 1, 0, 0),
            )
            self.assertIsNone(archived_row("occ_oi", DAY + timedelta(days=4), NOW, root))

    def test_one_failed_provider_uses_labeled_local_copy(self):
        data = occ.parse_series(SERIES, DAY)
        archived = {"data": data, "fetched_at": NOW.isoformat()}
        with (
            patch("monitor_api.option_routes.option_cache", SnapshotCache()),
            patch.object(occ, "fetch_series", side_effect=TimeoutError("timeout")),
            patch.object(occ, "fetch_volume", return_value=occ.parse_volume(VOLUME, DAY)),
            patch("mechanical.archive.archived_row", return_value=archived),
            patch("market_calendar.last_completed_us_session", return_value=DAY),
        ):
            result = handle_occ({}, {})
            self.assertTrue(result["oi"]["archived"])
            self.assertNotIn("series", result["oi"])
            self.assertEqual(result["errors"], {"oi": "timeout"})
            self.assertNotIn("archived", result["volume"])
            self.assertEqual(result["status"], "DEGRADED_STALE_FALLBACK")
            with self.assertRaises(ValueError):
                handle_occ({"symbol": "NDX"}, {})

    def test_skip_present_sources_on_retry(self):
        saved = {"observation_date": str(DAY), "revision": 1, "fetched_at": NOW.isoformat()}
        with (
            patch.object(validation_archive, "archived_row", return_value=saved),
            patch("urllib.request.urlopen", side_effect=AssertionError("offline")) as net,
        ):
            self.assertEqual(
                validation_archive.collect(missing_only=True),
                dict.fromkeys(("occ_oi", "occ_volume", "mechanical"), saved),
            )
            net.assert_not_called()


def chain():
    return {
        "s": "ok",
        "underlying": ["SPX", "SPX"],
        "optionSymbol": ["SPXW270115C07000000", "SPX270115P07000000"],
        "updated": [int(NOW.timestamp())] * 2,
        "underlyingPrice": [7012] * 2,
        "bid": [11, 12],
        "ask": [12, 13],
        "volume": [3, 5],
        "openInterest": [7, 9],
        "iv": [0.19, 0.20],
    }


class LicensedSources(unittest.TestCase):
    def test_market_data_columns_and_identity(self):
        data = marketdata.convert(chain(), "SPX")
        self.assertEqual(data["options"][0]["strike"], 7000)
        self.assertEqual(data["options"][1]["open_interest"], 9)
        self.assertFalse(data["source_metadata"]["analysis_price"]["intraday_eligible"])
        for fault in (
            {"updated": [1, 2]},
            {"underlying": ["SPY", "SPX"]},
            {"bid": [11]},
            {"openInterest": [None, 2]},
            {"iv": [float("nan"), 0.2]},
            {"optionSymbol": ["SPY270115C07000000", "SPX270115P07000000"]},
        ):
            with self.assertRaises(ValueError):
                marketdata.convert({**chain(), **fault}, "SPX")

    def test_no_token_no_network_and_no_paid_retry(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(marketdata, "urlopen") as http:
            with self.assertRaises(RuntimeError):
                marketdata.fetch_and_convert("SPX")
            http.assert_not_called()
            os.environ["MONITOR_MARKETDATA_TOKEN"] = "sentinel"
            http.return_value.__enter__.return_value.status = 204
            with self.assertRaisesRegex(RuntimeError, "cache miss"):
                marketdata.fetch_and_convert("SPX")
            http.assert_called_once()
            url = http.call_args.args[0].full_url
            self.assertIn("mode=cached", url)
            self.assertNotIn("sentinel", url)

    def test_old_cached_data_is_rejected(self):
        response = io.BytesIO(json.dumps(chain()).encode())
        response.status = 203
        with (
            patch.dict(os.environ, {"MONITOR_MARKETDATA_TOKEN": "sentinel"}),
            patch.object(marketdata, "urlopen", return_value=response),
            patch.object(marketdata, "last_completed_us_session", return_value=DAY + timedelta(days=4)),
            patch.object(marketdata, "datetime", wraps=datetime) as clock,
        ):
            clock.now.return_value = NOW + timedelta(days=4)
            with self.assertRaisesRegex(ValueError, "stale"):
                marketdata.fetch_and_convert("SPX")

    def test_file_modification_time_cannot_rejuvenate_old_quotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ("SPX", "marketdata", None, None)
            data = {
                "symbol": "SPX",
                "provenance": {"source": "marketdata"},
                "timestamp": "2020-03-23T20:00:00Z",
            }
            save_disk_cache(data, *args, cache_dir=Path(tmp))
            self.assertIsNone(load_disk_cache(*args, 900, cache_dir=Path(tmp)))

    def test_local_file_must_match_underlying(self):
        raw = {
            "timestamp": NOW.isoformat(),
            "data": {
                "symbol": "^SPX",
                "current_price": 6998,
                "options": [
                    {"option": key, "bid": 10, "ask": 11, "iv": 0.2, "volume": 7, "open_interest": 45}
                    for key in chain()["optionSymbol"]
                ],
            },
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MONITOR_CBOE_DIR": tmp}),
            patch.object(cboe, "datetime", wraps=datetime) as clock,
        ):
            clock.now.return_value = NOW
            path = Path(tmp) / "SPX.json"
            path.write_text(json.dumps(raw))
            self.assertEqual(cboe.fetch_and_convert("SPX")["symbol"], "SPX")
            raw["data"]["symbol"] = "SPY"
            path.write_text(json.dumps(raw))
            with self.assertRaises(ValueError):
                cboe.fetch_and_convert("SPX")
            with self.assertRaises(ValueError):
                cboe.fetch_and_convert("../SPX")


class Alignment(unittest.TestCase):
    def test_ticker_alias_stays_local_to_yahoo(self):
        with patch.object(
            mechanical_flow_prices, "fetch_yahoo_daily", return_value=[{"date": str(DAY)}]
        ) as yahoo:
            rows = mechanical_flow_prices._security_history("BRK.B", 5)
            yahoo.assert_called_once_with("BRK-B", 5)
            self.assertEqual(rows[0]["symbol"], "BRK.B")

    def test_finra_receipt_is_upper_bound_only(self):
        row = {
            "as_of": "2026-11",
            "debit_balance_usd": 3e9,
            "cash_free_credit_usd": 1e9,
            "margin_free_credit_usd": 1e9,
        }
        result = to_dashboard_payload([row, {**row, "as_of": "2026-12"}], [], "SPX", finra_received=NOW)
        self.assertEqual(result["finra"]["publicationDate"], [NOW.isoformat()])
        self.assertEqual(result["finra"]["publicationDateQuality"], ["OBSERVED_AT_FETCH"])
        self.assertGreater(
            datetime.fromisoformat(to_dashboard_payload([row], [], "SPX")["finra"]["publicationDate"][0]), NOW
        )

    def test_short_member_does_not_erase_sector(self):
        dates = [str(DAY - timedelta(days=i)) for i in reversed(range(280))]
        matrix = {str(i): {day: 100 + i * j for j, day in enumerate(dates)} for i in range(6)}
        matrix["short"] = {dates[-1]: 1}
        del matrix["0"][dates[-5]]
        group = {"name": "sector", "effective_date": dates[0], "source": "test", "tickers": list(matrix)}
        groups, combined, errors = _momentum_by_universe(
            {"sector": group}, matrix, load_parameters()["momentum"], [{"date": d} for d in dates]
        )
        self.assertEqual(groups["sector"]["universe"]["excluded"], ["0", "short"])
        self.assertEqual(combined["as_of"], dates[-1])
        self.assertIn("sector", errors)

    def test_early_close_and_holiday(self):
        self.assertTrue(is_us_equity_market_open(NOW - timedelta(minutes=21)))
        self.assertFalse(is_us_equity_market_open(NOW))
        self.assertFalse(is_us_equity_market_open(NOW + timedelta(days=1)))
