"""Generate synthetic differential cases only. Run from the Rust integration test."""
import csv
import json
import math
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
import market_structure_service as ms
import positioning_service as ps
from data_sources import cftc_tff, finra_margin, kimpremium, us_leverage
from data_sources.positioning_csv import load_positioning_csv
from market_structure import aggregate_cftc_contracts
from monitor_api import structure as routes
from positioning import build_positioning_context

root = Path.cwd()
if root.parent != Path(__file__).resolve().parents[1] or not root.name.startswith(".tmp") or any(root.iterdir()):
    raise SystemExit("Use the Rust differential test, which provides an empty disposable folder.")
ms.ROOT_DIR = root
ps.CONFIG_DIR = root / "config"
ps.CONFIG_DIR.mkdir()
os.environ.pop("MARKET_STRUCTURE_CSV", None)
def save(name, value):
    (ps.CONFIG_DIR / name).write_text(json.dumps(value), encoding="utf-8")

save("market_structure_inputs.json", {"enabled": True, "csv_path": "series.csv"})
save("positioning_params.json", {"minimum_history": 3, "market_profiles": {
    "US_EQUITY": ["cftc_tff", "finra_margin", "fund"],
    "KR_EQUITY": ["kimpremium_public_api", "fund"], "JP_EQUITY": ["fund"]}})
save("positioning_sources.json", {"schema_version": "test", "reviewed_at": "2020-01-01",
    "sources": {key: {"name": key, "implementation_status": "implemented"}
                for key in ["cftc_tff", "finra_margin", "kimpremium_public_api"]}})
finra = [dict(as_of=f"2020-{month:02}", debit_balance_usd=debit,
              cash_free_credit_usd=10, margin_free_credit_usd=20)
         for month, debit in enumerate([100, 120, 90, 130, 91], 1)][::-1]
contracts = [dict(as_of=day, market_name=name, open_interest=1000, asset_long=140+i*2,
                  asset_short=123, asset_spread=3, leveraged_long=124,
                  leveraged_short=120+i*i, leveraged_spread=5)
             for i, day in enumerate(["2015-06-02", "2019-12-31", "2020-01-07", "2020-06-02"])
             for name in ["A", "B"]]
with patch.object(us_leverage, "cftc_frequency", return_value="weekly"):
    cftc = us_leverage.cftc_history_to_observations(aggregate_cftc_contracts(contracts))
with patch.object(cftc_tff, "fetch_raw", return_value=""), \
        patch.object(cftc_tff, "parse_tff_csv_many", return_value=contracts), \
        patch.object(cftc_tff, "cftc_frequency", return_value="weekly"):
    weekly = cftc_tff.fetch_us_equity_aggregate_observations()

kr = {"series": {"d": ["20200601", "20200602", "20200603", "20200604", "20200605"],
                 "r2": [20, 30, 28, 27, 26], "dep": [10, 11, 12, None, 15],
                 "liq": [10, 9, 11, 13, 40], "liqR": [9, 10, 11, None, 12],
                 "p10": [60, 70, 80, 80, 90], "fin": [2, 3, 4, 5, 6],
                 "r1": [1, 2, 3, 4, 5], "mcap": [1, 2, 3, 4, 5]},
      "summary": {"leverage_thermometer": {"value": 41, "asof": "20200605"},
                  "forced_liquidation": {"liq_5d_bn_krw": 123, "pct_rank": 75}},
      "etf": {"universe": [{"name": "반도체", "aum": 6}, {"name": "半导体", "f5": 3},
                           {"name": "单一种目", "aum": 7}, {"name": "XX", "f20": 0}],
              "kpi": {"aum": 13}, "asof": "20200604"}, "data_health": {"status": "error"}}
snapshot = {"as_of": "2020-06-04", "generated_at": "2020-06-04T23:48:00Z",
            "cta": {"historical_percentile": 95, "aggregate_signal": -0.8},
            "leveraged_etf": {"status": "AVAILABLE", "aum_usd": 121, "as_of": "2020-06-05",
                              "provider_type": "local_csv", "aum_percentile": 88}}
us = {"us_margin": finra_margin.to_observations(finra), "us_cftc_equity_futures": cftc,
      "mechanical_snapshot": snapshot}
rows = []
def add(cid, metric, value, day="2020-06-05", entity="aggregate", unit="", published=""):
    market = cid.split("_")[0].upper() + "_EQUITY"
    rows.append([market, cid, entity, metric, day, value, unit, published, "Test", "One|Two"])
