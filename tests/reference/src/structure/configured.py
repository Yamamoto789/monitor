"""Channels computed from licensed or user-supplied observations."""

from __future__ import annotations

from typing import Any
from datetime import date, datetime
from data_sources.publication import normalize_utc
from typing import NamedTuple

from market_structure import (
    STALE_THRESHOLDS, bivariate_beta, cta_momentum_signal, estimated_rebalance_notional,
    finite, momentum_state, parse_as_of, percentile_and_zscore, risk_parity_implied_leverage,
)

from .catalog import make_channel
from .contracts import Channel, ChannelSpec, ConfiguredPayload, InputRow


AGGREGATE = "aggregate"
Points = list[tuple[str, float]]


class _MetricRule(NamedTuple):
    metric: str
    sum_entities: bool = False
    status: str = "live"
    context: str | None = None  # latest value reported beside the headline


METRIC_CHANNELS = {
    "us_fund_flows": _MetricRule("net_flow", sum_entities=True),
    "us_short_interest": _MetricRule("short_interest_ratio"),
    "us_long_term_ledger": _MetricRule("net_demand", sum_entities=True),
    "kr_single_stock_futures": _MetricRule("open_interest", sum_entities=True),
    "kr_hf_public_proxy": _MetricRule("factor_unwind", status="proxy"),
    "kr_breadth": _MetricRule("breadth", context="concentration"),
    "kr_fundamentals": _MetricRule("earnings_revision", context="valuation"),
}
OCC_ATTESTATIONS = ("attest_customer_lt10", "attest_individual_equities_only", "attest_opening_only")


def visible_rows(
    payload: ConfiguredPayload, evaluation_day: date, *, cutoff: datetime | None = None
) -> list[InputRow]:
    """Rows observed and published by the evaluation day, in one date format.

    ``20261201`` and ``2026-12-01`` are the same session: left as written they
    would neither align nor sort together, and would be summed twice.
    """
    cutoff = cutoff or normalize_utc(evaluation_day)
    rows: list[InputRow] = []
    seen = set()
    for row in payload["rows"]:
        observed = parse_as_of(row.get("as_of"))
        if not observed or observed > evaluation_day:
            continue
        if row.get("published_at") and normalize_utc(row["published_at"]) > cutoff:
            continue
        value = finite(row.get("value"))
        if value is None:
            raise ValueError(f"non-finite value for {row.get('metric')} at {row['as_of']}")
        text = str(row["as_of"]).strip()
        entity = row.get("entity") or AGGREGATE
        identity = (entity, row.get("metric"), observed)
        if identity in seen:
            raise ValueError(f"duplicate {row.get('metric')} for {entity} at {observed}")
        seen.add(identity)
        rows.append({**row, "entity": entity, "value": value,
                     "as_of": text if text.count("-") == 1 else observed.isoformat()})
    return sorted(rows, key=lambda row: _day(row["as_of"]))


def configured_spec(spec: ChannelSpec, payload: ConfiguredPayload) -> ChannelSpec:
    return spec._replace(source_name=payload.get("source_name") or "User-supplied market-structure CSV",
                         source_type="user_supplied")


def _metric_rows(payload: ConfiguredPayload, metric: str) -> list[InputRow]:
    """Rows of a metric; a supplied aggregate supersedes its own components."""
    rows = [row for row in payload["rows"] if row["metric"] == metric]
    aggregate = [row for row in rows if row["entity"] == AGGREGATE]
    return aggregate or rows


def _metric_points(payload: ConfiguredPayload, metric: str, entity: str | None = None) -> Points:
    """One entity's date-ordered series, by default the metric's only population."""
    if entity is None:
        rows = _metric_rows(payload, metric)
        if len({row["entity"] for row in rows}) > 1:
            raise ValueError(f"{metric} has several entities but no aggregate series")
    else:
        rows = [row for row in payload["rows"] if row["metric"] == metric and row["entity"] == entity]
    return [(row["as_of"], row["value"]) for row in rows]


def _summed_points(payload: ConfiguredPayload, metric: str) -> tuple[Points, bool]:
    """Totals by date, and whether the last two dates cover the same entities."""
    rows = _metric_rows(payload, metric)
    units = {unit for row in rows if (unit := row.get("unit"))}
    if len(units) > 1:
        raise ValueError(f"{metric} mixes units and cannot be summed: {', '.join(sorted(units))}")
    by_date: dict[str, dict[str, float]] = {}
    for row in rows:
        by_date.setdefault(row["as_of"], {})[row["entity"]] = row["value"]
    populations = [set(values) for values in by_date.values()][-2:]
    return ([(day, sum(values.values())) for day, values in by_date.items()],
            all(population == populations[0] for population in populations))


