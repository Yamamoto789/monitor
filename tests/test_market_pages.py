"""No network, credentials or local observations are needed to exercise the Pages build."""

from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from scripts import build_market as market

NOW = datetime(2026, 12, 24, 21, tzinfo=timezone.utc)


def series(group, age=0):
    if group == "positions":
        return [["2026-12-21", *([100, 28, -15] * 4)]]
    weekly = group == "liquidity"
    step = 7 if weekly else 1
    fields = [6500000, 600000, 0] if weekly else [4.1, 4.3, 4.7]
    return [
        [
            (NOW.date() - timedelta(days=i * step + int(weekly) + age)).isoformat(),
            *fields,
        ]
        for i in reversed(range(market.LENGTHS[group]))
    ]


class TestMarketPages(TestCase):
    def test_columns_missing_and_sort(self):
        text = (
            "Date,10 Yr,30 Yr,2 Yr\n12/24/2026,4,5,3\n12/23/2026,4,,3\n12/22/2026,3,4,2"
        )
        self.assertEqual(
            market.parse_series(text, "rates"),
            [["2026-12-22", 2, 3, 4], ["2026-12-24", 3, 4, 5]],
        )
        with self.assertRaises(ValueError):
            market.parse_series(
                "observation_date,WALCL,WDTGAL,WLRRAOL\n2026-12-24,6700000,800000,3200",
                "liquidity",
            )

    def test_reject_bad_snapshot(self):
        for value in ("", float("nan"), True, 900):
            rows = series("rates")
            rows[-1][1] = value
            with self.assertRaises(ValueError):
                market.validate("rates", rows, NOW)
        for age in (-1, -7):
            with self.assertRaises(ValueError):
                market.validate("rates", series("rates", age), NOW)
        rows = series("rates")
        rows[-1] = rows[-2]
        with self.assertRaises(ValueError):
            market.validate("rates", rows, NOW)
        self.assertEqual(
            market.validate("liquidity", series("liquidity"), NOW)[-1][-1], 0
        )

    @patch("builtins.print")
    @patch.object(market.time, "sleep")
    def test_independent_fallback_and_no_backdating(self, sleep, log):
        def source(group, now):
            if group == "positions":
                raise TimeoutError()
            return series(group, 1 if group == "rates" else 0)

        with patch.object(market, "collect", side_effect=lambda k, _: series(k)):
            previous = market.build(NOW, {})
        with patch.object(market, "collect", side_effect=source):
            data = market.build(NOW + timedelta(hours=1), previous)
            for key in ("rates", "positions"):
                self.assertTrue(data[key]["fallback"])
                self.assertEqual(data[key]["fetched"], previous[key]["fetched"])
                self.assertEqual(data[key]["rows"], previous[key]["rows"])
            self.assertFalse(data["liquidity"]["fallback"])
            self.assertIsNone(market.build(NOW, {})["positions"])
        with (
            patch.object(market, "collect", side_effect=TimeoutError),
            self.assertRaises(RuntimeError),
        ):
            market.build(NOW, previous)
