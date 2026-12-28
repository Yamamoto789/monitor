"""Public Cboe volatility indices and standard-month VX settlements."""

from __future__ import annotations

import csv
import io
import math
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from data_sources.http_client import urlopen
from data_sources.observations import Observation, unavailable_observation
from data_sources.publication import is_available_at

CBOE_INDEX_HISTORY = {
    "VIX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
    "VIX3M": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
}
CBOE_SETTLEMENT_PAGE = (
    "https://www.cboe.com/markets/us/futures/market-statistics/settlement/futures/daily"
)
CBOE_SETTLEMENT_CSV = (
    "https://www-api.cboe.com/us/futures/market_statistics/settlement/csv"
)
USER_AGENT = "options-intelligence-macro/1.0"
MONTHLY_VX_SYMBOL = re.compile(r"^VX/[FGHJKMNQUVXZ]\d{1,2}$")


def select_standard_monthly_vx(contracts: list[dict], as_of: str | date,
                               count: int = 3) -> list[dict]:
    """Select unexpired standard monthly VX contracts; weekly VX is excluded."""
    day = str(as_of)[:10]
    eligible = []
    for row in contracts:
        expiry = str(row.get("expiration") or row.get("expiry") or "")[:10]
        symbol = str(row.get("symbol") or "").upper()
        is_weekly = bool(row.get("is_weekly")) or "VXW" in symbol or row.get("contract_type") == "weekly"
        observed = str(row.get("observation_date") or "")[:10]
        published = str(row.get("published_at") or "")[:10]
        settlement = row.get("settlement") if row.get("settlement") is not None else row.get("price")
        try:
            if settlement is None:
                continue
            settlement = float(settlement)
            datetime.strptime(expiry, "%Y-%m-%d")
            if not math.isfinite(settlement) or settlement <= 0:
                continue
            if published and len(str(as_of)) > 10 and not is_available_at(row["published_at"], as_of):
                continue
        except (TypeError, ValueError):
            continue
        if ((not observed or observed <= day) and (not published or published <= day)
                and not is_weekly and expiry >= day):
            eligible.append({**row, "expiration": expiry, "settlement": settlement,
                             "standard_monthly": True})
    latest = max((str(row.get("observation_date") or "")[:10] for row in eligible), default="")
    curve = {row["expiration"]: row for row in eligible
             if str(row.get("observation_date") or "")[:10] == latest}
    return [curve[key] for key in sorted(curve)[:count]]


def _fetch_text(url: str, *, timeout: int) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8-sig", errors="replace")


