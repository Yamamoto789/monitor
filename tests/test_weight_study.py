"""No market downloads. Verify fold boundaries, prospective timing and source separation."""

from datetime import date, timedelta
import json
from math import sin
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from scripts import build_market, configure_chain
from mechanical import weight_study as ws, gamma_study as gs


def series(n=900):
    return [
        dict(
            day=str(date(2024, 1, 1) + timedelta(days=i)),
            score=40 + i % 10,
            close=5000 + sin(i / 12) * 50 + i,
            factors={key: 40 + 20 * sin(i / (k + 2)) for k, key in enumerate(ws.KEYS)},
        )
        for i in range(n)
    ]


class Calibration(TestCase):
    def test_simplex(self):
        self.assertEqual(ws.simplex([-4, 1, 1]), [0, 0.5, 0.5])
        self.assertIsNone(ws.calibration(series(126)))
        self.assertIsNone(ws.interval([(1, 1, 0, 0, 1)] * 200))

    @patch.object(ws, "interval", return_value=None)
    def test_holdout_does_not_fit_future(self, mock):
        rows = series()
        original = ws.calibration(rows)
        for r in rows:
            if r["day"] >= ws.FREEZE:
                r["close"] *= 1.03
                r["factors"]["cta"] = 90
        altered = ws.calibration(rows)
        self.assertEqual(original["folds"], altered["folds"])
        self.assertEqual(original["rolling"], altered["rolling"])
        for fold in original["folds"]:
            self.assertLess(fold["trainedThrough"], fold["start"])
            self.assertAlmostEqual(sum(fold["weights"]), 100, delta=0.005)
            self.assertGreaterEqual(min(fold["weights"]), 0)
        first = original["folds"][0]
        self.assertEqual(first["train"], 504)
        self.assertEqual(first["start"], rows[510]["day"])
        self.assertEqual(original["folds"][-1]["trainedThrough"], "2025-12-31")
        self.assertEqual(
            original["holdout"][1]["base"]["n"], len([r for r in rows if r["day"] >= ws.FREEZE]) - 5
        )

    def test_no_backdated_forecasts(self):
        rows = series(25)
        records = [
            ("2024-01-01", "2024-01-19T15:00:00+00:00", 30, 40),
            ("2024-01-01", "2024-01-24T15:00:00+00:00", 33, 44),
        ]
        self.assertEqual(ws.prospective(rows, records)["metrics"][1]["n"], 1)
        self.assertEqual(ws.prospective(rows[:-1], records)["metrics"][1]["n"], 0)
        self.assertEqual(ws.prospective(rows, records)["logged"], 1)

    def test_source_clock_and_quality(self):
        valid = dict(
            eligible=True, method="forward-v2", curves=[{}, {}, {}, dict(shock=0, call=300, put=100)]
        )

        def record(t, archived="2026-12-24T20:00+00:00", **changes):
            return ("2026-12-24T" + t + "+00:00", archived, json.dumps(dict(valid, **changes)))

        failed = [
            record("16:59"),
            record("18:01"),
            record("17:30", eligible=False),
            record("17:45", "2026-12-25T12:00+00:00"),
        ]
        self.assertEqual(gs.native_signals(failed), {})
        self.assertEqual(gs.native_signals(failed + [record("17:30")]), {"2026-12-24": 25.0})

    def test_proxy_checks(self):
        with self.assertRaises(ValueError):
            gs.daily_csv("date,price,gex\n2026-12-22,1,inf")
        with self.assertRaises(ValueError):
            gs.daily_csv("date,price,gex\n2026-12-22,1,1\n2026-12-22,2,3")
        self.assertEqual(gs.comparison(series(25), {})[0]["n"], 0)
        with self.assertRaises(ValueError):
            gs.comparison(series(25), {"2024-01-01": 110})
        with patch.object(gs, "daily_csv", return_value=[("2024-01-01", 50, 1)]):
            with self.assertRaises(ValueError):
                gs.net_study("", series(25))

    def test_split_requires_both_sides_and_availability(self):
        header = "date,available_at,call_gex,put_gex\n"
        row = "2026-12-23,2026-12-23T21:03:00Z,45,-55\n"
        self.assertEqual(gs.split_csv(header + row), {"2026-12-23": 55})
        for bad in (
            row + row,
            row.replace("23T", "24T"),
            row.replace("-55", "NaN"),
            row.replace("Z,45", ",45"),
        ):
            with self.assertRaises(ValueError):
                gs.split_csv(header + bad)

    def test_bundle_is_allowlisted(self):
        root = build_market.ROOT
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)
            (dest / "docs").mkdir()
            (dest / "extension").symlink_to(root / "extension", target_is_directory=True)
            configure_chain.package(dest)
            with ZipFile(dest / "docs/occ-monitor.zip") as z:
                self.assertEqual(set(z.namelist()), {"manifest.json", "worker.js", "bridge.js"})
                self.assertEqual(
                    json.loads(z.read("manifest.json"))["host_permissions"],
                    ["https://marketdata.theocc.com/*"],
                )
