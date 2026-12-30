"""ThetaData v3 option trade + prior-NBBO adapter.

Provider-native names are intentionally confined to this module.  The public
functions return the classifier-compatible aliases as well as the canonical
trade fields so the rest of the analytics does not depend on ThetaData syntax.
"""

from __future__ import annotations

from typing import Any
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import urllib.parse
import urllib.request
from data_sources.http_client import urlopen
from zoneinfo import ZoneInfo


DEFAULT_BASE_URL = "http://127.0.0.1:25503"
DEFAULT_PATH = "/v3/option/history/trade_quote"
THETADATA_ENDPOINT_TIMEZONES = {
    "/v3/option/history/trade_quote": "America/New_York",
}

# Official ThetaData v3 Trade Conditions table. Keep this adapter-owned: the
# generic classifier must never understand provider integer enumerations.
THETADATA_TRADE_CONDITIONS = {
    95: ("INTERMARKET_SWEEP", ("ISO", "INTERMARKET_SWEEP")),
    125: ("SINGLE_LEG_AUCTION_NON_ISO", ("AUCTION",)),
    126: ("SINGLE_LEG_AUCTION_ISO", ("AUCTION", "ISO", "INTERMARKET_SWEEP")),
    127: ("SINGLE_LEG_CROSS_NON_ISO", ("CROSS",)),
    128: ("SINGLE_LEG_CROSS_ISO", ("CROSS", "ISO", "INTERMARKET_SWEEP")),
    130: ("MULTI_LEG_AUTOELEC_TRADE", ("MULTI_LEG",)),
    131: ("MULTI_LEG_AUCTION", ("MULTI_LEG", "AUCTION")),
    132: ("MULTI_LEG_CROSS", ("MULTI_LEG", "CROSS")),
    133: ("MULTI_LEG_FLOOR_TRADE", ("MULTI_LEG", "FLOOR")),
    134: ("ML_AUTO_ELEC_TRADE_AGSL", ("MULTI_LEG",)),
    135: ("STOCK_OPTIONS_AUCTION", ("MULTI_LEG", "AUCTION")),
    136: ("ML_AUCTION_AGSL", ("MULTI_LEG", "AUCTION")),
    137: ("ML_FLOOR_TRADE_AGSL", ("MULTI_LEG", "FLOOR")),
    138: ("STK_OPT_AUTO_ELEC_TRADE", ("MULTI_LEG",)),
    139: ("STOCK_OPTIONS_CROSS", ("MULTI_LEG", "CROSS")),
    140: ("STOCK_OPTIONS_FLOOR_TRADE", ("MULTI_LEG", "FLOOR")),
    141: ("STK_OPT_AE_TRD_AGSL", ("MULTI_LEG",)),
    142: ("STK_OPT_AUCTION_AGSL", ("MULTI_LEG", "AUCTION")),
    143: ("STK_OPT_FLOOR_TRADE_AGSL", ("MULTI_LEG", "FLOOR")),
    144: ("ML_FLOOR_TRADE_OF_PP", ("MULTI_LEG", "FLOOR")),
}


