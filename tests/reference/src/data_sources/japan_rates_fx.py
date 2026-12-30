"""Official Japanese short-rate and constant-maturity JGB providers."""

from __future__ import annotations

import csv
import io
import json
import math
import urllib.parse
import urllib.request
from data_sources.http_client import urlopen
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from data_sources.observations import Observation, unavailable_observation
from data_sources.publication import (
    BojPolicyRatePublicationPolicy,
    BojTonarPublicationPolicy,
    MofJgbPublicationPolicy,
    TOKYO,
    parse_market_timestamp,
)


MOF_JGB_URL = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv"
BOJ_API_URL = "https://www.stat-search.boj.or.jp/api/v1/getDataCode"
BOJ_SERIES = {
    "tonar": {"db": "FM01", "code": "STRDCLUCON", "series_id": "TONAR",
              "name": "Uncollateralized Overnight Call Rate (average)"},
    # The basic loan rate is official short-rate context.  It is deliberately
    # identified as a proxy and never relabelled as the policy-balance rate.
    "boj_policy": {"db": "IR01", "code": "MADR1Z@D", "series_id": "BOJ_POLICY",
                   "name": "Basic Discount and Basic Loan Rate"},
}
JST = TOKYO
MOF_POLICY = MofJgbPublicationPolicy()
BOJ_TONAR_POLICY = BojTonarPublicationPolicy()
BOJ_POLICY_RATE_POLICY = BojPolicyRatePublicationPolicy()


def _as_of_instant(value: str | date | None) -> datetime:
    if value is None:
        return datetime.now(JST)
    return parse_market_timestamp(value, default_timezone=JST).astimezone(JST)


