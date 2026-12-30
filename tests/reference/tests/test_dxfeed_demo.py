"""No live feeds. Validate exact OCC coverage and each side's independent clock."""

import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from data_sources import dxfeed_demo as dx

STAMP = 1700000000000


def quotes(names):
    return {
        name: dict(eventSymbol=name, bidPrice=8.5, askPrice=9, bidTime=STAMP, askTime=STAMP + 1000)
        for name in names
    }


class DxDemo(unittest.TestCase):
    def setUp(self):
        report = dict(
            series=[
                dict(root=root, expiration="2099-01-16", rights="CP", strike=strike, call_oi=17, put_oi=5)
                for root in ("SPX", "SPXW")
                for strike in (7000, 7000.125)
            ]
        )
        occ = patch.object(dx.occ, "fetch_series", return_value=report)
        occ.start()
        self.addCleanup(occ.stop)

    def test_exact_strikes_batching_and_zero_bid(self):
        def sample(names):
            data = quotes(names)
            if ".SPX990116C7000" in data:
                data[".SPX990116C7000"]["bidPrice"] = 0
            return data

        with patch.object(dx, "BATCH", 3), patch.object(dx, "quotes", side_effect=sample) as fetch:
            result = dx.fetch_chain(strict=True)
        self.assertEqual(fetch.call_count, 3)
        self.assertIn(".SPXW990116P7000.125", fetch.call_args.args[0])
        self.assertEqual(result["coverage"], dict(requested=8, received=8, priced=8, valid=7))
        first, second = result["data"]["options"][:2]
        self.assertEqual(
            first,
            dict(
                option="SPX990116C07000000",
                open_interest=17,
                bid=0,
                ask=9,
                bid_time=STAMP,
                ask_time=STAMP + 1000,
            ),
        )
        self.assertEqual(second["open_interest"], 5)

    def test_retry_missing_only(self):
        def incomplete(names):
            return quotes(names[1:] if len(names) > 1 else names)

        with patch.object(dx, "quotes", side_effect=incomplete) as fetch:
            self.assertEqual(dx.fetch_chain(strict=True)["coverage"]["priced"], 8)
            self.assertEqual(fetch.call_args.args[0], [".SPX990116C7000"])

    def test_missing_bad_time_and_crossed_market_never_count(self):
        def incomplete(names):
            data = quotes(names)
            data[names[0]]["bidPrice"] = "NaN"
            data[names[3]]["askPrice"] = 6
            data[names[5]]["askTime"] = 0
            return data

        with patch.object(dx, "quotes", side_effect=incomplete):
            result = dx.fetch_chain()
            self.assertEqual(result["coverage"]["priced"], 5)
            self.assertIsNone(result["data"]["options"][0]["bid"])
            with self.assertRaises(dx.ChainError):
                dx.fetch_chain(strict=True)

    def test_wrong_symbol_future_or_missing_root(self):
        for edit in ({"eventSymbol": "SPY"}, {"askTime": 9999999999999}):

            def bad(names):
                data = quotes(names)
                data[names[0]].update(edit)
                return data

            with patch.object(dx, "quotes", side_effect=bad), self.assertRaises(dx.ChainError):
                dx.fetch_chain()
        with (
            patch.object(dx, "quotes", side_effect=lambda names: quotes(n for n in names if "SPXW" in n)),
            self.assertRaises(dx.ChainError),
        ):
            dx.fetch_chain()

    def test_request_only_posts_symbols_without_auth(self):
        names = [".SPX990116C7000"]
        data = quotes(names)
        with patch.object(
            dx, "urlopen", return_value=io.BytesIO(json.dumps(dict(status="OK", Quote=data)).encode())
        ) as post:
            self.assertEqual(dx.quotes(names), data)
        req = post.call_args.args[0]
        self.assertEqual(req.get_method(), "POST")
        self.assertIsNone(req.get_header("Authorization"))
        self.assertIsNone(req.get_header("Cookie"))
        self.assertEqual(parse_qs(req.data.decode())["symbols"], names)
