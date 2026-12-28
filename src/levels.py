"""
levels.py
---------
關鍵價位一級輸出：把散落在 exposure 區塊與期權鏈裡的結構性價位
（gamma flip、Max Pain、OI 大牆、GEX 集中履約價）整理成統一的 `levels[]` 陣列，
供下游（Wave 的結構推導層、dashboard 標線）直接消費,不用再從各區塊自行拼裝。

每個 level 的統一形狀：
{
  "price":      價位,
  "type":       "gamma_flip" | "max_pain" | "oi_wall_put" | "oi_wall_call" | "gex_concentration",
  "strength":   0~1 相對強度（同類型內部歸一化;gamma_flip 恆為 1.0）,
  "expiration": 到期日（跨到期日聚合的類型為 null）,
  "open_interest": 這個指標可歸屬的 OI（不適用時為 null）,
  "oi_scope":   "near_expiry_strike_side" | "expiration_total" | "strike_total" | "not_applicable",
  "label":      中文說明
}

輸出依 price 升冪排序。所有參數在 config/levels_params.json,不寫死。
純函數（params=None 時才讀 config）,方便單元測試。
"""

import json
import math
from pathlib import Path
from dte import expiry_info

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def load_levels_params() -> dict:
    with open(CONFIG_DIR / "levels_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _oi_walls(options: list, as_of_date: str, near_days: int | None, top_n: int,
              spot: float, near_spot_pct: float, market: str = "US_EQUITY",
              minimum_dte: int = 0) -> list:
    """近端到期日且位於現價帶內，Put/Call 各取前 top_n 大 OI。"""
    walls: dict = {}
    for opt in options:
        exp = opt.get("expiration", "")
        oi = opt.get("open_interest") or 0
        if oi <= 0:
            continue
        try:
            expiry = expiry_info(as_of_date, exp, market)
            if not expiry["is_active"]:
                continue
            days = expiry["calendar_dte"]
        except (TypeError, ValueError, KeyError):
            continue
        if days < minimum_dte or (near_days is not None and days > near_days):
            continue
        key = (opt["strike"], opt["type"])
        walls[key] = walls.get(key, 0) + oi

    levels = []
    for side in ("put", "call"):
        lower = spot * (1 - near_spot_pct)
        upper = spot * (1 + near_spot_pct)
        side_walls = sorted(
            ((k[0], v) for k, v in walls.items()
             if k[1] == side and (
                 lower <= k[0] < spot if side == "put" else spot < k[0] <= upper
             )),
            key=lambda kv: kv[1], reverse=True)[:top_n]
        if not side_walls:
            continue
        max_oi = side_walls[0][1]
        side_label = "近價 Put OI 集中牆（現價下方）" if side == "put" else "近價 Call OI 集中牆（現價上方）"
        for strike, oi in side_walls:
            levels.append({
                "price": strike,
                "type": f"oi_wall_{side}",
                "strength": round(oi / max_oi, 4),
                "expiration": None,
                "open_interest": round(oi, 0),
                "oi_scope": "near_expiry_strike_side",
                "distance_from_spot": round(strike / spot - 1, 6),
                "label": (
                    f"{side_label}：DTE {minimum_dte}–{near_days if near_days is not None else '不限'}、現價 ±{near_spot_pct:.0%}，"
                    f"該側 OI 合計 {oi:,.0f}"
                ),
            })
    return levels


