"""Project paths, shared cache instances and server configuration."""

import json
from pathlib import Path

from monitor_cache import SnapshotCache

ROOT_DIR = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT_DIR / "config"
SNAPSHOTS_DIR = ROOT_DIR / "snapshots"
CALIBRATION_DIR = ROOT_DIR / "calibration"
DEMO_PATH = ROOT_DIR / "examples" / "unified_dashboard_demo.json"
INTRADAY_ARCHIVE_DIR = SNAPSHOTS_DIR / "_latest_intraday"
DISK_CACHE_DIR = SNAPSHOTS_DIR / "_api_cache"
monitor_cache = SnapshotCache()
option_cache = SnapshotCache(capacity=96)


def load_server_params() -> dict:
    with open(CONFIG_DIR / "server_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def cache_ttl(source: str, params: dict) -> int:
    ttls = params["cache_ttl_seconds"]
    return ttls.get(source, ttls["default"])
