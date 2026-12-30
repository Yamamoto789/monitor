"""Expiry removal and elapsed-time repricing are separate conditional scenarios."""
from collections.abc import Sequence
from copy import deepcopy
from datetime import timedelta, timezone
import math

from dte import expiry_info
from exposure import compute_exposure, load_exposure_params
from market_calendar import parse_timestamp


def time_decay_scenarios(
    normalized: dict, hours: Sequence[float] = (1, 6, 24), dealer_model: str | None = None
) -> dict:
    if not hours or len(hours) > 6 or any(isinstance(h, bool) or not isinstance(h, (int, float))
                                         or not math.isfinite(h) or h <= 0 or h > 168 for h in hours):
        raise ValueError("hours must contain 1–6 finite values in (0, 168]")
    params = load_exposure_params()
    if dealer_model:
        params["dealer_position_model"] = dealer_model
    base_time = parse_timestamp(normalized["timestamp"]).astimezone(timezone.utc)
    market = normalized.get("market", "US_EQUITY")
    current = deepcopy(normalized)
    current["options"] = [row for row in current.get("options", [])
                          if expiry_info(base_time, row["expiration"], market)["is_active"]]
    baseline = compute_exposure(current, params)
    base_net = baseline.get("total_gex_usd_per_pct")
    result: dict = {"status": "AVAILABLE" if base_net is not None else "UNAVAILABLE",
              "as_of": base_time.isoformat(), "structural_scope": normalized.get("dte_scope"),
              "dealer_position_model": baseline.get("dealer_position_model"),
              "baseline_net_gex_usd_per_pct": base_net,
              "static_nearest_expiry_removal": baseline.get("opex_rolloff"),
              "clock": "ELAPSED_UTC_HOURS",
              "assumptions": ["Spot, per-contract IV, OI, interest rates, dividends and dealer sign are held fixed.",
                              "Greeks are repriced at each future instant; contracts at/past expiry are removed.",
                              "Calendar hours include closed sessions. This is not a forecast of IV, positions or price."],
              "scenarios": []}
    if base_net is None:
        return result
    for hour in sorted(set(hours)):
        future = base_time + timedelta(hours=hour)
        options = [row for row in current["options"] if expiry_info(future, row["expiration"], market)["is_active"]]
        repriced = compute_exposure({**current, "timestamp": future.isoformat(), "options": options}, params) if options else {}
        after = repriced.get("total_gex_usd_per_pct") if options else 0.0
        result["scenarios"].append({"elapsed_hours": hour, "at": future.isoformat(),
            "status": "ALL_EXPIRED" if not options else "AVAILABLE" if after is not None else "UNAVAILABLE",
            "remaining_contract_count": len(options), "expired_contract_count": len(current["options"])-len(options),
            "net_gex_usd_per_pct": after,
            "change_from_baseline_usd_per_pct": after-base_net if after is not None else None,
            "gamma_flip_level": repriced.get("gamma_flip_level"),
            "per_expiration": repriced.get("per_expiration", [])})
    return result
