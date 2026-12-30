"""Contracts between the LETF modules: semantics, boundaries and import paths."""

import ast
import importlib
import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT_DIR / "src")]

import leverage_api  # noqa: E402
from data_sources import leveraged_etf  # noqa: E402
from letf.agent_docs import EVENT_DESCRIPTIONS, agent_manifest, openapi_document  # noqa: E402
from letf.flows import calculate_capital_flow  # noqa: E402
from letf.methodology import METHODOLOGY  # noqa: E402
from letf.normalization import (EVENT_BY_STATE, build_agent_event,  # noqa: E402
                                build_normalization, determine_normalization_state)
from letf.point_in_time import build_snapshots  # noqa: E402
from letf.rebalance import (liquidity_capacity, mechanical_beta,  # noqa: E402
                            mechanical_stress_distance, rebalance_snapshot, volatility_snapshot)
from letf.records import normalize_record  # noqa: E402
from letf.responses import RANKINGS, build_summary, select_series, select_single_stock  # noqa: E402
from letf.universe import (apply_split_events_across_gaps, apply_versioned_universe,  # noqa: E402
                           product_coverage)
from leverage_observation_store import append_observations, read_observations  # noqa: E402
from single_stock_leverage import calculate_dataset  # noqa: E402

CUTOFF = datetime(2026, 12, 1, tzinfo=timezone.utc)
ENTRY_MODULES = {"single_stock_leverage", "leverage_api", "leverage_observation_store",
                 "data_sources.leveraged_etf"}


def fund(day, symbol="AAAU", underlying="AAA", *, shares=1000.0, nav=10.0, leverage=2.0, **extra):
    return {"date": day, "published_at": f"{day}T23:00:00Z", "symbol": symbol,
            "underlying": underlying, "leverage": leverage, "nav": nav,
            "shares_outstanding": shares, "source_quality": "issuer", "source": "issuer-file", **extra}


class RecordTest(unittest.TestCase):
    def test_fallback_fields_and_defaults(self):
        row = normalize_record(fund("2026-01-05", underlying="spy", nav="1,000.5", sigma_daily=".02",
                                    market_cap_usd=5, net_creation_redemption_usd="7"))
        self.assertEqual((row["underlying_key"], row["underlying_class"]), ("SPX", "index"))
        self.assertEqual((row["daily_sigma20"], row["full_market_cap_usd"]), (.02, 5))
        self.assertEqual(row["reported_net_creation_redemption_usd"], 7)
        self.assertEqual(row["aum_usd"], 1000500)
        self.assertEqual(row["effective_from"], "2026-01-05")
        self.assertIsNone(row["fund_name"])
        self.assertTrue(row["survivorship_bias_risk"])

    def test_normalizing_twice_changes_nothing(self):
        row = normalize_record(fund("2026-01-05", split_adjustment_factor=.1, sigma_daily=.02))
        self.assertEqual(normalize_record(row), row)

    def test_invalid_rows_are_refused(self):
        for field, value in (("leverage", 0), ("nav", -1), ("shares_outstanding", None),
                             ("published_at", "nope"), ("split_adjustment_factor", 0), ("symbol", " ")):
            with self.subTest(field), self.assertRaises(ValueError):
                normalize_record({**fund("2026-01-05"), field: value})


