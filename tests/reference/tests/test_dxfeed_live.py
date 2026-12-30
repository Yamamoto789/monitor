"""No network or secrets. Exercise the authenticated transport and snapshot boundary."""

import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from data_sources import dxfeed_live as dx

NOW = datetime(2026, 12, 28, 15, 30, tzinfo=timezone.utc)
MS = int(NOW.timestamp() * 1000)
DAY = MS // 86400000


class LiveFeedTests(unittest.TestCase):
    def setUp(self):
        self.feed = dx.LiveFeed("example.dxfeed.com", "test-only")
        self.payload = {"Trade": {}, "Summary": {}}
        for name in ("SPX", "VIX"):
            self.payload["Trade"][name] = dict(
                eventSymbol=name, dayId=DAY, price=20, time=MS - 5000, extra="discard"
            )
            self.payload["Summary"][name] = dict(
                eventSymbol=name, dayId=DAY, prevDayId=DAY - 4, prevDayClosePrice=21
            )
        self.delay = {}
        self.report = dict(
            series=[
                dict(root=root, expiration="2027-01-15", rights="CP", strike=7000, call_oi=7, put_oi=5)
                for root in ("SPX", "SPXW")
            ]
        )
        for target, attr, kwargs in (
            (dx.occ, "fetch_series", dict(return_value=self.report)),
            (dx, "datetime", dict(wraps=datetime)),
            (self.feed, "_events", dict(side_effect=self.respond)),
        ):
            mock = patch.object(target, attr, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)
        dx.datetime.now.return_value = NOW

    def respond(self, names, types):
        if types == "Trade,Summary":
            self.assertEqual(names, ["SPX", "VIX"])
            return self.payload
        self.assertEqual(types, "Quote")
        return dict(
            status="OK",
            Quote={
                k: dict(eventSymbol=k, bidPrice=1, askPrice=2, bidTime=MS - self.delay.get(k, 0), askTime=MS)
                for k in names
            },
        )

    def test_verified_snapshot_reuses_only_inventory(self):
        result = self.feed.snapshot()
        self.assertEqual(result["source"], "licensed-spx-v1")
        self.assertEqual(result["coverage"]["valid"], 4)
        self.assertNotIn("discard", json.dumps(result))
        self.assertNotIn("test-only", json.dumps(result))
        self.assertEqual(result["indices"]["Trade"]["SPX"]["time"], MS - 5000)
        self.assertNotIn("bid", self.feed.reference["data"]["options"][0])
        self.feed.snapshot()
        self.assertEqual(self.feed._events.call_count, 4)
        dx.occ.fetch_series.assert_called_once()

    def test_pricing_checks_coverage_and_age_after_computation(self):
        self.report["series"] = [
            dict(root=root, expiration="2027-01-15", rights="CP", strike=k, call_oi=7, put_oi=5)
            for root in ("SPX", "SPXW") for k in (6999, 7000, 7001)
        ]
        def paired_quotes(names, types):
            data = self.respond(names, types)
            for name, event in data.get("Quote", {}).items():
                shift = 7000 - int(name.split("C")[-1]) if "C" in name else 0
                event.update(bidPrice=4.9 + shift, askPrice=5.1 + shift)
            return data

        self.feed._events.side_effect = paired_quotes
        snapshot = self.feed.snapshot()
        report = dx.verify_pricing(snapshot)
        self.assertEqual(report["oi_coverage"], 1)
        self.assertEqual(report["used"], 12)
        self.assertEqual(report["age_ms"]["VIX"], 5000)
        dx.datetime.now.return_value = NOW.replace(minute=31)
        with self.assertRaisesRegex(dx.ChainError, "60 秒"):
            dx.verify_pricing(snapshot)
        dx.datetime.now.return_value = NOW
        for row in snapshot["data"]["options"]:
            row["open_interest"] = 0
        with self.assertRaisesRegex(dx.ChainError, "OI"):
            dx.verify_pricing(snapshot)
        snapshot["data"]["options"][0]["open_interest"] = None
        with self.assertRaisesRegex(dx.ChainError, "未平倉量"):
            dx.validate(snapshot, self.payload, NOW)

    def test_one_delayed_side_despite_current_chain_timestamp(self):
        self.delay[".SPXW270115P7000"] = 900000
        with self.assertRaisesRegex(dx.ChainError, "60 秒"):
            self.feed.snapshot()

    def test_delayed_future_missing_and_wrong_day_indices(self):
        for edit in (dict(time=MS - 900000), dict(time=MS + 1), dict(dayId=DAY - 1), dict(price=None)):
            with patch.dict(self.payload["Trade"]["VIX"], edit), self.assertRaisesRegex(dx.ChainError, "VIX"):
                self.feed.snapshot()
        del self.payload["Summary"]["SPX"]
        with self.assertRaisesRegex(dx.ChainError, "SPX"):
            self.feed.snapshot()

    def test_session_guard_before_network(self):
        dx.datetime.now.return_value = NOW.replace(hour=13)
        with self.assertRaises(dx.ChainError):
            self.feed.snapshot()
        dx.occ.fetch_series.assert_not_called()
        self.feed._events.assert_not_called()

    def test_no_redirect_or_credential_in_url(self):
        for host in (
            "",
            "dxfeed.com.evil.test",
            "demo.dxfeed.com",
            "tools.dxfeed.com",
            "example.dxfeed.com/path",
            "abc@a.dxfeed.com",
        ):
            with self.assertRaises(dx.ChainError):
                dx.LiveFeed(host, "test-only")
        for token in ("", "a\nb"):
            with self.assertRaises(dx.ChainError):
                dx.LiveFeed("example.dxfeed.com", token)
        feed = dx.LiveFeed("example.dxfeed.com", "test-only")
        with patch.object(dx, "HTTPSConnection") as conn:
            client = conn.return_value
            client.getresponse.return_value.status = 302
            with self.assertRaisesRegex(dx.ChainError, "302") as exc:
                feed._events(["SPX"], "Trade")
            method, path, body, headers = client.request.call_args.args
            self.assertEqual(method, "POST")
            self.assertEqual(headers["Authorization"], "Bearer test-only")
            self.assertNotIn("test-only", path + body + str(exc.exception))
            client.request.assert_called_once()
            client.close.assert_called_once()