def write_csv():
    with open("series.csv", "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow("market channel_id entity metric as_of value unit published_at source_name limitations".split())
        writer.writerows(rows)

for i in range(322):
    day = (date(2020, 6, 5) - timedelta(days=321-i)).isoformat()
    for j, name in enumerate(["SPX", "B", "C", "D", "E"]):
        add("us_cta", "price", 100+i*0.1+math.cos(i*(j+1)), day, name)
    if i >= 250:
        for cid in ["us_risk_parity", "us_balanced_funds"]:
            for metric, x in (("fund_return", math.sin(i*0.1)), ("benchmark_return", math.sin(i*0.3)),
                              ("equity_return", math.sin(i)), ("bond_return", math.cos(i))):
                add(cid, metric, x/100, day)
for metric, value in zip(["opening_call_buys_lt10", "opening_call_sells_lt10",
                          "attest_customer_lt10", "attest_individual_equities_only", "attest_opening_only"],
                         [35, 20, 1, 1, 1]):
    add("us_occ_retail_options", metric, value)
for cid, metric in [("us_fund_flows", "net_flow"), ("us_short_interest", "short_interest_ratio"),
                    ("us_long_term_ledger", "net_demand"), ("kr_single_stock_futures", "open_interest"),
                    ("kr_breadth", "breadth"), ("kr_hf_public_proxy", "factor_unwind"),
                    ("kr_fundamentals", "earnings_revision"), ("kr_foreign_flows", "cash_flow"),
                    ("kr_vkospi_vix", "vkospi")]:
    for day, val in [("20200603", 2), ("2020-06-04", 1), ("2020-06-05", 1.000009)]:
        add(cid, metric, val, day)
add("kr_foreign_flows", "futures_flow", 5)
add("kr_vkospi_vix", "vix", 13, "20200605")
add("kr_breadth", "concentration", 55)
add("us_fund_flows", "net_flow", 21, "2020-06-06", published="2099-01-01T12:30:00+08:00")
for name, day in [("OPEN", "20200605"), ("CLOSED", "20200505")]:
    for metric, value in [("aum", 100), ("leverage_multiple", -2), ("underlying_return", 0.02)]:
        add("us_leveraged_etfs", metric, value, day, name)
write_csv()

def structure(market, inputs=None, as_of="2020-06-06"):
    def data(key):
        def fetch():
            if key in inputs.get("errors", {}):
                raise ValueError(inputs["errors"][key])
            return inputs[key]
        return fetch
    return ms.build_market_structure(market, "abc", fetch_public=bool(inputs), as_of=as_of,
        fetchers={key: data(key) for key in ("us_margin", "us_cftc_equity_futures", "kimpremium")},
        mechanical_snapshot=(inputs or {}).get("mechanical_snapshot"))

# The largest eligible contract is selected independently for each family/date.
families = ["NASDAQ-100 CONSOLIDATED", "S&P 500 CONSOLIDATED", "OTHER"]
with open("weekly.csv", "w", newline="") as f:
    writer = csv.writer(f)
    for name in families:
        for oi in (1200, 500):
            writer.writerow([name, "", "2020-06-02", "A", "", "", "", oi, "", "", "",
                             30, 20, 10, 40, 50, 60] + [""]*70)
with open("annual.csv", "w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["Market_and_Exchange_Names", "Report_Date_as_YYYY-MM-DD", "Open_Interest_All",
                     "Asset_Mgr_Positions_Long_All", "Asset_Mgr_Positions_Short_All",
                     "Asset_Mgr_Positions_Spread_All", "Lev_Money_Positions_Long_All",
                     "Lev_Money_Positions_Short_All", "Lev_Money_Positions_Spread_All"])
    for name in families:
        for day in ["2020-06-02", "2020-05-26"]:
            for oi in (500, 1200, 1100):
                writer.writerow([name, day, oi, 30, 20, 10, 40, 50, 60])