class UniverseTest(unittest.TestCase):
    def product(self, leverage, start, end=None):
        return {"ticker": "AAAU", "underlying_key": "AAA", "leverage": leverage,
                "effective_from": start, "effective_to": end}

    def leverages(self, products, *days):
        rows = apply_versioned_universe([fund(day, leverage=9) for day in days], {"products": products})
        return [(row["date"], row["leverage"]) for row in rows]

    def test_boundary_date_belongs_to_the_newer_version(self):
        products = [self.product(1.5, "2024-01-01", "2024-04-02"), self.product(2.0, "2024-04-02")]
        self.assertEqual(self.leverages(products, "2023-12-29", "2024-04-01", "2024-04-02"),
                         [("2024-04-01", 1.5), ("2024-04-02", 2.0)])

    def test_version_without_successor_ends_before_its_end_date(self):
        products = [self.product(1.5, "2024-01-01", "2024-04-02")]
        self.assertEqual(self.leverages(products, "2024-04-01", "2024-04-02"), [("2024-04-01", 1.5)])

    def test_split_on_its_session_and_across_a_gap_share_one_factor(self):
        universe = {"products": [self.product(2.0, "2020-01-01")], "split_events": [
            {"ticker": "AAAU", "first_adjusted_trading_date": "2026-01-08", "split_adjustment_factor": .1},
            {"ticker": "AAAU", "first_adjusted_trading_date": "2026-01-09", "split_adjustment_factor": 2}]}
        direct = apply_versioned_universe([fund("2026-01-08")], universe)[0]
        self.assertEqual(direct["split_adjustment_factor"], .1)
        gap = apply_split_events_across_gaps([fund("2026-01-07"), fund("2026-01-12")], universe)[1]
        self.assertEqual(gap["split_adjustment_factor"], .2)
        self.assertEqual(gap["split_event_first_adjusted_trading_date"], "2026-01-09")
        universe["split_events"][0]["split_adjustment_factor"] = 0
        for apply, rows in ((apply_versioned_universe, [fund("2026-01-08")]),
                            (apply_split_events_across_gaps, [fund("2026-01-07"), fund("2026-01-12")])):
            with self.subTest(apply.__name__), self.assertRaisesRegex(ValueError, "AAAU"):
                apply(rows, universe)

    def test_unknown_underlying_falls_back_to_observed_products(self):
        coverage = product_coverage("AAA", "2026-01-05", [fund("2026-01-05")], [])
        self.assertEqual((coverage["coverage_ratio"], coverage["known_active_products"]), (1, ["AAAU"]))


class PointInTimeTest(unittest.TestCase):
    def flows(self, *rows):
        sessions = build_snapshots(list(rows), CUTOFF)["AAA"]
        return [(funds[0]["estimated_net_capital_flow_usd"], funds[0].get("gap_flow_usd"),
                 funds[0]["capital_stock_usd"]) for funds in sessions.values()]

    def test_weekend_and_holiday_are_not_missed_sessions(self):
        # 2026-01-19 is Martin Luther King Jr. Day.
        self.assertEqual(self.flows(fund("2026-01-16"), fund("2026-01-20", shares=1100)),
                         [(None, None, 10000), (1000, None, 11000)])

    def test_missed_session_moves_the_balance_but_not_a_daily_flow(self):
        self.assertEqual(self.flows(fund("2026-01-20"), fund("2026-01-22", shares=1100)),
                         [(None, None, 10000), (None, 1000, 11000)])

    def test_reported_flow_is_kept_across_a_missed_session(self):
        self.assertEqual(self.flows(fund("2026-01-20", capital_stock_anchor_usd=500),
                                    fund("2026-01-22", net_creation_redemption_usd=-40)),
                         [(None, None, 500), (-40, None, 460)])


class FlowTest(unittest.TestCase):
    def test_aum_change_is_flow_plus_market_effect_plus_residual(self):
        before, after = (normalize_record(row) for row in (
            fund("2026-01-05"), fund("2026-01-06", shares=1100, nav=9)))
        flow = calculate_capital_flow(after, before)
        self.assertEqual(flow["estimated_net_capital_flow_usd"], 900)
        parts = flow["aum_attribution"]
        self.assertAlmostEqual(parts["market_return_effect_usd"], -1000)
        self.assertAlmostEqual(parts["investor_capital_flow_usd"] + parts["market_return_effect_usd"]
                               + parts["residual_usd"], flow["aum_change_usd"])

    def test_reverse_split_is_not_a_redemption(self):
        before, after = (normalize_record(row) for row in (
            fund("2026-01-05"), fund("2026-01-06", shares=100, nav=100, split_adjustment_factor=.1)))
        flow = calculate_capital_flow(after, before)
        self.assertEqual((flow["shares_change"], flow["economic_shares_change"]), (-900, 0))
        self.assertEqual(flow["estimated_net_capital_flow_usd"], 0)


