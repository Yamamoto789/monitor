"""Offline cases for market-structure channels and their assembly."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

import market_structure_service as service
from data_sources.kimpremium import to_dashboard_payload
from market_structure import coverage_assessment, generate_narrative
from structure.catalog import CHANNEL_SEMANTICS, CHANNELS_BY_MARKET

AS_OF = "2026-12-28"


def rows(metric, values, entity="aggregate", **extra):
    return [{"metric": metric, "as_of": day, "value": value, "entity": entity, **extra}
            for day, value in values.items()]


def configured(channel_id, *groups, **fields):
    market = "KR_EQUITY" if channel_id.startswith("kr_") else "US_EQUITY"
    payload = {"market": market, "rows": [row for group in groups for row in group], **fields}
    result = service.build_market_structure(market, fetch_public=False, as_of=AS_OF,
                                            configured_inputs={"channels": {channel_id: payload}})
    return find(result, channel_id), result


def find(result, channel_id):
    return next(item for item in result["data"]["channels"] if item["channel_id"] == channel_id)


def korea(etf=None, **columns):
    days = ["20261223", "20261224", "20261228"]
    series = {"d": days, "r2": [30, 31, 32], "p10": [80, 85, 90], "dep": [50, 51, 52],
              "liq": [100, 110, 90], "liqR": [9, 12, 8], **columns}
    payload = to_dashboard_payload({}, {"data": series}, etf or {
        "asof": "20261228", "kpi": {"aum": 12}, "universe": [{"name": "반도체", "aum": 5, "f5": None}]})
    return service.build_market_structure("KR_EQUITY", fetchers={"kimpremium": lambda: payload},
                                          configured_inputs={}, as_of=AS_OF)


class CatalogTest(unittest.TestCase):
    def test_contract_covers_every_registered_channel(self):
        for market, specs in CHANNELS_BY_MARKET.items():
            self.assertEqual(len({spec.channel_id for spec in specs}), len(specs))
            result = service.build_market_structure(market, fetch_public=False, configured_inputs={})
            self.assertEqual([item["channel_id"] for item in result["data"]["channels"]],
                             [spec.channel_id for spec in specs])
            self.assertEqual(result["status"], "UNAVAILABLE")
            self.assertIsNone(result["as_of"])
        # AUM is a stock: its change must not be narrated as a capital flow.
        self.assertEqual(CHANNEL_SEMANTICS["kr_leveraged_etfs"][0], "leverage_stock")


class ConfiguredTest(unittest.TestCase):
    def test_date_formats_describe_the_same_session(self):
        channel, _ = configured("kr_vkospi_vix", rows("vkospi", {"20261201": 30, "2026-12-02": 40}),
                                rows("vix", {"2026-12-01": 15, "20261202": 10}))
        self.assertEqual((channel["previous_value"], channel["current_value"]), (2, 4))
        self.assertEqual((channel["as_of"], channel["unit"]), ("2026-12-02", "ratio"))
        channel, _ = configured("us_fund_flows", rows("net_flow", {"20261224": 5, "2026-12-24": 5}))
        self.assertEqual(channel["status"], "error")

    def test_entities_are_never_mistaken_for_dates(self):
        split = (rows("short_interest_ratio", {"2026-12-23": 1, "2026-12-24": 2}, "A"),
                 rows("short_interest_ratio", {"2026-12-23": 8, "2026-12-24": 9}, "B"))
        channel, result = configured("us_short_interest", *split)
        self.assertEqual(channel["status"], "error")
        self.assertIn("several entities", result["errors"][0]["message"])
        channel, _ = configured("us_short_interest", *split,
                                rows("short_interest_ratio", {"2026-12-23": 4, "2026-12-24": 5}))
        self.assertEqual((channel["current_value"], channel["change"]), (5, 1))

    def test_totals_do_not_double_count_or_mix_units(self):
        parts = (rows("net_flow", {"2026-12-24": 1}, "A"), rows("net_flow", {"2026-12-24": 2}, "B"))
        self.assertEqual(configured("us_fund_flows", *parts)[0]["current_value"], 3)
        self.assertEqual(configured("us_fund_flows", *parts, rows("net_flow", {"2026-12-24": 3}))[0]["current_value"], 3)
        mixed = rows("net_flow", {"2026-12-24": 1}, "A", unit="USD"), rows("net_flow", {"2026-12-24": 1}, "B", unit="KRW")
        self.assertEqual(configured("us_fund_flows", *mixed)[0]["status"], "error")

    def test_late_reporter_is_not_an_outflow(self):
        channel, _ = configured("us_leveraged_etfs", rows("aum", {"2026-12-23": 10, "2026-12-24": 11}, "A"),
                                rows("aum", {"2026-12-23": 90}, "B"))
        self.assertEqual(channel["current_value"], 11)
        for field in ("previous_value", "change", "percentile", "zscore"):
            self.assertIsNone(channel[field])
        self.assertTrue(any("withheld" in note for note in channel["coverage_notes"]))

    def test_closed_fund_is_excluded_from_rebalance_total(self):
        def fund(name, day):
            return [row for metric, value in (("aum", 100), ("leverage_multiple", 2), ("underlying_return", .01))
                    for row in rows(metric, {day: value}, name)]
        channel, _ = configured("us_leveraged_etfs", fund("OPEN", "2026-12-24"), fund("CLOSED", "2024-01-02"))
        self.assertEqual(channel["derived_metrics"]["rebalance_components"], 1)
        self.assertAlmostEqual(channel["derived_metrics"]["estimated_rebalance_notional"], 2)
        self.assertEqual(channel["derived_metrics"]["cohort_count"], 2)

    def test_rows_unpublished_at_the_requested_date_are_excluded(self):
        channel, result = configured("us_fund_flows", rows("net_flow", {"2026-12-23": 1}),
                                     rows("net_flow", {"2026-12-24": 9}, published_at="2027-01-05T00:00:00Z"))
        self.assertEqual(channel["current_value"], 1)
        self.assertEqual(result["errors"][0]["message"], "Excluded future or invalid dates")

    def test_csv_reaches_its_channel(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "input.csv"
            path.write_text("market,channel_id,metric,as_of,value\nKR_EQUITY,kr_breadth,breadth,2026-12-24,0.4\n")
            with patch.dict("os.environ", {"MARKET_STRUCTURE_CSV": str(path)}):
                result = service.build_market_structure("KR_EQUITY", fetch_public=False, as_of=AS_OF)
        self.assertEqual(find(result, "kr_breadth")["current_value"], .4)
        self.assertEqual(find(result, "kr_breadth")["source_type"], "user_supplied")


class KoreaTest(unittest.TestCase):
    def test_units_missing_funds_and_event_dates(self):
        result = korea()
        margin = find(result, "kr_margin")
        self.assertEqual((margin["current_value"], margin["change"], margin["percentile"]), (.32, .01, .9))
        bucket = find(result, "kr_leveraged_etfs")["derived_metrics"]["categories"]["semiconductor"]
        self.assertEqual((bucket["flow_5d"], bucket["missing_flow_5d_funds"]), (None, 1))
        events = find(result, "kr_stress_events")["derived_metrics"]["historical_events"]
        self.assertEqual([event["as_of"] for event in events], ["2026-12-24"])
        json.dumps(result, allow_nan=False)

    def test_missing_or_malformed_value_stays_local(self):
        result = korea(r2=[30, 31, None], dep=[50, "n/a", 52])
        margin = find(result, "kr_margin")
        self.assertEqual((margin["status"], margin["current_value"], margin["percentile"]), ("error", None, None))
        capacity = find(result, "kr_capacity")
        self.assertEqual((capacity["status"], capacity["current_value"], capacity["change"]), ("live", 52, None))
        self.assertEqual(find(result, "kr_stress_events")["status"], "live")


class AssemblyTest(unittest.TestCase):
    def us(self, **kwargs):
        margin = [{"metric_id": "finra.customer_net_debit_usd", "value": 12, "history": [10, 11],
                   "as_of": "2026-11", "limitations": []}]
        fetchers = {"us_margin": lambda: margin, "us_cftc_equity_futures": lambda: 1 / 0}
        return service.build_market_structure("US_EQUITY", fetchers=fetchers, as_of=AS_OF,
                                              **{"configured_inputs": {}, **kwargs})

    def test_latest_date_compares_calendar_dates(self):
        payload = {"market": "US_EQUITY", "rows": rows("net_flow", {"2026-11-20": 1})}
        result = self.us(configured_inputs={"channels": {"us_fund_flows": payload}})
        self.assertEqual(result["as_of"], "2026-11")
        self.assertEqual(result["metadata"]["as_of"], "2026-11")

    def test_failures_stay_with_their_source(self):
        result = self.us(mechanical_snapshot={"cta": "corrupt"})
        self.assertEqual(find(result, "us_margin")["current_value"], 12)
        self.assertEqual(find(result, "us_cftc_equity_futures")["status"], "error")
        self.assertEqual({error["channel_id"] for error in result["errors"]},
                         {"us_cftc_equity_futures", "mechanical_snapshot"})

    def test_bad_configured_input_keeps_the_public_source(self):
        payload = {"market": "US_EQUITY", "rows": rows("other", {"2026-12-24": 1})}
        result = self.us(configured_inputs={"channels": {"us_margin": payload}})
        self.assertEqual(find(result, "us_margin")["source_name"], "FINRA")
        self.assertIn("us_margin", {error["channel_id"] for error in result["errors"]})

    def test_invalid_request_fails_before_fetching(self):
        def fetch():
            self.fail("fetched for an invalid request")
        for market, as_of in (("KR_EQUITY", "yesterday"), ("JP_EQUITY", AS_OF)):
            with self.assertRaises(ValueError):
                service.build_market_structure(market, fetchers={"kimpremium": fetch}, as_of=as_of)

    def test_failed_channel_is_not_crowding_evidence(self):
        channels = [{"channel_id": "x", "channel_name": "Broken", "status": "error", "percentile": .99,
                     "deleveraging_progress": 1}]
        text = generate_narrative("KR_EQUITY", channels, coverage_assessment(channels))["synthesis"]
        self.assertNotIn("Broken", text)


if __name__ == "__main__":
    unittest.main()
