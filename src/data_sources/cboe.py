"""
src/data_sources/cboe.py
------------------------
Cboe 延遲報價 API 的資料源 adapter：把 Cboe 回傳的原始 JSON 轉換成本專案標準的
input schema（normalize.py 吃的格式）。

端點：https://cdn.cboe.com/api/global/delayed_quotes/options/{SYMBOL}.json
（Cboe 公開延遲報價，免 API 金鑰，僅限美股/ETF 期權，對應 market = "US_EQUITY"）

職責分離（呼應 CLAUDE.md「不硬編碼任何單一交易所的特定接口邏輯到核心運算模組」）：
- fetch_raw()：只負責 HTTP 請求，回傳 Cboe 原始 dict，交易所特定的格式細節都關在這個檔案裡
- parse_occ_symbol() / convert_to_standard_schema()：純函數，不依賴網路，方便單元測試；
  normalize.py / metrics.py / matrix.py / signals.py 完全不需要知道資料是從 Cboe 來的

已知限制：
- 只回傳當下可交易的近期到期日（通常是最近 1~2 個到期日），沒有數個月後的到期日，
  用真實資料測 term_structure 時可能只有一筆、term_structure_shape 會是 insufficient_data
- Cboe 對深度價內/幾乎無成交的合約常回傳 iv=0.0，代表「沒有可信的隱含波動率」而非
  「波動率真的是0」，這種殘值會汙染 avg_iv / skew / kurtosis 計算，預設會濾掉
"""

import http.client
import json
import math
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"

CBOE_ENDPOINT = "https://cdn.cboe.com/api/global/delayed_quotes/options/{symbol}.json"
CBOE_QUOTE_ENDPOINT = "https://cdn.cboe.com/api/global/delayed_quotes/quotes/{symbol}.json"
_CBOE_INDEX_ROOTS = {"SPX", "SPXW", "XSP", "NDX", "RUT", "VIX", "OEX"}
_RETRYABLE_HTTP_STATUS = {408, 425, 429, 500, 502, 503, 504}

# OCC 標準期權代碼格式，例如 "AAPL260701C00225000"：
# 根代碼(可變長度) + 到期日YYMMDD(6碼) + C/P(1碼) + 履約價*1000(8碼)
# 這是美股期權業界通用的命名慣例，不是 Cboe 私有格式
_OCC_SYMBOL_RE = re.compile(r"^(?P<root>[A-Z]+)(?P<date>\d{6})(?P<type>[CP])(?P<strike>\d{8})$")


def load_data_source_params() -> dict:
    with open(CONFIG_DIR / "data_source_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def cboe_symbol_candidates(symbol: str) -> list[str]:
    """Cboe index objects use an underscore, while equities/ETFs use plain roots."""
    root = symbol.strip().upper().lstrip("_^")
    candidates = [f"_{root}", root] if root in _CBOE_INDEX_ROOTS else [root, f"_{root}"]
    return list(dict.fromkeys(candidates))


def _request_policy(timeout, max_attempts, backoff_seconds) -> tuple[float, int, float]:
    params = load_data_source_params()["cboe"]
    resolved_timeout = float(timeout if timeout is not None else params["request_timeout_seconds"])
    resolved_attempts = int(max_attempts if max_attempts is not None else params["request_max_attempts"])
    resolved_backoff = float(backoff_seconds if backoff_seconds is not None else params["retry_backoff_seconds"])
    return max(0.1, resolved_timeout), max(1, resolved_attempts), max(0.0, resolved_backoff)


def _is_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in _RETRYABLE_HTTP_STATUS
    return isinstance(exc, (
        urllib.error.URLError,
        TimeoutError,
        ConnectionError,
        http.client.HTTPException,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ))


def _ca_bundle_candidates() -> list[str]:
    """Return explicit CA bundle candidates without weakening TLS checks."""
    candidates = []
    configured = os.environ.get("SSL_CERT_FILE")
    if configured:
        candidates.append(configured)
    try:
        import certifi
        candidates.append(certifi.where())
    except (ImportError, AttributeError, OSError):
        pass
    defaults = ssl.get_default_verify_paths()
    candidates.extend((defaults.cafile, "/etc/ssl/cert.pem",
                       "/etc/ssl/certs/ca-certificates.crt"))
    return list(dict.fromkeys(path for path in candidates if path and os.path.isfile(path)))


def _ssl_context() -> ssl.SSLContext:
    """Build a verifying context from certifi or the host CA bundle."""
    for cafile in _ca_bundle_candidates():
        try:
            return ssl.create_default_context(cafile=cafile)
        except (OSError, ssl.SSLError):
            continue
    # The stdlib context still requires certificate and hostname verification;
    # this path lets platform-specific trust stores explain their own failure.
    return ssl.create_default_context()


def _urlopen_verified(request, timeout):
    context = _ssl_context()
    try:
        return urllib.request.urlopen(request, timeout=timeout, context=context)
    except TypeError as exc:
        # Small test doubles and older urllib shims may not accept context;
        # their default urlopen still performs normal certificate validation.
        if "context" not in str(exc):
            raise
        return urllib.request.urlopen(request, timeout=timeout)


def _format_fetch_error(exc: Exception) -> str:
    detail = str(exc)
    if "CERTIFICATE_VERIFY_FAILED" in detail:
        bundles = _ca_bundle_candidates()
        source = bundles[0] if bundles else "no readable CA bundle"
        return f"{detail} (TLS certificate verification; CA bundle: {source})"
    return detail


def _fetch_json_with_retry(url: str, timeout: float, max_attempts: int,
                           backoff_seconds: float) -> tuple[Optional[dict], list[str]]:
    errors = []
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    for attempt in range(1, max_attempts + 1):
        try:
            with _urlopen_verified(req, timeout) as resp:
                return json.loads(resp.read().decode("utf-8")), errors
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                http.client.HTTPException, json.JSONDecodeError,
                UnicodeDecodeError) as exc:
            errors.append(f"attempt {attempt}/{max_attempts}: {_format_fetch_error(exc)}")
            if attempt >= max_attempts or not _is_retryable_error(exc):
                break
            time.sleep(backoff_seconds * (2 ** (attempt - 1)))
    return None, errors


