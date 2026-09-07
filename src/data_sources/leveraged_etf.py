"""Point-in-time leveraged-ETF stock, capital-flow and rebalance pipeline."""

from __future__ import annotations

import csv
import io
import json
import math
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, time, timezone
from pathlib import Path
from statistics import mean, median, pstdev
from zoneinfo import ZoneInfo

from single_stock_leverage import (
    LIQUIDITY_FIELDS as CORE_LIQUIDITY_FIELDS,
    calculate_dataset,
    methodology as core_methodology,
    underlying_identity,
)


REQUIRED = {"date", "symbol", "leverage", "nav", "shares_outstanding"}
LIQUIDITY_FIELDS = (
    ("closing_auction_notional_usd", "closing_auction_volume"),
    ("last_30m_notional_usd", "last_30_minutes_turnover"),
    ("last_60m_notional_usd", "last_60_minutes_turnover"),
    ("adv20_notional_usd", "20_session_ADV_fallback"),
)
UNDERLYING_ALIASES = {
    "SPX": "SPX-linked", "SPY": "SPX-linked", "S&P 500": "SPX-linked",
    "NDX": "NDX-linked", "QQQ": "NDX-linked", "NASDAQ-100": "NDX-linked",
    "SOX": "SOX-linked", "SOXX": "SOX-linked", "SEMICONDUCTORS": "SOX-linked",
}
MARKET_CONTEXT_SYMBOLS = {"SPX": "SPY", "NDX": "QQQ", "SOX": "SOXX"}
TARGET_GROUPS = {"SPX": "SPX-linked", "SPY": "SPX-linked", "ES": "SPX-linked",
                 "NDX": "NDX-linked", "QQQ": "NDX-linked", "SOX": "SOX-linked",
                 "SOXX": "SOX-linked"}

def leveraged_etf_methodology() -> dict:
    """Expose the core calculation methodology as the sole formula source."""
    output = core_methodology()
    output.setdefault("calibration_status", "HEURISTIC_UNCALIBRATED")
    return output


def _number(value):
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _percentile(value: float | None, values: list[float]) -> float | None:
    clean = sorted(v for v in values if v is not None and math.isfinite(v))
    if value is None or not clean:
        return None
    return 100 * (sum(v < value for v in clean) + .5 * sum(v == value for v in clean)) / len(clean)


def classify_underlying(underlying: str, explicit_group: str | None = None) -> str:
    if explicit_group in {"SPX-linked", "NDX-linked", "SOX-linked", "single-stock", "other"}:
        return explicit_group
    normalized = str(underlying or "").strip().upper()
    if normalized in UNDERLYING_ALIASES:
        return UNDERLYING_ALIASES[normalized]
    if normalized and normalized not in {"OTHER", "BROAD"}:
        return "single-stock"
    return "other"


