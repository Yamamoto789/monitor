//! Market-implied expectations: term structure, skew, tails, moments and ratios.
use crate::Result;
use crate::calendar::{Calendar, stamp};
use crate::py::{
    F, greek, max_first, mean, min_first, num, or_num, percent, round, round_opt, rows, string,
    sum_values, text,
};
use indexmap::IndexMap;
use serde_json::{Value, json};
use std::collections::BTreeMap;

type Groups<'a> = BTreeMap<String, Vec<&'a Value>>;

fn by_expiration(options: &[Value]) -> Groups<'_> {
    let mut groups = Groups::new();
    for option in options {
        groups
            .entry(string(&option["expiration"]))
            .or_default()
            .push(option);
    }
    groups
}

fn average_iv(options: &[&Value]) -> Option<f64> {
    let ivs: Vec<f64> = options.iter().filter_map(|o| num(&o["iv"])).collect();
    (!ivs.is_empty()).then(|| mean(&ivs))
}

fn atm_iv(options: &[&Value]) -> Option<f64> {
    let atm: Vec<&Value> = options
        .iter()
        .copied()
        .filter(|o| o["moneyness_zone"] == "ATM")
        .collect();
    if !atm.is_empty() {
        return average_iv(&atm);
    }
    // Wide strike spacing can straddle the ATM band; use the closest strike.
    let candidates: Vec<&Value> = options
        .iter()
        .copied()
        .filter(|o| !o["moneyness"].is_null())
        .collect();
    let closest = min_first(candidates.iter(), |o| {
        (num(&o["moneyness"]).unwrap_or(0.0) - 1.0).abs()
    })?;
    let strike = num(&closest["strike"]);
    let same: Vec<&Value> = candidates
        .iter()
        .copied()
        .filter(|o| num(&o["strike"]) == strike)
        .collect();
    average_iv(&same)
}

fn term_structure(groups: &Groups) -> Vec<Value> {
    groups
        .iter()
        .map(|(expiration, options)| {
            json!({
                "expiration": expiration,
                "avg_iv": round_opt(average_iv(options), 6),
                "atm_iv": round_opt(atm_iv(options), 6),
                "contract_count": options.len(),
            })
        })
        .collect()
}

fn term_shape(nodes: &[Value]) -> Value {
    let valid: Vec<(&Value, f64)> = nodes
        .iter()
        .filter_map(|n| Some((n, num(&n["atm_iv"])?)))
        .collect();
    if valid.len() < 2 {
        return json!({
            "shape": "insufficient_data",
            "description": "到期日數量不足或缺少 ATM 合約，無法判斷 IV 期限結構形狀",
        });
    }
    let ((near, near_iv), (far, far_iv)) = (valid[0], valid[valid.len() - 1]);
    let compare = |relation: &str| {
        format!(
            "近月（{}）ATM IV {} {relation}遠月（{}）ATM IV {}，",
            string(&near["expiration"]),
            percent(near_iv, 1),
            string(&far["expiration"]),
            percent(far_iv, 1)
        )
    };
    let (shape, meaning, description) = if near_iv > far_iv {
        let meaning = "近期波動被定價得比遠期更高，常見於財報、政策決議、到期事件、突發風險或近期避險需求集中；事件落地後，近月 IV 也可能較快回落";
        (
            "backwardation",
            meaning,
            format!(
                "{}呈現 backwardation（近月溢價）。{meaning}。這表示風險集中在近期，不代表市場一定看漲或看跌",
                compare("高於")
            ),
        )
    } else if near_iv < far_iv {
        let meaning = "近期預期相對平靜，而較長期限承載更多累積的不確定性、宏觀風險與波動均值回歸定價；近月波動相對較便宜，遠月波動相對較貴";
        (
            "contango",
            meaning,
            format!(
                "{}呈現 contango（遠月溢價）。{meaning}。這不等於完全沒有近期事件，也不代表標的一定上漲或下跌",
                compare("低於")
            ),
        )
    } else {
        let meaning = "不同期限的年化波動定價接近，風險沒有明顯集中於近月或遠月；仍需結合 IV 絕對水準與自身歷史分位判斷整體風險高低";
        (
            "flat",
            meaning,
            format!("近月與遠月 ATM IV 相近，期限結構呈現平坦。{meaning}"),
        )
    };
    json!({
        "shape": shape,
        "near_atm_iv": near_iv,
        "far_atm_iv": far_iv,
        "market_meaning": meaning,
        "direction_caveat": "期限結構反映波動風險被定價在哪個時間段，不直接預測價格方向",
        "description": description,
    })
}

