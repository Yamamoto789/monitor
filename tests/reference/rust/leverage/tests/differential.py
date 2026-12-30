"""Offline parity suite. Synthetic observations only, with network access disabled."""
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src"))
import leverage_api as api
import single_stock_leverage as model
from letf import responses, universe, market_context, windows
from monitor_api import leverage as routes
from monitor_api.routes import ROUTES
from reference_math import sequential_sum

BASE = "/api/v1/leverage/"
BINARY = Path(os.environ.get("CARGO_TARGET_DIR", HERE / "target")) / "debug/examples/offline"
CUTOFF = "2025-09-02T20:01:02.012300-04:00"
checks = 0


def compare(left, right, path=""):
    if isinstance(left, dict) and isinstance(right, dict):
        assert left.keys() == right.keys(), (path, left.keys() ^ right.keys())
        for k, v in left.items():
            if k == "last_success" and v:
                # Only this diagnostic reads the wall clock for past CSV requests.
                assert right[k].endswith("+00:00")
                continue
            compare(v, right[k], f"{path}/{k}")
    elif isinstance(left, list) and isinstance(right, list):
        assert len(left) == len(right), (path, len(left), len(right))
        for i, (x, y) in enumerate(zip(left, right)):
            compare(x, y, f"{path}/{i}")
    elif left != right or isinstance(left, bool) != isinstance(right, bool):
        raise AssertionError((path, str(left)[:250], str(right)[:250]))


