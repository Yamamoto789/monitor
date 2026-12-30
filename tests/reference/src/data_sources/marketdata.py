"""Market Data option chains. Use cached mode only, never escalate to per-contract pricing."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request
from zoneinfo import ZoneInfo

from data_sources.http_client import urlopen
from data_sources.option_contracts import finite, parse_occ_symbol, valid_quote
from market_calendar import contract_settlement, last_completed_us_session

NY = ZoneInfo("America/New_York")
FIELDS = (
    "optionSymbol",
    "underlying",
    "updated",
    "underlyingPrice",
    "bid",
    "ask",
    "volume",
    "openInterest",
    "iv",
)


def convert(payload: dict, symbol: str) -> dict:
    ids = payload.get("optionSymbol")
    if payload.get("s") != "ok" or not isinstance(ids, list) or not ids:
        raise ValueError("No Market Data option chain")
    for field in FIELDS:
        if not isinstance(payload.get(field), list) or len(payload[field]) != len(ids):
            raise ValueError(f"Incomplete Market Data column: {field}")
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate option contracts")
    times = payload["updated"]
    if not all(type(t) is int for t in times) or len(set(times)) != 1:
        raise ValueError("Inconsistent quote timestamps")
    observed = datetime.fromtimestamp(times[0], timezone.utc)
    spot = payload["underlyingPrice"][0]
    if not finite(spot) or spot <= 0 or any(x != spot for x in payload["underlyingPrice"]):
        raise ValueError("Missing or inconsistent underlying price")
    rows = []
    roots = {"SPX", "SPXW"} if symbol == "SPX" else {symbol}
    for i, contract in enumerate(ids):
        parsed = parse_occ_symbol(contract)
        if parsed["root"] not in roots or payload["underlying"][i] not in roots:
            raise ValueError("Option chain symbol mismatch")
        if observed >= contract_settlement(parsed["expiration"], "US_EQUITY", parsed["root"]):
            continue
        bid, ask, iv, volume, oi = (payload[k][i] for k in ("bid", "ask", "iv", "volume", "openInterest"))
        if not valid_quote(bid, ask, iv, volume, oi):
            continue
        rows.append(
            {
                **parsed,
                "option_symbol": contract,
                "bid": bid,
                "ask": ask,
                "mid": (bid + ask) / 2,
                "iv": iv,
                "volume": int(volume),
                "open_interest": int(oi),
            }
        )
    if {row["type"] for row in rows} != {"call", "put"}:
        raise ValueError("No usable two-sided option chain")
    timestamp = observed.isoformat()
    return {
        "symbol": symbol,
        "timestamp": timestamp,
        "market": "US_EQUITY",
        "underlying_price": spot,
        "options": rows,
        "source_metadata": {
            "provider": "Market Data",
            "quote_timestamp": timestamp,
            "contracts_received": len(ids),
            "contracts_kept": len(rows),
            "roots": sorted({row["root"] for row in rows}),
            "analysis_price": {
                "value": spot,
                "source_field": "underlyingPrice",
                "kind": "cached_quote",
                "timestamp": timestamp,
                "is_fallback": False,
                "intraday_eligible": False,
                "label": "Market Data 快取報價",
            },
        },
    }


def fetch_and_convert(symbol: str) -> dict:
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z]{1,6}", symbol):
        raise ValueError("Unsupported Market Data ticker")
    token = os.environ.get("MONITOR_MARKETDATA_TOKEN", "").strip()
    if not token:
        raise RuntimeError("未設定 Market Data 授權。可先使用 OCC 未平倉量與成交資料。")
    if not token.isascii() or not token.isprintable():
        raise ValueError("Invalid Market Data token format")
    request = Request(f"https://api.marketdata.app/v1/options/chain/{symbol}/?mode=cached&expiration=all")
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urlopen(request, timeout=20) as response:
            if response.status == 204:
                raise RuntimeError("Market Data cache miss. No live request was made.")
            raw = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Market Data cached chain: HTTP {exc.code}") from None
    result = convert(raw, symbol)
    now = datetime.now(timezone.utc)
    observed = datetime.fromisoformat(result["timestamp"])
    if observed > now or observed.astimezone(NY).date() < last_completed_us_session(now):
        raise ValueError("Market Data quote is stale or future dated")
    result["source_metadata"]["received_at_utc"] = now.isoformat()
    return result
