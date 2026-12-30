"""Price momentum endpoints and on-demand option overlays."""

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed

from .flow import handle_mechanical_flow
from .option_routes import handle_options_v1, options_section
from .runtime import option_cache


def _momentum_payload(query: dict, params: dict) -> dict:
    from cross_strategy import (
        build_momentum_cross_strategy_contract,
        momentum_event_from_contract,
    )

    mechanical = handle_mechanical_flow(
        {"symbol": "SPX", **({"refresh": query["refresh"]} if query.get("refresh") else {})}, params
    )
    rotation = mechanical.get("momentum_rotation") or {}
    symbol = query.get("symbol", "").upper()
    if symbol:
        price = rotation.get("securities", {}).get(symbol) or {}
        forward = options_section(query, params, "forward_options").get("forward_options")
        contract = build_momentum_cross_strategy_contract(
            underlying=symbol,
            sector=price.get("sector"),
            as_of=rotation.get("as_of"),
            price_momentum=price,
            forward_options=forward,
            leadership=(forward or {}).get("price_options_matrix"),
            breadth=rotation.get("rotation_summary"),
        )
        contract["agent_event"] = momentum_event_from_contract(contract)
        return contract
    return {"schema_version": "momentum/3.0", **rotation}


def _momentum_forward_row(symbol: str, source: str, params: dict) -> dict:
    query = {"symbol": symbol, "source": source}
    intelligence = handle_options_v1(query, params)["options_intelligence"]
    forward = intelligence.get("forward_options") or {}
    event = (intelligence.get("momentum_cross_strategy") or {}).get("agent_event") or {}
    diagnostics = forward.get("diagnostics") or {}
    return {
        "symbol": symbol,
        "price_regime": (forward.get("price_options_matrix") or {}).get("price_regime"),
        "forward_options_regime": forward.get("regime", "UNAVAILABLE"),
        "leadership_regime": (forward.get("price_options_matrix") or {}).get("state", "UNAVAILABLE"),
        "coverage": diagnostics.get("coverage"),
        "status": forward.get("status", "UNAVAILABLE"),
        "provider": diagnostics.get("provider"),
        "data_mode": forward.get("data_mode"),
        "forward_options": forward,
        "agent_event": event if event.get("underlying") == symbol else None,
    }


def _momentum_forward_batch(rotation: dict, query: dict, params: dict) -> dict:
    securities = rotation.get("securities") or {}
    symbols = sorted(str(symbol).upper() for symbol in securities)
    source = query.get("source", "cboe")
    as_of = rotation.get("as_of")
    key = ("momentum-forward-batch", as_of, tuple(symbols), source)
    return option_cache.get(
        key, 300, lambda: _load_forward_options(symbols, securities, source, as_of, params)
    )


def _load_forward_options(
    symbols: Sequence[str], securities: dict, source: str, as_of: str | None, params: dict
) -> dict:
    output = {}
    maximum_workers = min(4, max(len(symbols), 1))
    with ThreadPoolExecutor(max_workers=maximum_workers, thread_name_prefix="momentum-forward") as executor:
        futures = {
            executor.submit(_momentum_forward_row, symbol, source, params): symbol for symbol in symbols
        }
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                output[symbol] = future.result()
            except Exception as exc:
                output[symbol] = {
                    "symbol": symbol,
                    "price_regime": securities[symbol].get("lifecycle"),
                    "forward_options_regime": "UNAVAILABLE",
                    "leadership_regime": "UNAVAILABLE",
                    "coverage": 0.0,
                    "status": "PROVIDER_REQUIRED",
                    "provider": source,
                    "data_mode": "UNAVAILABLE",
                    "reason": str(exc),
                    "forward_options": {"status": "UNAVAILABLE", "regime": "UNAVAILABLE"},
                }
    payload = {
        "schema_version": "momentum-forward-options/1.0",
        "as_of": as_of,
        "source": source,
        "cache_ttl_seconds": 300,
        "bounded_concurrency": maximum_workers,
        "symbols": output,
    }
    return payload


def handle_momentum_v1(query: dict, params: dict) -> dict:
    return _momentum_payload(query, params)


def handle_momentum_forward(query: dict, params: dict) -> dict:
    if query.get("symbol"):
        return options_section(query, params, "forward_options")
    mechanical = handle_mechanical_flow({"symbol": "SPX"}, params)
    return _momentum_forward_batch(mechanical.get("momentum_rotation") or {}, query, params)


def handle_momentum_leadership(query: dict, params: dict) -> dict:
    payload = _momentum_payload({}, params)
    return {
        "schema_version": payload.get("schema_version"),
        "as_of": payload.get("as_of"),
        "leadership": payload.get("rotation_summary"),
        "semiconductors": payload.get("semiconductor_rotation", []),
    }


def handle_momentum_sectors(query: dict, params: dict) -> dict:
    payload = _momentum_payload({}, params)
    return {
        "schema_version": payload.get("schema_version"),
        "as_of": payload.get("as_of"),
        "sectors": payload.get("sector_rotation", []),
    }


def handle_momentum_events(query: dict, params: dict) -> dict:
    payload = _momentum_payload({}, params)
    events = [
        {"symbol": symbol, "event": row.get("agent_event"), "lifecycle": row.get("lifecycle")}
        for symbol, row in payload.get("securities", {}).items()
        if row.get("agent_event")
    ]
    return {"schema_version": payload.get("schema_version"), "as_of": payload.get("as_of"), "events": events}


def handle_market_structure_evidence(query: dict, params: dict) -> dict:
    options = handle_options_v1(query, params)["options_intelligence"]
    from cross_strategy import build_cross_strategy_evidence

    try:
        momentum = _momentum_payload(
            {"symbol": query["symbol"], "source": query.get("source", "cboe")}, params
        )
    except Exception as exc:
        momentum = {"price_momentum": {}, "warning": str(exc)}
    evidence = build_cross_strategy_evidence(
        momentum=momentum.get("price_momentum"),
        forward_options=options.get("forward_options"),
        incremental_flow=options.get("premium_flow"),
        dealer=options.get("positioning", {}).get("oi_gex"),
        breadth=momentum.get("leadership"),
    )
    return {
        "schema_version": "market-structure-evidence/1.0",
        "symbol": query["symbol"].upper(),
        "evidence": evidence,
    }
