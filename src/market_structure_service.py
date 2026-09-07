"""Partial-failure orchestration for market-structure APIs."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from market_structure import (
    AVAILABLE_STATUSES,
    STALE_THRESHOLDS,
    LeverageChannelResult,
    bivariate_beta,
    channel_normalization_progress,
    cta_momentum_signal,
    coverage_assessment,
    estimated_rebalance_notional,
    generate_narrative,
    percentile_and_zscore,
    risk_parity_implied_leverage,
    parse_as_of,
    stale_days,
)


US_CHANNELS = [
    ("us_margin", "FINRA margin accounts", "Retail / customer margin", "margin_accounts", "FINRA", "public"),
    ("us_cftc_equity_futures", "CFTC equity-index futures aggregate", "Asset Managers / Leveraged Funds", "futures", "CFTC", "public"),
    ("us_leveraged_etfs", "US leveraged equity ETFs", "Leveraged ETF investors", "leveraged_etfs", "Issuer / licensed ETF data", "unavailable"),
    ("us_occ_retail_options", "OCC <10-lot opening-call imbalance", "Retail", "options", "OCC licensed granular data", "proprietary"),
    ("us_cta", "CTA / trend following", "CTA", "mechanical_rebalancing", "Market-price model", "proxy"),
    ("us_risk_parity", "Risk parity", "Risk Parity", "fund_leverage", "Licensed fund returns", "proprietary"),
    ("us_balanced_funds", "Balanced mutual funds", "Balanced Funds", "fund_flows", "Licensed fund returns", "proprietary"),
    ("us_fund_flows", "Mutual fund and ETF flows", "Long-only / Retail", "fund_flows", "ICI / Lipper", "proprietary"),
    ("us_short_interest", "Short interest and crowding", "Equity L/S", "short_interest", "FINRA / S3", "proprietary"),
    ("us_long_term_ledger", "Long-term equity demand / supply", "Pension / Insurance / SWF", "demand_supply", "FoF / issuance datasets", "unavailable"),
]

KR_CHANNELS = [
    ("kr_margin", "Korea retail margin stock", "Retail", "margin_accounts", "KimPremium public API", "public"),
    ("kr_leveraged_etfs", "Korea leveraged ETF stock and flow", "Leveraged ETF investors", "leveraged_etfs", "KimPremium public API", "public"),
    ("kr_stress_events", "Korea forced-liquidation stress", "Retail", "forced_selling", "KimPremium public API", "public"),
    ("kr_capacity", "Korea broker and deposit capacity", "Retail / Brokers", "capacity", "KimPremium public API", "public"),
    ("kr_single_stock_futures", "Korean single-stock futures OI", "Foreign / Hedge Funds", "single_stock_futures", "KRX / KOSCOM", "unavailable"),
    ("kr_vkospi_vix", "VKOSPI / VIX confirmation", "Market", "volatility_confirmation", "KRX / Cboe", "unavailable"),
    ("kr_prime_book", "JPM Prime L/S book", "Equity L/S", "prime_brokerage", "JPM Prime Brokerage", "proprietary"),
    ("kr_hf_public_proxy", "Public hedge-fund / factor unwind proxy", "Equity L/S", "factor_unwind", "User-supplied factor series", "unavailable"),
    ("kr_foreign_flows", "Korea foreign cash and futures flows", "Foreign Investors", "fund_flows", "KRX / KOSCOM", "unavailable"),
    ("kr_breadth", "Korea breadth and concentration", "Market", "market_structure", "KRX constituents", "unavailable"),
    ("kr_fundamentals", "Korea fundamentals and valuation", "Long-only", "confirmation", "Consensus / market data", "proprietary"),
]


INDEX_SYMBOLS = {"SPX", "SPY", "ES", "NDX", "QQQ", "NQ", "DJIA", "DIA", "YM"}

CHANNEL_SEMANTICS = {
    "us_margin": ("leverage_stock", "more_leverage"),
    "us_cftc_equity_futures": ("two_sided_positioning", "two_sided"),
    "us_leveraged_etfs": ("leverage_stock", "more_leverage"),
    "us_occ_retail_options": ("capital_flow", "more_call_demand"),
    "us_cta": ("two_sided_positioning", "directional"),
    "us_risk_parity": ("leverage_stock", "more_leverage"),
    "us_balanced_funds": ("two_sided_positioning", "higher_equity_beta"),
    "us_fund_flows": ("capital_flow", "more_inflow"),
    "us_short_interest": ("leverage_stock", "more_short_crowding"),
    "us_long_term_ledger": ("capital_flow", "more_net_demand"),
    "kr_margin": ("leverage_stock", "more_leverage"),
    "kr_leveraged_etfs": ("capital_flow", "more_leverage"),
    "kr_stress_events": ("forced_deleveraging", "more_forced_deleveraging_pressure"),
    "kr_capacity": ("capacity", "capacity_improves"),
    "kr_vkospi_vix": ("stress_confirmation", "stress_worsens"),
    "kr_single_stock_futures": ("leverage_stock", "more_open_interest"),
    "kr_hf_public_proxy": ("two_sided_positioning", "context_dependent"),
    "kr_foreign_flows": ("capital_flow", "more_inflow"),
    "kr_breadth": ("stress_confirmation", "broader_participation"),
    "kr_fundamentals": ("stress_confirmation", "fundamentals_improve"),
}

REPORT_EVIDENCE = {
    "us_margin": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figures 9-10",
                   "use": "net debit formula and market-cap normalization context"}],
    "us_cftc_equity_futures": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figure 10",
                                "use": "AM + leveraged-fund net/OI z-score and beta mapping"}],
    "us_leveraged_etfs": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figures 3-6",
                            "use": "AUM, market-cap intensity, capital flow and rebalancing separation"}],
    "us_occ_retail_options": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figure 8",
                               "use": "<10-contract opening call buys minus opening sells"}],
    "us_cta": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figure 11",
                "use": "five-index short/long momentum composite"}],
    "us_risk_parity": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figures 7 and 12",
                        "use": "implied leverage and 42-day bivariate beta"}],
    "kr_leveraged_etfs": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figures 12-15",
                            "use": "ETF AUM/flows, VKOSPI/VIX and SSF monitoring sequence"}],
    "kr_margin": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figures 18-19",
                    "use": "margin stock and margin/market-cap capacity"}],
    "kr_stress_events": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, pp.1, 6",
                           "use": "deleveraging stress and retail buffer context"}],
    "kr_capacity": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, p.1",
                      "use": "cash, gains and assets as margin-call buffers"}],
    "kr_single_stock_futures": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figure 15",
                                  "use": "single-stock futures open-interest confirmation"}],
    "kr_vkospi_vix": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figures 13-14",
                        "use": "Korea-specific volatility stress confirmation"}],
    "kr_foreign_flows": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figures 20-22",
                            "use": "foreign cash/futures flows and concentration"}],
}

ROOT_DIR = Path(__file__).resolve().parents[1]


def _base(spec, market, symbol, status, methodology, frequency="unknown", **kwargs):
    channel_id, name, participant, transmission, source, source_type = spec
    change_semantics, higher_means = CHANNEL_SEMANTICS.get(channel_id, ("stock", "context_dependent"))
    kwargs.setdefault("evidence", REPORT_EVIDENCE.get(channel_id, []))
    return LeverageChannelResult(
        market=market, symbol=symbol, channel_id=channel_id, channel_name=name,
        participant=participant, transmission_channel=transmission, status=status,
        source_name=source, source_type=source_type, methodology_type=methodology,
        frequency=frequency, change_semantics=change_semantics, higher_means=higher_means,
        **kwargs,
    ).to_dict()


def _placeholder(spec, market, symbol):
    source_type = spec[5]
    if source_type == "proprietary":
        status = "proprietary_unavailable"
    elif spec[0] == "us_cta":
        status = "public_unavailable"
    else:
        status = "public_unavailable"
    return _base(
        spec, market, symbol, status, "interface_only", confidence="none",
        coverage_notes=["provider contract is registered but no validated production series is configured"],
        limitations=["No value is emitted; zero is not used as an unavailable placeholder."],
    )


def _mechanical_snapshot_channels(snapshot: dict, specs: list[tuple], symbol: str) -> dict:
    """Project validated mechanical-flow observations into the participant matrix."""
    by_id = {spec[0]: spec for spec in specs}
    replacements = {}
    cta = snapshot.get("cta") or {}
    if cta.get("aggregate_signal") is not None:
        percentile = cta.get("historical_percentile")
        if percentile is not None:
            percentile = percentile / 100
        replacements["us_cta"] = _base(
            by_id["us_cta"], "US_EQUITY", symbol, "proxy",
            "public_price_cta_proxy", "daily",
            as_of=snapshot.get("as_of"), fetched_at=snapshot.get("generated_at"),
            current_value=cta.get("aggregate_signal"), percentile=percentile,
            unit="normalized_signal", confidence="medium",
            derived_metrics={
                "sell_pressure_score": cta.get("sell_pressure_score"),
                "direction": cta.get("direction"), "state": cta.get("state"),
                "horizons": cta.get("horizons"),
                "history_sessions": cta.get("history_sessions"),
                "formula": "weighted 21/63/252-day volatility-normalized time-series momentum",
            },
            coverage_notes=["Reused from the validated mechanical-flow last-success snapshot."],
            limitations=["Public price proxy; not observed CTA holdings or prime-book notional."],
        )
    etf = snapshot.get("leveraged_etf") or {}
    if etf.get("status") == "AVAILABLE" and etf.get("aum_usd") is not None:
        percentile = etf.get("rebalance_pressure_percentile")
        if percentile is not None:
            percentile = percentile / 100
        current_rebalance = etf.get("current_day_estimated_rebalance") or {}
        etf_spec = (*by_id["us_leveraged_etfs"][:4],
                    "Direxion issuer holdings + public market prices", "public")
        replacements["us_leveraged_etfs"] = _base(
            etf_spec, "US_EQUITY", symbol, "live",
            "issuer_observed_aum_and_public_price_rebalance_model", "daily",
            as_of=etf.get("as_of"), fetched_at=snapshot.get("generated_at"),
            current_value=etf.get("aum_usd"), percentile=percentile,
            unit="USD_AUM", confidence="medium",
            derived_metrics={
                "gross_target_exposure_usd": etf.get("gross_leveraged_exposure_usd"),
                "capital_flow_1d_usd": etf.get("estimated_net_capital_flow_usd"),
                "capital_flow_status": "AVAILABLE" if etf.get("estimated_net_capital_flow_usd") is not None else "UNAVAILABLE_NO_PRIOR_OBSERVATION",
                "current_day_estimated_rebalance": current_rebalance,
                "funds": etf.get("funds") or [],
                "history_sessions": etf.get("history_sessions"),
                "formula": "issuer AUM and leverage; rebalance = L*AUM*(L-1)*underlying return",
            },
            coverage_notes=["Issuer observations and same-underlying public prices reused from the mechanical-flow snapshot."],
            limitations=(etf.get("limitations") or []) + [
                "Investor capital flow remains unavailable until a prior issuer observation exists."
            ],
        )
    return replacements


def _finra_channel(observations, spec, symbol):
    by_id = {item["metric_id"]: item for item in observations}
    net = by_id.get("finra.customer_net_debit_usd")
    if not net:
        raise ValueError("FINRA net debit observation missing")
    history = (net.get("history") or [])[-120:]
    current = net.get("value")
    percentile, zscore = percentile_and_zscore(current, history)
    previous = history[-1] if history else None
    progress = channel_normalization_progress(
        max(history + [current]) if history else None, current,
        sorted(history)[len(history) // 2] if history else None,
    )
    stale = None
    credit_parts = [
        net.get("components", {}).get("cash_free_credit_usd"),
        net.get("components", {}).get("margin_free_credit_usd"),
    ]
    observed_credit_parts = [value for value in credit_parts if value is not None]
    return _base(
        spec, "US_EQUITY", symbol, "delayed", "observed_public", "monthly",
        as_of=net.get("as_of"), current_value=current, previous_value=previous,
        change=current - previous if previous is not None else None,
        percentile=percentile, zscore=zscore,
        peak=progress.get("peak"), baseline=progress.get("baseline"),
        deleveraging_progress=progress.get("progress"), unit="USD",
        confidence="medium", stale_days=stale,
        derived_metrics={
            "margin_debit": net.get("components", {}).get("debit_balance_usd"),
            "cash_account_credit": net.get("components", {}).get("cash_free_credit_usd"),
            "margin_account_credit": net.get("components", {}).get("margin_free_credit_usd"),
            "total_free_credit": sum(observed_credit_parts) if observed_credit_parts else None,
            "total_free_credit_component_count": len(observed_credit_parts),
            "net_debit": current,
            "net_debit_to_sp500_market_cap": by_id.get("finra.customer_net_debit_to_market_cap", {}).get("value"),
            "net_debit_to_market_cap_status": "live" if "finra.customer_net_debit_to_market_cap" in by_id else "public_unavailable",
            "formula": "margin debit - cash account credit - margin account credit",
        },
        limitations=net.get("limitations", []) + [
            "Net debit / S&P 500 market cap remains unavailable unless a date-aligned, consistent market-cap series is supplied."
        ],
    )


def _cftc_channel(observations, spec, symbol):
    by_id = {item["metric_id"]: item for item in observations}
    combined = by_id.get("cftc.asset_manager_plus_leveraged_net_to_oi")
    if not combined:
        raise ValueError("CFTC aggregate observation missing")
    history = combined.get("history") or []
    current = combined.get("value")
    percentile = combined.get("historical_percentile")
    zscore = combined.get("zscore")
    if percentile is None or zscore is None:
        computed_percentile, computed_zscore = percentile_and_zscore(current, history)
        percentile = percentile if percentile is not None else computed_percentile
        zscore = zscore if zscore is not None else computed_zscore
    previous = history[-1] if history else None
    components = combined.get("components") or {}
    return _base(
        spec, "US_EQUITY", symbol, "proxy", "public_futures_positioning_proxy", "weekly",
        as_of=combined.get("as_of"), current_value=current, previous_value=previous,
        change=current - previous if current is not None and previous is not None else None,
        percentile=percentile, zscore=zscore,
        unit="ratio_of_open_interest", confidence="medium",
        derived_metrics={
            "asset_manager_net_to_oi": by_id.get("cftc.asset_manager_net_to_oi", {}).get("value"),
            "leveraged_funds_net_to_oi": by_id.get("cftc.leveraged_funds_net_to_oi", {}).get("value"),
            "combined_net_to_oi": combined.get("value"),
            "contracts": combined.get("contracts", []),
            "aggregate_zscore": zscore,
            "historical_percentile": percentile,
            "equity_ls_beta_proxy": combined.get("equity_ls_beta_proxy"),
            "gross_long_to_oi": components.get("gross_long_to_oi"),
            "gross_short_to_oi": components.get("gross_short_to_oi"),
            "spread_to_oi": components.get("spread_to_oi"),
            "open_interest": components.get("open_interest"),
            "history_observations": len(history),
        },
        coverage_notes=["Market-level context; never interpreted as single-stock CFTC positioning."],
        limitations=combined.get("limitations", []) + ["This is not JPM Prime Book leverage."],
    )


def _metric_points(payload: dict, metric: str, entity: str | None = None) -> list[tuple[str, float]]:
    points = [
        (row["as_of"], row["value"])
        for row in payload.get("rows", [])
        if row.get("metric") == metric and (entity is None or row.get("entity") == entity)
    ]
    return sorted(points)


def _aligned_metrics(payload: dict, metrics: list[str], entity: str = "aggregate") -> list[dict]:
    by_metric = {metric: dict(_metric_points(payload, metric, entity)) for metric in metrics}
    dates = set.intersection(*(set(values) for values in by_metric.values())) if by_metric else set()
    return [
        {"as_of": as_of, **{metric: by_metric[metric][as_of] for metric in metrics}}
        for as_of in sorted(dates)
    ]


def _configured_spec(spec: tuple, payload: dict) -> tuple:
    return (*spec[:4], payload.get("source_name") or "User-supplied market-structure CSV", "user_supplied")


def _series_channel(payload: dict, spec: tuple, market: str, symbol: str, metric: str,
                    *, status="live", methodology=None, derived_metrics=None,
                    extra_limitations=None) -> dict:
    points = _metric_points(payload, metric)
    if not points:
        raise ValueError(f"required metric {metric} is missing")
    values = [value for _, value in points]
    current, previous = values[-1], values[-2] if len(values) > 1 else None
    percentile, zscore = percentile_and_zscore(current, values[:-1])
    return _base(
        _configured_spec(spec, payload), market, symbol, status,
        methodology or payload.get("methodology_type") or "user_supplied_observed",
        payload.get("frequency") or "daily", as_of=points[-1][0],
        current_value=current, previous_value=previous,
        change=current - previous if previous is not None else None,
        percentile=percentile, zscore=zscore,
        unit=next((row.get("unit") for row in reversed(payload.get("rows", []))
                   if row.get("metric") == metric and row.get("unit")), None),
        confidence="medium", raw_series=[{"as_of": day, "value": value} for day, value in points[-520:]],
        derived_metrics=derived_metrics or {"metric": metric},
        coverage_notes=["Loaded from an explicitly configured licensed/user CSV."],
        limitations=(payload.get("limitations") or []) + (extra_limitations or []) +
                    ["The project validates schema and calculations; data licence and population remain the supplier's responsibility."],
    )


def _aggregate_series_channel(payload: dict, spec: tuple, market: str, symbol: str,
                              metric: str, **kwargs) -> dict:
    totals = {}
    matching = [row for row in payload.get("rows", []) if row.get("metric") == metric]
    for row in matching:
        totals[row["as_of"]] = totals.get(row["as_of"], 0.0) + row["value"]
    synthetic = {**payload, "rows": [
        {**matching[-1], "as_of": day, "value": value, "entity": "aggregate"}
        for day, value in sorted(totals.items())
    ] if matching else []}
    return _series_channel(synthetic, spec, market, symbol, metric, **kwargs)


def _cta_channel(payload: dict, spec: tuple, symbol: str) -> dict:
    entities = sorted({row["entity"] for row in payload.get("rows", []) if row["metric"] == "price"})
    if len(entities) < 5:
        raise ValueError("CTA requires price history for at least five independently named indices")
    sp_entities = [entity for entity in entities
                   if entity.upper().replace("&", "").replace(" ", "").replace("_", "")
                   in {"SP500", "SPX", "SANDP500"}]
    if len(sp_entities) != 1:
        raise ValueError("CTA requires exactly one S&P 500 entity (for example SP500 or SPX)")
    sp_entity = sp_entities[0]
    other_entities = [entity for entity in entities if entity != sp_entity]
    weights = {sp_entity: .5, **{entity: .5 / len(other_entities) for entity in other_entities}}
    price_maps = {entity: dict(_metric_points(payload, "price", entity)) for entity in entities}
    common_dates = sorted(set.intersection(*(set(values) for values in price_maps.values())))
    if len(common_dates) <= 315:
        raise ValueError("CTA requires more than 315 aligned positive daily prices")
    history = []
    for end in range(315, len(common_dates)):
        window_dates = common_dates[end - 315:end + 1]
        signals = [cta_momentum_signal([price_maps[entity][day] for day in window_dates]) for entity in entities]
        if any(item["status"] == "unavailable" for item in signals):
            continue
        history.append({
            "as_of": common_dates[end],
            "value": sum(weights[entity] * item["filtered_zscore"] for entity, item in zip(entities, signals)),
            "short_signal": sum(weights[entity] * item["short_signal"] for entity, item in zip(entities, signals)),
            "long_signal": sum(weights[entity] * item["long_signal"] for entity, item in zip(entities, signals)),
        })
    if not history:
        raise ValueError("CTA aligned history did not produce a valid signal")
    values = [item["value"] for item in history]
    current, previous = values[-1], values[-2] if len(values) > 1 else None
    percentile, zscore = percentile_and_zscore(current, values[:-1])
    state = "neutral" if abs(current) < .25 else ("long" if current > 0 else "short")
    return _base(
        _configured_spec(spec, payload), "US_EQUITY", symbol, "proxy",
        "configured_five_index_cta_model", payload.get("frequency") or "daily",
        as_of=history[-1]["as_of"], current_value=current, previous_value=previous,
        change=current - previous if previous is not None else None,
        percentile=percentile, zscore=zscore, unit="zscore", confidence="medium",
        raw_series=history[-260:], derived_metrics={
            "index_count": len(entities), "indices": entities,
            "index_weights": weights,
            "short_signal": history[-1]["short_signal"],
            "long_signal": history[-1]["long_signal"],
            "filtered_zscore": current, "directional_state": state,
            "estimated_pressure_direction": "buy" if state == "long" else ("sell" if state == "short" else "none"),
            "lookbacks": [84, 315], "formula": "50% S&P 500 + 50% equally across other configured indices; each index is 50% short-horizon + 50% long-horizon momentum",
        }, coverage_notes=["Configured point-in-time price histories; five-index minimum enforced."],
        limitations=(payload.get("limitations") or []) + ["Public price proxy, not a CTA prime-book position observation."],
    )


def _risk_parity_channel(payload: dict, spec: tuple, symbol: str) -> dict:
    metrics = ["fund_return", "benchmark_return", "equity_return", "bond_return"]
    aligned = _aligned_metrics(payload, metrics)
    if len(aligned) < 64:
        raise ValueError("risk parity requires at least 64 aligned daily return rows")
    leverage_history = []
    for end in range(62, len(aligned)):
        window = aligned[end - 62:end + 1]
        result = risk_parity_implied_leverage(
            [row["fund_return"] for row in window], [row["benchmark_return"] for row in window])
        if result["implied_leverage"] is not None:
            leverage_history.append({"as_of": aligned[end]["as_of"], "value": result["implied_leverage"]})
    if len(leverage_history) < 2:
        raise ValueError("risk parity benchmark volatility is zero or history is insufficient")
    current, previous = leverage_history[-1]["value"], leverage_history[-2]["value"]
    percentile, zscore = percentile_and_zscore(current, [row["value"] for row in leverage_history[:-1]])
    regression_rows = aligned[-42:]
    beta = bivariate_beta(
        [row["fund_return"] for row in regression_rows],
        [row["equity_return"] for row in regression_rows],
        [row["bond_return"] for row in regression_rows],
    )
    return _base(
        _configured_spec(spec, payload), "US_EQUITY", symbol, "proxy",
        "configured_risk_parity_returns_model", payload.get("frequency") or "daily",
        as_of=leverage_history[-1]["as_of"], current_value=current, previous_value=previous,
        change=current - previous, percentile=percentile, zscore=zscore,
        unit="implied_leverage_ratio", confidence="medium", raw_series=leverage_history[-260:],
        derived_metrics={**beta, "implied_leverage": current,
                         "formula": "63d fund realised volatility / 63d benchmark realised volatility; 42d fund ~ equity + bond OLS"},
        coverage_notes=["Computed from explicitly configured, date-aligned fund and benchmark returns."],
        limitations=(payload.get("limitations") or []) + ["Result describes the supplied fund index population, not the full risk-parity industry."],
    )


def _balanced_channel(payload: dict, spec: tuple, symbol: str) -> dict:
    metrics = ["fund_return", "equity_return", "bond_return"]
    aligned = _aligned_metrics(payload, metrics)
    if len(aligned) < 43:
        raise ValueError("balanced-fund beta requires at least 43 aligned daily return rows")
    history = []
    for end in range(41, len(aligned)):
        window = aligned[end - 41:end + 1]
        beta = bivariate_beta([row["fund_return"] for row in window],
                              [row["equity_return"] for row in window],
                              [row["bond_return"] for row in window])
        history.append({"as_of": aligned[end]["as_of"], "value": beta["beta_equity"],
                        "beta_bond": beta["beta_bond"], "alpha": beta["alpha"]})
    current, previous = history[-1]["value"], history[-2]["value"]
    percentile, zscore = percentile_and_zscore(current, [row["value"] for row in history[:-1]])
    return _base(
        _configured_spec(spec, payload), "US_EQUITY", symbol, "proxy",
        "configured_balanced_fund_bivariate_beta", payload.get("frequency") or "daily",
        as_of=history[-1]["as_of"], current_value=current, previous_value=previous,
        change=current - previous, percentile=percentile, zscore=zscore,
        unit="equity_beta", confidence="medium", raw_series=history[-260:],
        derived_metrics={"beta_equity": current, "beta_bond": history[-1]["beta_bond"],
                         "alpha": history[-1]["alpha"], "sample_size": 42,
                         "formula": "42d fund return ~ alpha + beta_equity*equity + beta_bond*bond"},
        coverage_notes=["Computed from explicitly configured, date-aligned returns."],
        limitations=(payload.get("limitations") or []) + ["Result describes only the supplied balanced-fund index population."],
    )


def _leveraged_etf_channel(payload: dict, spec: tuple, market: str, symbol: str) -> dict:
    aum_rows = [row for row in payload.get("rows", []) if row["metric"] == "aum"]
    if not aum_rows:
        raise ValueError("leveraged ETF channel requires aum rows")
    totals = {}
    for row in aum_rows:
        totals[row["as_of"]] = totals.get(row["as_of"], 0.0) + row["value"]
    points = sorted(totals.items())
    current, previous = points[-1][1], points[-2][1] if len(points) > 1 else None
    percentile, zscore = percentile_and_zscore(current, [value for _, value in points[:-1]])
    entities = sorted({row["entity"] for row in aum_rows})
    cohorts = []
    rebalance_total = 0.0
    rebalance_count = 0
    for entity in entities:
        latest = {}
        for metric in ("aum", "capital_flow", "market_cap", "leverage_multiple", "underlying_return"):
            metric_points = _metric_points(payload, metric, entity)
            latest[metric] = metric_points[-1][1] if metric_points else None
        rebalance = None
        if all(latest[name] is not None for name in ("aum", "leverage_multiple", "underlying_return")):
            rebalance = estimated_rebalance_notional(latest["leverage_multiple"], latest["aum"], latest["underlying_return"])
            rebalance_total += rebalance["estimated_rebalance_notional"]
            rebalance_count += 1
        cohorts.append({"entity": entity, **latest,
                        "aum_to_market_cap": latest["aum"] / latest["market_cap"] if latest["aum"] is not None and latest["market_cap"] else None,
                        "estimated_rebalance_notional": rebalance["estimated_rebalance_notional"] if rebalance else None})
    return _base(
        _configured_spec(spec, payload), market, symbol, "live",
        "configured_issuer_or_licensed_etf_observations", payload.get("frequency") or "daily",
        as_of=points[-1][0], current_value=current, previous_value=previous,
        change=current - previous if previous is not None else None,
        percentile=percentile, zscore=zscore, unit="supplier_currency_aum", confidence="medium",
        raw_series=[{"as_of": day, "value": value} for day, value in points[-520:]],
        derived_metrics={"cohorts": cohorts, "cohort_count": len(cohorts),
                         "estimated_rebalance_notional": rebalance_total if rebalance_count else None,
                         "rebalance_components": rebalance_count,
                         "formula": "sum cohort AUM; optional L*AUM*(L-1)*underlying return, kept separate from capital flow"},
        coverage_notes=["Configured issuer/licensed cohort history; AUM, capital flow and rebalance remain separate."],
        limitations=(payload.get("limitations") or []) + ["Coverage is limited to the supplied ETF universe and may have survivorship bias."],
    )


def _ratio_channel(payload: dict, spec: tuple, market: str, symbol: str,
                   numerator: str, denominator: str, *, status="live") -> dict:
    aligned = _aligned_metrics(payload, [numerator, denominator])
    values = [(row["as_of"], row[numerator] / row[denominator]) for row in aligned if row[denominator]]
    if not values:
        raise ValueError(f"requires aligned non-zero {numerator} and {denominator}")
    synthetic = {**payload, "rows": [{**payload["rows"][-1], "metric": "ratio", "as_of": day, "value": value}
                                      for day, value in values]}
    return _series_channel(synthetic, spec, market, symbol, "ratio", status=status,
                           methodology="configured_ratio", derived_metrics={
                               "numerator": numerator, "denominator": denominator,
                               "formula": f"{numerator} / {denominator}",
                               "latest_components": {numerator: aligned[-1][numerator], denominator: aligned[-1][denominator]},
                           })


GENERIC_CONFIGURED_METRICS = {
    "us_fund_flows": "net_flow",
    "us_short_interest": "short_interest_ratio",
    "us_long_term_ledger": "net_demand",
    "kr_single_stock_futures": "open_interest",
    "kr_hf_public_proxy": "factor_unwind",
    "kr_breadth": "breadth",
    "kr_fundamentals": "earnings_revision",
}


def _configured_channel(payload: dict, spec: tuple, market: str, symbol: str) -> dict:
    channel_id = spec[0]
    if payload.get("market") != market:
        raise ValueError(f"configured channel market {payload.get('market')} does not match {market}")
    if channel_id == "us_cta":
        return _cta_channel(payload, spec, symbol)
    if channel_id == "us_risk_parity":
        return _risk_parity_channel(payload, spec, symbol)
    if channel_id == "us_balanced_funds":
        return _balanced_channel(payload, spec, symbol)
    if channel_id in {"us_leveraged_etfs", "kr_leveraged_etfs"}:
        return _leveraged_etf_channel(payload, spec, market, symbol)
    if channel_id == "us_occ_retail_options":
        occ_metrics = ["opening_call_buys_lt10", "opening_call_sells_lt10",
                       "attest_customer_lt10", "attest_individual_equities_only",
                       "attest_opening_only"]
        aligned = _aligned_metrics(payload, occ_metrics)
        if not aligned or any(row[flag] != 1 for row in aligned for flag in occ_metrics[2:]):
            raise ValueError("OCC input must attest customer <10, individual-equity-only and opening-only filters on every date")
        synthetic = {**payload, "rows": [{**payload["rows"][-1], "metric": "opening_call_imbalance",
                                            "as_of": row["as_of"],
                                            "value": row["opening_call_buys_lt10"] - row["opening_call_sells_lt10"]}
                                           for row in aligned]}
        return _series_channel(synthetic, spec, market, symbol, "opening_call_imbalance",
                               methodology="configured_licensed_occ_opening_imbalance",
                               derived_metrics={"formula": "customer <10-contract opening call buys - opening call sells",
                                                "population_attested": {"customer_lt10": True,
                                                                        "individual_equities_only": True,
                                                                        "opening_only": True}})
    if channel_id == "kr_vkospi_vix":
        return _ratio_channel(payload, spec, market, symbol, "vkospi", "vix")
    if channel_id == "kr_foreign_flows":
        if _metric_points(payload, "net_flow"):
            return _aggregate_series_channel(payload, spec, market, symbol, "net_flow")
        aligned = _aligned_metrics(payload, ["cash_flow", "futures_flow"])
        if not aligned:
            raise ValueError("requires net_flow or aligned cash_flow and futures_flow")
        latest = aligned[-1]
        return _aggregate_series_channel(
            payload, spec, market, symbol, "cash_flow",
            derived_metrics={"cash_flow": latest["cash_flow"],
                             "futures_flow": latest["futures_flow"],
                             "formula": "cash and futures flows remain separate; current_value is cash_flow"},
            extra_limitations=["Cash and futures values are not summed because their units may differ."],
        )
    metric = GENERIC_CONFIGURED_METRICS.get(channel_id)
    if metric:
        status = "proxy" if channel_id == "kr_hf_public_proxy" else "live"
        derived = {"metric": metric}
        if channel_id == "kr_breadth":
            concentration = _metric_points(payload, "concentration")
            derived["concentration"] = concentration[-1][1] if concentration else None
        if channel_id == "kr_fundamentals":
            valuation = _metric_points(payload, "valuation")
            derived["valuation"] = valuation[-1][1] if valuation else None
        if channel_id in {"us_fund_flows", "us_long_term_ledger", "kr_single_stock_futures"}:
            return _aggregate_series_channel(payload, spec, market, symbol, metric,
                                             status=status, derived_metrics=derived)
        return _series_channel(payload, spec, market, symbol, metric,
                               status=status, derived_metrics=derived)
    raise ValueError(f"no configured channel builder for {channel_id}")


def _load_configured_inputs() -> dict:
    config_path = ROOT_DIR / "config" / "market_structure_inputs.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    environment_path = os.environ.get("MARKET_STRUCTURE_CSV")
    selected = environment_path or config.get("csv_path")
    if not selected or (not environment_path and not config.get("enabled")):
        return {"channels": {}, "errors": {}}
    selected_path = Path(selected)
    if not selected_path.is_absolute():
        selected_path = ROOT_DIR / selected_path
    from data_sources.market_structure_csv import load_market_structure_csv
    return load_market_structure_csv(selected_path)


def _korea_channels(payload, specs, symbol):
    series, etf = payload.get("series") or {}, payload.get("etf") or {}
    dates = series.get("d") or []
    components = payload.get("component_status") or {}
    health = payload.get("data_health") or {"status": "live"}

    def clean_date(value):
        text = str(value or "")
        return f"{text[:4]}-{text[4:6]}-{text[6:]}" if len(text) == 8 and text.isdigit() else (text or None)

    series_as_of = clean_date(dates[-1]) if dates else None
    etf_dates = etf.get("d") or []
    etf_as_of = clean_date(etf.get("asof") or (etf_dates[-1] if etf_dates else None))

    def component_status(name, fallback="live"):
        value = components.get(name)
        status = value.get("status") if isinstance(value, dict) else fallback
        if status in {"error", "public_unavailable", "proprietary_unavailable"}:
            return "error"
        if status == "stale":
            return "stale"
        if status == "delayed":
            return "delayed"
        if status != "live":
            return "error"
        if health.get("status") == "stale":
            return "stale"
        if health.get("status") == "error":
            return "delayed"
        return "live"

    series_status = component_status("margin_series", "live" if dates else "error")
    current_etf_status = component_status("etf_current", "live" if etf.get("universe") else "error")
    history_etf_status = component_status("etf_history", "live" if etf_dates else "error")
    etf_status = current_etf_status if current_etf_status != "error" else history_etf_status

    def latest(name):
        values = series.get(name) or []
        return values[-1] if values else None
    r2, fin, dep = latest("r2"), latest("fin"), latest("dep")
    liq, liqr, misu = latest("liq"), latest("liqR"), latest("misu")
    liq_values = [v for v in (series.get("liq") or []) if isinstance(v, (int, float))]
    liq5 = mean(liq_values[-5:]) if liq_values else None
    anomalies = []
    raw_liq = series.get("liq") or []
    for index, (day, value) in enumerate(zip(dates, raw_liq)):
        prior = [v for v in raw_liq[max(0, index - 5):index] if isinstance(v, (int, float))]
        rolling = mean(prior) if len(prior) >= 3 else None
        if rolling and isinstance(value, (int, float)) and value >= 2 * rolling:
            anomalies.append({"as_of": clean_date(day), "forced_liquidation": value,
                              "prior_5d_mean": rolling, "multiple": value / rolling})
    universe = etf.get("universe") or []
    categories = {}
    for item in universe:
        name = str(item.get("name") or "")
        category = "single_stock" if "单一种目" in name or "단일종목" in name else ("semiconductor" if "半导体" in name or "반도체" in name else "broad_or_sector")
        bucket = categories.setdefault(category, {
            "aum": None, "funds": 0, "flow_5d": None, "flow_20d": None,
            "observed_aum_funds": 0, "observed_flow_5d_funds": 0,
            "observed_flow_20d_funds": 0,
        })
        for output_name, input_name in (("aum", "aum"), ("flow_5d", "f5"), ("flow_20d", "f20")):
            value = item.get(input_name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                bucket[output_name] = (bucket[output_name] or 0.0) + value
                bucket[f"observed_{output_name}_funds"] += 1
        bucket["funds"] += 1
    for bucket in categories.values():
        bucket["missing_aum_funds"] = bucket["funds"] - bucket["observed_aum_funds"]
        bucket["missing_flow_5d_funds"] = bucket["funds"] - bucket["observed_flow_5d_funds"]
        bucket["missing_flow_20d_funds"] = bucket["funds"] - bucket["observed_flow_20d_funds"]
    by_id = {spec[0]: spec for spec in specs}
    series_error = (components.get("margin_series") or {}).get("error")
    etf_error = (components.get("etf_current") or {}).get("error") or (components.get("etf_history") or {}).get("error")
    health_note = (["Publisher health endpoint reports stale data."] if health.get("status") == "stale" else
                   (["Publisher health endpoint unavailable; values are retained as delayed."] if health.get("status") == "error" else []))
    margin_previous = (series.get("r2") or [None])[-2] if len(series.get("r2") or []) > 1 else None
    liq_previous = (series.get("liq") or [None])[-2] if len(series.get("liq") or []) > 1 else None
    channels = [
        _base(by_id["kr_margin"], "KR_EQUITY", symbol, series_status, "secondary_publisher_observed", "daily",
              as_of=series_as_of, current_value=r2 / 100 if r2 is not None and series_status != "error" else None,
              previous_value=margin_previous / 100 if isinstance(margin_previous, (int, float)) and series_status != "error" else None,
              change=(r2 - margin_previous) / 100 if isinstance(r2, (int, float)) and isinstance(margin_previous, (int, float)) and series_status != "error" else None,
              percentile=(latest("p10") / 100 if latest("p10") is not None else None), unit="ratio", confidence="medium",
              derived_metrics={"margin_balance_trillion_krw": fin, "investor_deposits_trillion_krw": dep,
                               "r2": r2 / 100 if r2 is not None else None,
                               "margin_to_market_cap": latest("r1") / 100 if latest("r1") is not None else None,
                               "kospi_margin": latest("finKospi"), "kosdaq_margin": latest("finKosdaq"),
                               "formula": "margin balance / investor deposits"},
              coverage_notes=health_note, limitations=([series_error] if series_error else []) + ["KimPremium is a secondary publisher; field-level native dates are not exposed by the publisher."]),
        _base(by_id["kr_leveraged_etfs"], "KR_EQUITY", symbol, etf_status, "secondary_publisher_observed_and_estimated", "daily",
              as_of=etf_as_of, current_value=(etf.get("kpi") or {}).get("aum") if etf_status != "error" else None, unit="trillion_KRW", confidence="medium",
              derived_metrics={"universe": universe, "categories": categories, "daily_flow_series": etf.get("flow"),
                               "cumulative_flow_series": etf.get("cumFlow"), "aum": (etf.get("kpi") or {}).get("aum"),
                               "overseas_aum_history": etf.get("osHist") or {},
                               "historical_peak": None, "baseline": None, "deleveraging_progress": None,
                               "historical_aum_status": "unavailable_for_full_universe"},
              coverage_notes=health_note, limitations=([etf_error] if etf_error else []) + ["Current-universe survivorship bias makes the flow adjustment a lower-bound estimate.", "Full-universe historical AUM is not exposed; peak/baseline/progress remain unavailable."]),
        _base(by_id["kr_stress_events"], "KR_EQUITY", symbol, series_status, "secondary_publisher_observed", "daily",
              as_of=series_as_of, current_value=liq if series_status != "error" else None,
              previous_value=liq_previous if isinstance(liq_previous, (int, float)) and series_status != "error" else None,
              change=(liq - liq_previous if isinstance(liq, (int, float)) and isinstance(liq_previous, (int, float)) and series_status != "error" else None),
              unit="hundred_million_KRW", confidence="medium",
              derived_metrics={"daily_forced_liquidation": liq, "five_day_average": liq5,
                               "unpaid_balance_trillion_krw": misu,
                               "forced_liquidation_to_unpaid": liqr / 100 if liqr is not None else None,
                               "historical_events": [{"as_of": d, "forced_liquidation": v, "ratio_percent": r}
                                                     for d, v, r in zip(dates, series.get("liq") or [], series.get("liqR") or []) if r is not None and r >= 10],
                               "large_daily_anomalies": anomalies},
              coverage_notes=health_note, limitations=([series_error] if series_error else []) + ["10% event threshold is Korea-specific."]),
        _base(by_id["kr_capacity"], "KR_EQUITY", symbol, series_status, "secondary_publisher_observed", "daily",
              as_of=series_as_of, current_value=dep if series_status != "error" else None,
              previous_value=(series.get("dep") or [None])[-2] if len(series.get("dep") or []) > 1 and series_status != "error" else None,
              change=(dep - (series.get("dep") or [dep])[-2] if isinstance(dep, (int, float)) and len(series.get("dep") or []) > 1 and isinstance((series.get("dep") or [None])[-2], (int, float)) and series_status != "error" else None),
              unit="trillion_KRW", confidence="medium",
              derived_metrics={"investor_deposits": dep, "broker_credit_supply": latest("loan"),
                               "credit_supply_to_broker_equity": latest("util") / 100 if latest("util") is not None else None,
                               "market_cap_to_nominal_gdp": latest("mg") / 100 if latest("mg") is not None else None,
                               "leverage_to_market_cap": latest("r1") / 100 if latest("r1") is not None else None},
              coverage_notes=health_note, limitations=([series_error] if series_error else []) + ["Market-cap/GDP is a separate valuation/capacity confirmation, not a leverage score."]),
    ]
    return channels


def _default_fetchers():
    from data_sources.finra_margin import fetch_observations as fetch_finra
    from data_sources.kimpremium import fetch_dashboard_payload as fetch_korea
    from data_sources.us_leverage import fetch_cftc_historical_observations
    return {"us_margin": fetch_finra, "us_cftc_equity_futures": fetch_cftc_historical_observations,
            "kimpremium": fetch_korea}


def build_market_structure(market: str, symbol: str | None = None, *, fetchers=None,
                           fetch_public=True, configured_inputs=None,
                           as_of: str | None = None, mechanical_snapshot=None) -> dict:
    market = market.upper()
    symbol = symbol.upper() if symbol else ("SPX" if market == "US_EQUITY" else "KOSPI")
    if market not in {"US_EQUITY", "KR_EQUITY"}:
        raise ValueError("market-structure currently supports US_EQUITY and KR_EQUITY")
    specs = US_CHANNELS if market == "US_EQUITY" else KR_CHANNELS
    channels = [_placeholder(spec, market, symbol) for spec in specs]
    errors = []
    if fetch_public:
        active = fetchers or _default_fetchers()
        if market == "US_EQUITY":
            jobs = {"us_margin": lambda: active["us_margin"](),
                    "us_cftc_equity_futures": lambda: active["us_cftc_equity_futures"]()}
            results = {}
            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = {pool.submit(func): channel_id for channel_id, func in jobs.items()}
                for future in as_completed(pending):
                    channel_id = pending[future]
                    try:
                        results[channel_id] = future.result()
                    except Exception as exc:
                        errors.append({"channel_id": channel_id, "message": str(exc)})
            by_id = {spec[0]: spec for spec in specs}
            replacements = {}
            if "us_margin" in results:
                replacements["us_margin"] = _finra_channel(results["us_margin"], by_id["us_margin"], symbol)
            if "us_cftc_equity_futures" in results:
                replacements["us_cftc_equity_futures"] = _cftc_channel(results["us_cftc_equity_futures"], by_id["us_cftc_equity_futures"], symbol)
            channels = [replacements.get(c["channel_id"], c) for c in channels]
            for error in errors:
                spec = by_id[error["channel_id"]]
                failed = _base(spec, market, symbol, "error", "provider_error", limitations=[error["message"]])
                channels = [failed if c["channel_id"] == error["channel_id"] else c for c in channels]
            if mechanical_snapshot is None and fetchers is None:
                from mechanical_flow_monitor import read_last_successful_snapshot
                mechanical_snapshot = read_last_successful_snapshot()
            if mechanical_snapshot:
                snapshot_replacements = _mechanical_snapshot_channels(
                    mechanical_snapshot, specs, symbol)
                channels = [snapshot_replacements.get(c["channel_id"], c) for c in channels]
        else:
            try:
                live = _korea_channels(active["kimpremium"](), specs, symbol)
                replacements = {item["channel_id"]: item for item in live}
                channels = [replacements.get(c["channel_id"], c) for c in channels]
            except Exception as exc:
                errors.append({"channel_id": "kimpremium", "message": str(exc)})
                for target in {"kr_margin", "kr_leveraged_etfs", "kr_stress_events", "kr_capacity"}:
                    spec = next(s for s in specs if s[0] == target)
                    failed = _base(spec, market, symbol, "error", "provider_error", limitations=[str(exc)])
                    channels = [failed if c["channel_id"] == target else c for c in channels]
    try:
        configured = _load_configured_inputs() if configured_inputs is None else configured_inputs
    except Exception as exc:
        configured = {"channels": {}, "errors": {"_configured_input": [str(exc)]}}
    by_id = {spec[0]: spec for spec in specs}
    configured_channels = configured.get("channels") or {}
    for channel_id, payload in configured_channels.items():
        if channel_id not in by_id:
            continue
        if payload.get("market") != market:
            message = f"configured channel market {payload.get('market')} does not match {market}"
            errors.append({"channel_id": channel_id, "message": message})
            existing = next(item for item in channels if item["channel_id"] == channel_id)
            if existing["status"] not in {"live", "delayed", "proxy", "stale"}:
                failed = _base(by_id[channel_id], market, symbol, "error",
                               "configured_input_error", limitations=[message])
                channels = [failed if item["channel_id"] == channel_id else item for item in channels]
            continue
        try:
            replacement = _configured_channel(payload, by_id[channel_id], market, symbol)
            channels = [replacement if item["channel_id"] == channel_id else item for item in channels]
        except Exception as exc:
            errors.append({"channel_id": channel_id, "message": f"configured input: {exc}"})
            existing = next(item for item in channels if item["channel_id"] == channel_id)
            if existing["status"] not in {"live", "delayed", "proxy", "stale"}:
                failed = _base(_configured_spec(by_id[channel_id], payload), market, symbol,
                               "error", "configured_input_error", limitations=[str(exc)])
                channels = [failed if item["channel_id"] == channel_id else item for item in channels]
    for channel_id, messages in (configured.get("errors") or {}).items():
        if channel_id not in by_id and channel_id != "_configured_input":
            continue
        for message in messages:
            errors.append({"channel_id": channel_id, "message": f"configured input: {message}"})
        if channel_id in by_id:
            existing = next(item for item in channels if item["channel_id"] == channel_id)
            if existing["status"] not in {"live", "delayed", "proxy", "stale"}:
                failed = _base(by_id[channel_id], market, symbol, "error",
                               "configured_input_error", limitations=list(messages))
                channels = [failed if item["channel_id"] == channel_id else item for item in channels]
    evaluation_day = parse_as_of(as_of) if as_of else datetime.now(timezone.utc).date()
    for channel in channels:
        age = stale_days(channel.get("as_of"), evaluation_day)
        channel["stale_days"] = age
        threshold = STALE_THRESHOLDS.get(channel.get("frequency"))
        if (channel.get("status") in AVAILABLE_STATUSES - {"stale"} and threshold is not None
                and age is not None and age > threshold):
            channel["status"] = "stale"
            channel.setdefault("coverage_notes", []).append(
                f"stale_days={age} exceeds {channel.get('frequency')} threshold {threshold}"
            )
    coverage = coverage_assessment(channels, len(specs))
    as_ofs = [c["as_of"] for c in channels if c.get("as_of")]
    narrative = generate_narrative(market, channels, coverage)
    single_stock = market == "US_EQUITY" and symbol not in INDEX_SYMBOLS
    return {
        "schema_version": "market-structure/1.0", "market": market, "symbol": symbol,
        "status": coverage["assessment_status"], "data": {"channels": channels},
        "metadata": {
            **coverage, "as_of": max(as_ofs) if as_ofs else None,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "freshness_evaluated_as_of": evaluation_day.isoformat(),
            "symbol_scope": {
                "requested_symbol": symbol,
                "market_level_context": "US equity-index futures basket" if single_stock else "requested market/index",
                "single_stock_crowding": "unavailable_without_validated_short_interest_options_and_leveraged_etf_inputs" if single_stock else "not_applicable",
                "cftc_is_single_stock_positioning": False,
            },
            "experimental_public_proxy": {
                "enabled": False, "components": {"FINRA": .60, "CFTC": .40},
                "historically_calibrated": False,
                "label": "experimental_public_proxy",
                "warning": "Not whole-market leverage pressure or JPM leverage score.",
            },
        },
        "source": [c["source_name"] for c in channels if c["status"] in {"live", "delayed", "proxy", "stale"}],
        "as_of": max(as_ofs) if as_ofs else None,
        "warnings": ([] if coverage["aggregate_allowed"] else [
            "Insufficient coverage for a whole-market deleveraging completion percentage."
        ]),
        "limitations": narrative["limitations"], "errors": errors,
        "narrative": narrative,
    }


def select_channel(payload: dict, channel_id: str) -> dict:
    channel = next((item for item in payload["data"]["channels"] if item["channel_id"] == channel_id), None)
    if channel is None:
        raise ValueError(f"unknown channel_id: {channel_id}")
    return {
        "data": channel, "status": channel["status"],
        "metadata": {"market": payload["market"], "symbol": payload["symbol"]},
        "source": channel["source_name"], "as_of": channel["as_of"],
        "warnings": channel["coverage_notes"], "limitations": channel["limitations"],
        "errors": payload.get("errors", []),
    }
