"""
normalize.py
------------
第一階段：數據清洗、補全與標準化

職責：
1. 讀取原始期權鏈 JSON
2. 判斷市場類型 (market)，載入對應的市場參數 (risk-free rate, pricing model)
3. Delta 補全邏輯：
   - 如果單筆期權已有 greeks.delta（真實資料源提供）-> 直接信任、使用
   - 如果沒有 -> 依市場類型 fallback 計算：
       - PRECIOUS_METAL_COMEX -> Black-76 (標的為期貨，無股息率概念)
       - 其他市場 -> Black-Scholes-Merton (標的為現貨/準現貨)
4. 標記每筆期權的 ATM / OTM 狀態，供後續 metrics.py 使用

設計原則：
- 不寫死任何交易所 API，僅處理已讀入的 JSON 資料
- Delta 計算函數皆為 pure function，方便單元測試
"""

from typing import Any
import json
import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from market_calendar import year_fraction_to_expiry
from moneyness import classify_moneyness_zone


CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

_FORBIDDEN_ANALYSIS_PRICE_KINDS = {"previous_close", "reference_price"}
_FORBIDDEN_ANALYSIS_PRICE_FIELDS = {
    "previous_close", "prev_close", "prev_day_close", "daily_close", "reference_price",
    "ref_price", "crefprice",
}


def _analysis_price_metadata(raw_data: dict) -> tuple[float, dict]:
    """Validate that the analysis anchor is an explicit quote, not a close fallback."""
    value = raw_data.get("underlying_price")
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        raise ValueError("underlying_price must be a positive numeric analysis price")
    source_metadata = dict(raw_data.get("source_metadata") or {})
    metadata = dict(source_metadata.get("analysis_price") or {})
    if not metadata:
        metadata = {
            "value": float(value),
            "source_field": "underlying_price",
            "kind": "user_supplied",
            "timestamp": raw_data.get("timestamp"),
            "is_fallback": False,
            "intraday_eligible": True,
            "label": "分析基準價",
        }
    source_field = str(metadata.get("source_field") or "").strip().lower()
    kind = str(metadata.get("kind") or "").strip().lower()
    leaf_field = source_field.rsplit(".", 1)[-1]
    if kind in _FORBIDDEN_ANALYSIS_PRICE_KINDS or leaf_field in _FORBIDDEN_ANALYSIS_PRICE_FIELDS:
        raise ValueError(
            f"analysis price cannot use {source_field or kind}; previous/reference close is context only"
        )
    if metadata.get("is_fallback") and not metadata.get("fallback_reason"):
        raise ValueError("analysis price fallback must declare fallback_reason")
    metadata_value = metadata.get("value")
    if metadata_value is not None and (
        not isinstance(metadata_value, (int, float))
        or abs(float(metadata_value) - float(value)) > max(abs(float(value)) * 1e-9, 1e-9)
    ):
        raise ValueError("analysis price metadata value does not match underlying_price")
    metadata.update({"value": float(value), "timestamp": metadata.get("timestamp") or raw_data.get("timestamp")})
    return float(value), metadata


