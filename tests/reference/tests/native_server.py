"""Rust HTTP boundary tests with synthetic fixtures, an empty archive and no external calls."""
import concurrent.futures
import csv
from datetime import datetime, timedelta, timezone
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
import server
from market_calendar import last_completed_us_session
from monitor_api import options
from monitor_api.routes import ROUTES

BINARY = Path(sys.argv[1]).resolve()


def test_http(directory: Path) -> None:
    for name in ("config", "examples", "docs", "viz"):
        shutil.copytree(ROOT / name, directory / name, ignore=shutil.ignore_patterns("series.json", "market.json", "*.zip"))
    env = {"PATH": str(directory / "no-external-programs"), "MONITOR_ROOT": str(directory), "MONITOR_PYTHON": "/nonexistent"}
    listed = json.loads(subprocess.check_output([BINARY, "routes"], env=env))
    assert dict(listed) == {path: required for path, (_, required) in ROUTES.items()}
    process = subprocess.Popen([BINARY, "serve", "--native-only", "--host", "127.0.0.1", "--port", "0"],
                               env=env, cwd=directory, stderr=subprocess.PIPE, text=True)
    tested = set()
    try:
        assert process.stderr
        line = process.stderr.readline()
        assert line.startswith("Monitor http://127.0.0.1:"), line
        origin = line.split()[1].removesuffix("/monitor")
        port = int(origin.rsplit(":", 1)[1])

        def request(path, status=200, body=None, extra=None):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
            try:
                connection.request("GET" if body is None else "POST", path, body, extra or {})
                response = connection.getresponse()
                raw = response.read()
                assert response.status == status, (path, response.status, raw[:180])
                assert response.getheader("x-monitor-engine") == ("unsupported" if status == 501 else "rust"), path
                if path.startswith("/api/options/spx-csv") or path.startswith("/api/options/spx-test"):
                    assert response.getheader("cache-control") == "no-store"
                if status == 200:
                    tested.add(path.split("?")[0])
                if response.getheader("Content-Type", "").startswith("application/json"):
                    return json.loads(raw)
                return raw
            finally:
                connection.close()

        assert not request("/health")["compatibility_enabled"]
        for path, file in server.VIZ_ASSETS.items():
            assert request(path) == file.read_bytes()
        for path, (_, required) in ROUTES.items():
            if required:
                request(path, 400)
        for path in ("/config/server_params.json", "/runtime/private", "/viz/%2e%2e/server.py", "/viz/../server.py"):
            request(path, 404)
        request("/api/options/diff?symbol=..%2FX", 400)
        request("/api/options/intelligence?symbol=9988.HK&source=ibkr", 400)
        for value in ("nan", "inf", "-1", "101"):
            request("/api/options/macro-liquidity?fetch=no&mechanical_score=" + value, 400)
        request("/api/options/macro-liquidity?fetch=0&mechanical_score=23")
        for path in ROUTES:
            if path.startswith("/api/market-structure/"):
                request(path + "?fetch=false")
            if path.startswith("/api/v1/leverage/"):
                request(path + "?as_of=2025-08-01T21:00:00Z&underlying=SPX")
        request("/api/market-structure/channel/us_margin?fetch=0")
        request("/api/market-structure/channel/unknown?fetch=0", 400)
        request("/api/options/positioning?market=US_EQUITY&fetch=0")
        request("/api/options/positioning?market=KR_EQUITY&fetch=no")
        request("/api/options/leverage-series?market=OTHER")
        request("/api/options/mechanical-flow?symbol=XYZ")
        request("/api/options/occ?symbol=XYZ", 400)
        request("/api/options/spx-estimate?symbol=XYZ", 400)
        demo = "?symbol=SPX-DEMO&source=demo"
        with patch.object(options, "CALIBRATION_DIR", directory / "calibration"):
            for symbol in ("SPX-DEMO", "SPX-CLOSED-DEMO"):
                view = request("/api/options/intelligence?symbol=" + symbol)
                expected = options._load_intelligence(symbol, "demo", None, None, None, 0)
                assert view.pop("current_session")["timezone"] == "America/New_York"
                expected.pop("current_session")
                for data in (view, expected):
                    data["intraday_outlook"].get("post_close_review", {}).get("forecast", {}).pop("settled_at", None)
                assert view == expected, [k for k in expected if view.get(k) != expected[k]]
        for name in ("levels", "market-history", "calibration", "fingerprint", "diff", "similar", "forecast", "dte-scenarios"):
            request("/api/options/" + name + demo)
        for path in ROUTES:
            if path.startswith("/api/v1/options") or path.endswith("/forward-options"):
                request(path + demo)
        request("/api/options/intelligence" + demo + "&dte=0", 400)
        request("/api/options/dte-scenarios" + demo + "&hours=1,nan", 400)
        assert request("/api/options/export" + demo)["symbol"] == "SPX-DEMO"
        assert b"<!doctype html>" in request("/api/options/export" + demo + "&format=html")
        exported = request("/api/options/export" + demo + "&format=csv").decode()
        assert len(list(csv.DictReader(io.StringIO(exported)))) == len(expected["levels"])
        request("/api/options/export" + demo + "&format=raw", 400)
        headers = {"Origin": origin, "Content-Type": "text/csv"}
        request("/api/options/spx-csv", 403, b"bad", {**headers, "Origin": "https://foreign.invalid"})
        request("/api/options/spx-csv", 413, b"", headers)
        request("/api/options/spx-csv", 413, b"", {**headers, "Content-Length": str(12 * 1024**2 + 1)})
        request("/api/options/spx-csv", 400, b"bad", headers)
        request("/api/options/spx-test", 400, b"bad", {**headers, "X-Monitor-Test": "SPX"})
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            result = list(pool.map(request, ["/api/options/intelligence" + demo] * 24))
        assert all(r["symbol"] == "SPX-DEMO" for r in result)
        assert not (directory / "runtime").exists()
        # A complete local snapshot exercises the real analysis path. The
        # subprocess has neither a Python interpreter nor a curl executable.
        now = datetime.now(timezone.utc) - timedelta(seconds=2)
        expiry = (now + timedelta(days=15)).strftime("%y%m%d")
        chain = {"timestamp": now.isoformat(), "data": {
            "symbol": "SPX", "current_price": 6000, "open": 5990, "low": 5920, "high": 6100,
            "close": 6000, "prev_day_close": 5980,
            "options": [{"option": f"SPXW{expiry}{side}{strike * 1000:08}",
                         "volume": 300, "open_interest": 500, "bid": 49, "ask": 51, "iv": 0.21}
                        for side in "CP" for strike in range(5900, 6110, 10)]}}
        local = directory / "runtime/cboe/SPX.json"
        local.parent.mkdir(parents=True)
        local.write_text(json.dumps(chain))
        url = "/api/options/intelligence?symbol=SPX&source=cboe&fetch=0"
        snapshot = request(url)
        assert snapshot["underlying_price"] == 6000 and snapshot["provenance"]["source"] == "cboe"
        assert len(snapshot["options_intelligence"]["shared_snapshot"]["contracts"]) == 42
        assert len(request(url.replace("intelligence", "dte-scenarios") + "&hours=1,24")["scenarios"]) == 2
        chain["data"]["current_price"] = 6001
        local.with_suffix(".tmp").write_text(json.dumps(chain))
        local.with_suffix(".tmp").replace(local)
        assert request(url)["underlying_price"] == 6001
        # A manual export may be analysed, but its timestamp is not a
        # verified quote clock. Two different local inputs must be rejected.
        manual = local.with_suffix(".csv")
        eastern = now.astimezone(ZoneInfo("America/New_York"))
        end = now + timedelta(days=15)
        with manual.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["Standard & Poors 500 Index", "Last: 6002"])
            writer.writerow([eastern.strftime("Date: %B %d, %Y, %I:%M:%S %p %Z")])
            side = ["Last Sale", "Net", "Bid", "Ask", "Volume", "IV", "Delta", "Gamma", "Open Interest"]
            writer.writerow(["Expiration Date", "Calls", *side, "Strike", "Puts", *side])
            for strike in range(5900, 6110, 10):
                quotes = [49, 0, 49, 51, 300, "21%", 0, 0, 500]
                writer.writerow([end.strftime("%a %b %d %Y"), f"SPXW{expiry}C{strike*1000:08}",
                                 *quotes, strike, f"SPXW{expiry}P{strike*1000:08}", *quotes[:-1], 430])
        request(url, 400)
        local.unlink()
        imported = request(url)
        assert imported["underlying_price"] == 6002
        assert len(imported["options_intelligence"]["shared_snapshot"]["contracts"]) == 42
        meta = imported["provenance"]["source_metadata"]
        assert meta["timestamp_kind"] == "export_header"
        assert meta["analysis_price"]["intraday_eligible"] is False
        post = request("/api/options/spx-csv", 200, manual.read_bytes(), headers)
        assert post["underlying_price"] == imported["underlying_price"]
        # The upload is intentionally a subset of the full report.
        assert "gex_scenario_curve" in post["exposure"]
        for key, value in post["exposure"].items():
            assert value == imported["exposure"][key], key
        request("/api/options/market-history?symbol=HSI", 400)
        assert not (directory / "snapshots").exists()
        # The subprocess cannot start curl. Exercise the historical and
        # unavailable states explicitly, including the no-score contract.
        day = last_completed_us_session(now).isoformat()
        archive = directory / "runtime/validation/occ_oi" / f"{day}.json"
        archive.parent.mkdir(parents=True)
        oi = {"symbol": "SPX", "source": "OCC Series Search", "excluded_expirations_through": day,
              "series": [{"root": root, "expiration": end.date().isoformat(), "strike": 6000,
                          "rights": "CP", "call_oi": 500, "put_oi": 430} for root in ("SPX", "SPXW")]}
        archive.write_text(json.dumps({"records": [{"entity": "SPX", "dataset": "occ_oi",
                            "observation_date": day, "fetched_at": now.isoformat(), "revision": 1, "data": oi}]}))
        assert request("/api/options/occ")["oi"]["archived"]
        estimate = request("/api/options/spx-estimate")
        assert estimate["oi_archived"] and estimate["kind"] == "OI_ONLY"
        previous = {"cta": {"status": "AVAILABLE"}, "as_of": day, "current_mechanical_state": {"score": 61}}
        saved = directory / "runtime/mechanical_flow_last_success.json"
        saved.write_text(json.dumps(previous))
        stale = request("/api/options/mechanical-flow?symbol=SPX")
        assert stale["stale_fallback"] and stale["current_mechanical_state"]["score"] is None
        assert json.loads(saved.read_text()) == previous
        assert request("/api/v1/momentum")["status"] == "UNAVAILABLE"
        for name in ("events", "leadership", "sectors"):
            request("/api/v1/momentum/" + name)
        request("/api/v1/market-structure/evidence" + demo)
        assert not set(ROUTES) - tested, set(ROUTES) - tested
        print(f"Rust HTTP verified {len(set(ROUTES) & tested)} successful offline GET routes,"
              f" {len(listed)} registrations, {len(server.VIZ_ASSETS)} assets and POST guards")
    finally:
        process.terminate()
        process.wait(timeout=5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test_http(Path(tmp))