class RebalanceTest(unittest.TestCase):
    def test_bull_and_bear_funds_both_trade_with_the_market(self):
        rows = [normalize_record(fund("2026-01-05", "AAAU", leverage=2.0)),
                normalize_record(fund("2026-01-05", "AAAD", leverage=-1.0))]
        self.assertEqual(mechanical_beta(rows), 40000)
        falling = rebalance_snapshot(rows, -.01, liquidity_capacity(rows))
        self.assertEqual([item["expected_rebalance_usd"] for item in falling["funds"]], [-200, -200])
        self.assertEqual((falling["direction"], falling["rebalance_pressure_ratio"]), ("SELL", None))

    def test_liquidity_priority_and_its_provenance(self):
        rows = [normalize_record(fund("2026-01-05", adv20_notional_usd=9e6)),
                normalize_record(fund("2026-01-05", "AAAD", leverage=-1.0, last_60m_notional_usd=4000,
                                      liquidity_source="tape", stale=True))]
        liquidity = liquidity_capacity(rows)
        self.assertEqual((liquidity["selected_capacity_usd"], liquidity["denominator_type"]),
                         (4000, "last_60_minutes_turnover"))
        self.assertEqual((liquidity["denominator_source"], liquidity["denominator_freshness"]),
                         ("tape", "STALE"))
        snapshot = rebalance_snapshot(rows, .01, liquidity)
        self.assertEqual(snapshot["rebalance_pressure_ratio"], .1)
        self.assertEqual(snapshot["liquidity_ratios"]["closing_auction_volume"], None)

    def test_stress_distance_needs_liquidity_and_reports_missing_volatility(self):
        self.assertEqual(mechanical_stress_distance(100, None, .5)["status"], "UNAVAILABLE")
        distance = mechanical_stress_distance(100, 10, .5)
        self.assertEqual((distance["status"], distance["stress_return"]), ("AVAILABLE", .05))
        self.assertEqual(distance["reason"], "Daily volatility is unavailable")
        self.assertAlmostEqual(mechanical_stress_distance(100, 10, .5, .02)["stress_distance_sigma"], 2.5)

    def test_annualized_volatility_is_converted_once(self):
        annual = volatility_snapshot([normalize_record(fund("2026-01-05", rv20_annualized=.32))])
        self.assertAlmostEqual(annual["sigma_daily"], .32 / 252 ** .5)
        daily = volatility_snapshot([normalize_record(
            fund("2026-01-05", rv20_annualized=.32, daily_sigma20=.03))])
        self.assertEqual(daily["sigma_daily"], .03)


class NormalizationTest(unittest.TestCase):
    def state(self, flow_state, *, cross=None, stress=None, footprint=None, direction="FALLING"):
        matrix = build_normalization(
            episode={}, exposure_footprint_percentile=footprint, remaining_overhang_percentile=None,
            flow_state=flow_state, mechanical_beta_change_20d_pct=None, pressure_1sigma=None,
            pressure_2sigma=None, stress_distance_50_sigma=stress, cross_strategy=cross)
        return determine_normalization_state(matrix, capital_direction=direction, flow_regime="MIXED")[0]

    def test_confirmed_contagion_outranks_the_mechanical_channel(self):
        contagion = {"momentum_unwind": "CONFIRMED", "cta": "ELEVATED"}
        self.assertEqual(self.state("HEAVY_REDEMPTION", cross=contagion, stress=.5), "CROSS_STRATEGY_UNWIND")
        self.assertEqual(self.state("HEAVY_REDEMPTION", stress=.5), "MECHANICAL_DELEVERAGING")
        self.assertEqual(self.state("UNAVAILABLE", stress=.5), "TRIGGERED")

    def test_missing_evidence_is_unavailable_not_normal(self):
        self.assertEqual(self.state("INSUFFICIENT_HISTORY"), "UNAVAILABLE")
        self.assertEqual(self.state("FLOW_CESSATION", stress=5, footprint=10), "NORMALIZED")

    def event(self, **changes):
        return build_agent_event(**{
            "underlying": "AAA", "previous_state": "NORMAL", "current_state": "NORMALIZED",
            "evidence": {"flow_state": "FLOW_CESSATION"}, "drivers": [], "contrary_evidence": [],
            "as_of": "2026-01-05", "confidence": 1.0, "coverage": 1.0, **changes})

    def test_event_priority_and_deduplication(self):
        self.assertEqual(self.event(coverage=.5, previous_coverage=1.0)["event"], "DATA_COVERAGE_DEGRADED")
        self.assertEqual(self.event()["event"], "FLOW_CESSATION_DETECTED")
        self.assertEqual(self.event(previous_flow_state="FLOW_CESSATION")["event"],
                         "DELEVERAGING_NORMALIZATION_CONFIRMED")
        self.assertIsNone(self.event(previous_flow_state="FLOW_CESSATION", previous_state="NORMALIZED"))

    def test_every_event_is_documented(self):
        thresholds = {"DATA_COVERAGE_DEGRADED", "DATA_RECOVERED", "FLOW_CESSATION_DETECTED",
                      "DELEVERAGING_ACCELERATING"}
        self.assertEqual(set(EVENT_DESCRIPTIONS), thresholds | set(EVENT_BY_STATE.values()))