def load_market_params() -> dict:
    with open(CONFIG_DIR / "market_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _norm_cdf(x: float) -> float:
    """標準常態分布累積分布函數 (CDF)，避免額外依賴 scipy"""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def black_scholes_merton_delta(
    underlying_price: float,
    strike: float,
    time_to_expiry: float,
    iv: float,
    risk_free_rate: float,
    dividend_yield: float,
    option_type: str,
) -> float:
    """
    標準 Black-Scholes-Merton Delta，適用標的為現貨/準現貨的市場
    (美股、台股、日股、韓股、中國股票期權、加密貨幣)
    """
    if time_to_expiry <= 0 or iv <= 0:
        # 已到期或無效 IV，回傳極端值代理
        if option_type == "call":
            return 1.0 if underlying_price > strike else 0.0
        else:
            return -1.0 if underlying_price < strike else 0.0

    d1 = (
        math.log(underlying_price / strike)
        + (risk_free_rate - dividend_yield + 0.5 * iv ** 2) * time_to_expiry
    ) / (iv * math.sqrt(time_to_expiry))

    discount_q = math.exp(-dividend_yield * time_to_expiry)

    if option_type == "call":
        return discount_q * _norm_cdf(d1)
    else:
        return discount_q * (_norm_cdf(d1) - 1.0)


def black_76_delta(
    futures_price: float,
    strike: float,
    time_to_expiry: float,
    iv: float,
    risk_free_rate: float,
    option_type: str,
) -> float:
    """
    Black-76 Delta，適用標的為期貨合約的市場 (COMEX 貴金屬期權)
    不需要股息率，直接用期貨價格計算，僅需用無風險利率做折現
    """
    if time_to_expiry <= 0 or iv <= 0:
        if option_type == "call":
            return 1.0 if futures_price > strike else 0.0
        else:
            return -1.0 if futures_price < strike else 0.0

    d1 = (
        math.log(futures_price / strike) + 0.5 * iv ** 2 * time_to_expiry
    ) / (iv * math.sqrt(time_to_expiry))

    discount = math.exp(-risk_free_rate * time_to_expiry)

    if option_type == "call":
        return discount * _norm_cdf(d1)
    else:
        return discount * (_norm_cdf(d1) - 1.0)


def compute_delta_fallback(
    option: dict,
    underlying_price: float,
    as_of: datetime,
    market_params: dict,
    dividend_yield: float = 0.0,
    market: str = "US_EQUITY",
) -> float:
    """
    依市場類型分流計算 delta 的 fallback 邏輯
    """
    pricing_model = market_params["pricing_model"]
    risk_free_rate = option.get("risk_free_rate", market_params["risk_free_rate"])

    time_to_expiry = year_fraction_to_expiry(as_of, option["expiration"], market, root=option.get("root"))
    iv = option["iv"]
    strike = option["strike"]
    option_type = option["type"]

    if pricing_model == "black_76":
        return black_76_delta(
            futures_price=underlying_price,
            strike=strike,
            time_to_expiry=time_to_expiry,
            iv=iv,
            risk_free_rate=risk_free_rate,
            option_type=option_type,
        )
    else:  # black_scholes_merton
        return black_scholes_merton_delta(
            underlying_price=underlying_price,
            strike=strike,
            time_to_expiry=time_to_expiry,
            iv=iv,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            option_type=option_type,
        )


def normalize_options_chain(raw_data: dict) -> dict:
    """
    主入口：讀取原始期權鏈資料，補全 delta，標記 ATM/OTM，回傳標準化後的資料結構
    """
    market = raw_data.get("market", "US_EQUITY")
    market_params_all = load_market_params()

    if market not in market_params_all:
        raise ValueError(
            f"未知市場類型: {market}，請確認 config/market_params.json 是否已定義"
        )

    market_params = market_params_all[market]
    underlying_price, analysis_price = _analysis_price_metadata(raw_data)
    as_of = datetime.fromisoformat(raw_data["timestamp"].replace("Z", "+00:00"))
    source_timezone = raw_data.get("source_timezone") or (raw_data.get("source_metadata") or {}).get("timezone")
    if as_of.tzinfo is None:
        if not source_timezone:
            raise ValueError("timezone-naive source timestamp requires source_timezone")
        as_of = as_of.replace(tzinfo=ZoneInfo(source_timezone))

    def source_instant(value: Any) -> datetime:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            if not source_timezone:
                raise ValueError("timezone-naive option timestamp requires source_timezone")
            parsed = parsed.replace(tzinfo=ZoneInfo(source_timezone))
        return parsed.astimezone(as_of.tzinfo)

    normalized_options = []
    pit_exclusions = {"revision_after_cutoff": 0, "oi_not_yet_available": 0}

    for option in raw_data["options"]:
        opt = dict(option)  # 避免修改原始輸入
        if opt.get("fetched_at") and source_instant(opt["fetched_at"]) > as_of:
            pit_exclusions["revision_after_cutoff"] += 1
            continue
        oi_available = opt.get("open_interest_available_at") or opt.get("oi_available_at")
        if oi_available and source_instant(oi_available) > as_of:
            opt["open_interest"] = None
            opt["oi_pit_status"] = "NOT_YET_AVAILABLE"
            pit_exclusions["oi_not_yet_available"] += 1
        dividend_yield = opt.get(
            "dividend_yield", raw_data.get("dividend_yield", 0.0)
        )
        risk_free_rate = opt.get(
            "risk_free_rate",
            raw_data.get("risk_free_rate", market_params["risk_free_rate"]),
        )
        for name, value in (
            ("dividend_yield", dividend_yield),
            ("risk_free_rate", risk_free_rate),
        ):
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite numeric value")
        opt["dividend_yield"] = float(dividend_yield)
        opt["risk_free_rate"] = float(risk_free_rate)

        # --- Delta 補全邏輯 ---
        existing_greeks = opt.get("greeks") or {}
        existing_delta = existing_greeks.get("delta")

        if existing_delta is not None:
            delta = existing_delta
            delta_source = "provided"
        else:
            delta = compute_delta_fallback(
                option=opt,
                underlying_price=underlying_price,
                as_of=as_of,
                market_params=market_params,
                dividend_yield=opt["dividend_yield"],
                market=market,
            )
            delta_source = f"fallback_{market_params['pricing_model']}"

        opt["greeks"] = {**existing_greeks, "delta": delta}
        opt["delta_source"] = delta_source

        # --- Moneyness / ATM-OTM 標記 ---
        moneyness = opt["strike"] / underlying_price
        opt["moneyness"] = moneyness

        opt["moneyness_zone"] = classify_moneyness_zone(
            opt["type"], opt["strike"], underlying_price, delta=delta
        )

        normalized_options.append(opt)

    context = {
        key: raw_data[key] for key in (
            "prior_session", "session", "realized_volatility", "realized_closes",
            "vix", "vix1d", "session_high", "session_low", "previous_close",
            "source", "source_metadata"
        ) if key in raw_data
    }
    context["source_metadata"] = {
        **dict(context.get("source_metadata") or {}),
        "analysis_price": analysis_price,
    }
    return {
        "symbol": raw_data["symbol"],
        "market": market,
        "underlying_price": underlying_price,
        "timestamp": raw_data["timestamp"],
        "market_params_used": market_params,
        "market_liquidity": dict(raw_data.get("market_liquidity") or {}),
        "context": context,
        "options": normalized_options,
        "pit_exclusions": pit_exclusions,
    }


if __name__ == "__main__":
    import sys

    # Windows 主控台預設編碼常是 cp950/cp1252 而非 UTF-8，
    # 若不強制改成 utf-8，print() 或 redirect 到檔案時中文欄位會被寫壞成無效的 UTF-8 bytes
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    input_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        __file__).resolve().parent.parent / "examples" / "scene_normal.json"

    with open(input_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    result = normalize_options_chain(raw)
    print(json.dumps(result, indent=2, ensure_ascii=False))
