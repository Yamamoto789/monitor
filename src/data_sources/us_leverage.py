"""United States leverage dashboard built from official FINRA and CFTC history.

This module transfers the *questions* used by the Korea retail dashboard while
keeping US market participants, frequencies and thresholds separate.  FINRA
customer balances are monthly; CFTC TFF follows the COT calendar.  Neither source
is a public forced-liquidation feed.
"""

from __future__ import annotations

import csv
import io
import math
import urllib.request
import zipfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from statistics import mean, median, pstdev
from typing import Any
from xml.etree import ElementTree

from cftc_release_calendar import cftc_frequency
from data_sources.http_client import urlopen
from data_sources.publication import NEW_YORK as FINRA_TZ
from data_sources.publication import CftcPublicationPolicy, FinraPublicationPolicy
from market_structure import aggregate_cftc_contracts

FINRA_HISTORY_URL = (
    "https://www.finra.org/sites/default/files/2021-03/margin-statistics.xlsx"
)
CFTC_HISTORY_URL = "https://www.cftc.gov/files/dea/history/fut_fin_txt_{year}.zip"
US_EQUITY_HISTORY_QUERIES = (
    "S&P 500 CONSOLIDATED", "NASDAQ-100 CONSOLIDATED", "DJIA CONSOLIDATED",
)
_XML_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
CFTC_POLICY = CftcPublicationPolicy()
FINRA_POLICY = FinraPublicationPolicy()

def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _fetch_bytes(url: str, timeout: int = 20) -> bytes:
    request = urllib.request.Request(url, headers={
        "Accept": "*/*",
        "User-Agent": "options-intelligence-positioning/1.0 research",
    })
    with urlopen(request, timeout=timeout) as response:
        return response.read()


def parse_finra_history_xlsx(payload: bytes) -> list[dict]:
    """Parse the small official workbook with Python's standard library."""
    with zipfile.ZipFile(io.BytesIO(payload)) as workbook:
        xml = workbook.read("xl/worksheets/sheet1.xml")
    root = ElementTree.fromstring(xml)
    rows = []
    for row in root.findall(f".//{_XML_NS}row"):
        cells = {}
        for cell in row.findall(f"{_XML_NS}c"):
            ref = cell.attrib.get("r", "")
            column = "".join(char for char in ref if char.isalpha())
            inline = cell.find(f"{_XML_NS}is/{_XML_NS}t")
            value = cell.find(f"{_XML_NS}v")
            cells[column] = inline.text if inline is not None else (
                value.text if value is not None else None
            )
        date = str(cells.get("A") or "")
        if not date[:4].isdigit() or len(date) != 7:
            continue
        debit, free_cash, free_margin = map(
            _number, (cells.get("B"), cells.get("C"), cells.get("D"))
        )
        if debit is None or free_cash is None or free_margin is None:
            continue
        rows.append({
            "as_of": date,
            "debit_balance_usd": debit * 1_000_000,
            "cash_free_credit_usd": free_cash * 1_000_000,
            "margin_free_credit_usd": free_margin * 1_000_000,
        })
    if not rows:
        raise ValueError("FINRA 歷史工作簿沒有可解析資料")
    return sorted(rows, key=lambda item: item["as_of"])


def parse_cftc_history_text(text: str, contract_query: str) -> list[dict]:
    """Parse one or more official annual TFF files into a report-date time series."""
    by_date: dict = {}
    for raw in csv.DictReader(io.StringIO(text)):
        market = str(raw.get("Market_and_Exchange_Names") or "")
        if contract_query.upper() not in market.upper():
            continue
        date = str(raw.get("Report_Date_as_YYYY-MM-DD") or "")
        oi = _number(raw.get("Open_Interest_All"))
        if not date or not oi:
            continue
        item = {
            "as_of": date,
            "market_name": market.strip(),
            "open_interest": oi,
            "asset_long": _number(raw.get("Asset_Mgr_Positions_Long_All")),
            "asset_short": _number(raw.get("Asset_Mgr_Positions_Short_All")),
            "asset_spread": _number(raw.get("Asset_Mgr_Positions_Spread_All")),
            "leveraged_long": _number(raw.get("Lev_Money_Positions_Long_All")),
            "leveraged_short": _number(raw.get("Lev_Money_Positions_Short_All")),
            "leveraged_spread": _number(raw.get("Lev_Money_Positions_Spread_All")),
        }
        required = (
            "asset_long", "asset_short", "asset_spread", "leveraged_long",
            "leveraged_short", "leveraged_spread",
        )
        if any(item[name] is None for name in required):
            continue
        previous = by_date.get(date)
        if previous is None or item["open_interest"] > previous["open_interest"]:
            by_date[date] = item
    return sorted(by_date.values(), key=lambda item: item["as_of"])