fn skew(groups: &Groups, params: &Value) -> Result<Vec<Value>> {
    let target = num(&params["skew"]["target_abs_delta"])
        .ok_or("metrics_params.json skew.target_abs_delta is required")?;
    let mut output = Vec::new();
    for (expiration, options) in groups {
        let atm = atm_iv(options);
        let wing = |side: &str| -> Option<(&Value, Option<f64>, f64)> {
            let candidates = options.iter().copied().filter(|o| {
                o["type"] == side
                    && (o["moneyness_zone"] == "OTM" || o["moneyness_zone"] == "DEEP_OTM")
                    && !o["greeks"]["delta"].is_null()
            });
            let delta = |o: &&Value| num(&o["greeks"]["delta"]).unwrap_or(0.0);
            let o = min_first(candidates, |o| (delta(o).abs() - target).abs())?;
            Some((o, num(&o["iv"]), delta(&o)))
        };
        let (put, call) = (wing("put"), wing("call"));
        let premium = |w: Option<(&Value, Option<f64>, f64)>| Some(w?.1? - atm?);
        let (put_skew, call_skew) = (premium(put), premium(call));
        let direction = match (put_skew, call_skew) {
            (Some(p), Some(c)) if p > c => "put_skew",
            (Some(p), Some(c)) if c > p => "call_skew",
            (Some(_), Some(_)) => "neutral",
            _ => "unknown",
        };
        let describe = |w: Option<(&Value, Option<f64>, f64)>, side: &str, tail: &str| {
            let Some((o, Some(iv), delta)) = w else {
                return String::new();
            };
            format!(
                "{expiration} 到期：約 delta {delta:.2} 的價外 {side}（履約價 {}）IV {} 高於 ATM IV {}，{tail}",
                string(&o["strike"]),
                percent(iv, 1),
                percent(atm.unwrap_or(0.0), 1)
            )
        };
        let description = match direction {
            "put_skew" => describe(
                put,
                "Put",
                "且溢價幅度高於對應價外 Call，顯示市場為左尾（下跌）風險支付較高的保護成本",
            ),
            "call_skew" => describe(
                call,
                "Call",
                "且溢價幅度高於對應價外 Put，顯示市場對右尾（上漲）行情的預期較強",
            ),
            "neutral" => {
                format!(
                    "{expiration} 到期：價外 Put 與 Call 的 IV 溢價幅度相近，未顯示明顯偏斜方向"
                )
            }
            _ => format!("{expiration} 到期：缺少足夠的價外合約或 ATM IV 資料，無法計算 Skew"),
        };
        let contract = |w: Option<(&Value, Option<f64>, f64)>| {
            json!(w.map(|(o, _, _)| json!({
                "strike": o["strike"], "iv": o["iv"], "delta": o["greeks"]["delta"],
                "open_interest": o["open_interest"]})))
        };
        output.push(json!({
            "expiration": expiration,
            "atm_iv": round_opt(atm, 6),
            "otm_put": contract(put),
            "otm_call": contract(call),
            "put_skew": round_opt(put_skew, 6),
            "call_skew": round_opt(call_skew, 6),
            "skew_direction": direction,
            "description": description,
        }));
    }
    Ok(output)
}

/// Sum of a field, or null unless every contract observes a valid value.
fn observed_total(options: &[&Value], field: &str) -> Value {
    if options.is_empty()
        || options
            .iter()
            .any(|o| num(&o[field]).is_none_or(|x| x < 0.0))
    {
        return Value::Null;
    }
    sum_values(options.iter().map(|o| &o[field]))
}

