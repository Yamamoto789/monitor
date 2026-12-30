"""Separate the public model estimate from the local, in-memory quote analysis."""

from datetime import datetime, timezone

from data_quality import assess_data_quality
from data_sources import cboe
from exposure import compute_exposure, load_exposure_params
from normalize import normalize_options_chain


def analyze_csv(body: bytes, dealer: str | None = None) -> dict:
    from main import load_intraday_params

    params = load_exposure_params()
    if dealer:
        if dealer not in params["dealer_position_models"] or dealer == "user_supplied_sign":
            raise ValueError("CSV does not supply dealer positions. Select a supported scenario.")
        params["dealer_position_model"] = dealer
    raw = cboe.from_csv(body)
    normalized = normalize_options_chain(raw)
    quality = assess_data_quality(
        normalized, "cboe", load_intraday_params()["data_quality"], evaluated_at=datetime.now(timezone.utc)
    )
    exposure = compute_exposure(normalized, params)
    if exposure.get("total_gex_usd_per_pct") is None:
        raise ValueError("沒有具備有效買賣價、IV 和正未平倉量的合約。")
    return {
        "symbol": "SPX",
        "underlying_price": raw["underlying_price"],
        "timestamp": raw["timestamp"],
        "provenance": {
            "source": "cboe",
            "source_metadata": raw["source_metadata"],
            "analysis_mode": "snapshot",
        },
        "data_quality": quality,
        "exposure": {
            key: exposure[key]
            for key in (
                "dealer_position_model",
                "total_gex_usd_per_pct",
                "dealer_gamma_risk",
                "gex_scenario_curve",
                "coverage",
            )
        },
    }


def handle_estimate(query: dict, params: dict) -> dict:
    from concurrent.futures import ThreadPoolExecutor
    from http.client import HTTPException

    from data_sources import occ, spx_surface
    from market_calendar import last_completed_us_session
    from mechanical.archive import archived_row
    from spx_estimate import estimate

    from .runtime import option_cache

    if query.get("symbol", "SPX").upper() != "SPX":
        raise ValueError("Only SPX is supported")

    def load() -> dict:
        with ThreadPoolExecutor(max_workers=2) as workers:
            grid = workers.submit(spx_surface.fetch_surface)
            archived = False
            try:
                oi = occ.fetch_series()
                received = datetime.now(timezone.utc).isoformat()
            except (OSError, HTTPException, ValueError):
                now = datetime.now(timezone.utc)
                row = archived_row("occ_oi", last_completed_us_session(now), now)
                if not row:
                    raise
                oi, received, archived = row["data"], row["fetched_at"], True
            try:
                payload = grid.result()
                now = datetime.now(timezone.utc)
                surface = spx_surface.Surface(payload, now)
            except (OSError, HTTPException, ValueError, OverflowError):
                now = datetime.now(timezone.utc)
                surface = None
        result = estimate(surface, oi, now)
        result.update(oi_received_at=received, oi_archived=archived)
        return result

    report = dict(option_cache.get(("spx-surface-gex", last_completed_us_session()), 900, load))
    expiries = report.pop("by_expiry")
    report["expirations"] = sorted(expiries)
    if "expiration" in query:
        selected = query["expiration"]
        if selected not in expiries:
            raise ValueError("Expiration not present in the OCC report")
        report.update(
            expiration=selected, series=sorted(expiries[selected], key=lambda r: (r["strike"], r["root"]))
        )
    return report