class ResponseTest(unittest.TestCase):
    def setUp(self):
        days = ("2026-01-05", "2026-01-06", "2026-01-07")
        self.dataset = calculate_dataset(
            [fund(day, shares=1000 + 10 * index) for index, day in enumerate(days)], as_of="2026-12-01")

    def test_rankings_and_endpoints_have_one_definition(self):
        self.assertEqual(select_single_stock(self.dataset)["sort_options"], list(RANKINGS))
        self.assertEqual(list(build_summary(self.dataset)["single_stock_etf"]), list(RANKINGS))
        self.assertEqual(agent_manifest()["endpoints"], list(openapi_document()["paths"]))

    def test_responses_do_not_expose_shared_state(self):
        select_series(self.dataset, "aaa")["data"][0]["episode"].clear()
        self.assertTrue(self.dataset["underlyings"][0]["series"][0]["episode"])
        openapi_document()["paths"].clear()
        self.assertTrue(openapi_document()["paths"])
        self.assertNotIn("explanation_zh", METHODOLOGY["formulae"][0])

    def test_ending_stock_is_the_anchor_plus_every_flow(self):
        row = self.dataset["underlyings"][0]
        flows = [item["capital_flow_usd"] or 0 for item in row["series"]]
        self.assertEqual(row["historical_cost_capital_stock_usd"], 10000 + sum(flows))
        json.dumps(self.dataset, allow_nan=False)


