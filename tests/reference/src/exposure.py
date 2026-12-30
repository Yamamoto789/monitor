"""
exposure.py
-----------
高階矩陣第一批：Greeks 曝險層。

由標準化期權鏈（normalize.py 輸出）計算：
1. GEX（Dealer Gamma Exposure）：逐履約價聚合 + 全市場總量 + gamma flip 價位
2. DEX（Delta Exposure）：delta 加權的未平倉名義值
3. Max Pain：各到期日讓期權買方總收益最小的履約價
4. Vanna / Charm：各到期日聚合（dDelta/dVol、dDelta/dTime）
5. Skew Slope：各到期日 OTM 合約 IV 對 log-moneyness 的迴歸斜率

慣例與誠實聲明：
- **所有 greeks 一律用本模組的解析公式現算**（BSM 或 Black-76，依 market_params 的
  pricing_model 分流），即使交易所有原生 greeks 也不混用——各交易所的 vega/gamma
  單位慣例不一（每 1% vol vs 每 1.0 vol），混用會讓聚合結果失真。delta 的
  「優先信任原生值」慣例只適用於 normalize.py 的逐約標記，不適用於曝險聚合
- GEX 採業界通行的樸素假設：做市商持有客戶流的對手方，且客戶買 Put 賣 Call
  （即 dealer long call gamma / short put gamma）。真實 dealer 持倉方向需要
  逐筆成交的 taker 方向數據累積（見 flow.py），這裡的正負號是一階近似
- GEX 正值環境：做市商 gamma 為正，對沖行為反向於價格（壓波動）；
  負值環境：對沖順勢（助漲助跌）。gamma flip 價位用「把現貨移到假想價位
  重算總 GEX」的方式掃描求零交叉，不是把 by-strike 曲線亂插值
- 合約乘數放 config/exposure_params.json（CRYPTO=1 幣本位、US_EQUITY=100 股）

所有計算皆為純函數，不打網路、不讀檔（config 由呼叫端注入或用預設載入器）。
"""

from collections.abc import Callable
import json
import math
from datetime import datetime
from pathlib import Path

