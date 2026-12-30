"""Run the original routes against an isolated, synthetic record store."""
import json
import sys
from pathlib import Path
from types import ModuleType

root = Path(sys.argv[1])
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
# Substitute only the two I/O dependencies before importing the handlers.
runtime = sys.modules["monitor_api.runtime"] = ModuleType("monitor_api.runtime")
runtime.CALIBRATION_DIR = root / "calibration"
runtime.SNAPSHOTS_DIR = root / "snapshots"
runtime.cache_ttl = runtime.option_cache = None
options = sys.modules["monitor_api.options"] = ModuleType("monitor_api.options")
options.source_for_query = lambda q: "synthetic"
options.get_intelligence = lambda *args: report

from monitor_api import option_routes
import fingerprint
from reference_math import sequential_sum
import timeseries
import market_calendar

# Preserve the frozen addition order for feature ranks separated by rounding.
fingerprint.sum = sequential_sum
timeseries.CONFIG_DIR = market_calendar.CONFIG_DIR = root / "config"
timeseries.CONFIG_DIR.mkdir()
(timeseries.CONFIG_DIR / "timeseries_params.json").write_text(json.dumps({
    "max_snapshots": 12, "top_oi_changes": 14, "streak_alert": 2,
    "opex_migration_min_change_ratio": 0.03, "spread_z_threshold": 3.0,
}))
(timeseries.CONFIG_DIR / "market_holidays.json").write_text(json.dumps({
    "US_EQUITY": {"early_close": {"2030-01-12": "13:00"}}
}))

cases = []
def case(route, symbol, **kwargs):
    q = {"symbol": symbol.lower(), **kwargs}
    entry = {"route": "/api/options/" + route, "query": q}
    if route in ("forecast", "fingerprint"):
        entry["report"] = report
    try:
        result = getattr(option_routes, "handle_" + route)(q, {})
        if route == "forecast":
            result = json.loads(result["_raw_response"])
        entry["expected"] = result
    except ValueError as exc:
        entry["error"] = str(exc)
    cases.append(entry)


def save(symbol, index, data):
    run = runtime.SNAPSHOTS_DIR / f"run_{index:03}"
    run.mkdir(parents=True, exist_ok=True)
    (run / (symbol + ".json")).write_text(json.dumps(data) if isinstance(data, dict) else data)


def leg(date, gex):
    return {"expiration": date, "absolute_gex_usd_per_pct": gex, "net_gex_usd_per_pct": -0.6 * gex}


def capture(i):
    a, b = "2030-01-25", "2030-02-15"
    signals = [{"type": "spike", "side": "left_tail", "strike_zone": f"{3800+i}-{3900+i}", "expiration": a}]
    if i % 2 == 1:
        signals.append({"type": "hedge", "side": "right_tail", "strike_zone": "otm", "expiration": b})
    if i == 12:
        signals.extend({"type": "flow", "side": "right_tail", "strike_zone": str(5100+j), "expiration": a}
                       for j in range(4))
    tails = [{"left_tail_risk_score": 3 * i + 0.5, "fat_tail_score": i ** 2},
             {"right_tail_risk_score": 100 - i ** 2, "left_tail_risk_score": 5}]
    oi = {a: {"3500.50": {"put": 2000 + i * 1234.55, "call": 9},
              "5000": {"put": 30 if i < 12 else 0, "call": i * 2.35},
              "6500": {"put": 5, "call": 2 * i}}}
    if i == 11:
        oi[a].update({"4250": {"call": 15}, "5500": {"put": 3}, "6910.25": {"call": 50}})
        oi["2030-01-12"] = {"3500": {"put": 5}}
        oi["2030-01-12T20:00:00Z"] = {"3500": {"put": 5}}
    if i == 12:
        oi[a]["4950"] = {"call": 5.5}
    width = 0.02 + 0.001 * i if i < 12 else 0.4
    return {
        "symbol": "SYN", "market": "US_EQUITY", "underlying_price": 5000,
        "timestamp": f"2030-01-{i:02}T18:30:00Z",
        "signals": signals, "summary": {"tail_risk": ("high", "normal", "elevated")[i % 3]},
        "metrics": {
            "implied_volatility_term_structure": [{"atm_iv": 0.1 + i ** 2 / 1000, "avg_iv": i / 81},
                                                  {}, {"avg_iv": 0.25 + i ** 2 / 3700}],
            "skew_by_expiration": [{"put_skew": i / 93, "call_skew": 1 / i}, {"put_skew": -i / 290}],
            "tail_activity_by_expiration" if i % 2 else "kurtosis_by_expiration": tails,
            "put_call_volume_ratio": i * 1.5, "put_call_open_interest_ratio": 2.4 - i * 0.05,
        },
        "exposure": {
            "dealer_position_model": "sample", "total_gex_usd_per_pct": (-1)**i * 100,
            "gamma_flip_level": 4800 + i * 10,
            "per_expiration": [leg(b, i * 70), leg(a, 1300 - i * 75)],
            "market_significance": {"average_daily_dollar_volume_20d": 1000000,
                                    "order_book_depth_usd_1pct": 50000, "hedge_instrument": "SYN"},
        },
        "matrix": {"values": {"open_interest": oi, "relative_spread_width": {
            a: {"3500": {"call": width, "put": width * 2}, "5100": {"put": -5, "call": None}}
        }}},
        "context": {"source_metadata": {"contract_observation_status": {
            a + "|4250|call": "filtered", a + "|5500|put": "not_listed"}}},
        "options_intelligence": {
            "skew": {"constant_maturity": {"30": {"rr25": i % 3, "bf25": 1 / i}}},
            "premium_flow": {"classifier_side": {"session": {"ncp_usd": i * 999, "npp_usd": 10000 / i}}},
            "forward_options": {"long_dated": {"total": {"open_interest": i ** 2 * 37}}},
        } if i > 2 else {},
    }


