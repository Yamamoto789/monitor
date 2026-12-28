"""Futu OpenD adapter for real-time Hong Kong single-stock option chains.

The public engine stays provider-neutral: this module owns Futu symbol aliases,
OpenD connection details, the 30-day option-chain window limit, snapshot
batching, and conversion of Futu's percentage IV into decimal IV.

Accepted user symbols include ``9988.HK``, ``HK.09988``, ``09988`` and
``9988``.  Futu receives ``HK.09988`` while the engine emits ``9988.HK``.

OpenD defaults to 127.0.0.1:11111 and can be overridden with
``FUTU_OPEND_HOST`` / ``FUTU_OPEND_PORT``.  The optional Python SDK is imported
only when a live request is made, so the engine and unit tests keep their
standard-library-only core.
"""

from __future__ import annotations

from typing import Any
from collections.abc import Iterator
import json
import math
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"
_HK_TZ = ZoneInfo("Asia/Hong_Kong")
_FUTU_RE = re.compile(r"^HK\.(\d{1,5})$", re.IGNORECASE)
_YAHOO_RE = re.compile(r"^(\d{1,5})\.HK$", re.IGNORECASE)
_DIGITS_RE = re.compile(r"^\d{1,5}$")


def load_data_source_params() -> dict:
    with open(CONFIG_DIR / "data_source_params.json", "r", encoding="utf-8") as handle:
        return json.load(handle)["futu"]


def _numeric_code(symbol: str) -> str:
    normalized = symbol.strip().upper()
    match = _FUTU_RE.fullmatch(normalized) or _YAHOO_RE.fullmatch(normalized)
    code = match.group(1) if match else normalized
    if not _DIGITS_RE.fullmatch(code):
        raise ValueError(
            f"Futu 港股個股期權需要港股數字代碼，例如 9988.HK 或 HK.09988；收到: {symbol}"
        )
    return code


def is_hk_stock_symbol(symbol: str) -> bool:
    try:
        _numeric_code(symbol)
        return True
    except (TypeError, ValueError):
        return False


def to_futu_symbol(symbol: str) -> str:
    """Convert a supported alias to Futu's ``HK.09988`` form."""
    return f"HK.{int(_numeric_code(symbol)):05d}"


def canonical_symbol(symbol: str) -> str:
    """Return the engine/Yahoo-style canonical symbol, e.g. ``9988.HK``."""
    code = int(_numeric_code(symbol))
    return f"{code:04d}.HK"


def _records(value: Any) -> list[dict]:
    """Accept a pandas DataFrame or already-materialized records."""
    if value is None:
        return []
    if isinstance(value, list):
        return [dict(row) for row in value]
    if isinstance(value, tuple):
        return [dict(row) for row in value]
    if hasattr(value, "to_dict"):
        return [dict(row) for row in value.to_dict("records")]
    raise TypeError(f"無法解析 Futu 回應類型: {type(value).__name__}")


def _ensure_ok(result: tuple, action: str) -> list[dict]:
    ret, data = result
    if ret != 0:
        raise RuntimeError(f"Futu OpenD {action}失敗: {data}")
    return _records(data)


def _open_quote_context() -> Any:
    from importlib import import_module
    try:
        OpenQuoteContext = import_module("futu").OpenQuoteContext
    except ImportError:
        try:
            OpenQuoteContext = import_module("moomoo").OpenQuoteContext
        except ImportError as exc:
            raise RuntimeError(
                "尚未安裝 Futu/Moomoo OpenAPI SDK；請執行 `python3 -m pip install futu-api`，"
                "並先啟動及登入 Futu OpenD"
            ) from exc
        except Exception as exc:
            raise RuntimeError(f"Moomoo OpenAPI SDK 初始化失敗: {exc}") from exc
    except Exception as exc:
        raise RuntimeError(f"Futu OpenAPI SDK 初始化失敗: {exc}") from exc

    host = os.environ.get("FUTU_OPEND_HOST", "127.0.0.1")
    try:
        port = int(os.environ.get("FUTU_OPEND_PORT", "11111"))
    except ValueError as exc:
        raise ValueError("FUTU_OPEND_PORT 必須是整數") from exc
    try:
        return OpenQuoteContext(host=host, port=port)
    except Exception as exc:
        raise RuntimeError(
            f"無法連線 Futu OpenD ({host}:{port})；請確認 OpenD 已啟動、登入且 API 連接埠正確: {exc}"
        ) from exc


