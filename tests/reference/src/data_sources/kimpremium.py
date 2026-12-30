"""KimPremium public API adapter for Korea retail-leverage context.

KimPremium is a secondary publisher.  Its API attributes the underlying series to
KOFIA FreeSIS, KSD SEIBro and Naver Finance.  This adapter therefore preserves both
the immediate publisher and the claimed original sources; it does not relabel the
payload as a direct official feed.
"""

from __future__ import annotations

from typing import Any
from collections.abc import Callable
import json
import math
from copy import deepcopy
import urllib.parse
import urllib.request
from data_sources.http_client import urlopen
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone


BASE_URL = "https://kimpremium.com"
SERIES_FIELDS = (
    "d,r2,p10,kospi,kosdaq,spx,fin,finKospi,finKosdaq,dep,derivDep,rp,col,"
    "liq,liqR,misu,r1,r1p,r1q,mcap,loan,mg,util"
)
ETF_FIELDS = (
    "d", "r2", "thermo", "thermoW", "flow", "flowW", "cumFlow", "cumFlowW"
)


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _ratio_from_percent(value: Any) -> float | None:
    value = _number(value)
    return value / 100 if value is not None else None


def _date(value: Any) -> str | None:
    text = str(value or "")
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text or None


def _fetch_json(url: str, timeout: int = 15) -> dict:
    request = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "options-intelligence-positioning/1.0 research",
    })
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_raw(base_url: str = BASE_URL, timeout: int = 15) -> tuple[dict, dict]:
    """Fetch the small summary plus columnar history used by the adapter."""
    root = base_url.rstrip("/")
    query = urllib.parse.urlencode({"fields": SERIES_FIELDS})
    summary = _fetch_json(f"{root}/api/v1/summary", timeout)
    series = _fetch_json(f"{root}/api/v1/series?{query}", timeout)
    return summary, series


def _dashboard_etf(etf: dict | None) -> dict:
    """Keep the stable chart contract and preserve forward-compatible safe extras."""
    if not isinstance(etf, dict):
        return {}
    result = {name: etf.get(name) for name in ETF_FIELDS}
    result.update({
        "anchor": etf.get("anchor"),
        "asof": etf.get("asof"),
        "kpi": etf.get("kpi") if isinstance(etf.get("kpi"), dict) else {},
        "universe": etf.get("universe") if isinstance(etf.get("universe"), list) else [],
        "osHist": etf.get("osHist") if isinstance(etf.get("osHist"), dict) else {},
    })
    known = set(ETF_FIELDS) | {"anchor", "asof", "kpi", "universe", "osHist"}
    result["extra"] = {
        key: deepcopy(value) for key, value in etf.items()
        if key not in known and isinstance(value, (str, int, float, bool, list, dict, type(None)))
    }
    result["metadata"] = {
        "external_methodology_unverified": True,
        "warning": "Undocumented upstream leverage/progress fields are preserved but not reinterpreted.",
    }
    dates = result.get("d")
    if isinstance(dates, list):
        count = len(dates)
        for name in ETF_FIELDS[1:]:
            values = result.get(name)
            if not isinstance(values, list) or len(values) != count:
                result[name] = []
    return result


def to_dashboard_payload(summary: dict, series: dict, etf: dict | None = None) -> dict:
    """Build the chart payload used by the integrated leverage dashboard.

    The payload remains explicitly Korea-only.  Other markets use their own
    positioning adapters instead of inheriting Korean retail thresholds.
    """
    data = _columns(series)
    return {
        "schema_version": "leverage-dashboard/1.0",
        "status": "available",
        "market": "KR_EQUITY",
        "as_of": _date(data["d"][-1]),
        "summary": summary,
        "series": data,
        "etf": _dashboard_etf(etf),
        "provenance": {
            "publisher": "KimPremium public API",
            "publisher_url": BASE_URL,
            "claimed_original_sources": [
                "KOFIA FreeSIS", "KSD SEIBro", "Naver Finance", "World Bank GDP"
            ],
            "access": "public_read_only_no_key",
            "refresh": (summary.get("freshness") or {}).get("updates"),
        },
        "market_scope": {
            "primary_participant": "Korean retail margin accounts",
            "thresholds_are_market_specific": True,
            "warning": "40%／45% 溫度計與 10% 爆倉日門檻只用於韓國市場。",
            "cross_market_rule": (
                "美國等機構主導市場應改用 dealer、CFTC、FINRA、基金流與波動率控制資金，"
                "不可把韓國散戶門檻直接移植。"
            ),
        },
    }


