"""Korea channels built from the KimPremium dashboard payload."""

from __future__ import annotations

from typing import Any
from statistics import mean

from market_structure import finite, percent_to_ratio

from .catalog import make_channel
from .contracts import Channel, ChannelSpec, KoreaPayload


PUBLIC_CHANNEL_IDS = ("kr_margin", "kr_leveraged_etfs", "kr_stress_events", "kr_capacity")
FORCED_LIQUIDATION_EVENT_PERCENT = 10


def _clean_date(value: Any) -> str | None:
    text = str(value or "")
    return f"{text[:4]}-{text[4:6]}-{text[6:]}" if len(text) == 8 and text.isdigit() else (text or None)


def _component_status(payload: KoreaPayload, name: str, has_data: bool) -> str:
    """Channel status of one endpoint, degraded by the publisher's own health."""
    component = (payload.get("component_status") or {}).get(name)
    status = component.get("status") if isinstance(component, dict) else ("live" if has_data else "error")
    if status in {"stale", "delayed"}:
        return status
    if status != "live":
        return "error"
    health = (payload.get("data_health") or {}).get("status")
    return {"stale": "stale", "error": "delayed"}.get(health or "", "live")


def _component_error(payload: KoreaPayload, *names: str) -> list[str]:
    components = payload.get("component_status") or {}
    errors = ((components.get(name) or {}).get("error") for name in names)
    return [error for error in errors if error][:1]


def _health_notes(payload: KoreaPayload) -> list[str]:
    status = (payload.get("data_health") or {}).get("status")
    if status == "stale":
        return ["Publisher health endpoint reports stale data."]
    if status == "error":
        return ["Publisher health endpoint unavailable; values are retained as delayed."]
    return []


def _forced_liquidation_history(dates: list, amounts: list, ratios: list) -> tuple[list[dict], list[dict]]:
    """Days above the Korean ratio threshold, and days at twice the prior mean."""
    events = [{"as_of": _clean_date(day), "forced_liquidation": amount, "ratio_percent": ratio}
              for day, amount, ratio in zip(dates, amounts, ratios)
              if ratio is not None and ratio >= FORCED_LIQUIDATION_EVENT_PERCENT]
    anomalies = []
    for index, (day, value) in enumerate(zip(dates, amounts)):
        prior = [item for item in amounts[max(0, index - 5):index] if item is not None]
        rolling = mean(prior) if len(prior) >= 3 else None
        if rolling and value is not None and value >= 2 * rolling:
            anomalies.append({"as_of": _clean_date(day), "forced_liquidation": value,
                              "prior_5d_mean": rolling, "multiple": value / rolling})
    return events, anomalies


def _etf_category(name: str) -> str:
    if "单一种目" in name or "단일종목" in name:
        return "single_stock"
    if "半导体" in name or "반도체" in name:
        return "semiconductor"
    return "broad_or_sector"


def _etf_categories(universe: list[dict]) -> dict[str, dict]:
    """Category totals that count, rather than zero-fill, missing fund values."""
    grouped: dict[str, list[dict]] = {}
    for item in universe:
        grouped.setdefault(_etf_category(str(item.get("name") or "")), []).append(item)
    categories = {}
    for category, items in grouped.items():
        bucket: dict = {"funds": len(items)}
        categories[category] = bucket
        for output_name, input_name in (("aum", "aum"), ("flow_5d", "f5"), ("flow_20d", "f20")):
            observed = [value for value in (finite(item.get(input_name)) for item in items)
                        if value is not None]
            bucket[output_name] = sum(observed) if observed else None
            bucket[f"observed_{output_name}_funds"] = len(observed)
            bucket[f"missing_{output_name}_funds"] = len(items) - len(observed)
    return categories


