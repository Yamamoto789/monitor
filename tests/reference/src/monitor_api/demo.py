"""Synthetic option fixtures and closed-session replay."""

from copy import deepcopy


def unavailable_demo_options_envelope(result: dict) -> dict:
    from options_methodology import DEFINITIONS

    as_of = result.get("timestamp")
    replay_provider = "FIXTURE / REPLAY"
    available_roles = {"chain", "quotes", "open_interest", "underlying"}
    roles = {
        role: {
            "provider": replay_provider if role in available_roles else None,
            "status": "AVAILABLE" if role in available_roles else "UNAVAILABLE",
            "mode": "FIXTURE / REPLAY" if role in available_roles else None,
        }
        for role in (
            "chain",
            "quotes",
            "trades",
            "open_interest",
            "underlying",
            "open_close",
            "corporate_actions",
            "earnings_calendar",
            "consensus",
            "peer",
        )
    }
    exposure = result.get("exposure") or {}
    profile = result.get("oi_profile") or {}
    metrics = result.get("metrics") or {}
    skew_nodes = []
    for index, row in enumerate(metrics.get("skew_by_expiration") or []):
        call_skew = row.get("call_skew")
        put_skew = row.get("put_skew")
        skew_nodes.append(
            {
                "expiration": row.get("expiration"),
                "dte": index + 1,
                "atm_iv": row.get("atm_iv"),
                "rr25": call_skew - put_skew
                if isinstance(call_skew, (int, float)) and isinstance(put_skew, (int, float))
                else None,
                "bf25": (call_skew + put_skew) / 2
                if isinstance(call_skew, (int, float)) and isinstance(put_skew, (int, float))
                else None,
            }
        )
    levels = result.get("levels") or []
    wall = lambda kind: next((row.get("price") for row in levels if row.get("type") == kind), None)
    replay_horizons = {}
    horizon_scopes = {"TACTICAL": (0, 7, 0.03), "SWING": (8, 45, 0.10), "STRUCTURAL": (0, 365, 0.25)}
    spot = float(result.get("underlying_price") or 0)
    for name, (minimum_dte, maximum_dte, move) in horizon_scopes.items():
        replay_horizons[name] = {
            **deepcopy(profile),
            "horizon": name,
            "status": "AVAILABLE",
            "minimum_dte": minimum_dte,
            "maximum_dte": maximum_dte,
            "expiry_scope": "FIXTURE_REPLAY_SCOPE",
            "reachability": {
                "method": "FIXTURE_REPLAY_BAND",
                "low": spot * (1 - move),
                "high": spot * (1 + move),
                "move_pct": move,
                "is_predictive_probability": False,
            },
            "primary_put_wall": profile.get("primary_put_wall"),
            "primary_call_wall": profile.get("primary_call_wall"),
            "put_zones": [],
            "call_zones": [],
            "secondary_put_zones": [],
            "secondary_call_zones": [],
            "oi_observation_date": profile.get("as_of_date"),
            "oi_available_at": as_of,
            "pit_status": "FIXTURE_REPLAY",
            "limitation": "FIXTURE / REPLAY only; OI is inventory, not current flow.",
        }
    replay_profile = {**deepcopy(profile), "horizons": replay_horizons, "default_horizon": "TACTICAL"}

    def capability(
        status: str, role: str | None, reason: str | None = None, coverage: float | None = None
    ) -> dict:
        provider = replay_provider if status in {"AVAILABLE", "PARTIAL"} else None
        return {
            "status": status,
            "reason": reason,
            "provider": provider,
            "coverage": coverage,
            "as_of": as_of,
            "available_at": as_of if provider else None,
        }

    capabilities = {
        "volatility_surface": capability("AVAILABLE", "chain", coverage=1.0),
        "listed_term_structure": capability("AVAILABLE", "chain", coverage=1.0),
        "constant_maturity_volatility": capability(
            "NOT_IMPLEMENTED", "chain", "Replay has listed expiries only.", 0.0
        ),
        "skew_surface": capability("AVAILABLE", "chain", coverage=1.0),
        "rr25_history": capability("INSUFFICIENT_HISTORY", "chain", "Replay is one PIT session.", 0.0),
        "oi_profile": capability("AVAILABLE", "open_interest", coverage=1.0),
        "oi_wall": capability("AVAILABLE", "open_interest", coverage=1.0),
        "oi_history": capability("INSUFFICIENT_HISTORY", "open_interest", "Replay is one OI session.", 0.0),
        "oi_gex": capability("AVAILABLE", "open_interest", coverage=1.0),
        "volume_gex": capability("PROVIDER_REQUIRED", "trades", "Requires Trade + prior NBBO feed.", 0.0),
        "dealer_directionalized_gex": capability(
            "PROVIDER_REQUIRED", "trades", "Requires classified trade side.", 0.0
        ),
        "premium_flow": capability("PROVIDER_REQUIRED", "trades", "Requires Trade + prior NBBO feed.", 0.0),
        "classified_aggressor_flow": capability(
            "PROVIDER_REQUIRED", "trades", "Requires an options trade tape.", 0.0
        ),
        "trade_intent": capability("PROVIDER_REQUIRED", "trades", "Requires an options trade tape.", 0.0),
        "open_close": capability(
            "PROVIDER_REQUIRED", "open_close", "Requires Buy/Sell + Open/Close feed.", 0.0
        ),
        "earnings_calendar": capability(
            "PROVIDER_REQUIRED", "earnings_calendar", "Scheduled earnings provider unavailable.", 0.0
        ),
        "earnings_event_pricing": capability(
            "PROVIDER_REQUIRED", "earnings_calendar", "Scheduled earnings provider unavailable.", 0.0
        ),
        "historical_earnings": capability(
            "UNAVAILABLE", "earnings_calendar", "Replay has no earnings history.", 0.0
        ),
        "consensus": capability("PROVIDER_REQUIRED", "consensus", "Consensus provider unavailable.", 0.0),
        "guidance": capability("UNAVAILABLE", "earnings_calendar", "Guidance unavailable.", 0.0),
        "peer_confirmation": capability(
            "PROVIDER_REQUIRED", "peer", "PIT-aligned peer provider unavailable.", 0.0
        ),
        "forward_options_iv": capability("UNAVAILABLE", "chain", "Replay has no long-dated chain.", 0.0),
        "forward_options_oi": capability(
            "UNAVAILABLE", "open_interest", "Replay has no long-dated chain.", 0.0
        ),
        "forward_options_directional": capability(
            "PROVIDER_REQUIRED", "open_close", "Requires Buy/Sell + Open/Close feed.", 0.0
        ),
        "options_breadth": capability(
            "PROVIDER_REQUIRED", None, "Eligible sector options universe unavailable.", 0.0
        ),
        "options_lead_days": capability("NOT_IMPLEMENTED", None, "No persisted PIT episode store.", 0.0),
    }
    capabilities.update(
        {
            "chain_structure": capability("AVAILABLE", "chain", coverage=1.0),
            "incremental_flow": capabilities["premium_flow"],
            "directional_open_close": capabilities["open_close"],
            "scheduled_event": capabilities["earnings_calendar"],
        }
    )
    provider_health = {
        role: {
            "configured": role in available_roles,
            "connected": role in available_roles,
            "licensed": None,
            "last_successful_fetch": as_of if role in available_roles else None,
            "last_error": None if role in available_roles else "Provider not configured for replay.",
            "latest_data_as_of": as_of if role in available_roles else None,
            "received_at": as_of if role in available_roles else None,
            "latency": 0,
            "coverage": 1.0 if role in available_roles else 0.0,
            "provider": replay_provider if role in available_roles else None,
            "status": "AVAILABLE" if role in available_roles else "UNAVAILABLE",
        }
        for role in ("chain", "trade", "underlying", "daily_oi", "open_close", "event", "consensus", "peer")
    }
    return {
        "schema_version": "options-intelligence/3.1",
        "as_of": as_of,
        "fetched_at": as_of,
        "data_mode": "PUBLIC_ACTIVITY_MODE",
        "provider_roles": roles,
        "contract_coverage": {
            "input_contract_count": 0,
            "eligible_contract_count": 0,
            "excluded_contract_count": 0,
            "exclusions": {},
        },
        "capabilities": capabilities,
        "provider_health": provider_health,
        "skew": {
            "status": "AVAILABLE",
            "expiry_nodes": skew_nodes,
            "constant_maturity": {},
            "rr25_history": {},
            "relative_contexts": {},
        },
        "premium_flow": {"status": "UNAVAILABLE"},
        "trade_intent": {"status": "UNAVAILABLE", "groups": []},
        "positioning": {
            "oi_gex": {
                "status": "AVAILABLE",
                "dealer_position_model": exposure.get("dealer_position_model"),
                "by_strike": [
                    {"strike": row.get("strike"), "gex_usd_per_pct": row.get("gex_usd_per_pct")}
                    for row in exposure.get("gex_by_strike") or []
                ],
            },
            "volume_gex": {"status": "PROVIDER_REQUIRED", "by_strike": []},
            "dealer_directionalized_gex": {"status": "PROVIDER_REQUIRED", "by_strike": []},
            "walls_and_magnets": {
                "put_wall": wall("oi_wall_put"),
                "call_wall": wall("oi_wall_call"),
                "gamma_magnet": max(
                    exposure.get("gex_by_strike") or [],
                    key=lambda row: abs(row.get("gex_usd_per_pct") or 0),
                    default={"strike": None},
                ).get("strike"),
                "formal_calculation_strike_count": len(exposure.get("gex_by_strike") or []),
            },
            "sensitivity": {"gamma_flip_level": exposure.get("gamma_flip_level")},
        },
        "forward_options": {"status": "UNAVAILABLE", "regime": "UNAVAILABLE"},
        "earnings": {"status": "UNAVAILABLE", "consensus": {"status": "UNAVAILABLE"}},
        "methodology": DEFINITIONS,
        "oi_structure": replay_profile,
        "demo_limit": "FIXTURE / REPLAY only; no live production signal is implied.",
    }


