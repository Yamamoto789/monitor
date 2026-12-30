"""Orchestrate public and user-supplied positioning observations."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from pathlib import Path

from positioning import build_positioning_context


ROOT_DIR = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT_DIR / "config"


def load_positioning_config() -> tuple[dict, dict]:
    sources = json.loads((CONFIG_DIR / "positioning_sources.json").read_text(encoding="utf-8"))
    params = json.loads((CONFIG_DIR / "positioning_params.json").read_text(encoding="utf-8"))
    return sources, params


def _default_fetchers() -> dict:
    from data_sources.cftc_tff import fetch_us_equity_aggregate_observations as fetch_cftc
    from data_sources.finra_margin import fetch_observations as fetch_finra
    from data_sources.kimpremium import fetch_observations as fetch_kimpremium
    return {
        "cftc_tff": fetch_cftc,
        "finra_margin": fetch_finra,
        "kimpremium_public_api": fetch_kimpremium,
    }


def _source_status(source_id: str, catalog: dict) -> dict:
    metadata = deepcopy(catalog.get(source_id, {}))
    metadata["source_id"] = source_id
    metadata["runtime_status"] = (
        "awaiting_user_or_licensed_data"
        if metadata.get("implementation_status") != "implemented"
        else "not_fetched"
    )
    return metadata


def build_market_positioning(
    market: str,
    symbol: str | None = None,
    *,
    csv_path: str | Path | None = None,
    market_cap_usd: float | None = None,
    fetch_public: bool = True,
    fetchers: dict | None = None,
) -> dict:
    market = market.upper()
    symbol = symbol.upper() if symbol else None
    source_config, params = load_positioning_config()
    profile = params["market_profiles"].get(market)
    if profile is None:
        raise ValueError(
            f"未知 positioning market: {market}; 支援 {', '.join(sorted(params['market_profiles']))}"
        )
    catalog = source_config["sources"]
    statuses = [_source_status(source_id, catalog) for source_id in profile]
    status_by_id = {item["source_id"]: item for item in statuses}
    observations = []

    if csv_path:
        from data_sources.positioning_csv import load_positioning_csv
        csv_observations = load_positioning_csv(csv_path)
        observations.extend(csv_observations)
        for observation in csv_observations:
            source_id = observation["source_id"]
            if source_id not in status_by_id:
                status = {
                    "source_id": source_id,
                    "name": "User-supplied positioning CSV",
                    "access": "user_supplied",
                    "implementation_status": "csv_adapter_ready",
                    "runtime_status": "available",
                    "limitations": ["內容與授權由提供資料的使用者負責核對。"],
                }
                statuses.append(status)
                status_by_id[source_id] = status
            else:
                status_by_id[source_id]["runtime_status"] = "available"
                status_by_id[source_id]["runtime_note"] = "loaded_from_user_csv"

    if fetch_public:
        active_fetchers = fetchers or _default_fetchers()
        jobs = {}
        if "cftc_tff" in status_by_id:
            # Default US fetcher is an index-basket aggregate and intentionally
            # ignores a requested single-stock symbol. Injected legacy fetchers
            # retain their symbol argument for backward-compatible tests/users.
            jobs["cftc_tff"] = (
                (lambda: active_fetchers["cftc_tff"](symbol))
                if fetchers is not None else (lambda: active_fetchers["cftc_tff"]())
            )
        if "finra_margin" in status_by_id:
            jobs["finra_margin"] = lambda: active_fetchers["finra_margin"](market_cap_usd)
        if "kimpremium_public_api" in status_by_id:
            jobs["kimpremium_public_api"] = lambda: active_fetchers["kimpremium_public_api"]()
        with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
            pending = {pool.submit(func): source_id for source_id, func in jobs.items()}
            for future in as_completed(pending):
                source_id = pending[future]
                try:
                    observations.extend(future.result())
                    status_by_id[source_id]["runtime_status"] = "available"
                    if source_id == "cftc_tff":
                        status_by_id[source_id]["runtime_note"] = (
                            "US equity-index basket context; not single-stock positioning"
                        )
                except Exception as exc:
                    status_by_id[source_id]["runtime_status"] = "unavailable"
                    status_by_id[source_id]["runtime_error"] = str(exc)
    else:
        for status in statuses:
            if status.get("implementation_status") == "implemented" \
                    and status.get("runtime_status") == "not_fetched":
                status["runtime_status"] = "skipped"
                status["runtime_note"] = "fetch_public=false"

    context = build_positioning_context(
        market,
        symbol,
        observations,
        statuses,
        minimum_history=params.get("minimum_history", 5),
        unwind_thresholds=params.get("unwind_state_thresholds"),
    )
    context["source_catalog_version"] = source_config["schema_version"]
    context["source_catalog_reviewed_at"] = source_config["reviewed_at"]
    return context
