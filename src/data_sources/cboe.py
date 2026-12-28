"""Read authorized local Cboe-format snapshots. The public quotes dashboard is not a batch API."""

import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from data_sources.cboe_csv import MAX_BYTES, NY, parse_spx_csv
from data_sources.option_contracts import parse_occ_symbol, valid_chain
from market_calendar import contract_settlement, last_completed_us_session

CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"


def load_data_source_params() -> dict:
    with open(CONFIG_DIR / "data_source_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _convert_option(raw_opt: dict) -> dict:
    parsed = parse_occ_symbol(raw_opt["option"])
    bid = raw_opt.get("bid") or 0.0
    ask = raw_opt.get("ask") or 0.0
    for value in (bid, ask, raw_opt.get("iv"), raw_opt.get("volume"), raw_opt.get("open_interest")):
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError("Invalid quote or missing contract data")
    if any(int(raw_opt[k]) != raw_opt[k] for k in ("volume", "open_interest")):
        raise ValueError("Invalid contract count")
    mid = (bid + ask) / 2 if (bid or ask) else 0.0

    return {
        **parsed,
        "option_symbol": raw_opt["option"],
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
    max_reasonable_iv: float | None = None,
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
    observed_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    as_of_date = observed_at.astimezone(NY).date().isoformat()
    received_at = raw.get("_received_at_utc")
    latency = None
    if received_at:
        try:
            received = datetime.fromisoformat(str(received_at).replace("Z", "+00:00")).astimezone(
                timezone.utc
            )
            observed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            latency = max(0.0, (received - observed).total_seconds())
            received_at = received.isoformat().replace("+00:00", "Z")
        except ValueError:
            received_at = None
    current_price = data.get("current_price")
    if (
        not isinstance(current_price, (int, float))
        or isinstance(current_price, bool)
        or not math.isfinite(current_price)
        or current_price <= 0
    ):
        raise ValueError(
            "Cboe current_price is unavailable; previous close/daily close will not be used as analysis price"
        )
    day_low, day_high = data.get("low"), data.get("high")
    regular_range_available = (
        isinstance(day_low, (int, float))
        and not isinstance(day_low, bool)
        and day_low > 0
        and isinstance(day_high, (int, float))
        and not isinstance(day_high, bool)
        and day_high >= day_low
    )
    outside_regular_range = bool(regular_range_available and not day_low <= current_price <= day_high)
    session_close = data.get("close")
    reported_previous_close = data.get("prev_day_close")
    previous_close_scope_ambiguous = bool(
        outside_regular_range
        and isinstance(session_close, (int, float))
        and not isinstance(session_close, bool)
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

        if opt["expiration"] == as_of_date and opt["root"] in {"SPX", "SPXW"}:
            if observed_at >= contract_settlement(as_of_date, market, opt["root"]):
                continue

        if skip_zero_bid and (opt["bid"] <= 0 or opt["ask"] <= 0 or opt["ask"] < opt["bid"]):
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
                "outside_regular_session_range"
                if outside_regular_range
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


def local_path(key: str) -> Path:
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,13}", key):
        raise ValueError("Invalid option ticker")
    directory = Path(os.environ.get("MONITOR_CBOE_DIR") or CONFIG_DIR.parent / "runtime" / "cboe")
    path = directory / f"{key}.json"
    if key == "SPX" and (directory / "SPX.csv").is_file():
        if path.is_file():
            raise ValueError("SPX.csv 和 SPX.json 同時存在，請只保留一份授權報價。")
        return directory / "SPX.csv"
    return path


def fetch_and_convert(symbol: str, market: str = "US_EQUITY") -> dict:
    key = symbol.strip().upper().lstrip("_^")
    path = local_path(key)
    if not path.is_file():
        if key == "SPX":
            raise RuntimeError("請選擇「匯入 SPX CSV」，或在本機報價目錄放入 SPX.csv 或 SPX.json。")
        raise RuntimeError(f"No authorized Cboe-format snapshot for {key}")
    if path.suffix == ".csv":
        with path.open("rb") as stream:
            return from_csv(stream.read(MAX_BYTES + 1))
    return _validated(json.loads(path.read_text(encoding="utf-8")), key, market)


def from_csv(body: bytes) -> dict:
    return _validated(parse_spx_csv(body), "SPX", "US_EQUITY", csv_export=True)


def _validated(raw: dict, key: str, market: str, *, csv_export: bool = False) -> dict:
    data = raw["data"]
    if data["symbol"].upper().lstrip("_^") != key:
        raise ValueError("Cboe snapshot underlying mismatch")
    roots = {"SPX", "SPXW"} if key == "SPX" else {key}
    ids = [opt["option"] for opt in data["options"]]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate option contracts")
    for opt in data["options"]:
        if parse_occ_symbol(opt["option"])["root"] not in roots:
            raise ValueError("Cboe contract root mismatch")
    now = datetime.now(timezone.utc)
    raw["_received_at_utc"] = now.isoformat()
    result = convert_to_standard_schema(raw, market)
    observed = datetime.fromisoformat(result["timestamp"].replace("Z", "+00:00"))
    if observed > now or observed.astimezone(NY).date() < last_completed_us_session(now):
        raise ValueError("Cboe snapshot is stale or future dated")
    if not valid_chain(result):
        raise ValueError("No usable two-sided option chain")
    result["symbol"] = key
    metadata = result["source_metadata"]
    metadata.update(
        transport="manual_csv" if csv_export else "local_export",
        contracts_received=len(ids),
        contracts_kept=len(result["options"]),
        roots=sorted({row["root"] for row in result["options"]}),
        expiration_count=len({row["expiration"] for row in result["options"]}),
    )
    if csv_export:
        metadata["timestamp_kind"] = "export_header"
        metadata["analysis_price"].update(
            intraday_eligible=False, source_field="CSV.Last", label="Cboe CSV 延遲快照"
        )
    return result
