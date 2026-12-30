"""Offline invariants for the current score, shock scenarios and point-in-time windows."""

import json
import math
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from statistics import pstdev

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mechanical.liquidity import current_liquidity, liquidity_series
from mechanical.price import calculate_cta, cta_series
from mechanical.scoring import build_current_mechanical_state, build_scenarios, quote_baseline
from mechanical.validation import build_historical_validation
from momentum_rotation import _risk_adjusted_series, calculate_security_momentum

CTA = json.loads((ROOT / "config/mechanical_flow_params.json").read_text())["cta"]


def bars(n):
    return [
        dict(
            date=str(date(2025, 1, 1) + timedelta(days=i)),
            close=100 + math.sin(i) + i / 100,
            high=110,
            low=90,
            volume=10_000 + i,
        )
        for i in range(n)
    ]


class WindowTests(unittest.TestCase):
    def test_rolling_windows_match_population_standard_deviation(self):
        prices = [row["close"] for row in bars(310)]
        returns = [math.log(b / a) for a, b in zip(prices, prices[1:])]
        for window, skip in [(63, 0), (231, 21)]:
            current, history = _risk_adjusted_series(prices, returns, window, skip=skip, limit=8)
            self.assertEqual(len(history), 8)
            for end, value in enumerate(history, start=len(prices) - skip - 8):
                raw = prices[end] / prices[end - window] - 1
                vol = pstdev(returns[end - window : end]) * math.sqrt(252)
                self.assertAlmostEqual(raw / vol, value, places=13)
            self.assertEqual(current[2], history[-1])

    def test_zero_volatility_is_not_a_neutral_signal(self):
        history = {i: {"close": 1, "volume": 1} for i in range(253)}
        with self.assertRaisesRegex(ValueError, "nonzero volatility"):
            calculate_security_momentum("FLAT", history, history, None, {})

    def test_liquidity_no_lookahead_or_carry_forward(self):
        spy = bars(270)
        spy[-1]["volume"] = None
        history = liquidity_series(spy)
        for end in (22, 65, 255):
            day = spy[end - 1]["date"]
            self.assertEqual(history[day], liquidity_series(spy[:end])[day])
        self.assertIsNone(current_liquidity(history, spy[-1]["date"])["score"])

    def test_publication_order_handles_timezones_revisions_and_missing_timestamps(self):
        prices = bars(255)
        day1, day2, day3 = (bar["date"] for bar in prices[-3:])
        leverage = {
            "finra": {"publicationDate": [day2, day1, day2, None], "p10": [33, 12, 45, 99]},
            "cftc": {"availableAt": [day2 + "T23:30:00-05:00"], "leveragedGrossP5y": [81]},
        }
        result = build_historical_validation(
            prices,
            prices,
            CTA,
            leverage,
            cta_scores=cta_series(prices, CTA),
            liquidity=liquidity_series(prices),
        )
        rows = result["daily_snapshots"]
        self.assertEqual([r["retail_leverage"] for r in rows], [12, 45, 45])
        self.assertEqual([r["components"]["futures_gross"] for r in rows], [None, None, 81])
        self.assertEqual(rows[-1]["date"], day3)

    def test_validation_realigns_missing_sessions(self):
        spx, spy = bars(261), bars(261)
        del spy[-8]
        del spx[-6]
        result = build_historical_validation(
            spx, spy, CTA, {}, cta_scores=cta_series(spx, CTA), liquidity=liquidity_series(spy)
        )
        dates = {row["date"] for row in spx} & {row["date"] for row in spy}
        common = [row for row in spy if row["date"] in dates]
        rows = result["daily_snapshots"]
        self.assertEqual(len(rows), len(common) - 252)
        for end, row in enumerate(rows, 253):
            prices = [bar["close"] for bar in common[:end]]
            self.assertEqual(row["cta_score"], calculate_cta(prices, CTA)["sell_pressure_score"])
            self.assertEqual(row["liquidity"], liquidity_series(common[:end])[row["date"]]["score"])


