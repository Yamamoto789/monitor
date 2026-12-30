"""Exercise the original GET handlers with a fixed clock and local fixtures only."""
import json
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "src")]
from data_sources import occ, spx_surface
from monitor_api import option_routes, runtime, spx
from monitor_cache import SnapshotCache

inputs = json.load(sys.stdin)
now = datetime.fromisoformat(inputs["now"].replace("Z", "+00:00"))
oi = occ.parse_series(inputs["series"], now.date())
volume = occ.parse_volume(inputs["volume"], now.date())
grid = inputs["grid"]

with (
    patch("urllib.request.urlopen", side_effect=AssertionError),
    patch("market_calendar.last_completed_us_session", return_value=now.date()),
    patch.object(runtime, "option_cache", SnapshotCache()),
    patch.object(option_routes, "option_cache", SnapshotCache()),
    patch.object(spx, "datetime", wraps=datetime) as clock,
    patch.object(occ, "datetime", wraps=datetime) as occ_clock,
    patch.object(occ, "fetch_series", return_value=oi),
    patch.object(occ, "fetch_volume", return_value=volume),
    patch.object(spx_surface, "fetch_surface", return_value=grid),
):
    clock.now.return_value = occ_clock.now.return_value = now
    outputs = {
        "oi": oi,
        "volume": volume,
        "occ": option_routes.handle_occ({}, {}),
        "model": spx.handle_estimate({}, {}),
        "near": spx.handle_estimate({"expiration": "2026-12-28"}, {}),
        "far": spx.handle_estimate({"expiration": "2027-01-15"}, {}),
    }
    with (
        patch.object(runtime, "option_cache", SnapshotCache()),
        patch.object(spx_surface, "fetch_surface", side_effect=TimeoutError),
    ):
        outputs["no_grid"] = spx.handle_estimate({"expiration": "2026-12-28"}, {})
    print(json.dumps(outputs, allow_nan=False))