def _aligned_metrics(payload: ConfiguredPayload, metrics: list[str], entity: str = AGGREGATE) -> list[dict]:
    by_metric = {metric: dict(_metric_points(payload, metric, entity)) for metric in metrics}
    return [
        {"as_of": as_of, **{metric: by_metric[metric][as_of] for metric in metrics}}
        for as_of in by_metric[metrics[0]]
        if all(as_of in values for values in by_metric.values())
    ]


def _unit(payload: ConfiguredPayload, metric: str) -> str | None:
    return next((row["unit"] for row in reversed(payload["rows"])
                 if row["metric"] == metric and row.get("unit")), None)


def _statistics(series: list[dict], *, comparable: bool = True) -> dict:
    """Headline fields of a series.

    When the population changed on the last date, its level cannot be compared
    with history: a late reporter would look like an outflow.
    """
    values = [row["value"] for row in series]
    current = values[-1]
    previous = values[-2] if comparable and len(values) > 1 else None
    percentile, zscore = percentile_and_zscore(current, values[:-1]) if comparable else (None, None)
    return {"as_of": series[-1]["as_of"], "current_value": current, "previous_value": previous,
            "change": current - previous if previous is not None else None,
            "percentile": percentile, "zscore": zscore}


def _population_notes(comparable: bool) -> list[str]:
    return [] if comparable else [
        "Reporting entities differ from the previous date; change, percentile and z-score are withheld."]


def _series_channel(payload: ConfiguredPayload, spec: ChannelSpec, market: str, symbol: str,
                    points: Points, *, unit: str | None, derived_metrics: dict,
                    status: str = "live", methodology: str | None = None,
                    comparable: bool = True, extra_limitations: list[str] | None = None) -> Channel:
    series = [{"as_of": day, "value": value} for day, value in points]
    return make_channel(
        configured_spec(spec, payload), market, symbol, status,
        methodology or payload.get("methodology_type") or "user_supplied_observed",
        payload.get("frequency") or "daily", **_statistics(series, comparable=comparable),
        unit=unit, confidence="medium", raw_series=series[-520:], derived_metrics=derived_metrics,
        coverage_notes=["Loaded from an explicitly configured licensed/user CSV."] + _population_notes(comparable),
        limitations=(payload.get("limitations") or []) + (extra_limitations or []) +
                    ["The project validates schema and calculations; data licence and population remain the supplier's responsibility."],
    )


def _cta_channel(payload: ConfiguredPayload, spec: ChannelSpec, symbol: str) -> Channel:
    entities = sorted({row["entity"] for row in payload["rows"] if row["metric"] == "price"})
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
    history: list[dict] = []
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
    current = history[-1]["value"]
    state, pressure = momentum_state(current)
    return make_channel(
        configured_spec(spec, payload), "US_EQUITY", symbol, "proxy",
        "configured_five_index_cta_model", payload.get("frequency") or "daily",
        **_statistics(history), unit="zscore", confidence="medium",
        raw_series=history[-260:], derived_metrics={
            "index_count": len(entities), "indices": entities,
            "index_weights": weights,
            "short_signal": history[-1]["short_signal"],
            "long_signal": history[-1]["long_signal"],
            "filtered_zscore": current, "directional_state": state,
            "estimated_pressure_direction": pressure,
            "lookbacks": [84, 315], "formula": "50% S&P 500 + 50% equally across other configured indices; each index is 50% short-horizon + 50% long-horizon momentum",
        }, coverage_notes=["Configured point-in-time price histories; five-index minimum enforced."],
        limitations=(payload.get("limitations") or []) + ["Public price proxy, not a CTA prime-book position observation."],
    )


def _risk_parity_channel(payload: ConfiguredPayload, spec: ChannelSpec, symbol: str) -> Channel:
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
    regression_rows = aligned[-42:]
    beta = bivariate_beta(
        [row["fund_return"] for row in regression_rows],
        [row["equity_return"] for row in regression_rows],
        [row["bond_return"] for row in regression_rows],
    )
    return make_channel(
        configured_spec(spec, payload), "US_EQUITY", symbol, "proxy",
        "configured_risk_parity_returns_model", payload.get("frequency") or "daily",
        **_statistics(leverage_history), unit="implied_leverage_ratio", confidence="medium",
        raw_series=leverage_history[-260:],
        derived_metrics={**beta, "implied_leverage": leverage_history[-1]["value"],
                         "formula": "63d fund realised volatility / 63d benchmark realised volatility; 42d fund ~ equity + bond OLS"},
        coverage_notes=["Computed from explicitly configured, date-aligned fund and benchmark returns."],
        limitations=(payload.get("limitations") or []) + ["Result describes the supplied fund index population, not the full risk-parity industry."],
    )