def fetch_dashboard_components(
    base_url: str = BASE_URL, timeout: int = 15, *, fetch_json: Callable | None=None,
) -> dict:
    """Fetch every public endpoint independently so one failure stays local."""
    root = base_url.rstrip("/")
    getter = fetch_json or _fetch_json
    query = urllib.parse.urlencode({"fields": SERIES_FIELDS})
    endpoints = {
        "summary": f"{root}/api/v1/summary",
        "margin_series": f"{root}/api/v1/series?{query}",
        "etf_history": f"{root}/data/etf.json",
        "health": f"{root}/api/v1/health",
        "etf_current": f"{root}/api/v1/thermo",
    }
    fetched_at = datetime.now(timezone.utc).isoformat()
    results = {}
    with ThreadPoolExecutor(max_workers=len(endpoints)) as pool:
        pending = {pool.submit(getter, url, timeout): name for name, url in endpoints.items()}
        for future in as_completed(pending):
            name = pending[future]
            try:
                results[name] = {"status": "live", "data": future.result(), "error": None,
                                 "endpoint": endpoints[name], "fetched_at": fetched_at}
            except Exception as exc:
                results[name] = {"status": "error", "data": None, "error": str(exc),
                                 "endpoint": endpoints[name], "fetched_at": fetched_at}
    return results


def fetch_dashboard_payload(
    base_url: str = BASE_URL, timeout: int = 15, *, fetch_json: Callable | None = None
) -> dict:
    """Expose a stable UI contract while retaining component-level failures."""
    components = fetch_dashboard_components(base_url, timeout, fetch_json=fetch_json)
    summary = components["summary"]["data"] or {}
    series = components["margin_series"]["data"]
    etf = components["etf_history"]["data"]
    thermo = components["etf_current"]["data"] or {}
    if series is not None:
        try:
            payload = to_dashboard_payload(summary, series, etf)
        except Exception as exc:
            components["margin_series"].update(status="error", data=None, error=str(exc))
            series = None
    if series is None:
        payload = {
            "schema_version": "leverage-dashboard/1.0", "market": "KR_EQUITY",
            "as_of": None, "summary": summary, "series": {},
            "etf": _dashboard_etf(etf),
            "provenance": {"publisher": "KimPremium public API", "publisher_url": BASE_URL,
                           "claimed_original_sources": ["KOFIA FreeSIS", "KSD SEIBro", "Naver Finance"]},
            "market_scope": {"thresholds_are_market_specific": True,
                             "warning": "40%／45% 溫度計與 10% 爆倉日門檻只用於韓國市場。"},
        }
    # /api/v1/thermo is the documented universe endpoint.  The legacy etf.json
    # remains necessary for chart history; prefer documented current snapshots.
    if isinstance(thermo.get("universe"), list):
        payload["etf"]["universe"] = thermo["universe"]
    if isinstance(thermo.get("kpi"), dict):
        payload["etf"]["kpi"] = thermo["kpi"]
    payload["etf"]["asof"] = _date(thermo.get("asof")) or payload["etf"].get("asof")
    health = components["health"]["data"] or {}
    health_status = components["health"]["status"]
    stale_days = health.get("stale_days")
    if health_status == "live" and stale_days is not None and stale_days > 10:
        health_status = "stale"
    payload["data_health"] = {
        "status": health_status,
        "as_of": _date(health.get("asof")),
        "latest_successful_update": health.get("generated"),
        "stale_days": health.get("stale_days") if health else None,
        "refresh_frequency": "3x/day Beijing time; endpoint-level dates are retained when exposed",
        "missing_fields": [],
        "endpoints": ["/api/v1/summary", "/api/v1/health", "/api/v1/thermo", "/api/v1/series", "/data/etf.json"],
        "error": components["health"]["error"],
    }
    payload["component_status"] = {
        name: {key: item.get(key) for key in ("status", "error", "endpoint", "fetched_at")}
        for name, item in components.items()
    }
    available = sum(item["status"] == "live" for item in components.values())
    payload["status"] = "AVAILABLE" if available == len(components) else ("PARTIAL" if available else "UNAVAILABLE")
    payload["methodology"] = {
        "r2": "margin balance / investor deposits",
        "leverage_thermometer": "(margin balance + leveraged-ETF cumulative net creation @ historical cost) / investor deposits",
        "forced_liquidation_ratio": "daily forced liquidation / unpaid balance",
        "etf_capital_flow": "creation/redemption at historical NAV cost; not total AUM change",
    }
    return payload


