"""Assemble independent market data into a Monitor snapshot."""

from collections.abc import Callable
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from cross_strategy import build_cross_strategy_evidence
from data_sources.mechanical_flow_prices import fetch_daily
from market_types import DailyBar
from mechanical import CONFIG_DIR, load_parameters
from mechanical.leverage import assess_freshness, calculate_leverage_layers
from mechanical.liquidity import current_liquidity, liquidity_series
from mechanical.metrics import percentile
from mechanical.price import (
    calculate_cta,
    calculate_momentum,
    calculate_price_deleveraging,
    cta_series,
)
from mechanical.quality import confidence_report, data_quality_report
from mechanical.scoring import build_current_mechanical_state, build_scenarios
from mechanical.validation import build_historical_validation
from momentum_rotation import (
    build_rotation_engine,
    momentum_coverage,
    momentum_transition_event,
)


def _load_leveraged_etf(dataset_loader: Callable[[], dict] | None = None) -> dict:
    """Use the same observation store and selection rules as the leverage API."""
    from letf.responses import leveraged_etf_view

    if dataset_loader is None:
        from leverage_api import load_leverage_dataset

        dataset_loader = load_leverage_dataset
    view = leveraged_etf_view(dataset_loader())
    if not view.get("methodology"):
        # Older saved datasets can omit the formulae used by the methodology drawer.
        from letf.methodology import methodology

        view = {**view, "methodology": methodology()}
    return view


def _fetch_many(symbols: list[str]) -> tuple[dict[str, list[DailyBar]], list[str]]:
    histories, warnings = {}, []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(fetch_daily, symbol): symbol for symbol in symbols}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                histories[symbol] = future.result()
            except Exception as exc:
                warnings.append(f"{symbol}: {exc}")
    return histories, warnings


def _universes() -> tuple[dict, dict, set[str]]:
    configured = json.loads((CONFIG_DIR / "mechanical_flow_universes.json").read_text(encoding="utf-8"))
    rotation_universe = json.loads(
        (CONFIG_DIR / "momentum_rotation_universes.json").read_text(encoding="utf-8")
    )
    universes = {
        name: {**definition, "effective_date": configured["effective_date"], "source": configured["source"]}
        for name, definition in configured.items()
        if isinstance(definition, dict)
    }
    rotation_eligible = {
        *(ticker for sector in rotation_universe["sectors"] for ticker in sector["tickers"]),
        *(row["ticker"] for row in rotation_universe["semiconductor_classifications"]),
    }
    return universes, rotation_universe, rotation_eligible


def _market_data(
    universes: dict, rotation_universe: dict, rotation_eligible: set[str]
) -> tuple[
    list[DailyBar],
    dict[str, list[DailyBar]],
    dict[str, list[DailyBar]],
    dict[str, dict[str, float]],
    list[str],
]:
    rotation_symbols = {
        rotation_universe["market_benchmark"],
        "SOXX",
        *rotation_eligible,
        *(sector["benchmark"] for sector in rotation_universe["sectors"]),
    }
    stock_symbols = sorted(
        {ticker for universe in universes.values() for ticker in universe["tickers"]} | rotation_symbols
    )
    asset_symbols = ["SPY", "SPHB", "SPLV", "SOXX", "QQQ", "IWM", "VIX"]
    fetched, warnings = _fetch_many(sorted(set(stock_symbols) | set(asset_symbols) | {"SPX"}))
    stocks = {symbol: fetched[symbol] for symbol in stock_symbols if symbol in fetched}
    assets = {symbol: fetched[symbol] for symbol in asset_symbols if symbol in fetched}
    spx = fetched.get("SPX")
    if not spx:
        raise RuntimeError(next((reason for reason in warnings if reason.startswith("SPX:")), "Missing SPX"))
    required = [name for name in asset_symbols if name not in assets]
    if required:
        raise RuntimeError("Required public market series unavailable: " + ", ".join(required))
    matrix = {symbol: {row["date"]: row["close"] for row in rows} for symbol, rows in stocks.items()}
    return spx, assets, stocks, matrix, warnings