def parse_leveraged_etf_csv_text(payload: str | bytes, *,
                                 provider_type: str = "issuer_http_csv") -> list[dict]:
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
    reader = csv.DictReader(io.StringIO(text))
    fields = set(reader.fieldnames or [])
    missing = REQUIRED - fields
    if "underlying" not in fields and "underlying_key" not in fields:
        missing.add("underlying_key")
    if missing:
        raise ValueError("leveraged ETF CSV missing columns: " + ", ".join(sorted(missing)))
    raw_rows = list(reader)
    rows = []
    for line, raw in enumerate(raw_rows, 2):
        try:
            day = date.fromisoformat(str(raw.get("date") or "").strip()).isoformat()
            published_at = str(raw.get("published_at") or "").strip()
            if not published_at:
                raise ValueError("published_at is required for point-in-time use")
            date.fromisoformat(published_at[:10])
            symbol = str(raw.get("symbol") or "").strip().upper()
            underlying = str(raw.get("underlying_key") or raw.get("underlying") or "").strip().upper()
            leverage, nav, shares = (_number(raw.get(name)) for name in
                                     ("leverage", "nav", "shares_outstanding"))
            if not symbol or not underlying or leverage in (None, 0) or nav is None or nav <= 0 or shares is None or shares < 0:
                raise ValueError("symbol/underlying/leverage/nav/shares_outstanding must be valid")
            reported_aum = _number(raw.get("aum_usd"))
            row = {
                "date": day, "published_at": published_at, "symbol": symbol,
                "underlying": underlying,
                "underlying_key": underlying,
                "underlying_class": str(raw.get("underlying_class") or "").strip() or None,
                "underlying_group": classify_underlying(underlying, str(raw.get("underlying_group") or "").strip()),
                "leverage": leverage, "nav": nav, "shares_outstanding": shares,
                "aum_usd": reported_aum if reported_aum is not None else nav * shares,
                "underlying_return_today": _number(raw.get("underlying_return_today")),
                "net_creation_redemption_usd": _number(raw.get("net_creation_redemption_usd")),
                "source_name": str(raw.get("source_name") or "User-supplied ETF dataset").strip(),
                "source_quality": str(raw.get("source_quality") or "user_supplied").strip(),
                "provider_type": provider_type,
                "available_at": str(raw.get("available_at") or published_at).strip(),
                "fund_name": str(raw.get("fund_name") or "").strip() or None,
                "issuer": str(raw.get("issuer") or "").strip() or None,
                "inception_date": str(raw.get("inception_date") or "").strip() or None,
                "termination_date": str(raw.get("termination_date") or "").strip() or None,
                "effective_from": str(raw.get("effective_from") or "").strip() or None,
                "effective_to": str(raw.get("effective_to") or "").strip() or None,
                "split_adjustment_factor": _number(raw.get("split_adjustment_factor")),
                "split_adjustment": str(raw.get("split_adjustment") or "").strip() or None,
                "revision_status": str(raw.get("revision_status") or "as_reported").strip(),
                "frequency": str(raw.get("frequency") or "daily").strip(),
                "stale": str(raw.get("stale") or "").strip().lower() in {"1", "true", "yes"},
                "capital_stock_anchor_usd": _number(raw.get("capital_stock_anchor_usd")),
                "survivorship_bias_risk": (
                    str(raw.get("survivorship_bias_risk")).strip().lower() in {"1", "true", "yes"}
                    if str(raw.get("survivorship_bias_risk") or "").strip() else None),
            }
            for field, _label in LIQUIDITY_FIELDS:
                row[field] = _number(raw.get(field))
            rows.append(row)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"leveraged ETF CSV line {line}: {exc}") from exc
    if not rows:
        raise ValueError("leveraged ETF CSV has no rows")
    rows.sort(key=lambda item: (item["date"], item["symbol"]))
    return rows


def parse_leveraged_etf_csv(path, *, provider_type: str = "local_csv") -> list[dict]:
    return parse_leveraged_etf_csv_text(
        Path(path).read_bytes(), provider_type=provider_type)


def load_versioned_universe(path: str | Path | None = None) -> dict:
    universe_path = Path(path) if path else (
        Path(__file__).resolve().parent.parent.parent / "config" / "leveraged_etf_universe.json")
    return json.loads(universe_path.read_text(encoding="utf-8"))


def _verified_split_event(universe: dict, ticker: str, day: str) -> dict | None:
    """Return a verified corporate-action factor for the first adjusted date.

    ``split_adjustment_factor`` is defined as the multiplier that converts the
    prior observation's share count into the expected current share count
    before economic creations/redemptions.  A 1-for-10 reverse split is 0.1;
    a 2-for-1 forward split is 2.0.
    """
    matches = [
        event for event in universe.get("split_events", [])
        if str(event.get("ticker") or "").upper() == ticker
        and str(event.get("first_adjusted_trading_date") or "")[:10] == day
    ]
    if not matches:
        return None
    return matches[-1]