def _columns(series: dict) -> dict[str, list]:
    data = series.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("d"), list):
        raise ValueError("KimPremium series 缺少 columnar data.d")
    row_count = len(data["d"])
    if row_count == 0:
        raise ValueError("KimPremium series 沒有資料列")
    for name, values in data.items():
        if not isinstance(values, list) or len(values) != row_count:
            raise ValueError(f"KimPremium series 欄位長度不一致: {name}")
    return data


def _history(data: dict, field: str, *, window: int | None = None) -> list[float]:
    values = data.get(field, [])
    if window:
        values = values[-window:]
    return [value for value in (_number(item) for item in values[:-1]) if value is not None]


def _latest(data: dict, field: str) -> float | None:
    values = data.get(field, [])
    return _number(values[-1]) if values else None


def to_observations(summary: dict, series: dict) -> list[dict]:
    """Convert KimPremium fields into the existing positioning observation schema."""
    data = _columns(series)
    as_of = _date(data["d"][-1])
    source: dict = {
        "as_of": as_of,
        "frequency": "daily",
        "source_id": "kimpremium_public_api",
        "observed_or_proxy": "secondary_publisher_aggregate",
        "risk_direction": "higher_is_more_leveraged",
        "source_lineage": {
            "publisher": "KimPremium public API",
            "claimed_original_sources": [
                "KOFIA FreeSIS", "KSD SEIBro", "Naver Finance"
            ],
        },
        "limitations": [
            "這是 KimPremium 公開 API 的二次發布，不是本專案直接連接 KOFIA、KSD 或 Naver。",
            "不同底層序列可能有不同發布時點；保留 API 的共同 as-of，不推定盤中同步。",
            "此組指標描述韓國散戶融資結構，不應直接套用到散戶占比較低的市場。",
        ],
    }

    r2 = _latest(data, "r2")
    fin = _latest(data, "fin")
    dep = _latest(data, "dep")
    p10 = _latest(data, "p10")
    observations = [{
        **source,
        "metric_id": "kr.retail_margin_to_deposits",
        "participant": "korea_retail_margin_accounts",
        "channel": "margin_financing",
        "value": _ratio_from_percent(r2),
        "unit": "ratio",
        "numerator": fin,
        "denominator": dep,
        "history": [value / 100 for value in _history(data, "r2", window=2520)],
        "provider_percentile_10y": _ratio_from_percent(p10),
        "components": {
            "margin_financing_trillion_krw": fin,
            "investor_deposits_trillion_krw": dep,
            "reported_r2_percent": r2,
            "reported_10y_percentile": p10,
        },
    }]

    metric_specs = [
        ("fin", "kr.margin_financing_balance", "korea_retail_margin_accounts",
         "margin_financing", "trillion_KRW", 1.0, "higher_is_more_leveraged"),
        ("dep", "kr.investor_deposits", "korea_retail_cash",
         "funding_capacity", "trillion_KRW", 1.0, "higher_is_more_funding_capacity"),
        ("liq", "kr.forced_liquidation_daily", "korea_retail_margin_accounts",
         "forced_liquidation", "hundred_million_KRW", 1.0, "higher_is_more_stress"),
        ("liqR", "kr.forced_liquidation_to_unsettled", "korea_retail_margin_accounts",
         "forced_liquidation", "ratio", 0.01, "higher_is_more_stress"),
        ("r1", "kr.margin_to_market_cap_total", "korea_retail_margin_accounts",
         "market_capacity", "ratio", 0.01, "higher_is_more_leveraged"),
        ("r1p", "kr.kospi_margin_to_market_cap", "korea_retail_margin_accounts",
         "market_capacity", "ratio", 0.01, "higher_is_more_leveraged"),
        ("r1q", "kr.kosdaq_margin_to_market_cap", "korea_retail_margin_accounts",
         "market_capacity", "ratio", 0.01, "higher_is_more_leveraged"),
        ("mg", "kr.kospi_market_cap_to_gdp", "korea_equity_market",
         "valuation", "ratio", 0.01, "higher_is_more_expensive"),
        ("util", "kr.credit_supply_to_broker_equity", "korea_brokers",
         "credit_supply_capacity", "ratio", 0.01, "higher_is_less_spare_capacity"),
    ]
    for field, metric_id, participant, channel, unit, scale, direction in metric_specs:
        latest = _latest(data, field)
        if latest is None:
            continue
        observations.append({
            **source,
            "metric_id": metric_id,
            "participant": participant,
            "channel": channel,
            "value": latest * scale,
            "unit": unit,
            "risk_direction": direction,
            "history": [
                value * scale for value in _history(data, field, window=2520)
            ],
            "history_window": "2520_trading_days_max",
        })

    total_intensity = next(
        (item for item in observations
         if item["metric_id"] == "kr.margin_to_market_cap_total"), None
    )
    market_cap = _latest(data, "mcap")
    if total_intensity is not None and market_cap is not None:
        total_intensity["numerator"] = fin
        total_intensity["denominator"] = market_cap
        total_intensity["components"] = {
            "margin_financing_trillion_krw": fin,
            "equity_market_cap_trillion_krw": market_cap,
        }

    thermo = summary.get("leverage_thermometer") or {}
    thermo_value = _number(thermo.get("value"))
    if thermo_value is not None:
        observations.append({
            **source,
            "metric_id": "kr.retail_leverage_thermometer",
            "participant": "korea_retail_leveraged_products",
            "channel": "margin_and_leveraged_etf",
            "as_of": _date(thermo.get("asof")) or as_of,
            "value": thermo_value / 100,
            "unit": "ratio",
            "components": {
                "reported_percent": thermo_value,
                "borrowing_weighted_percent": _number(thermo.get("weighted")),
                "anchor": _date(thermo.get("anchor")),
                "formula": thermo.get("note"),
            },
            "limitations": source["limitations"] + [
                "槓桿 ETF 修正以現存 ETF universe 與錨定日累計申贖估計，存在 survivorship bias，宜視為下限。",
                "40%／45% 是 KimPremium 的韓國市場監控門檻，不是跨市場通用風險閾值。",
            ],
        })

    liquidation = summary.get("forced_liquidation") or {}
    liq5d = _number(liquidation.get("liq_5d_bn_krw"))
    if liq5d is not None:
        observations.append({
            **source,
            "metric_id": "kr.forced_liquidation_5d_mean",
            "participant": "korea_retail_margin_accounts",
            "channel": "forced_liquidation",
            "value": liq5d,
            # The upstream JSON key says ``bn_krw`` but the publisher's chart
            # and Korean source unit are 억원 (KRW 100 million).
            "unit": "hundred_million_KRW",
            "provider_percentile": _ratio_from_percent(liquidation.get("pct_rank")),
        })
    return observations


def fetch_observations(base_url: str = BASE_URL, timeout: int = 15) -> list[dict]:
    return to_observations(*fetch_raw(base_url, timeout))
