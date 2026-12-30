"""Sparse chain regressions for both live analysis and the Rust oracle."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from levels import build_oi_profile, load_levels_params
from metrics import compute_skew_by_expiration


class OptionGaps(unittest.TestCase):
    def setUp(self):
        self.rows = [
            dict(expiration="2026-07-17", type=side, strike=strike, iv=iv, greeks={"delta": delta},
                 moneyness_zone=zone, open_interest=500)
            for side, strike, iv, delta, zone in [
                ("put", 100, 0.2, -0.5, "ATM"), ("put", 90, None, -0.25, "OTM"),
                ("call", 110, 0.25, 0.25, "OTM")]]

    def test_missing_wing_iv_is_not_zero(self):
        result = compute_skew_by_expiration(self.rows)[0]
        self.assertEqual(result["skew_direction"], "unknown")
        self.assertIsNone(result["put_skew"])
        self.assertEqual(result["call_skew"], 0.05)

    def test_selected_range_uses_configured_structural_fallback(self):
        snapshot = dict(timestamp="2026-07-10T15:00:00Z", market="US_EQUITY", underlying_price=100,
                        options=self.rows, dte_scope=dict(mode="range", minimum_dte=0, maximum_dte=15))
        params = load_levels_params()
        params["oi_horizons"]["STRUCTURAL"]["fallback_spot_range_pct"] = 0.17
        report = build_oi_profile(snapshot, params)
        self.assertEqual(report["horizons"]["SELECTED"]["reachability"]["move_pct"], 0.17)