pub fn volume_oi_ratio(option: &Value) -> f64 {
    let oi = or_num(&option["open_interest"], 0.0);
    if oi <= 0.0 {
        0.0
    } else {
        or_num(&option["volume"], 0.0) / oi
    }
}

struct Tail {
    iv_premium: f64,
    surge: f64,
    concentration: f64,
    deep_oi: Value,
    side_oi: Value,
}

fn tail_side(deep: &[&Value], side: &[&Value], atm: Option<f64>) -> Option<Tail> {
    if deep.is_empty() || observed_total(side, "volume").is_null() {
        return None;
    }
    let side_oi = observed_total(side, "open_interest");
    let side_total = num(&side_oi)?;
    let deep_oi = observed_total(deep, "open_interest");
    let ratios = |o: &[&Value]| mean(&o.iter().map(|o| volume_oi_ratio(o)).collect::<Vec<_>>());
    let (deep_ratio, side_ratio) = (ratios(deep), ratios(side));
    Some(Tail {
        iv_premium: average_iv(deep)
            .zip(atm.filter(|a| *a != 0.0))
            .map_or(0.0, |(iv, atm)| (iv - atm) / atm),
        surge: if side_ratio > 0.0 {
            deep_ratio / side_ratio
        } else if deep_ratio == 0.0 {
            1.0
        } else {
            3.0
        },
        concentration: if side_total > 0.0 {
            num(&deep_oi)? / side_total
        } else {
            0.0
        },
        deep_oi,
        side_oi,
    })
}

fn tails(groups: &Groups, params: &Value) -> Vec<Value> {
    let config = &params["tail_risk"];
    let weight = |k: &str| num(&config["weights"][k]).unwrap_or(0.0);
    let threshold = |k: &str| num(&config["thresholds"][k]).unwrap_or(f64::INFINITY);
    let cap = num(&config["volume_surge_cap"]).unwrap_or(1.0);
    let score = |tail: &Option<Tail>| {
        tail.as_ref().map(|t| {
            let clamp = |x: f64| x.clamp(0.0, 1.0);
            round(
                (weight("iv_premium") * clamp(t.iv_premium)
                    + weight("volume_surge") * clamp(t.surge / cap)
                    + weight("oi_concentration") * clamp(t.concentration))
                    * 100.0,
                2,
            )
        })
    };
    let level = |score: Option<f64>| match score {
        None => "unknown",
        Some(s) if s >= threshold("high") => "high",
        Some(s) if s >= threshold("elevated") => "elevated",
        Some(_) => "low",
    };
    let sentence = |left: bool, level: &str, score: Option<f64>, tail: &Option<Tail>| {
        let (name, side) = if left {
            ("左尾", "Put")
        } else {
            ("右尾", "Call")
        };
        match level {
            "unknown" => format!("{name}缺少遠虛值 {side}，無法判斷"),
            "low" => format!("{name}遠虛值 {side} 未偵測到異常"),
            _ => format!(
                "{name}風險{}（分數 {}），遠虛值 {side} 的 IV 溢價約 {}，{}",
                if level == "high" {
                    "偏高"
                } else {
                    "略升高"
                },
                crate::py::repr(score.unwrap_or(0.0)),
                percent(tail.as_ref().map_or(0.0, |t| t.iv_premium), 1),
                if left {
                    "顯示下跌保護的定價或活動升高；僅憑快照無法區分主動買入避險與賣方供給"
                } else {
                    "顯示上行尾部的定價或活動升高；僅憑快照無法確認是否為主動投機買入"
                }
            ),
        }
    };
    groups
        .iter()
        .map(|(expiration, options)| {
            let atm = atm_iv(options);
            let side = |name: &str| -> (Vec<&Value>, Vec<&Value>) {
                let all: Vec<&Value> = options
                    .iter()
                    .copied()
                    .filter(|o| o["type"] == name)
                    .collect();
                let deep = all
                    .iter()
                    .copied()
                    .filter(|o| o["moneyness_zone"] == "DEEP_OTM")
                    .collect();
                (all, deep)
            };
            let ((puts, deep_puts), (calls, deep_calls)) = (side("put"), side("call"));
            let put = tail_side(&deep_puts, &puts, atm);
            let call = tail_side(&deep_calls, &calls, atm);
            let (left_score, right_score) = (score(&put), score(&call));
            let (left, right) = (level(left_score), level(right_score));
            let scores: Vec<f64> = [left_score, right_score].into_iter().flatten().collect();
            let detail = if left == "low" && right == "low" {
                "左右尾均未偵測到異常的遠虛值 IV 溢價、成交量或未平倉集中度，尾部風險正常".into()
            } else if left == "unknown" && right == "unknown" {
                "左右兩側都缺少遠虛值合約，無法判斷尾部風險".into()
            } else {
                format!(
                    "{}；{}",
                    sentence(true, left, left_score, &put),
                    sentence(false, right, right_score, &call)
                )
            };
            let deep_oi = |t: &Option<Tail>| t.as_ref().map_or(json!(0), |t| t.deep_oi.clone());
            let side_oi = |t: &Option<Tail>, all: &[&Value]| {
                t.as_ref().map_or_else(
                    || observed_total(all, "open_interest"),
                    |t| t.side_oi.clone(),
                )
            };
            json!({
                "expiration": expiration,
                "metric_type": "tail_activity_proxy",
                "is_statistical_kurtosis": false,
                "left_tail_risk": left,
                "left_tail_risk_score": left_score,
                "right_tail_risk": right,
                "right_tail_risk_score": right_score,
                "fat_tail_score": round_opt((!scores.is_empty()).then(|| mean(&scores)), 2),
                "put_deep_otm_contract_count": deep_puts.len(),
                "call_deep_otm_contract_count": deep_calls.len(),
                "put_deep_otm_open_interest": deep_oi(&put),
                "call_deep_otm_open_interest": deep_oi(&call),
                "put_open_interest": side_oi(&put, &puts),
                "call_open_interest": side_oi(&call, &calls),
                "description": format!("{expiration} 到期：{detail}"),
            })
        })
        .collect()
}

