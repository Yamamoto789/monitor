"""
metrics.py
----------
第二階段：從 normalize.py 標準化後的期權鏈計算市場隱含預期指標

職責：
1. IV Term Structure：按到期日聚合 avg_iv / atm_iv，判斷 backwardation / contango
2. Skew Proxy：以 25-delta（可調）價外合約對比 ATM IV，算 Put Skew / Call Skew
3. Tail Activity Proxy：檢視 Deep OTM 合約的 IV 溢價、Volume/OI 異常放大、OI 集中度，
   輸出 left_tail_risk / right_tail_risk / fat_tail_score
4. Model-free Moments：用 OTM Put/Call 價格積分估計風險中性 variance/skewness/kurtosis
5. Put/Call Ratio：Volume-based 與 OI-based，支援全局與按到期日拆分

設計原則：
- 不依賴檔案 I/O 的純函數，方便單元測試
- 所有權重/門檻皆讀自 config/metrics_params.json，不寫死在邏輯裡
- 每個指標皆附中文 description 說明欄位
"""

import json
import math
from pathlib import Path
from statistics import mean

from market_calendar import year_fraction_to_expiry


CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def load_metrics_params() -> dict:
    with open(CONFIG_DIR / "metrics_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _group_by_expiration(options: list[dict]) -> dict:
    groups: dict = {}
    for opt in options:
        groups.setdefault(opt["expiration"], []).append(opt)
    return dict(sorted(groups.items()))


def _avg_iv(options: list[dict]) -> float | None:
    ivs = [o["iv"] for o in options if o.get("iv") is not None]
    return mean(ivs) if ivs else None


def _atm_iv(options: list[dict]) -> float | None:
    atm = [o for o in options if o.get("moneyness_zone") == "ATM"]
    if atm:
        return _avg_iv(atm)

    # fallback：找不到嚴格落在 ATM zone(0.98~1.02) 的合約時，改用離現價(moneyness=1.0)
    # 最近的履約價代表 ATM。適用情境：履約價間距相對現價過寬(常見於低價股，
    # 例如 $5 一檔但現價落在兩檔中間)，剛好卡在 ATM 帶狀區間外的死角，
    # 但實務上那就是最貼近的 ATM 合約，不該直接放棄整個 Skew/Term Structure 計算
    candidates = [o for o in options if o.get("moneyness") is not None]
    if not candidates:
        return None
    closest_strike = min(candidates, key=lambda o: abs(o["moneyness"] - 1.0))["strike"]
    same_strike = [o for o in candidates if o["strike"] == closest_strike]
    return _avg_iv(same_strike)


# ---------------------------------------------------------------------------
# 1. IV Term Structure
# ---------------------------------------------------------------------------

def compute_iv_term_structure(options: list) -> list:
    """按到期日聚合 avg_iv 與 atm_iv，由近到遠排序"""
    groups = _group_by_expiration(options)
    term_structure = []
    for expiration, opts in groups.items():
        avg_iv = _avg_iv(opts)
        atm_iv = _atm_iv(opts)
        term_structure.append({
            "expiration": expiration,
            "avg_iv": round(avg_iv, 6) if avg_iv is not None else None,
            "atm_iv": round(atm_iv, 6) if atm_iv is not None else None,
            "contract_count": len(opts),
        })
    return term_structure


def determine_term_structure_shape(term_structure: list) -> dict:
    """比較最近月與最遠月的 ATM IV，說明風險主要被定價在哪個期限。

    這裡的「溢價」是年化隱含波動率的相對高低，不是期權權利金的時間
    價值，也不直接提供標的漲跌方向。
    """
    valid = [t for t in term_structure if t["atm_iv"] is not None]
    if len(valid) < 2:
        return {
            "shape": "insufficient_data",
            "description": "到期日數量不足或缺少 ATM 合約，無法判斷 IV 期限結構形狀",
        }

    near, far = valid[0], valid[-1]
    if near["atm_iv"] > far["atm_iv"]:
        shape = "backwardation"
        market_meaning = (
            "近期波動被定價得比遠期更高，常見於財報、政策決議、到期事件、"
            "突發風險或近期避險需求集中；事件落地後，近月 IV 也可能較快回落"
        )
        description = (
            f"近月（{near['expiration']}）ATM IV {near['atm_iv']:.1%} 高於"
            f"遠月（{far['expiration']}）ATM IV {far['atm_iv']:.1%}，"
            f"呈現 backwardation（近月溢價）。{market_meaning}。"
            "這表示風險集中在近期，不代表市場一定看漲或看跌"
        )
    elif near["atm_iv"] < far["atm_iv"]:
        shape = "contango"
        market_meaning = (
            "近期預期相對平靜，而較長期限承載更多累積的不確定性、宏觀風險與"
            "波動均值回歸定價；近月波動相對較便宜，遠月波動相對較貴"
        )
        description = (
            f"近月（{near['expiration']}）ATM IV {near['atm_iv']:.1%} 低於"
            f"遠月（{far['expiration']}）ATM IV {far['atm_iv']:.1%}，"
            f"呈現 contango（遠月溢價）。{market_meaning}。"
            "這不等於完全沒有近期事件，也不代表標的一定上漲或下跌"
        )
    else:
        shape = "flat"
        market_meaning = (
            "不同期限的年化波動定價接近，風險沒有明顯集中於近月或遠月；"
            "仍需結合 IV 絕對水準與自身歷史分位判斷整體風險高低"
        )
        description = f"近月與遠月 ATM IV 相近，期限結構呈現平坦。{market_meaning}"

    return {
        "shape": shape,
        "near_atm_iv": near["atm_iv"],
        "far_atm_iv": far["atm_iv"],
        "market_meaning": market_meaning,
        "direction_caveat": "期限結構反映波動風險被定價在哪個時間段，不直接預測價格方向",
        "description": description,
    }


# ---------------------------------------------------------------------------
# 2. Skew Proxy
# ---------------------------------------------------------------------------

def _closest_by_target_delta(options: list, option_type: str, target_abs_delta: float) -> dict | None:
    candidates = [
        o for o in options
        if (
            o["type"] == option_type
            and o.get("moneyness_zone") in {"OTM", "DEEP_OTM"}
            and o.get("greeks", {}).get("delta") is not None
        )
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda o: abs(abs(o["greeks"]["delta"]) - target_abs_delta))


def _build_skew_description(
    expiration: str,
    atm_iv: float | None,
    otm_put: dict | None,
    otm_call: dict | None,
    put_skew: float | None,
    call_skew: float | None,
    skew_direction: str,
) -> str:
    if skew_direction == "put_skew" and otm_put is not None:
        return (
            f"{expiration} 到期：約 delta {otm_put['greeks']['delta']:.2f} 的價外 Put"
            f"（履約價 {otm_put['strike']}）IV {otm_put['iv']:.1%} 高於 ATM IV {atm_iv:.1%}，"
            "且溢價幅度高於對應價外 Call，顯示市場為左尾（下跌）風險支付較高的保護成本"
        )
    if skew_direction == "call_skew" and otm_call is not None:
        return (
            f"{expiration} 到期：約 delta {otm_call['greeks']['delta']:.2f} 的價外 Call"
            f"（履約價 {otm_call['strike']}）IV {otm_call['iv']:.1%} 高於 ATM IV {atm_iv:.1%}，"
            "且溢價幅度高於對應價外 Put，顯示市場對右尾（上漲）行情的預期較強"
        )
    if skew_direction == "neutral":
        return f"{expiration} 到期：價外 Put 與 Call 的 IV 溢價幅度相近，未顯示明顯偏斜方向"
    return f"{expiration} 到期：缺少足夠的價外合約或 ATM IV 資料，無法計算 Skew"


def compute_skew_by_expiration(options: list, metrics_params: dict | None = None) -> list:
    metrics_params = metrics_params or load_metrics_params()
    target_abs_delta = metrics_params["skew"]["target_abs_delta"]

    groups = _group_by_expiration(options)
    results = []
    for expiration, opts in groups.items():
        atm_iv = _atm_iv(opts)
        otm_put = _closest_by_target_delta(opts, "put", target_abs_delta)
        otm_call = _closest_by_target_delta(opts, "call", target_abs_delta)

        put_skew = otm_put["iv"] - atm_iv if otm_put and otm_put.get("iv") is not None and atm_iv is not None else None
        call_skew = otm_call["iv"] - atm_iv if otm_call and otm_call.get("iv") is not None and atm_iv is not None else None

        if put_skew is None or call_skew is None:
            skew_direction = "unknown"
        elif put_skew > call_skew:
            skew_direction = "put_skew"
        elif call_skew > put_skew:
            skew_direction = "call_skew"
        else:
            skew_direction = "neutral"

        description = _build_skew_description(
            expiration, atm_iv, otm_put, otm_call, put_skew, call_skew, skew_direction
        )

        results.append({
            "expiration": expiration,
            "atm_iv": round(atm_iv, 6) if atm_iv is not None else None,
            "otm_put": {
                "strike": otm_put["strike"], "iv": otm_put.get("iv"), "delta": otm_put["greeks"]["delta"],
                "open_interest": otm_put.get("open_interest"),
            } if otm_put else None,
            "otm_call": {
                "strike": otm_call["strike"], "iv": otm_call.get("iv"), "delta": otm_call["greeks"]["delta"],
                "open_interest": otm_call.get("open_interest"),
            } if otm_call else None,
            "put_skew": round(put_skew, 6) if put_skew is not None else None,
            "call_skew": round(call_skew, 6) if call_skew is not None else None,
            "skew_direction": skew_direction,
            "description": description,
        })
    return results


# ---------------------------------------------------------------------------
# 3. Tail Activity Proxy（不是統計峰度）
# ---------------------------------------------------------------------------

def _observed_total(options: list, field: str) -> float | None:
    values = [row.get(field) for row in options]
    if not values or any(not isinstance(value, (int, float)) or isinstance(value, bool)
                         or not math.isfinite(value) or value < 0 for value in values):
        return None
    return sum(values)


def _volume_oi_ratio(opt: dict) -> float:
    oi = opt.get("open_interest") or 0
    vol = opt.get("volume") or 0
    if oi <= 0:
        return 0.0
    return vol / oi


def _tail_side_metrics(deep_otm_opts: list, all_side_opts: list, atm_iv: float | None) -> dict | None:
    if not deep_otm_opts or any(_observed_total(all_side_opts, field) is None for field in ("open_interest", "volume")):
        return None

    deep_iv = _avg_iv(deep_otm_opts)
    iv_premium_pct = (deep_iv - atm_iv) / atm_iv if (deep_iv is not None and atm_iv) else 0.0

    deep_vol_oi = mean([_volume_oi_ratio(o) for o in deep_otm_opts])
    side_vol_oi = mean([_volume_oi_ratio(o) for o in all_side_opts]) if all_side_opts else 0.0
    if side_vol_oi > 0:
        volume_surge_ratio = deep_vol_oi / side_vol_oi
    else:
        volume_surge_ratio = 1.0 if deep_vol_oi == 0 else 3.0

    deep_oi_total = _observed_total(deep_otm_opts, "open_interest")
    side_oi_total = _observed_total(all_side_opts, "open_interest")
    if side_oi_total is None or deep_oi_total is None:
        return None
    oi_concentration = (deep_oi_total / side_oi_total) if side_oi_total > 0 else 0.0

    return {
        "iv_premium_pct": iv_premium_pct,
        "volume_surge_ratio": volume_surge_ratio,
        "oi_concentration": oi_concentration,
        "deep_otm_open_interest": deep_oi_total,
        "side_open_interest": side_oi_total,
        "deep_otm_avg_iv": deep_iv,
        "deep_otm_contract_count": len(deep_otm_opts),
    }


def _tail_risk_score(side_metrics: dict | None, weights: dict, volume_surge_cap: float) -> float | None:
    if side_metrics is None:
        return None
    iv_component = max(0.0, min(side_metrics["iv_premium_pct"], 1.0))
    surge_component = max(0.0, min(side_metrics["volume_surge_ratio"] / volume_surge_cap, 1.0))
    oi_component = max(0.0, min(side_metrics["oi_concentration"], 1.0))
    score = (
        weights["iv_premium"] * iv_component
        + weights["volume_surge"] * surge_component
        + weights["oi_concentration"] * oi_component
    )
    return round(score * 100, 2)


def _risk_level(score: float | None, thresholds: dict) -> str:
    if score is None:
        return "unknown"
    if score >= thresholds["high"]:
        return "high"
    if score >= thresholds["elevated"]:
        return "elevated"
    return "low"


def _build_tail_description(
    expiration: str,
    left_level: str,
    right_level: str,
    left_score: float | None,
    right_score: float | None,
    put_metrics: dict | None,
    call_metrics: dict | None,
) -> str:
    prefix = f"{expiration} 到期："
    if left_level == "low" and right_level == "low":
        return prefix + "左右尾均未偵測到異常的遠虛值 IV 溢價、成交量或未平倉集中度，尾部風險正常"
    if left_level == "unknown" and right_level == "unknown":
        return prefix + "左右兩側都缺少遠虛值合約，無法判斷尾部風險"

    sentences = []
    if left_level == "unknown":
        sentences.append("左尾缺少遠虛值 Put，無法判斷")
    elif left_level == "low":
        sentences.append("左尾遠虛值 Put 未偵測到異常")
    else:
        iv_pct = put_metrics["iv_premium_pct"] if put_metrics else 0
        level_word = "偏高" if left_level == "high" else "略升高"
        sentences.append(
            f"左尾風險{level_word}（分數 {left_score}），遠虛值 Put 的 IV 溢價約 {iv_pct:.1%}，"
            "顯示下跌保護的定價或活動升高；僅憑快照無法區分主動買入避險與賣方供給"
        )
    if right_level == "unknown":
        sentences.append("右尾缺少遠虛值 Call，無法判斷")
    elif right_level == "low":
        sentences.append("右尾遠虛值 Call 未偵測到異常")
    else:
        iv_pct = call_metrics["iv_premium_pct"] if call_metrics else 0
        level_word = "偏高" if right_level == "high" else "略升高"
        sentences.append(
            f"右尾風險{level_word}（分數 {right_score}），遠虛值 Call 的 IV 溢價約 {iv_pct:.1%}，"
            "顯示上行尾部的定價或活動升高；僅憑快照無法確認是否為主動投機買入"
        )
    return prefix + "；".join(sentences)


def compute_tail_activity_by_expiration(options: list, metrics_params: dict | None = None) -> list:
    metrics_params = metrics_params or load_metrics_params()
    tail_cfg = metrics_params["tail_risk"]
    weights = tail_cfg["weights"]
    volume_surge_cap = tail_cfg["volume_surge_cap"]
    thresholds = tail_cfg["thresholds"]

    groups = _group_by_expiration(options)
    results = []
    for expiration, opts in groups.items():
        atm_iv = _atm_iv(opts)
        puts = [o for o in opts if o["type"] == "put"]
        calls = [o for o in opts if o["type"] == "call"]
        deep_puts = [o for o in puts if o.get("moneyness_zone") == "DEEP_OTM"]
        deep_calls = [o for o in calls if o.get("moneyness_zone") == "DEEP_OTM"]

        put_metrics = _tail_side_metrics(deep_puts, puts, atm_iv)
        call_metrics = _tail_side_metrics(deep_calls, calls, atm_iv)

        left_tail_risk_score = _tail_risk_score(put_metrics, weights, volume_surge_cap)
        right_tail_risk_score = _tail_risk_score(call_metrics, weights, volume_surge_cap)
        available_scores = [
            score for score in (left_tail_risk_score, right_tail_risk_score)
            if score is not None
        ]
        fat_tail_score = round(mean(available_scores), 2) if available_scores else None

        left_tail_risk = _risk_level(left_tail_risk_score, thresholds)
        right_tail_risk = _risk_level(right_tail_risk_score, thresholds)

        description = _build_tail_description(
            expiration, left_tail_risk, right_tail_risk,
            left_tail_risk_score, right_tail_risk_score, put_metrics, call_metrics,
        )

        results.append({
            "expiration": expiration,
            "metric_type": "tail_activity_proxy",
            "is_statistical_kurtosis": False,
            "left_tail_risk": left_tail_risk,
            "left_tail_risk_score": left_tail_risk_score,
            "right_tail_risk": right_tail_risk,
            "right_tail_risk_score": right_tail_risk_score,
            "fat_tail_score": fat_tail_score,
            "put_deep_otm_contract_count": len(deep_puts),
            "call_deep_otm_contract_count": len(deep_calls),
            "put_deep_otm_open_interest": put_metrics["deep_otm_open_interest"] if put_metrics else 0,
            "call_deep_otm_open_interest": call_metrics["deep_otm_open_interest"] if call_metrics else 0,
            "put_open_interest": put_metrics["side_open_interest"] if put_metrics else _observed_total(puts, "open_interest"),
            "call_open_interest": call_metrics["side_open_interest"] if call_metrics else _observed_total(calls, "open_interest"),
            "description": description,
        })
    return results


def compute_kurtosis_by_expiration(options: list, metrics_params: dict | None = None) -> list:
    """Backward-compatible alias; use compute_tail_activity_by_expiration()."""
    return compute_tail_activity_by_expiration(options, metrics_params)


# ---------------------------------------------------------------------------
# 4. Model-free risk-neutral moments (Bakshi-Kapadia-Madan replication)
# ---------------------------------------------------------------------------

def _valid_mid(option: dict) -> float | None:
    bid, ask, mid = option.get("bid"), option.get("ask"), option.get("mid")
    if (
        isinstance(bid, (int, float))
        and isinstance(ask, (int, float))
        and bid >= 0 and ask >= bid and ask > 0
    ):
        return (bid + ask) / 2.0
    if isinstance(mid, (int, float)) and mid > 0:
        return float(mid)
    return None


def _integrate_strike(points: list[tuple[float, float]]) -> float:
    """Trapezoidal integration after consolidating duplicate strikes."""
    by_strike: dict = {}
    for strike, value in points:
        by_strike.setdefault(float(strike), []).append(float(value))
    ordered = sorted(
        (strike, mean(values)) for strike, values in by_strike.items()
    )
    return sum(
        (right_strike - left_strike) * (left_value + right_value) / 2.0
        for (left_strike, left_value), (right_strike, right_value)
        in zip(ordered, ordered[1:])
    )


def _model_free_moment_integrals(
    puts: list[tuple[float, float]],
    calls: list[tuple[float, float]],
    reference: float,
) -> tuple[float, float, float]:
    variance_points = []
    cubic_points = []
    quartic_points = []
    for strike, price in puts:
        log_distance = math.log(reference / strike)
        scale = price / (strike * strike)
        variance_points.append((strike, 2.0 * (1.0 + log_distance) * scale))
        cubic_points.append((
            strike, -(6.0 * log_distance + 3.0 * log_distance ** 2) * scale
        ))
        quartic_points.append((
            strike, (12.0 * log_distance ** 2 + 4.0 * log_distance ** 3) * scale
        ))
    put_v = _integrate_strike(variance_points)
    put_w = _integrate_strike(cubic_points)
    put_x = _integrate_strike(quartic_points)

    variance_points = []
    cubic_points = []
    quartic_points = []
    for strike, price in calls:
        log_distance = math.log(strike / reference)
        scale = price / (strike * strike)
        variance_points.append((strike, 2.0 * (1.0 - log_distance) * scale))
        cubic_points.append((
            strike, (6.0 * log_distance - 3.0 * log_distance ** 2) * scale
        ))
        quartic_points.append((
            strike, (12.0 * log_distance ** 2 - 4.0 * log_distance ** 3) * scale
        ))
    return (
        put_v + _integrate_strike(variance_points),
        put_w + _integrate_strike(cubic_points),
        put_x + _integrate_strike(quartic_points),
    )


def compute_model_free_moments_by_expiration(
    normalized_data: dict, metrics_params: dict | None = None
) -> list:
    """Estimate standardized risk-neutral moments from OTM option prices.

    This is intentionally separate from the activity-based tail proxy.  It
    requires both wings and sufficient strike coverage; no extrapolation or
    zero-price padding is performed when the chain is incomplete.
    """
    metrics_params = metrics_params or load_metrics_params()
    config = metrics_params.get("model_free_moments", {})
    min_side = int(config.get("min_strikes_per_side", 5))
    lower_required = float(config.get("required_lower_strike_ratio", 0.80))
    upper_required = float(config.get("required_upper_strike_ratio", 1.20))
    spot = float(normalized_data["underlying_price"])
    timestamp = normalized_data["timestamp"]
    market = normalized_data.get("market", "US_EQUITY")
    market_params = normalized_data.get("market_params_used") or {}
    risk_free_rate = float(market_params.get("risk_free_rate", 0.0))
    dividend_yield = float(market_params.get("dividend_yield", 0.0))

    results = []
    for expiration, options in _group_by_expiration(normalized_data["options"]).items():
        time_to_expiry = year_fraction_to_expiry(timestamp, expiration, market)
        if time_to_expiry <= 0:
            results.append({
                "expiration": expiration, "status": "unavailable",
                "reason": "expiration has no remaining time",
                "method": "BKM model-free OTM option-price integration",
            })
            continue
        forward = spot * math.exp((risk_free_rate - dividend_yield) * time_to_expiry)
        puts = []
        calls = []
        quote_by_strike: dict = {}
        for option in options:
            strike = option.get("strike")
            price = _valid_mid(option)
            if not isinstance(strike, (int, float)) or strike <= 0 or price is None:
                continue
            quote_by_strike.setdefault(float(strike), {})[option.get("type")] = price
            if option.get("type") == "put" and strike < spot:
                puts.append((float(strike), price))
            elif option.get("type") == "call" and strike > spot:
                calls.append((float(strike), price))

        put_strike_count = len({strike for strike, _ in puts})
        call_strike_count = len({strike for strike, _ in calls})
        lower_ratio = min((strike / spot for strike, _ in puts), default=None)
        upper_ratio = max((strike / spot for strike, _ in calls), default=None)
        coverage_ok = (
            put_strike_count >= min_side
            and call_strike_count >= min_side
            and lower_ratio is not None and lower_ratio <= lower_required
            and upper_ratio is not None and upper_ratio >= upper_required
        )
        coverage = {
            "put_strikes": put_strike_count,
            "call_strikes": call_strike_count,
            "lowest_strike_to_spot": round(lower_ratio, 6) if lower_ratio is not None else None,
            "highest_strike_to_spot": round(upper_ratio, 6) if upper_ratio is not None else None,
            "required_minimum_per_side": min_side,
            "required_lower_strike_ratio": lower_required,
            "required_upper_strike_ratio": upper_required,
        }
        if not coverage_ok:
            results.append({
                "expiration": expiration, "status": "unavailable",
                "reason": "insufficient two-sided OTM strike coverage",
                "method": "BKM model-free OTM option-price integration",
                "coverage": coverage,
            })
            continue

        nearest_strike = min(quote_by_strike, key=lambda strike: abs(strike - spot))
        near_quotes = quote_by_strike[nearest_strike]
        boundary_quotes = [
            near_quotes[side] for side in ("call", "put")
            if side in near_quotes
        ]
        if boundary_quotes:
            boundary_price = mean(boundary_quotes)
            puts.append((spot, boundary_price))
            calls.append((spot, boundary_price))

        v_contract, w_contract, x_contract = _model_free_moment_integrals(
            puts, calls, spot
        )
        discount_growth = math.exp(risk_free_rate * time_to_expiry)
        expected_growth = forward / spot
        mean_log_return = (
            expected_growth - 1.0
            - discount_growth * v_contract / 2.0
            - discount_growth * w_contract / 6.0
            - discount_growth * x_contract / 24.0
        )
        variance = discount_growth * v_contract - mean_log_return ** 2
        third_moment = (
            discount_growth * w_contract
            - 3.0 * mean_log_return * discount_growth * v_contract
            + 2.0 * mean_log_return ** 3
        )
        fourth_moment = (
            discount_growth * x_contract
            - 4.0 * mean_log_return * discount_growth * w_contract
            + 6.0 * mean_log_return ** 2 * discount_growth * v_contract
            - 3.0 * mean_log_return ** 4
        )
        if variance <= 0 or fourth_moment <= 0:
            results.append({
                "expiration": expiration, "status": "unavailable",
                "reason": "integrated moments are non-positive; chain may be sparse or inconsistent",
                "method": "BKM model-free OTM option-price integration",
                "coverage": coverage,
            })
            continue
        skewness = third_moment / variance ** 1.5
        kurtosis = fourth_moment / variance ** 2
        if not all(math.isfinite(value) for value in (skewness, kurtosis)):
            results.append({
                "expiration": expiration, "status": "unavailable",
                "reason": "integrated standardized moments are not finite",
                "method": "BKM model-free OTM option-price integration",
                "coverage": coverage,
            })
            continue
        results.append({
            "expiration": expiration,
            "status": "available",
            "method": "BKM model-free OTM option-price integration",
            "time_to_expiry_years": round(time_to_expiry, 10),
            "forward": round(forward, 6),
            "risk_neutral_variance": round(variance, 10),
            "risk_neutral_skewness": round(skewness, 6),
            "risk_neutral_kurtosis": round(kurtosis, 6),
            "risk_neutral_excess_kurtosis": round(kurtosis - 3.0, 6),
            "coverage": coverage,
            "limitations": (
                "Finite-strike trapezoidal approximation; no wing extrapolation. "
                "Treat as unavailable when coverage checks fail."
            ),
        })
    return results


# ---------------------------------------------------------------------------
# 5. Put/Call Ratio
# ---------------------------------------------------------------------------

def _pcr(options: list) -> dict:
    puts = [o for o in options if o["type"] == "put"]
    calls = [o for o in options if o["type"] == "call"]

    put_volume = _observed_total(puts, "volume")
    call_volume = _observed_total(calls, "volume")
    put_oi = _observed_total(puts, "open_interest")
    call_oi = _observed_total(calls, "open_interest")

    volume_based = (put_volume / call_volume) if call_volume and put_volume is not None else None
    oi_based = (put_oi / call_oi) if call_oi and put_oi is not None else None

    return {
        "volume_based": round(volume_based, 4) if volume_based is not None else None,
        "oi_based": round(oi_based, 4) if oi_based is not None else None,
        "put_volume": put_volume,
        "call_volume": call_volume,
        "put_open_interest": put_oi,
        "call_open_interest": call_oi,
    }


def compute_put_call_ratio(options: list) -> dict:
    overall = _pcr(options)
    groups = _group_by_expiration(options)
    by_expiration = []
    for expiration, opts in groups.items():
        entry = _pcr(opts)
        entry["expiration"] = expiration
        by_expiration.append(entry)
    return {"overall": overall, "by_expiration": by_expiration}


# ---------------------------------------------------------------------------
# 整合入口
# ---------------------------------------------------------------------------

def compute_all_metrics(normalized_data: dict) -> dict:
    """輸入 normalize.normalize_options_chain() 的輸出，回傳完整 metrics 區塊"""
    options = normalized_data["options"]
    metrics_params = load_metrics_params()

    term_structure = compute_iv_term_structure(options)
    term_structure_shape = determine_term_structure_shape(term_structure)
    skew = compute_skew_by_expiration(options, metrics_params)
    tail_activity = compute_tail_activity_by_expiration(options, metrics_params)
    model_free_moments = compute_model_free_moments_by_expiration(
        normalized_data, metrics_params
    )
    pcr = compute_put_call_ratio(options)

    return {
        "implied_volatility_term_structure": term_structure,
        "term_structure_shape": term_structure_shape,
        "skew_by_expiration": skew,
        "tail_activity_by_expiration": tail_activity,
        "model_free_moments_by_expiration": model_free_moments,
        # Deprecated compatibility alias. This is a tail activity proxy, not kurtosis.
        "kurtosis_by_expiration": tail_activity,
        "put_call_open_interest_ratio": pcr["overall"]["oi_based"],
        "put_call_volume_ratio": pcr["overall"]["volume_based"],
        "put_call_ratio_by_expiration": pcr["by_expiration"],
    }


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from normalize import normalize_options_chain

    input_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        __file__).resolve().parent.parent / "examples" / "scene_normal.json"

    with open(input_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    normalized = normalize_options_chain(raw)
    result = compute_all_metrics(normalized)
    print(json.dumps(result, indent=2, ensure_ascii=False))
