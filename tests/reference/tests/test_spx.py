"""SPX public model and local export must stay separate, including in the archive."""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from data_sources import cboe, occ, spx_surface
from data_sources.cboe_csv import parse_spx_csv
from data_sources.option_contracts import valid_chain
from data_sources.spx_surface import Surface
from market_calendar import contract_settlement
from mechanical.archive import capture
from monitor_api import options, runtime, spx
from monitor_cache import SnapshotCache
from spx_estimate import estimate

NOW = datetime(2026, 12, 24, 18, 20, tzinfo=timezone.utc)
GRID = {
    "symbol": "SPX",
    "spot": 7000,
    "as_of": "2026-12-24T18:15:00Z",
    "grid_size": 2,
    "tenors": [0.001, 1.0],
    "moneyness": [-0.25, 0.25],
    "iv": [[0.2, 0.1], [0.4, 0.3]],
}
OI = {
    "source": "OCC Series Search",
    "symbol": "SPX",
    "excluded_expirations_through": "2026-12-24",
    "series": [
        dict(root="SPXW", expiration="2026-12-28", strike=7000, call_oi=60, put_oi=20),
        dict(root="SPX", expiration="2027-01-15", strike=10000, call_oi=10, put_oi=10),
    ],
}
HEADER = """
Standard & Poors 500 Index,Last: 7000.0,Change: 1.2
"Date: December 24, 2026, 1:15 PM EST",Bid: 6998,Ask: 7001,Size: 1*1,Volume: 0
Expiration Date,Calls,Last Sale,Net,Bid,Ask,Volume,IV,Delta,Gamma,Open Interest,Strike,Puts,Last Sale,Net,Bid,Ask,Volume,IV,Delta,Gamma,Open Interest
"""
PAIR = "Mon Dec 28 2026,SPXW261228C07000000,8,0,10,12,12,20%,0.5,0.1,15,7000,SPXW261228P07000000,6,0,9,11,15,0.22,-0.5,0.1,7\n"
BODY = (HEADER + PAIR).encode()