fn valid_mid(option: &Value) -> Option<f64> {
    if let (Some(bid), Some(ask)) = (num(&option["bid"]), num(&option["ask"]))
        && bid >= 0.0
        && ask >= bid
        && ask > 0.0
    {
        return Some((bid + ask) / 2.0);
    }
    num(&option["mid"]).filter(|m| *m > 0.0)
}

fn integrate(points: impl Iterator<Item = (f64, f64)>) -> f64 {
    let mut grouped: BTreeMap<F, Vec<f64>> = BTreeMap::new();
    for (strike, value) in points {
        grouped.entry(F(strike)).or_default().push(value);
    }
    let ordered: Vec<(f64, f64)> = grouped.iter().map(|(k, v)| (k.0, mean(v))).collect();
    ordered
        .windows(2)
        .map(|w| (w[1].0 - w[0].0) * (w[0].1 + w[1].1) / 2.0)
        .sum()
}

/// Bakshi-Kapadia-Madan variance, cubic and quartic contracts.
fn moment_contracts(puts: &[(f64, f64)], calls: &[(f64, f64)], spot: f64) -> [f64; 3] {
    let side = |points: &[(f64, f64)], call: bool| -> [f64; 3] {
        let sign = if call { -1.0 } else { 1.0 };
        let terms = |f: &dyn Fn(f64) -> f64| {
            integrate(points.iter().map(|&(k, price)| {
                let distance = if call {
                    (k / spot).ln()
                } else {
                    (spot / k).ln()
                };
                (k, f(distance) * (price / (k * k)))
            }))
        };
        [
            terms(&|d| 2.0 * (1.0 + sign * d)),
            terms(&|d| -sign * (6.0 * d + sign * 3.0 * d.powi(2))),
            terms(&|d| 12.0 * d.powi(2) + sign * 4.0 * d.powi(3)),
        ]
    };
    let (p, c) = (side(puts, false), side(calls, true));
    [p[0] + c[0], p[1] + c[1], p[2] + c[2]]
}