def parse_cftc_history_zip(payload: bytes, contract_query: str) -> list[dict]:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = [name for name in archive.namelist() if name.lower().endswith(".txt")]
        if not names:
            raise ValueError("CFTC 歷史壓縮檔缺少文字資料")
        text = archive.read(names[0]).decode("utf-8-sig", errors="replace")
    return parse_cftc_history_text(text, contract_query)


def parse_cftc_multi_contract_history_text(
    text: str,
    contract_queries: Sequence[str] = US_EQUITY_HISTORY_QUERIES,
) -> list[dict]:
    """Aggregate S&P, Nasdaq and Dow contract families by native report date."""
    rows = []
    for query in contract_queries:
        rows.extend(parse_cftc_history_text(text, query))
    result = aggregate_cftc_contracts(rows)
    if not result:
        raise ValueError("CFTC 美國股指多合約歷史無有效資料")
    return result


def parse_cftc_multi_contract_history_zip(payload: bytes) -> list[dict]:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = [name for name in archive.namelist() if name.lower().endswith(".txt")]
        if not names:
            raise ValueError("CFTC 歷史壓縮檔缺少文字資料")
        text = archive.read(names[0]).decode("utf-8-sig", errors="replace")
    return parse_cftc_multi_contract_history_text(text)


def cftc_history_to_observations(rows: list[dict]) -> list[dict]:
    """Convert the multi-contract history into enriched channel observations."""
    from market_structure import equity_ls_beta_proxy, percentile_and_zscore

    rows = sorted(rows, key=lambda item: item["as_of"])
    if not rows:
        raise ValueError("CFTC historical aggregate is empty")
    latest = rows[-1]
    start = five_year_start([row["as_of"] for row in rows], len(rows) - 1)
    fields = (
        ("cftc.asset_manager_net_to_oi", "asset_manager_institutional", "asset_manager_net_to_oi"),
        ("cftc.leveraged_funds_net_to_oi", "leveraged_funds", "leveraged_funds_net_to_oi"),
        ("cftc.asset_manager_plus_leveraged_net_to_oi", "institutional_and_leveraged_funds", "combined_net_to_oi"),
    )
    output = []
    for metric_id, participant, field in fields:
        history = [row[field] for row in rows[start:-1] if row.get(field) is not None]
        percentile, zscore = percentile_and_zscore(latest[field], history)
        observation = {
            "metric_id": metric_id, "participant": participant,
            "channel": "equity_index_futures", "value": latest[field],
            "history": history, "as_of": latest["as_of"],
            "frequency": cftc_frequency(latest["as_of"]),
            "unit": "ratio_of_open_interest", "source_id": "cftc_historical_tff",
            "observed_or_proxy": "public_futures_positioning_proxy",
            "risk_direction": "two_sided_crowding", "contracts": latest["contracts"],
            "historical_percentile": percentile, "zscore": zscore,
            "components": {
                "gross_long_to_oi": latest["gross_long_to_oi"],
                "gross_short_to_oi": latest["gross_short_to_oi"],
                "spread_to_oi": latest["spread_to_oi"],
                "open_interest": latest["open_interest"],
            },
            "limitations": [
                "Multi-index public futures proxy; not JPM Prime Book leverage.",
                "CFTC positions follow the COT release calendar and are not intraday.",
            ],
        }
        if metric_id.endswith("plus_leveraged_net_to_oi"):
            observation["equity_ls_beta_proxy"] = equity_ls_beta_proxy(zscore)
        output.append(observation)
    return output