report = {}
for route in ("calibration", "similar", "diff", "forecast", "fingerprint"):
    case(route, "EMPTY")

runtime.CALIBRATION_DIR.mkdir()
rows = [
    {"actual_close": None, "quote_stale": True}, {"actual_close": "unsettled"},
    {"actual_close": 99, "range_90": [99, 104], "range_50": [100, 103], "most_likely_close": 100.2,
     "touch_probabilities": {"a": 0.3, "b": 0.8, "c": None}, "touch_outcomes": {"a": True, "b": False, "c": True},
     "quote_stale": True, "regime": "short"},
    {"actual_close": 101, "range_90": [98, 104], "range_50": [101, 101], "chain_missing": True,
     "touch_probabilities": {"a": 0.55, "b": 0.99}, "touch_outcomes": {"a": False}, "regime": "long"},
    {"actual_close": 100.9, "range_90": [], "regime": "short"}, {"actual_close": 99},
]
(runtime.CALIBRATION_DIR / "SYN.jsonl").write_text("\n\n".join(map(json.dumps, rows)))
case("calibration", "SYN")
report = {**capture(4), "instrument_id": "SYN:EXPLICIT",
          "data_quality": {"contract_count": 100, "stale": True},
          "intraday_outlook": {"status": "available", "range_90": [4900, 5100], "most_likely_close": 5001,
            "simulation": {"dealer_gamma_regime": "short"}, "level_probabilities": [
                {"already_touched_in_session": True, "price": 4900},
                {"type": "call", "price": 5050.0, "label": "近月", "touch_probability": 0.4, "future_touch_probability": 0.12},
                {"price": 1.2e-7, "touch_probability": 0.55},
                {"type": "call", "price": 5050, "future_touch_probability": None, "touch_probability": 1},
                {}]}}
for scope in ({}, {"min_dte": "2"}, {"exact_expiry": "2030-01-25"}, {"dte": "1-7"},
              {"dte_bucket": "0", "min_dte": "0"}, {"exact_expiration": "a", "expiration": "b"}):
    case("forecast", "SYN", **scope)

for i in reversed(range(1, 13)):
    save("SYN", i, capture(i))
    save("FLAT", i, {})
save("SYN", 0, {})
case("fingerprint", "SYN")
case("diff", "SYN")
for top in ("5", "0", "100", "-1", "wrong"):
    case("similar", "SYN", top=top)
for route in ("similar", "fingerprint", "diff"):
    case(route, "FLAT")
save("BAD", 0, "{")
save("BAD", 1, {})
case("similar", "BAD")
case("fingerprint", "BAD")

for label, widths in (("SAME", [1,1,1,1,1,2]), ("FALLBACK", [1,1,1,1,2,4])):
    for i, v in enumerate(widths):
        save(label, i, {"matrix": {"values": {"relative_spread_width": {"d":{"3":{"call":v}}}}}})
    case("diff", label)

for i, (a, b, model) in enumerate([
    (100, 50, "a"), (70, 60, "a"), (40, 130, "a"), (40, 130, "a"), (80, 120, "a"),
    (50, 120, "a"), (50, None, "a"), (None, 140, "a"), (80, 150, "a"), (None, 250, "a"),
    (None, 280, "unsigned_absolute_gamma"), (None, 290, "unsigned_absolute_gamma"),
], 1):
    legs = [leg(d, g) for d,g in [("2030-01-09",a), ("2030-01-30",b)] if g is not None]
    save("ROLL", i, {"timestamp":f"2030-01-{i:02}T18:30:00Z",
                     "exposure":{"per_expiration":legs, "dealer_position_model": model, "total_gex_usd_per_pct":0}})
case("diff", "ROLL")

# Equal changes and a larger chain exercise deterministic ordering at the top-N boundary.
for i in (1, 2):
    oi = {str(strike): {"put": i * 5, "call": i * 5} for strike in range(101, 81, -1)}
    oi["90.0"] = {"put": 7.5 * i}
    save("CUTOFF", i, {"underlying_price": 120, "matrix":{"values":{"open_interest":{"2030-03-15":oi}}}})
case("diff", "CUTOFF")

# Date-only expiry uses each exchange's local clock. An explicit time takes priority.
for market, timestamp in [
        ("TW_EQUITY", "2030-06-04T05:30:00Z"), ("JP_EQUITY", "2030-06-04T06:29:59Z"),
        ("KR_EQUITY", "2030-06-04T15:30:00+09:00"), ("CN_EQUITY", "2030-06-04T15:01:00+08:00"),
        ("HK_EQUITY", "2030-06-04T07:59:00Z"), ("CRYPTO", "2030-06-04T08:00:00Z"),
        ("US_EQUITY", "2030-06-04T19:59:59Z"), ("PRECIOUS_METAL_COMEX", "2030-06-04T18:30:00Z")]:
    oi = {expiry: {"125": {"call": 10}} for expiry in
          ("2030-06-04", "2030-06-04T08:00:00Z", "2030-06-04T15:30:00", "invalid-date")}
    save(market, 1, {"matrix":{"values":{"open_interest":oi}}})
    save(market, 2, {"timestamp":timestamp, "market":market, "underlying_price":125})
    case("diff", market)

report = {"symbol": "MIX", "summary":{"market":"SYNTHETIC"}, "intraday_outlook":{"status":"available"}}
case("forecast", "MIX", max_dte="7")
for i in range(10):
    save("MIX", i, {"metrics":{"put_call_volume_ratio": i, "put_call_open_interest_ratio": i if i>=6 else None}})
case("fingerprint", "MIX")
case("similar", "MIX")
print(json.dumps(cases, allow_nan=False))