fn moments(
    groups: &Groups,
    normalized: &Value,
    params: &Value,
    calendar: &Calendar,
) -> Result<Vec<Value>> {
    let config = &params["model_free_moments"];
    let minimum = config["min_strikes_per_side"].as_u64().unwrap_or(5) as usize;
    let lower_required = num(&config["required_lower_strike_ratio"]).unwrap_or(0.80);
    let upper_required = num(&config["required_upper_strike_ratio"]).unwrap_or(1.20);
    let spot = num(&normalized["underlying_price"]).ok_or("underlying_price must be numeric")?;
    let as_of = stamp(text(&normalized["timestamp"], ""), Some("UTC"))?.to_utc();
    let market = &normalized["market_params_used"];
    let rate = num(&market["risk_free_rate"]).unwrap_or(0.0);
    let dividend = num(&market["dividend_yield"]).unwrap_or(0.0);
    let method = "BKM model-free OTM option-price integration";
    let mut output = Vec::new();
    for (expiration, options) in groups {
        let years = calendar.years(as_of, expiration, &Value::Null)?;
        if years <= 0.0 {
            output.push(json!({"expiration": expiration, "status": "unavailable",
                "reason": "expiration has no remaining time", "method": method}));
            continue;
        }
        let forward = spot * ((rate - dividend) * years).exp();
        let (mut puts, mut calls) = (Vec::new(), Vec::new());
        let mut quotes: IndexMap<F, [Option<f64>; 2]> = IndexMap::new();
        for option in options {
            let (Some(strike), Some(price)) = (
                num(&option["strike"]).filter(|k| *k > 0.0),
                valid_mid(option),
            ) else {
                continue;
            };
            let call = option["type"] == "call";
            quotes.entry(F(strike)).or_default()[usize::from(!call)] = Some(price);
            if !call && strike < spot {
                puts.push((strike, price));
            } else if call && strike > spot {
                calls.push((strike, price));
            }
        }
        let distinct = |points: &[(f64, f64)]| {
            points
                .iter()
                .map(|p| F(p.0))
                .collect::<std::collections::BTreeSet<_>>()
                .len()
        };
        let (put_count, call_count) = (distinct(&puts), distinct(&calls));
        let lower = min_first(puts.iter().map(|p| p.0 / spot), |x| *x);
        let upper = max_first(calls.iter().map(|p| p.0 / spot), |x| *x);
        let coverage = json!({
            "put_strikes": put_count,
            "call_strikes": call_count,
            "lowest_strike_to_spot": round_opt(lower, 6),
            "highest_strike_to_spot": round_opt(upper, 6),
            "required_minimum_per_side": minimum,
            "required_lower_strike_ratio": lower_required,
            "required_upper_strike_ratio": upper_required,
        });
        let unavailable = |reason: &str| {
            json!({"expiration": expiration, "status": "unavailable", "reason": reason,
                   "method": method, "coverage": coverage})
        };
        if put_count < minimum
            || call_count < minimum
            || lower.is_none_or(|x| x > lower_required)
            || upper.is_none_or(|x| x < upper_required)
        {
            output.push(unavailable("insufficient two-sided OTM strike coverage"));
            continue;
        }
        if let Some((_, near)) = min_first(&quotes, |(k, _)| (k.0 - spot).abs()) {
            let boundary: Vec<f64> = near.iter().flatten().copied().collect();
            puts.push((spot, mean(&boundary)));
            calls.push((spot, mean(&boundary)));
        }
        let [v, w, x] = moment_contracts(&puts, &calls, spot);
        let growth = (rate * years).exp();
        let mu = forward / spot - 1.0 - growth * v / 2.0 - growth * w / 6.0 - growth * x / 24.0;
        let variance = growth * v - mu.powi(2);
        let third = growth * w - 3.0 * mu * growth * v + 2.0 * mu.powi(3);
        let fourth =
            growth * x - 4.0 * mu * growth * w + 6.0 * mu.powi(2) * growth * v - 3.0 * mu.powi(4);
        if variance <= 0.0 || fourth <= 0.0 {
            output.push(unavailable(
                "integrated moments are non-positive; chain may be sparse or inconsistent",
            ));
            continue;
        }
        let (skewness, kurtosis) = (third / variance.powf(1.5), fourth / variance.powi(2));
        if !skewness.is_finite() || !kurtosis.is_finite() {
            output.push(unavailable(
                "integrated standardized moments are not finite",
            ));
            continue;
        }
        output.push(json!({
            "expiration": expiration,
            "status": "available",
            "method": method,
            "time_to_expiry_years": round(years, 10),
            "forward": round(forward, 6),
            "risk_neutral_variance": round(variance, 10),
            "risk_neutral_skewness": round(skewness, 6),
            "risk_neutral_kurtosis": round(kurtosis, 6),
            "risk_neutral_excess_kurtosis": round(kurtosis - 3.0, 6),
            "coverage": coverage,
            "limitations": "Finite-strike trapezoidal approximation; no wing extrapolation. Treat as unavailable when coverage checks fail.",
        }));
    }
    Ok(output)
}