def _batches(values: list[str], size: int) -> Iterator[list[str]]:
    for index in range(0, len(values), size):
        yield values[index:index + size]


def fetch_raw(
    symbol: str,
    *,
    quote_ctx: Any = None,
    as_of: date | None = None,
    horizon_days: int | None = None,
    snapshot_batch_size: int | None = None,
) -> dict:
    """Fetch option definitions plus real-time snapshots from a local OpenD.

    ``quote_ctx`` is injectable for tests.  Owned contexts are always closed;
    caller-owned contexts are left open.
    """
    params = load_data_source_params()
    horizon = int(horizon_days if horizon_days is not None else params["option_chain_horizon_days"])
    window_days = int(params["option_chain_window_days"])
    batch_size = int(snapshot_batch_size or params["snapshot_batch_size"])
    if horizon < 0 or window_days < 1 or window_days > 30 or batch_size < 1 or batch_size > 400:
        raise ValueError("Futu horizon/window/batch 設定超出官方限制")

    provider_symbol = to_futu_symbol(symbol)
    start_date = as_of or datetime.now(_HK_TZ).date()
    final_date = start_date + timedelta(days=horizon)
    context = quote_ctx or _open_quote_context()
    owns_context = quote_ctx is None
    try:
        chain_rows: list[dict] = []
        window_start = start_date
        while window_start <= final_date:
            window_end = min(window_start + timedelta(days=window_days - 1), final_date)
            chain_rows.extend(_ensure_ok(
                context.get_option_chain(
                    provider_symbol,
                    start=window_start.isoformat(),
                    end=window_end.isoformat(),
                ),
                f"查詢 {provider_symbol} 期權鏈",
            ))
            window_start = window_end + timedelta(days=1)

        chain_by_code = {
            str(row.get("code")): row for row in chain_rows if row.get("code")
        }
        if not chain_by_code:
            raise RuntimeError(
                f"Futu 沒有回傳 {provider_symbol} 的可用期權合約；"
                "請確認該正股有港股期權及帳戶具備香港期權行情權限"
            )

        underlying_rows = _ensure_ok(
            context.get_market_snapshot([provider_symbol]),
            f"查詢 {provider_symbol} 正股快照",
        )
        if not underlying_rows:
            raise RuntimeError(f"Futu 沒有回傳 {provider_symbol} 正股快照")

        option_snapshots: list[dict] = []
        option_codes = list(chain_by_code)
        for batch in _batches(option_codes, batch_size):
            option_snapshots.extend(_ensure_ok(
                context.get_market_snapshot(batch),
                f"查詢 {provider_symbol} 期權快照",
            ))

        return {
            "requested_symbol": symbol,
            "provider_symbol": provider_symbol,
            "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "chain": list(chain_by_code.values()),
            "underlying_snapshot": underlying_rows[0],
            "option_snapshots": option_snapshots,
        }
    finally:
        if owns_context:
            context.close()


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _integer(value: Any, default: int = 0) -> int:
    parsed = _float(value)
    return int(parsed) if parsed is not None and parsed >= 0 else default


def _option_type(value: Any) -> str | None:
    normalized = str(value).strip().upper()
    if normalized in {"CALL", "C", "1", "OPTIONTYPE.CALL"}:
        return "call"
    if normalized in {"PUT", "P", "2", "OPTIONTYPE.PUT"}:
        return "put"
    return None


def _date(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().replace("/", "-")
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _timestamp(value: Any, fallback: str) -> str:
    if not value or str(value).upper() == "N/A":
        return fallback
    text = str(value).strip().replace(" ", "T")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return fallback
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_HK_TZ)
    return parsed.isoformat()