def check(expected, **payload):
    global checks
    proc = subprocess.run([BINARY, fixture], input=json.dumps(payload), text=True,
                          capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr
    actual = json.loads(proc.stdout)
    compare(expected, actual, payload.get("path", payload.get("op", "")))
    checks += 1


def generate():
    rows = []
    for i in range(76):
        day = (date(2025, 1, 2) + timedelta(days=i)).isoformat()
        for ticker, key, lev in [("AL", "AAA", 2), ("AS", "AAA", -2), ("BL", "BBB", 1.5),
                                 ("IX", "SPY", 3)]:
            if ticker == "AS" and i in (20, 33, 75) or ticker == "BL" and i > 70:
                continue
            shares = 1000 if i < 22 else 2100 + (i - 22) * 17 if i < 40 else 2200 - (i - 40) * 46
            if ticker == "AS":
                shares = 100 + i * 0.5
            row = dict(date=day, symbol=ticker, underlying=key, leverage=lev,
                       shares_outstanding=shares, nav=10.35 + i / 13,
                       published_at=day + "T17:00:00-04:00", source="合成", issuer="Example",
                       source_quality="issuer", free_float_market_cap_usd=1000000,
                       adv20_notional_usd=5000+i, daily_sigma20=0.03456,
                       underlying_return_today=(i % 7 - 3) / 100)
            if ticker == "BL":
                row.pop("daily_sigma20")
                row["rv20_annualized"] = 0.3
                row["capital_stock_anchor_usd"] = 8800
                row["closing_auction_notional_usd"] = 4.5e10
                row["net_creation_redemption_usd"] = (-1 if i % 5 else 1) * i / 3
            rows.append(row)
    return rows


def direct(rows, **kw):
    opts = dict(as_of=CUTOFF, **kw)
    expected = model.calculate_dataset(rows, **opts)
    check(expected, op="calculate", rows=rows, options=opts)
    return expected


def suite():
    os.environ.pop("LEVERAGED_ETF_CSV", None)
    config = fixture / "config"
    runtime = fixture / "runtime"
    config.mkdir()
    runtime.mkdir()
    for name in ("leveraged_etf_universe", "leverage_episode_params", "market_holidays"):
        shutil.copyfile(ROOT / f"config/{name}.json", config / f"{name}.json")
    api.INPUT_CONFIG = config / "leveraged_etf_inputs.json"
    api.EPISODE_CONFIG = config / "leverage_episode_params.json"
    api.SCHEDULED_OBSERVATION_STORE = runtime / "leveraged_etf_observations_v1.json"
    api.OBSERVATION_STORE = runtime / "leveraged_etf_observations.json"
    api.PROVIDER_HEALTH_STORE = runtime / "leveraged_etf_provider_health.json"
    universe.UNIVERSE_PATH = config / "leveraged_etf_universe.json"
    api.INPUT_CONFIG.write_text(json.dumps({"providers": [
        {"type": "direxion_holdings", "enabled": True, "tickers": ["AL"]},
        {"type": "manual_upload", "enabled": False}]}))
    candles = [{"timestamp": f"2025-01-{i:02}T14:30:00Z", "close": 100+i%3,
                "volume": 1010, "partial": i == 22} for i in range(1, 24)]
    price_history = {"candles": candles[::-1], "timezone": "America/New_York"}
    fetched = "2025-01-22T13:30:00-05:00"
    for day, completed in [("2025-01-22", False), ("2025-01-22", True),
                           ("2025-01-03", False), ("2025-01-01", False)]:
        try:
            context = market_context.derive_market_context(
                price_history, underlying_key="SPX", session_date=day,
                fetched_at=datetime.fromisoformat(fetched), completed_only=completed)
            row = {"underlying_return_today": -0.03, "market_context_fetched_at": "2025-01-01"}
            check(market_context.join_market_context(row, context), op="join", row=row, context=context)
        except ValueError as exc:
            context = {"error": str(exc)}
        check(context, op="context", history=price_history, key="SPX", day=day,
              fetched_at=fetched, completed_only=completed)
    rows = generate()
    empty = direct([])
    basic = direct([dict(date="2025-03-03", published_at="2025-03-03", ticker="AL",
                         underlying="AAA", leverage=2, nav=12, shares_outstanding=1)])
    full = direct(rows)
    for daily in ([], full["single_stock_etf"][0]["series"]):
        check(model.detect_episode(daily, underlying_key="AAA"), op="episode", rows=daily, key="AAA")
    check(api.load_leverage_dataset(rows=rows[:25], as_of=CUTOFF, underlying_returns={"AAA": -0.01}),
          op="memory", rows=rows[:25], as_of=CUTOFF, returns={"AAA": -0.01})
    direct(rows[:130], cross_strategy={"AAA": {"momentum_unwind": "ELEVATED", "cta": "CONFIRMED"}},
           underlying_returns={"SPX-linked": 0.13}, scenarios=[-0.02, 0.0, 0.05],
           episode_config={"minimum_history_sessions": 5, "percentile_minimum_history": 4})
    for dataset in (empty, basic, full):
        for target in ("SPY", "AAA", "NONE"):
            check(responses.leveraged_etf_view(dataset, target_underlying=target),
                  op="view", target=target, dataset=dataset)
        for path in api.openapi_document()["paths"]:
            handler = ROUTES[path][0]
            cases = [{}, {"underlying": "aaa", "since": "2025-02-03"}, {"underlying": "absent"}]
            for query in cases:
                with patch.object(routes, "leverage_dataset", return_value=dataset):
                    try:
                        expected = handler(query, {})
                        if path.endswith("agent.md"):
                            expected = expected["_raw_response"].decode()
                    except ValueError as exc:
                        expected = {"error": str(exc)}
                check(expected, op="project", path=path, query=query, dataset=dataset)
    check({"fallback": True}, path=BASE + "unknown")
    check({"fallback": True}, path=BASE + "health")
    check({"error": "missing required parameter underlying"}, path=BASE+"state")
    check({"error": "Invalid isoformat string: 'bad'"}, path=BASE+"health", query={"as_of": "bad"})
    check({"error": "day is out of range for month"}, path=BASE+"single-stock-etf/series",
          query={"as_of": CUTOFF, "underlying": "aaa", "since": "2025-02-30"})

    # Python 3.11+ also parses single-digit fractions. Test the original
    # API's rejection directly instead of trusting the host ISO parser.
    fractional = "2025-12-01T12:01:02.1"
    check({"error": f"Invalid isoformat string: {fractional!r}"},
          path=BASE+"health", query={"as_of": fractional})
    for bad in ["", "2025-02-30T12:00:00Z", "2025-12-01T25:00", "2025-12-01T12:60:02",
                "2025-12-01T12:01:60"]:
        try:
            api.load_leverage_history(as_of=bad)
        except ValueError as exc:
            check({"error": str(exc)}, path=BASE+"health", query={"as_of": bad})
        else:
            raise AssertionError(bad)

    def history(cut=CUTOFF):
        expected = api.load_leverage_history(as_of=cut)
        check(expected, op="history", as_of=cut)
        dataset = api.load_leverage_dataset(history=expected)
        check(dataset, op="dataset", as_of=cut)
        for path in api.openapi_document()["paths"]:
            query = {"as_of": cut, "underlying": "aaa"}
            with patch.object(routes, "leverage_dataset", return_value=dataset):
                expected = ROUTES[path][0](query, {})
                if path.endswith("agent.md"):
                    expected = expected["_raw_response"].decode()
            check(expected, path=path, query=query)

    history()
    api.SCHEDULED_OBSERVATION_STORE.write_text(json.dumps({"observations": rows[:125]}))
    revision = {**rows[0], "revision_number": 2, "shares_outstanding": 991,
                "fetched_at": "2025-01-13", "revision_status": "PROVIDER_REVISION"}
    revision.pop("daily_sigma20")
    api.OBSERVATION_STORE.write_text(json.dumps([
        revision, {**rows[0], "source_quality": "manual", "source": "Other",
                   "market_context_fetched_at": "2025-01-08", "fetched_at": "2025-01-08"},
        {**rows[2], "fetched_at": "2025-10-01", "revision_number": 3, "nav": 1.25},
        {**rows[3], "fetched_at": "2025-01-11", "market_context_fetched_at": "2026-01-01",
         "liquidity_available_at": "2026-01-01", "revision_number": 2}]))
    history("2025-01-12")
    history()
    csv = fixture / "user.csv"
    os.environ["LEVERAGED_ETF_CSV"] = str(csv)
    history()
    csv.write_text("date,symbol\n")
    history()
    csv.write_text("date,published_at,symbol,underlying,leverage,nav,shares_outstanding\n"
                   "2025-01-01,2025-01-01,AL,AAA,2,10,500\n"
                   "2025-01-02,2025-01-02,NVDU,AAA,5,10,500\n")
    history()
    del os.environ["LEVERAGED_ETF_CSV"]
    api.INPUT_CONFIG.write_text(json.dumps({"providers": [
        {"type": "local_csv", "enabled": True, "csv_path": str(csv)}]}))
    history()
    # Exercise corporate actions both on a version boundary and in a collection gap.
    universe.UNIVERSE_PATH.write_text(json.dumps({"schema_version": "test", "products": [
        {"ticker": "AL", "underlying_key": "AAA", "leverage": 1.5,
         "effective_from": "2024-01-01", "effective_to": "2025-01-02"},
        {"ticker": "AL", "underlying_key": "AAA", "leverage": 2,
         "effective_from": "2025-01-02"}], "split_events": [
        {"ticker": "AL", "first_adjusted_trading_date": "2025-01-02", "split_adjustment_factor": 0.1},
        {"ticker": "AL", "first_adjusted_trading_date": "2025-01-03", "split_adjustment_factor": 2}
    ]}))
    csv.write_text("date,published_at,symbol,underlying,leverage,nav,shares_outstanding\n"
                   "2025-01-01,2025-01-01,AL,AAA,9,10,500\n"
                   "2025-01-02,2025-01-02,AL,AAA,9,100,50\n"
                   "2025-01-06,2025-01-06,AL,AAA,9,50,100\n")
    os.environ["LEVERAGED_ETF_CSV"] = str(csv)
    history()
    del os.environ["LEVERAGED_ETF_CSV"]
    # Live query satisfied exclusively by a complete, current local store.
    today = datetime.now(timezone.utc)
    day = api.expected_observation_date(today)
    row = {**rows[0], "date": day, "published_at": day + "T15:00:00Z"}
    api.INPUT_CONFIG.write_text(json.dumps({"providers": [
        {"type": "direxion_holdings", "enabled": True, "tickers": ["AL"]}]}))
    api.SCHEDULED_OBSERVATION_STORE.write_text(json.dumps([row]))
    api.OBSERVATION_STORE.write_text("[]")
    with patch.object(api, "_fetch_network_provider", side_effect=AssertionError("network disabled")):
        expected = api.load_leverage_history(as_of="2099-12-31")
    assert expected["market_context_diagnostics"]["status"] == "NOT_REQUIRED"
    # The clamped clock is volatile. Check ordering separately and compare all other fields.
    result = json.loads(subprocess.check_output([BINARY, fixture], text=True, input=json.dumps({
        "op": "history", "as_of": "2099-12-31"})))
    assert today <= datetime.fromisoformat(result["as_of"]) <= datetime.now(timezone.utc)
    result["as_of"] = expected["as_of"]
    compare(expected, result)
    del row["daily_sigma20"]
    api.SCHEDULED_OBSERVATION_STORE.write_text(json.dumps([row]))
    check({"fallback": True}, path=BASE+"health")
    print(f"{checks} offline differential comparisons passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=HERE) as directory, \
            patch.object(windows, "sum", sequential_sum, create=True), \
            patch.object(responses, "sum", sequential_sum, create=True), \
            patch("socket.socket.connect", side_effect=AssertionError("network disabled")), \
            patch("urllib.request.urlopen", side_effect=AssertionError("network disabled")):
        fixture = Path(directory)
        suite()
