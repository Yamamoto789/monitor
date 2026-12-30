"""Issuer files, user exports and price context for leveraged ETFs.

This module owns fetching and parsing.  What the rows mean, and every formula
applied to them, lives in the ``letf`` package.
"""

from __future__ import annotations

from typing import Any
import csv
import io
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, time, timezone
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import market_history
from data_sources.http_client import urlopen
from letf.market_context import (MARKET_CONTEXT_REQUIRED, derive_market_context,
                                 join_market_context, key_and_day, latest_row_indexes,
                                 market_symbol)
from letf.records import INDEX_KEYS, LIQUIDITY_FIELDS, number
from letf.responses import leveraged_etf_view
# ``apply_split_events_across_gaps`` is imported from here by existing callers.
from letf.universe import apply_split_events_across_gaps, apply_versioned_universe  # noqa: F401
from single_stock_leverage import calculate_dataset


REQUIRED = {"date", "symbol", "leverage", "nav", "shares_outstanding"}
UNDERLYING_GROUPS = {"SPX-linked", "NDX-linked", "SOX-linked", "single-stock", "other"}
FILE_PROVIDERS = {"local_csv", "issuer_data", "licensed_api", "official_api", "reliable_api"}
_TRUE_TEXT = {"1", "true", "yes"}


def classify_underlying(underlying: str, explicit_group: str | None = None) -> str:
    if explicit_group in UNDERLYING_GROUPS:
        return explicit_group
    name = str(underlying or "").strip().upper()
    if name in INDEX_KEYS:
        return f"{INDEX_KEYS[name]}-linked"
    return "single-stock" if name and name not in {"OTHER", "BROAD"} else "other"


def _text(raw: dict, name: str, default: str | None = None) -> str | None:
    return str(raw.get(name) or "").strip() or default


def _parse_csv_row(raw: dict, provider_type: str) -> dict:
    day = date.fromisoformat((_text(raw, "date") or "")).isoformat()
    published_at = _text(raw, "published_at")
    if not published_at:
        raise ValueError("published_at is required for point-in-time use")
    date.fromisoformat(published_at[:10])
    symbol = (_text(raw, "symbol") or "").upper()
    underlying = (_text(raw, "underlying_key") or (_text(raw, "underlying") or "")).upper()
    leverage, nav, shares, aum = (number(raw.get(name)) for name in
                                  ("leverage", "nav", "shares_outstanding", "aum_usd"))
    if not symbol or not underlying or leverage in (None, 0) or nav is None or nav <= 0 or shares is None or shares < 0:
        raise ValueError("symbol/underlying/leverage/nav/shares_outstanding must be valid")
    survivorship_risk = _text(raw, "survivorship_bias_risk")
    return {
        "date": day, "published_at": published_at, "symbol": symbol,
        "underlying": underlying, "underlying_key": underlying,
        "underlying_group": classify_underlying(underlying, _text(raw, "underlying_group")),
        "leverage": leverage, "nav": nav, "shares_outstanding": shares,
        "aum_usd": nav * shares if aum is None else aum,
        "provider_type": provider_type,
        "available_at": _text(raw, "available_at", published_at),
        "source_name": _text(raw, "source_name", "User-supplied ETF dataset"),
        "source_quality": _text(raw, "source_quality", "user_supplied"),
        "revision_status": _text(raw, "revision_status", "as_reported"),
        "frequency": _text(raw, "frequency", "daily"),
        "stale": (_text(raw, "stale") or "").lower() in _TRUE_TEXT,
        "survivorship_bias_risk": (
            survivorship_risk.lower() in _TRUE_TEXT if survivorship_risk else None),
        **{name: _text(raw, name) for name in (
            "underlying_class", "fund_name", "issuer", "inception_date", "termination_date",
            "effective_from", "effective_to", "split_adjustment")},
        **{name: number(raw.get(name)) for name in (
            "underlying_return_today", "net_creation_redemption_usd", "split_adjustment_factor",
            "capital_stock_anchor_usd", *(field for field, _label in LIQUIDITY_FIELDS))},
    }