def _momentum_by_universe(
    universes: dict, matrix: dict[str, dict[str, float]], params: dict, reference: list[DailyBar]
) -> tuple[dict, dict | None, dict]:
    momentum: dict[str, dict | None] = {}
    momentum_errors = {}
    required = {bar["date"] for bar in reference[-(int(params["lookback"]) + 2) :]}
    for name, universe in universes.items():
        selected = {
            ticker: matrix[ticker]
            for ticker in universe["tickers"]
            if ticker in matrix and required.issubset(matrix[ticker])
        }
        excluded = sorted(set(universe["tickers"]) - selected.keys())
        try:
            if len(selected) < 5:
                raise ValueError(f"only {len(selected)} members returned usable history")
            result = calculate_momentum(selected, params, universe)
            result["universe"].update(
                used=len(selected), configured=len(universe["tickers"]), excluded=excluded
            )
            momentum[name] = result
            if excluded:
                momentum_errors[name] = "Incomplete benchmark history: " + ", ".join(excluded)
        except (ValueError, ArithmeticError) as exc:
            momentum[name] = None
            momentum_errors[name] = str(exc)
    combined = max((row for row in momentum.values() if row), key=lambda row: row["score"], default=None)
    return momentum, combined, momentum_errors


def _rotation(
    stocks: dict[str, list[DailyBar]],
    assets: dict[str, list[DailyBar]],
    rotation_universe: dict,
    lifecycle: dict,
    warnings: list[str],
) -> dict:
    rotation_histories = {
        symbol: {row["date"]: {"close": row["close"], "volume": row.get("volume", 0)} for row in rows}
        for symbol, rows in {**stocks, **assets}.items()
    }
    try:
        return build_rotation_engine(rotation_histories, rotation_universe, lifecycle)
    except Exception as exc:
        warnings.append(f"momentum rotation: {exc}")
        return {"status": "UNAVAILABLE", "reason": str(exc)}


def _current_cta(spx: list[DailyBar], prices: list[float], params: dict) -> tuple[dict, dict[str, float]]:
    cta = calculate_cta(prices, params)
    cta_scores = cta_series(spx, params)
    cta.update(
        {
            "historical_percentile": percentile(
                cta["sell_pressure_score"], list(cta_scores.values())[-2520:]
            ),
            "history_sessions": len(cta_scores),
            "direction": "SELLING"
            if cta["sell_pressure_score"] > 55
            else "BUYING"
            if cta["sell_pressure_score"] < 45
            else "STABLE",
        }
    )
    return cta, cta_scores