fn put_call(options: &[&Value]) -> Value {
    let side = |name: &str| -> Vec<&Value> {
        options
            .iter()
            .copied()
            .filter(|o| o["type"] == name)
            .collect()
    };
    let (puts, calls) = (side("put"), side("call"));
    let ratio = |field: &str| {
        num(&observed_total(&calls, field))
            .filter(|c| *c != 0.0)
            .and_then(|c| Some(num(&observed_total(&puts, field))? / c))
    };
    json!({
        "volume_based": round_opt(ratio("volume"), 4),
        "oi_based": round_opt(ratio("open_interest"), 4),
        "put_volume": observed_total(&puts, "volume"),
        "call_volume": observed_total(&calls, "volume"),
        "put_open_interest": observed_total(&puts, "open_interest"),
        "call_open_interest": observed_total(&calls, "open_interest"),
    })
}

pub fn compute(normalized: &Value, params: &Value, calendar: &Calendar) -> Result<Value> {
    let options = rows(&normalized["options"]);
    let groups = by_expiration(options);
    let terms = term_structure(&groups);
    let tail_activity = tails(&groups, params);
    let overall = put_call(&options.iter().collect::<Vec<_>>());
    let ratios: Vec<Value> = groups
        .iter()
        .map(|(expiration, options)| {
            let mut row = put_call(options);
            row["expiration"] = json!(expiration);
            row
        })
        .collect();
    Ok(json!({
        "implied_volatility_term_structure": terms,
        "term_structure_shape": term_shape(&terms),
        "skew_by_expiration": skew(&groups, params)?,
        "tail_activity_by_expiration": tail_activity,
        "model_free_moments_by_expiration": moments(&groups, normalized, params, calendar)?,
        "kurtosis_by_expiration": tail_activity,
        "put_call_open_interest_ratio": overall["oi_based"],
        "put_call_volume_ratio": overall["volume_based"],
        "put_call_ratio_by_expiration": ratios,
    }))
}

