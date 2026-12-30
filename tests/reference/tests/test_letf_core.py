"""Point-in-time, percentile and carry-forward behaviour of the LETF core."""

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from data_sources.leveraged_etf import (apply_split_events_across_gaps,  # noqa: E402
                                        calculate_leveraged_etf, leveraged_etf_view)
from leverage_api import build_summary, health  # noqa: E402
from single_stock_leverage import calculate_dataset, detect_episode  # noqa: E402

AS_OF = "2026-06-30T00:00:00Z"


def sessions(count, start=date(2026, 1, 5)):
    days = []
    while len(days) < count:
        if start.weekday() < 5:
            days.append(start.isoformat())
        start += timedelta(days=1)
    return days


def fund(day, symbol="AAAU", underlying="AAA", *, shares=1000.0, nav=10.0, leverage=2.0, **extra):
    return {"date": day, "published_at": f"{day}T23:00:00Z", "symbol": symbol,
            "underlying": underlying, "leverage": leverage, "nav": nav,
            "shares_outstanding": shares, "source_quality": "issuer", **extra}


def underlying(dataset, key):
    return next(row for row in dataset["underlyings"] if row["underlying_key"] == key)


class FlowSignalTest(unittest.TestCase):
    def test_short_history_with_net_outflow_has_no_signal(self):
        for count in range(6, 21):
            rows = [fund(day, shares=1000 - 10 * index) for index, day in enumerate(sessions(count))]
            row = underlying(calculate_dataset(rows, as_of=AS_OF), "AAA")
            self.assertLess(row["capital_flow_5d_usd"], 0)
            self.assertIsNone(row["capital_flow_signal"])

    def test_gap_is_not_a_daily_flow(self):
        rows = [fund("2026-01-09"), fund("2026-01-13", shares=1100)]
        item = underlying(calculate_dataset(rows, as_of=AS_OF), "AAA")
        self.assertIsNone(item["capital_flow_1d_usd"])
        self.assertEqual(item["funds"][0]["gap_flow_usd"], 1000)
        self.assertEqual(item["anchor_date"], "2026-01-09")
        self.assertEqual(item["historical_cost_capital_stock_usd"], 11000)

    def test_signal_is_signed_once_history_is_sufficient(self):
        rows = [fund(day, shares=1000 - 10 * index) for index, day in enumerate(sessions(21))]
        self.assertEqual(underlying(calculate_dataset(rows, as_of=AS_OF), "AAA")["capital_flow_signal"], -50)


class PointInTimeTest(unittest.TestCase):
    def test_default_cutoff_is_now(self):
        now = datetime.now(timezone.utc)
        past, future = (now - timedelta(days=2)).date().isoformat(), (now + timedelta(days=30))
        rows = [fund(past), fund(past, shares=9999, available_at=future.isoformat()),
                fund(future.date().isoformat(), shares=5000)]
        dataset = calculate_dataset(rows)
        self.assertEqual(dataset["as_of"], past)
        self.assertEqual(underlying(dataset, "AAA")["aum_usd"], 10000)
        self.assertLessEqual(datetime.fromisoformat(dataset["point_in_time"]["availability_cutoff"]),
                             datetime.now(timezone.utc))

    def test_two_revisions_of_a_session_are_one_observation(self):
        first, second = sessions(2)
        rows = [fund(first), fund(second, shares=1100),
                fund(second, shares=1010, available_at="2026-01-20T00:00:00Z")]
        before = underlying(calculate_dataset(rows, as_of="2026-01-10"), "AAA")
        after = underlying(calculate_dataset(rows, as_of="2026-01-21"), "AAA")
        self.assertEqual((before["capital_flow_1d_usd"], after["capital_flow_1d_usd"]), (1000, 100))
        self.assertEqual(after["history_sessions"], 2)

    def test_market_context_fetched_after_the_cutoff_is_hidden(self):
        day = sessions(1)[0]
        rows = [fund(day, underlying_return_today=-.02, daily_sigma20=.01, adv20_notional_usd=1e6,
                     market_context_fetched_at="2026-01-20T00:00:00Z",
                     liquidity_available_at="2026-01-20T00:00:00Z")]
        before = underlying(calculate_dataset(rows, as_of="2026-01-10"), "AAA")
        after = underlying(calculate_dataset(rows, as_of="2026-01-21"), "AAA")
        self.assertEqual(before["current_day_estimated_rebalance"]["status"], "UNAVAILABLE")
        self.assertIsNone(before["liquidity"]["selected_capacity_usd"])
        self.assertEqual(after["liquidity"]["selected_capacity_usd"], 1e6)


class CarryForwardTest(unittest.TestCase):
    def test_other_underlying_never_adds_a_date(self):
        days = sessions(4)
        rows = [fund(day) for day in days]
        rows += [fund(day, "BBBU", "BBB", shares=1000 + 10 * index, underlying_return_today=-.01)
                 for index, day in enumerate(days[:2])]
        dataset = calculate_dataset(rows, as_of=AS_OF)
        lagging = underlying(dataset, "BBB")
        self.assertEqual([row["date"] for row in lagging["series"]], days[:2])
        self.assertEqual(lagging["as_of"], days[1])
        self.assertEqual(lagging["capital_flow_1d_usd"], 100)
        self.assertEqual(health(dataset)["stale_underlyings"], ["BBB"])
        # The older session's flow and rebalance are not today's.
        summary = build_summary(dataset)
        self.assertEqual(summary["leverage_flow"]["letf_capital_flow_1d_usd"], 0)
        self.assertIsNone(summary["forced_mechanical_flow"]["letf_current_rebalance_usd"])

    def test_silent_fund_keeps_balances_but_is_marked(self):
        first, second = sessions(2)
        rows = [fund(first), fund(second),
                fund(first, "AAAD", leverage=-1.0, shares=500, underlying_return_today=.5)]
        row = underlying(calculate_dataset(rows, as_of=AS_OF, known_products=[
            {"ticker": "AAAU", "underlying_key": "AAA"}, {"ticker": "AAAD", "underlying_key": "AAA"}]), "AAA")
        self.assertEqual(row["aum_usd"], 15000)
        self.assertEqual(row["series"][-1]["carried_forward_products"], ["AAAD"])
        self.assertEqual(row["coverage"]["missing_products"], ["AAAD"])
        self.assertEqual(row["current_day_estimated_rebalance"]["status"], "UNAVAILABLE")
        self.assertLess(row["confidence"]["freshness"], 1)