def korea_channels(payload: KoreaPayload, specs: list[ChannelSpec], symbol: str) -> dict[str, Channel]:
    by_id = {spec.channel_id: spec for spec in specs}
    raw_series, etf = payload.get("series") or {}, payload.get("etf") or {}
    dates = raw_series.get("d") or []
    series = {name: [finite(value) for value in values or []]
              for name, values in raw_series.items() if name != "d"}
    health_notes = _health_notes(payload)

    def latest(name: str) -> float | None:
        values = series.get(name)
        return values[-1] if values else None

    def previous(name: str) -> float | None:
        values = series.get(name) or []
        return values[-2] if len(values) > 1 else None

    def channel(
        channel_id: str,
        status: str,
        methodology: str,
        as_of: str | None,
        current: float | None,
        *,
        prior: float | None = None,
        scale: float = 1,
        percentile: float | None = None,
        errors: list[str],
        limitations: list[str],
        **values: Any,
    ) -> Channel:
        if current is None and status != "error":
            status, errors = "error", errors + ["Publisher returned no current value for the latest date."]
        observed = status != "error" and current is not None
        return make_channel(
            by_id[channel_id], "KR_EQUITY", symbol, status, methodology, "daily", as_of=as_of,
            current_value=current / scale if observed and current is not None else None,
            previous_value=prior / scale if observed and prior is not None else None,
            change=(current - prior) / scale if observed and current is not None and prior is not None else None,
            percentile=percentile if observed else None, confidence="medium",
            coverage_notes=list(health_notes), limitations=errors + limitations, **values)

    margin_status = _component_status(payload, "margin_series", bool(dates))
    margin: dict = {
        "status": margin_status, "methodology": "secondary_publisher_observed",
        "as_of": _clean_date(dates[-1]) if dates else None,
        "errors": _component_error(payload, "margin_series"),
    }

    universe, etf_dates = etf.get("universe") or [], etf.get("d") or []
    etf_status = _component_status(payload, "etf_current", bool(universe))
    if etf_status == "error":
        etf_status = _component_status(payload, "etf_history", bool(etf_dates))
    etf_aum = finite((etf.get("kpi") or {}).get("aum"))

    liquidations = series.get("liq") or []
    recent_liquidations = [value for value in liquidations if value is not None][-5:]
    events, anomalies = _forced_liquidation_history(dates, liquidations, series.get("liqR") or [])

    channels = [
        channel(
            "kr_margin", current=latest("r2"), prior=previous("r2"), scale=100,
            percentile=percent_to_ratio(latest("p10")), unit="ratio", **margin,
            derived_metrics={
                "margin_balance_trillion_krw": latest("fin"),
                "investor_deposits_trillion_krw": latest("dep"),
                "r2": percent_to_ratio(latest("r2")),
                "margin_to_market_cap": percent_to_ratio(latest("r1")),
                "kospi_margin": latest("finKospi"), "kosdaq_margin": latest("finKosdaq"),
                "formula": "margin balance / investor deposits",
            },
            limitations=["KimPremium is a secondary publisher; field-level native dates are not exposed by the publisher."]),
        channel(
            "kr_leveraged_etfs", etf_status, "secondary_publisher_observed_and_estimated",
            _clean_date(etf.get("asof") or (etf_dates[-1] if etf_dates else None)), etf_aum,
            unit="trillion_KRW", errors=_component_error(payload, "etf_current", "etf_history"),
            derived_metrics={
                "universe": universe, "categories": _etf_categories(universe),
                "daily_flow_series": etf.get("flow"), "cumulative_flow_series": etf.get("cumFlow"),
                "aum": etf_aum, "overseas_aum_history": etf.get("osHist") or {},
                "historical_peak": None, "baseline": None, "deleveraging_progress": None,
                "historical_aum_status": "unavailable_for_full_universe",
            },
            limitations=["Current-universe survivorship bias makes the flow adjustment a lower-bound estimate.",
                         "Full-universe historical AUM is not exposed; peak/baseline/progress remain unavailable."]),
        channel(
            "kr_stress_events", current=latest("liq"), prior=previous("liq"),
            unit="hundred_million_KRW", **margin,
            derived_metrics={
                "daily_forced_liquidation": latest("liq"),
                "five_day_average": mean(recent_liquidations) if recent_liquidations else None,
                "unpaid_balance_trillion_krw": latest("misu"),
                "forced_liquidation_to_unpaid": percent_to_ratio(latest("liqR")),
                "historical_events": events, "large_daily_anomalies": anomalies,
            },
            limitations=["10% event threshold is Korea-specific."]),
        channel(
            "kr_capacity", current=latest("dep"), prior=previous("dep"), unit="trillion_KRW", **margin,
            derived_metrics={
                "investor_deposits": latest("dep"), "broker_credit_supply": latest("loan"),
                "credit_supply_to_broker_equity": percent_to_ratio(latest("util")),
                "market_cap_to_nominal_gdp": percent_to_ratio(latest("mg")),
                "leverage_to_market_cap": percent_to_ratio(latest("r1")),
            },
            limitations=["Market-cap/GDP is a separate valuation/capacity confirmation, not a leverage score."]),
    ]
    return {item["channel_id"]: item for item in channels}