def fetch_cftc_historical_observations(timeout: int = 20, years: int = 6) -> list[dict]:
    """Fetch independent annual files and retain all successful history."""
    current_year = datetime.now(timezone.utc).year
    rows = []
    with ThreadPoolExecutor(max_workers=min(5, years)) as pool:
        futures = [
            pool.submit(_fetch_bytes, CFTC_HISTORY_URL.format(year=year), timeout)
            for year in range(current_year - years + 1, current_year + 1)
        ]
        for future in as_completed(futures):
            try:
                rows.extend(parse_cftc_multi_contract_history_zip(future.result()))
            except Exception:
                continue
    if not rows:
        raise ValueError("CFTC historical providers all failed")
    by_date = {row["as_of"]: row for row in rows}
    return cftc_history_to_observations(list(by_date.values()))


def five_year_start(dates: list[str], index: int) -> int:
    """First observation in (t - 5 calendar years, t], at either COT frequency."""
    from bisect import bisect_right
    day = dates[index]
    cutoff = f"{int(day[:4]) - 5:04d}{day[4:]}"
    return bisect_right(dates, cutoff, 0, index + 1)


def _window_start(window: int | list, index: int) -> int:
    return five_year_start(window, index) if isinstance(window, list) else max(0, index - window + 1)


def _rolling_percentiles(values: list[float | None], window: int | list[str]) -> list[float | None]:
    result: list = []
    for index, current in enumerate(values):
        if current is None:
            result.append(None)
            continue
        sample = [value for value in values[_window_start(window, index):index + 1]
                  if value is not None]
        below = sum(value < current for value in sample)
        equal = sum(value == current for value in sample)
        result.append((below + 0.5 * equal) / len(sample) * 100 if sample else None)
    return result


def _rolling_zscores(values: list[float | None], window: int | list[str]) -> list[float | None]:
    result: list = []
    for index, current in enumerate(values):
        sample = [
            value for value in values[_window_start(window, index):index + 1]
            if value is not None
        ]
        if current is None or not sample:
            result.append(None)
            continue
        deviation = pstdev(sample) if len(sample) > 1 else 0.0
        result.append((current - mean(sample)) / deviation if deviation else 0.0)
    return result


def _rolling_unwind(values: list[float | None], window: int | list[str]) -> tuple[list, list, list]:
    """Legacy rolling normalization retained for chart compatibility.

    It is not an episode deleveraging measure because its baseline moves.
    New summary fields below use a fixed baseline and keep debt separate from R2.
    """
    peaks: list[float | None] = []
    baselines: list[float | None] = []
    progresses: list[float | None] = []
    for index, current in enumerate(values):
        sample = [
            value for value in values[_window_start(window, index):index + 1]
            if value is not None
        ]
        if current is None or not sample:
            peaks.append(None)
            baselines.append(None)
            progresses.append(None)
            continue
        peak = max(sample)
        baseline = median(sample)
        distance = peak - baseline
        raw = (peak - current) / distance if distance > 0 else 0.0
        peaks.append(peak)
        baselines.append(baseline)
        progresses.append(min(100.0, max(0.0, raw * 100)))
    return peaks, baselines, progresses


def _fixed_normalization(values: list[float | None], dates: list[str], window: int) -> dict:
    """Return a fixed peak/baseline/current normalization for the current vintage."""
    pairs = [(day, value) for day, value in zip(dates[-window:], values[-window:])
             if value is not None]
    if len(pairs) < 3:
        return {"progress": None, "baseline": None, "baseline_date": None,
                "peak": None, "peak_date": None, "current": pairs[-1][1] if pairs else None,
                "status": "UNAVAILABLE"}
    peak_index = max(range(len(pairs)), key=lambda index: pairs[index][1])
    prior = pairs[:peak_index]
    if not prior:
        return {"progress": None, "baseline": None, "baseline_date": None,
                "peak": pairs[peak_index][1], "peak_date": pairs[peak_index][0],
                "current": pairs[-1][1], "status": "UNAVAILABLE_INVALID_BASELINE"}
    baseline = median(value for _day, value in prior)
    peak = pairs[peak_index][1]
    progress = ((peak - pairs[-1][1]) / (peak - baseline) * 100
                if peak > baseline else None)
    return {
        "progress": min(100.0, max(0.0, progress)) if progress is not None else None,
        "baseline": baseline,
        "baseline_date": prior[-1][0],
        "peak": peak,
        "peak_date": pairs[peak_index][0],
        "current": pairs[-1][1],
        "status": "AVAILABLE" if progress is not None else "UNAVAILABLE_INVALID_BASELINE",
        "methodology_version": "finra-fixed-normalization/1.0",
    }


