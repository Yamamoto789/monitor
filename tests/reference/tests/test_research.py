from datetime import date, timedelta
import gzip
import json
from math import log, sqrt
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase

from scripts import build_market
from mechanical import forward_study as forward, research, research_store


class ForwardTests(TestCase):
    def test_path_and_vol(self):
        gain, loss, vol = forward.outcome([100, 120, 90, 115])
        self.assertAlmostEqual(gain, 15)
        self.assertAlmostEqual(loss, 25)
        self.assertAlmostEqual(vol, 100 * sqrt(84 * (log(1.2) ** 2 + log(0.75) ** 2 + log(115 / 90) ** 2)))

    def test_completed_windows_only_and_ties(self):
        rows = [
            {"day": str(date(2026, 1, 1) + timedelta(days=i)), "score": 50, "close": 100} for i in range(23)
        ]
        result = forward.study(rows)
        for h, r in zip(forward.HORIZONS, result["horizons"]):
            self.assertEqual(r["total"]["n"], 23 - h)
            self.assertEqual(r["nonoverlap"]["n"], 22 // h)
            self.assertEqual(r["bands"][2]["n"], 23 - h)
            self.assertEqual(r["bands"][3], {"n": 0})
            self.assertIsNone(r["total"]["lossCorr"])
        rows[-1]["score"] = 100
        self.assertEqual(result, forward.study(rows))
        rows[-1]["day"] = rows[-2]["day"]
        with self.assertRaises(ValueError):
            forward.study(rows)

    def test_curve_has_no_future_rows_or_missing_values(self):
        text = "Date," + ",".join(research.TENORS) + "\n"
        for i in [1, 2, 3]:
            text += f"12/0{i}/2026," + "4.1," * 10 + ("N/A" if i == 1 else "3.8") + "\n"
        self.assertEqual(research.curves(text, date(2026, 12, 2)), [["2026-12-02", *[4.1] * 10, 3.8]])
        self.assertEqual(
            build_market.parse_series(text.replace("N/A", "3.8"), "rates")[-1][1:], [4.1, 4.1, 3.8]
        )

    def test_history_revisions_and_atomic_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "research.db"
            row = ("spx", "2026-12-24", {"net": 1}, {"data": [5]})
            self.assertEqual(research_store.append([row, row], db), 1)
            self.assertEqual(research_store.append([row], db), 0)
            self.assertEqual(
                research_store.append([(*row[:3], dict(row[3], received_at="changed"))], db), 0
            )
            self.assertEqual(research_store.append([(*row[:2], {"net": 2}, row[3])], db), 1)
            with self.assertRaises(ValueError):
                research_store.append([row, ("bad", "bad", {"v": float("nan")}, None)], db)
            self.assertEqual(research_store.inventory(db), [("spx", 1, row[1], row[1], 2)])
            with sqlite3.connect(db) as connection:
                encoded = connection.execute("SELECT chain_gzip FROM observations WHERE id=1").fetchone()[0]
                self.assertEqual(json.loads(gzip.decompress(encoded)), row[3])