from market_calendar import year_fraction_to_expiry

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def load_exposure_params() -> dict:
    with open(CONFIG_DIR / "exposure_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# 解析 greeks（純函數；q=股息率，Black-76 時以期貨價代入且 q 不適用）
# ---------------------------------------------------------------------------

def _phi(x: float) -> float:
    """標準常態機率密度函數"""
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _d1_d2(s: float, k: float, t: float, iv: float, drift: float) -> tuple[float, float]:
    d1 = (math.log(s / k) + (drift + 0.5 * iv * iv) * t) / (iv * math.sqrt(t))
    return d1, d1 - iv * math.sqrt(t)


def bs_gamma(
    s: float, k: float, t: float, iv: float, r: float, q: float = 0.0, black76: bool = False
) -> float:
    """Gamma（call/put 相同）。black76=True 時 s 為期貨價、折現用 r。"""
    if t <= 0 or iv <= 0 or s <= 0 or k <= 0:
        return 0.0
    if black76:
        d1, _ = _d1_d2(s, k, t, iv, 0.0)
        return math.exp(-r * t) * _phi(d1) / (s * iv * math.sqrt(t))
    d1, _ = _d1_d2(s, k, t, iv, r - q)
    return math.exp(-q * t) * _phi(d1) / (s * iv * math.sqrt(t))


def bs_vanna(
    s: float, k: float, t: float, iv: float, r: float, q: float = 0.0, black76: bool = False
) -> float:
    """Vanna = dDelta/dVol（call/put 相同）。單位：delta 每 1.00 vol（100 vol點）。"""
    if t <= 0 or iv <= 0 or s <= 0 or k <= 0:
        return 0.0
    drift = 0.0 if black76 else (r - q)
    d1, d2 = _d1_d2(s, k, t, iv, drift)
    discount = math.exp(-r * t) if black76 else math.exp(-q * t)
    return -discount * _phi(d1) * d2 / iv


def bs_charm(
    s: float,
    k: float,
    t: float,
    iv: float,
    r: float,
    q: float = 0.0,
    option_type: str = "call",
    black76: bool = False,
) -> float:
    """Charm = dDelta/dTime，年化（除以 365 得每日 delta 衰減）。"""
    if t <= 0 or iv <= 0 or s <= 0 or k <= 0:
        return 0.0
    drift = 0.0 if black76 else (r - q)
    d1, d2 = _d1_d2(s, k, t, iv, drift)
    sqrt_t = math.sqrt(t)
    if black76:
        # Calendar-time charm = -dDelta/dT for e^{-rT}N(d1),
        # where dd1/dT = -d2/(2T).
        probability = _norm_cdf(d1)
        if option_type == "put":
            probability -= 1.0
        return math.exp(-r * t) * (
            r * probability + _phi(d1) * d2 / (2 * t)
        )
    common = -math.exp(-q * t) * _phi(d1) * (2 * (r - q) * t - d2 * iv * sqrt_t) / (2 * t * iv * sqrt_t)
    if option_type == "call":
        return common + q * math.exp(-q * t) * _norm_cdf(d1)
    return common - q * math.exp(-q * t) * _norm_cdf(-d1)


def bs_delta(
    s: float,
    k: float,
    t: float,
    iv: float,
    r: float,
    q: float = 0.0,
    option_type: str = "call",
    black76: bool = False,
) -> float:
    if t <= 0 or iv <= 0 or s <= 0 or k <= 0:
        if option_type == "call":
            return 1.0 if s > k else 0.0
        return -1.0 if s < k else 0.0
    if black76:
        d1, _ = _d1_d2(s, k, t, iv, 0.0)
        disc = math.exp(-r * t)
        return disc * _norm_cdf(d1) if option_type == "call" else disc * (_norm_cdf(d1) - 1.0)
    d1, _ = _d1_d2(s, k, t, iv, r - q)
    disc = math.exp(-q * t)
    return disc * _norm_cdf(d1) if option_type == "call" else disc * (_norm_cdf(d1) - 1.0)


# ---------------------------------------------------------------------------
# 聚合
# ---------------------------------------------------------------------------

HEURISTIC_MODEL = "heuristic_dealer_long_call_short_put"
LEGACY_HEURISTIC_MODEL = "heuristic_dealer_short_options"


def _canonical_dealer_model(model: str) -> str:
    """Keep the old, misleading key as a read-compatible alias."""
    return HEURISTIC_MODEL if model == LEGACY_HEURISTIC_MODEL else model


def _dealer_sign(option: dict, model: str) -> int:
    """Resolve configurable dealer positioning without claiming observed inventory."""
    model = _canonical_dealer_model(model)
    if model == "unsigned_absolute_gamma":
        return 1
    if model == "user_supplied_sign":
        sign = option.get("dealer_sign")
        if sign not in (-1, 1):
            raise ValueError("user_supplied_sign requires dealer_sign=-1 or 1 on every contract")
        return sign
    if model != HEURISTIC_MODEL:
        raise ValueError(f"unknown dealer_position_model: {model}")
    return 1 if option["type"] == "call" else -1


def _contract_greeks(opt: dict, spot: float, t: float, r: float, black76: bool) -> dict:
    iv, k = opt.get("iv") or 0.0, opt["strike"]
    contract_r = opt.get("risk_free_rate", r)
    q = opt.get("dividend_yield", 0.0)
    return {
        "gamma": bs_gamma(spot, k, t, iv, contract_r, q=q, black76=black76),
        "vanna": bs_vanna(spot, k, t, iv, contract_r, q=q, black76=black76),
        "charm": bs_charm(
            spot, k, t, iv, contract_r, q=q,
            option_type=opt["type"], black76=black76,
        ),
        "delta": bs_delta(
            spot, k, t, iv, contract_r, q=q,
            option_type=opt["type"], black76=black76,
        ),
    }


def _total_gex_at_spot(contracts: list, spot: float, r: float, black76: bool, multiplier: float,
                        dealer_model: str = HEURISTIC_MODEL) -> float:
    """把現貨移到假想價位重算總 GEX（USD 每 1% 標的變動），用於 gamma flip 掃描"""
    total = 0.0
    for c in contracts:
        gamma = bs_gamma(
            spot, c["strike"], c["t"], c["iv"],
            c.get("risk_free_rate", r), q=c.get("dividend_yield", 0.0),
            black76=black76,
        )
        contract_multiplier = c.get("multiplier") or multiplier
        total += (_dealer_sign(c, dealer_model) * gamma * c["oi"]
                  * contract_multiplier * spot * spot * 0.01)
    return total


def find_gamma_flip(contracts: list, spot: float, r: float, black76: bool, multiplier: float,
                    scan_range: float = 0.25, scan_step: float = 0.01,
                    dealer_model: str = HEURISTIC_MODEL) -> float | None:
    """在 spot×(1±scan_range) 區間掃描總 GEX 的零交叉，回傳 flip 價位（無則 None）"""
    levels = []
    steps = int(scan_range / scan_step)
    for i in range(-steps, steps + 1):
        level = spot * (1 + i * scan_step)
        levels.append((level, _total_gex_at_spot(
            contracts, level, r, black76, multiplier, dealer_model)))
    for (l1, g1), (l2, g2) in zip(levels, levels[1:]):
        if g1 == 0:
            return round(l1, 2)
        if g1 * g2 < 0:  # 線性插值零交叉
            return round(l1 + (l2 - l1) * (-g1) / (g2 - g1), 2)
    return None


def max_pain(contracts: list) -> float | None:
    """單一到期日的 Max Pain：在候選履約價中找讓買方總內在價值最小者"""
    strikes = sorted({c["strike"] for c in contracts})
    best_strike, best_pain = None, None
    for s in strikes:
        pain = 0.0
        for c in contracts:
            if c["type"] == "call":
                pain += c["oi"] * max(0.0, s - c["strike"])
            else:
                pain += c["oi"] * max(0.0, c["strike"] - s)
        if best_pain is None or pain < best_pain:
            best_strike, best_pain = s, pain
    return best_strike


def skew_slope(contracts: list, spot: float) -> tuple[float | None, int]:
    """
    OTM 合約 IV 對 log(K/S) 的 OLS 斜率。負值 = 下行履約價 IV 更高（put skew）。
    回傳 (slope, n)；樣本 < 3 回傳 (None, n)。
    """
    points = []
    for c in contracts:
        iv = c.get("iv")
        if not iv or iv <= 0:
            continue
        if (c["type"] == "put" and c["strike"] < spot) or (c["type"] == "call" and c["strike"] > spot):
            points.append((math.log(c["strike"] / spot), iv))
    n = len(points)
    if n < 3:
        return None, n
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    if sxx == 0:
        return None, n
    sxy = sum((x - mx) * (y - my) for x, y in points)
    return round(sxy / sxx, 4), n


def _signed_gex_regime(value: float, dealer_model: str) -> str:
    """Translate signed model GEX into a regime without inventing direction for unsigned Gamma."""
    if dealer_model == "unsigned_absolute_gamma":
        return "unavailable"
    if value > 0:
        return "long"
    if value < 0:
        return "short"
    return "neutral"


def dealer_gamma_risk(total_gex: float, local_gamma: dict, market_significance: dict,
                      gamma_flip_distance_pct: float | None, dealer_model: str) -> dict:
    """Magnitude-aware conditional dealer-gamma amplification risk.

    This is a transparent current-state scaling model, not a historical
    percentile or calibrated probability.  The signed dollar index preserves
    sign and magnitude; the 0-100 display score is only emitted for a signed
    model and remains explicitly uncalibrated until snapshot history exists.
    """
    model = _canonical_dealer_model(dealer_model)
    sign_confidence = (None if model == "unsigned_absolute_gamma" else
                       .35 if model == HEURISTIC_MODEL else .70)
    ratios = [market_significance.get(name) for name in (
        "gex_to_adv_20d_ratio", "gex_to_order_book_depth_1pct_ratio",
        "gex_to_bid_depth_down_1pct_ratio",
    )]
    valid_ratios = [float(value) for value in ratios if isinstance(value, (int, float)) and value >= 0]
    liquidity_ratio = max(valid_ratios) if valid_ratios else None
    liquidity_significance = 1 - math.exp(-10 * liquidity_ratio) if liquidity_ratio is not None else None
    raw_values = [local_gamma.get(name) for name in ("spot_band_1pct_share", "spot_band_2pct_share", "near_7d_share")]
    local_values = [float(value) for value in raw_values if isinstance(value, (int, float))]
    local_concentration = sum(local_values) / len(local_values) if local_values else None
    flip_proximity = (math.exp(-abs(gamma_flip_distance_pct) / 3)
                      if gamma_flip_distance_pct is not None else 0.0)
    magnitude_liquidity_score = None if liquidity_significance is None else 100 * (
        .60 * (liquidity_significance or 0) + .25 * (local_concentration or 0) + .15 * flip_proximity)
    signed_index = None if sign_confidence is None or liquidity_significance is None else (
        (1 if total_gex > 0 else -1 if total_gex < 0 else 0)
        * abs(total_gex) * liquidity_significance * sign_confidence
    )
    amplification_score = None
    if magnitude_liquidity_score is not None and sign_confidence is not None:
        amplification_score = magnitude_liquidity_score * sign_confidence if total_gex < 0 else 0.0
    return {
        "sign": _signed_gex_regime(total_gex, model),
        "magnitude_usd_per_pct": abs(total_gex),
        "local_gamma_concentration": local_concentration,
        "liquidity_ratio": liquidity_ratio,
        "liquidity_significance": liquidity_significance,
        "gamma_flip_distance_pct": gamma_flip_distance_pct,
        "dealer_sign_confidence": sign_confidence,
        "signed_liquidity_adjusted_index_usd": signed_index,
        "amplification_risk_score": amplification_score,
        "historical_percentile": None,
        "model_calibration": "UNAVAILABLE_NOT_BACKTESTED",
        "formula": "sign × magnitude × liquidity significance × dealer sign confidence",
        "methodology": {
            "formulae": [
                {"id": "liquidity_ratio", "expression": "LiquidityRatio = max(GEX/ADV20, GEX/OrderBookDepth+/-1%, GEX/BidDepthDown1%)", "units": "ratio"},
                {"id": "liquidity_significance", "expression": "LiquiditySignificance = 1 - exp(-10 * LiquidityRatio)", "units": "0-1"},
                {"id": "local_concentration", "expression": "LocalConcentration = mean(SpotBand1%Share, SpotBand2%Share, Near7DShare)", "units": "0-1"},
                {"id": "flip_proximity", "expression": "FlipProximity = exp(-abs(GammaFlipDistancePct) / 3)", "units": "0-1"},
                {"id": "magnitude_liquidity_score", "expression": "MagnitudeLiquidityScore = 100 * [0.60 * LiquiditySignificance + 0.25 * LocalConcentration + 0.15 * FlipProximity]", "units": "0-100"},
                {"id": "amplification_risk", "expression": "AmplificationRisk = MagnitudeLiquidityScore * DealerSignConfidence when short gamma; 0 when long gamma", "units": "0-100"},
            ],
            "sign_confidence": {"heuristic_model": 0.35, "user_supplied_sign": 0.70,
                                "unsigned": None},
            "calibration_status": "UNAVAILABLE_NOT_BACKTESTED",
        },
    }


def build_opex_rolloff(
    per_expiration: list,
    total_gex: float,
    dealer_model: str,
    market_significance: dict | None = None,
) -> dict:
    """Current-snapshot OPEX concentration and nearest-expiry removal sensitivity.

    This is deliberately cross-sectional.  It does not call the second expiry a
    rollover destination; true migration requires at least two saved snapshots
    and is calculated by ``timeseries.analyze_opex_migration``.
    """
    if not per_expiration:
        return {
            "status": "unavailable",
            "reason": "no expiration-level GEX rows",
        }

    front = per_expiration[0]
    next_expiry = per_expiration[1] if len(per_expiration) > 1 else None
    days = front.get("days_to_expiry")
    if isinstance(days, (int, float)):
        if days <= 1:
            stage = "expiry_day"
        elif days <= 3:
            stage = "opex_window"
        elif days <= 7:
            stage = "near_expiry"
        else:
            stage = "normal"
    else:
        stage = "unknown"

    front_net = float(front.get("net_gex_usd_per_pct") or 0.0)
    post_front_net = float(total_gex) - front_net
    front_abs = float(front.get("absolute_gex_usd_per_pct") or 0.0)
    next_abs = float(next_expiry.get("absolute_gex_usd_per_pct") or 0.0) if next_expiry else None
    current_regime = _signed_gex_regime(float(total_gex), dealer_model)
    post_front_regime = _signed_gex_regime(post_front_net, dealer_model)
    significance = market_significance or {}

    def denominator(key: str) -> float | None:
        value = significance.get(key)
        return float(value) if isinstance(value, (int, float)) and value > 0 else None

    adv_20d = denominator("average_daily_dollar_volume_20d")
    conservative_depth = denominator("order_book_depth_usd_1pct")

    if dealer_model == "unsigned_absolute_gamma":
        interpretation = "方向中立模型只比較最近到期與次期限的 Gamma 集中度，不判斷到期後壓波或放波。"
    elif current_regime != post_front_regime:
        interpretation = "若其他期限與現價不變，移除最近到期後模型 Gamma regime 會改變；OPEX 前後需重新計算。"
    elif (front.get("gross_gamma_share") or 0) >= 0.5:
        interpretation = "最近到期占過半總絕對 Gamma；即使 regime 不變，到期也可能明顯降低模型避險敏感度。"
    else:
        interpretation = "最近到期不是總 Gamma 的絕對主導來源；單靠其到期較不容易改變整體模型結構。"

    return {
        "status": "available",
        "analysis_scope": "current_snapshot_static_rolloff_sensitivity",
        "stage": stage,
        "front_expiration": front.get("expiration"),
        "front_days_to_expiry": days,
        "front_net_gex_usd_per_pct": round(front_net, 0),
        "front_absolute_gex_usd_per_pct": round(front_abs, 0),
        "front_gross_gamma_share": front.get("gross_gamma_share"),
        "next_expiration": next_expiry.get("expiration") if next_expiry else None,
        "next_days_to_expiry": next_expiry.get("days_to_expiry") if next_expiry else None,
        "next_absolute_gex_usd_per_pct": round(next_abs, 0) if next_abs is not None else None,
        "next_gross_gamma_share": next_expiry.get("gross_gamma_share") if next_expiry else None,
        "next_to_front_absolute_ratio": (
            round(next_abs / front_abs, 6) if next_abs is not None and front_abs > 0 else None
        ),
        "front_absolute_gex_to_adv_20d_ratio": (
            round(front_abs / adv_20d, 6) if adv_20d else None
        ),
        "front_absolute_gex_to_order_book_depth_1pct_ratio": (
            round(front_abs / conservative_depth, 6) if conservative_depth else None
        ),
        "post_front_net_gex_usd_per_pct": round(post_front_net, 0),
        "post_front_net_gex_to_adv_20d_ratio": (
            round(abs(post_front_net) / adv_20d, 6) if adv_20d else None
        ),
        "liquidity_hedge_instrument": significance.get("hedge_instrument"),
        "current_regime": current_regime,
        "post_front_regime": post_front_regime,
        "regime_changes_on_static_rolloff": current_regime != post_front_regime,
        "interpretation": interpretation,
        "limitations": [
            "移除最近到期是假設其他期限、IV、現價與持倉方向不變的靜態敏感度，不是到期後價格預測。",
            "次期限相對規模不是已觀測移倉；至少兩份快照同時出現近月縮減與次期限增加，才能標記候選期限遷移。",
        ],
    }


def compute_exposure(normalized: dict, params: dict | None = None) -> dict:
    """
    主入口：吃 normalize_options_chain() 的輸出，回傳 exposure 區塊。
    純函數（params=None 時才讀 config）。
    """
    if params is None:
        params = load_exposure_params()

    market = normalized.get("market", "US_EQUITY")
    multiplier = params["contract_multiplier"].get(market, params["contract_multiplier"]["default"])
    spot = normalized["underlying_price"]
    market_params = normalized.get("market_params_used", {})
    r = market_params.get("risk_free_rate", 0.04)
    black76 = market_params.get("pricing_model") == "black_76"
    as_of = datetime.fromisoformat(normalized["timestamp"].replace("Z", "+00:00"))
    dealer_model_input = params.get("dealer_position_model", HEURISTIC_MODEL)
    dealer_model = _canonical_dealer_model(dealer_model_input)

    # 預算每張合約的 T 與 greeks，過濾無效者
    contracts = []
    multiplier_exclusions = {
        "adjusted_contract_missing_multiplier": 0,
        "nonstandard_contract_missing_multiplier": 0,
    }
    for opt in normalized["options"]:
        t = year_fraction_to_expiry(as_of, opt["expiration"], market, root=opt.get("root"))
        iv = opt.get("iv") or 0.0
        oi = opt.get("open_interest") or 0.0
        if t <= 0 or iv <= 0 or oi <= 0:
            continue
        adjusted = bool(
            opt.get("adjusted") or opt.get("is_adjusted")
            or opt.get("adjustment_id") or opt.get("deliverable")
        )
        explicit_multiplier = (
            opt.get("multiplier") if opt.get("multiplier") is not None
            else opt.get("contract_multiplier") if opt.get("contract_multiplier") is not None
            else opt.get("contract_size")
        )
        if explicit_multiplier is None:
            if adjusted:
                multiplier_exclusions["adjusted_contract_missing_multiplier"] += 1
                continue
            contract_multiplier = multiplier
            multiplier_source = ("US_STANDARD_CONTRACT_CONVENTION" if market == "US_EQUITY"
                                 else "CONFIGURED_MARKET_CONVENTION")
        else:
            contract_multiplier = float(explicit_multiplier)
            if contract_multiplier <= 0:
                multiplier_exclusions[
                    "adjusted_contract_missing_multiplier" if adjusted
                    else "nonstandard_contract_missing_multiplier"
                ] += 1
                continue
            multiplier_source = "PROVIDER_EXPLICIT"
        g = _contract_greeks(opt, spot, t, r, black76)
        contracts.append({
            "expiration": opt["expiration"], "strike": opt["strike"], "type": opt["type"],
            "iv": iv, "oi": oi, "t": t, "dealer_sign": opt.get("dealer_sign"),
            "risk_free_rate": opt.get("risk_free_rate", r),
            "dividend_yield": opt.get("dividend_yield", 0.0),
            "multiplier": contract_multiplier,
            "multiplier_source": multiplier_source,
            "adjusted_contract": adjusted,
            **g,
        })

    if not contracts:
        return {
            "total_gex_usd_per_pct": None,
            "gex_by_strike": [],
            "gex_top_strikes": [],
            "description": "無有效合約（IV/OI/到期日過濾後為空），無法計算曝險。",
            "coverage": {"contract_count": 0},
            "multiplier_diagnostics": {"exclusions": multiplier_exclusions},
        }

    # --- GEX by strike（跨到期日聚合）與總量 ---
    gex_by_strike: dict[float, float] = {}
    oi_by_strike: dict[float, float] = {}
    call_oi_by_strike: dict[float, float] = {}
    put_oi_by_strike: dict[float, float] = {}
    total_gex = 0.0
    dex_total = 0.0
    for c in contracts:
        sign = _dealer_sign(c, dealer_model)
        contract_multiplier = c["multiplier"]
        gex = sign * c["gamma"] * c["oi"] * contract_multiplier * spot * spot * 0.01
        gex_by_strike[c["strike"]] = gex_by_strike.get(c["strike"], 0.0) + gex
        oi_by_strike[c["strike"]] = oi_by_strike.get(c["strike"], 0.0) + c["oi"]
        side_oi = call_oi_by_strike if c["type"] == "call" else put_oi_by_strike
        side_oi[c["strike"]] = side_oi.get(c["strike"], 0.0) + c["oi"]
        total_gex += gex
        c["gex_usd_per_pct"] = gex
        dex_total += c["delta"] * c["oi"] * contract_multiplier * spot

    gross_gex = sum(abs(c["gex_usd_per_pct"]) for c in contracts)

    def gross_share(predicate: Callable) -> float | None:
        if not gross_gex:
            return None
        return round(sum(abs(c["gex_usd_per_pct"]) for c in contracts if predicate(c)) / gross_gex, 4)

    local_gamma = {
        "basis": "share_of_gross_absolute_model_gex",
        "spot_band_1pct_share": gross_share(lambda c: abs(c["strike"] / spot - 1) <= 0.01),
        "spot_band_2pct_share": gross_share(lambda c: abs(c["strike"] / spot - 1) <= 0.02),
        "near_7d_share": gross_share(lambda c: c["t"] <= 7 / 365),
        "gross_absolute_gex_usd_per_pct": round(gross_gex, 0),
    }

    def gex_row(strike: float, value: float) -> dict:
        return {
            "strike": strike,
            "gex_usd_per_pct": round(value, 0),
            "open_interest": round(oi_by_strike.get(strike, 0.0), 0),
            "call_open_interest": round(call_oi_by_strike.get(strike, 0.0), 0),
            "put_open_interest": round(put_oi_by_strike.get(strike, 0.0), 0),
        }

    # 完整逐履約價序列供圖表按真實價格比例繪製；top 版本保留給 levels 與舊客戶端。
    all_gex_rows = [gex_row(k, v) for k, v in sorted(gex_by_strike.items())]
    top_n = params.get("top_strikes", 15)
    top_gex_items = sorted(gex_by_strike.items(), key=lambda kv: abs(kv[1]), reverse=True)[:top_n]
    gex_rows = [gex_row(k, v) for k, v in sorted(top_gex_items)]

    flip = find_gamma_flip(contracts, spot, r, black76, multiplier,
                           params.get("flip_scan_range", 0.25), params.get("flip_scan_step", 0.01),
                           dealer_model)

    # --- 各到期日：Max Pain / Vanna / Charm / Skew Slope ---
    by_exp: dict = {}
    for c in contracts:
        by_exp.setdefault(c["expiration"], []).append(c)

    per_expiration = []
    for exp in sorted(by_exp):
        group = by_exp[exp]
        slope, slope_n = skew_slope(group, spot)
        call_gex = sum(c["gex_usd_per_pct"] for c in group if c["type"] == "call")
        put_gex = sum(c["gex_usd_per_pct"] for c in group if c["type"] == "put")
        net_expiry_gex = call_gex + put_gex
        gross_expiry_gex = sum(abs(c["gex_usd_per_pct"]) for c in group)
        vanna_total = sum(
            _dealer_sign(c, dealer_model) * c["vanna"] * c["oi"] * c["multiplier"]
            for c in group)
        charm_total = sum(
            _dealer_sign(c, dealer_model) * c["charm"] * c["oi"] * c["multiplier"] / 365.0
            for c in group)
        per_expiration.append({
            "expiration": exp,
            "days_to_expiry": round(min(c["t"] for c in group) * 365.0, 2),
            "max_pain": max_pain(group),
            "open_interest": round(sum(c["oi"] for c in group), 0),
            "call_gex_usd_per_pct": round(call_gex, 0),
            "put_gex_usd_per_pct": round(put_gex, 0),
            "net_gex_usd_per_pct": round(net_expiry_gex, 0),
            "absolute_gex_usd_per_pct": round(gross_expiry_gex, 0),
            "dealer_vanna": round(vanna_total, 2),
            "dealer_charm_per_day": round(charm_total, 4),
            "skew_slope": slope,
            "skew_slope_n": slope_n,
            "contract_count": len(group),
        })

    net_expiry_denominator = sum(abs(row["net_gex_usd_per_pct"]) for row in per_expiration)
    gross_expiry_denominator = sum(row["absolute_gex_usd_per_pct"] for row in per_expiration)
    for row in per_expiration:
        row["net_gex_contribution"] = (
            round(row["net_gex_usd_per_pct"] / net_expiry_denominator, 6)
            if net_expiry_denominator else None
        )
        row["gross_gamma_share"] = (
            round(row["absolute_gex_usd_per_pct"] / gross_expiry_denominator, 6)
            if gross_expiry_denominator else None
        )

    # --- 中文解釋層 ---
    near = per_expiration[0]
    if dealer_model == "unsigned_absolute_gamma":
        dealer_gamma_regime = "unavailable"
        hedging_behavior = "絕對 Gamma 模型沒有推定做市商持倉方向，無法判定追買追賣或逆勢對沖。"
        market_impact = "僅能判讀 Gamma 集中度，不應由總量正號推論壓波或放波。"
    elif total_gex > 0:
        dealer_gamma_regime = "long"
        hedging_behavior = "若持倉假設成立且 Dealer 動態進行 Delta 對沖，標的上漲時可能賣出標的或期貨，下跌時可能買入。"
        market_impact = "當潛在避險敏感度相對市場流動性足夠大時，逆勢對沖才可能壓低實現波動，增加均值回歸與價格釘住機率。"
    elif total_gex < 0:
        dealer_gamma_regime = "short"
        hedging_behavior = "若持倉假設成立且 Dealer 動態進行 Delta 對沖，標的上漲時可能增加標的或期貨多頭避險，下跌時可能增加賣出避險。"
        market_impact = "當潛在避險敏感度相對市場流動性足夠大時，順勢對沖才可能放大突破、實現波動與尾部行情。"
    else:
        dealer_gamma_regime = "neutral"
        hedging_behavior = "模型中正負 Gamma 大致抵銷，來自 Gamma 的淨避險流量有限。"
        market_impact = "單靠 Gamma 無法推定明確壓波或放波環境，需結合價格附近的局部 GEX 與 OI。"

    regime = ("絕對值" if dealer_model == "unsigned_absolute_gamma" else
              "正" if total_gex > 0 else "負" if total_gex < 0 else "中性")
    regime_desc = market_impact.rstrip("。")
    position_basis = ("全部 Gamma 絕對值" if dealer_model == "unsigned_absolute_gamma" else
                      "逐合約 dealer_sign" if dealer_model == "user_supplied_sign" else
                      "Call long / Put short 啟發式持倉假設")
    parts = [
        f"在{position_basis}下，模型 Dealer Gamma 情境為{regime}"
        f"（{total_gex:,.0f} USD/1% 變動），{regime_desc}"]
    if flip is not None:
        rel = "上方" if flip > spot else "下方"
        parts.append(f"情境模型的 gamma flip 約在 {flip:,.0f}（現價{rel} {abs(flip/spot-1):.1%}）；"
                     "若持倉與動態對沖假設成立，越過時潛在對沖方向可能反轉")
    parts.append(f"最近到期日 {near['expiration']} 的 Max Pain 在 {near['max_pain']:,.0f}")
    if near["skew_slope"] is not None:
        skew_desc = "下行履約價 IV 更高（put skew，避險需求主導）" if near["skew_slope"] < 0 else "上行履約價 IV 更高（call skew，投機需求主導）"
        parts.append(f"近月 skew slope {near['skew_slope']:+.3f}，{skew_desc}")

    liquidity = normalized.get("market_liquidity") or normalized.get("liquidity") or {}

    def positive_number(key: str) -> float | None:
        value = liquidity.get(key)
        return float(value) if isinstance(value, (int, float)) and value > 0 else None

    adv_20d = positive_number("average_daily_dollar_volume_20d")
    depth_1pct = positive_number("order_book_depth_usd_1pct")
    bid_depth_1pct = positive_number("bid_depth_usd_down_1pct")
    ask_depth_1pct = positive_number("ask_depth_usd_up_1pct")
    ask_to_bid = positive_number("ask_to_bid_depth_ratio")
    if bid_depth_1pct and ask_depth_1pct:
        limiting_side = (
            "bid" if bid_depth_1pct < ask_depth_1pct
            else "ask" if ask_depth_1pct < bid_depth_1pct else "balanced"
        )
    else:
        limiting_side = None
    market_significance: dict = {
        "status": "available" if adv_20d or depth_1pct else "data_required",
        "gex_to_adv_20d_ratio": round(abs(round(total_gex, 0)) / adv_20d, 6) if adv_20d else None,
        "gex_to_order_book_depth_1pct_ratio": round(abs(round(total_gex, 0)) / depth_1pct, 6) if depth_1pct else None,
        "gex_to_bid_depth_down_1pct_ratio": (
            round(abs(round(total_gex, 0)) / bid_depth_1pct, 6)
            if bid_depth_1pct and liquidity.get("order_book_status") == "available" else None
        ),
        "gex_to_ask_depth_up_1pct_ratio": (
            round(abs(round(total_gex, 0)) / ask_depth_1pct, 6)
            if ask_depth_1pct and liquidity.get("order_book_status") == "available" else None
        ),
        "average_daily_dollar_volume_20d": adv_20d,
        "order_book_depth_usd_1pct": depth_1pct,
        "bid_depth_usd_down_1pct": bid_depth_1pct,
        "ask_depth_usd_up_1pct": ask_depth_1pct,
        "ask_to_bid_depth_ratio": ask_to_bid,
        "limiting_depth_side": limiting_side,
        "hedge_instrument": liquidity.get("hedge_instrument"),
        "hedge_instrument_kind": liquidity.get("hedge_instrument_kind"),
        "hedge_instrument_is_proxy": liquidity.get("hedge_instrument_is_proxy"),
        "liquidity_quote_currency": liquidity.get("quote_currency"),
        "usd_notional_basis": liquidity.get("usd_notional_basis"),
        "adv_metadata": liquidity.get("adv_metadata"),
        "order_book_status": liquidity.get("order_book_status"),
        "order_book_source": liquidity.get("order_book_source"),
        "order_book_captured_at": liquidity.get("order_book_captured_at"),
        "interpretation": "GEX 正負只描述條件式對沖方向；ADV 衡量日級容量，方向性簿深衡量當下追買或拋售可立即遇到的流動性。",
    }
    assumption_driven = dealer_model == HEURISTIC_MODEL
    scenario = {
        "kind": "assumption_driven" if assumption_driven else "unsigned" if dealer_model == "unsigned_absolute_gamma" else "input_driven",
        "confidence": "low" if assumption_driven else "not_applicable" if dealer_model == "unsigned_absolute_gamma" else "input_dependent",
        "observed_dealer_inventory": False,
        "position_assumption": (
            "所有有效 Call OI 視為 Dealer Long；所有有效 Put OI 視為 Dealer Short。"
            if assumption_driven else
            "全部 Gamma 只取絕對值，不推定 Dealer 方向。"
            if dealer_model == "unsigned_absolute_gamma" else
            "Dealer 方向由每張合約的 dealer_sign 輸入提供；置信度取決於輸入來源。"
        ),
        "label": (
            f"{dealer_gamma_regime.title()} Gamma Scenario｜假設驅動"
            if assumption_driven else
            "Gamma 絕對量｜方向不可判定"
            if dealer_model == "unsigned_absolute_gamma" else
            f"{dealer_gamma_regime.title()} Gamma Scenario｜輸入驅動"
        ),
    }
    coverage = {
        "open_interest": round(sum(c["oi"] for c in contracts), 0),
        "contract_count": len(contracts),
        "strike_count": len({c["strike"] for c in contracts}),
        "expiration_count": len(by_exp),
    }

    flip_distance_pct = (flip / spot - 1) * 100 if flip is not None else None
    gamma_risk = dealer_gamma_risk(
        total_gex, local_gamma, market_significance, flip_distance_pct, dealer_model)

    def scenario_local_gamma(scenario_spot: float) -> dict:
        gross = []
        band_1 = []
        band_2 = []
        near = []
        for contract in contracts:
            gamma = bs_gamma(
                scenario_spot, contract["strike"], contract["t"], contract["iv"],
                contract.get("risk_free_rate", r), q=contract.get("dividend_yield", 0.0),
                black76=black76)
            magnitude = abs(gamma * contract["oi"] * contract["multiplier"]
                            * scenario_spot * scenario_spot * .01)
            gross.append(magnitude)
            if abs(contract["strike"] / scenario_spot - 1) <= .01:
                band_1.append(magnitude)
            if abs(contract["strike"] / scenario_spot - 1) <= .02:
                band_2.append(magnitude)
            if contract["t"] <= 7 / 365:
                near.append(magnitude)
        denominator = sum(gross)
        return {
            "spot_band_1pct_share": sum(band_1) / denominator if denominator else None,
            "spot_band_2pct_share": sum(band_2) / denominator if denominator else None,
            "near_7d_share": sum(near) / denominator if denominator else None,
            "gross_absolute_gex_usd_per_pct": denominator,
        }

    gex_scenarios = []
    for shock in (-.03, -.02, -.01, 0, .01, .02, .03):
        scenario_spot = spot * (1 + shock)
        scenario_gex = _total_gex_at_spot(
            contracts, scenario_spot, r, black76, multiplier, dealer_model)
        scenario_significance = dict(market_significance)
        adv = scenario_significance.get("average_daily_dollar_volume_20d")
        depth = scenario_significance.get("order_book_depth_usd_1pct")
        scenario_significance["gex_to_adv_20d_ratio"] = abs(scenario_gex) / adv if adv else None
        scenario_significance["gex_to_order_book_depth_1pct_ratio"] = abs(scenario_gex) / depth if depth else None
        risk = dealer_gamma_risk(
            scenario_gex, scenario_local_gamma(scenario_spot), scenario_significance,
            (flip / scenario_spot - 1) * 100 if flip is not None else None, dealer_model)
        gex_scenarios.append({
            "scenario_pct": shock * 100, "spot": scenario_spot,
            "total_gex_usd_per_pct": round(scenario_gex, 0),
            "dealer_gamma_regime": _signed_gex_regime(scenario_gex, dealer_model),
            "estimated_hedge_demand_usd": round(-scenario_gex * shock * 100, 0),
            "dealer_gamma_risk": risk,
        })

    return {
        "total_gex_usd_per_pct": round(total_gex, 0),
        "total_open_interest": round(sum(c["oi"] for c in contracts), 0),
        "gamma_flip_level": flip,
        "dex_total_usd": round(dex_total, 0),
        "gex_by_strike": all_gex_rows,
        "gex_top_strikes": gex_rows,
        "per_expiration": per_expiration,
        "opex_rolloff": build_opex_rolloff(
            per_expiration, total_gex, dealer_model, market_significance),
        "dealer_position_model": dealer_model,
        "dealer_position_model_requested": dealer_model_input,
        "dealer_gamma_regime": dealer_gamma_regime,
        "dealer_gamma_scenario": scenario,
        "coverage": coverage,
        "multiplier_diagnostics": {"exclusions": multiplier_exclusions},
        "local_gamma": local_gamma,
        "market_significance": market_significance,
        "dealer_gamma_risk": gamma_risk,
        "gex_scenario_curve": gex_scenarios,
        "dealer_behavior": {
            "hedging_behavior": hedging_behavior,
            "market_impact": market_impact,
            "interpretation_limit": "這是依選定 dealer position model 產生的條件式情境，不是已觀測的做市商庫存、實際對沖交易量或市場 regime 識別。",
        },
        "assumptions": (
            "dealer long call / short put 啟發式假設" if dealer_model == HEURISTIC_MODEL
            else "全部 gamma 以絕對值呈現，不推定 dealer 方向" if dealer_model == "unsigned_absolute_gamma"
            else "dealer 方向由逐合約 dealer_sign 提供"
        ) + "；greeks 由本模組解析公式現算（單位一致性優先於交易所原生值）",
        "description": "；".join(parts) + "。",
    }


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from normalize import normalize_options_chain

    input_path = Path(sys.argv[1]) if len(sys.argv) > 1 else \
        Path(__file__).resolve().parent.parent / "examples" / "scene_normal.json"
    with open(input_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    print(json.dumps(compute_exposure(normalize_options_chain(raw)), indent=2, ensure_ascii=False))