def apply_versioned_universe(rows: list[dict], universe: dict | None = None) -> list[dict]:
    """Attach the product definition valid on each observation date."""
    universe = universe or load_versioned_universe()
    products = universe.get("products", [])
    output = []
    for raw in rows:
        ticker = str(raw.get("ticker") or raw.get("symbol") or "").upper()
        day = str(raw.get("observation_date") or raw.get("date") or "")[:10]
        known_ticker = any(product["ticker"] == ticker for product in products)
        candidates = [
            product for product in products
            if product["ticker"] == ticker
            and (not product.get("effective_from") or product["effective_from"] <= day)
            and (not product.get("effective_to") or day < product["effective_to"])
            and (not product.get("inception_date") or product["inception_date"] <= day)
            and (not product.get("termination_date") or day <= product["termination_date"])
        ]
        if not candidates:
            if known_ticker:
                continue
            output.append(raw)
            continue
        selected = max(candidates, key=lambda item: item.get("effective_from") or "")
        # Daily provider fields (NAV, shares, AUM, timestamps, source) remain
        # observation-authoritative.  Product identity and target leverage are
        # registry-authoritative so a stale/incorrect provider-side metadata
        # value cannot silently change the PIT product definition.
        merged = {**raw,
                  "universe_version": universe.get("schema_version"),
                  "universe_source": selected.get("source")}
        for field in (
                "fund_name", "issuer", "underlying_key", "underlying_class",
                "leverage", "direction", "inception_date", "termination_date",
                "effective_from", "effective_to"):
            if field in selected:
                merged[field] = selected.get(field)
        split_event = _verified_split_event(universe, ticker, day)
        if split_event is not None:
            factor = _number(split_event.get("split_adjustment_factor"))
            if factor is None or factor <= 0:
                raise ValueError(f"invalid verified split factor for {ticker} on {day}")
            merged.update({
                "split_adjustment_factor": factor,
                "split_factor": factor,
                "split_adjustment": "verified_issuer_corporate_action",
                "split_event_effective_date": split_event.get("effective_date"),
                "split_event_first_adjusted_trading_date": split_event.get(
                    "first_adjusted_trading_date"),
                "split_event_source": split_event.get("source"),
                "split_event_source_quality": split_event.get("source_quality", "issuer"),
            })
        output.append(merged)
    return output


