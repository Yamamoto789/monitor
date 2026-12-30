"""Option snapshot acquisition and session-aware caching."""

import json
from datetime import datetime, timezone

from market_calendar import last_completed_us_session
from market_hours import default_options_source

from .demo import closed_demo_result, unavailable_demo_options_envelope
from .option_cache import (
    attach_current_session,
    attach_latest_intraday_model,
    load_disk_cache,
    save_disk_cache,
    save_latest_intraday_model,
    scope_cache_identity,
)
from .runtime import CALIBRATION_DIR, DEMO_PATH, cache_ttl, option_cache


def source_for_query(query: dict) -> str:
    """Route distinctive markets by symbol; retain the dynamic US default."""
    explicit = query.get("source")
    if explicit:
        return explicit
    from source_compatibility import recommended_source

    suggestion = recommended_source(query["symbol"])
    return default_options_source() if suggestion == "cboe" else suggestion


def get_intelligence(
    symbol: str,
    source: str,
    params: dict,
    dealer_model: str | None = None,
    trade_provider: str | None = None,
    dte_scope: str | dict | None = None,
) -> dict:
    """Reuse only snapshots with the same source, model, provider and expiry scope."""
    from source_compatibility import validate_source_symbol

    if dte_scope is not None:
        # Validate syntax before a potentially slow provider request.  The
        # fetched chain's market/timestamp is used for the authoritative
        # resolution inside run_from_raw.
        from dte import resolve_dte_scope

        resolve_dte_scope(dte_scope, as_of=datetime.now(timezone.utc), market="US_EQUITY")
    symbol, source = validate_source_symbol(symbol, source)
    local_version = None
    if source == "cboe":
        from data_sources.cboe import local_path

        path = local_path(symbol.lstrip("_^"))
        if path.is_file():
            stat = path.stat()
            local_version = (path, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    key = (
        "options-latest", local_version,
        symbol.upper(),
        source,
        "options-analytics-snapshot/1.0",
        last_completed_us_session() if source in {"cboe", "marketdata"} else None,
        dealer_model or "default",
        trade_provider or "no-trade-provider",
        scope_cache_identity(dte_scope),
    )
    ttl = cache_ttl(source, params)
    snapshot = option_cache.get(
        key, ttl, lambda: _load_intelligence(symbol, source, dealer_model, trade_provider, dte_scope, ttl)
    )
    return attach_current_session(dict(snapshot))


def _load_intelligence(
    symbol: str,
    source: str,
    dealer_model: str | None,
    trade_provider: str | None,
    dte_scope: str | dict | None,
    ttl: int,
) -> dict:
    disk_hit = (
        None
        if source in {"demo", "cboe"}
        else load_disk_cache(symbol, source, dealer_model, trade_provider, ttl, dte_scope=dte_scope)
    )
    if disk_hit is not None:
        return disk_hit

    if source == "demo":
        result = json.loads(DEMO_PATH.read_text(encoding="utf-8"))
        result.setdefault("provenance", {})["analysis_mode"] = "FIXTURE / REPLAY"
        warnings = result.setdefault("data_quality", {}).setdefault("warnings", [])
        if not any("FIXTURE / REPLAY" in warning for warning in warnings):
            warnings.append("FIXTURE / REPLAY - Synthetic data; never live production data.")
        exposure = result.get("exposure", {})
        if "opex_rolloff" not in exposure:
            from exposure import build_opex_rolloff

            exposure["opex_rolloff"] = build_opex_rolloff(
                exposure.get("per_expiration", []),
                exposure.get("total_gex_usd_per_pct") or 0.0,
                exposure.get("dealer_position_model", "unsigned_absolute_gamma"),
            )
        result.setdefault("options_intelligence", unavailable_demo_options_envelope(result))
        if dte_scope is not None:
            raise ValueError("DTE scope requires a raw contract chain; demo fixture has no contracts")
        if symbol.upper() == "SPX-CLOSED-DEMO":
            result = closed_demo_result(result)
    else:
        from main import run_live  # 延遲 import,啟動快

        live_kwargs: dict = {
            "source": source,
            "dealer_position_model": dealer_model,
            "trade_provider": trade_provider,
        }
        if dte_scope is not None:
            live_kwargs["dte_scope"] = dte_scope
        result = run_live(symbol, **live_kwargs)
    from calibration import attach_post_close_review

    result = attach_post_close_review(result, CALIBRATION_DIR)
    # A stale/settled snapshot must not make the dashboard claim that the
    # exchange is closed now.
    attach_current_session(result)
    if source != "demo":
        if not save_latest_intraday_model(result, source, dealer_model):
            result = attach_latest_intraday_model(result, source, dealer_model)

    if source not in {"demo", "cboe"}:
        save_disk_cache(result, symbol, source, dealer_model, trade_provider, dte_scope=dte_scope)
    return result