def parse_cboe_index_history(series_id: str, payload: str | bytes, *,
                             as_of: str | date | None = None) -> list[dict]:
    """Parse Cboe's official VIX/VIX3M daily-history CSV."""
    if series_id not in CBOE_INDEX_HISTORY:
        raise KeyError(f"unsupported Cboe volatility index: {series_id}")
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
    as_of_day = date.fromisoformat(str(as_of or datetime.now(timezone.utc).date())[:10])
    rows = []
    for raw in csv.DictReader(io.StringIO(text)):
        try:
            observed = datetime.strptime(str(raw.get("DATE") or "").strip(), "%m/%d/%Y").date()
            if raw.get("CLOSE") is None:
                continue
            value = float(raw["CLOSE"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value) or value <= 0 or observed > as_of_day:
            continue
        age = (as_of_day - observed).days
        rows.append(Observation(
            value=value, observation_date=observed.isoformat(), published_at=observed.isoformat(),
            frequency="daily", units="index points", source="Cboe Global Indices",
            series_id=series_id, source_url=CBOE_INDEX_HISTORY[series_id],
            stale=age > 4, age_days=age, quality="official_public_close",
            metadata={
                "field": "CLOSE", "publication_policy": "official daily close; date-granularity",
                "fresh_days": 4,
            },
        ).as_dict())
    return sorted(rows, key=lambda row: row["observation_date"])


def parse_cboe_vx_settlements(payload: str | bytes, *, observation_date: str | date,
                              as_of: str | date | None = None) -> list[dict]:
    """Parse one official CFE settlement CSV and classify weekly/monthly VX."""
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
    observed = str(observation_date)[:10]
    age = (date.fromisoformat(str(as_of or observed)[:10]) - date.fromisoformat(observed)).days
    rows = []
    for raw in csv.DictReader(io.StringIO(text)):
        symbol = str(raw.get("Symbol") or "").strip().upper()
        if str(raw.get("Product") or "").strip().upper() != "VX":
            continue
        try:
            expiry = date.fromisoformat(str(raw.get("Expiration Date") or "").strip()).isoformat()
            if raw.get("Price") is None:
                continue
            settlement = float(raw["Price"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(settlement) or settlement <= 0 or age < 0:
            continue
        is_monthly = bool(MONTHLY_VX_SYMBOL.fullmatch(symbol))
        rows.append({
            "symbol": symbol, "expiration": expiry, "settlement": settlement,
            "is_weekly": not is_monthly,
            "contract_type": "standard_monthly" if is_monthly else "weekly",
            "observation_date": observed, "published_at": observed,
            "frequency": "daily settlement", "units": "index points",
            "source": "Cboe Futures Exchange (CFE)", "series_id": symbol,
            "source_url": CBOE_SETTLEMENT_CSV, "stale": age > 4, "age_days": age,
            "quality": "official_public_settlement", "status": "AVAILABLE",
            "metadata": {
                "product": "VX", "publication_policy": "official daily settlement; date-granularity",
                "fresh_days": 4,
            },
        })
    return rows


def _latest_settlement_date(page: str) -> date:
    match = re.search(r"Settlement Prices for.{0,100}?(\d{4}-\d{2}-\d{2})", page, re.DOTALL)
    if not match:
        raise ValueError("Cboe settlement page did not expose its latest settlement date")
    return date.fromisoformat(match.group(1))


def _fetch_vx_contracts(page: str, *, as_of: date, timeout: int) -> list[dict]:
    target = min(as_of, _latest_settlement_date(page))
    # The page can advertise the current trade date before its CSV is populated.
    # Probe nearby dates concurrently so a missing latest file does not consume
    # one full network round-trip per day and breach the Macro global deadline.
    for offsets in (range(3), range(3, 10)):
        with ThreadPoolExecutor(max_workers=len(offsets)) as pool:
            futures = {}
            for offset in offsets:
                observed = target - timedelta(days=offset)
                url = CBOE_SETTLEMENT_CSV + "?" + urllib.parse.urlencode(
                    {"dt": observed.isoformat()})
                futures[pool.submit(_fetch_text, url, timeout=timeout)] = observed
            candidates = []
            for future, observed in futures.items():
                try:
                    contracts = parse_cboe_vx_settlements(
                        future.result(), observation_date=observed, as_of=as_of)
                except Exception:
                    continue
                if select_standard_monthly_vx(contracts, observed):
                    candidates.append((observed, contracts))
        if candidates:
            return max(candidates, key=lambda item: item[0])[1]
    return []


def fetch_cboe_indices(*, as_of: str | date | None = None, timeout: int = 10) -> dict:
    """Fetch the core VIX/VIX3M histories without waiting for VX settlements."""
    as_of_day = date.fromisoformat(str(as_of or datetime.now(timezone.utc).date())[:10])
    errors = []
    payloads = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            name: pool.submit(_fetch_text, url, timeout=timeout)
            for name, url in CBOE_INDEX_HISTORY.items()
        }
        for name, future in futures.items():
            try:
                payloads[name] = future.result()
            except Exception as exc:
                errors.append(f"{name}: {exc}")

    output = {}
    for series_id in CBOE_INDEX_HISTORY:
        if series_id in payloads:
            output[series_id.lower()] = parse_cboe_index_history(
                series_id, payloads[series_id], as_of=as_of_day
            )
        else:
            output[series_id.lower()] = [unavailable_observation(
                series_id, source="Cboe", frequency="daily", units="index points",
                reason="; ".join(errors) or "Cboe index history unavailable",
                source_url=CBOE_INDEX_HISTORY[series_id],
            )]

    available_indices = all(any(row.get("status") == "AVAILABLE" for row in output[key])
                            for key in ("vix", "vix3m"))
    return {
        "status": "AVAILABLE" if available_indices else "UNAVAILABLE",
        "reason": "; ".join(errors) if errors else None,
        **output,
    }


def fetch_cboe_vx(*, as_of: str | date | None = None, timeout: int = 10) -> dict:
    """Fetch the latest eligible official CFE standard-month VX curve."""
    as_of_day = date.fromisoformat(str(as_of or datetime.now(timezone.utc).date())[:10])
    errors = []
    contracts = []
    try:
        page = _fetch_text(CBOE_SETTLEMENT_PAGE, timeout=timeout)
        contracts = _fetch_vx_contracts(page, as_of=as_of_day, timeout=timeout)
    except Exception as exc:
        errors.append(f"VX settlements: {exc}")
    monthly = select_standard_monthly_vx(contracts, as_of or as_of_day)
    if len(monthly) < 3 and not errors:
        errors.append("VX settlements: fewer than three standard-month contracts were available")
    return {
        "status": "AVAILABLE" if len(monthly) >= 3 else "UNAVAILABLE",
        "reason": "; ".join(errors) if errors else None,
        "vx_contracts": contracts,
        "historical_roll_rule": "ACTUAL_CFE_STANDARD_MONTH_CONTRACTS_ORDERED_BY_EXPIRY",
    }


def merge_cboe_volatility(indices: dict, vx: dict) -> dict:
    """Merge independently bounded core-index and optional VX provider results."""
    reasons = [item["reason"] for item in (indices, vx) if item.get("reason")]
    index_available = indices.get("status") == "AVAILABLE"
    vx_available = vx.get("status") == "AVAILABLE"
    return {
        "status": "AVAILABLE" if index_available and vx_available else
                  "PARTIAL" if index_available or vx_available else "UNAVAILABLE",
        "reason": "; ".join(reasons) if reasons else None,
        "vix": indices.get("vix") or unavailable_vx("Cboe VIX history unavailable")["vix"],
        "vix3m": indices.get("vix3m") or unavailable_vx("Cboe VIX3M history unavailable")["vix3m"],
        "vx_contracts": vx.get("vx_contracts") or [],
        "historical_roll_rule": vx.get("historical_roll_rule") or "UNAVAILABLE_NOT_INFERRED",
        "move": {"status": "UNAVAILABLE", "reason": "Licensed MOVE provider not configured"},
    }


def fetch_cboe_volatility(*, as_of: str | date | None = None, timeout: int = 10) -> dict:
    """Fetch indices and VX concurrently for direct provider callers."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        index_future = pool.submit(fetch_cboe_indices, as_of=as_of, timeout=timeout)
        vx_future = pool.submit(fetch_cboe_vx, as_of=as_of, timeout=timeout)
        return merge_cboe_volatility(index_future.result(), vx_future.result())


def unavailable_vx(reason: str = "Cboe public volatility data was not fetched") -> dict:
    return {
        "status": "UNAVAILABLE", "reason": reason,
        "vix": [unavailable_observation("VIX", source="Cboe", frequency="daily",
                                         units="index points", reason=reason)],
        "vix3m": [unavailable_observation("VIX3M", source="Cboe", frequency="daily",
                                           units="index points", reason=reason)],
        "vx_contracts": [], "move": {"status": "UNAVAILABLE",
            "reason": "Licensed MOVE provider not configured"},
    }