def fetch_raw(symbol: str, timeout: float = None, max_attempts: int = None,
              backoff_seconds: float = None) -> dict:
    """Fetch a Cboe chain, transparently handling index roots such as ``_SPX``."""
    timeout, max_attempts, backoff_seconds = _request_policy(
        timeout, max_attempts, backoff_seconds)
    errors = []
    for candidate in cboe_symbol_candidates(symbol):
        url = CBOE_ENDPOINT.format(symbol=candidate)
        payload, attempt_errors = _fetch_json_with_retry(
            url, timeout, max_attempts, backoff_seconds)
        if payload is not None:
            payload["_received_at_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            if (payload.get("data") or {}).get("options"):
                return payload
            errors.append(f"{candidate}: empty option chain")
        else:
            errors.append(f"{candidate}: {'; '.join(attempt_errors)}")
    raise RuntimeError(f"Cboe 未回傳 {symbol.upper()} 期權鏈（{'；'.join(errors)}）")


def fetch_quote_raw(symbol: str, timeout: float = None, max_attempts: int = None,
                    backoff_seconds: float = None) -> dict:
    """Fetch a delayed Cboe quote object (used for VIX/VIX1D context)."""
    timeout, max_attempts, backoff_seconds = _request_policy(
        timeout, max_attempts, backoff_seconds)
    errors = []
    for candidate in cboe_symbol_candidates(symbol):
        url = CBOE_QUOTE_ENDPOINT.format(symbol=candidate)
        payload, attempt_errors = _fetch_json_with_retry(
            url, timeout, max_attempts, backoff_seconds)
        if payload is not None:
            payload["_received_at_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            if isinstance((payload.get("data") or {}).get("current_price"), (int, float)):
                return payload
            errors.append(f"{candidate}: empty quote")
        else:
            errors.append(f"{candidate}: {'; '.join(attempt_errors)}")
    raise RuntimeError(f"Cboe 未回傳 {symbol.upper()} 報價（{'；'.join(errors)}）")


def fetch_volatility_context() -> tuple[dict, list[str]]:
    """Best-effort VIX1D/VIX enrichment; failures are returned as metadata."""
    context, warnings = {}, []
    for symbol, key in (("VIX1D", "vix1d"), ("VIX", "vix")):
        try:
            payload = fetch_quote_raw(symbol)
            context[key] = payload["data"]["current_price"]
            context[f"{key}_timestamp"] = payload.get("timestamp")
        except RuntimeError as exc:
            warnings.append(str(exc))
    return context, warnings


def parse_occ_symbol(occ_symbol: str) -> dict:
    """解析 OCC 標準期權代碼，回傳 {root, expiration, type, strike}"""
    match = _OCC_SYMBOL_RE.match(occ_symbol)
    if not match:
        raise ValueError(f"無法解析的 OCC 期權代碼: {occ_symbol}")

    date_str = match.group("date")
    expiration = f"20{date_str[0:2]}-{date_str[2:4]}-{date_str[4:6]}"
    option_type = "call" if match.group("type") == "C" else "put"
    strike = int(match.group("strike")) / 1000.0

    return {"root": match.group("root"), "expiration": expiration, "type": option_type, "strike": strike}


def _convert_option(raw_opt: dict) -> dict:
    parsed = parse_occ_symbol(raw_opt["option"])
    bid = raw_opt.get("bid") or 0.0
    ask = raw_opt.get("ask") or 0.0
    mid = (bid + ask) / 2 if (bid or ask) else 0.0

    return {
        "expiration": parsed["expiration"],
        "strike": parsed["strike"],
        "type": parsed["type"],
        "bid": bid,
        "ask": ask,
        "mid": round(mid, 6),
        "iv": raw_opt.get("iv"),
        "volume": int(raw_opt.get("volume") or 0),
        "open_interest": int(raw_opt.get("open_interest") or 0),
        "greeks": {"delta": raw_opt.get("delta")},
    }


def normalize_cboe_timestamp(value: str) -> dict:
    """Localize the delayed-chain source clock before converting it to UTC.

    Cboe's delayed quote CDN currently emits an unqualified UTC clock. An
    already-qualified timestamp is respected and not re-localized. Treating
    the naive value as US Eastern moves it four or five hours into the future
    and can falsely turn an open-session snapshot into a post-close report.
    """
    raw = str(value).strip()
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
        source_timezone = "UTC"
        timezone_status = "KNOWN_ENDPOINT_CONVENTION"
    else:
        source_timezone = str(parsed.tzinfo)
        timezone_status = "EXPLICIT_OFFSET"
    utc = parsed.astimezone(timezone.utc)
    return {
        "source_timestamp_raw": raw,
        "source_timezone": source_timezone,
        "source_timezone_status": timezone_status,
        "source_timestamp_utc": utc.isoformat().replace("+00:00", "Z"),
    }


def convert_to_standard_schema(
    raw: dict,
    market: str = "US_EQUITY",
    skip_zero_iv: bool = True,
    max_reasonable_iv: float = None,
    skip_zero_bid: bool = True,
) -> dict:
    """
    把 Cboe 原始 JSON 轉成本專案 normalize.py 吃的標準 input schema（純函數，不打網路）。
    - skip_zero_iv=True 時濾掉 iv<=0 的合約，理由見檔案頂端說明
    - max_reasonable_iv 為 None 時讀 config/data_source_params.json 的門檻(預設2.0)，
      濾掉隱含波動率反推失敗產生的異常大殘值
    - skip_zero_bid=True 時濾掉 bid=0 的合約：這種合約沒有真實買方報價，
      (ask-bid)/mid 這類相對價差公式在 bid=0 時會恆等於 2.0(數學上的常數，
      跟實際報價高低無關)，導致 signals.py 把整批深度價外/無成交的合約
      誤判成流動性異常；同時這類合約的 iv 通常也是用不可靠的殘值(ask-only)反推，
      會污染 metrics.py 的 avg_iv/skew/kurtosis。bid=0 在深度價外是常態(合約
      接近歸零、沒有經濟誘因去掛買單)，不是異常，直接濾掉比較誠實
    - 一律濾掉已過期的到期日合約(expiration 早於資料時間戳當天)，這是結構性正確性處理，不受門檻影響
    """
    if max_reasonable_iv is None:
        max_reasonable_iv = load_data_source_params()["cboe"]["max_reasonable_iv"]

    data = raw["data"]
    timestamp_str = raw["timestamp"]
    timestamp_details = normalize_cboe_timestamp(timestamp_str)
    timestamp = timestamp_details["source_timestamp_utc"]
    as_of_date = timestamp[:10]
    received_at = raw.get("_received_at_utc")
    latency = None
    if received_at:
        try:
            received = datetime.fromisoformat(str(received_at).replace("Z", "+00:00")).astimezone(timezone.utc)
            observed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            latency = max(0.0, (received - observed).total_seconds())
            received_at = received.isoformat().replace("+00:00", "Z")
        except ValueError:
            received_at = None
    current_price = data.get("current_price")
    if not isinstance(current_price, (int, float)) or isinstance(current_price, bool) or current_price <= 0:
        raise ValueError(
            "Cboe current_price is unavailable; previous close/daily close will not be used as analysis price"
        )
    day_low, day_high = data.get("low"), data.get("high")
    regular_range_available = (
        isinstance(day_low, (int, float)) and not isinstance(day_low, bool) and day_low > 0
        and isinstance(day_high, (int, float)) and not isinstance(day_high, bool) and day_high >= day_low
    )
    outside_regular_range = bool(
        regular_range_available and not day_low <= current_price <= day_high
    )
    session_close = data.get("close")
    reported_previous_close = data.get("prev_day_close")
    previous_close_scope_ambiguous = bool(
        outside_regular_range
        and isinstance(session_close, (int, float)) and not isinstance(session_close, bool)
        and isinstance(reported_previous_close, (int, float))
        and not isinstance(reported_previous_close, bool)
        and math.isclose(session_close, reported_previous_close, rel_tol=0.0, abs_tol=1e-9)
    )

    options = []
    for raw_opt in data["options"]:
        try:
            opt = _convert_option(raw_opt)
        except ValueError:
            continue  # 代碼格式無法解析的合約直接跳過(防禦性處理)

        if opt["expiration"] < as_of_date:
            continue  # 已過期的到期日合約，理論上不該出現在報價快照裡

        if skip_zero_bid and (
            opt["bid"] <= 0 or opt["ask"] <= 0 or opt["ask"] < opt["bid"]
        ):
            continue

        if skip_zero_iv and (opt["iv"] is None or opt["iv"] <= 0):
            continue

        if opt["iv"] is not None and opt["iv"] > max_reasonable_iv:
            continue

        options.append(opt)

    result = {
        "symbol": data["symbol"],
        "market": market,
        "underlying_price": current_price,
        "timestamp": timestamp,
        "options": options,
    }
    session = {
        "open": data.get("open"),
        "high": data.get("high"),
        "low": data.get("low"),
        "close": session_close,
        "previous_close": None if previous_close_scope_ambiguous else reported_previous_close,
    }
    if any(isinstance(value, (int, float)) and value > 0 for value in session.values()):
        result["session"] = session
        result["session_high"] = session["high"]
        result["session_low"] = session["low"]
        result["previous_close"] = session["previous_close"]
    result["source_metadata"] = {
        "provider": "Cboe delayed quotes",
        "quote_timestamp": timestamp,
        **timestamp_details,
        "received_at_utc": received_at,
        "observed_latency_seconds": latency,
        "session_ohlc_available": bool(result.get("session")),
        "analysis_price": {
            "value": current_price,
            "source_field": "data.current_price",
            "kind": "extended_hours_or_mixed_session_quote" if outside_regular_range else "delayed_quote",
            "timestamp": timestamp,
            "is_fallback": False,
            "intraday_eligible": not outside_regular_range,
            "label": "Cboe 延遲盤外價格" if outside_regular_range else "Cboe 延遲現價",
            "range_check_status": (
                "outside_regular_session_range" if outside_regular_range
                else "inside_or_regular_range_unavailable"
            ),
            "regular_session_range": [day_low, day_high] if regular_range_available else None,
            "previous_close_scope_status": (
                "ambiguous_after_session_roll" if previous_close_scope_ambiguous else "reported"
            ),
        },
    }
    if isinstance(session_close, (int, float)) and not isinstance(session_close, bool) and session_close > 0:
        result["source_metadata"]["session_close"] = {
            "value": session_close,
            "source_field": "data.close",
            "kind": "regular_session_close",
            "timestamp": timestamp,
            "label": "Cboe 正規時段收盤",
        }
    if previous_close_scope_ambiguous:
        result["source_metadata"]["reported_previous_close"] = {
            "value": reported_previous_close,
            "source_field": "data.prev_day_close",
            "status": "ambiguous_after_session_roll",
            "use": "provenance_only",
        }
    return result


def fetch_and_convert(symbol: str, market: str = "US_EQUITY", enrich_volatility: bool = True) -> dict:
    """一步到位：抓資料 + 轉換成本專案標準 schema"""
    raw = fetch_raw(symbol)
    result = convert_to_standard_schema(raw, market)
    # Cboe index payloads use venue-specific forms such as ``^SPX``.  Keep the
    # public report/API identifier canonical so refresh/export can reuse it.
    result["symbol"] = symbol.strip().upper().lstrip("_^")
    if enrich_volatility and result["symbol"] in {"SPX", "SPXW", "XSP"}:
        volatility, warnings = fetch_volatility_context()
        result.update({key: value for key, value in volatility.items() if not key.endswith("_timestamp")})
        result["source_metadata"].update({
            "volatility_context": {
                "vix1d_timestamp": volatility.get("vix1d_timestamp"),
                "vix_timestamp": volatility.get("vix_timestamp"),
            },
            "enrichment_warnings": warnings,
        })
    return result


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    symbol = sys.argv[1] if len(sys.argv) > 1 else "AAPL"
    standardized = fetch_and_convert(symbol)
    print(json.dumps(standardized, indent=2, ensure_ascii=False))