def _unwind_stage(progress: float | None) -> str:
    if progress is None:
        return "unknown"
    if progress >= 100:
        return "positioning_normalized"
    if progress >= 80:
        return "late_deleveraging"
    if progress > 50:
        return "mid_deleveraging"
    if progress > 0:
        return "early_deleveraging"
    return "leverage_peak_or_build_up"


def _latest(values: list) -> Any:
    return values[-1] if values else None


def _finra_availability(row: dict, received: datetime | None) -> tuple[str, str]:
    if row.get("published_at"):
        return row["published_at"], "USER_SUPPLIED"
    observed = date.fromisoformat(row["as_of"] + "-01")
    estimate = FINRA_POLICY.resolve_available_at(observed)
    # Seeing the workbook proves availability now, never at an earlier guessed release.
    if received is not None and received < estimate:
        return received.isoformat(), "OBSERVED_AT_FETCH"
    return estimate.isoformat(), FINRA_POLICY.policy_quality


def _cftc_publication_date(as_of: str) -> str:
    return CFTC_POLICY.resolve_available_at(date.fromisoformat(as_of)).date().isoformat()


def _change(values: list[float | None], periods: int = 1) -> float | None:
    if len(values) <= periods:
        return None
    current, prior = values[-1], values[-periods-1]
    if current is None or not prior:
        return None
    return (current / prior - 1) * 100


def _direction(value: float | None, flat_band: float = 0.25) -> str:
    if value is None:
        return "UNAVAILABLE"
    return "RISING" if value > flat_band else "FALLING" if value < -flat_band else "STABLE"