def _reachability_band(normalized: dict, horizon: str, scope: dict,
                       context: dict | None = None) -> dict:
    context = context or {}
    spot = float(normalized["underlying_price"])
    if horizon == "TACTICAL":
        event_move = ((context.get("earnings") or {}).get("event_straddle") or {}).get(
            "unsigned_implied_move_pct")
        if isinstance(event_move, (int, float)) and event_move > 0:
            move = float(event_move) / 100
            return {"method": "EVENT_IMPLIED_MOVE", "low": spot * (1 - move),
                    "high": spot * (1 + move), "move_pct": move,
                    "is_predictive_probability": False}
        range_90 = (context.get("intraday_outlook") or {}).get("range_90")
        if (isinstance(range_90, (list, tuple)) and len(range_90) == 2
                and all(isinstance(value, (int, float)) for value in range_90)):
            return {"method": "INTRADAY_PROBABILITY_CONE", "low": float(range_90[0]),
                    "high": float(range_90[1]), "move_pct": None,
                    "is_predictive_probability": False}
    ivs = [float(row["iv"]) for row in normalized.get("options", [])
           if isinstance(row.get("iv"), (int, float)) and row["iv"] > 0]
    if horizon not in {"TACTICAL", "SELECTED"} and ivs:
        representative_iv = sorted(ivs)[len(ivs) // 2]
        horizon_days = scope.get("maximum_dte")
        if horizon_days is None:
            horizon_days = scope.get("minimum_dte", 1)
        days = max(int(horizon_days), 1)
        move = representative_iv * math.sqrt(days / 365)
        return {"method": "HORIZON_MATCHED_IV_DISTRIBUTION", "low": spot * (1 - move),
                "high": spot * (1 + move), "move_pct": move,
                "representative_iv": representative_iv,
                "is_predictive_probability": False}
    move = float(scope.get("fallback_spot_range_pct", .05))
    return {"method": "CONFIGURED_SPOT_PERCENT_FALLBACK", "low": spot * (1 - move),
            "high": spot * (1 + move), "move_pct": move,
            "is_predictive_probability": False}


def _cluster_oi_zones(strikes: list[dict], side: str, spot: float,
                      reachability: dict, params: dict) -> list[dict]:
    field = f"{side}_open_interest"
    candidates = [row for row in strikes if row[field] > 0 and
                  (row["strike"] < spot if side == "put" else row["strike"] > spot)]
    if not candidates:
        return []
    peak_oi = max(row[field] for row in candidates)
    threshold = peak_oi * float(params.get("oi_zone_minimum_peak_share", .35))
    selected = sorted((row for row in candidates if row[field] >= threshold),
                      key=lambda row: row["strike"])
    all_strikes = sorted({row["strike"] for row in strikes})
    gaps = [right - left for left, right in zip(all_strikes, all_strikes[1:]) if right > left]
    typical_gap = sorted(gaps)[len(gaps) // 2] if gaps else 0
    adjacency = typical_gap * float(params.get("oi_zone_adjacency_multiple", 1.5))
    clusters = []
    current: list = []
    for row in selected:
        if current and row["strike"] - current[-1]["strike"] > adjacency:
            clusters.append(current)
            current = []
        current.append(row)
    if current:
        clusters.append(current)
    side_total = sum(row[field] for row in strikes)
    output = []
    for cluster in clusters:
        peak = max(cluster, key=lambda row: row[field])
        total = sum(row[field] for row in cluster)
        output.append({
            "type": f"{side.upper()}_OI_ZONE",
            "low": cluster[0]["strike"], "peak": peak["strike"],
            "high": cluster[-1]["strike"], "total_oi": total,
            "peak_oi": peak[field],
            "same_side_share": total / side_total if side_total else None,
            "distance_from_spot": peak["strike"] / spot - 1,
            "reachable": reachability["low"] <= peak["strike"] <= reachability["high"],
            "touch_probability": None,
            "dte_composition": peak.get("dte_composition", {}),
        })
    return sorted(output, key=lambda row: row["peak_oi"], reverse=True)


def _wall_relevance(wall: dict | None, side_peak: float, reachability: dict,
                    gamma_by_strike: dict, gamma_peak: float, weights: dict) -> dict | None:
    if wall is None:
        return None
    strike = float(wall["strike"])
    half_width = max((reachability["high"] - reachability["low"]) / 2, 1e-12)
    center = (reachability["high"] + reachability["low"]) / 2
    components = {
        "oi_concentration": wall["open_interest"] / side_peak if side_peak else None,
        "reachability": max(0.0, 1 - abs(strike - center) / half_width),
        "gamma_relevance": abs(gamma_by_strike.get(strike, 0)) / gamma_peak if gamma_peak else None,
        "persistence": None,
    }
    available = {name: value for name, value in components.items()
                 if isinstance(value, (int, float))}
    weight_total = sum(float(weights.get(name, 0)) for name in available)
    score = (sum(float(weights.get(name, 0)) * value for name, value in available.items()) /
             weight_total if weight_total else None)
    return {"value": round(score, 6) if score is not None else None,
            "status": "AVAILABLE" if len(available) == len(components) else "PARTIAL",
            "components": components, "weights": weights,
            "missing_components": [name for name, value in components.items() if value is None],
            "is_predictive_probability": False}


def _horizon_oi_profile(normalized: dict, horizon: str, scope: dict,
                        params: dict, context: dict | None = None) -> dict:
    spot = float(normalized["underlying_price"])
    minimum_dte = int(scope.get("minimum_dte", 0))
    maximum_dte = (None if scope.get("maximum_dte") is None
                   else int(scope["maximum_dte"]))
    by_strike: dict = {}
    expirations = set()
    oi_available_at = []
    for option in normalized.get("options", []):
        try:
            expiration = str(option["expiration"])
            expiry = expiry_info(normalized["timestamp"], expiration, normalized.get("market", "US_EQUITY"))
            if not expiry["is_active"]:
                continue
            dte = expiry["calendar_dte"]
            oi = option.get("open_interest")
            side = option.get("type")
            if not isinstance(oi, (int, float)) or oi <= 0 or side not in {"call", "put"}:
                continue
            if dte < minimum_dte or (maximum_dte is not None and dte > maximum_dte):
                continue
            strike = float(option["strike"])
        except (KeyError, TypeError, ValueError):
            continue
        row = by_strike.setdefault(strike, {"call": 0.0, "put": 0.0,
                                           "dte_composition": {}})
        row[side] += float(oi)
        bucket = str(dte)
        row["dte_composition"][bucket] = row["dte_composition"].get(bucket, 0.0) + float(oi)
        expirations.add(expiration)
        available = option.get("oi_available_at") or option.get("open_interest_available_at")
        if available:
            oi_available_at.append(str(available))
    strikes = [{"strike": strike, "call_open_interest": round(values["call"], 4),
                "put_open_interest": round(values["put"], 4),
                "open_interest": round(values["call"] + values["put"], 4),
                "dte_composition": values["dte_composition"]}
               for strike, values in sorted(by_strike.items())]
    call_total = sum(row["call_open_interest"] for row in strikes)
    put_total = sum(row["put_open_interest"] for row in strikes)
    reachability = _reachability_band(normalized, horizon, scope, context)
    call_candidates = [row for row in strikes if spot < row["strike"] <= reachability["high"]]
    put_candidates = [row for row in strikes if reachability["low"] <= row["strike"] < spot]
    call_wall_row = max(call_candidates, key=lambda row: row["call_open_interest"], default=None)
    put_wall_row = max(put_candidates, key=lambda row: row["put_open_interest"], default=None)

    def wall(row: dict | None, side: str, total: float) -> dict | None:
        if row is None or row[f"{side}_open_interest"] <= 0:
            return None
        value = row[f"{side}_open_interest"]
        return {"strike": row["strike"], "open_interest": value,
                "share_of_side_open_interest": value / total if total else None,
                "distance_from_spot": row["strike"] / spot - 1,
                "expiry_scope": {"minimum_dte": minimum_dte, "maximum_dte": maximum_dte},
                "dte_composition": row["dte_composition"]}

    call_wall = wall(call_wall_row, "call", call_total)
    put_wall = wall(put_wall_row, "put", put_total)
    gamma_by_strike: dict[float, float] = {}
    for option in normalized.get("options", []):
        gamma = (option.get("greeks") or {}).get("gamma", option.get("gamma"))
        if isinstance(gamma, (int, float)):
            strike = float(option.get("strike"))
            gamma_by_strike[strike] = gamma_by_strike.get(strike, 0.0) + abs(float(gamma))
    gamma_peak = max(gamma_by_strike.values(), default=0.0)
    weights = params.get("wall_relevance_weights", {})
    call_peak = max((row["call_open_interest"] for row in strikes), default=0.0)
    put_peak = max((row["put_open_interest"] for row in strikes), default=0.0)
    if call_wall:
        call_wall["relevance"] = _wall_relevance(
            call_wall, call_peak, reachability, gamma_by_strike, gamma_peak, weights)
    if put_wall:
        put_wall["relevance"] = _wall_relevance(
            put_wall, put_peak, reachability, gamma_by_strike, gamma_peak, weights)
    call_zones = _cluster_oi_zones(strikes, "call", spot, reachability, params)
    put_zones = _cluster_oi_zones(strikes, "put", spot, reachability, params)
    return {
        "horizon": horizon, "status": "AVAILABLE" if strikes else "UNAVAILABLE",
        "minimum_dte": minimum_dte, "maximum_dte": maximum_dte,
        "expiry_scope": "CONFIG_DRIVEN_DTE_SCOPE",
        "reachability": reachability, "strikes": strikes,
        "expirations": sorted(expirations), "expiration_count": len(expirations),
        "total_call_open_interest": call_total, "total_put_open_interest": put_total,
        "primary_call_wall": call_wall, "primary_put_wall": put_wall,
        "call_zones": call_zones, "put_zones": put_zones,
        "secondary_call_zones": call_zones[1:], "secondary_put_zones": put_zones[1:],
        "oi_observation_date": max((str(row.get("oi_observation_date"))
                                    for row in normalized.get("options", [])
                                    if row.get("oi_observation_date")), default=None),
        "oi_available_at": max(oi_available_at, default=None),
        "pit_status": "PIT_VERIFIED" if oi_available_at else "PIT_AVAILABILITY_UNVERIFIED",
        "limitation": "OI is inventory, not current flow; wall relevance is not a predictive probability.",
    }


def build_oi_profile(normalized: dict, params: dict | None = None,
                     context: dict | None = None) -> dict:
    """建立與 OI Wall 相同近端期限口徑的逐履約價 Call/Put OI 分布。"""
    if params is None:
        params = load_levels_params()

    as_of_date = normalized["timestamp"][:10]
    near_days = params["oi_wall_near_days"]
    selected_scope = normalized.get("dte_scope") or {}
    selected_mode = selected_scope.get("mode", "all")
    selected_minimum = 0
    selected_maximum = near_days
    # scope_normalized_chain already selected the contracts. A second legacy
    # near-expiry cap would make 91+ and exact-expiry profiles appear empty.
    if selected_mode != "all":
        selected_minimum = int(selected_scope.get("minimum_dte") or 0)
        selected_maximum = selected_scope.get("maximum_dte")
    near_spot_pct = float(params.get("oi_wall_near_spot_pct", 0.05))
    by_strike: dict = {}
    expirations = set()
    for opt in normalized.get("options", []):
        expiration = opt.get("expiration", "")
        oi = opt.get("open_interest") or 0
        if oi <= 0:
            continue
        try:
            expiry = expiry_info(normalized["timestamp"], expiration, normalized.get("market", "US_EQUITY"))
            if not expiry["is_active"]:
                continue
            days = expiry["calendar_dte"]
        except (TypeError, ValueError, KeyError):
            continue
        if days < selected_minimum or (selected_maximum is not None and days > selected_maximum):
            continue
        side = opt.get("type")
        if side not in {"call", "put"}:
            continue
        strike = opt["strike"]
        row = by_strike.setdefault(strike, {"call": 0.0, "put": 0.0})
        row[side] += oi
        expirations.add(expiration)

    strikes = [{
        "strike": strike,
        "call_open_interest": round(sides["call"], 0),
        "put_open_interest": round(sides["put"], 0),
        "open_interest": round(sides["call"] + sides["put"], 0),
    } for strike, sides in sorted(by_strike.items())]
    total_call = round(sum(row["call_open_interest"] for row in strikes), 0)
    total_put = round(sum(row["put_open_interest"] for row in strikes), 0)
    spot = normalized["underlying_price"]
    put_candidates = [row for row in strikes if row["strike"] < spot and row["put_open_interest"] > 0]
    call_candidates = [row for row in strikes if row["strike"] > spot and row["call_open_interest"] > 0]
    put_wall = max(put_candidates, key=lambda row: row["put_open_interest"], default=None)
    call_wall = max(call_candidates, key=lambda row: row["call_open_interest"], default=None)
    actionable_put_candidates = [
        row for row in put_candidates if row["strike"] >= spot * (1 - near_spot_pct)
    ]
    actionable_call_candidates = [
        row for row in call_candidates if row["strike"] <= spot * (1 + near_spot_pct)
    ]
    actionable_put_wall = max(
        actionable_put_candidates, key=lambda row: row["put_open_interest"], default=None)
    actionable_call_wall = max(
        actionable_call_candidates, key=lambda row: row["call_open_interest"], default=None)

    def primary_wall(row: dict | None, side: str, side_total: float) -> dict | None:
        if row is None:
            return None
        oi = row[f"{side}_open_interest"]
        return {
            "strike": row["strike"],
            "open_interest": oi,
            "share_of_side_open_interest": round(oi / side_total, 4) if side_total else None,
            "distance_from_spot": round(row["strike"] / spot - 1, 6),
        }

    horizons = {
        name: _horizon_oi_profile(normalized, name, scope, params, context)
        for name, scope in (params.get("oi_horizons") or {}).items()
    }
    if selected_mode != "all":
        selected_horizon = {
            "minimum_dte": selected_minimum,
            "maximum_dte": selected_maximum,
            "fallback_spot_range_pct": params.get("oi_horizons", {}).get(
                "STRUCTURAL", {}).get("fallback_spot_range_pct", 0.25),
        }
        horizons["SELECTED"] = _horizon_oi_profile(
            normalized, "SELECTED", selected_horizon, params, context)
    if selected_mode != "all":
        horizons["SELECTED"] = _horizon_oi_profile(
            normalized, "SELECTED", {"minimum_dte": selected_minimum,
                                     "maximum_dte": selected_maximum}, params, context)
    return {
        "scope": "selected_expiry_strike_side" if selected_mode != "all" else "near_expiry_strike_side",
        "near_days": near_days,
        "selected_scope": selected_scope or None,
        "selected_scope_profile": selected_mode != "all",
        "selected_minimum_dte": selected_minimum,
        "selected_maximum_dte": selected_maximum,
        "near_spot_pct": near_spot_pct,
        "as_of_date": as_of_date,
        "expirations": sorted(expirations),
        "expiration_count": len(expirations),
        "total_call_open_interest": total_call,
        "total_put_open_interest": total_put,
        "actionable_put_wall": primary_wall(actionable_put_wall, "put", total_put),
        "actionable_call_wall": primary_wall(actionable_call_wall, "call", total_call),
        "structural_put_wall": primary_wall(put_wall, "put", total_put),
        "structural_call_wall": primary_wall(call_wall, "call", total_call),
        # 保留既有欄位，避免破壞舊 API 消費者；新 Dashboard 優先使用 actionable_*。
        "primary_put_wall": primary_wall(put_wall, "put", total_put),
        "primary_call_wall": primary_wall(call_wall, "call", total_call),
        "strikes": strikes,
        "horizons": horizons,
        "default_horizon": "TACTICAL",
        "freshness_limit": "OI 是持倉存量；更新頻率取決於資料源，不應視為逐筆即時資金流。",
    }


def build_levels(normalized: dict, exposure: dict, params: dict | None = None) -> list:
    """
    主入口:吃 normalize_options_chain() 輸出與 compute_exposure() 輸出,
    回傳統一形狀的 levels[]（依 price 升冪排序）。
    exposure 缺數據（如無有效合約）時,對應類型直接缺席,不編造。
    """
    if params is None:
        params = load_levels_params()

    as_of_date = normalized["timestamp"]
    levels = []

    flip = exposure.get("gamma_flip_level")
    if flip is not None:
        levels.append({
            "price": flip,
            "type": "gamma_flip",
            "strength": 1.0,
            "expiration": None,
            "open_interest": None,
            "oi_scope": "not_applicable",
            "label": "gamma flip:越過此價位做市商對沖方向反轉（壓抑波動 ↔ 放大波動）",
        })

    for row in (exposure.get("per_expiration") or [])[:params["max_pain_expirations"]]:
        if row.get("max_pain") is None:
            continue
        levels.append({
            "price": row["max_pain"],
            "type": "max_pain",
            "strength": 1.0,
            "expiration": row["expiration"],
            "open_interest": row.get("open_interest"),
            "oi_scope": "expiration_total",
            "label": f"{row['expiration']} 到期的 Max Pain（賣方痛點最小的收斂價位）",
        })

    gex_rows = exposure.get("gex_top_strikes") or []
    top_gex = sorted(gex_rows, key=lambda r: abs(r["gex_usd_per_pct"]), reverse=True)[:params["top_gex_strikes"]]
    if top_gex:
        max_gex = abs(top_gex[0]["gex_usd_per_pct"]) or 1.0
        for row in top_gex:
            sign = "正" if row["gex_usd_per_pct"] >= 0 else "負"
            levels.append({
                "price": row["strike"],
                "type": "gex_concentration",
                "strength": round(abs(row["gex_usd_per_pct"]) / max_gex, 4),
                "expiration": None,
                "open_interest": row.get("open_interest"),
                "oi_scope": "strike_total",
                "gex_usd_per_pct": row["gex_usd_per_pct"],
                "label": f"dealer gamma 集中履約價（{sign} GEX {row['gex_usd_per_pct']:,.0f} USD/1%）,價格接近時易被釘住/彈開",
            })

    selected_scope = normalized.get("dte_scope") or {}
    selected_mode = selected_scope.get("mode", "all")
    wall_minimum = 0
    wall_maximum = params["oi_wall_near_days"]
    if selected_mode != "all":
        wall_minimum = int(selected_scope.get("minimum_dte") or 0)
        wall_maximum = selected_scope.get("maximum_dte")
    levels.extend(_oi_walls(
        normalized["options"], as_of_date, wall_maximum,
        params["top_oi_walls"], normalized["underlying_price"],
        float(params.get("oi_wall_near_spot_pct", 0.05)),
        normalized.get("market", "US_EQUITY"), wall_minimum))

    return sorted(levels, key=lambda lv: lv["price"])
