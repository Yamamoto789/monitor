"""US channels built from FINRA, CFTC and the mechanical-flow snapshot."""

from __future__ import annotations

from market_structure import (
    channel_normalization_progress, finite, percent_to_ratio, percentile_and_zscore,
)

from .catalog import make_channel
from .contracts import Channel, ChannelSpec, MetricObservation


def mechanical_snapshot_channels(snapshot: dict, specs: list[ChannelSpec],
                                 symbol: str) -> dict[str, Channel]:
    """Project validated mechanical-flow observations into the participant matrix."""
    by_id = {spec.channel_id: spec for spec in specs}
    replacements = {}
    cta = snapshot.get("cta") or {}
    if cta.get("aggregate_signal") is not None:
        # Sell pressure = (1 - signal) * 50. With midranks the two percentiles are complements.
        pressure_rank = percent_to_ratio(cta.get("historical_percentile"))
        replacements["us_cta"] = make_channel(
            by_id["us_cta"], "US_EQUITY", symbol, "proxy",
            "public_price_cta_proxy", "daily",
            as_of=snapshot.get("as_of"), fetched_at=snapshot.get("generated_at"),
            current_value=cta.get("aggregate_signal"),
            percentile=1 - pressure_rank if pressure_rank is not None else None,
            unit="normalized_signal", confidence="medium",
            derived_metrics={
                "sell_pressure_score": cta.get("sell_pressure_score"),
                "sell_pressure_percentile_ratio": pressure_rank,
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
        current_rebalance = etf.get("current_day_estimated_rebalance") or {}
        provider = etf.get("provider_type") or "unknown"
        access = {"local_csv": "user_supplied", "manual_upload": "user_supplied",
                  "direxion_holdings": "public", "issuer_http_csv": "public",
                  "licensed_api": "proprietary"}.get(provider, "proxy")
        etf_spec = by_id["us_leveraged_etfs"]._replace(source_name=provider, source_type=access)
        replacements["us_leveraged_etfs"] = make_channel(
            etf_spec, "US_EQUITY", symbol, "proxy",
            "leveraged_etf_snapshot_and_estimated_rebalance", "daily",
            as_of=etf.get("as_of"), fetched_at=snapshot.get("generated_at"),
            current_value=etf.get("aum_usd"),
            percentile=percent_to_ratio(etf.get("aum_percentile")),
            unit="USD_AUM", confidence="medium",
            derived_metrics={
                "minus_1pct_rebalance_pressure_percentile": etf.get("rebalance_pressure_percentile"),
                "gross_target_exposure_usd": etf.get("gross_leveraged_exposure_usd"),
                "capital_flow_1d_usd": etf.get("estimated_net_capital_flow_usd"),
                "capital_flow_status": "AVAILABLE" if etf.get("estimated_net_capital_flow_usd") is not None else "UNAVAILABLE_NO_PRIOR_OBSERVATION",
                "current_day_estimated_rebalance": current_rebalance,
                "funds": etf.get("funds") or [],
                "history_sessions": etf.get("history_sessions"),
                "formula": "reported AUM and leverage; rebalance = L*AUM*(L-1)*underlying return",
            },
            coverage_notes=["Snapshot source: " + provider + ". Rebalancing is modelled."],
            limitations=(etf.get("limitations") or []) + [
                "Investor capital flow remains unavailable until a prior observation exists."
            ],
        )
    return replacements


def finra_channel(observations: list[MetricObservation], spec: ChannelSpec, symbol: str) -> Channel:
    by_id = {item["metric_id"]: item for item in observations}
    net = by_id.get("finra.customer_net_debit_usd")
    if not net:
        raise ValueError("FINRA net debit observation missing")
    history = (net.get("history") or [])[-120:]
    current = finite(net.get("value"))
    if current is None:
        raise ValueError("FINRA net debit has no current value")
    percentile, zscore = percentile_and_zscore(current, history)
    previous = history[-1] if history else None
    progress = channel_normalization_progress(
        max(history + [current]) if history else None, current,
        sorted(history)[len(history) // 2] if history else None,
    )
    components = net.get("components") or {}
    credit_parts = [components.get("cash_free_credit_usd"), components.get("margin_free_credit_usd")]
    observed_credit_parts = [value for value in credit_parts if value is not None]
    return make_channel(
        spec, "US_EQUITY", symbol, "delayed", "observed_public", "monthly",
        as_of=net.get("as_of"), current_value=current, previous_value=previous,
        change=current - previous if previous is not None else None,
        percentile=percentile, zscore=zscore,
        peak=progress.get("peak"), baseline=progress.get("baseline"),
        deleveraging_progress=progress.get("progress"), unit="USD",
        confidence="medium",
        derived_metrics={
            "margin_debit": components.get("debit_balance_usd"),
            "cash_account_credit": components.get("cash_free_credit_usd"),
            "margin_account_credit": components.get("margin_free_credit_usd"),
            "total_free_credit": sum(observed_credit_parts) if observed_credit_parts else None,
            "total_free_credit_component_count": len(observed_credit_parts),
            "net_debit": current,
            "net_debit_to_sp500_market_cap": by_id["finra.customer_net_debit_to_market_cap"].get("value") if "finra.customer_net_debit_to_market_cap" in by_id else None,
            "net_debit_to_market_cap_status": "live" if "finra.customer_net_debit_to_market_cap" in by_id else "public_unavailable",
            "formula": "margin debit - cash account credit - margin account credit",
        },
        limitations=net.get("limitations", []) + [
            "Net debit / S&P 500 market cap remains unavailable unless a date-aligned, consistent market-cap series is supplied."
        ],
    )


def cftc_channel(observations: list[MetricObservation], spec: ChannelSpec, symbol: str) -> Channel:
    by_id = {item["metric_id"]: item for item in observations}
    combined = by_id.get("cftc.asset_manager_plus_leveraged_net_to_oi")
    if not combined:
        raise ValueError("CFTC aggregate observation missing")
    history = combined.get("history") or []
    current = finite(combined.get("value"))
    if current is None:
        raise ValueError("CFTC aggregate has no current value")
    percentile = combined.get("historical_percentile")
    zscore = combined.get("zscore")
    if percentile is None or zscore is None:
        computed_percentile, computed_zscore = percentile_and_zscore(current, history)
        percentile = percentile if percentile is not None else computed_percentile
        zscore = zscore if zscore is not None else computed_zscore
    previous = history[-1] if history else None
    components = combined.get("components") or {}
    return make_channel(
        spec, "US_EQUITY", symbol, "proxy", "public_futures_positioning_proxy", combined.get("frequency", "weekly"),
        as_of=combined.get("as_of"), current_value=current, previous_value=previous,
        change=current - previous if previous is not None else None,
        percentile=percentile, zscore=zscore,
        unit="ratio_of_open_interest", confidence="medium",
        derived_metrics={
            "asset_manager_net_to_oi": by_id["cftc.asset_manager_net_to_oi"].get("value") if "cftc.asset_manager_net_to_oi" in by_id else None,
            "leveraged_funds_net_to_oi": by_id["cftc.leveraged_funds_net_to_oi"].get("value") if "cftc.leveraged_funds_net_to_oi" in by_id else None,
            "combined_net_to_oi": current,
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