def to_dashboard_payload(
    finra_rows: list[dict], cftc_rows: list[dict], symbol: str, *, finra_received: datetime | None = None
) -> dict:
    if finra_received is not None:
        month = finra_received.astimezone(FINRA_TZ).strftime("%Y-%m")
        finra_rows = [row for row in finra_rows if row["as_of"] < month]
    if not finra_rows and not cftc_rows:
        raise ValueError("US leverage dashboard 沒有可用歷史")
    finra_rows = sorted(finra_rows or [], key=lambda item: item["as_of"])
    finra: dict = {
        "d": [], "debit": [], "freeCash": [], "freeMargin": [], "freeTotal": [],
        "publicationDate": [], "publicationDateQuality": [], "netDebit": [], "r2": [], "p5": [], "p10": [],
        "r2ChangeMoM": [], "r2Change3M": [], "r2ChangeYoY": [], "debtChange": [],
        "creditChange": [], "drawdown12m": [], "r2Peak10y": [],
        "r2Baseline10y": [], "r2UnwindProgress10y": [],
    }
    ratios = []
    debit_values = []
    credit_values = []
    for index, row in enumerate(finra_rows):
        debit = row["debit_balance_usd"] / 1e9
        free_cash = row["cash_free_credit_usd"] / 1e9
        free_margin = row["margin_free_credit_usd"] / 1e9
        free_total = free_cash + free_margin
        ratio = debit / free_total if free_total else None
        debit_values.append(debit)
        credit_values.append(free_total)
        ratios.append(ratio)
        rolling_peak = max(debit_values[max(0, index - 11):index + 1])
        finra["d"].append(row["as_of"])
        finra_at, quality = _finra_availability(row, finra_received)
        finra["publicationDate"].append(finra_at)
        finra["publicationDateQuality"].append(quality)
        finra["debit"].append(debit)
        finra["freeCash"].append(free_cash)
        finra["freeMargin"].append(free_margin)
        finra["freeTotal"].append(free_total)
        finra["netDebit"].append(debit - free_total)
        finra["r2"].append(ratio)
        finra["debtChange"].append(
            (debit / debit_values[index - 1] - 1) * 100 if index else None
        )
        finra["creditChange"].append(
            (free_total / credit_values[index - 1] - 1) * 100 if index else None
        )
        finra["drawdown12m"].append((debit / rolling_peak - 1) * 100)
    finra["p10"] = _rolling_percentiles(ratios, 120)
    finra["p5"] = _rolling_percentiles(ratios, 60)
    finra["r2ChangeMoM"] = [
        (value / ratios[index - 1] - 1) * 100 if index and value is not None and ratios[index - 1] else None
        for index, value in enumerate(ratios)
    ]
    finra["r2Change3M"] = [
        (value / ratios[index - 3] - 1) * 100 if index >= 3 and value is not None and ratios[index - 3] else None
        for index, value in enumerate(ratios)
    ]
    finra["r2ChangeYoY"] = [
        (value / ratios[index - 12] - 1) * 100 if index >= 12 and value is not None and ratios[index - 12] else None
        for index, value in enumerate(ratios)
    ]
    (finra["r2Peak10y"], finra["r2Baseline10y"],
     finra["r2UnwindProgress10y"]) = _rolling_unwind(ratios, 120)

    cftc_rows = sorted(cftc_rows or [], key=lambda item: item["as_of"])
    cftc: dict = {
        "d": [], "publicationDate": [], "availableAt": [], "publicationDateQuality": [], "assetNet": [], "leveragedNet": [], "combinedNet": [],
        "leveragedLong": [], "leveragedShort": [], "leveragedSpread": [],
        "leveragedLongToOi": [], "leveragedShortToOi": [],
        "leveragedLongChange": [], "leveragedShortChange": [],
        "leveragedGrossChange": [], "leveragedNetChange": [],
        "assetGross": [], "leveragedGross": [], "leveragedSpreadToOi": [],
        "leveragedGrossP5y": [], "leveragedCrowdingP5y": [],
        "combinedZ5y": [], "equityLsBetaProxy": [],
        "leveragedAbsPeak5y": [], "leveragedAbsBaseline5y": [],
        "leveragedUnwindProgress5y": [],
    }
    abs_leveraged, combined_values = [], []
    errors = []
    for row in cftc_rows:
        supplied = row.get("published_at")
        try:
            if supplied:
                publication_day = released = supplied
                quality = "USER_SUPPLIED"
            else:
                timing = CFTC_POLICY.resolve(date.fromisoformat(row["as_of"]))
                released_at = timing.require_available_at()
                publication_day, released = released_at.date().isoformat(), released_at.isoformat()
                quality = timing.publication_quality
        except ValueError as exc:
            errors.append(str(exc))
            continue
        oi = row["open_interest"]
        asset_net = (row["asset_long"] - row["asset_short"]) / oi * 100
        leveraged_net = (row["leveraged_long"] - row["leveraged_short"]) / oi * 100
        cftc["d"].append(row["as_of"])
        cftc["publicationDate"].append(publication_day)
        cftc["availableAt"].append(released)
        cftc["publicationDateQuality"].append(quality)
        cftc["assetNet"].append(asset_net)
        cftc["leveragedNet"].append(leveraged_net)
        cftc["leveragedLong"].append(row["leveraged_long"])
        cftc["leveragedShort"].append(row["leveraged_short"])
        cftc["leveragedSpread"].append(row["leveraged_spread"])
        cftc["leveragedLongToOi"].append(row["leveraged_long"] / oi * 100)
        cftc["leveragedShortToOi"].append(row["leveraged_short"] / oi * 100)
        cftc["combinedNet"].append(asset_net + leveraged_net)
        combined_values.append(asset_net + leveraged_net)
        cftc["assetGross"].append(
            (row["asset_long"] + row["asset_short"]) / oi * 100
        )
        cftc["leveragedGross"].append(
            (row["leveraged_long"] + row["leveraged_short"]) / oi * 100
        )
        cftc["leveragedSpreadToOi"].append(row["leveraged_spread"] / oi * 100)
        abs_leveraged.append(abs(leveraged_net))
    for field, source in (
        ("leveragedLongChange", "leveragedLong"),
        ("leveragedShortChange", "leveragedShort"),
        ("leveragedGrossChange", "leveragedGross"),
        ("leveragedNetChange", "leveragedNet"),
    ):
        values = cftc[source]
        cftc[field] = [
            values[index] - values[index - 1] if index else None
            for index in range(len(values))
        ]
    cftc["leveragedCrowdingP5y"] = _rolling_percentiles(abs_leveraged, cftc["d"])
    cftc["leveragedGrossP5y"] = _rolling_percentiles(cftc["leveragedGross"], cftc["d"])
    cftc["combinedZ5y"] = _rolling_zscores(combined_values, cftc["d"])
    cftc["equityLsBetaProxy"] = [
        min(1.0, max(0.0, 0.5 + zscore / 6)) if zscore is not None else None
        for zscore in cftc["combinedZ5y"]
    ]
    (cftc["leveragedAbsPeak5y"], cftc["leveragedAbsBaseline5y"],
     cftc["leveragedUnwindProgress5y"]) = _rolling_unwind(abs_leveraged, cftc["d"])

    margin_percentile = _latest(finra["p10"])
    futures_percentile = _latest(cftc["leveragedCrowdingP5y"])
    score = (
        0.6 * margin_percentile + 0.4 * futures_percentile
        if margin_percentile is not None and futures_percentile is not None else None
    )
    margin_unwind = _latest(finra["r2UnwindProgress10y"])
    futures_unwind = _latest(cftc["leveragedUnwindProgress5y"])
    available = int(bool(finra_rows)) + int(bool(cftc["d"]))
    assessment = "PARTIAL" if available == 2 else "DEGRADED" if available else "UNAVAILABLE"
    native_as_ofs = ([finra["d"][-1]] if finra["d"] else []) + ([cftc["d"][-1]] if cftc["d"] else [])
    finra_mom = _latest(finra["r2ChangeMoM"])
    finra_3m = _latest(finra["r2Change3M"])
    finra_yoy = _latest(finra["r2ChangeYoY"])
    cftc_long_change = _latest(cftc["leveragedLongChange"])
    cftc_short_change = _latest(cftc["leveragedShortChange"])
    cftc_gross_change = _latest(cftc["leveragedGrossChange"])
    cftc_net_change = _latest(cftc["leveragedNetChange"])
    finra_published = finra["publicationDate"][-1] if finra["publicationDate"] else None
    finra_age = ((datetime.now(timezone.utc).date() - date.fromisoformat(finra_published[:10])).days
                 if finra_published else None)
    debt_episode = _fixed_normalization(finra["debit"], finra["d"], 120)
    r2_normalization = _fixed_normalization(finra["r2"], finra["d"], 120)
    return {
        "schema_version": "leverage-dashboard/1.0",
        "status": assessment,
        "market": "US_EQUITY",
        "symbol": symbol.upper(),
        "as_of": max(native_as_ofs, default=None),
        "provider_errors": errors,
        "summary": {
            "assessment_status": assessment,
            "available_channels": available,
            "total_channels": 10,
            "coverage_ratio": available / 10,
            "confidence": "low",
            "finra_as_of": finra["d"][-1] if finra["d"] else None,
            "cftc_as_of": cftc["d"][-1] if cftc["d"] else None,
            "retail_leverage": {
                "value": _latest(finra["r2"]),
                "mom_change_pct": finra_mom,
                "three_month_change_pct": finra_3m,
                "yoy_change_pct": finra_yoy,
                "percentile_5y": _latest(finra["p5"]),
                "percentile_10y": _latest(finra["p10"]),
                "direction": _direction(finra_3m if finra_3m is not None else finra_mom),
                "direction_1m": _direction(finra_mom),
                "direction_3m": _direction(finra_3m),
                "direction_yoy": _direction(finra_yoy),
                "margin_debt_usd": _latest(finra["debit"]) * 1e9 if finra.get("debit") else None,
                "free_credit_usd": _latest(finra["freeTotal"]) * 1e9 if finra.get("freeTotal") else None,
                "as_of": finra["d"][-1] if finra["d"] else None,
                "published_at": finra_published,
                "publication_quality": _latest(finra["publicationDateQuality"]),
                "age_days": finra_age,
                "freshness": "FRESH" if finra_age is not None and finra_age <= 45 else
                             "WARNING" if finra_age is not None and finra_age <= 70 else "STALE",
                "frequency": "monthly",
                "formula": "margin_debt / (cash_free_credit + margin_free_credit)",
                "history_months": len(finra_rows),
            },
            "margin_debt_deleveraging": {
                **debt_episode,
                "label_zh_hant": "融資餘額去槓桿進度",
                "formula": "(PeakDebt - CurrentDebt) / (PeakDebt - BaselineDebt) * 100",
                "uses_margin_debt_directly": True,
            },
            "retail_leverage_ratio_normalization": {
                **r2_normalization,
                "label_zh_hant": "散戶槓桿率正常化進度",
                "formula": "(PeakR2 - CurrentR2) / (PeakR2 - BaselineR2) * 100",
                "is_margin_debt_deleveraging": False,
                "warning": "R2 可因自由貸方餘額上升而下降，即使融資餘額未下降。",
            },
            "cftc_leveraged_funds": {
                "gross_exposure_change_pct_oi": cftc_gross_change,
                "long_reduction_contracts": max(0.0, -cftc_long_change) if cftc_long_change is not None else None,
                "short_increase_contracts": max(0.0, cftc_short_change) if cftc_short_change is not None else None,
                "short_reduction_contracts": max(0.0, -cftc_short_change) if cftc_short_change is not None else None,
                "net_position_change_pct_oi": cftc_net_change,
                "deleveraging": cftc_long_change is not None and cftc_long_change < 0,
                "gross_deleveraging": cftc_gross_change is not None and cftc_gross_change < 0,
                "bearish_short_build": cftc_short_change is not None and cftc_short_change > 0,
                "net_change_semantics": "positioning_shift_only",
                "participant_label": "CFTC Leveraged Funds",
                "not_cta": True,
                "as_of": cftc["d"][-1] if cftc["d"] else None,
                "published_at": _latest(cftc["availableAt"]),
            },
            "experimental_public_proxy": {
                "value": score if available == 2 else None,
                "enabled": available == 2,
                "label": "experimental_public_proxy",
                "components": {"FINRA_10y_percentile": 0.6, "CFTC_5y_percentile": 0.4},
                "historically_calibrated": False,
                "whole_market_measure": False,
                "warning": "只是兩個公開渠道的未校準實驗代理，不是美國整體槓桿壓力或 JPM 分數。",
            },
            "deleveraging": {
                "composite_progress": None,
                "stage": "not_assessed_insufficient_coverage",
                "margin_r2_progress": r2_normalization["progress"],
                "margin_debt_progress": debt_episode["progress"],
                "leveraged_futures_progress": None,
                "components_diverge": (
                    margin_unwind is not None and futures_unwind is not None
                    and abs(margin_unwind - futures_unwind) >= 50
                ),
                "method": "FINRA debt deleveraging uses margin debt directly; R2 is separately labelled normalization. Only CFTC long reduction is deleveraging evidence; short build is bearish positioning.",
                "windows": {"finra_months": 120, "cftc_years": 5},
                "is_jpm_proprietary_estimate": False,
                "warning": "CFTC Leveraged Funds 不是 CTA；淨倉下降不再自動視為去槓桿。",
            },
            "equity_ls_beta_proxy": _latest(cftc["equityLsBetaProxy"]),
        },
        "jpm_translation": {
            "report_method": (
                "將槓桿 ETF、零售期權、margin accounts、Equity L/S、CTA、"
                "risk parity 與長線資金供需分渠道判讀。"
            ),
            "implemented_now": [
                "FINRA margin debit / free-credit capacity and historical percentile",
                "CFTC asset-manager and leveraged-fund net/gross participation",
                "public peak/current/median deleveraging progress",
                "multi-index CFTC Equity L/S beta public proxy",
            ],
            "beta_proxy_method": (
                "0.5 + z-score / 6, clipped to 0..1; mirrors the report's mapping of "
                "zero z-score to beta 0.5 and +/-3 standard deviations to +/-0.5 beta."
            ),
            "beta_proxy_limit": (
                "本端點聚合 S&P 500、NASDAQ-100 與 DJIA consolidated families；"
                "仍只是公開期貨倉位代理，不是 JPM Prime Book。"
            ),
            "channels": [
                {"channel": "Margin accounts", "status": "已接公開資料", "source": "FINRA", "use": "存量、承載力、分位與退潮進度"},
                {"channel": "Equity L/S futures overlay", "status": "已接公開代理", "source": "CFTC TFF", "use": "net/gross、z-score 與 beta proxy"},
                {"channel": "Leveraged equity ETFs", "status": "待授權／自有 CSV", "source": "Issuer / Bloomberg / ETF dataset", "use": "AUM、市值分母、capital flow 與 mechanical rebalance"},
                {"channel": "Retail opening calls <10", "status": "待顆粒度授權", "source": "OCC granular transactions", "use": "opening buy minus opening sell"},
                {"channel": "Risk parity / balanced funds", "status": "待基金回報序列", "source": "Licensed fund indices", "use": "42日雙變量 beta；3月實現波動率／基準波動率"},
                {"channel": "CTA momentum", "status": "可由價格歷史另建", "source": "Market prices", "use": "短／長 lookback return z-score 與中性濾網"},
                {"channel": "Long-term demand / supply", "status": "公開與商業混合", "source": "ICI / Lipper / FoF / issuance", "use": "參與者年度資金供需帳"},
                {"channel": "Prime Book L/S", "status": "JPM 私有", "source": "JPM Positioning Intelligence", "use": "gross/net leverage 與客戶 L/S ratio"},
            ],
        },
        "finra": finra if finra_rows else None,
        "cftc": cftc if cftc["d"] else None,
        "provenance": {
            "publishers": ["FINRA", "U.S. Commodity Futures Trading Commission"],
            "finra_url": FINRA_HISTORY_URL,
            "cftc_url": "https://www.cftc.gov/MarketReports/CommitmentsofTraders/HistoricalCompressed/index.htm",
            "access": "official_public_no_key",
            "publication_date_policy": {
                "cftc": "official release-schedule/special-announcement exceptions; otherwise scheduled Wednesday/Friday from 2026-12-14, Friday previously",
                "finra": "FINRA says third week but provides no historical release archive; month-end + 30 days or actual workbook receipt if earlier, unless published_at is supplied",
            },
        },
        "market_scope": {
            "primary_participants": [
                "FINRA customer margin accounts", "CFTC asset managers",
                "CFTC leveraged funds",
            ],
            "thresholds_are_market_specific": True,
            "warning": "80／95 是本專案對美國自身歷史分位的研究標記，不是 FINRA 或 CFTC 官方警報。",
            "forced_liquidation_gap": (
                "美國沒有與韓國每日強平同口徑的公開彙總；月度融資收縮只能作代理，"
                "不得標成 margin call 或 forced liquidation。"
            ),
        },
    }