def fetch_issuer_csv(url: str, *, timeout: int = 5) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": "options-intelligence-letf/1.0",
                      "Accept": "text/csv,application/csv"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def parse_direxion_holdings_csv(payload: str | bytes, *, source_url: str,
                                fetched_at: datetime | None = None) -> dict:
    """Normalize one official Direxion daily holdings export.

    Direxion reports fund shares outstanding in the preamble and each holding's
    market value plus holding percentage. Net assets are therefore derived as
    the median of ``MarketValue / HoldingsPercent`` across valid rows; NAV is
    net assets divided by the issuer-reported shares outstanding.
    """
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
    lines = text.splitlines()
    if len(lines) < 7:
        raise ValueError("Direxion holdings export is incomplete")
    fund_name = lines[0].strip()
    ticker = lines[1].strip().upper()
    if not lines[2].startswith("Shares Outstanding:"):
        raise ValueError("Direxion holdings export has no shares-outstanding preamble")
    shares_outstanding = _number(lines[2].split(":", 1)[1])
    header = next((index for index, line in enumerate(lines) if "TradeDate" in line
                   and "HoldingsPercent" in line), None)
    if header is None or shares_outstanding is None or shares_outstanding <= 0:
        raise ValueError("Direxion holdings export has no usable header or shares outstanding")
    observations = list(csv.DictReader(io.StringIO("\n".join(lines[header:]))))
    if not observations:
        raise ValueError("Direxion holdings export has no holdings")
    raw_date = str(observations[0].get("TradeDate") or "").split()[0]
    try:
        observed = datetime.strptime(raw_date, "%m/%d/%Y").date()
    except ValueError as exc:
        raise ValueError("Direxion holdings export has an invalid trade date") from exc
    implied_assets = []
    for item in observations:
        market_value = _number(item.get("MarketValue"))
        holding_percent = _number(item.get("HoldingsPercent"))
        if market_value is not None and holding_percent not in (None, 0):
            implied = market_value / (holding_percent / 100)
            if implied > 0:
                implied_assets.append(implied)
    if not implied_assets:
        raise ValueError("Direxion holdings export cannot derive net assets")
    aum_usd = median(implied_assets)
    nav = aum_usd / shares_outstanding
    conservative_publication = datetime.combine(
        observed, time(23, 59, 59, 999999), ZoneInfo("America/New_York"))
    observed_available = fetched_at.astimezone(timezone.utc) if fetched_at else None
    available = observed_available or conservative_publication
    return {
        "date": observed.isoformat(), "observation_date": observed.isoformat(),
        "symbol": ticker, "ticker": ticker, "fund_name": fund_name,
        "nav": nav, "shares_outstanding": shares_outstanding, "aum_usd": aum_usd,
        "split_adjustment_factor": 1.0, "split_factor": 1.0,
        "published_at": conservative_publication.isoformat(), "available_at": available.isoformat(),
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
    tickers = [str(item).upper() for item in provider.get("tickers", []) if str(item).strip()]
    if not tickers:
        return {"status": "UNAVAILABLE", "provider_type": "direxion_holdings",
                "reason": "direxion_holdings requires at least one ticker"}
    template = provider.get("url_template") or "https://www.direxion.com/holdings/{ticker}.csv"
    timeout = float(provider.get("read_timeout", provider.get("timeout", 3)))
    deadline = float(provider.get("global_deadline", 4))
    pool = ThreadPoolExecutor(max_workers=min(len(tickers), 8))
    futures = {
        pool.submit(fetch_issuer_csv, template.format(ticker=ticker), timeout=timeout): ticker
        for ticker in tickers
    }
    done, pending = wait(futures, timeout=deadline)
    rows, errors = [], {}
    for future in done:
        ticker = futures[future]
        url = template.format(ticker=ticker)
        try:
            rows.append(parse_direxion_holdings_csv(
                future.result(), source_url=url, fetched_at=datetime.now(timezone.utc)))
        except Exception as exc:
            errors[ticker] = str(exc)
    for future in pending:
        ticker = futures[future]
        future.cancel()
        errors[ticker] = "provider global deadline exceeded"
    pool.shutdown(wait=False, cancel_futures=True)
    normalized = apply_versioned_universe(rows)
    health_status = ("DEGRADED" if normalized and errors else
                     "AVAILABLE" if normalized else "UNAVAILABLE")
    return {
        "status": "AVAILABLE" if normalized else "UNAVAILABLE",
        "provider_health_status": health_status,
        "provider_type": "direxion_holdings", "rows": normalized,
        "source_quality": "issuer", "source_url": template,
        "requested_tickers": tickers,
        "available_tickers": sorted(row["symbol"] for row in normalized),
        "coverage_ratio": len(normalized) / len(tickers) if tickers else 0.0,
        "errors": errors,
        "reason": None if normalized else "No issuer holdings snapshots were available",
    }


def _market_context_from_history(history: dict, *, underlying_key: str,
                                 fetched_at: datetime) -> dict:
    """Derive current return, 20D daily sigma and 20D dollar ADV from real bars."""
    timezone_name = str(history.get("timezone") or "UTC")
    try:
        market_timezone = ZoneInfo(timezone_name)
    except (ValueError, KeyError):
        market_timezone = timezone.utc
    bars = []
    for candle in sorted(history.get("candles") or [], key=lambda row: row.get("timestamp") or ""):
        close = _number(candle.get("close"))
        if close is None or close <= 0:
            continue
        try:
            instant = datetime.fromisoformat(str(candle.get("timestamp")).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        bars.append({"date": instant.astimezone(market_timezone).date().isoformat(),
                     "close": close, "volume": _number(candle.get("volume")),
                     "partial": candle.get("partial") is True})
    if len(bars) < 2:
        raise ValueError("fewer than two usable daily bars")
    completed = [row for row in bars if not row["partial"]]
    log_returns = [math.log(completed[index]["close"] / completed[index - 1]["close"])
                   for index in range(1, len(completed))]
    daily_sigma20 = pstdev(log_returns[-20:]) if len(log_returns) >= 20 else None
    dollar_volume = [row["close"] * row["volume"] for row in completed[-20:]
                     if row["volume"] is not None and row["volume"] > 0]
    adv20 = mean(dollar_volume) if len(dollar_volume) == 20 else None
    return {
        "underlying_key": underlying_key,
        "market_symbol": history.get("symbol") or MARKET_CONTEXT_SYMBOLS.get(underlying_key, underlying_key),
        "as_of": bars[-1]["date"],
        "latest_completed_session": completed[-1]["date"] if completed else None,
        "underlying_return_today": bars[-1]["close"] / bars[-2]["close"] - 1,
        "daily_sigma20": daily_sigma20,
        "adv20_notional_usd": adv20,
        "source": history.get("source_label") or history.get("source") or "Yahoo chart",
        "fetched_at": fetched_at.astimezone(timezone.utc).isoformat(),
        "history_observations": len(bars),
        "completed_history_observations": len(completed),
    }


def enrich_underlying_market_context(rows: list[dict], *, timeout: float = 2.0,
                                     global_deadline: float = 3.0) -> tuple[list[dict], dict[str, float], dict]:
    """Join same-day public price/volatility/ADV context without altering issuer history."""
    from market_history import fetch_yahoo_history

    keys = sorted({str(row.get("underlying_key") or "").upper() for row in rows
                   if row.get("underlying_key")})
    fetched_at = datetime.now(timezone.utc)
    pool = ThreadPoolExecutor(max_workers=max(1, len(keys)))
    futures = {
        pool.submit(fetch_yahoo_history, MARKET_CONTEXT_SYMBOLS.get(key, key), "1d", timeout): key
        for key in keys
    }
    done, pending = wait(futures, timeout=global_deadline)
    contexts, errors = {}, {}
    for future in done:
        key = futures[future]
        try:
            contexts[key] = _market_context_from_history(
                future.result(), underlying_key=key, fetched_at=fetched_at)
        except Exception as exc:
            errors[key] = str(exc)
    for future in pending:
        key = futures[future]
        future.cancel()
        errors[key] = "market-context global deadline exceeded"
    pool.shutdown(wait=False, cancel_futures=True)

    enriched = []
    returns = {}
    for raw in rows:
        row = dict(raw)
        key = str(row.get("underlying_key") or "").upper()
        context = contexts.get(key)
        observed = str(row.get("observation_date") or row.get("date") or "")[:10]
        if context and observed == context["as_of"]:
            joins = {
                "underlying_return_today": context["underlying_return_today"],
                "daily_sigma20": context["daily_sigma20"],
                "volatility_as_of": context["latest_completed_session"],
                "latest_completed_session": context["latest_completed_session"],
                "volatility_source": context["source"],
                "adv20_notional_usd": context["adv20_notional_usd"],
                "liquidity_observation_date": context["latest_completed_session"],
                "liquidity_available_at": context["fetched_at"],
                "liquidity_source": context["source"],
                "market_context_symbol": context["market_symbol"],
                "market_context_fetched_at": context["fetched_at"],
            }
            for field, value in joins.items():
                if row.get(field) is None and value is not None:
                    row[field] = value
            returns[key] = context["underlying_return_today"]
        enriched.append(row)
    diagnostics = {
        "provider": "yahoo_chart",
        "status": "AVAILABLE" if contexts else "UNAVAILABLE",
        "available_underlyings": sorted(contexts),
        "joined_underlyings": sorted(returns),
        "contexts": contexts,
        "errors": errors,
        "same_day_join_required": True,
    }
    return enriched, returns, diagnostics


def load_leveraged_etf_provider(provider: dict, *, manual_rows: list[dict] | None = None) -> dict:
    """Provider abstraction that fails unavailable instead of synthesizing data."""
    provider_type = str(provider.get("type") or "").lower()
    if provider_type == "direxion_holdings":
        return load_direxion_holdings_provider(provider)
    if provider_type == "manual_upload":
        if not manual_rows:
            return {"status": "UNAVAILABLE", "provider_type": provider_type,
                    "reason": "manual upload has no rows"}
        return {"status": "AVAILABLE", "provider_type": provider_type, "rows": manual_rows}
    if provider_type in {"issuer_http_csv", "issuer_data"} and provider.get("url"):
        try:
            rows = parse_leveraged_etf_csv_text(
                fetch_issuer_csv(provider["url"], timeout=int(provider.get("timeout", 5))),
                provider_type=provider_type)
            return {"status": "AVAILABLE", "provider_type": provider_type,
                    "rows": apply_versioned_universe(rows),
                    "source_url": provider["url"], "source_quality": "issuer"}
        except Exception as exc:
            return {"status": "UNAVAILABLE", "provider_type": provider_type,
                    "reason": str(exc), "source_url": provider["url"]}
    if provider_type in {"local_csv", "issuer_data", "licensed_api", "official_api", "reliable_api"}:
        path = provider.get("csv_path") or provider.get("export_path")
        if not path:
            return {"status": "UNAVAILABLE", "provider_type": provider_type,
                    "reason": f"{provider_type} is configured without a point-in-time export path"}
        try:
            return {"status": "AVAILABLE", "provider_type": provider_type,
                    "rows": apply_versioned_universe(
                        parse_leveraged_etf_csv(path, provider_type=provider_type))}
        except Exception as exc:
            return {"status": "UNAVAILABLE", "provider_type": provider_type, "reason": str(exc)}
    return {"status": "UNAVAILABLE", "provider_type": provider_type or None,
            "reason": "No supported leveraged-ETF provider is enabled"}


def _capacities(rows: list[dict]) -> dict:
    output = {}
    for field, label in LIQUIDITY_FIELDS:
        values = [row[field] for row in rows if row.get(field) is not None and row[field] > 0]
        output[label] = max(values) if values else None
    return output


def _change(values: list[float], periods: int) -> float | None:
    if len(values) <= periods or not values[-periods - 1]:
        return None
    return (values[-1] / values[-periods - 1] - 1) * 100


def _rebalance(rows: list[dict], shock_by_group: dict[str, float]) -> dict:
    funds, by_underlying, total, gross = [], {}, 0.0, 0.0
    for row in rows:
        shock = shock_by_group.get(row["underlying_group"])
        demand = None if shock is None else row["aum_usd"] * (row["leverage"] ** 2 - row["leverage"]) * shock
        if demand is not None:
            total += demand
            gross += abs(demand)
            by_underlying[row["underlying_group"]] = by_underlying.get(row["underlying_group"], 0.0) + demand
        funds.append({"symbol": row["symbol"], "underlying": row["underlying"],
                      "underlying_group": row["underlying_group"], "leverage": row["leverage"],
                      "underlying_return": shock, "expected_rebalance_usd": demand})
    capacities = _capacities(rows)
    ratios = {name: abs(total) / value if value else None for name, value in capacities.items()}
    preferred_name = next((label for _field, label in LIQUIDITY_FIELDS if capacities.get(label)), None)
    return {
        "expected_rebalance_usd": total if funds and all(row["expected_rebalance_usd"] is not None for row in funds) else None,
        "gross_expected_rebalance_usd": gross if funds and all(row["expected_rebalance_usd"] is not None for row in funds) else None,
        "direction": "BUY" if total > 0 else "SELL" if total < 0 else "FLAT",
        "by_underlying": by_underlying, "funds": funds,
        "liquidity_capacities_usd": capacities, "liquidity_ratios": ratios,
        "liquidity_method": preferred_name,
        "rebalance_pressure_ratio": ratios.get(preferred_name) if preferred_name else None,
    }




# Keep the long-standing adapter entry point while delegating all calculations
# to the versioned, per-underlying core.  Existing callers that ask for SPX
# retain their response fields; new callers also receive the complete dataset.
def calculate_leveraged_etf(rows: list[dict], scenarios=None, as_of: str | None = None,
                            *, target_underlying: str = "SPX",
                            underlying_returns: dict[str, float] | None = None,
                            episode_config: dict | None = None) -> dict:
    dataset = calculate_dataset(
        rows, as_of=as_of, scenarios=scenarios,
        underlying_returns=underlying_returns, episode_config=episode_config)
    if dataset["status"] != "AVAILABLE":
        return {**dataset, "target_underlying_key": target_underlying.upper(),
                "methodology": core_methodology()}
    requested = str(target_underlying or "SPX").upper()
    aliases = {"SPY": "SPX", "ES": "SPX", "QQQ": "NDX", "SOXX": "SOX"}
    key = aliases.get(requested, requested.replace("-LINKED", ""))
    target = next((row for row in dataset["underlyings"] if row["underlying_key"] == key), None)
    if target is None:
        return {
            "schema_version": dataset["schema_version"], "status": "UNAVAILABLE",
            "reason": f"No {key} leveraged ETFs are available",
            "target_underlying_key": key,
            "available_underlyings": [row["underlying_key"] for row in dataset["underlyings"]],
            "underlyings": dataset["underlyings"], "methodology": core_methodology(),
        }
    stock = {
        "historical_cost_capital_stock_usd": target["historical_cost_capital_stock_usd"],
        "long_capital_stock_usd": target["long_capital_stock_usd"],
        "inverse_capital_stock_usd": target["inverse_capital_stock_usd"],
        "gross_capital_stock_usd": target["gross_capital_stock_usd"],
        "total_aum_usd": target["aum_usd"],
        "gross_leveraged_exposure_usd": target["gross_target_exposure_usd"],
        "gross_target_exposure_usd": target["gross_target_exposure_usd"],
        "net_directional_exposure_usd": target["net_directional_exposure_usd"],
        "change_1m_pct": target["capital_stock_change_1m_pct"],
        "change_3m_pct": target["capital_stock_change_3m_pct"],
        "direction": target["capital_stock_direction"],
        "percentile_5y": target["capital_stock_percentile"],
        "percentile_10y": target["capital_stock_percentile"],
        "gross_exposure_percentile": target["gross_exposure_percentile"],
        "history_sessions": target["history_sessions"],
        "formula": "sum(AUM_i * abs(L_i))",
    }
    current = dict(target["current_day_estimated_rebalance"])
    current["label"] = "Observed / Current-Day Estimated Rebalance"
    scenario_rows = []
    for row in target["scenarios"]:
        scenario_rows.append({**row, "label": "Conditional Scenario Rebalance"})
    down_one = next((row for row in scenario_rows if row["scenario_pct"] == -1), {})
    groups = {
        "SPX-linked": sum(row["underlying_key"] == "SPX" for row in dataset["underlyings"]),
        "NDX-linked": sum(row["underlying_key"] == "NDX" for row in dataset["underlyings"]),
        "SOX-linked": sum(row["underlying_key"] == "SOX" for row in dataset["underlyings"]),
        "single-stock": sum(row["underlying_class"] == "single-stock" for row in dataset["underlyings"]),
        "other": sum(row["underlying_class"] == "other" for row in dataset["underlyings"]),
    }
    return {
        **dataset,
        "implementation": "versioned_per_underlying_core_v2",
        "status": "AVAILABLE", "as_of": target["as_of"],
        "published_at": target["published_at"],
        "target_underlying_key": key,
        "target_underlying_group": f"{key}-linked" if target["underlying_class"] == "index" else key,
        "group_coverage": groups,
        "leverage_stock": stock,
        "aum_usd": target["aum_usd"],
        "gross_leveraged_exposure_usd": target["gross_target_exposure_usd"],
        "historical_cost_capital_stock_usd": target["historical_cost_capital_stock_usd"],
        "estimated_net_capital_flow_usd": target["capital_flow_1d_usd"],
        "capital_flow_signal": target["capital_flow_signal"],
        "capital_flow_coverage": target["confidence"]["coverage"],
        "funds": target["funds"],
        "episode": target["episode"],
        "current_day_estimated_rebalance": current,
        "scenarios": scenario_rows,
        "rebalance_pressure_percentile": down_one.get("historical_percentile"),
        "history_sessions": target["history_sessions"],
        "liquidity_priority": [label for _field, label in CORE_LIQUIDITY_FIELDS],
        "methodology": core_methodology(),
        "limitations": [
            "AUM change is never treated as investor capital flow.",
            "Current-day rebalance uses the actual return of the same underlying.",
            "Scenario rebalance and liquidity capacity are isolated by underlying_key.",
            "Forced liquidation is unavailable unless a provider reports it explicitly.",
        ],
    }