class ProviderTest(unittest.TestCase):
    PROVIDER = {"type": "direxion_holdings", "url_template": "https://example.invalid/{ticker}.csv"}

    @staticmethod
    def holdings(ticker):
        return (f"{ticker} Fund\n{ticker}\nShares Outstanding: 1,000\n\n\nTradeDate,MarketValue,HoldingsPercent\n"
                "6/11/2026,5000,50\n6/11/2026,2600,25\n")

    def load(self, fetch, **provider):
        with mock.patch.object(leveraged_etf, "fetch_issuer_csv", fetch):
            return leveraged_etf.load_leveraged_etf_provider({**self.PROVIDER, **provider})

    def test_one_bad_file_does_not_discard_the_others(self):
        def fetch(url, timeout):
            ticker = url.rsplit("/", 1)[-1][:-4]
            if ticker == "SPXS":
                raise OSError("offline")
            return self.holdings(ticker) if ticker != "NVDD" else "not a holdings file"

        loaded = self.load(fetch, tickers=["TSLL", "SPXS", "NVDD", "SPXL", "TSLL"])
        self.assertEqual([row["ticker"] for row in loaded["rows"]], ["TSLL", "SPXL"])
        self.assertEqual(set(loaded["errors"]), {"SPXS", "NVDD"})
        self.assertEqual((loaded["provider_health_status"], loaded["coverage_ratio"]), ("DEGRADED", .5))
        self.assertEqual(loaded["rows"][0]["aum_usd"], 10200)

    def test_slow_file_is_reported_at_the_deadline(self):
        release = Event()
        self.addCleanup(release.set)

        def fetch(url, timeout):
            if "SPXS" in url:
                release.wait(10)
            return self.holdings("SPXL")

        loaded = self.load(fetch, tickers=["SPXL", "SPXS"], global_deadline=.2)
        self.assertEqual(loaded["errors"], {"SPXS": "provider global deadline exceeded"})
        self.assertEqual(loaded["available_tickers"], ["SPXL"])

    def test_malformed_prices_only_affect_their_own_underlying(self):
        def prices(symbol, *_args):
            return {"candles": [None]} if symbol == "AAA" else {"timezone": "America/New_York", "candles": [
                {"timestamp": f"2026-06-{day}T14:00:00Z", "close": 100 + day, "volume": 1} for day in (10, 11)]}

        with mock.patch("market_history.fetch_yahoo_history", side_effect=prices):
            _rows, returns, diagnostics = leveraged_etf.enrich_underlying_market_context(
                [{**fund("2026-06-11", key + "U", key), "underlying_key": key} for key in ("AAA", "BBB")])
        self.assertEqual(list(returns), ["BBB"])
        self.assertEqual(list(diagnostics["errors"]), ["AAA"])

    def test_csv_group_uses_the_same_index_names_as_the_model(self):
        self.assertEqual([leveraged_etf.classify_underlying(name) for name in ("ES", "soxx", "NVDA", "")],
                         ["SPX-linked", "SOX-linked", "single-stock", "other"])


class StoreTest(unittest.TestCase):
    def test_concurrent_writers_lose_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "store.json"
            tickers = [f"F{index}" for index in range(12)]
            with ThreadPoolExecutor(6) as pool:
                list(pool.map(lambda ticker: append_observations(
                    [fund("2026-06-10", ticker)], path, fetched_at="2026-06-11T01:00:00Z"), tickers))
            rows = read_observations(path)
        self.assertEqual(sorted(row["ticker"] for row in rows), sorted(tickers))
        self.assertEqual({row["methodology_version"] for row in rows}, {METHODOLOGY["methodology_version"]})


class ModuleBoundaryTest(unittest.TestCase):
    @staticmethod
    def imports(path):
        """Yield ``(module, name)`` for every import, including those inside functions."""
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                yield from ((node.module, alias.name) for alias in node.names)
            elif isinstance(node, ast.Import):
                yield from ((alias.name, None) for alias in node.names)

    def test_model_package_stays_free_of_input_and_output(self):
        project = {path.stem for path in (ROOT_DIR / "src").glob("*.py")} | {"data_sources", "urllib"}
        for path in (ROOT_DIR / "src" / "letf").glob("*.py"):
            used = {module for module, _name in self.imports(path) if module.split(".")[0] in project}
            self.assertLessEqual(used, {"data_sources.publication", "market_calendar", "market_stats"}, path.name)

    def test_shared_rank_math_has_no_provider_or_io_dependencies(self):
        imports = {module for module, _ in self.imports(ROOT_DIR / "src" / "market_stats.py")}
        self.assertLessEqual(imports, {"math", "collections.abc", "typing", "__future__"})

    def test_every_import_of_the_entry_modules_resolves(self):
        checked = set()
        folders = (ROOT_DIR / name for name in ("src", "scripts", "tests"))
        for path in (*ROOT_DIR.glob("*.py"), *(path for folder in folders for path in folder.rglob("*.py"))):
            for module, name in self.imports(path):
                if module in ENTRY_MODULES and name:
                    self.assertTrue(hasattr(importlib.import_module(module), name), f"{path}: {module}.{name}")
                    checked.add((module, name))
        self.assertIn(("leverage_api", "load_leverage_dataset"), checked)
        for name in leverage_api.__all__:
            self.assertTrue(callable(getattr(leverage_api, name)))


if __name__ == "__main__":
    unittest.main()