def fetch_dashboard_payload(symbol: str, timeout: int = 20, years: int = 6) -> dict:
    symbol = symbol.upper()
    current_year = datetime.now(timezone.utc).year
    cftc_rows, errors = [], []
    target_years = range(current_year - years + 1, current_year + 1)

    def fetch_year(year: int) -> tuple[int, list[dict]]:
        payload = _fetch_bytes(CFTC_HISTORY_URL.format(year=year), timeout)
        return year, parse_cftc_multi_contract_history_zip(payload)

    finra_rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(5, years + 1)) as pool:
        futures = {pool.submit(fetch_year, year): year for year in target_years}
        finra_future = pool.submit(
            lambda: parse_finra_history_xlsx(_fetch_bytes(FINRA_HISTORY_URL, timeout)))
        for future in as_completed(futures):
            year = futures[future]
            try:
                _, rows = future.result()
                cftc_rows.extend(rows)
            except Exception as exc:
                errors.append(f"{year}: {exc}")
        try:
            finra_rows = finra_future.result()
        except Exception as exc:
            errors.append(f"FINRA: {exc}")
    if finra_rows or cftc_rows:
        payload = to_dashboard_payload(finra_rows, cftc_rows, symbol, finra_received=datetime.now(timezone.utc))
        payload["provider_errors"].extend(errors)
        return payload
    available = 0
    return {
        "schema_version": "leverage-dashboard/1.0", "status": "DEGRADED" if available else "UNAVAILABLE",
        "market": "US_EQUITY", "symbol": symbol,
        "summary": {"assessment_status": "DEGRADED" if available else "UNAVAILABLE",
                    "available_channels": available, "total_channels": 10,
                    "coverage_ratio": available / 10, "confidence": "low" if available else "none",
                    "experimental_public_proxy": {"value": None, "label": "experimental_public_proxy", "enabled": False}},
        "finra": None, "cftc": None, "provider_errors": errors,
        "warning": "Providers failed independently; no unavailable value was replaced with zero.",
    }
