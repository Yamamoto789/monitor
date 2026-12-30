"""
classify.py
-----------
美股期權逐筆成交分類器：Taker 方向（Quote Rule）/ Sweep（跨所掃單）/ Block（大宗）。

背景：美股期權交易所不像 Deribit 原生標記主動方向，必須從「成交 vs 成交當下 NBBO」
推斷。本模組把這三段判定寫成純函數，任何能提供下述 enriched trade 的資料源
（ThetaData / Databento / Polygon…）都能直接用，判定邏輯與資料源徹底解耦。

輸入 schema（enriched trade——美股 adapter 的產出契約，見 data_sources/thetadata.py）：
  {
    "expiration": "2026-01-17", "strike": 240.0, "type": "call" | "put",
    "price": 3.25,            # 成交價（每股權利金）
    "size": 50,               # 張數
    "bid": 3.20, "ask": 3.25, # 成交當下（前）的 NBBO，缺失可為 None
    "timestamp": 1783280000123,  # 毫秒 epoch
    "exchange": "CBOE",       # 執行交易所代碼
    "conditions": ["ISO"],    # 成交條件碼列表（可選）
    "underlying_price": 238.5,   # 可選，供 flow.py 算 moneyness
    "iv": 0.32,                  # 可選，成交 IV
  }

輸出：本專案標準 trade schema（src/flow.py 的輸入）＋ sweep/block 標記：
  {expiration, strike, type, side("buy"/"sell"), amount, price, iv,
   index_price, block(bool), sweep(bool), sweep_id, liquidation(False), timestamp}

三段判定：
1. Quote Rule（Lee-Ready）：成交價 >= ask -> 買方主動；<= bid -> 賣方主動；
   介於其間比中點；正好在中點用 tick test（與同合約上一筆成交價比）。
   NBBO 缺失或交叉（bid>ask，資料異常）時退回 tick test；仍無法判定 -> 剔除並計數，
   不硬猜方向汙染下游淨流。
2. Sweep：同一合約、同方向、時間間隔 <= window_ms 的連續成交聚成一簇；
   簇內「跨 >= min_exchanges 家交易所且 >= min_legs 腿」或任一腿帶 ISO 條件碼
   -> 判為掃單（急速吃單、不惜暴露意圖——知情資金的足跡）。
3. Block：單筆張數 >= min_size、或權利金 >= min_premium_usd、或帶大宗/樓面條件碼
   -> 判為大宗（機構協商單，「大但不急」，與 sweep 的「急」形成歸因對照）。

門檻全部在 config/classify_params.json，不寫死。
"""

from typing import Any
import json
from pathlib import Path

from trade_time import canonical_trade_time, canonical_trade_time_ms

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def _timestamp_ms(value: Any) -> int:
    result = canonical_trade_time_ms({"timestamp": value})
    return result or 0