def _balanced_channel(payload: ConfiguredPayload, spec: ChannelSpec, symbol: str) -> Channel:
    metrics = ["fund_return", "equity_return", "bond_return"]
    aligned = _aligned_metrics(payload, metrics)
    if len(aligned) < 43:
        raise ValueError("balanced-fund beta requires at least 43 aligned daily return rows")
    history: list[dict] = []
    for end in range(41, len(aligned)):
        window = aligned[end - 41:end + 1]
        beta = bivariate_beta([row["fund_return"] for row in window],
                              [row["equity_return"] for row in window],
                              [row["bond_return"] for row in window])
        history.append({"as_of": aligned[end]["as_of"], "value": beta["beta_equity"],
                        "beta_bond": beta["beta_bond"], "alpha": beta["alpha"]})
    return make_channel(
        configured_spec(spec, payload), "US_EQUITY", symbol, "proxy",
        "configured_balanced_fund_bivariate_beta", payload.get("frequency") or "daily",
        **_statistics(history), unit="equity_beta", confidence="medium", raw_series=history[-260:],
        derived_metrics={"beta_equity": history[-1]["value"], "beta_bond": history[-1]["beta_bond"],
                         "alpha": history[-1]["alpha"], "sample_size": 42,
                         "formula": "42d fund return ~ alpha + beta_equity*equity + beta_bond*bond"},
        coverage_notes=["Computed from explicitly configured, date-aligned returns."],
        limitations=(payload.get("limitations") or []) + ["Result describes only the supplied balanced-fund index population."],
    )


def _day(value: str) -> date:
    day = parse_as_of(value)
    if day is None:
        raise ValueError(f"Invalid session date: {value}")
    return day


def _fresh_value(points: Points, latest_day: date, frequency: str) -> float | None:
    """Latest value unless the fund stopped reporting before the channel date."""
    if not points:
        return None
    age = (latest_day - _day(points[-1][0])).days
    return points[-1][1] if age <= STALE_THRESHOLDS.get(frequency.lower(), age) else None


def _leveraged_etf_channel(
    payload: ConfiguredPayload, spec: ChannelSpec, market: str, symbol: str
) -> Channel:
    points, comparable = _summed_points(payload, "aum")
    if not points:
        raise ValueError("leveraged ETF channel requires aum rows")
    frequency = payload.get("frequency") or "daily"
    latest_day = _day(points[-1][0])
    entities = {row["entity"] for row in payload["rows"] if row["metric"] == "aum"}
    cohorts, rebalances = [], []
    # A supplied aggregate is the total of the named funds, not another fund.
    for entity in sorted(entities - {AGGREGATE} or entities):
        series = {metric: _metric_points(payload, metric, entity) for metric in
                  ("aum", "capital_flow", "market_cap", "leverage_multiple", "underlying_return")}
        latest = {metric: values[-1][1] if values else None for metric, values in series.items()}
        inputs = (latest["leverage_multiple"],
                  _fresh_value(series["aum"], latest_day, frequency),
                  _fresh_value(series["underlying_return"], latest_day, frequency))
        rebalance = None
        if None not in inputs:
            rebalance = estimated_rebalance_notional(*inputs)["estimated_rebalance_notional"]
            rebalances.append(rebalance)
        cohorts.append({"entity": entity, **latest, "aum_as_of": series["aum"][-1][0],
                        "aum_to_market_cap": series["aum"][-1][1] / latest["market_cap"] if latest["market_cap"] else None,
                        "estimated_rebalance_notional": rebalance})
    return make_channel(
        configured_spec(spec, payload), market, symbol, "live",
        "configured_issuer_or_licensed_etf_observations", frequency,
        **_statistics([{"as_of": day, "value": value} for day, value in points], comparable=comparable),
        unit="supplier_currency_aum", confidence="medium",
        raw_series=[{"as_of": day, "value": value} for day, value in points[-520:]],
        derived_metrics={"cohorts": cohorts, "cohort_count": len(cohorts),
                         "estimated_rebalance_notional": sum(rebalances) if rebalances else None,
                         "rebalance_components": len(rebalances),
                         "formula": "sum cohort AUM; optional L*AUM*(L-1)*underlying return, kept separate from capital flow"},
        coverage_notes=["Configured issuer/licensed cohort history; AUM, capital flow and rebalance remain separate."]
                       + _population_notes(comparable),
        limitations=(payload.get("limitations") or []) + ["Coverage is limited to the supplied ETF universe and may have survivorship bias."],
    )