def _decoded(payload: str | bytes) -> str:
    return payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload


def parse_leveraged_etf_csv_text(payload: str | bytes, *,
                                 provider_type: str = "issuer_http_csv") -> list[dict]:
    reader = csv.DictReader(io.StringIO(_decoded(payload)))
    fields = set(reader.fieldnames or [])
    missing = REQUIRED - fields
    if not fields & {"underlying", "underlying_key"}:
        missing.add("underlying_key")
    if missing:
        raise ValueError("leveraged ETF CSV missing columns: " + ", ".join(sorted(missing)))
    rows = []
    for line, raw in enumerate(reader, 2):
        try:
            rows.append(_parse_csv_row(raw, provider_type))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"leveraged ETF CSV line {line}: {exc}") from exc
    if not rows:
        raise ValueError("leveraged ETF CSV has no rows")
    return sorted(rows, key=lambda item: (item["date"], item["symbol"]))


def parse_leveraged_etf_csv(path: str | Path, *, provider_type: str = "local_csv") -> list[dict]:
    return parse_leveraged_etf_csv_text(
        Path(path).read_bytes(), provider_type=provider_type)


def fetch_issuer_csv(url: str, *, timeout: float = 5) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": "options-intelligence-letf/1.0",
                      "Accept": "text/csv,application/csv"})
    with urlopen(request, timeout=timeout) as response:
        return response.read()


def _fetch_all(fetch: Callable[[str], object], names: list[str], *, workers: int,
               deadline: float, late: str) -> tuple[dict, dict[str, str]]:
    """Fetch every name concurrently; a name still running at the deadline is an error."""
    if not names:
        return {}, {}
    pool = ThreadPoolExecutor(max_workers=workers)
    futures = {name: pool.submit(fetch, name) for name in names}
    done, _pending = wait(futures.values(), timeout=deadline)
    results, errors = {}, {}
    for name, future in futures.items():
        if future not in done:
            errors[name] = late
        elif future.exception() is not None:
            errors[name] = str(future.exception())
        else:
            results[name] = future.result()
    pool.shutdown(wait=False, cancel_futures=True)
    return results, errors


def _implied_net_assets(holdings: list[dict]) -> float:
    implied_assets = []
    for item in holdings:
        market_value = number(item.get("MarketValue"))
        holding_percent = number(item.get("HoldingsPercent"))
        if market_value is not None and holding_percent not in (None, 0):
            implied = market_value / (holding_percent / 100)
            if implied > 0:
                implied_assets.append(implied)
    if not implied_assets:
        raise ValueError("Direxion holdings export cannot derive net assets")
    return median(implied_assets)