/// Explicit freshness and completeness checks for one chain.
pub fn data_quality(
    normalized: &Value,
    source: &str,
    params: &Value,
    evaluated: chrono::DateTime<chrono::Utc>,
) -> Result<Value> {
    let options = rows(&normalized["options"]);
    let count = options.len();
    let observed = stamp(text(&normalized["timestamp"], ""), Some("UTC"))?;
    let signed = (evaluated.timestamp_micros() - observed.timestamp_micros()) as f64 / 1e6;
    let (delay, future) = (signed.max(0.0), (-signed).max(0.0));
    let thresholds = &params["stale_after_seconds"];
    let stale_after = crate::py::get_or(thresholds, source, &thresholds["default"]);
    let stale = delay > num(stale_after).ok_or("intraday_params.json has no stale threshold")?;
    let tally = |f: &dyn Fn(&Value) -> bool| options.iter().filter(|o| f(o)).count();
    let quote = |o: &Value| num(&o["bid"]).zip(num(&o["ask"]));
    let missing_iv = tally(&|o| num(&o["iv"]).is_none_or(|x| x <= 0.0));
    let missing_oi = tally(&|o| num(&o["open_interest"]).is_none_or(|x| x < 0.0));
    let missing_quotes = tally(&|o| o["bid"].is_null() || o["ask"].is_null());
    let invalid = tally(&|o| quote(o).is_none_or(|(b, a)| b <= 0.0 || a <= 0.0 || b > a));
    let crossed = tally(&|o| quote(o).is_some_and(|(b, a)| b > a));
    let ratio = |n: usize| {
        if count > 0 {
            round(n as f64 / count as f64, 4)
        } else {
            1.0
        }
    };
    let limit = |k: &str| num(&params[k]).unwrap_or(0.0);
    let mut warnings = Vec::new();
    if stale {
        warnings.push(format!(
            "quote timestamp is stale by {delay:.0}s (threshold {}s)",
            string(stale_after)
        ));
    }
    let default_tolerance = json!(5);
    let tolerance = crate::py::get_or(
        params,
        "future_timestamp_tolerance_seconds",
        &default_tolerance,
    );
    if future > num(tolerance).unwrap_or(5.0) {
        warnings.push(format!(
            "quote timestamp is {future:.0}s in the future (tolerance {}s)",
            string(tolerance)
        ));
    }
    if (count as f64) < limit("minimum_contracts") {
        warnings.push(format!(
            "only {count} contracts; minimum quality target is {}",
            string(&params["minimum_contracts"])
        ));
    }
    if ratio(missing_iv) > limit("maximum_missing_iv_ratio") {
        warnings.push("missing/invalid IV ratio exceeds configured threshold".into());
    }
    if ratio(missing_oi) > limit("maximum_missing_oi_ratio") {
        warnings.push("missing OI ratio exceeds configured threshold".into());
    }
    if ratio(invalid) > limit("maximum_invalid_quote_ratio") {
        warnings.push("invalid/crossed bid-ask ratio exceeds configured threshold".into());
    }
    let metadata = &normalized["context"]["source_metadata"];
    let price = crate::py::merge(&metadata["analysis_price"], json!({}));
    if price["range_check_status"] == "outside_regular_session_range" {
        warnings.push("analysis price is outside regular-session high/low; treated as an extended-hours or mixed-session quote and excluded from intraday probabilities".into());
    }
    let status = if count == 0 {
        "unavailable"
    } else if warnings.is_empty() {
        "good"
    } else {
        "degraded"
    };
    warnings.extend(
        rows(&metadata["enrichment_warnings"])
            .iter()
            .map(|w| format!("選配市場背景資料未取得：{}", string(w))),
    );
    Ok(json!({
        "status": status,
        "source": source,
        "source_timestamp": normalized["timestamp"],
        "evaluated_at": crate::calendar::utc_z(evaluated),
        "delay_seconds": round(delay, 2),
        "future_timestamp_seconds": round(future, 2),
        "stale": stale,
        "stale_after_seconds": stale_after,
        "contract_count": count,
        "valid_iv_count": count - missing_iv,
        "missing_iv_ratio": ratio(missing_iv),
        "missing_oi_ratio": ratio(missing_oi),
        "missing_bid_ask_ratio": ratio(missing_quotes),
        "invalid_bid_ask_ratio": ratio(invalid),
        "crossed_bid_ask_ratio": ratio(crossed),
        "analysis_price": price,
        "warnings": warnings,
    }))
}

fn expectation(ratio: Option<f64>, thresholds: &Value) -> &'static str {
    let at = |k: &str| num(&thresholds[k]).unwrap_or(f64::NAN);
    match ratio {
        None => "unknown",
        Some(r) if r >= at("bearish") => "bearish",
        Some(r) if r >= at("neutral_to_bearish") => "neutral_to_bearish",
        Some(r) if r <= at("bullish") => "bullish",
        Some(r) if r <= at("neutral_to_bullish") => "neutral_to_bullish",
        Some(_) => "neutral",
    }
}

