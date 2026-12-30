"""Leverage stock, flow, freshness and forced-flow evidence."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from cftc_release_calendar import cftc_frequency
from data_sources.us_leverage import five_year_start
from market_calendar import is_us_session, last_completed_us_session
from mechanical import load_parameters
from mechanical.metrics import metric, percentile, sample_rank, weighted


def assess_freshness(published_at: str | None, policy: dict, *, now: datetime | None = None) -> dict:
    fresh_days = int(policy["fresh_days"])
    warning_days = int(policy["warning_days"])
    stale_days = int(policy["stale_days"])
    if not published_at:
        return {
            "score": 0.0,
            "status": "UNAVAILABLE",
            "stale": True,
            "age_days": None,
            "frequency": policy["frequency"],
            "effective_weight_multiplier": 0.0,
            "policy": policy,
        }
    try:
        now = now or datetime.now(timezone.utc)
        day = date.fromisoformat(published_at[:10])
        age = (now.astimezone(ZoneInfo("America/New_York")).date() - day).days
        if len(published_at) > 10:
            published = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
            if published.tzinfo is None:
                raise ValueError("Timestamp requires timezone")
            day = published.astimezone(ZoneInfo("America/New_York")).date()
            age = (now - published).days
        if age < 0:
            return {**assess_freshness(None, policy), "status": "FUTURE"}
        if policy["frequency"] == "daily":
            last = last_completed_us_session(now)
            age = sum(is_us_session(day + timedelta(days=i)) for i in range(1, (last - day).days + 1))
    except (TypeError, ValueError):
        return {**assess_freshness(None, policy), "status": "INVALID_DATE"}
    status = (
        "FRESH"
        if age <= fresh_days
        else "WARNING"
        if age <= warning_days
        else "STALE"
        if age <= stale_days
        else "EXPIRED"
    )
    multiplier = {"FRESH": 1.0, "WARNING": 0.75, "STALE": 0.25, "EXPIRED": 0.0}[status]
    score = {"FRESH": 100.0, "WARNING": 70.0, "STALE": 30.0, "EXPIRED": 0.0}[status]
    return {
        "score": score,
        "status": status,
        "stale": status in {"STALE", "EXPIRED"},
        "age_days": age,
        "frequency": policy["frequency"],
        "effective_weight_multiplier": multiplier,
        "policy": policy,
    }


def calculate_leverage_layers(
    leverage: dict | None, etf: dict, price_deleveraging: dict, freshness: dict | None = None
) -> dict:
    leverage = leverage or {}
    finra = leverage.get("finra") or {}
    cftc = leverage.get("cftc") or {}
    retail = (leverage.get("summary") or {}).get("retail_leverage") or {}
    cftc_summary = (leverage.get("summary") or {}).get("cftc_leveraged_funds") or {}
    freshness = freshness or load_parameters()["freshness"]
    finra_freshness = assess_freshness(retail.get("published_at"), freshness["finra"])
    cftc_freshness = assess_freshness(cftc_summary.get("published_at"), freshness["cftc"])
    if cftc_summary.get("as_of"):
        cftc_freshness["frequency"] = cftc_frequency(cftc_summary["as_of"])
    etf_freshness = assess_freshness(etf.get("published_at"), freshness["leveraged_etf"])
    if etf_freshness["effective_weight_multiplier"] and etf.get("as_of"):
        observation = assess_freshness(etf["as_of"], freshness["leveraged_etf"])
        if observation["effective_weight_multiplier"] <= etf_freshness["effective_weight_multiplier"]:
            etf_freshness = observation
    dates = cftc.get("d") or []
    start = five_year_start(dates, len(dates) - 1) if dates else 0
    quality = {"finra": finra_freshness, "cftc": cftc_freshness, "leveraged_etf": etf_freshness}
    return {
        "leverage_stock": _stock(retail, finra, cftc, etf, quality),
        "leverage_flow": _flow(retail, cftc, etf, quality, start),
        "forced_flow": _forced(cftc, cftc_summary, etf, price_deleveraging, quality, start),
        "cftc_positioning": cftc_summary,
        "retail_leverage": retail,
    }


def _stock(retail: dict, finra: dict, cftc: dict, etf: dict, quality: dict) -> dict:
    stock_parts = {
        "retail_leverage_ratio": retail.get("percentile_10y"),
        "leveraged_funds_gross": (cftc.get("leveragedGrossP5y") or [None])[-1],
        "leveraged_etf_gross_exposure": None,
    }
    if etf.get("status") == "AVAILABLE":
        stock_parts["leveraged_etf_gross_exposure"] = (etf.get("leverage_stock") or {}).get(
            "gross_exposure_percentile"
        )
    stock_weights = {
        "retail_leverage_ratio": 0.50 * quality["finra"]["effective_weight_multiplier"],
        "leveraged_funds_gross": 0.30 * quality["cftc"]["effective_weight_multiplier"],
        "leveraged_etf_gross_exposure": 0.20 * quality["leveraged_etf"]["effective_weight_multiplier"],
    }
    stock_score, stock_missing = weighted(stock_parts, stock_weights)
    return {
        **metric(
            stock_score,
            retail.get("direction", "UNAVAILABLE"),
            None,
            as_of=retail.get("as_of"),
            history=len(finra.get("d") or []),
            source="FINRA + CFTC + configured LETF",
            stale=quality["finra"]["stale"] and quality["cftc"]["stale"],
        ),
        "components": stock_parts,
        "missing": stock_missing,
        "effective_weights": stock_weights,
        "freshness": quality,
    }


def _flow(retail: dict, cftc: dict, etf: dict, quality: dict, start: int) -> dict:
    retail_change = retail.get("three_month_change_pct")
    gross_changes = cftc.get("leveragedGrossChange") or []
    gross_change = gross_changes[-1] if gross_changes else None
    gross_scale = [abs(value) for value in gross_changes[start:] if value is not None]
    gross_flow = None
    if gross_change is not None and gross_scale:
        rank = sample_rank(abs(gross_change), gross_scale)
        gross_flow = rank if gross_change > 0 else -rank if gross_change < 0 else 0
    retail_flow = None if retail_change is None else max(-100, min(100, retail_change * 10))
    etf_flow = etf.get("capital_flow_signal") if etf.get("status") == "AVAILABLE" else None
    etf_confidence = etf.get("confidence") or {}
    if not etf_confidence and etf.get("underlyings"):
        target_key = etf.get("target_underlying_key")
        target_row: dict = next((row for row in etf["underlyings"] if row.get("underlying_key") == target_key), {})
        etf_confidence = target_row.get("confidence") or {}
    flow_parts = {
        "finra_margin_change": retail_flow,
        "cftc_gross_change": gross_flow,
        "letf_capital_flow": etf_flow,
    }
    flow_weights = {
        "finra_margin_change": 0.40 * quality["finra"]["effective_weight_multiplier"],
        "cftc_gross_change": 0.35 * quality["cftc"]["effective_weight_multiplier"],
        "letf_capital_flow": (
            0.25
            * quality["leveraged_etf"]["effective_weight_multiplier"]
            * float(etf_confidence.get("coverage", etf.get("capital_flow_coverage") or 0.0))
            * float(etf_confidence.get("source_quality", 1.0))
        ),
    }
    leverage_flow_signal, _ = weighted(flow_parts, flow_weights, low=-100)
    return {
        "signal": leverage_flow_signal,
        "direction": "ADDING"
        if leverage_flow_signal is not None and leverage_flow_signal > 10
        else "WITHDRAWING"
        if leverage_flow_signal is not None and leverage_flow_signal < -10
        else "STABLE"
        if leverage_flow_signal is not None
        else "UNAVAILABLE",
        "retail_ratio_change_3m_pct": retail_change,
        "leveraged_funds_gross_change_pct_oi": gross_change,
        "estimated_letf_net_capital_flow_usd": etf.get("estimated_net_capital_flow_usd"),
        "letf_creation_redemption_coverage": etf.get("capital_flow_coverage"),
        "components": flow_parts,
        "effective_weights": flow_weights,
        "missing": [name for name, value in flow_parts.items() if value is None],
        "state_is_separate_from_confidence": True,
        "stale_reduces_weight_not_component_value": True,
    }


def eligible_etf(etf: dict, quality: dict) -> dict:
    if etf.get("status") != "AVAILABLE":
        return {}
    freshness = quality.get("leveraged_etf")
    return {} if freshness and not freshness["effective_weight_multiplier"] else etf


def current_rebalance(etf: dict, quality: dict) -> dict:
    rebalance = eligible_etf(etf, quality).get("current_day_estimated_rebalance") or {}
    return rebalance if rebalance.get("status") == "AVAILABLE" else {}


def _forced(
    cftc: dict, cftc_summary: dict, etf: dict, price_deleveraging: dict, quality: dict, start: int
) -> dict:
    long_changes = cftc.get("leveragedLongChange") or []
    long_change = long_changes[-1] if long_changes else None
    long_reductions = [max(0, -value) for value in long_changes[start:] if value is not None]
    long_reduction_score = None
    if long_change is not None and quality["cftc"]["effective_weight_multiplier"]:
        long_reduction_score = percentile(-long_change, long_reductions) if long_change < 0 else 0
    etf_current = current_rebalance(etf, quality)
    forced_parts = {
        "cftc_long_reduction": long_reduction_score,
        "volatility_stress_confirmation": (price_deleveraging.get("vol_var") or {}).get("score"),
        "risk_appetite_stress_confirmation": (price_deleveraging.get("risk_appetite") or {}).get("score"),
        "leveraged_etf_current_day_rebalance": etf_current.get("sell_pressure_percentile"),
    }
    forced_score, forced_missing = weighted(
        forced_parts,
        {
            "cftc_long_reduction": 0.35,
            "volatility_stress_confirmation": 0.25,
            "risk_appetite_stress_confirmation": 0.25,
            "leveraged_etf_current_day_rebalance": 0.15,
        },
    )
    return {
        **metric(
            forced_score,
            "ACTIVE"
            if forced_score is not None and forced_score >= 50
            else "LIMITED"
            if forced_score is not None
            else "UNAVAILABLE",
            None,
            as_of=cftc_summary.get("as_of"),
            history=len(cftc.get("d") or []),
            source="CFTC long reduction + price stress confirmations",
        ),
        "components": forced_parts,
        "missing": forced_missing,
        "observed_forced_liquidation": False,
        "warning": "CFTC long reduction is deleveraging evidence, not proof of forced liquidation.",
    }