annual_text = Path("annual.csv").read_text()
output = {"weekly_contracts": cftc_tff.parse_tff_csv_many(Path("weekly.csv").read_text()),
          "annual_contracts": [row for family in us_leverage.US_EQUITY_HISTORY_QUERIES
                               for row in us_leverage.parse_cftc_history_text(annual_text, family)],
          "finra_rows": finra, "contracts": contracts, "historical": cftc, "weekly": weekly, "us": us,
          "kr": kr, "us_full": structure("US_EQUITY", us), "kr_full": structure("KR_EQUITY", {"kimpremium": kr}),
          "offline": structure("US_EQUITY", as_of=None), "views": {}}
for market, prefix in [("US_EQUITY", "us"), ("KR_EQUITY", "kr")]:
    payload = output[prefix + "_full"]
    views = dict(routes.group_routes())
    for path, func in [("channels", routes.handle_market_structure_channels),
                       ("data-health", routes.handle_market_structure_health),
                       ("narrative", routes.handle_market_structure_narrative)]:
        views["/api/market-structure/"+path] = (func, False)
    projected = {}
    with patch.object(routes, "_market_structure_payload", return_value=payload):
        for path, (handler, _) in views.items():
            if path.split("/")[3] in {prefix, "channels", "data-health", "narrative"}:
                projected[path] = handler({}, {})
        for c in payload["data"]["channels"]:
            key = c["channel_id"]
            projected["/api/market-structure/channel/"+key] = ms.select_channel(payload, key)
    output["views"][prefix] = projected

Path("full.csv").write_text(Path("series.csv").read_text())
rows.clear()
add("us_fund_flows", "net_flow", 7, "20200605")
add("us_fund_flows", "net_flow", 7)
add("us_long_term_ledger", "net_demand", 4, unit="USD")
add("us_long_term_ledger", "net_demand", 4, entity="foo", unit="JPY", day="20200604")
add("us_short_interest", "short_interest_ratio", "nan")
add("us_margin", "irrelevant", 2)
add("us_balanced_funds", "bond_return", 1, published="bad-date")
add("us_cta", "price", 1, "2020-06-06", published="2020-06-06T23:00:00-08:00")
add("us_occ_retail_options", "opening_call_buys_lt10", 1)
add("us_leveraged_etfs", "aum", 22, "2020-06-07")
write_csv()
output["bad_csv"] = Path("series.csv").read_text()
output["partial"] = {"us_margin": us["us_margin"], "errors": {"us_cftc_equity_futures": "no report"},
                     "mechanical_snapshot": {"cta": "corrupt"}}
output["bad"] = structure("US_EQUITY", output["partial"])
Path("series.csv").write_text("market,channel_id,metric,as_of,value\nUS_EQUITY,us_fund_flows,net_flow,2020-06-05,7\n")
output["empty_kr"] = structure("KR_EQUITY")
output["missing_kr"] = {"kimpremium": {"series": {"d": ["20200605"], "r2": [None], "dep": [52]},
                         "component_status": {"etf_current": {"status": "error", "error": "No funds"}},
                         "data_health": {"status": "stale"}}}
output["missing_kr_summary"] = structure("KR_EQUITY", output["missing_kr"])
output["failed_kr_summary"] = structure("KR_EQUITY", {"errors": {"kimpremium": "no response"}})
output["snapshot"] = structure("US_EQUITY", us)
output["pos_offline"] = ps.build_market_positioning("US_EQUITY", fetch_public=False)
output["pos_kr"] = ps.build_market_positioning("KR_EQUITY", "kospi", fetchers={
    "kimpremium_public_api": lambda: kimpremium.to_observations(kr["summary"], {"data": kr["series"]})})
def error(*args):
    raise ValueError("no report")
output["pos_us"] = ps.build_market_positioning("US_EQUITY", market_cap_usd=500, fetchers={
    "finra_margin": lambda cap: finra_margin.to_observations(finra, cap), "cftc_tff": error})
Path("positions.csv").write_text("metric_id,participant,channel,as_of,value,numerator,denominator,peak,baseline\n" +
    "".join(f"x,a,b,2020-01-0{i},{i},,,,\n" for i in range(1, 5)) + "x,a,b,2020-01-05,,6,2,5,1\n")
output["csv_obs"] = load_positioning_csv("positions.csv")
output["pos_csv"] = ps.build_market_positioning("JP_EQUITY", csv_path="positions.csv", fetch_public=False)
output["statuses"] = [{"source_id": str(i), "runtime_status": "available"} for i in range(4)]
output["context"] = build_positioning_context("US_EQUITY", None, output["csv_obs"], output["statuses"])
print(json.dumps(output, allow_nan=False))