def build_mechanical_flow_snapshot(
    leverage: dict | None = None,
    previous_snapshot: dict | None = None,
    *,
    dataset_loader: Callable[[], dict] | None = None,
) -> dict:
    params = load_parameters()
    universes, rotation_universe, rotation_eligible = _universes()
    spx, assets, stocks, matrix, warnings = _market_data(universes, rotation_universe, rotation_eligible)
    momentum, combined, momentum_errors = _momentum_by_universe(
        universes, matrix, params["momentum"], assets["SPY"]
    )
    rotation = _rotation(stocks, assets, rotation_universe, params["momentum"]["lifecycle"], warnings)
    prices = [row["close"] for row in spx]
    cta, cta_scores = _current_cta(spx, prices, params["cta"])
    price_deleveraging = calculate_price_deleveraging(spx, assets, matrix)
    daily_liquidity = liquidity_series(assets["SPY"])
    liquidity = current_liquidity(daily_liquidity, assets["SPY"][-1]["date"])
    if liquidity["score"] is None:
        warnings.append(liquidity["reason"])
    try:
        etf = _load_leveraged_etf(dataset_loader)
    except Exception as exc:
        warnings.append(f"Leveraged ETF: {exc}")
        etf = {"status": "UNAVAILABLE", "reason": str(exc)}
    leverage_layers = calculate_leverage_layers(leverage, etf, price_deleveraging, params.get("freshness"))
    current_state = build_current_mechanical_state(
        cta, etf, liquidity, combined, leverage_layers, rotation, weights=params["composite_weights"]
    )
    backtest = build_historical_validation(
        spx, assets["SPY"], params["cta"], leverage, cta_scores=cta_scores, liquidity=daily_liquidity
    )
    as_of = min(spx[-1]["date"], assets["SPY"][-1]["date"])
    price_freshness = assess_freshness(as_of, params["freshness"]["daily_prices"])
    if price_freshness["stale"]:
        rotation = {"status": "UNAVAILABLE", "reason": "Stale price history"}
        warnings.append("Daily prices stale or invalid. Current risk and transition alerts withheld.")
        current_state["score"] = None
        current_state["state"] = "UNAVAILABLE"
    else:
        previous = ((previous_snapshot or {}).get("momentum_rotation") or {}).get("securities", {})
        for symbol, row in (rotation.get("securities") or {}).items():
            prior = previous.get(symbol)
            if prior and prior.get("as_of", "") < row["as_of"]:
                transition = momentum_transition_event(row, prior)
                if transition.get("event"):
                    row["agent_event"] = transition
    provider_freshness = leverage_layers["leverage_stock"]["freshness"]
    for name, detail in provider_freshness.items():
        if detail["stale"]:
            warnings.append(f"{name}: {detail['status']}")
    warnings.extend((leverage or {}).get("provider_errors") or [])
    rotation_coverage = momentum_coverage(rotation_eligible, set(rotation.get("securities") or {}))
    scenarios = build_scenarios(prices, params["cta"], etf, leverage_layers, current_state)
    cross_strategy = build_cross_strategy_evidence(
        momentum=combined,
        cta={"state": cta.get("direction")},
        breadth=rotation.get("rotation_summary"),
        mechanical=current_state,
        previous=(previous_snapshot or {}).get("cross_strategy_evidence"),
        raw_deleverage_progress=(leverage_layers.get("leverage_stock") or {}).get("score"),
    )
    status = "DEGRADED" if warnings or momentum_errors else "AVAILABLE"
    return {
        "schema_version": "mechanical-flow/2.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": as_of,
        "daily_price_sources": {
            symbol: {"as_of": bars[-1]["date"], "source": bars[-1].get("source")}
            for symbol, bars in {"SPX": spx, **assets}.items()
        },
        "status": status,
        "cta": cta,
        "cta_scenarios": [row["cta"] for row in scenarios],
        "scenarios": scenarios,
        "current_mechanical_state": current_state,
        "conditional_amplification": [row for row in scenarios if row["scenario_pct"] != 0],
        "historical_validation": backtest,
        "momentum": momentum,
        "momentum_combined": combined,
        "momentum_rotation": rotation,
        "momentum_errors": momentum_errors,
        "price_deleveraging": price_deleveraging,
        "liquidity": liquidity,
        "leveraged_etf": etf,
        "leverage_layers": leverage_layers,
        "cross_strategy_evidence": cross_strategy if current_state["score"] is not None else {},
        "weights": {"deleveraging": params["deleveraging_weights"], "composite": params["composite_weights"]},
        "confidence": confidence_report(price_freshness, provider_freshness, combined, etf),
        "data_quality": data_quality_report(
            status,
            spx[-1]["date"],
            price_freshness,
            leverage_layers,
            etf,
            rotation,
            rotation_coverage,
            params["freshness"]["options"],
            price_source=spx[-1].get("source", "SPX daily prices"),
        ),
        "warnings": warnings,
        "limitations": [
            "CTA output is a transparent price proxy, not proprietary CTA positions or dollar flow.",
            "Momentum universes are versioned static research cohorts, not reconstructed index membership.",
            "Liquidity uses SPY daily bars, not institutional order-book depth.",
            "FINRA and CFTC retain native as-of and conservative publication dates; stale inputs must be down-weighted by consumers.",
            "No arbitrary calibration factor is applied before a point-in-time backtest exists.",
        ],
    }