class PercentileTest(unittest.TestCase):
    def rebalances(self, last_return, count=25):
        days = sessions(count)
        returns = [.001 * (index + 1) * (-1) ** index for index in range(count - 1)] + [last_return]
        rows = [fund(day, "SPXL", "SPX", leverage=3.0, underlying_return_today=move,
                     adv20_notional_usd=1e6) for day, move in zip(days, returns)]
        return calculate_leveraged_etf(rows, as_of=AS_OF)["current_day_estimated_rebalance"]

    def test_current_day_percentile_uses_observed_sessions(self):
        sell = self.rebalances(-.05)
        self.assertEqual(sell["historical_percentile"], 98)
        self.assertEqual(sell["sell_pressure_percentile"], 98)
        self.assertEqual(sell["historical_percentile_observations"], 25)
        buy = self.rebalances(.05)
        self.assertEqual((buy["historical_percentile"], buy["sell_pressure_percentile"]), (98, 0))

    def test_short_history_explains_missing_percentile(self):
        current = self.rebalances(-.05, count=19)
        self.assertIsNone(current["historical_percentile"])
        self.assertIsNone(current["sell_pressure_percentile"])
        self.assertIn("20 sessions", current["historical_percentile_reason"])

    def test_missing_override_does_not_erase_the_observed_return(self):
        rows = [fund(sessions(1)[0], "SPXL", "SPX", leverage=3.0, underlying_return_today=-.02)]
        view = calculate_leveraged_etf(rows, as_of=AS_OF, underlying_returns={"SPX-linked": None})
        self.assertEqual(view["current_day_estimated_rebalance"]["underlying_return"], -.02)

    def test_windows_separate_capital_stock_from_gross_exposure(self):
        # Shares only grow while NAV collapses: stock is at its high, exposure at its low.
        days = [(date(2018, 1, 1) + timedelta(days=30 * index)).isoformat() for index in range(100)]
        rows = [fund(day, "SPXL", "SPX", leverage=3.0, shares=1000 + index, nav=1000 - 9 * index)
                for index, day in enumerate(days)]
        stock = calculate_leveraged_etf(rows, as_of=AS_OF)["leverage_stock"]
        self.assertGreater(stock["capital_stock_percentile_5y"], 99)
        self.assertLess(stock["gross_exposure_percentile_5y"], 1)
        self.assertEqual(stock["percentile_5y"], stock["gross_exposure_percentile_5y"])
        self.assertEqual(stock["percentile_10y"], stock["gross_exposure_percentile_10y"])
        self.assertLess(stock["percentile_10y"], stock["percentile_5y"])
        window = stock["percentile_windows"]["gross_exposure"]
        self.assertEqual((window["10y"]["sessions"], window["10y"]["full_window"]), (100, False))
        self.assertTrue(window["5y"]["full_window"])

    def test_ten_year_window_is_not_a_relabelled_five_year_window(self):
        rows = [fund(day, "SPXL", "SPX", leverage=3.0) for day in sessions(30)]
        stock = calculate_leveraged_etf(rows, as_of=AS_OF)["leverage_stock"]
        self.assertEqual(stock["percentile_5y"], 50)
        self.assertIsNone(stock["percentile_10y"])
        self.assertIn("5 years", stock["percentile_windows"]["gross_exposure"]["10y"]["reason"])


class SharedCalculationTest(unittest.TestCase):
    def test_view_matches_the_direct_calculation(self):
        rows = [fund(day, "SPXL", "SPX", leverage=3.0) for day in sessions(8)]
        self.assertEqual(leveraged_etf_view(calculate_dataset(rows, as_of=AS_OF)),
                         calculate_leveraged_etf(rows, as_of=AS_OF))

    def test_episode_scan_memo_does_not_change_results(self):
        values = [100.0] * 25 + [150, 200, 260, 240, 180, 120, 100, 90, 210]
        history = [{"date": day, "capital_stock_usd": value, "capital_flow_usd": 1.0}
                   for day, value in zip(sessions(len(values)), values)]
        scan = {}
        for end in range(1, len(history) + 1):
            self.assertEqual(detect_episode(history[:end], underlying_key="AAA", scan=scan),
                             detect_episode(history[:end], underlying_key="AAA"))

    def test_split_during_a_collection_gap_is_not_a_redemption(self):
        universe = {"split_events": [{"ticker": "AAAU", "first_adjusted_trading_date": "2026-01-08",
                                      "split_adjustment_factor": .1}]}
        rows = [fund("2026-01-06"), fund("2026-01-12", shares=100, nav=100)]
        row = underlying(calculate_dataset(
            apply_split_events_across_gaps(rows, universe), as_of=AS_OF), "AAA")
        self.assertIsNone(row["capital_flow_1d_usd"])
        self.assertEqual(row["funds"][0]["gap_flow_usd"], 0)


if __name__ == "__main__":
    unittest.main()