def convert_to_standard_schema(
    raw: dict,
    *,
    market: str = "HK_EQUITY",
    max_reasonable_iv: float | None = None,
    skip_zero_bid: bool = True,
) -> dict:
    """Convert materialized Futu records to the engine's standard schema."""
    params = load_data_source_params()
    max_iv = float(max_reasonable_iv or params["max_reasonable_iv"])
    provider_symbol = to_futu_symbol(raw.get("provider_symbol") or raw["requested_symbol"])
    canonical = canonical_symbol(provider_symbol)
    underlying = dict(raw.get("underlying_snapshot") or {})
    spot = _float(underlying.get("last_price"))
    if spot is None or spot <= 0:
        raise ValueError("Futu 正股快照缺少有效 last_price；不會以昨收或參考價冒充即時分析價")

    fallback_timestamp = raw.get("fetched_at") or datetime.now(timezone.utc).isoformat()
    timestamp = _timestamp(underlying.get("update_time"), fallback_timestamp)
    chain_by_code = {
        str(row.get("code")): dict(row) for row in raw.get("chain", []) if row.get("code")
    }

    options = []
    for snapshot in raw.get("option_snapshots", []):
        row = {**chain_by_code.get(str(snapshot.get("code")), {}), **dict(snapshot)}
        option_type = _option_type(row.get("option_type"))
        expiration = _date(
            row.get("option_strike_time") or row.get("strike_time") or row.get("expiry_date")
        )
        strike = _float(row.get("option_strike_price") or row.get("strike_price"))
        bid = _float(row.get("bid_price"))
        ask = _float(row.get("ask_price"))
        iv_percent = _float(
            row.get("option_implied_volatility")
            if row.get("option_implied_volatility") is not None
            else row.get("implied_volatility")
        )
        if not option_type or not expiration or strike is None or strike <= 0:
            continue
        if expiration < timestamp[:10]:
            continue
        if bid is None or ask is None or ask <= 0 or ask < bid:
            continue
        if skip_zero_bid and bid <= 0:
            continue
        iv = iv_percent / 100.0 if iv_percent is not None else None
        if iv is None or iv <= 0 or iv > max_iv:
            continue
        contract_size = _float(
            row.get("option_contract_size") or row.get("contract_size")
            or row.get("option_contract_multiplier") or row.get("contract_multiplier")
            or row.get("lot_size")
        )
        options.append({
            "provider_contract_code": row.get("code"),
            "expiration": expiration,
            "strike": strike,
            "type": option_type,
            "bid": bid,
            "ask": ask,
            "mid": round((bid + ask) / 2.0, 6),
            "iv": iv,
            "iv_source": "futu_realtime_snapshot",
            "volume": _integer(row.get("volume")),
            "open_interest": _integer(
                row.get("option_open_interest")
                if row.get("option_open_interest") is not None
                else row.get("open_interest")
            ),
            "contract_multiplier": contract_size,
            "greeks": {
                "delta": _float(row.get("option_delta", row.get("delta"))),
                "gamma": _float(row.get("option_gamma", row.get("gamma"))),
                "vega": _float(row.get("option_vega", row.get("vega"))),
                "theta": _float(row.get("option_theta", row.get("theta"))),
                "rho": _float(row.get("option_rho", row.get("rho"))),
            },
            "quote_timestamp": _timestamp(row.get("update_time"), timestamp),
        })

    if not options:
        raise ValueError(
            f"Futu 回傳了 {len(raw.get('option_snapshots', []))} 張快照，但沒有可分析合約；"
            "請檢查香港期權 LV1 權限、bid/ask、IV 與到期日"
        )

    return {
        "symbol": canonical,
        "market": market,
        "underlying_price": spot,
        "timestamp": timestamp,
        "session": {
            "open": _float(underlying.get("open_price")),
            "high": _float(underlying.get("high_price")),
            "low": _float(underlying.get("low_price")),
            "previous_close": _float(underlying.get("prev_close_price")),
        },
        "options": options,
        "source_metadata": {
            "provider": "Futu OpenD Hong Kong LV1 snapshot",
            "provider_symbol": provider_symbol,
            "requested_symbol": raw.get("requested_symbol"),
            "chain_contracts": len(raw.get("chain", [])),
            "snapshot_contracts": len(raw.get("option_snapshots", [])),
            "usable_contracts": len(options),
            "quote_currency": "HKD",
            "open_interest_freshness": "HK option OI is exchange-updated after regular trading hours",
            "analysis_price": {
                "value": spot,
                "source_field": "underlying_snapshot.last_price",
                "kind": "live_quote",
                "timestamp": timestamp,
                "is_fallback": False,
                "intraday_eligible": True,
                "label": "Futu 港股即時報價",
            },
        },
    }


def fetch_and_convert(symbol: str, market: str = "HK_EQUITY") -> dict:
    return convert_to_standard_schema(fetch_raw(symbol), market=market)