def _start_day(value: str | date | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    token = str(value).strip()
    if len(token) == 6 and token.isdigit():
        return date(int(token[:4]), int(token[4:]), 1)
    return date.fromisoformat(token[:10])


def parse_mof_jgb_csv(payload: str | bytes, *, as_of: str | date | None = None,
                      start_date: str | date | None = None) -> dict:
    """Parse official MOF constant-maturity yields with 09:30 next-day timing."""
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
    lines = text.splitlines()
    header_index = next((i for i, line in enumerate(lines) if line.startswith("Date,")), None)
    if header_index is None:
        raise ValueError("MOF JGB CSV header was not found")
    as_of_instant = _as_of_instant(as_of)
    as_of_day = as_of_instant.date()
    earliest = _start_day(start_date)
    supported_years = MOF_POLICY.calendar.supported_years
    tenors = {"2Y": "jp2y", "5Y": "jp5y", "10Y": "jp10y", "30Y": "jp30y"}
    output: dict = {target: [] for target in tenors.values()}
    for raw in csv.DictReader(io.StringIO("\n".join(lines[header_index:]))):
        try:
            observed = datetime.strptime(str(raw.get("Date") or "").strip(), "%Y/%m/%d").date()
        except ValueError:
            continue
        # The official all-history CSV begins in 1974, while the deterministic
        # publication calendar is intentionally bounded to 2000-2099.  Old or
        # future rows cannot affect the requested PIT snapshot and must not
        # invalidate every current JGB tenor.
        if (observed.year < supported_years[0] or observed.year > supported_years[1]
                or observed > as_of_day or (earliest and observed < earliest)):
            continue
        published_at = MOF_POLICY.resolve_available_at(observed).isoformat()
        published_day = datetime.fromisoformat(published_at).date()
        if datetime.fromisoformat(published_at) > as_of_instant:
            continue
        age = (as_of_day - published_day).days
        for tenor, target in tenors.items():
            try:
                if raw.get(tenor) is None:
                    continue
                value = float(raw[tenor])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(value):
                continue
            output[target].append(Observation(
                value=value, observation_date=observed.isoformat(), published_at=published_at,
                frequency="daily", units="percent", source="Japan Ministry of Finance",
                series_id=f"JP{tenor}", source_url=MOF_JGB_URL, stale=age > 4,
                age_days=age, quality="official_public",
                metadata={
                    "tenor": tenor, "fresh_days": 4,
                    "publication_policy": "15:00 JST market close; 09:30 JST next business day release",
                    "publication_quality": MOF_POLICY.policy_quality,
                    "holiday_calendar": "JapanBusinessCalendar 2000-2099; national/substitute/citizens holidays and Dec29-Jan3 closures",
                },
            ).as_dict())
    return output


def parse_boj_payload(payload: str | bytes, *, provider_key: str,
                      as_of: str | date | None = None) -> list[dict]:
    """Parse BOJ Time-Series API JSON into point-in-time observations."""
    if provider_key not in BOJ_SERIES:
        raise KeyError(f"unsupported BOJ provider key: {provider_key}")
    data = json.loads(payload)
    if int(data.get("STATUS", 0)) != 200 or not data.get("RESULTSET"):
        raise ValueError(data.get("MESSAGE") or "BOJ API returned no result set")
    spec = BOJ_SERIES[provider_key]
    result = data["RESULTSET"][0]
    dates = (result.get("VALUES") or {}).get("SURVEY_DATES") or []
    values = (result.get("VALUES") or {}).get("VALUES") or []
    as_of_instant = _as_of_instant(as_of)
    as_of_day = as_of_instant.date()
    output = []
    for raw_day, raw_value in zip(dates, values):
        if raw_value is None:
            continue
        try:
            observed = datetime.strptime(str(raw_day), "%Y%m%d").date()
            value = float(raw_value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        # TONAR and the basic-loan-rate context have separate release policies.
        policy = BOJ_TONAR_POLICY if provider_key == "tonar" else BOJ_POLICY_RATE_POLICY
        timing = policy.resolve(observed)
        published_at = timing.require_available_at().isoformat()
        published_day = datetime.fromisoformat(published_at).date()
        if datetime.fromisoformat(published_at) > as_of_instant:
            continue
        age = (as_of_day - published_day).days
        output.append(Observation(
            value=value, observation_date=observed.isoformat(), published_at=published_at,
            frequency="daily", units="percent", source="Bank of Japan Time-Series Data Search",
            series_id=spec["series_id"], source_url=(BOJ_API_URL + "?" + urllib.parse.urlencode({
                "lang": "en", "db": spec["db"], "code": spec["code"]})),
            stale=age > 4, age_days=age,
            quality="official_public" if provider_key == "tonar" else "official_public_proxy",
            metadata={
                "name": spec["name"], "database": spec["db"], "code": spec["code"],
                "fresh_days": 4,
                "publication_policy": (
                    "final TONAR around 10:00 JST next Japan business day"
                    if provider_key == "tonar" else
                    "conservative next Japan business-day end; exact historical intraday archive unavailable"),
                "publication_quality": timing.publication_quality,
                "policy_rate_semantics": ("market overnight rate" if provider_key == "tonar"
                                          else "policy context proxy; not policy-balance rate and not the BOJ operating target"),
                "display_name_zh_hant": ("無擔保隔夜拆款利率（平均）" if provider_key == "tonar"
                                         else "日本央行短端政策背景代理"),
            },
        ).as_dict())
    return output


def _fetch(url: str, timeout: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "options-intelligence-macro/1.0"})
    with urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_mof_jgb(*, as_of: str | date | None = None, timeout: int = 10,
                  start_date: str | None = None) -> dict:
    """Fetch official MOF constant-maturity JGB yields."""
    as_of_instant = _as_of_instant(as_of)
    as_of_day = as_of_instant.date()
    start = (start_date or (as_of_day - timedelta(days=3650)).strftime("%Y%m"))[:6]
    errors = {}
    output = {}
    try:
        payload = _fetch(MOF_JGB_URL, timeout)
        output = parse_mof_jgb_csv(
            payload, as_of=as_of_instant, start_date=start)
    except Exception as exc:
        errors["mof"] = str(exc)
    unavailable = unavailable_japan_mof()
    keys = ("jp2y", "jp5y", "jp10y", "jp30y")
    for key in keys:
        if not output.get(key):
            output[key] = unavailable[key]
    available_count = _available_count(output, keys)
    return {
        "status": "AVAILABLE" if available_count == len(keys) else
                  "PARTIAL" if available_count else "UNAVAILABLE",
        **output,
        "provider_health": {
            "status": "AVAILABLE" if not errors and available_count == len(keys) else
                      "PARTIAL" if available_count else "ERROR",
            "available_series": available_count, "configured_series": len(keys),
            "errors": errors, "sources": [MOF_JGB_URL],
        },
    }


def fetch_boj_rates(*, as_of: str | date | None = None, timeout: int = 10,
                    start_date: str | None = None) -> dict:
    """Fetch official BOJ TONAR and basic-loan-rate context."""
    as_of_instant = _as_of_instant(as_of)
    as_of_day = as_of_instant.date()
    start = (start_date or (as_of_day - timedelta(days=3650)).strftime("%Y%m"))[:6]
    urls = {}
    for key, spec in BOJ_SERIES.items():
        urls[key] = BOJ_API_URL + "?" + urllib.parse.urlencode(
            {"lang": "en", "db": spec["db"], "code": spec["code"], "startDate": start})
    payloads, errors = {}, {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {key: pool.submit(_fetch, url, timeout) for key, url in urls.items()}
        for key, future in futures.items():
            try:
                payloads[key] = future.result()
            except Exception as exc:
                errors[key] = str(exc)
    output = {}
    for key in BOJ_SERIES:
        if key in payloads:
            try:
                output[key] = parse_boj_payload(
                    payloads[key], provider_key=key, as_of=as_of_instant)
            except Exception as exc:
                errors[key] = str(exc)
    unavailable = unavailable_japan_boj()
    keys = ("boj_policy", "tonar")
    for key in keys:
        if not output.get(key):
            output[key] = unavailable[key]
    available_count = _available_count(output, keys)
    return {
        "status": "AVAILABLE" if available_count == len(keys) else
                  "PARTIAL" if available_count else "UNAVAILABLE",
        **output,
        "provider_health": {
            "status": "AVAILABLE" if not errors and available_count == len(keys) else
                      "PARTIAL" if available_count else "ERROR",
            "available_series": available_count, "configured_series": len(keys),
            "errors": errors, "sources": [BOJ_API_URL],
        },
    }


def _available_count(payload: dict, keys: tuple[str, ...]) -> int:
    return sum(bool(isinstance(payload.get(key), list) and any(
        row.get("status") == "AVAILABLE" for row in payload[key])) for key in keys)


def merge_japan_market(mof: dict, boj: dict) -> dict:
    """Merge independently bounded MOF and BOJ official providers."""
    unavailable = unavailable_japan_market()
    output = {
        "boj_policy": boj.get("boj_policy") or unavailable["boj_policy"],
        "tonar": boj.get("tonar") or unavailable["tonar"],
        "jp2y": mof.get("jp2y") or unavailable["jp2y"],
        "jp5y": mof.get("jp5y") or unavailable["jp5y"],
        "jp10y": mof.get("jp10y") or unavailable["jp10y"],
        "jp30y": mof.get("jp30y") or unavailable["jp30y"],
    }
    keys = ("boj_policy", "tonar", "jp2y", "jp5y", "jp10y", "jp30y")
    available_count = _available_count(output, keys)
    errors = {}
    for provider, payload in (("mof", mof), ("boj", boj)):
        for key, message in (payload.get("provider_health", {}).get("errors") or {}).items():
            errors[f"{provider}.{key}"] = message
    return {
        "status": "AVAILABLE" if available_count == len(keys) else
                  "PARTIAL" if available_count else "UNAVAILABLE",
        **output, "cross_currency_basis": unavailable["cross_currency_basis"],
        "provider_health": {
            "status": "AVAILABLE" if available_count == len(keys) and not errors else
                      "PARTIAL" if available_count else "ERROR",
            "available_series": available_count, "configured_series": len(keys),
            "errors": errors, "sources": [MOF_JGB_URL, BOJ_API_URL],
            "subproviders": {
                "mof": mof.get("provider_health", {}),
                "boj": boj.get("provider_health", {}),
            },
        },
    }


def fetch_japan_market(*, as_of: str | date | None = None, timeout: int = 10,
                       start_date: str | None = None) -> dict:
    """Fetch MOF and BOJ data concurrently for direct provider callers."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        mof_future = pool.submit(
            fetch_mof_jgb, as_of=as_of, timeout=timeout, start_date=start_date)
        boj_future = pool.submit(
            fetch_boj_rates, as_of=as_of, timeout=timeout, start_date=start_date)
        return merge_japan_market(mof_future.result(), boj_future.result())


def unavailable_japan_mof(reason: str = "Official MOF JGB provider was not fetched") -> dict:
    payload = unavailable_japan_market(reason)
    return {
        "status": "UNAVAILABLE",
        **{key: payload[key] for key in ("jp2y", "jp5y", "jp10y", "jp30y")},
        "provider_health": {"status": "UNAVAILABLE", "available_series": 0,
                            "configured_series": 4, "errors": {"mof": reason},
                            "sources": [MOF_JGB_URL]},
    }


def unavailable_japan_boj(reason: str = "Official BOJ rate provider was not fetched") -> dict:
    payload = unavailable_japan_market(reason)
    return {
        "status": "UNAVAILABLE",
        **{key: payload[key] for key in ("boj_policy", "tonar")},
        "provider_health": {"status": "UNAVAILABLE", "available_series": 0,
                            "configured_series": 2, "errors": {"boj": reason},
                            "sources": [BOJ_API_URL]},
    }


def unavailable_japan_market(reason: str = "Official Japan providers were not fetched") -> dict:
    return {
        "status": "UNAVAILABLE",
        "boj_policy": unavailable_observation("BOJ_POLICY", source="Bank of Japan", frequency="daily", units="percent", reason=reason, source_url=BOJ_API_URL),
        "tonar": unavailable_observation("TONAR", source="Bank of Japan", frequency="daily", units="percent", reason=reason, source_url=BOJ_API_URL),
        "jp2y": unavailable_observation("JP2Y", source="Japan Ministry of Finance", frequency="daily", units="percent", reason=reason, source_url=MOF_JGB_URL),
        "jp5y": unavailable_observation("JP5Y", source="Japan Ministry of Finance", frequency="daily", units="percent", reason=reason, source_url=MOF_JGB_URL),
        "jp10y": unavailable_observation("JP10Y", source="Japan Ministry of Finance", frequency="daily", units="percent", reason=reason, source_url=MOF_JGB_URL),
        "jp30y": unavailable_observation("JP30Y", source="Japan Ministry of Finance", frequency="daily", units="percent", reason=reason, source_url=MOF_JGB_URL),
        "cross_currency_basis": unavailable_observation("USDJPY_BASIS", source="Licensed basis provider", frequency="daily", units="basis points", reason="Licensed cross-currency basis provider not configured"),
        "provider_health": {"status": "UNAVAILABLE", "available_series": 0, "configured_series": 6, "errors": {"provider": reason}},
    }