def parse_direxion_holdings_csv(payload: str | bytes, *, source_url: str,
                                fetched_at: datetime | None = None) -> dict:
    """Normalize one official Direxion daily holdings export.

    Direxion reports fund shares outstanding in the preamble and each holding's
    market value plus holding percentage. Net assets are therefore derived as
    the median of ``MarketValue / HoldingsPercent`` across valid rows; NAV is
    net assets divided by the issuer-reported shares outstanding.
    """
    lines = _decoded(payload).splitlines()
    if len(lines) < 7:
        raise ValueError("Direxion holdings export is incomplete")
    fund_name = lines[0].strip()
    ticker = lines[1].strip().upper()
    if not lines[2].startswith("Shares Outstanding:"):
        raise ValueError("Direxion holdings export has no shares-outstanding preamble")
    shares_outstanding = number(lines[2].split(":", 1)[1])
    header = next((index for index, line in enumerate(lines) if "TradeDate" in line
                   and "HoldingsPercent" in line), None)
    if header is None or shares_outstanding is None or shares_outstanding <= 0:
        raise ValueError("Direxion holdings export has no usable header or shares outstanding")
    holdings = list(csv.DictReader(io.StringIO("\n".join(lines[header:]))))
    if not holdings:
        raise ValueError("Direxion holdings export has no holdings")
    trade_date = (str(holdings[0].get("TradeDate") or "").split() or [""])[0]
    try:
        observed = datetime.strptime(trade_date, "%m/%d/%Y").date()
    except ValueError as exc:
        raise ValueError("Direxion holdings export has an invalid trade date") from exc
    aum_usd = _implied_net_assets(holdings)
    conservative_publication = datetime.combine(
        observed, time(23, 59, 59, 999999), ZoneInfo("America/New_York"))
    observed_available = fetched_at.astimezone(timezone.utc) if fetched_at else None
    return {
        "date": observed.isoformat(), "observation_date": observed.isoformat(),
        "symbol": ticker, "ticker": ticker, "fund_name": fund_name,
        "nav": aum_usd / shares_outstanding, "shares_outstanding": shares_outstanding,
        "aum_usd": aum_usd,
        "split_adjustment_factor": 1.0, "split_factor": 1.0,
        "published_at": conservative_publication.isoformat(),
        "available_at": (observed_available or conservative_publication).isoformat(),
        "first_observed_at": observed_available.isoformat() if observed_available else None,
        "availability_quality": "OBSERVED_HTTP_RESPONSE" if observed_available else "CONSERVATIVE_ESTIMATE",
        "source": source_url, "source_name": "Direxion official Daily Fund Holdings",
        "source_quality": "issuer", "publication_quality": "CONSERVATIVE_ESTIMATE",
        "publication_policy": "official trade date; conservative end-of-day America/New_York availability",
        "provider_type": "direxion_holdings", "frequency": "daily",
        "revision_status": "issuer_as_reported_current_snapshot",
        "aum_derivation": "median(MarketValue / HoldingsPercent) across official holdings",
    }


def load_direxion_holdings_provider(provider: dict) -> dict:
    tickers = list(dict.fromkeys(
        str(item).upper() for item in provider.get("tickers", []) if str(item).strip()))
    if not tickers:
        return _unavailable("direxion_holdings", "direxion_holdings requires at least one ticker")
    template = provider.get("url_template") or "https://www.direxion.com/holdings/{ticker}.csv"
    timeout = float(provider.get("read_timeout", provider.get("timeout", 3)))
    payloads, errors = _fetch_all(
        lambda ticker: fetch_issuer_csv(template.format(ticker=ticker), timeout=timeout), tickers,
        workers=min(len(tickers), 8), deadline=float(provider.get("global_deadline", 4)),
        late="provider global deadline exceeded")
    fetched_at = datetime.now(timezone.utc)
    rows = []
    for ticker, payload in payloads.items():
        try:
            rows.append(parse_direxion_holdings_csv(
                payload, source_url=template.format(ticker=ticker), fetched_at=fetched_at))
        except Exception as exc:  # one malformed file must not discard the others
            errors[ticker] = str(exc)
    rows = apply_versioned_universe(rows)
    status = "AVAILABLE" if rows else "UNAVAILABLE"
    return {
        "status": status,
        "provider_health_status": "DEGRADED" if rows and errors else status,
        "provider_type": "direxion_holdings", "rows": rows,
        "source_quality": "issuer", "source_url": template,
        "requested_tickers": tickers,
        "available_tickers": sorted(row["symbol"] for row in rows),
        "coverage_ratio": len(rows) / len(tickers),
        "errors": errors,
        "reason": None if rows else "No issuer holdings snapshots were available",
    }


