"""One normalized fund-session observation and its field definitions."""

from __future__ import annotations

from typing import Any
import hashlib
import json
import math
from datetime import date

from data_sources.publication import parse_market_timestamp


# In order of preference: the first capacity available is the denominator.
LIQUIDITY_FIELDS = (
    ("closing_auction_notional_usd", "closing_auction_volume"),
    ("last_30m_notional_usd", "last_30_minutes_turnover"),
    ("last_60m_notional_usd", "last_60_minutes_turnover"),
    ("adv20_notional_usd", "20_session_ADV_fallback"),
)

# Market data joined to an issuer row.  It carries its own availability time,
# which can be later than the issuer snapshot's ``available_at``.
MARKET_CONTEXT_VALUE_FIELDS = (
    "underlying_return_today", "daily_sigma20", "rv20_annualized",
    *(field for field, _label in LIQUIDITY_FIELDS),
)

INDEX_KEYS = {
    "SPX": "SPX", "SPY": "SPX", "S&P 500": "SPX", "ES": "SPX",
    "NDX": "NDX", "QQQ": "NDX", "NASDAQ-100": "NDX",
    "SOX": "SOX", "SOXX": "SOX", "SEMICONDUCTORS": "SOX",
}

SOURCE_QUALITY = {
    "official": 1.0,
    "issuer": 1.0,
    "licensed": .9,
    "reliable_api": .85,
    "local_csv": .7,
    "user_supplied": .65,
    "manual": .55,
    "unknown": .4,
}

_DEFAULT_SOURCE = "User-supplied ETF dataset"
_NUMERIC_FIELDS = (
    "net_creation_redemption_usd", "free_float_market_cap_usd", "capital_stock_anchor_usd",
    "underlying_return_today", "rv20_annualized", *(field for field, _label in LIQUIDITY_FIELDS),
)
# Passed through unchanged, but always present on a normalized row.
_OPTIONAL_FIELDS = (
    "fund_name", "issuer", "volatility_source", "liquidity_available_at", "liquidity_source",
    "market_context_symbol", "market_context_fetched_at",
)


def number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _iso_day(value: Any) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None


def row_ticker(row: dict) -> str:
    """Ticker of a provider row that may not be normalized yet."""
    return str(row.get("ticker") or row.get("symbol") or "").strip().upper()


def row_day(row: dict) -> str:
    """Session of a provider row that may not be normalized yet."""
    return str(row.get("observation_date") or row.get("date") or "")[:10]


def canonical_key(name: str) -> str:
    """Resolve a caller's name for an underlying, such as ``SPY`` or ``SPX-linked``."""
    key = str(name).upper().replace("-LINKED", "")
    return INDEX_KEYS.get(key, key)


def underlying_identity(row: dict) -> tuple[str, str]:
    raw_key = str(row.get("underlying_key") or row.get("underlying") or "").strip().upper()
    explicit_class = str(row.get("underlying_class") or "").strip().lower()
    key = INDEX_KEYS.get(raw_key, raw_key)
    if explicit_class in {"index", "single-stock", "other"}:
        underlying_class = explicit_class
    elif key in INDEX_KEYS.values():
        underlying_class = "index"
    elif key:
        underlying_class = "single-stock"
    else:
        underlying_class = "other"
    return underlying_class, key or "OTHER"


def source_quality_score(rows: list[dict]) -> float:
    """Average reliability of the sources behind ``rows``."""
    scores = [SOURCE_QUALITY.get(str(row.get("source_quality") or "unknown").lower(),
                                 SOURCE_QUALITY["unknown"]) for row in rows]
    return sum(scores) / len(scores)


def payload_hash(payload: dict) -> str:
    """Hash content independently of key order."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _first_present(row: dict, *fields: str) -> Any:
    return next((row[field] for field in fields if row.get(field) is not None), None)


def normalize_record(row: dict) -> dict:
    """Normalize provider rows while preserving their original safe fields."""
    item = dict(row)
    observation_date = _iso_day(item.get("observation_date") or item.get("date"))
    published_raw = str(item.get("published_at") or "").strip()
    available_raw = str(item.get("available_at") or published_raw).strip()
    if not observation_date or not published_raw or not available_raw:
        raise ValueError("observation_date/date, published_at and available_at must be valid")
    try:
        published_at = parse_market_timestamp(published_raw).isoformat()
        available_at = parse_market_timestamp(available_raw).isoformat()
    except ValueError as exc:
        raise ValueError("published_at and available_at must be timezone-aware compatible timestamps") from exc
    symbol = row_ticker(item)
    underlying_class, underlying_key = underlying_identity(item)
    leverage, nav, shares = (number(item.get(field)) for field in
                             ("leverage", "nav", "shares_outstanding"))
    if not symbol or leverage in (None, 0) or nav is None or nav <= 0 or shares is None or shares < 0:
        raise ValueError("ticker, underlying_key, leverage, NAV and shares must be valid")
    aum = number(item.get("aum_usd"))
    split_factor = number(item.get("split_adjustment_factor"))
    if split_factor is None:
        split_factor = 1.0
    if split_factor <= 0:
        raise ValueError("split_adjustment_factor must be positive")
    inception = _iso_day(item.get("inception_date"))
    survivorship_risk = item.get("survivorship_bias_risk")
    reported_flow = item.get("reported_net_creation_redemption_usd",
                             item.get("net_creation_redemption_usd"))
    source, source_name = item.get("source"), item.get("source_name")
    item.update({field: number(item.get(field)) for field in _NUMERIC_FIELDS})
    item.update({field: item.get(field) for field in _OPTIONAL_FIELDS})
    item.update({
        "date": observation_date,
        "observation_date": observation_date,
        "published_at": published_at,
        "available_at": available_at,
        "symbol": symbol,
        "ticker": symbol,
        "underlying": underlying_key,
        "underlying_key": underlying_key,
        "underlying_class": underlying_class,
        "underlying_group": f"{underlying_key}-linked" if underlying_class == "index" else underlying_class,
        "leverage": leverage,
        "direction": "long" if leverage > 0 else "inverse",
        "nav": nav,
        "shares_outstanding": shares,
        "aum_usd": nav * shares if aum is None else aum,
        "split_adjustment_factor": split_factor,
        "split_adjustment": item.get("split_adjustment") or (
            "none" if split_factor == 1 else "provider_reported_factor"),
        "reported_net_creation_redemption_usd": number(reported_flow),
        "full_market_cap_usd": number(_first_present(item, "full_market_cap_usd", "market_cap_usd")),
        "daily_sigma20": number(_first_present(item, "daily_sigma20", "sigma_daily")),
        "volatility_as_of": _iso_day(item.get("volatility_as_of")) or observation_date,
        "market_cap_as_of": _iso_day(item.get("market_cap_as_of")) or observation_date,
        "liquidity_observation_date": _iso_day(item.get("liquidity_observation_date")),
        "inception_date": inception,
        "termination_date": _iso_day(item.get("termination_date")),
        "effective_from": _iso_day(item.get("effective_from")) or inception or observation_date,
        "effective_to": _iso_day(item.get("effective_to")),
        "source": source or source_name or _DEFAULT_SOURCE,
        "source_name": source_name or source or _DEFAULT_SOURCE,
        "source_quality": str(item.get("source_quality") or "unknown").strip().lower(),
        "frequency": item.get("frequency") or "daily",
        "stale": bool(item.get("stale", False)),
        "revision_status": item.get("revision_status") or "as_reported",
        "survivorship_bias_risk": True if survivorship_risk is None else bool(survivorship_risk),
    })
    return item
