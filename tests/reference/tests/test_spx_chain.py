"""Offline SPX provider contract tests. No API keys or external accounts."""

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from data_sources import occ, spx_chain
from scripts import sync_spx

DAY = date(2026, 12, 23)
NOW = datetime(2026, 12, 23, 22, 20, tzinfo=timezone.utc)


def frame(rows):
    result = MagicMock()
    result.iter_rows.side_effect = lambda named: iter(rows)
    return result


class Quotes(unittest.TestCase):
    def setUp(self):
        self.rows = {
            root: [
                dict(
                    symbol=root,
                    expiration="2027-01-15",
                    strike=7000.125,
                    right=right,
                    created="2026-12-23T17:15:00.000",
                    timestamp=NOW,
                    bid=10,
                    ask=12,
                )
                for right in ("CALL", "PUT")
            ]
            for root in occ.ROOTS
        }
        self.client = MagicMock()
        self.client.option_history_eod.side_effect = lambda **kw: frame(self.rows[kw["symbol"]])
        self.client.option_snapshot_quote.side_effect = self.client.option_history_eod.side_effect
        self.client.option_list_contracts.return_value = frame(self.rows["SPX"] + self.rows["SPXW"])

    def fetch(self, live=False, verify=False):
        return spx_chain.fetch_chain(self.client, DAY, live=live, verify=verify, now=NOW)

    def test_daily_both_settlements_and_all_strikes(self):
        data = self.fetch()
        self.assertFalse(data["verified"])
        self.assertEqual(data["timestamp"], "2026-12-23T22:15:00+00:00")
        self.assertEqual(
            [r["option"] for r in data["data"]["options"]],
            [root + "270115" + right + "07000125" for root in occ.ROOTS for right in "CP"],
        )
        for root in occ.ROOTS:
            self.client.option_history_eod.assert_any_call(
                symbol=root, expiration="*", start_date=DAY, end_date=DAY
            )
        self.client.option_list_contracts.assert_not_called()

    def test_intraday_verification_and_missing_contract(self):
        result = self.fetch(live=True, verify=True)
        self.assertTrue(result["verified"])
        self.assertEqual(datetime.fromisoformat(result["data"]["options"][0]["quoted_at"]), NOW)
        self.client.option_snapshot_quote.assert_any_call(
            symbol="SPXW", expiration="*", current_day_only=True
        )
        self.client.option_list_contracts.assert_called_once_with(
            request_type="quote", date=DAY, symbol=["SPX", "SPXW"]
        )
        self.client.option_list_contracts.return_value = frame(self.rows["SPX"])
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.fetch(verify=True)

    def test_invalid_quotes_retained_without_inventing_prices(self):
        row = self.rows["SPX"][0]
        self.rows["SPX"].extend(
            [
                dict(row, strike=7100, bid=0),
                dict(row, strike=7110, bid=13),
                dict(row, strike=7120, ask=float("nan")),
            ]
        )
        data = self.fetch()["data"]["options"]
        self.assertEqual([r["bid"] for r in data[2:5]], [0, None, None])
        self.assertIsNone(data[3]["ask"])

    def test_mixed_session_duplicate_and_partial_root_rejected(self):
        original = self.rows["SPXW"]
        for invalid in (
            [],
            original[:1],
            original * 2,
            self.rows["SPX"],
            [dict(r, created="2026-12-22T17:15:00") for r in original],
        ):
            self.rows["SPXW"] = invalid
            with self.assertRaises(ValueError):
                self.fetch()

    def test_future_intraday_quote_rejected(self):
        self.rows["SPXW"][0]["timestamp"] = "2026-12-23T18:00:01-05:00"
        with self.assertRaisesRegex(ValueError, "session"):
            self.fetch(live=True)

    def test_holiday_delay_and_safe_replace(self):
        self.assertEqual(
            spx_chain.delayed_session(datetime.fromisoformat("2026-12-28T10:30:00+00:00")), date(2026, 12, 24)
        )
        self.assertEqual(spx_chain.delayed_session(datetime.fromisoformat("2026-12-24T22:15:00+00:00")), DAY)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "quotes.json"
            good = self.fetch()
            sync_spx.save(good, file)
            with self.assertRaises(ValueError):
                sync_spx.save(dict(good, timestamp="2025-01-01T00:00:00+00:00"), file)
            self.assertEqual(json.loads(file.read_text()), good)

    def test_occ_only_listed_sides_no_bids(self):
        text = (
            "Series Search Results for SPX\nProductSymbol year Month Day Integer Dec C/P Call Put Position Limit\n"
            "SPX\t2027\t1\t15\t7000\t000\tC\t12\t0\t0\nSPXW\t2027\t1\t15\t7000\t000\tP\t0\t1\t0"
        )
        inv = spx_chain.inventory(occ.parse_series(text, DAY), NOW)
        self.assertEqual(
            inv["data"]["options"],
            [
                {"option": "SPX270115C07000000", "open_interest": 12},
                {"option": "SPXW270115P07000000", "open_interest": 1},
            ],
        )

    def test_no_key_no_fallback_to_inventory(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(sync_spx, "save") as save:
            with self.assertRaisesRegex(ValueError, "THETADATA_API_KEY"):
                sync_spx.sync("eod", False)
            save.assert_not_called()