def closed_demo_result(result: dict) -> dict:
    """Create a deterministic settled-session demo for post-close UI review."""
    from calibration import observation_from_report, settle_observation, settled_review

    report = deepcopy(result)
    observation = observation_from_report(report)
    actual_close, actual_high, actual_low, previous_close = 6338.4, 6352.0, 6288.1, 6315.4
    settled = settle_observation(
        observation,
        actual_close=actual_close,
        post_forecast_high=actual_high,
        post_forecast_low=actual_low,
    )
    original = report.get("intraday_outlook", {})
    session = {
        **original.get("session", {}),
        "state": "closed",
        "session_date": "2026-07-16",
        "minutes_to_close": 0,
        "wall_clock_minutes_to_close": 0,
        "high": actual_high,
        "low": actual_low,
        "previous_close": previous_close,
    }
    change_points = actual_close - previous_close
    base_review = {
        "status": "close_only",
        "session_date": session["session_date"],
        "snapshot_timestamp": "2026-07-16T21:00:00Z",
        "actual": {
            "close": actual_close,
            "high": actual_high,
            "low": actual_low,
            "previous_close": previous_close,
            "change_points": round(change_points, 6),
            "change_percent": round(change_points / previous_close, 8),
            "source": "synthetic_post_close_demo",
            "label": "合成實際收盤",
        },
        "forecast": {"available": False, "status": "not_matched"},
    }
    report.update(
        {
            "symbol": "SPX-CLOSED-DEMO",
            "instrument_id": "SPX-CLOSED-DEMO",
            "timestamp": base_review["snapshot_timestamp"],
            "underlying_price": actual_close,
        }
    )
    closed_price = {
        "value": actual_close,
        "source_field": "demo.synthetic_close",
        "kind": "synthetic_post_close_demo",
        "timestamp": base_review["snapshot_timestamp"],
        "is_fallback": False,
        "intraday_eligible": False,
        "label": "合成實際收盤",
    }
    report.setdefault("provenance", {})["analysis_price"] = closed_price
    report.setdefault("data_quality", {})["analysis_price"] = closed_price
    report["intraday_outlook"] = {
        "status": "unavailable",
        "reason": "此示範快照所屬交易日已結束；改以快照日終回顧呈現實際結果與模型結算。",
        "session": session,
        "pivots": original.get("pivots", []),
        "model_validation": {"status": "not_run", "errors": []},
        "post_close_review": settled_review(settled, base_review),
    }
    return report
