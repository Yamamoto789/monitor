"""Offline reference for the differential test. Synthetic and example chains only.

Emits one JSON object per line: normalized input, query, clock and expected output.
Network access, writes and reads of the private runtime directory are refused.
"""
import copy
import json
import math
import os
import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
SHARD, SHARDS = int(sys.argv[2]), int(sys.argv[3])


def guard(event, args):
    if event.startswith("socket.") and event not in ("socket.__new__",):
        raise PermissionError("network is disabled")
    if event in ("subprocess.Popen", "os.system"):
        raise PermissionError("subprocesses are disabled")
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        path, mode = os.path.abspath(os.fsdecode(args[0])), args[1] or "r"
        if path.startswith(str(ROOT / "runtime")):
            raise PermissionError("private runtime is not readable here")
        if any(flag in str(mode) for flag in "wax+"):
            raise PermissionError("the reference is read only")


sys.addaudithook(guard)
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
import main  # noqa: E402
import forward_options  # noqa: E402
from reference_math import sequential_sum  # noqa: E402
from dte import dte_buckets, query_dte_scope  # noqa: E402
from dte_scenarios import time_decay_scenarios  # noqa: E402
from normalize import normalize_options_chain  # noqa: E402

# This synthetic oracle runs in its own process. Match the original order
# before serializing event evidence, while leaving the event comparison exact.
forward_options.sum = sequential_sum

SCOPE = ("expiration", "dte_bucket", "dte", "min_dte", "max_dte")
# Host context the normalizer drops but the engine reads from the raw chain.
PASSTHROUGH = ("provider_roles", "fetched_at", "source_timezone", "price_momentum_regime",
               "price_momentum", "sector", "breadth", "cta", "mechanical_state",
               "raw_deleverage_progress", "previous_momentum_cross_strategy",
               "previous_cross_strategy_evidence", "earnings_event", "earnings_history",
               "consensus", "research_history", "research_peers", "pit_mode", "open_close", "historical_directional", "open_close_metadata", "options_lead_days_history", "benchmark_snapshots", "trades", "enriched_trades", "oi_history", "historical_options")
index = -1