def _ratio_channel(payload: ConfiguredPayload, spec: ChannelSpec, market: str, symbol: str,
                   numerator: str, denominator: str) -> Channel:
    aligned = [row for row in _aligned_metrics(payload, [numerator, denominator]) if row[denominator]]
    if not aligned:
        raise ValueError(f"requires aligned non-zero {numerator} and {denominator}")
    return _series_channel(
        payload, spec, market, symbol,
        [(row["as_of"], row[numerator] / row[denominator]) for row in aligned],
        unit="ratio", methodology="configured_ratio",
        derived_metrics={
            "numerator": numerator, "denominator": denominator,
            "formula": f"{numerator} / {denominator}",
            "latest_components": {name: aligned[-1][name] for name in (numerator, denominator)},
        })


def _occ_channel(payload: ConfiguredPayload, spec: ChannelSpec, market: str, symbol: str) -> Channel:
    buys, sells = "opening_call_buys_lt10", "opening_call_sells_lt10"
    aligned = _aligned_metrics(payload, [buys, sells, *OCC_ATTESTATIONS])
    if not aligned or any(row[flag] != 1 for row in aligned for flag in OCC_ATTESTATIONS):
        raise ValueError("OCC input must attest customer <10, individual-equity-only and opening-only filters on every date")
    return _series_channel(
        payload, spec, market, symbol, [(row["as_of"], row[buys] - row[sells]) for row in aligned],
        unit=_unit(payload, buys), methodology="configured_licensed_occ_opening_imbalance",
        derived_metrics={"formula": "customer <10-contract opening call buys - opening call sells",
                         "population_attested": {"customer_lt10": True, "individual_equities_only": True,
                                                 "opening_only": True}})


def _metric_channel(payload: ConfiguredPayload, spec: ChannelSpec, market: str, symbol: str,
                    rule: _MetricRule, **values: Any) -> Channel:
    if rule.sum_entities:
        points, comparable = _summed_points(payload, rule.metric)
    else:
        points, comparable = _metric_points(payload, rule.metric), True
    if not points:
        raise ValueError(f"required metric {rule.metric} is missing")
    derived: dict = {"metric": rule.metric}
    if rule.context:
        context = _metric_points(payload, rule.context)
        derived[rule.context] = context[-1][1] if context else None
    return _series_channel(payload, spec, market, symbol, points, unit=_unit(payload, rule.metric),
                           status=rule.status, comparable=comparable,
                           **{"derived_metrics": derived, **values})


def _foreign_flow_channel(payload: ConfiguredPayload, spec: ChannelSpec, market: str, symbol: str) -> Channel:
    if _metric_rows(payload, "net_flow"):
        return _metric_channel(payload, spec, market, symbol, _MetricRule("net_flow", sum_entities=True))
    aligned = _aligned_metrics(payload, ["cash_flow", "futures_flow"])
    if not aligned:
        raise ValueError("requires net_flow or aligned cash_flow and futures_flow")
    latest = aligned[-1]
    return _metric_channel(
        payload, spec, market, symbol, _MetricRule("cash_flow", sum_entities=True),
        derived_metrics={"cash_flow": latest["cash_flow"], "futures_flow": latest["futures_flow"],
                         "components_as_of": latest["as_of"],
                         "formula": "cash and futures flows remain separate; current_value is cash_flow"},
        extra_limitations=["Cash and futures values are not summed because their units may differ."])


def configured_channel(payload: ConfiguredPayload, spec: ChannelSpec, market: str, symbol: str) -> Channel:
    """Build one channel from rows already passed through ``visible_rows``."""
    channel_id = spec.channel_id
    if channel_id == "us_cta":
        return _cta_channel(payload, spec, symbol)
    if channel_id == "us_risk_parity":
        return _risk_parity_channel(payload, spec, symbol)
    if channel_id == "us_balanced_funds":
        return _balanced_channel(payload, spec, symbol)
    if channel_id in {"us_leveraged_etfs", "kr_leveraged_etfs"}:
        return _leveraged_etf_channel(payload, spec, market, symbol)
    if channel_id == "us_occ_retail_options":
        return _occ_channel(payload, spec, market, symbol)
    if channel_id == "kr_vkospi_vix":
        return _ratio_channel(payload, spec, market, symbol, "vkospi", "vix")
    if channel_id == "kr_foreign_flows":
        return _foreign_flow_channel(payload, spec, market, symbol)
    if channel_id in METRIC_CHANNELS:
        return _metric_channel(payload, spec, market, symbol, METRIC_CHANNELS[channel_id])
    raise ValueError(f"no configured channel builder for {channel_id}")