@dataclass(frozen=True)
class ThetaDataConfig:
    base_url: str = DEFAULT_BASE_URL
    endpoint: str = DEFAULT_PATH
    timeout_seconds: float = 30.0
    exclusive_quote_match: bool = True
    max_dte: int | None = None
    strike_range: int | None = None
    start_time: int | None = None
    end_time: int | None = None
    cache_directory: str | None = None
    refresh_completed_sessions: bool = False

    @classmethod
    def from_environment(cls) -> "ThetaDataConfig":
        return cls(
            base_url=os.environ.get("THETADATA_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
            endpoint=os.environ.get("THETADATA_TRADE_QUOTE_PATH", DEFAULT_PATH),
            timeout_seconds=float(os.environ.get("THETADATA_TIMEOUT_SECONDS", "30")),
            exclusive_quote_match=os.environ.get("THETADATA_EXCLUSIVE_QUOTE_MATCH", "true").lower()
            not in {"0", "false", "no"},
            max_dte=(int(os.environ["THETADATA_MAX_DTE"])
                     if os.environ.get("THETADATA_MAX_DTE") else None),
            strike_range=(int(os.environ["THETADATA_STRIKE_RANGE"])
                          if os.environ.get("THETADATA_STRIKE_RANGE") else None),
            start_time=(int(os.environ["THETADATA_START_TIME"])
                        if os.environ.get("THETADATA_START_TIME") else None),
            end_time=(int(os.environ["THETADATA_END_TIME"])
                      if os.environ.get("THETADATA_END_TIME") else None),
            cache_directory=os.environ.get("THETADATA_CACHE_DIRECTORY"),
            refresh_completed_sessions=os.environ.get(
                "THETADATA_REFRESH_COMPLETED_SESSIONS", "false").lower() in {"1", "true", "yes"},
        )


def _compact_date(value: str) -> str:
    return str(value).replace("-", "")


def _right(value: str) -> str:
    normalized = str(value).strip().lower()
    mapping = {"c": "call", "call": "call", "p": "put", "put": "put", "both": "both", "*": "both"}
    if normalized not in mapping:
        raise ValueError("ThetaData right must be call, put, or both")
    return mapping[normalized]


def build_trade_quote_url(
    symbol: str,
    expiration: str | float = "*",
    strike: float | str = "*",
    right: str = "both",
    start_date: str | None = None,
    end_date: str | None = None,
    *,
    date_value: str | None = None,
    config: ThetaDataConfig | None = None,
) -> tuple[str, dict]:
    """Build one official v3 request; wildcards avoid per-contract N× fan-out."""
    cfg = config or ThetaDataConfig.from_environment()
    start = _compact_date(start_date) if start_date else None
    end = _compact_date(end_date) if end_date else None
    if expiration == "*" and start and end and start != end:
        raise ValueError(
            "ThetaData wildcard expiration requests must be single-session; batch explicit expirations")
    params = {
        "symbol": symbol.upper(),
        "expiration": "*" if expiration == "*" else _compact_date(str(expiration)),
        "strike": strike,
        "right": _right(right),
        "exclusive": str(cfg.exclusive_quote_match).lower(),
        "format": "json",
    }
    if cfg.max_dte is not None:
        params["max_dte"] = int(cfg.max_dte)
    if cfg.strike_range is not None:
        if cfg.strike_range < 0:
            raise ValueError("ThetaData strike_range must be a non-negative number of strikes around ATM")
        params["strike_range"] = int(cfg.strike_range)
    if cfg.start_time is not None:
        params["start_time"] = int(cfg.start_time)
    if cfg.end_time is not None:
        params["end_time"] = int(cfg.end_time)
    if date_value:
        params["date"] = _compact_date(date_value)
    elif start_date and end_date and _compact_date(start_date) == _compact_date(end_date):
        params["date"] = _compact_date(start_date)
    else:
        if start_date:
            params["start_date"] = _compact_date(start_date)
        if end_date:
            params["end_date"] = _compact_date(end_date)
    return f"{cfg.base_url}{cfg.endpoint}?{urllib.parse.urlencode(params)}", params


def thetadata_cache_key(params: dict, endpoint: str = DEFAULT_PATH) -> str:
    scope = {"provider": "thetadata", "endpoint": endpoint, **params}
    return sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _completed_session(params: dict) -> bool:
    value = params.get("date")
    if not value:
        return False
    return date.fromisoformat(f"{value[:4]}-{value[4:6]}-{value[6:8]}") < datetime.now(
        ZoneInfo("America/New_York")).date()


def fetch_raw(
    root: str,
    expiration: str | float = "*",
    strike: float | str = "*",
    right: str = "both",
    start_date: str | None = None,
    end_date: str | None = None,
    timeout: float | None = None,
    *,
    date_value: str | None = None,
    config: ThetaDataConfig | None = None,
) -> dict:
    cfg = config or ThetaDataConfig.from_environment()
    url, params = build_trade_quote_url(
        root, expiration, strike, right, start_date, end_date,
        date_value=date_value, config=cfg)
    cache_path = None
    if cfg.cache_directory and _completed_session(params):
        cache_path = Path(cfg.cache_directory) / f"{thetadata_cache_key(params, cfg.endpoint)}.json"
        if cache_path.exists() and not cfg.refresh_completed_sessions:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            cached["cache_status"] = "HIT_COMPLETED_SESSION"
            return cached
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urlopen(request, timeout=timeout or cfg.timeout_seconds) as response:  # nosec B310
        payload = json.loads(response.read().decode("utf-8"))
    fetched_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    result = {
        "payload": payload,
        "request": {
            **params,
            "root": root.upper(),  # internal backwards-compatible provenance only
            "endpoint": cfg.endpoint,
            "exclusive_quote_match": cfg.exclusive_quote_match,
        },
        "fetched_at": fetched_at,
        "provider": "thetadata",
        "provider_api_version": "v3",
        "cache_status": "MISS",
    }
    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def _records(payload: dict | list) -> list[dict]:
    if isinstance(payload, list):
        return payload if not payload or isinstance(payload[0], dict) else []
    if not isinstance(payload, dict):
        return []
    body = payload.get("response", payload)
    if isinstance(body, dict):
        data = body.get("data") or body.get("records") or body.get("results") or []
        header = body.get("header") or payload.get("header") or {}
    else:
        data, header = body, payload.get("header") or {}
    if data and isinstance(data[0], dict):
        # Official v3 option JSON groups rows under
        # {"contract": {...}, "data": [...]}; NDJSON/legacy fixtures are flat.
        if any(isinstance(group.get("data"), list) for group in data):
            flattened = []
            for group in data:
                contract = group.get("contract") or {}
                for row in group.get("data") or []:
                    if isinstance(row, dict):
                        flattened.append({**contract, **row})
            return flattened
        return data
    columns = header.get("format") or header.get("columns") or payload.get("format") or []
    return [dict(zip(columns, row)) for row in data] if columns and data else []


def parse_thetadata_timestamp(value: Any, *, endpoint: str = DEFAULT_PATH,
                              documented_timezone: str | None = None) -> datetime:
    """Parse one v3 timestamp using its endpoint's documented clock semantics."""
    if isinstance(value, (int, float)):
        seconds = (value / 1_000_000_000 if value > 10**16 else
                   value / 1_000_000 if value > 10**13 else
                   value / 1000 if value > 10**10 else value)
        return datetime.fromtimestamp(seconds, timezone.utc)
    raw = str(value).strip()
    if not raw:
        raise ValueError("ThetaData timestamp is empty")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid ThetaData timestamp for {endpoint}: {raw}") from exc
    if parsed.tzinfo is None:
        timezone_name = documented_timezone or THETADATA_ENDPOINT_TIMEZONES.get(endpoint)
        if not timezone_name:
            raise ValueError(f"ThetaData endpoint timezone is undocumented: {endpoint}")
        parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
    return parsed.astimezone(timezone.utc)


def _timestamp(row: dict, keys: tuple[str, ...], fallback_date: str,
               endpoint: str = DEFAULT_PATH) -> tuple[datetime | None, object | None, str | None]:
    for key in keys:
        value = row.get(key)
        if isinstance(value, (int, float)) or isinstance(value, str) and value:
            timezone_name = THETADATA_ENDPOINT_TIMEZONES.get(endpoint)
            return parse_thetadata_timestamp(value, endpoint=endpoint), value, timezone_name
    ms = row.get("ms_of_day", row.get("ms"))
    if isinstance(ms, (int, float)):
        session_date = str(row.get("date") or fallback_date).replace("-", "")
        parsed_date = date(int(session_date[:4]), int(session_date[4:6]), int(session_date[6:8]))
        local = datetime.combine(parsed_date, time(), ZoneInfo("America/New_York")) + timedelta(milliseconds=ms)
        return local.astimezone(timezone.utc), ms, "America/New_York"
    return None, None, THETADATA_ENDPOINT_TIMEZONES.get(endpoint)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None


def _epoch_ms(value: datetime | None) -> int | None:
    return int(value.timestamp() * 1000) if value else None


def normalize_thetadata_conditions(row: dict) -> dict:
    codes = [row.get("condition"), row.get("ext_condition1"), row.get("ext_condition2"),
             row.get("ext_condition3"), row.get("ext_condition4")]
    provider_conditions = []
    canonical = []
    for supplied in codes:
        if supplied in (None, "", 255, "255"):
            continue
        try:
            code = int(supplied)
        except (TypeError, ValueError):
            name = str(supplied).strip().upper()
            provider_conditions.append({"code": supplied, "name": name, "mapped": False})
            if name in {"ISO", "INTERMARKET_SWEEP", "AUCTION", "CROSS"}:
                canonical.append(name)
            continue
        mapping = THETADATA_TRADE_CONDITIONS.get(code)
        provider_conditions.append({"code": code, "name": mapping[0] if mapping else None,
                                    "mapped": mapping is not None})
        if mapping:
            canonical.extend(mapping[1])
    primary = provider_conditions[0] if provider_conditions else {"code": None, "name": None}
    return {
        "provider_condition_code": primary["code"],
        "provider_condition_name": primary["name"],
        "provider_conditions": provider_conditions,
        "canonical_conditions": list(dict.fromkeys(canonical)),
    }


def convert_to_enriched_trades(raw: dict) -> list[dict]:
    request = raw.get("request", {})
    endpoint = request.get("endpoint") or DEFAULT_PATH
    fallback_date = request.get("date") or request.get("start_date") or "1970-01-01"
    output = []
    for row in _records(raw.get("payload", raw)):
        exp = str(row.get("expiration") or row.get("exp") or request.get("expiration") or "")
        if len(exp) == 8 and "-" not in exp:
            exp = f"{exp[:4]}-{exp[4:6]}-{exp[6:]}"
        strike = row.get("strike", request.get("strike"))
        if not isinstance(strike, (int, float)):
            continue
        strike = float(strike)
        right = _right(str(row.get("right") or request.get("right") or "both"))
        if right == "both":
            continue
        price = row.get("price", row.get("trade_price"))
        contracts = row.get("size", row.get("trade_size"))
        if not isinstance(price, (int, float)) or not isinstance(contracts, (int, float)):
            continue
        trade_time, trade_time_raw, source_timezone = _timestamp(
            row, ("trade_timestamp", "timestamp", "trade_time", "sip_timestamp"),
            fallback_date, endpoint)
        quote_time, quote_time_raw, quote_timezone = _timestamp(
            row, ("quote_timestamp", "quote_time"), fallback_date, endpoint)
        quote_age = row.get("quote_age_ms")
        if quote_age is None and trade_time and quote_time:
            quote_age = max(0, int((trade_time - quote_time).total_seconds() * 1000))
        condition_details = normalize_thetadata_conditions(row)
        received_at = raw.get("fetched_at")
        received_dt = parse_thetadata_timestamp(received_at, endpoint=endpoint) if received_at else None
        observed_latency = ((received_dt - trade_time).total_seconds()
                            if received_dt and trade_time else None)
        canonical = {
            "underlying": str(row.get("symbol") or request.get("symbol") or request.get("root") or "").upper(),
            "expiration": exp,
            "strike": strike,
            "option_type": right,
            "trade_timestamp_utc": _iso(trade_time),
            "source_timestamp_raw": trade_time_raw,
            "source_timezone": source_timezone,
            "source_timestamp_utc": _iso(trade_time),
            "received_at_utc": _iso(received_dt),
            "observed_latency_seconds": max(observed_latency, 0) if observed_latency is not None else None,
            "trade_price": float(price),
            "contracts": float(contracts),
            "bid": row.get("bid", row.get("bid_price")),
            "ask": row.get("ask", row.get("ask_price")),
            "bid_size": row.get("bid_size"),
            "ask_size": row.get("ask_size"),
            "exchange": row.get("exchange", row.get("exchange_code")),
            "condition": row.get("condition"),
            **condition_details,
            "quote_timestamp_utc": _iso(quote_time),
            "quote_source_timestamp_raw": quote_time_raw,
            "quote_source_timezone": quote_timezone,
            "quote_age_ms": quote_age,
            "provider": "thetadata",
            "multi_leg_candidate": "MULTI_LEG" in condition_details["canonical_conditions"],
            "multi_leg_candidate_confidence": (.75 if "MULTI_LEG" in
                                                condition_details["canonical_conditions"] else 0.0),
        }
        output.append({
            **canonical,
            # Stable aliases consumed by classify.py.
            "type": right,
            "price": canonical["trade_price"],
            "size": canonical["contracts"],
            "timestamp": _epoch_ms(trade_time),
            "conditions": condition_details["canonical_conditions"],
            "underlying_price": row.get("underlying_price", row.get("underlying")),
            "iv": row.get("iv"), "delta": row.get("delta"), "gamma": row.get("gamma"),
            "vega": row.get("vega"), "vega_unit": row.get("vega_unit"),
            "side_source": "OPRA_QUOTE_INFERENCE_REQUIRED",
            "quote_match": "exclusive_prior_nbbo" if request.get("exclusive_quote_match") else "provider_default",
        })
    return output


def fetch_and_enrich(root: str, expiration: str | float = "*", strike: float | str = "*",
                     right: str = "both", start_date: str | None = None,
                     end_date: str | None = None, *, date_value: str | None = None,
                     config: ThetaDataConfig | None = None) -> list[dict]:
    return convert_to_enriched_trades(fetch_raw(
        root, expiration, strike, right, start_date, end_date,
        date_value=date_value, config=config))