class ScenarioTests(unittest.TestCase):
    def scenario_rows(self, *, stale=False, withhold=False):
        etf = {
            "status": "AVAILABLE",
            "current_day_estimated_rebalance": {
                "status": "AVAILABLE",
                "historical_percentile": 88,
                "sell_pressure_percentile": 0,
            },
            "scenarios": [{"scenario_pct": -1, "historical_percentile": 93}, {"scenario_pct": -2}],
            "rebalance_pressure_percentile": 93,
        }
        layers = {
            "leverage_stock": {
                "freshness": {"leveraged_etf": {"effective_weight_multiplier": int(not stale)}}
            }
        }
        prices = [bar["close"] for bar in bars(260)]
        current = build_current_mechanical_state(calculate_cta(prices, CTA), etf, {"score": 74}, None, layers)
        if withhold:
            current.update(score=None, state="UNAVAILABLE")
        rows = build_scenarios(prices, CTA, etf, layers, current)
        return current, {row["scenario_pct"]: row for row in rows}

    def test_current_buying_is_not_selling_and_each_shock_needs_its_own_rank(self):
        current, rows = self.scenario_rows()
        self.assertEqual(rows[0]["conditional_pre_dealer_risk"], current["score"])
        self.assertEqual(rows[0]["liquidity_pressure"], 0)
        self.assertEqual(rows[-1]["liquidity_pressure"], 93)
        self.assertIsNone(rows[-2]["liquidity_pressure"])
        self.assertIn("letf", rows[-2]["missing_components"])

    def test_unavailable_rebalance_cannot_contribute_a_retained_rank(self):
        etf = {
            "status": "AVAILABLE",
            "current_day_estimated_rebalance": {"status": "UNAVAILABLE", "sell_pressure_percentile": 99},
        }
        state = build_current_mechanical_state({}, etf, {}, None, {})
        self.assertIsNone(state["score"])

    def test_expired_etf_is_excluded_from_all_rows(self):
        current, rows = self.scenario_rows(stale=True)
        self.assertIsNone(current["components"]["leveraged_etf_current_day"])
        self.assertTrue(all(row["liquidity_pressure"] is None for row in rows.values()))

    def test_withheld_current_score_cannot_reappear_in_scenarios(self):
        _, rows = self.scenario_rows(withhold=True)
        self.assertTrue(all(row["conditional_pre_dealer_risk"] is None for row in rows.values()))


class SnapshotIntegrationTests(unittest.TestCase):
    def test_offline_snapshot_uses_one_dataset_for_current_and_historical_views(self):
        from unittest.mock import Mock, patch
        import mechanical_flow_monitor as monitor
        from market_calendar import last_completed_us_session
        from single_stock_leverage import calculate_dataset

        end = last_completed_us_session()

        def history(symbol):
            phase = sum(map(ord, symbol))
            return [
                dict(
                    date=str(end - timedelta(days=259 - i)),
                    close=100 + i / 100 + math.sin(phase + i),
                    open=99,
                    low=95,
                    high=110,
                    volume=100_000 + i,
                )
                for i in range(260)
            ]

        dataset = Mock(return_value=calculate_dataset([]))
        with (
            patch.object(monitor, "fetch_daily", side_effect=history),
            patch("urllib.request.urlopen", side_effect=AssertionError("offline")) as network,
        ):
            snapshot = monitor.build_mechanical_flow_snapshot(
                leverage={"status": "UNAVAILABLE"}, dataset_loader=dataset
            )
        network.assert_not_called()
        dataset.assert_called_once_with()
        json.dumps(snapshot, allow_nan=False)
        self.assertEqual(snapshot["leveraged_etf"]["status"], "UNAVAILABLE")
        self.assertTrue(snapshot["leveraged_etf"]["methodology"])
        self.assertTrue(snapshot["momentum_rotation"]["securities"])
        current = snapshot["current_mechanical_state"]
        self.assertIsNotNone(current["score"])
        observed = next(row for row in snapshot["scenarios"] if row["scenario_pct"] == 0)
        self.assertEqual(observed["conditional_pre_dealer_risk"], current["score"])
        latest = snapshot["historical_validation"]["daily_snapshots"][-1]
        self.assertEqual(latest["cta_score"], snapshot["cta"]["sell_pressure_score"])
        self.assertEqual(latest["liquidity"], snapshot["liquidity"]["score"])


class QuoteBaselineTests(unittest.TestCase):
    def test_missing_or_reweighted_inputs_are_not_silently_imputed(self):
        weights = json.loads((ROOT / "config/mechanical_flow_params.json").read_text())["composite_weights"]
        values = dict.fromkeys(weights, 40)
        snapshot = dict(
            as_of="2026-12-24",
            weights={"composite": weights},
            current_mechanical_state={"score": 40, "components": values},
        )
        self.assertEqual(
            quote_baseline(snapshot),
            {"date": "2026-12-24", "score": 40, "forced": 40, "weight": 0.1, "missing": []},
        )
        self.assertIsNone(quote_baseline(dict(snapshot, stale_fallback=True)))
        values["cta"] = 50
        self.assertIsNone(quote_baseline(snapshot))
        values["cta"] = None
        self.assertIsNone(quote_baseline(snapshot))
        snapshot["current_mechanical_state"]["missing_components"] = ["cta"]
        self.assertAlmostEqual(quote_baseline(snapshot)["weight"], 0.1 / 0.75)
        values["forced_flow_confirmation"] = None
        self.assertIsNone(quote_baseline(snapshot))
