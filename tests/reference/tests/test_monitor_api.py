"""Verify route selection, shared views and snapshot failure boundaries without external data."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import mechanical_flow_monitor
from mechanical import snapshots
from monitor_api import flow, leverage, structure
from monitor_api.routes import ROUTES, resolve
from monitor_cache import SnapshotCache


class RouteTests(unittest.TestCase):
    def test_market_views_share_one_snapshot_per_market(self):
        with (
            patch.object(structure, "monitor_cache", SnapshotCache()),
            patch("urllib.request.urlopen", side_effect=AssertionError("offline")) as network,
        ):

            def get(path):
                query = {"fetch": "false"}
                handler, requires_symbol = resolve("/api/market-structure/" + path, query)
                self.assertFalse(requires_symbol)
                return handler(query, {})

            us = get("summary")
            channels = get("channels")["data"]
            self.assertEqual(channels, us["data"]["channels"])
            self.assertEqual(get("narrative")["data"], us["narrative"])
            self.assertEqual(get("data-health")["data"], us["metadata"])
            margin = get("channel/us_margin")["data"]
            self.assertEqual(get("us/margin")["data"], [margin])
            self.assertEqual(len(structure.monitor_cache), 1)
            korea = get("kr/leverage")["data"]
            self.assertEqual({row["channel_id"] for row in korea}, {"kr_margin", "kr_capacity"})
            self.assertEqual(len(structure.monitor_cache), 2)
            network.assert_not_called()

    def test_leverage_routes_match_public_schema_and_share_each_cutoff(self):
        from single_stock_leverage import calculate_dataset

        routes = {
            path: handler for path, (handler, _) in ROUTES.items() if path.startswith("/api/v1/leverage/")
        }
        spec = routes["/api/v1/leverage/openapi.json"]({}, {})
        self.assertEqual(set(routes), set(spec["paths"]))
        with (
            patch.object(leverage, "monitor_cache", SnapshotCache()),
            patch("leverage_api.load_leverage_dataset", return_value=calculate_dataset([])) as load,
        ):
            for path, handler in routes.items():
                with self.subTest(path=path):
                    result = handler({"underlying": "SPX", "as_of": "2025-12-01"}, {})
                    if path.endswith(".md"):
                        self.assertTrue(result["_raw_response"].decode("utf-8"))
                    else:
                        json.dumps(result, allow_nan=False)
                        if not path.endswith(".json"):
                            self.assertEqual(result["status"], "UNAVAILABLE")
            load.assert_called_once_with(as_of="2025-12-01")
            routes["/api/v1/leverage/health"]({}, {})
            self.assertEqual(load.call_count, 2)
            load.assert_called_with(as_of=None)

    def test_missing_underlying_is_rejected_before_retrieving_data(self):
        with patch.object(leverage, "leverage_dataset", side_effect=AssertionError("unexpected fetch")):
            for name in ("state", "normalization", "single-stock-etf/series"):
                handler, _ = resolve("/api/v1/leverage/" + name, {})
                with self.assertRaisesRegex(ValueError, "underlying"):
                    handler({}, {})

    def test_symbol_contract_and_unknown_path(self):
        self.assertTrue(resolve("/api/options/intelligence", {})[1])
        self.assertFalse(resolve("/api/options/mechanical-flow", {})[1])
        self.assertIsNone(resolve("/api/unknown", {}))


class SnapshotTests(unittest.TestCase):
    def test_failed_write_leaves_last_good_file_and_no_partial_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "last.json"
            original = {"cta": {"score": 62}}
            snapshots.persist_successful_snapshot(original, path)
            with self.assertRaises(ValueError):
                snapshots.persist_successful_snapshot({"cta": {"score": float("nan")}}, path)
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(snapshots.read_last_successful_snapshot(path), original)

    def test_fallback_suppresses_all_old_scores_and_alerts(self):
        old = {
            "cta": {"score": 88},
            "current_mechanical_state": {"score": 88},
            "scenarios": [{"conditional_pre_dealer_risk": 88}],
            "conditional_amplification": [{"scenario_pct": -1}],
            "cross_strategy_evidence": {"alert": True},
        }
        result = snapshots.unavailable_snapshot(old, RuntimeError("offline"))
        self.assertFalse(result["scenarios"])
        self.assertFalse(result["conditional_amplification"])
        self.assertFalse(result["cross_strategy_evidence"])
        self.assertTrue(old["scenarios"])

    def test_disk_error_preserves_fresh_score(self):
        fresh = {"current_mechanical_state": {"score": 0}, "data_quality": {}, "warnings": []}
        with (
            patch.object(snapshots, "read_last_successful_snapshot", return_value=None),
            patch.object(flow, "handle_leverage_series", return_value={}),
            patch.object(mechanical_flow_monitor, "build_mechanical_flow_snapshot", return_value=fresh),
            patch.object(snapshots, "persist_successful_snapshot", side_effect=OSError("disk full")),
        ):
            result = flow._load_mechanical({}, True)
        self.assertEqual(result["current_mechanical_state"]["score"], 0)
        self.assertEqual(result["status"], "DEGRADED")
        self.assertIn("disk full", result["warnings"][0])