class PublicEstimate(unittest.TestCase):
    def test_surface_boundaries_orientation_and_no_extrapolation(self):
        s = Surface(GRID, NOW)
        self.assertAlmostEqual(s.interpolate(0.001, 0.25), 0.1)
        self.assertAlmostEqual(s.interpolate(1, -0.25), 0.4)
        self.assertAlmostEqual(s.interpolate(0.5005, 0), 0.25)
        self.assertIsNone(s.interpolate(0.0009, 0))
        self.assertIsNone(s.interpolate(0.5, 0.251))

    def test_bad_input_never_substitutes_zero(self):
        for change in (
            {"symbol": "SPY"},
            {"as_of": "2026-12-23T18:15:00Z"},
            {"as_of": "2026-12-24T18:21:00Z"},
            {"as_of": "2026-12-24T18:15:00"},
            {"spot": True},
            {"iv": [[0.1, 0.2]]},
            {"tenors": [0.3, 0.3]},
            {"iv": [[0.1, float("nan")], [0.1, 0.2]]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                Surface({**GRID, **change}, NOW)
        for change in ({"excluded_expirations_through": "2026-12-23"}, {"series": OI["series"][1:]}):
            with self.assertRaises(ValueError):
                estimate(Surface(GRID, NOW), {**OI, **change}, NOW)

    def test_model_coverage_does_not_count_as_quotes(self):
        report = estimate(Surface(GRID, NOW), OI, NOW)
        self.assertEqual(report["oi_coverage"], 0.8)
        self.assertEqual(report["series_used"], 1)
        self.assertGreater(report["estimated_gex_usd_per_pct"], 0)
        self.assertFalse(valid_chain(report))
        self.assertFalse(report["quote_chain"])
        self.assertNotIn("options", report)
        self.assertIsNone(report["oi_settlement_date"])

    def test_unavailable_surface_keeps_oi_but_never_invents_iv_or_prices(self):
        result = estimate(None, OI, NOW)
        self.assertEqual(result["kind"], "OI_ONLY")
        self.assertIsNone(result["estimated_gex_usd_per_pct"])
        self.assertIsNone(result["surface_as_of"])
        self.assertEqual(result["oi_coverage"], 0)
        row = result["by_expiry"]["2026-12-28"][0]
        self.assertEqual(row["put_oi"], 20)
        self.assertIsNone(row["estimated_iv"])
        self.assertNotIn("ask", row)

    def test_labeled_fallback_and_cache(self):
        with (
            patch.object(runtime, "option_cache", SnapshotCache()),
            patch.object(spx, "datetime", wraps=datetime) as clock,
            patch("market_calendar.last_completed_us_session", return_value=NOW.date()),
            patch.object(spx_surface, "fetch_surface", return_value=GRID) as grid,
            patch.object(occ, "fetch_series", side_effect=TimeoutError),
            patch(
                "mechanical.archive.archived_row", return_value={"data": OI, "fetched_at": NOW.isoformat()}
            ),
        ):
            clock.now.return_value = NOW
            self.assertTrue(spx.handle_estimate({}, {})["oi_archived"])
            self.assertEqual(spx.handle_estimate({}, {})["kind"], "MODEL_ESTIMATE")
            self.assertNotIn("by_expiry", spx.handle_estimate({}, {}))
            near = spx.handle_estimate({"expiration": "2026-12-28"}, {})
            self.assertGreater(near["series"][0]["estimated_iv"], 0)
            self.assertNotIn("bid", near["series"][0])
            far = spx.handle_estimate({"expiration": "2027-01-15"}, {})
            self.assertIsNone(far["series"][0]["estimated_iv"])
            self.assertIsNone(far["series"][0]["estimated_gex_usd_per_pct"])
            self.assertEqual(far["series"][0]["call_oi"], 10)
            with self.assertRaises(ValueError):
                spx.handle_estimate({"expiration": "2025-01-01"}, {})
            grid.assert_called_once()
            with self.assertRaises(ValueError):
                spx.handle_estimate({"symbol": "SPY"}, {})


class LocalCSV(unittest.TestCase):
    def setUp(self):
        clock = patch.object(cboe, "datetime", wraps=datetime)
        clock.start().now.return_value = NOW
        self.addCleanup(clock.stop)

    def test_export_runs_without_network_and_stays_out_of_close_archive(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError):
            chain = cboe.from_csv(BODY)
            report = spx.analyze_csv(BODY)
        self.assertEqual(chain["timestamp"], "2026-12-24T18:15:00Z")
        self.assertEqual(chain["options"][0]["iv"], 0.2)
        self.assertEqual(chain["options"][1]["open_interest"], 7)
        self.assertEqual(chain["options"][1]["option_symbol"], "SPXW261228P07000000")
        self.assertFalse(chain["source_metadata"]["analysis_price"]["intraday_eligible"])
        self.assertTrue(valid_chain(chain))
        self.assertTrue(report["exposure"]["total_gex_usd_per_pct"])
        self.assertNotIn("options", report)
        json.dumps(report, allow_nan=False)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            capture("options", chain, NOW, Path(tmp))

    def test_bad_exports(self):
        for body in (
            BODY + PAIR.encode(),
            BODY.replace(b"SPXW", b"SPY"),
            BODY.replace(b"2026,", b"2025,", 1),
            BODY.replace(b"1:15 PM", b"1:25 PM"),
            BODY.replace(b"EST", b"EDT"),
            BODY.replace(b",7000,", b",7001,"),
            BODY.replace(b",10,12,", b",13,12,"),
            BODY.replace(b"20%", b""),
            BODY.replace(b"Open Interest", b"Other"),
            BODY.replace(b"261228C", b"261228P"),
            BODY.replace(b"0.22", b"NaN"),
        ):
            with self.subTest(body=body[-130:]), self.assertRaises(ValueError):
                cboe.from_csv(body)

    def test_expiry_clock_and_dst(self):
        stamp = parse_spx_csv(BODY.replace(b"December", b"June").replace(b"EST", b"EDT"))
        self.assertTrue(stamp["timestamp"].endswith("-04:00"))
        self.assertEqual(contract_settlement("2026-12-24", "US_EQUITY", "SPXW").hour, 13)
        self.assertEqual(contract_settlement("2026-12-24", "US_EQUITY", "SPX").strftime("%H:%M"), "09:30")

    def test_local_replacement_invalidates_cache_and_ambiguous_files_fail(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MONITOR_CBOE_DIR": tmp}),
            patch.object(options, "option_cache", SnapshotCache()),
            patch.object(options, "_load_intelligence", return_value={"market": "US_EQUITY"}) as load,
        ):
            path = Path(tmp) / "SPX.csv"
            path.write_bytes(BODY)
            self.assertTrue(valid_chain(cboe.fetch_and_convert("SPX")))
            for data in (None, None, BODY + b"\n"):
                if data:
                    path.write_bytes(data)
                options.get_intelligence("SPX", "cboe", runtime.load_server_params())
            self.assertEqual(load.call_count, 2)
            (Path(tmp) / "SPX.json").write_text("{}")
            with self.assertRaises(ValueError):
                cboe.fetch_and_convert("SPX")