def clock(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def case(name, raw, query=None, evaluated=None, hours=None):
    """Mirror run_live: DTE keys resolve to a scope and the clock is an aware datetime."""
    global index
    index += 1
    if index % SHARDS != SHARD:
        return
    query = dict(query or {})
    raw = copy.deepcopy(raw)
    source = query.get("source")
    if source:
        raw["source"] = source
    normalized = normalize_options_chain(raw)
    normalized.update({k: raw[k] for k in PASSTHROUGH if k in raw})
    out = dict(name=name, normalized=normalized, query=query, evaluated=evaluated, hours=hours)
    normalized = copy.deepcopy(normalized)
    try:
        scope = resolve(query)
        out["expected"] = main.run_from_raw(
            raw, source=source, evaluated_at=clock(evaluated) if evaluated else None,
            dealer_position_model=query.get("dealer_model") or None, dte_scope=scope)
        if hours:
            out["scenarios"] = scenarios(out["expected"], hours)
    except (ValueError, TypeError) as error:
        out["error"], out["kind"] = str(error), type(error).__name__
    out["normalized"] = normalized
    print(json.dumps(out, ensure_ascii=False))


def scenarios(report, hours):
    """The projection made by monitor_api.option_routes.handle_dte_scenarios."""
    shared = report["options_intelligence"]["shared_snapshot"]
    if not shared["contracts"]:
        return {"status": "UNAVAILABLE", "reason": "No eligible raw contracts for repricing",
                "scenarios": []}
    fields = ("symbol", "market", "underlying_price", "timestamp", "dte_scope")
    return time_decay_scenarios(
        {**{k: report[k] for k in fields}, "options": shared["contracts"],
         "market_params_used": shared["market_params_used"]},
        hours, report["exposure"]["dealer_position_model"])


def resolve(query):
    return query_dte_scope({k: v for k, v in query.items() if k in SCOPE})


def chain(symbol="SPX", market="US_EQUITY", spot=7000.0, at="2026-06-22T15:30:00Z",
          expiries=(0, 1, 4, 11, 32, 88, 270, 540), step=0.01, width=9, seed=0, **extra):
    """A smooth smile with uneven OI and volume; `seed` varies liquidity only."""
    base = date.fromisoformat(at[:10])
    options = []
    for e, days in enumerate(expiries):
        expiry = days if isinstance(days, str) else (base + timedelta(days=days)).isoformat()
        years = max((date.fromisoformat(expiry) - base).days, 1) / 365
        for i in range(-width, width + 1):
            strike = round(spot * (1 + i * step), 2)
            strike = int(strike) if strike == int(strike) else strike
            for kind in ("call", "put"):
                n = seed + 7 * e + 3 * i + (5 if kind == "put" else 0)
                iv = round(0.2 - 0.35 * i * step + 2.5 * (i * step) ** 2 + 0.01 * e, 6)
                wide = spot * iv * math.sqrt(years) * 0.4
                away = max(0.0, (spot - strike) if kind == "call" else (strike - spot))
                mid = round(away + wide * math.exp(-abs(i) / 4), 4)
                options.append({
                    "expiration": expiry, "strike": strike, "type": kind, "iv": iv,
                    "bid": round(mid * 0.98, 4), "ask": round(mid * 1.02, 4), "mid": mid,
                    "open_interest": 40 + (n * 37) % 900, "volume": 5 + (n * 53) % 700,
                    "multiplier": 100,
                })
    return {"symbol": symbol, "market": market, "underlying_price": spot, "timestamp": at,
            "options": options, **extra}


def edit(raw, change):
    raw = copy.deepcopy(raw)
    for i, option in enumerate(raw["options"]):
        change(i, option)
    return raw


for scene in sorted((ROOT / "examples").glob("scene_*.json")):
    raw = json.loads(scene.read_text("utf-8"))
    case(scene.stem, raw)
    case(scene.stem + " live", raw, {"source": "cboe"}, "2026-07-10T15:20:00.123456Z", [1, 6.5, 24])

spx = chain()
LIVE = "2026-06-22T15:45:10Z"
case("spx", spx, evaluated=LIVE, hours=[0.5, 5, 24, 168])
for model in ("heuristic_dealer_long_call_short_put", "unsigned_absolute_gamma",
              "heuristic_dealer_short_options", "user_supplied_sign", "unknown"):
    case("model " + model, spx, {"dealer_model": model}, LIVE)
signed = edit(spx, lambda i, o: o.update(dealer_sign=1 if i % 3 else -1))
case("supplied signs", signed, {"dealer_model": "user_supplied_sign"}, LIVE, [4])
case("supplied signs, heuristic", signed, evaluated=LIVE)
case("partial signs", edit(spx, lambda i, o: i % 2 and o.update(dealer_sign=1)),
     {"dealer_model": "user_supplied_sign"}, LIVE)

for bucket in dte_buckets():
    case("bucket " + bucket["id"], spx, {"dte_bucket": bucket["id"]}, LIVE)
for name, query in {
    "expiration": {"expiration": "2026-06-26"}, "expiration absent": {"expiration": "2026-06-25"},
    "expiration bad": {"expiration": "tomorrow"}, "dte": {"dte": "4"}, "dte zero": {"dte": "0"},
    "dte bad": {"dte": "x"}, "range": {"min_dte": "1", "max_dte": "40"},
    "min": {"min_dte": "30"}, "max": {"max_dte": "5"}, "inverted": {"min_dte": "9", "max_dte": "2"},
    "negative": {"min_dte": "-1"}, "mixed": {"dte": "4", "max_dte": "9"}, "two buckets": {"dte": "0", "dte_bucket": "0"},
    "bucket bad": {"dte_bucket": "nope"}, "bucket all": {"dte_bucket": "all"},
    "blank": {"dte": "", "expiration": ""}, "none left": {"min_dte": "77", "max_dte": "80"}, "dte alias": {"dte": "1-7"},
}.items():
    case("scope " + name, spx, query, LIVE)

rich = chain(seed=11, source="cboe", market_liquidity={"average_daily_dollar_volume": 4.2e11},
             realized_closes=[6900 + 13 * ((i * 7) % 17) for i in range(64)], vix=17.4, vix1d=13.1,
             session_high=7033.5, session_low=6971.25, previous_close=6988.0,
             prior_session={"high": 7040, "low": 6950, "close": 6988},
             source_metadata={"timezone": "America/New_York", "enrichment_warnings": ["合成警告"],
                              "delay_minutes": 15})
case("rich context", rich, {"source": "cboe"}, LIVE, [1])
case("rich context scoped", rich, {"source": "cboe", "max_dte": "11"}, LIVE)
case("realized volatility", chain(realized_volatility=0.171, vix=21), evaluated=LIVE)
case("session object", chain(session={"open": 6990, "high": 7010, "low": 6980, "volume": 10}),
     evaluated=LIVE)

for name, at in {
    "premarket": "2026-06-22T12:00:00Z", "open": "2026-06-22T13:30:00Z",
    "near close": "2026-06-22T19:58:00Z", "after close": "2026-06-22T20:30:00Z",
    "weekend": "2026-06-20T15:00:00Z", "holiday": "2026-07-03T15:00:00Z",
    "early close": "2026-11-27T17:30:00Z", "after early close": "2026-11-27T18:30:00Z",
    "dst": "2026-10-30T15:00:00Z", "offset": "2026-06-22T11:30:00.250000-04:00",
}.items():
    raw = chain(at=at, seed=len(name))
    case("clock " + name, raw, hours=[2, 100])
    case("clock " + name + " stale", raw, {"dte_bucket": "0"},
         (clock(at) + timedelta(hours=9)).astimezone(timezone.utc).isoformat())

for symbol, market, spot in (("BTC", "CRYPTO", 98000.0), ("TXO", "TW_EQUITY", 23100.0),
                             ("HSI", "HK_EQUITY", 24100.0), ("N225", "JP_EQUITY", 39000.0),
                             ("K200", "KR_EQUITY", 351.25), ("510050", "CN_EQUITY", 2.731),
                             ("GC", "PRECIOUS_METAL_COMEX", 3400.0)):
    for at in ("2026-06-22T03:15:00Z", "2026-06-20T15:00:00Z"):
        case(f"{market} {at}", chain(symbol, market, spot, at), hours=[3])

roots = edit(chain(expiries=("2026-06-22", "2026-07-17", "2026-12-18")),
             lambda i, o: o.update(option_root="SPX" if i % 2 else "SPXW", root="SPX" if i % 2 else "SPXW"))
twins = copy.deepcopy(roots)
twins["options"] += [{**o, "option_root": "SPXW", "root": "SPXW", "open_interest": 9, "volume": 3}
                     for o in roots["options"] if o["root"] == "SPX"]
case("spx and spxw roots", roots, evaluated=LIVE)
case("duplicate keys across roots", twins, evaluated=LIVE)
case("duplicate rows", {**spx, "options": spx["options"][:60] * 2}, evaluated=LIVE)


def greeks(i, o):
    side = 1 if o["type"] == "call" else -1
    o["greeks"] = {"delta": round(side * (0.05 + (i % 19) / 20), 4), "gamma": 0.0004 + i % 7 / 1e5,
                   "vega": 3.1 + i % 5, "theta": -1.2, "vanna": 0.01, "charm": -0.002}
    o["vega_unit"] = ("PER_VOL_POINT", "PER_1_00_VOL", None)[i % 3]


case("provider greeks", edit(spx, greeks), evaluated=LIVE)


def without_iv(o):
    side = 1 if o["type"] == "call" else -1
    o.update(iv=None, greeks={"delta": round(side / (2 + abs(o["strike"] - 7000) / 70), 4)})


case("no iv", edit(spx, lambda i, o: without_iv(o)), evaluated=LIVE)
case("zero iv", edit(spx, lambda i, o: i % 3 == 0 and o.update(iv=0)), evaluated=LIVE)
case("no oi", edit(spx, lambda i, o: o.update(open_interest=None)), evaluated=LIVE)
case("zero oi and volume", edit(spx, lambda i, o: o.update(open_interest=0, volume=0)), evaluated=LIVE)
case("sparse iv", edit(spx, lambda i, o: i % 5 == 0 and without_iv(o)), evaluated=LIVE)
case("no quotes", edit(spx, lambda i, o: [o.pop(k) for k in ("bid", "ask", "mid")]), evaluated=LIVE)
case("crossed quotes", edit(spx, lambda i, o: i % 4 == 0 and o.update(bid=o["ask"] + 1)), evaluated=LIVE)
case("no volume", edit(spx, lambda i, o: o.pop("volume")), evaluated=LIVE)
case("calls only", {**spx, "options": [o for o in spx["options"] if o["type"] == "call"]}, evaluated=LIVE)
case("multipliers", edit(spx, lambda i, o: o.update(multiplier=(100, 10, None, 150)[i % 4],
                                                    adjusted=i % 11 == 0)), evaluated=LIVE)
case("oi timing", edit(spx, lambda i, o: o.update(
    oi_observation_date="2026-06-19", fetched_at="2026-06-22T15:29:00Z",
    open_interest_available_at="2026-06-22T12:00:00Z" if i % 6 else "2026-06-22T18:00:00Z")),
     evaluated=LIVE)
case("rates", edit(spx, lambda i, o: o.update(risk_free_rate=0.03, dividend_yield=0.012)), evaluated=LIVE)
case("equity", chain("ABC", spot=41.37, step=0.025), evaluated=LIVE, hours=[24])
case("two strikes", chain(width=1, expiries=(4,)), evaluated=LIVE)
case("one strike", chain(width=0, expiries=(4, 32)), evaluated=LIVE)
case("leaps only", chain(expiries=(200, 400, 700)), evaluated=LIVE)
case("expired only", chain(expiries=("2026-06-18", "2026-06-19")), evaluated=LIVE, hours=[1])
case("empty", {**spx, "options": []}, evaluated=LIVE, hours=[1])

def naive(i, o):
    o["quote_timestamp"] = "2026-06-22T11:29:00" if i % 5 else "2026-06-22T11:21:30"
    if i % 9 == 0:
        o["greeks_timestamp"] = "2026-06-22T09:45:00"


for zone in ("timezone", "source_timezone"):
    local = chain(at="2026-06-22T11:30:00", source_metadata={zone: "America/New_York"})
    if zone == "source_timezone":  # The normalizer itself reads only `timezone`.
        local["timestamp"] += "-04:00"
    case("local clock " + zone, edit(local, naive), evaluated=LIVE)
case("session high and low", chain(session={"open": 6990.5, "high": 7020, "low": 6970, "close": None,
                                            "previous_close": 6981.25, "volume": 1}, source="cboe"),
     {"source": "cboe"}, LIVE)

for n, (regime, breadth, cta) in enumerate((
        ("accelerating", "broadening", "long"), ("unwind", "narrowing", "selling"),
        ("strong", "deteriorating", "long_weakening"), ("early", None, "short"),
        ("exhaustion candidate", "improving", None))):
    context = dict(
        price_momentum={"regime": regime, "momentum_3m_z": 1.2, "m12m": -0.4, "acceleration": 0.1,
                        "relative_strength": 0.7, "volume_confirmation": True},
        breadth=breadth and {"direction": breadth, "value": 0.61}, cta=cta and {"state": cta},
        sector="Technology", mechanical_state={"state": "AMPLIFYING", "score": 3},
        raw_deleverage_progress=0.4, fetched_at="2026-06-22T15:31:00Z", source="cboe",
        provider_roles={"chain": {"provider": "cboe", "status": "PARTIAL", "coverage": 0.8,
                                  "reason": "合成"},
                        "consensus": {"provider": "x", "status": "LICENSE_REQUIRED"}})
    case(f"host context {regime}", chain(**context), evaluated=LIVE)
    first = main.run_from_raw(chain(**context), source="cboe", evaluated_at=clock(LIVE))
    intelligence = first["options_intelligence"]
    context["previous_momentum_cross_strategy"] = intelligence["momentum_cross_strategy"]
    context["previous_cross_strategy_evidence"] = (
        intelligence["cross_strategy_evidence"] if n % 2 else {"state": "WATCH"})
    case(f"host context {regime}, repeated", chain(**context), evaluated=LIVE)

rng = random.Random(20261230)
MARKETS = {"US_EQUITY": ("SPX", 7000.0), "CRYPTO": ("BTC", 98000.0), "HK_EQUITY": ("HSI", 24100.0),
           "TW_EQUITY": ("TXO", 23100.0), "PRECIOUS_METAL_COMEX": ("GC", 3400.0)}


def damage(i, o):
    """Drop, zero or skew fields the way uneven provider rows do."""
    o["iv"] = round(max(0.03, rng.gauss(o["iv"], 0.02)), 4)
    o["open_interest"], o["volume"] = int(rng.expovariate(1 / 800)), int(rng.expovariate(1 / 300))
    if rng.random() < 0.12:
        o[rng.choice(("open_interest", "volume", "bid", "ask", "mid"))] = rng.choice((None, 0))
    if rng.random() < 0.05:
        o.pop(rng.choice(("open_interest", "volume", "bid", "multiplier")))
    if rng.random() < 0.06 and "bid" in o and o.get("ask"):
        o["bid"] = o["ask"] * 1.5
    if rng.random() < 0.3:
        greeks(i, o)
        if rng.random() < 0.3:
            o["greeks"].pop(rng.choice(("gamma", "vega")))
        if rng.random() < 0.3 and o["greeks"]["delta"]:
            o["iv"] = 0
    if rng.random() < 0.1:
        o["quote_timestamp"] = o["greeks_timestamp"] = "2026-06-22T12:00:00Z"


for n in range(80):
    market = rng.choice(["US_EQUITY"] * 4 + list(MARKETS))
    symbol, spot = MARKETS[market]
    at = datetime(2026, 1, 5, tzinfo=timezone.utc) + timedelta(minutes=rng.randrange(500000))
    days = sorted(rng.sample((0, 1, 2, 3, 7, 14, 25, 30, 45, 60, 90, 130, 182, 260, 365, 500, 730),
                             rng.randint(1, 9)))
    extra = {}
    if rng.random() < 0.5:
        extra["realized_closes"] = [round(spot * math.exp(rng.gauss(0, 0.012)), 2)
                                    for _ in range(rng.choice((2, 5, 21, 64)))]
    if rng.random() < 0.5:
        extra.update(vix=round(rng.uniform(11, 45), 2), vix1d=round(rng.uniform(8, 60), 2))
    if rng.random() < 0.4:
        extra["market_liquidity"] = {"average_daily_dollar_volume": rng.uniform(1e8, 5e11)}
    raw = edit(chain(symbol, market, spot * rng.uniform(0.6, 1.5), at.isoformat(), days,
                     rng.choice((0.002, 0.005, 0.01, 0.03, 0.05)), rng.randint(1, 12), n, **extra), damage)
    if rng.random() < 0.3:
        raw["options"] = rng.sample(raw["options"], max(1, len(raw["options"]) // 2))
    query = rng.choice(({}, {}, {"dte_bucket": "8-30"}, {"max_dte": "45"}, {"min_dte": "31"},
                        {"dealer_model": "unsigned_absolute_gamma"}))
    evaluated = rng.choice((None, (at + timedelta(minutes=rng.randint(0, 4000))).isoformat()))
    case(f"random {n}", raw, query, evaluated, rng.choice((None, [1, 30], [160])))

cutoff = "2026-06-22T15:30:00Z"
later = "2026-06-23T15:30:00Z"
known = "2026-06-20T15:30:00Z"
context = dict(
    earnings_event={"earnings_timestamp": "2026-06-26T20:00:00Z", "published_at": known,
                    "provider": "synthetic", "guidance": {"available_at": later}},
    earnings_history=[{"event_date":"2026-05-01","available_at":known,"realized_move":-0.15},
                      {"available_at":later,"realized_move":0.88}],
    consensus={"provider":"synthetic", "revisions":[{"available_at":known,"eps":1},
                                                    {"available_at":cutoff,"eps":2},{"available_at":later,"eps":3}]},
    research_peers=[{"feature_as_of":cutoff,"features":{"ncp_session":i}} for i in range(6)],
    research_history=[{"feature_as_of":known,"features":{"npp_session":i}} for i in range(20)])
case("earnings after close with PIT peer and history observations",chain(**context))
case("DTE scope suppresses research history",chain(**context),{"dte_bucket":"8-30"})
case("future calendar publication",chain(earnings_event={"event_date":"2027-01-01","published_at":later}))
case("strict research mode",chain(pit_mode="STRICT_RESEARCH_PIT"))
case("strict mixed oi", edit(chain(pit_mode="STRICT_RESEARCH_PIT"), lambda i,o: o.update(
    oi_available_at=known if i%2 else None)),{"dte_bucket":"8-30"})

opening = {"timestamp":known,"expiration":"2026-06-26","type":"put","intent":"OPEN","side":"sell",
           "contracts":5,"delta":-.3,"vega":15,"vega_unit":"PER_1_IV_UNIT","participant":"customer","venue":"TEST"}
directional = {"open_close":[opening,{**opening,"side":"buy","type":"call","delta":.45}],
               "historical_directional":[{"as_of":known,"open_close":[opening]}],
               "open_close_metadata":{"venue_coverage":.4,"provider_scope":"SYNTHETIC"}}
case("open close and directional sessions",chain(**directional, price_momentum_regime="EARLY"))
case("scope excludes open close",chain(**directional),{"expiration":"2026-06-22"})
case("partial directional coverage",chain(open_close=[opening,{**opening,"delta":None,"vega_unit":None},
     {**opening,"side":"x"},{**opening,"quote_age_ms":2500},{**opening,"intent":"CLOSE"},
     {**opening,"intent":None},{**opening,"size":None,"contracts":0},{**opening,"timestamp":later}]))

b={"as_of":known,"atm_1y_iv_change_20d":.01,"constant_maturity":{"30":{"rr25":.012,"bf25":.015}},
   "options_coverage":.8,"eligible_options_universe":True,"universe_type":"SECTOR","forward_options_regime":"POSITIONING_BUILDING"}
case("benchmarks and PIT transitions",chain(benchmark_snapshots=[
    {**b,"symbol":f"SIM{i}","benchmark_type":kind} for i,kind in enumerate(("SECTOR","INDEX","PEER","PEER_BASKET","PEER_BASKET"))]+[
    {**b,"available_at":later,"symbol":"LATE"}],options_lead_days_history=[
    {"as_of":known,"options_transition_date":"2026-06-12"},{"as_of":cutoff,"price_transition_date":"2026-06-16"},
    {"available_at":later,"price_transition_date":"2026-06-14"}]))

def print_trade(**kw):
    return {"expiration":"2026-06-26","strike":7000,"type":"call","timestamp":cutoff,"price":2.2,"bid":2.0,"ask":2.2,
            "size":7,"provider":"synthetic","exchange":"SYN", "underlying_price":7000,**kw}
tape=[print_trade(trade_id="a",timestamp="2026-06-22T15:29:58Z",delta=.4,gamma=.02,vega=.2,vega_unit="PER_1_VOL_POINT",conditions=["ISO"]),
      print_trade(trade_id="b",timestamp="2026-06-22T15:29:58.080Z",exchange="SIM2",price=2.11,quote_age_ms=800),
      print_trade(trade_id="c",timestamp="2026-06-22T15:29:59Z",price=2.0,quote_age_ms=3000,adjusted=True),
      print_trade(trade_id="d",type="put",price=2.0,delta=-.4,gamma=.03,vega=.1,vega_unit="PER_1_IV_UNIT"),
      print_trade(trade_id="e",price=2.2), print_trade(trade_id="late",timestamp=later)]
case("tape side, Greeks, sweeps and OI validation",chain(trades=tape,oi_history=[
    {"expiration":"2026-06-26","strike":7000,"type":"call","as_of":known,"open_interest":50},
    {"expiration":"2026-06-26","strike":7000,"type":"call","as_of":cutoff,"open_interest":60}]))
case("directional tape with provider complex group",chain(enriched_trades=[
    print_trade(trade_id="a",complex_order_id="spread",delta=.4,gamma=.01),
    print_trade(trade_id="b",complex_order_id="spread",strike=7100,price=2.0,delta=.3,gamma=.02)],
    open_close=[{**opening,"trade_id":"a"},{**opening,"trade_id":"b"}]))
case("ineligible tape scoped away",chain(trades=tape),{"expiration":"2026-06-22"})

history=[]
for i in range(22):
    dt=datetime(2026,4,1,15,30,tzinfo=timezone.utc)+timedelta(days=i*3)
    dt=dt.isoformat()
    record={"as_of":dt,"spot":7000,"oi_observation_date":dt[:10],"oi_available_at":dt,"contracts":[
        {"expiration":(date.fromisoformat(dt[:10])+timedelta(days=days)).isoformat(),"strike":7000,"type":"call",
         "open_interest":100+i*20,"volume":5,"multiplier":100,"greeks":{"delta":.5,"vega":.1},
         "vega_unit":"PER_1_VOL_POINT","iv":.2+i*.001,"bid":1.0,"ask":1.05} for days in (280,380)],
         "constant_maturity":{str(n):{"rr25":i*.002,"rr10":i*.006,"bf25":i*.0001,"atm_iv":.2+i*.005} for n in (7,30,90)}}
    history.append(record)
case("historical skew, OI sessions and directional regime",chain(historical_options=history,
     **directional,price_momentum_regime="EARLY"))
case("historical skew missing spot and PIT lookahead",chain(historical_options=[
     {**history[0],"spot":None},{**history[1],"available_at":later},
     {**history[2],"contracts":[]},{**history[3],"oi_observation_date":"2026-04-01"}],
     pit_mode="STRICT_RESEARCH_PIT"))
