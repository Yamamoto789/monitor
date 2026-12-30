"""Standalone Monitor. Run python3 server.py [--host HOST] [--port PORT]."""

import argparse
import json
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if sys.version_info < (3, 10):
    raise SystemExit("Monitor requires Python 3.10 or newer")

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR / "src"))

from monitor_api.routes import ROUTES, resolve
from monitor_api.runtime import load_server_params, monitor_cache, option_cache

VIZ_DIR = ROOT_DIR / "viz"
MONITOR_APP_PATH = VIZ_DIR / "monitor.html"
VIZ_ASSETS = {
    f"/viz/{name}": VIZ_DIR / name
    for name in (
        "app_boot.js",
        "elements.js",
        "flow_metrics.js",
        "korea.js",
        "labels.js",
        "language.js",
        "leverage_charts.js",
        "macro.js",
        "market_structure.js",
        "mechanical.js",
        "mechanical_tables.js",
        "methodology.js",
        "momentum.js",
        "occ.js",
        "monitor_controller.js",
        "navigation.js",
        "positioning.js",
        "shared_dashboard.css",
        "single_stock.js",
        "state.js",
        "spx.js",
        "theme.js",
        "us_leverage.js",
        "yen_carry.js",
    )
}


VIZ_ASSETS.update(
    {
        "/spx-test": VIZ_DIR / "spx_test.html",
        "/spx-test/greeks.js": ROOT_DIR / "docs" / "greeks.js",
        "/spx-test/options.js": ROOT_DIR / "docs" / "options.js",
        "/spx-test/style.css": ROOT_DIR / "docs" / "style.css",
    }
)


class Handler(BaseHTTPRequestHandler):
    server_params: dict = {}  # 由 main() 注入

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_bytes(self, status: int, body: bytes, content_type: str, filename: str | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if self.path in {"/spx-test", "/api/options/spx-test"}:
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # Browser navigation cancelled an in-flight response.

    def do_POST(self) -> None:  # noqa: N802
        """Local same-origin dashboard only. No user-supplied paths or remote URLs."""
        from data_sources.cboe_csv import MAX_BYTES
        from monitor_api.spx import analyze_csv

        if self.path not in {"/api/options/spx-csv", "/api/options/spx-test"}:
            self.send_error(404)
            return
        host = self.headers.get("Host")
        port = self.connection.getsockname()[1]
        if (
            self.client_address[0] != "127.0.0.1"
            or host not in {f"127.0.0.1:{port}", f"localhost:{port}"}
            or self.headers.get("Origin") != f"http://{host}"
        ):
            self.send_error(403)
            return
        if self.path == "/api/options/spx-test":
            from data_sources import dxfeed_demo
            from mechanical import scoring, snapshots

            if (
                self.headers.get("X-Monitor-Test") != "SPX"
                or self.headers.get("Transfer-Encoding")
                or self.headers.get("Content-Length", "0") != "0"
            ):
                self.send_error(400)
                return
            try:
                result = option_cache.get("spx-dx-test", 840, lambda: dxfeed_demo.fetch_chain(strict=True))
                try:
                    baseline = scoring.quote_baseline(snapshots.read_last_successful_snapshot())
                except (TypeError, ValueError, AttributeError):
                    baseline = None
                self._send_json(200, {**result, "local_baseline": baseline})
            except Exception as exc:
                self._send_json(502, {"error": type(exc).__name__})
            return
        if self.headers.get_content_type() != "text/csv" or self.headers.get("Transfer-Encoding"):
            self.send_error(415)
            return
        size = self.headers.get("Content-Length", "")
        if not size.isascii() or not size.isdecimal() or len(size) > 8 or not 0 < int(size) <= MAX_BYTES:
            self._send_json(413, {"error": "請選擇非空、12 MiB 以內的 CSV。"})
            return
        try:
            body = self.rfile.read(int(size))
            if len(body) != int(size):
                raise ValueError("Incomplete file")
            self._send_json(200, analyze_csv(body, self.headers.get("X-Dealer-Model")))
        except (ValueError, ArithmeticError) as exc:
            self._send_json(400, {"error": str(exc)})

    def do_GET(self) -> None:  # noqa: N802 (http.server 的介面命名)
        parsed = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if any(char in query.get("symbol", "") for char in ("/", "\\", "\x00")):
            self._send_json(400, {"error": "invalid symbol"})
            return
        if parsed.path == "/health":
            from data_sources.http_client import ssl_context

            ca_count = ssl_context().cert_store_stats()["x509_ca"]
            self._send_json(
                200,
                {
                    "status": "ok",
                    "app": "monitor",
                    "trusted_ca_count": ca_count,
                    "cached_keys": len(monitor_cache) + len(option_cache),
                },
            )
            return

        asset: Path | None
        if parsed.path in {"/", "/leverage", "/monitor"}:
            asset = MONITOR_APP_PATH
        else:
            asset = VIZ_ASSETS.get(parsed.path)
        if asset is not None:
            if not asset.is_file() or asset.is_symlink():
                self._send_json(404, {"error": "dashboard asset 尚未安裝"})
                return
            mime = {".html": "text/html", ".css": "text/css", ".js": "application/javascript"}
            self._send_bytes(200, asset.read_bytes(), f"{mime[asset.suffix]}; charset=utf-8")
            return

        route = resolve(parsed.path, query)
        if route is None:
            self._send_json(
                404, {"error": f"未知路徑: {parsed.path}", "available": ["/health"] + sorted(ROUTES)}
            )
            return

        handler_fn, needs_symbol = route
        if needs_symbol and not query.get("symbol"):
            self._send_json(400, {"error": "缺少必要參數 symbol"})
            return

        try:
            payload = handler_fn(query, self.server_params)
            if payload.get("_raw_response") is not None:
                self._send_bytes(
                    200, payload["_raw_response"], payload["content_type"], payload.get("filename")
                )
            else:
                self._send_json(200, payload)
        except ValueError as exc:  # 參數/資料源層面的已知錯誤
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:  # 上游 API 掛掉等
            self._send_json(502, {"error": f"上游或內部錯誤: {exc}"})

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"[server] {self.address_string()} {fmt % args}", file=sys.stderr)


def main() -> None:
    params = load_server_params()
    parser = argparse.ArgumentParser(description="Standalone Macro Monitor")
    parser.add_argument("--port", type=int, default=params.get("port", 8788))
    parser.add_argument("--host", default=params.get("host", "127.0.0.1"))
    args = parser.parse_args()
    Handler.server_params = params
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        print(f"Monitor http://{args.host}:{server.server_port}/monitor", file=sys.stderr)
        server.serve_forever()


if __name__ == "__main__":
    main()
