"""No network, credentials or local observations are needed to exercise the Pages build."""

from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from scripts import build_market as market

NOW = datetime(2026, 12, 24, 21, tzinfo=timezone.utc)


def series(group, age=0):
    if group in ("positions", "combined"):
        return [["2026-12-21", *([100, 28, -15] * 4)]]
    if group in ("pressure", "seven"):
        width = 8 if group == "seven" else 5
        return [
            [
                (NOW.date() - timedelta(days=i)).isoformat(),
                *([42] * (width if i else 8 * width)),
            ]
            for i in reversed(range(126))
        ]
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
            if group in ("positions", "combined"):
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

    def test_close_model_no_lookahead_or_raw_prices(self):
        dates = [NOW.date() - timedelta(days=i) for i in reversed(range(440))]
        text = "observation_date,SP500\n" + "".join(f"{d},7000\n" for d in dates[:-1])
        base = market.pressure(text + f"{dates[-1]},7000", NOW.date())
        other = market.pressure(text + f"{dates[-1]},6790", NOW.date())
        self.assertEqual(base[:-1], other[:-1])
        self.assertEqual(len(base), 126)
        self.assertEqual(base[-1][1:6], [50] * 5)
        self.assertEqual(base[-1][1:6], base[-1][21:26])
        self.assertEqual(base[-1][6:11], other[-1][1:6])
        self.assertEqual(market.validate("pressure", base, NOW), base)
        base[-1][21] += 1
        with self.assertRaises(ValueError):
            market.validate("pressure", base, NOW)

    def test_invalid_or_short_price_inputs(self):
        text = "observation_date,SP500\n" + "".join(
            f"{NOW.date() - timedelta(days=i)},7000\n" for i in reversed(range(1, 440))
        )
        for tail in (
            "",
            "2026-12-24,nan",
            "2026-12-25,7100",
            "2026-12-24,-12",
            "2026-12-23,7200",
        ):
            with self.assertRaises(ValueError):
                market.pressure(text + tail, NOW.date())

    def test_feed_policy(self):
        from scripts.configure_chain import configure

        html = "<head>connect-src 'self';</head>"
        self.assertEqual(configure(html, ""), html)
        expected = "https://vendor.example/quotes/SPX.json"
        page = configure(html, expected)
        self.assertIn(expected, page)
        self.assertIn('data-seconds="900"', page)
        self.assertIn('data-seconds="5"', configure(html, expected, "5"))
        for invalid in ("-1", "4", "901", "5.1", '5">'):
            with self.assertRaises(ValueError):
                configure(html, expected, invalid)
        self.assertIn("connect-src 'self' https://vendor.example;", page)
        for url in (
            expected + "?key=bad",
            "https://user@example.org/feed.csv",
            "http://vendor.test/a.csv",
            'https://vendor.test/"><script>.csv',
        ):
            with self.assertRaises(ValueError):
                configure(html, url)

    def test_seven_alignment_and_shocks(self):
        import math
        from mechanical import pages_factors as model

        days = [NOW.date() - timedelta(days=i) for i in reversed(range(380))]
        inputs = {}
        for label, keys in (
            ("market", ("SP500", "VIXCLS")),
            ("sectors", model.SECTORS),
            ("IORB", ("IORB",)),
            ("SOFR", ("SOFR",)),
        ):
            inputs[label] = (
                "observation_date,"
                + ",".join(keys)
                + "\n"
                + "".join(
                    f"{day},"
                    + ",".join(
                        str(100 + i / 10 + math.sin(i / (k + 1)))
                        for k in range(len(keys))
                    )
                    + "\n"
                    for i, day in enumerate(days)
                )
            )
        for t in model.FUNDS:
            inputs[t] = "Date,Ticker,Assets Under Management\n" + "".join(
                f"{d:%m/%d/%Y},{t},123456789\n" for d in days
            )
        row = model.scores(inputs, NOW.date(), 1)[0]
        self.assertEqual(row[1:9], row[33:41])
        self.assertGreater(row[11], row[59])
        self.assertEqual(row[12:16], row[60:64])
        self.assertAlmostEqual(
            sum(a * b for a, b in zip(model.WEIGHTS, row[2:9])), row[1], delta=0.011
        )
        inputs["SPXU"] = inputs["SPXU"].replace(
            f"{days[-2]:%m/%d/%Y},SPXU,123456789\n", ""
        )
        with self.assertRaises(ValueError):
            model.scores(inputs, NOW.date(), 1)

    def test_seven_reject_invalid_weights(self):
        rows = series("seven")
        market.validate("seven", rows, NOW)
        rows[0][2] += 1
        with self.assertRaises(ValueError):
            market.validate("seven", rows, NOW)
