"""Offline regressions across the analysis pipeline, public parsers and API."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

import main
from data_sources import cboe_volatility, fred
from monitor_api import momentum


class IntegrationTests(unittest.TestCase):
    def test_example_scenes_generate_finite_json_offline(self):
        scenes = {
            "scene_normal": "normal",
            "scene_dte": "normal",
            "scene_left_tail_elevated": "elevated",
            "scene_right_tail_active": "elevated",
        }
        with patch("urllib.request.urlopen", side_effect=AssertionError("unexpected live request")) as net:
            for name, risk in scenes.items():
                with self.subTest(name=name):
                    report = main.run(ROOT / "examples" / f"{name}.json")
                    self.assertEqual(report["data_quality"]["status"], "good")
                    self.assertEqual(report["summary"]["tail_risk"], risk)
                    json.dumps(report, allow_nan=False)
            net.assert_not_called()

    def test_event_cannot_leak_into_a_different_underlying(self):
        event = {"underlying": "SPX", "event": "TEST"}
        intelligence = {"momentum_cross_strategy": {"agent_event": event}}
        with patch.object(momentum, "handle_options_v1", return_value={"options_intelligence": intelligence}):
            self.assertIsNone(momentum._momentum_forward_row("NVDA", "cboe", {})["agent_event"])
            self.assertEqual(momentum._momentum_forward_row("SPX", "cboe", {})["agent_event"], event)

    def test_bad_provider_values_are_missing(self):
        for value in ("inf", "-inf", "NaN", "."):
            self.assertIsNone(fred._number(value))
        csv = "DATE,CLOSE\n12/21/2026,inf\n12/22/2026,NaN\n12/23/2026,-1\n12/24/2026,18\n12/28/2026,20"
        rows = cboe_volatility.parse_cboe_index_history("VIX", csv, as_of="2026-12-24")
        self.assertEqual([row["value"] for row in rows], [18.0])