def load_classify_params() -> dict:
    with open(CONFIG_DIR / "classify_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# 1. Taker 方向（Quote Rule + tick test fallback）
# ---------------------------------------------------------------------------

def classify_side_detail(
    price: float,
    bid: float | None,
    ask: float | None,
    prev_price: float | None = None,
    *,
    quote_age_ms: float | None = None,
    max_high_confidence_quote_age_ms: float = 500,
    max_usable_quote_age_ms: float = 2000,
) -> dict:
    """Return side plus the rule and confidence used; never silently guesses."""
    severely_stale = (isinstance(quote_age_ms, (int, float)) and
                      quote_age_ms > max_usable_quote_age_ms)
    moderately_stale = (isinstance(quote_age_ms, (int, float)) and
                        quote_age_ms > max_high_confidence_quote_age_ms)
    if (not severely_stale and
        bid is not None and ask is not None
        and ask > 0 and bid >= 0 and ask >= bid
    ):
        confidence_scale = .6 if moderately_stale else 1.0
        if price >= ask:
            return {"side": "buy", "method": "AT_ASK", "confidence": 1.0 * confidence_scale,
                    "quote_quality": "MODERATELY_STALE" if moderately_stale else "FRESH"}
        if price <= bid:
            return {"side": "sell", "method": "AT_BID", "confidence": 1.0 * confidence_scale,
                    "quote_quality": "MODERATELY_STALE" if moderately_stale else "FRESH"}
        mid = (bid + ask) / 2.0
        if price > mid:
            return {"side": "buy", "method": "ABOVE_MID", "confidence": .7 * confidence_scale,
                    "quote_quality": "MODERATELY_STALE" if moderately_stale else "FRESH"}
        if price < mid:
            return {"side": "sell", "method": "BELOW_MID", "confidence": .7 * confidence_scale,
                    "quote_quality": "MODERATELY_STALE" if moderately_stale else "FRESH"}
    if prev_price is not None:
        if price > prev_price:
            return {"side": "buy", "method": "TICK_UP", "confidence": .4,
                    "quote_quality": "SEVERELY_STALE" if severely_stale else "UNUSABLE"}
        if price < prev_price:
            return {"side": "sell", "method": "TICK_DOWN", "confidence": .4,
                    "quote_quality": "SEVERELY_STALE" if severely_stale else "UNUSABLE"}
    return {"side": None, "method": "UNKNOWN", "confidence": 0.0,
            "quote_quality": "SEVERELY_STALE" if severely_stale else "UNUSABLE"}


def classify_side(
    price: float, bid: float | None, ask: float | None, prev_price: float | None = None
) -> str | None:
    """
    回傳 "buy" / "sell" / None（無法判定）。
    - 標準 Quote Rule：貼 ask 為買方主動、貼 bid 為賣方主動、其間比中點
    - NBBO 缺失或交叉時退回 tick test（與上一筆成交價比）
    """
    return classify_side_detail(price, bid, ask, prev_price)["side"]


# ---------------------------------------------------------------------------
# 2. Sweep 聚類
# ---------------------------------------------------------------------------

def _contract_key(t: dict) -> tuple:
    return (t["expiration"], t["strike"], t["type"])


def detect_sweeps(trades: list, window_ms: int, min_exchanges: int,
                  min_legs: int, iso_codes: list) -> list:
    """
    對「已判定方向」的成交做掃單聚類。
    就地為每筆 trade 標注 sweep(bool) / sweep_id(str|None)，並回傳簇摘要列表：
      [{sweep_id, expiration, strike, type, side, legs, total_size,
        exchanges, span_ms}]
    """
    iso_set = set(iso_codes)
    for t in trades:
        t["sweep"] = False
        t["sweep_id"] = None

    ordered = sorted(
        (t for t in trades if t.get("side")),
        key=lambda t: (_contract_key(t), t["side"], canonical_trade_time_ms(t) or 0),
    )

    clusters = []
    current: list = []
    for t in ordered:
        if current and (
            _contract_key(t) != _contract_key(current[-1])
            or t["side"] != current[-1]["side"]
            or (canonical_trade_time_ms(t) or 0) -
            (canonical_trade_time_ms(current[-1]) or 0) > window_ms
        ):
            clusters.append(current)
            current = []
        current.append(t)
    if current:
        clusters.append(current)

    summaries = []
    seq = 0
    for cluster in clusters:
        exchanges = {t.get("exchange") for t in cluster if t.get("exchange")}
        has_iso = any(iso_set & set(t.get("conditions") or []) for t in cluster)
        is_sweep = (len(exchanges) >= min_exchanges and len(cluster) >= min_legs) or has_iso
        if not is_sweep:
            continue
        seq += 1
        head = cluster[0]
        sweep_id = f"swp-{head['expiration']}-{head['strike']:g}-{head['type']}-{seq}"
        for t in cluster:
            t["sweep"] = True
            t["sweep_id"] = sweep_id
        ts = [canonical_trade_time_ms(t) or 0 for t in cluster]
        summaries.append({
            "sweep_id": sweep_id,
            "expiration": head["expiration"], "strike": head["strike"],
            "type": head["type"], "side": head["side"],
            "legs": len(cluster),
            "total_size": round(sum(t["size"] for t in cluster), 2),
            "exchanges": sorted(exchanges),
            "span_ms": max(ts) - min(ts),
        })
    return summaries


# ---------------------------------------------------------------------------
# 3. Block 判定
# ---------------------------------------------------------------------------

def is_block(trade: dict, min_size: float, min_premium_usd: float,
             multiplier: float | None, block_codes: list) -> bool:
    if trade["size"] >= min_size:
        return True
    if multiplier is not None and trade["price"] * trade["size"] * multiplier >= min_premium_usd:
        return True
    return bool(set(block_codes) & set(trade.get("conditions") or []))


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def classify_trades(enriched_trades: list, params: dict | None = None) -> dict:
    """
    enriched trades -> 標準 trade schema（flow.py 直接可吃）。

    回傳 {
      "trades": [...標準 schema，含 sweep/block 標記...],
      "sweeps": [...簇摘要...],
      "unclassified_count": n,   # NBBO 缺失且 tick test 無法判定，被剔除的筆數
    }
    """
    if params is None:
        params = load_classify_params()

    # tick test 需要「同合約上一筆成交價」：先按合約+時間排序建立前價
    ordered = sorted(enriched_trades, key=lambda t: (
        _contract_key(t), canonical_trade_time_ms(t) or 0))
    prev_price: dict = {}
    working = []
    all_working = []
    unclassified = 0
    for t in ordered:
        key = _contract_key(t)
        classification = classify_side_detail(
            t["price"], t.get("bid"), t.get("ask"), prev_price.get(key),
            quote_age_ms=t.get("quote_age_ms"),
            max_high_confidence_quote_age_ms=float(
                params.get("max_high_confidence_quote_age_ms", 500)),
            max_usable_quote_age_ms=float(params.get("max_usable_quote_age_ms", 2000)))
        side = classification["side"]
        prev_price[key] = t["price"]
        enriched = {**t, **classification}
        all_working.append(enriched)
        if side is None:
            unclassified += 1
            continue
        working.append(enriched)

    sweeps = detect_sweeps(
        working,
        window_ms=params["sweep_window_ms"],
        min_exchanges=params["sweep_min_exchanges"],
        min_legs=params["sweep_min_legs"],
        iso_codes=params["iso_condition_codes"],
    )

    multiplier = params.get("contract_multiplier", 100)
    standard = []
    all_standard = []
    trade_multiplier: float | None
    multiplier_source: str | None
    for t in all_working:
        adjusted = bool(t.get("adjusted") or t.get("is_adjusted"))
        supplied_multiplier = t.get("multiplier", t.get("contract_multiplier"))
        if supplied_multiplier is None and not adjusted:
            trade_multiplier = float(multiplier)
            multiplier_source = "US_STANDARD_CONTRACT_CONVENTION"
        else:
            try:
                trade_multiplier = float(supplied_multiplier) if supplied_multiplier is not None else None
                if trade_multiplier is not None and trade_multiplier <= 0:
                    trade_multiplier = None
            except (TypeError, ValueError):
                trade_multiplier = None
            multiplier_source = t.get("multiplier_source")
        record = {
            "expiration": t["expiration"],
            "strike": t["strike"],
            "type": t["type"],
            "side": t["side"],
            "classification_method": t["method"],
            "classification_confidence": t["confidence"],
            "quote_quality": t.get("quote_quality"),
            "amount": float(t["size"]),
            "price": t["price"],
            "iv": t.get("iv"),
            "index_price": t.get("underlying_price"),
            "delta": (t.get("greeks") or {}).get("delta", t.get("delta")),
            "gamma": (t.get("greeks") or {}).get("gamma", t.get("gamma")),
            "vega": (t.get("greeks") or {}).get("vega", t.get("vega")),
            "vega_unit": t.get("vega_unit"),
            "multiplier": trade_multiplier,
            "multiplier_source": multiplier_source,
            "multiplier_verified": trade_multiplier is not None,
            "notional_status": "AVAILABLE" if trade_multiplier is not None else "UNAVAILABLE",
            "notional_reason": None if trade_multiplier is not None else "UNKNOWN_CONTRACT_MULTIPLIER",
            "adjusted": adjusted,
            "quote_age_ms": t.get("quote_age_ms"),
            "block": is_block(t, params["block_min_size"], params["block_min_premium_usd"],
                              trade_multiplier, params["block_condition_codes"]),
            "sweep": t.get("sweep", False),
            "sweep_id": t.get("sweep_id"),
            "liquidation": False,  # 美股無強平概念
            "timestamp": canonical_trade_time(t),
            "trade_timestamp_utc": t.get("trade_timestamp_utc"),
            "trade_timestamp": t.get("trade_timestamp"),
            "conditions": list(t.get("conditions") or []),
        }
        for greek in ("delta", "gamma", "vega", "iv"):
            for suffix in ("source", "as_of", "age_seconds", "quality"):
                field = f"{greek}_{suffix}"
                if t.get(field) is not None:
                    record[field] = t[field]
        all_standard.append(record)
        if t["side"] is not None:
            standard.append(record)

    total = len(all_standard)
    return {
        "trades": standard,
        "all_trades": all_standard,
        "sweeps": sweeps,
        "unclassified_count": unclassified,
        "classification_coverage": len(standard) / total if total else None,
        "method_counts": {
            method: sum(t["classification_method"] == method for t in all_standard)
            for method in sorted({t["classification_method"] for t in all_standard})
        },
    }


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    # 無檔案參數時跑一段合成 tape 示範三段判定
    demo = [
        {"expiration": "2026-01-17", "strike": 240.0, "type": "call", "price": 3.25,
         "size": 80, "bid": 3.20, "ask": 3.25, "timestamp": 1000, "exchange": "CBOE",
         "conditions": ["ISO"], "underlying_price": 238.5, "iv": 0.32},
        {"expiration": "2026-01-17", "strike": 240.0, "type": "call", "price": 3.25,
         "size": 120, "bid": 3.20, "ask": 3.25, "timestamp": 1300, "exchange": "PHLX",
         "conditions": ["ISO"], "underlying_price": 238.5, "iv": 0.32},
        {"expiration": "2026-01-17", "strike": 200.0, "type": "put", "price": 1.10,
         "size": 500, "bid": 1.10, "ask": 1.15, "timestamp": 5000, "exchange": "MIAX",
         "conditions": [], "underlying_price": 238.5, "iv": 0.45},
    ]
    print(json.dumps(classify_trades(demo), indent=2, ensure_ascii=False))