def enrich_underlying_market_context(rows: list[dict], *, timeout: float = 2.0,
                                     global_deadline: float = 3.0,
                                     completed_only: bool = False,
                                     fetched_at: datetime | None = None
                                     ) -> tuple[list[dict], dict[str, float], dict]:
    """Join same-session public price/volatility/ADV context to each fund's latest row.

    Context already stored with a row is kept, so an underlying is fetched only
    while something is still missing.
    """
    latest = latest_row_indexes(rows)
    sessions: dict[str, set[str]] = {}
    for index in latest:
        key, day = key_and_day(rows[index])
        sessions.setdefault(key, set()).add(day)
    incomplete = sorted({key_and_day(rows[index])[0] for index in latest
                         if any(rows[index].get(field) is None for field in MARKET_CONTEXT_REQUIRED)})
    fetched_at = fetched_at or datetime.now(timezone.utc)
    histories, errors = _fetch_all(
        lambda key: market_history.fetch_yahoo_history(market_symbol(key), "1d", timeout), incomplete,
        workers=len(incomplete), deadline=global_deadline,
        late="market-context global deadline exceeded")
    contexts = {}
    for key, history in histories.items():
        for day in sorted(sessions[key]):
            try:
                contexts[(key, day)] = derive_market_context(
                    history, underlying_key=key, fetched_at=fetched_at, session_date=day,
                    completed_only=completed_only)
            except Exception as exc:  # malformed bars must not stop other underlyings
                errors[key] = str(exc)

    enriched, returns = [], {}
    for index, raw in enumerate(rows):
        key, day = key_and_day(raw)
        context = contexts.get((key, day)) if index in latest else None
        row = join_market_context(raw, context) if context else dict(raw)
        if (index in latest and day == max(sessions[key])
                and row.get("underlying_return_today") is not None):
            returns[key] = row["underlying_return_today"]
        enriched.append(row)
    latest_contexts = {key: contexts[(key, max(days))] for key, days in sessions.items()
                       if (key, max(days)) in contexts}
    diagnostics = {
        "provider": "yahoo_chart",
        "status": "AVAILABLE" if contexts else "UNAVAILABLE" if incomplete else "NOT_REQUIRED",
        "available_underlyings": sorted(latest_contexts),
        "joined_underlyings": sorted(returns),
        "contexts": latest_contexts,
        "errors": errors,
        "same_day_join_required": True,
    }
    return enriched, returns, diagnostics


def _unavailable(provider_type: str | None, reason: str, **details: Any) -> dict:
    return {"status": "UNAVAILABLE", "provider_type": provider_type, "reason": reason, **details}


def load_leveraged_etf_provider(provider: dict, *, manual_rows: list[dict] | None = None) -> dict:
    """Provider abstraction that fails unavailable instead of synthesizing data."""
    provider_type = str(provider.get("type") or "").lower()
    if provider_type == "direxion_holdings":
        return load_direxion_holdings_provider(provider)
    if provider_type == "manual_upload":
        if not manual_rows:
            return _unavailable(provider_type, "manual upload has no rows")
        return {"status": "AVAILABLE", "provider_type": provider_type, "rows": manual_rows}
    if provider_type in {"issuer_http_csv", "issuer_data"} and provider.get("url"):
        url = provider["url"]
        try:
            rows = apply_versioned_universe(parse_leveraged_etf_csv_text(
                fetch_issuer_csv(url, timeout=int(provider.get("timeout", 5))),
                provider_type=provider_type))
        except Exception as exc:  # any transport or format failure leaves the provider unavailable
            return _unavailable(provider_type, str(exc), source_url=url)
        return {"status": "AVAILABLE", "provider_type": provider_type, "rows": rows,
                "source_url": url, "source_quality": "issuer"}
    if provider_type in FILE_PROVIDERS:
        path = provider.get("csv_path") or provider.get("export_path")
        if not path:
            return _unavailable(
                provider_type, f"{provider_type} is configured without a point-in-time export path")
        try:
            rows = apply_versioned_universe(parse_leveraged_etf_csv(path, provider_type=provider_type))
        except Exception as exc:
            return _unavailable(provider_type, str(exc))
        return {"status": "AVAILABLE", "provider_type": provider_type, "rows": rows}
    return _unavailable(provider_type or None, "No supported leveraged-ETF provider is enabled")


def calculate_leveraged_etf(rows: list[dict], scenarios: list[float] | None=None, as_of: str | None = None,
                            *, target_underlying: str = "SPX",
                            underlying_returns: dict[str, float] | None = None,
                            episode_config: dict | None = None) -> dict:
    """Calculate ``rows`` and project the result onto one target underlying."""
    return leveraged_etf_view(calculate_dataset(
        rows, as_of=as_of, scenarios=scenarios,
        underlying_returns=underlying_returns, episode_config=episode_config),
        target_underlying=target_underlying)
