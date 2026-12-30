#!/usr/bin/env python3
"""Small no-dependency smoke test for the standalone Monitor checkout.

The test starts this checkout's own server in a child process, so it also
catches accidental imports or static paths that only work beside Option.
It deliberately uses the local demo route for optional option-context coverage;
it does not claim that any live provider was reachable.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def get(base: str, route: str, expected: int) -> tuple[bytes, str]:
    try:
        with urlopen(base + route, timeout=8) as response:
            body = response.read()
            status = response.status
            content_type = response.headers.get_content_type()
    except HTTPError as error:
        body = error.read()
        status = error.code
        content_type = error.headers.get_content_type()
    if status != expected:
        raise AssertionError(f"{route}: expected HTTP {expected}, got {status}")
    return body, content_type


def main() -> int:
    command = [sys.executable, "server.py"]
    if sys.argv[1:]:
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--binary", type=Path, required=True)
        args = parser.parse_args()
        command = [str(args.binary.resolve()), "serve", "--native-only", "--host", "127.0.0.1"]
    port = free_port()
    process = subprocess.Popen(
        [*command, "--port", str(port)],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                body, content_type = get(base, "/health", 200)
                if json.loads(body)["status"] != "ok":
                    raise AssertionError("/health did not report status=ok")
                break
            except (AssertionError, URLError, ConnectionError):
                time.sleep(0.1)
        else:
            raise AssertionError("standalone server did not become ready")

        page, content_type = get(base, "/monitor", 200)
        assert content_type == "text/html"
        page_text = page.decode("utf-8")
        assert 'data-app="monitor"' in page_text
        assert "127.0.0.1:8787/options" in page_text

        script, content_type = get(base, "/viz/app_boot.js", 200)
        assert content_type == "application/javascript"
        assert b"loadMonitorOptionContext" in script
        assert 'type="module" src="/viz/app_boot.js"' in page_text
        for module in (ROOT / "viz").glob("*.js"):
            content, mime = get(base, "/viz/" + module.name, 200)
            assert mime == "application/javascript" and content == module.read_bytes()
        assert b"/spx-test" in page
        get(base, "/spx-test", 200)
        get(base, "/spx-test/options.js", 200)
        get(base, "/spx-test/greeks.js", 200)
        get(base, "/spx-test/style.css", 200)
        get(base, "/api/options/spx-test", 404)
        for origin, status in (("https://example.org", 403), (base, 400)):
            request = Request(base + "/api/options/spx-test", data=b"", headers={"Origin": origin})
            try:
                with urlopen(request, timeout=4):
                    raise AssertionError("Invalid test request succeeded")
            except HTTPError as exc:
                assert exc.code == status
        get(base, "/viz/package.json", 404)
        get(base, "/viz/../server.py", 404)
        controller, content_type = get(base, "/viz/monitor_controller.js", 200)
        assert content_type == "application/javascript" and b"loadMechanicalFlow" in controller
        macro, _ = get(base, "/api/options/macro-liquidity?fetch=false", 200)
        assert json.loads(macro)["score"] is None
        get(base, "/api/options/macro-liquidity?fetch=false&mechanical_score=nan", 400)
        get(base, "/options", 404)
        get(base, "/api/options/spx-estimate?symbol=NDX", 400)
        for origin, mime, status in (("https://example.org", "text/csv", 403),
                                     (base, "text/plain", 415), (base, "text/csv", 400)):
            request = Request(base + "/api/options/spx-csv", data=b"invalid",
                              headers={"Origin": origin, "Content-Type": mime})
            try:
                with urlopen(request, timeout=5):
                    raise AssertionError("Invalid CSV request unexpectedly succeeded")
            except HTTPError as exc:
                assert exc.code == status, (exc.code, status)

        positioning, content_type = get(
            base,
            "/api/options/positioning?market=US_EQUITY&symbol=SPX&fetch=false",
            200,
        )
        positioning_payload = json.loads(positioning)
        assert positioning_payload["market"] == "US_EQUITY"

        demo, content_type = get(
            base,
            "/api/options/intelligence?symbol=SPX-DEMO&source=demo",
            200,
        )
        assert json.loads(demo)["symbol"] == "SPX-DEMO"
        print("standalone Monitor smoke: PASS (live providers not asserted)")
        return 0
    finally:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


if __name__ == "__main__":
    raise SystemExit(main())