/// One-line market read assembled from the already computed blocks.
pub fn summary(normalized: &Value, metrics: &Value, signals: &[Value], params: &Value) -> Value {
    let symbol = string(&normalized["symbol"]);
    let market = expectation(
        num(&metrics["put_call_volume_ratio"]),
        &params["market_expectation_thresholds"],
    );
    let tails = rows(&metrics["tail_activity_by_expiration"]);
    let any = |level: &str| {
        tails
            .iter()
            .any(|r| r["left_tail_risk"] == level || r["right_tail_risk"] == level)
    };
    let tail = if any("high") {
        "high"
    } else if any("elevated") {
        "elevated"
    } else if tails
        .iter()
        .any(|r| r["left_tail_risk"] == "low" && r["right_tail_risk"] == "low")
    {
        "normal"
    } else {
        "unknown"
    };
    let skew = rows(&metrics["skew_by_expiration"])
        .first()
        .map_or("unknown", |r| text(&r["skew_direction"], "unknown"));
    let level = rows(&metrics["implied_volatility_term_structure"])
        .iter()
        .find_map(|t| num(&t["atm_iv"]));
    let typical = &normalized["market_params_used"]["typical_iv_range"];
    let limits = &params["volatility_regime_thresholds"];
    let regime = level
        .zip(num(&typical[0]).zip(num(&typical[1])))
        .filter(|(_, (low, high))| high > low)
        .map_or("unknown", |(iv, (low, high))| {
            let position = (iv - low) / (high - low);
            if position <= num(&limits["low_pct"]).unwrap_or(0.0) {
                "low"
            } else if position >= num(&limits["high_pct"]).unwrap_or(1.0) {
                "high"
            } else {
                "normal"
            }
        });

    let mut parts = vec![match market {
        "unknown" => {
            format!("{symbol} 期權市場缺少可用的 Put/Call 成交量比，無法判斷整體部位方向")
        }
        _ => format!(
            "{symbol} 期權市場的 Put/Call 成交量比顯示整體部位偏向「{}」",
            match market {
                "bearish" => "偏空",
                "neutral_to_bearish" => "中性偏空",
                "neutral_to_bullish" => "中性偏多",
                "bullish" => "偏多",
                _ => "中性",
            }
        ),
    }];
    parts.push(format!(
        "近月價外合約呈現{}",
        match skew {
            "put_skew" => "Put 溢價較高（左尾避險需求較強）",
            "call_skew" => "Call 溢價較高（右尾投機需求較強）",
            "neutral" => "Put/Call 溢價相近，無明顯偏斜",
            _ => "資料不足無法判斷偏斜方向",
        }
    ));
    parts.push(match tail {
        "unknown" => "缺少可用的到期日尾部資料，無法判斷尾部風險".into(),
        "normal" => "各到期日的遠虛值合約皆未出現 IV、Volume 或 OI 的異常堆積，尾部風險正常".into(),
        _ => {
            let sides: std::collections::BTreeSet<&str> = signals
                .iter()
                .filter(|s| s["type"] == "tail_risk_change")
                .map(|s| if text(&s["description"], "").contains("Put") { "左尾" } else { "右尾" })
                .collect();
            if sides.is_empty() {
                format!("尾部活動分數評估為「{tail}」；快照只能確認定價、成交量或 OI 集中，仍需逐筆成交方向驗證")
            } else {
                format!(
                    "偵測到{}活動{}升高；是否為避險或方向押注仍需逐筆成交方向驗證",
                    sides.into_iter().collect::<Vec<_>>().join("、"),
                    if tail == "high" { "明顯" } else { "略為" }
                )
            }
        }
    });
    if let (true, Some(iv)) = (regime != "unknown", level) {
        parts.push(format!(
            "整體 IV 水位落在該市場歷史常態的{}區間（平均 IV 約 {}）",
            match regime {
                "low" => "偏低",
                "high" => "偏高",
                _ => "正常",
            },
            percent(iv, 1)
        ));
    }
    json!({
        "market_expectation": market,
        "tail_risk": tail,
        "skew_direction": skew,
        "volatility_regime": regime,
        "description": format!("{}。", parts.join("；")),
    })
}

/// Option gamma as supplied by the chain, nested Greeks first.
pub fn supplied_gamma(option: &Value) -> Option<f64> {
    num(greek(option, "gamma"))
}
