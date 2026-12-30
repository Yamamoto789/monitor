//! Analytic Greeks and the conditional dealer-exposure model.
use crate::Result;
use crate::calendar::{Calendar, stamp};
use crate::py::{
    F, commas, first, max_first, norm_cdf, num, or_num, percent, positive, round, round_opt, rows,
    sort_desc, string, text, truthy,
};
use indexmap::{IndexMap, IndexSet};
use serde_json::{Value, json};
use std::collections::BTreeMap;

pub const HEURISTIC: &str = "heuristic_dealer_long_call_short_put";
pub const UNSIGNED: &str = "unsigned_absolute_gamma";
pub const SUPPLIED: &str = "user_supplied_sign";

/// Pricing inputs shared by every closed-form Greek.
#[derive(Clone, Copy, Debug)]
pub struct Terms {
    pub spot: f64,
    pub strike: f64,
    pub years: f64,
    pub iv: f64,
    pub rate: f64,
    pub dividend: f64,
    pub black76: bool,
}

impl Terms {
    fn valid(&self) -> bool {
        self.years > 0.0 && self.iv > 0.0 && self.spot > 0.0 && self.strike > 0.0
    }

    fn drift(&self) -> f64 {
        if self.black76 {
            0.0
        } else {
            self.rate - self.dividend
        }
    }

    fn discount(&self) -> f64 {
        let rate = if self.black76 {
            self.rate
        } else {
            self.dividend
        };
        (-rate * self.years).exp()
    }

    fn d1(&self) -> f64 {
        ((self.spot / self.strike).ln() + (self.drift() + 0.5 * self.iv * self.iv) * self.years)
            / (self.iv * self.years.sqrt())
    }

    pub fn gamma(&self) -> f64 {
        if !self.valid() {
            return 0.0;
        }
        self.discount() * phi(self.d1()) / (self.spot * self.iv * self.years.sqrt())
    }

    pub fn vanna(&self) -> f64 {
        if !self.valid() {
            return 0.0;
        }
        let d1 = self.d1();
        -self.discount() * phi(d1) * (d1 - self.iv * self.years.sqrt()) / self.iv
    }

    pub fn charm(&self, call: bool) -> f64 {
        if !self.valid() {
            return 0.0;
        }
        let (t, iv, r, q, root) = (
            self.years,
            self.iv,
            self.rate,
            self.dividend,
            self.years.sqrt(),
        );
        let d1 = self.d1();
        let d2 = d1 - iv * root;
        if self.black76 {
            let probability = norm_cdf(d1) - if call { 0.0 } else { 1.0 };
            return self.discount() * (r * probability + phi(d1) * d2 / (2.0 * t));
        }
        let common = -self.discount() * phi(d1) * (2.0 * (r - q) * t - d2 * iv * root)
            / (2.0 * t * iv * root);
        if call {
            common + q * self.discount() * norm_cdf(d1)
        } else {
            common - q * self.discount() * norm_cdf(-d1)
        }
    }

    pub fn delta(&self, call: bool) -> f64 {
        if !self.valid() {
            return match call {
                true if self.spot > self.strike => 1.0,
                false if self.spot < self.strike => -1.0,
                _ => 0.0,
            };
        }
        let probability = norm_cdf(self.d1());
        self.discount() * if call { probability } else { probability - 1.0 }
    }
}

fn phi(x: f64) -> f64 {
    (-0.5 * x * x).exp() / (2.0 * std::f64::consts::PI).sqrt()
}

pub fn canonical_model(model: &str) -> &str {
    if model == "heuristic_dealer_short_options" {
        HEURISTIC
    } else {
        model
    }
}

struct Contract {
    expiration: String,
    strike: Value,
    call: bool,
    oi: f64,
    sign: f64,
    multiplier: f64,
    terms: Terms,
    gex: f64,
}

impl Contract {
    fn k(&self) -> f64 {
        self.terms.strike
    }

    fn gamma_at(&self, spot: f64) -> f64 {
        Terms { spot, ..self.terms }.gamma()
    }

    fn gex_at(&self, spot: f64) -> f64 {
        self.sign * self.gamma_at(spot) * self.oi * self.multiplier * spot * spot * 0.01
    }
}

fn total_at(contracts: &[Contract], spot: f64) -> f64 {
    contracts
        .iter()
        .map(|c| c.gex_at(spot))
        .fold(0.0, |a, b| a + b)
}

fn gamma_flip(contracts: &[Contract], spot: f64, range: f64, step: f64) -> Option<f64> {
    let steps = (range / step) as i64;
    let at = |i: i64| {
        let level = spot * (1.0 + i as f64 * step);
        (level, total_at(contracts, level))
    };
    let mut left = at(-steps);
    for i in -steps + 1..=steps {
        let right = at(i);
        if left.1 == 0.0 {
            return Some(round(left.0, 2));
        }
        if left.1 * right.1 < 0.0 {
            let level = left.0 + (right.0 - left.0) * (-left.1) / (right.1 - left.1);
            return Some(round(level, 2));
        }
        left = right;
    }
    None
}

fn max_pain(contracts: &[&Contract]) -> Value {
    let mut strikes: BTreeMap<F, &Value> = BTreeMap::new();
    for c in contracts {
        strikes.entry(F(c.k())).or_insert(&c.strike);
    }
    let pain = |s: f64| {
        contracts.iter().fold(0.0, |total, c| {
            total + c.oi * (if c.call { s - c.k() } else { c.k() - s }).max(0.0)
        })
    };
    crate::py::min_first(strikes, |(s, _)| pain(s.0)).map_or(Value::Null, |(_, v)| v.clone())
}

fn skew_slope(contracts: &[&Contract], spot: f64) -> (Option<f64>, usize) {
    let points: Vec<(f64, f64)> = contracts
        .iter()
        .filter(|c| if c.call { c.k() > spot } else { c.k() < spot })
        .map(|c| ((c.k() / spot).ln(), c.terms.iv))
        .collect();
    let n = points.len();
    if n < 3 {
        return (None, n);
    }
    let mx = points.iter().map(|p| p.0).sum::<f64>() / n as f64;
    let my = points.iter().map(|p| p.1).sum::<f64>() / n as f64;
    let sxx: f64 = points.iter().map(|p| (p.0 - mx).powi(2)).sum();
    if sxx == 0.0 {
        return (None, n);
    }
    let sxy: f64 = points.iter().map(|p| (p.0 - mx) * (p.1 - my)).sum();
    (Some(round(sxy / sxx, 4)), n)
}

pub fn regime(value: f64, model: &str) -> &'static str {
    if model == UNSIGNED {
        "unavailable"
    } else if value > 0.0 {
        "long"
    } else if value < 0.0 {
        "short"
    } else {
        "neutral"
    }
}

/// Transparent, uncalibrated amplification scaling.
pub fn dealer_gamma_risk(
    total: f64,
    local: &Value,
    significance: &Value,
    flip_distance: Option<f64>,
    model: &str,
) -> Value {
    let confidence = match canonical_model(model) {
        UNSIGNED => None,
        HEURISTIC => Some(0.35),
        _ => Some(0.70),
    };
    let ratio = [
        "gex_to_adv_20d_ratio",
        "gex_to_order_book_depth_1pct_ratio",
        "gex_to_bid_depth_down_1pct_ratio",
    ]
    .iter()
    .filter_map(|k| num(&significance[*k]).filter(|v| *v >= 0.0))
    .reduce(f64::max);
    let liquidity = ratio.map(|r| 1.0 - (-10.0 * r).exp());
    let shares: Vec<f64> = [
        "spot_band_1pct_share",
        "spot_band_2pct_share",
        "near_7d_share",
    ]
    .iter()
    .filter_map(|k| num(&local[*k]))
    .collect();
    let concentration =
        (!shares.is_empty()).then(|| shares.iter().sum::<f64>() / shares.len() as f64);
    let proximity = flip_distance.map_or(0.0, |d| (-d.abs() / 3.0).exp());
    let score = liquidity
        .map(|l| 100.0 * (0.60 * l + 0.25 * concentration.unwrap_or(0.0) + 0.15 * proximity));
    let sign = if total > 0.0 {
        1.0
    } else if total < 0.0 {
        -1.0
    } else {
        0.0
    };
    json!({
        "sign": regime(total, canonical_model(model)),
        "magnitude_usd_per_pct": total.abs(),
        "local_gamma_concentration": concentration,
        "liquidity_ratio": ratio,
        "liquidity_significance": liquidity,
        "gamma_flip_distance_pct": flip_distance,
        "dealer_sign_confidence": confidence,
        "signed_liquidity_adjusted_index_usd":
            confidence.zip(liquidity).map(|(c, l)| sign * total.abs() * l * c),
        "amplification_risk_score":
            confidence.zip(score).map(|(c, s)| if total < 0.0 { s * c } else { 0.0 }),
        "historical_percentile": null,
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
            "sign_confidence": {"heuristic_model": 0.35, "user_supplied_sign": 0.70, "unsigned": null},
            "calibration_status": "UNAVAILABLE_NOT_BACKTESTED",
        },
    })
}

/// Current-snapshot sensitivity to removing the nearest expiry.
pub fn opex_rolloff(per_expiration: &[Value], total: f64, model: &str, market: &Value) -> Value {
    let Some(front) = per_expiration.first() else {
        return json!({"status": "unavailable", "reason": "no expiration-level GEX rows"});
    };
    let next = per_expiration.get(1);
    let next_field = |k: &str| next.map_or(Value::Null, |n| n[k].clone());
    let stage = match num(&front["days_to_expiry"]) {
        None => "unknown",
        Some(d) if d <= 1.0 => "expiry_day",
        Some(d) if d <= 3.0 => "opex_window",
        Some(d) if d <= 7.0 => "near_expiry",
        Some(_) => "normal",
    };
    let front_net = or_num(&front["net_gex_usd_per_pct"], 0.0);
    let post = total - front_net;
    let front_abs = or_num(&front["absolute_gex_usd_per_pct"], 0.0);
    let next_abs = next.map(|n| or_num(&n["absolute_gex_usd_per_pct"], 0.0));
    let (current, after) = (regime(total, model), regime(post, model));
    let adv = positive(&market["average_daily_dollar_volume_20d"]);
    let depth = positive(&market["order_book_depth_usd_1pct"]);
    let interpretation = if model == UNSIGNED {
        "方向中立模型只比較最近到期與次期限的 Gamma 集中度，不判斷到期後壓波或放波。"
    } else if current != after {
        "若其他期限與現價不變，移除最近到期後模型 Gamma regime 會改變；OPEX 前後需重新計算。"
    } else if or_num(&front["gross_gamma_share"], 0.0) >= 0.5 {
        "最近到期占過半總絕對 Gamma；即使 regime 不變，到期也可能明顯降低模型避險敏感度。"
    } else {
        "最近到期不是總 Gamma 的絕對主導來源；單靠其到期較不容易改變整體模型結構。"
    };
    json!({
        "status": "available",
        "analysis_scope": "current_snapshot_static_rolloff_sensitivity",
        "stage": stage,
        "front_expiration": front["expiration"],
        "front_days_to_expiry": front["days_to_expiry"],
        "front_net_gex_usd_per_pct": round(front_net, 0),
        "front_absolute_gex_usd_per_pct": round(front_abs, 0),
        "front_gross_gamma_share": front["gross_gamma_share"],
        "next_expiration": next_field("expiration"),
        "next_days_to_expiry": next_field("days_to_expiry"),
        "next_absolute_gex_usd_per_pct": round_opt(next_abs, 0),
        "next_gross_gamma_share": next_field("gross_gamma_share"),
        "next_to_front_absolute_ratio":
            round_opt(next_abs.filter(|_| front_abs > 0.0).map(|n| n / front_abs), 6),
        "front_absolute_gex_to_adv_20d_ratio": round_opt(adv.map(|a| front_abs / a), 6),
        "front_absolute_gex_to_order_book_depth_1pct_ratio":
            round_opt(depth.map(|d| front_abs / d), 6),
        "post_front_net_gex_usd_per_pct": round(post, 0),
        "post_front_net_gex_to_adv_20d_ratio": round_opt(adv.map(|a| post.abs() / a), 6),
        "liquidity_hedge_instrument": market["hedge_instrument"],
        "current_regime": current,
        "post_front_regime": after,
        "regime_changes_on_static_rolloff": current != after,
        "interpretation": interpretation,
        "limitations": [
            "移除最近到期是假設其他期限、IV、現價與持倉方向不變的靜態敏感度，不是到期後價格預測。",
            "次期限相對規模不是已觀測移倉；至少兩份快照同時出現近月縮減與次期限增加，才能標記候選期限遷移。",
        ],
    })
}

/// Price the whole normalized chain under one dealer-position model.
pub fn compute(
    normalized: &Value,
    params: &Value,
    requested: Option<&str>,
    calendar: &Calendar,
) -> Result<Value> {
    let market = text(&normalized["market"], "US_EQUITY");
    let conventions = &params["contract_multiplier"];
    let standard = num(&conventions[market])
        .or_else(|| num(&conventions["default"]))
        .ok_or("exposure_params.json has no contract multiplier")?;
    let spot = num(&normalized["underlying_price"]).ok_or("underlying_price must be numeric")?;
    let market_params = &normalized["market_params_used"];
    let rate = num(&market_params["risk_free_rate"]).unwrap_or(0.04);
    let black76 = market_params["pricing_model"] == "black_76";
    let as_of = stamp(text(&normalized["timestamp"], ""), Some("UTC"))?.to_utc();
    let requested = requested.unwrap_or_else(|| text(&params["dealer_position_model"], HEURISTIC));
    let model = canonical_model(requested);

    let mut contracts = Vec::new();
    let (mut missing_adjusted, mut missing_nonstandard) = (0, 0);
    for option in rows(&normalized["options"]) {
        let expiration = string(&option["expiration"]);
        let years = calendar.years(as_of, &expiration, &option["root"])?;
        let (iv, oi) = (
            or_num(&option["iv"], 0.0),
            or_num(&option["open_interest"], 0.0),
        );
        if years <= 0.0 || iv <= 0.0 || oi <= 0.0 {
            continue;
        }
        let adjusted = ["adjusted", "is_adjusted", "adjustment_id", "deliverable"]
            .iter()
            .any(|k| truthy(&option[*k]));
        let explicit = ["multiplier", "contract_multiplier", "contract_size"]
            .iter()
            .map(|k| &option[*k])
            .find(|v| !v.is_null());
        let multiplier = match explicit {
            None if adjusted => {
                missing_adjusted += 1;
                continue;
            }
            None => standard,
            Some(v) => {
                let value = num(v)
                    .or_else(|| v.as_str()?.trim().parse().ok())
                    .ok_or("contract multiplier must be numeric")?;
                if value <= 0.0 {
                    if adjusted {
                        missing_adjusted += 1;
                    } else {
                        missing_nonstandard += 1;
                    }
                    continue;
                }
                value
            }
        };
        let call = option["type"] == "call";
        let sign = match model {
            UNSIGNED => 1.0,
            HEURISTIC => {
                if call {
                    1.0
                } else {
                    -1.0
                }
            }
            SUPPLIED => num(&option["dealer_sign"])
                .filter(|s| s.abs() == 1.0)
                .ok_or("user_supplied_sign requires dealer_sign=-1 or 1 on every contract")?,
            _ => return Err(format!("unknown dealer_position_model: {model}")),
        };
        let terms = Terms {
            spot,
            strike: num(&option["strike"]).ok_or("option strike must be numeric")?,
            years,
            iv,
            rate: num(&option["risk_free_rate"]).unwrap_or(rate),
            dividend: num(&option["dividend_yield"]).unwrap_or(0.0),
            black76,
        };
        let mut contract = Contract {
            expiration,
            strike: option["strike"].clone(),
            call,
            oi,
            sign,
            multiplier,
            terms,
            gex: 0.0,
        };
        contract.gex = contract.gex_at(spot);
        contracts.push(contract);
    }
    let exclusions = json!({"exclusions": {
        "adjusted_contract_missing_multiplier": missing_adjusted,
        "nonstandard_contract_missing_multiplier": missing_nonstandard,
    }});
    if contracts.is_empty() {
        return Ok(json!({
            "total_gex_usd_per_pct": null,
            "gex_by_strike": [],
            "gex_top_strikes": [],
            "description": "無有效合約（IV/OI/到期日過濾後為空），無法計算曝險。",
            "coverage": {"contract_count": 0},
            "multiplier_diagnostics": exclusions,
        }));
    }

    // Per-strike aggregates: strike as supplied, GEX, OI, call OI, put OI.
    let mut strikes: IndexMap<F, (Value, [f64; 4])> = IndexMap::new();
    let (mut total, mut dex, mut gross) = (0.0, 0.0, 0.0);
    for c in &contracts {
        let row = &mut strikes
            .entry(F(c.k()))
            .or_insert_with(|| (c.strike.clone(), [0.0; 4]))
            .1;
        row[0] += c.gex;
        row[1] += c.oi;
        row[if c.call { 2 } else { 3 }] += c.oi;
        total += c.gex;
        gross += c.gex.abs();
        dex += c.terms.delta(c.call) * c.oi * c.multiplier * spot;
    }
    let share = |keep: &dyn Fn(&Contract) -> bool| {
        (gross != 0.0).then(|| {
            let kept: f64 = contracts
                .iter()
                .filter(|c| keep(c))
                .map(|c| c.gex.abs())
                .sum();
            round(kept / gross, 4)
        })
    };
    let near_years = 7.0 / 365.0;
    let local = json!({
        "basis": "share_of_gross_absolute_model_gex",
        "spot_band_1pct_share": share(&|c| (c.k() / spot - 1.0).abs() <= 0.01),
        "spot_band_2pct_share": share(&|c| (c.k() / spot - 1.0).abs() <= 0.02),
        "near_7d_share": share(&|c| c.terms.years <= near_years),
        "gross_absolute_gex_usd_per_pct": round(gross, 0),
    });
    let strike_row = |(strike, v): &(Value, [f64; 4])| {
        json!({"strike": strike, "gex_usd_per_pct": round(v[0], 0),
               "open_interest": round(v[1], 0), "call_open_interest": round(v[2], 0),
               "put_open_interest": round(v[3], 0)})
    };
    let mut ranked: Vec<(F, f64)> = strikes.iter().map(|(k, v)| (*k, v.1[0])).collect();
    sort_desc(&mut ranked, |r| r.1.abs());
    ranked.truncate(params["top_strikes"].as_u64().unwrap_or(15) as usize);
    ranked.sort_by_key(|r| r.0);
    let top_rows: Vec<Value> = ranked
        .iter()
        .map(|(k, _)| strike_row(&strikes[k]))
        .collect();
    let strike_count = strikes.len();
    strikes.sort_keys();
    let all_rows: Vec<Value> = strikes.values().map(strike_row).collect();
    let flip = gamma_flip(
        &contracts,
        spot,
        num(&params["flip_scan_range"]).unwrap_or(0.25),
        num(&params["flip_scan_step"]).unwrap_or(0.01),
    );

    let mut expirations: BTreeMap<&str, Vec<&Contract>> = BTreeMap::new();
    for c in &contracts {
        expirations.entry(&c.expiration).or_default().push(c);
    }
    let mut per_expiration = Vec::new();
    for (expiration, group) in &expirations {
        let (slope, slope_n) = skew_slope(group, spot);
        let sum = |f: &dyn Fn(&Contract) -> f64| group.iter().fold(0.0, |a, c| a + f(c));
        let call = sum(&|c| if c.call { c.gex } else { 0.0 });
        let put = sum(&|c| if c.call { 0.0 } else { c.gex });
        let years = group
            .iter()
            .map(|c| c.terms.years)
            .fold(f64::INFINITY, f64::min);
        per_expiration.push(json!({
            "expiration": expiration,
            "days_to_expiry": round(years * 365.0, 2),
            "max_pain": max_pain(group),
            "open_interest": round(sum(&|c| c.oi), 0),
            "call_gex_usd_per_pct": round(call, 0),
            "put_gex_usd_per_pct": round(put, 0),
            "net_gex_usd_per_pct": round(call + put, 0),
            "absolute_gex_usd_per_pct": round(sum(&|c| c.gex.abs()), 0),
            "dealer_vanna":
                round(sum(&|c| c.sign * c.terms.vanna() * c.oi * c.multiplier), 2),
            "dealer_charm_per_day":
                round(sum(&|c| c.sign * c.terms.charm(c.call) * c.oi * c.multiplier / 365.0), 4),
            "skew_slope": slope,
            "skew_slope_n": slope_n,
            "contract_count": group.len(),
        }));
    }
    let column = |k: &str| -> Vec<f64> {
        per_expiration
            .iter()
            .map(|r| num(&r[k]).unwrap_or(0.0))
            .collect()
    };
    let (nets, grosses) = (
        column("net_gex_usd_per_pct"),
        column("absolute_gex_usd_per_pct"),
    );
    let net_total: f64 = nets.iter().map(|x| x.abs()).sum();
    let gross_total: f64 = grosses.iter().sum();
    for (i, row) in per_expiration.iter_mut().enumerate() {
        row["net_gex_contribution"] = round_opt((net_total != 0.0).then(|| nets[i] / net_total), 6);
        row["gross_gamma_share"] =
            round_opt((gross_total != 0.0).then(|| grosses[i] / gross_total), 6);
    }

    let near = &per_expiration[0];
    let dealer_regime = regime(total, model);
    let (hedging, impact, tone) = match dealer_regime {
        "unavailable" => (
            "絕對 Gamma 模型沒有推定做市商持倉方向，無法判定追買追賣或逆勢對沖。",
            "僅能判讀 Gamma 集中度，不應由總量正號推論壓波或放波。",
            "絕對值",
        ),
        "long" => (
            "若持倉假設成立且 Dealer 動態進行 Delta 對沖，標的上漲時可能賣出標的或期貨，下跌時可能買入。",
            "當潛在避險敏感度相對市場流動性足夠大時，逆勢對沖才可能壓低實現波動，增加均值回歸與價格釘住機率。",
            "正",
        ),
        "short" => (
            "若持倉假設成立且 Dealer 動態進行 Delta 對沖，標的上漲時可能增加標的或期貨多頭避險，下跌時可能增加賣出避險。",
            "當潛在避險敏感度相對市場流動性足夠大時，順勢對沖才可能放大突破、實現波動與尾部行情。",
            "負",
        ),
        _ => (
            "模型中正負 Gamma 大致抵銷，來自 Gamma 的淨避險流量有限。",
            "單靠 Gamma 無法推定明確壓波或放波環境，需結合價格附近的局部 GEX 與 OI。",
            "中性",
        ),
    };
    let basis = match model {
        UNSIGNED => "全部 Gamma 絕對值",
        SUPPLIED => "逐合約 dealer_sign",
        _ => "Call long / Put short 啟發式持倉假設",
    };
    let mut parts = vec![format!(
        "在{basis}下，模型 Dealer Gamma 情境為{tone}（{} USD/1% 變動），{}",
        commas(total),
        impact.trim_end_matches('。')
    )];
    if let Some(flip) = flip {
        parts.push(format!(
            "情境模型的 gamma flip 約在 {}（現價{} {}）；若持倉與動態對沖假設成立，越過時潛在對沖方向可能反轉",
            commas(flip),
            if flip > spot { "上方" } else { "下方" },
            percent((flip / spot - 1.0).abs(), 1)
        ));
    }
    parts.push(format!(
        "最近到期日 {} 的 Max Pain 在 {}",
        string(&near["expiration"]),
        commas(num(&near["max_pain"]).unwrap_or(0.0))
    ));
    if let Some(slope) = num(&near["skew_slope"]) {
        parts.push(format!(
            "近月 skew slope {slope:+.3}，{}",
            if slope < 0.0 {
                "下行履約價 IV 更高（put skew，避險需求主導）"
            } else {
                "上行履約價 IV 更高（call skew，投機需求主導）"
            }
        ));
    }

    let liquidity = first(&[&normalized["market_liquidity"], &normalized["liquidity"]]);
    let depth_of = |k: &str| positive(&liquidity[k]);
    let adv = depth_of("average_daily_dollar_volume_20d");
    let depth = depth_of("order_book_depth_usd_1pct");
    let bid = depth_of("bid_depth_usd_down_1pct");
    let ask = depth_of("ask_depth_usd_up_1pct");
    let book = liquidity["order_book_status"] == "available";
    let ratio = |x: Option<f64>| round_opt(x.map(|x| round(total, 0).abs() / x), 6);
    let significance = json!({
        "status": if adv.is_some() || depth.is_some() { "available" } else { "data_required" },
        "gex_to_adv_20d_ratio": ratio(adv),
        "gex_to_order_book_depth_1pct_ratio": ratio(depth),
        "gex_to_bid_depth_down_1pct_ratio": ratio(bid.filter(|_| book)),
        "gex_to_ask_depth_up_1pct_ratio": ratio(ask.filter(|_| book)),
        "average_daily_dollar_volume_20d": adv,
        "order_book_depth_usd_1pct": depth,
        "bid_depth_usd_down_1pct": bid,
        "ask_depth_usd_up_1pct": ask,
        "ask_to_bid_depth_ratio": depth_of("ask_to_bid_depth_ratio"),
        "limiting_depth_side": bid.zip(ask).map(|(b, a)| {
            if b < a { "bid" } else if a < b { "ask" } else { "balanced" }
        }),
        "hedge_instrument": liquidity["hedge_instrument"],
        "hedge_instrument_kind": liquidity["hedge_instrument_kind"],
        "hedge_instrument_is_proxy": liquidity["hedge_instrument_is_proxy"],
        "liquidity_quote_currency": liquidity["quote_currency"],
        "usd_notional_basis": liquidity["usd_notional_basis"],
        "adv_metadata": liquidity["adv_metadata"],
        "order_book_status": liquidity["order_book_status"],
        "order_book_source": liquidity["order_book_source"],
        "order_book_captured_at": liquidity["order_book_captured_at"],
        "interpretation": "GEX 正負只描述條件式對沖方向；ADV 衡量日級容量，方向性簿深衡量當下追買或拋售可立即遇到的流動性。",
    });
    let mut title = dealer_regime.to_string();
    title[..1].make_ascii_uppercase();
    let (kind, confidence, assumption, label, assumptions) = match model {
        HEURISTIC => (
            "assumption_driven",
            "low",
            "所有有效 Call OI 視為 Dealer Long；所有有效 Put OI 視為 Dealer Short。",
            format!("{title} Gamma Scenario｜假設驅動"),
            "dealer long call / short put 啟發式假設",
        ),
        UNSIGNED => (
            "unsigned",
            "not_applicable",
            "全部 Gamma 只取絕對值，不推定 Dealer 方向。",
            "Gamma 絕對量｜方向不可判定".into(),
            "全部 gamma 以絕對值呈現，不推定 dealer 方向",
        ),
        _ => (
            "input_driven",
            "input_dependent",
            "Dealer 方向由每張合約的 dealer_sign 輸入提供；置信度取決於輸入來源。",
            format!("{title} Gamma Scenario｜輸入驅動"),
            "dealer 方向由逐合約 dealer_sign 提供",
        ),
    };
    let distance = |at: f64| flip.map(|f| (f / at - 1.0) * 100.0);
    let risk = dealer_gamma_risk(total, &local, &significance, distance(spot), model);
    let mut scenarios = Vec::new();
    for shock in [-0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03] {
        let at = spot * (1.0 + shock);
        let gex = total_at(&contracts, at);
        let mut sums = [0.0; 4];
        for c in &contracts {
            let size = (c.gamma_at(at) * c.oi * c.multiplier * at * at * 0.01).abs();
            let gap = (c.k() / at - 1.0).abs();
            sums[0] += size;
            sums[1] += if gap <= 0.01 { size } else { 0.0 };
            sums[2] += if gap <= 0.02 { size } else { 0.0 };
            sums[3] += if c.terms.years <= near_years {
                size
            } else {
                0.0
            };
        }
        let part = |i: usize| (sums[0] != 0.0).then(|| sums[i] / sums[0]);
        let mut scaled = significance.clone();
        scaled["gex_to_adv_20d_ratio"] = json!(adv.map(|a| gex.abs() / a));
        scaled["gex_to_order_book_depth_1pct_ratio"] = json!(depth.map(|d| gex.abs() / d));
        let shares = json!({"spot_band_1pct_share": part(1), "spot_band_2pct_share": part(2),
                            "near_7d_share": part(3)});
        scenarios.push(json!({
            "scenario_pct": shock * 100.0, "spot": at,
            "total_gex_usd_per_pct": round(gex, 0),
            "dealer_gamma_regime": regime(gex, model),
            "estimated_hedge_demand_usd": round(-gex * shock * 100.0, 0),
            "dealer_gamma_risk": dealer_gamma_risk(gex, &shares, &scaled, distance(at), model),
        }));
    }
    let open_interest = round(contracts.iter().map(|c| c.oi).sum(), 0);
    let rolloff = opex_rolloff(&per_expiration, total, model, &significance);
    Ok(json!({
        "total_gex_usd_per_pct": round(total, 0),
        "total_open_interest": open_interest,
        "gamma_flip_level": flip,
        "dex_total_usd": round(dex, 0),
        "gex_by_strike": all_rows,
        "gex_top_strikes": top_rows,
        "per_expiration": per_expiration,
        "opex_rolloff": rolloff,
        "dealer_position_model": model,
        "dealer_position_model_requested": requested,
        "dealer_gamma_regime": dealer_regime,
        "dealer_gamma_scenario": {
            "kind": kind, "confidence": confidence, "observed_dealer_inventory": false,
            "position_assumption": assumption, "label": label,
        },
        "coverage": {
            "open_interest": open_interest,
            "contract_count": contracts.len(),
            "strike_count": strike_count,
            "expiration_count": expirations.len(),
        },
        "multiplier_diagnostics": exclusions,
        "local_gamma": local,
        "market_significance": significance,
        "dealer_gamma_risk": risk,
        "gex_scenario_curve": scenarios,
        "dealer_behavior": {
            "hedging_behavior": hedging,
            "market_impact": impact,
            "interpretation_limit": "這是依選定 dealer position model 產生的條件式情境，不是已觀測的做市商庫存、實際對沖交易量或市場 regime 識別。",
        },
        "assumptions": format!("{assumptions}；greeks 由本模組解析公式現算（單位一致性優先於交易所原生值）"),
        "description": format!("{}。", parts.join("；")),
    }))
}

fn gex_of(row: &Value) -> f64 {
    or_num(&row["gex_usd_per_pct"], 0.0)
}

fn model_confidence(flips: &[f64], spot: f64) -> Value {
    if flips.len() < 2 {
        return json!({"state": "INSUFFICIENT_MODELS", "confidence": "LOW", "dispersion_pct": null});
    }
    let high = flips.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let low = flips.iter().copied().fold(f64::INFINITY, f64::min);
    let dispersion = (high - low) / spot * 100.0;
    let unstable = dispersion > 5.0;
    json!({
        "state": if unstable { "GAMMA_REGIME_UNSTABLE" } else { "MODEL_AGREEMENT" },
        "confidence": if unstable { "LOW" } else { "MEDIUM" },
        "dispersion_pct": dispersion,
    })
}

fn wall_zones(formal: &[Value]) -> Vec<Value> {
    let mut positive: Vec<(f64, f64)> = formal
        .iter()
        .filter(|r| gex_of(r) > 0.0)
        .map(|r| (num(&r["strike"]).unwrap_or(0.0), gex_of(r)))
        .collect();
    positive.sort_by(|a, b| a.0.total_cmp(&b.0));
    if positive.len() < 2 {
        return Vec::new();
    }
    let peak = positive.iter().map(|p| p.1).fold(0.0, f64::max);
    let mut spacings: Vec<f64> = positive.windows(2).map(|w| w[1].0 - w[0].0).collect();
    spacings.sort_by(f64::total_cmp);
    let adjacency = spacings[spacings.len() / 2] * 1.5;
    let mut clusters: Vec<Vec<(f64, f64)>> = Vec::new();
    for point in positive.into_iter().filter(|p| p.1 >= peak * 0.5) {
        match clusters.last_mut() {
            Some(c) if point.0 - c[c.len() - 1].0 <= adjacency => c.push(point),
            _ => clusters.push(vec![point]),
        }
    }
    clusters
        .iter()
        .filter(|c| c.len() >= 2)
        .map(|c| {
            json!({"low": c[0].0, "high": c[c.len() - 1].0,
                   "peak": max_first(c, |p| p.1).map(|p| p.0), "strike_count": c.len()})
        })
        .collect()
}

/// OI and chain-volume positioning for a snapshot without a trade tape.
pub fn positioning(
    snapshot: &Value,
    exposure: &Value,
    models: &IndexMap<String, Value>,
    calendar: &Calendar,
) -> Result<Value> {
    let spot = num(&snapshot["spot"]).ok_or("snapshot spot must be numeric")?;
    let as_of = stamp(text(&snapshot["as_of"], ""), Some("UTC"))?.to_utc();
    let params = &snapshot["market_params_used"];
    let rate = num(&params["risk_free_rate"]).unwrap_or(0.04);
    let mut oi: [IndexMap<F, f64>; 2] = Default::default();
    let mut volume: IndexMap<F, f64> = IndexMap::new();
    for row in rows(&snapshot["contracts"]) {
        let strike = num(&row["strike"]).unwrap_or(0.0);
        let held = or_num(&row["open_interest"], 0.0);
        if held > 0.0 {
            *oi[usize::from(row["type"] != "call")]
                .entry(F(strike))
                .or_default() += held;
        }
        let terms = Terms {
            spot,
            strike,
            years: calendar.years(as_of, text(&row["expiration"], ""), &Value::Null)?,
            iv: or_num(&row["iv"], 0.0),
            rate: num(&row["risk_free_rate"]).unwrap_or(rate),
            dividend: num(&row["dividend_yield"]).unwrap_or(0.0),
            black76: params["pricing_model"] == "black_76",
        };
        if let Some(multiplier) = num(&row["multiplier"]) {
            let traded = or_num(&row["volume"], 0.0);
            *volume.entry(F(strike)).or_default() +=
                terms.gamma() * traded * multiplier * spot * spot * 0.01;
        }
    }
    let formal = rows(&exposure["gex_by_strike"]);
    let strike_of = |r: &Value| num(&r["strike"]).unwrap_or(0.0);
    let all: IndexSet<F> = oi
        .iter()
        .flat_map(|m| m.keys().copied())
        .chain(formal.iter().map(|r| F(strike_of(r))))
        .collect();
    let mut all: Vec<F> = all.into_iter().collect();
    all.sort();
    let wall = |above: bool| {
        let side = formal.iter().filter(|r| {
            gex_of(r) > 0.0
                && if above {
                    strike_of(r) > spot
                } else {
                    strike_of(r) < spot
                }
        });
        max_first(side, |r| gex_of(r)).map_or(Value::Null, |r| r["strike"].clone())
    };
    let (call_wall, put_wall) = (wall(true), wall(false));
    let magnet =
        max_first(formal, |r| gex_of(r).abs()).map_or(Value::Null, |r| r["strike"].clone());
    let zones: Vec<Value> = all
        .iter()
        .filter_map(|strike| {
            let labels: Vec<&str> = [
                (&call_wall, "CALL_GEX_WALL"),
                (&put_wall, "PUT_GEX_WALL"),
                (&magnet, "GAMMA_MAGNET"),
            ]
            .iter()
            .filter(|(v, _)| num(v) == Some(strike.0))
            .map(|(_, label)| *label)
            .collect();
            (!labels.is_empty()).then(|| {
                json!({"strike": strike.0, "distance_pct": (strike.0 / spot - 1.0) * 100.0,
                       "labels": labels})
            })
        })
        .collect();
    let strike_rows = |items: &[(F, f64)]| -> Vec<Value> {
        items
            .iter()
            .map(|(k, v)| json!({"strike": k.0, "value": round(*v, 2)}))
            .collect()
    };
    let mut activity: Vec<(F, f64)> = volume.into_iter().collect();
    let mut ranked = activity.clone();
    activity.sort_by_key(|r| r.0);
    sort_desc(&mut ranked, |r| r.1.abs());
    ranked.truncate(15);
    let concentration = |side: &IndexMap<F, f64>| max_first(side, |r| *r.1).map(|r| r.0.0);
    let flips: Vec<f64> = models
        .values()
        .filter_map(|m| num(&m["gamma_flip_level"]))
        .collect();
    let summaries: serde_json::Map<String, Value> = models
        .iter()
        .map(|(name, m)| {
            let row = json!({"gamma_flip_level": m["gamma_flip_level"],
                             "dealer_gamma_regime": m["dealer_gamma_regime"],
                             "total_gex_usd_per_pct": m["total_gex_usd_per_pct"]});
            (name.clone(), row)
        })
        .collect();
    Ok(json!({
        "oi_gex": {
            "total_usd_per_pct": exposure["total_gex_usd_per_pct"],
            "by_strike": formal,
            "dealer_position_model": exposure["dealer_position_model"],
            "dealer_gamma_regime": exposure["dealer_gamma_regime"],
        },
        "volume_gex": {
            "status": "PROVIDER_REQUIRED",
            "coverage": null,
            "definition": "unsigned traded-contract gamma activity; not dealer inventory",
            "by_strike": strike_rows(&activity),
            "top_display": strike_rows(&ranked),
            "source": "CHAIN_VOLUME_COMPATIBILITY_DIAGNOSTIC",
        },
        "taker_gamma_flow": {
            "status": "UNAVAILABLE",
            "coverage": null,
            "definition": "classified taker buy positive / sell negative gamma flow; not open interest",
            "by_strike": [], "top_display": [],
        },
        "dealer_directionalized_gex": {
            "status": "UNAVAILABLE",
            "coverage": null,
            "eligible_trade_count": 0,
            "classified_directional_trade_count": 0,
            "definition": "inferred dealer-side gamma flow; opposite the classified taker sign and not observed inventory",
            "by_strike": [], "top_display": [],
            "perspective": "DEALER",
            "confidence_type": "MODEL_INFERENCE",
        },
        "directionalized_volume_gex": {
            "definition": "DEPRECATED alias of dealer_directionalized_gex",
            "by_strike": [], "top_display": [],
        },
        "walls_and_magnets": {
            "call_wall": call_wall,
            "put_wall": put_wall,
            "call_wall_method": "NET_GEX_BY_STRIKE",
            "put_wall_method": "NET_GEX_BY_STRIKE",
            "legacy_oi_wall_labels": {"status": "DEPRECATED", "semantics": "GEX_NOT_RAW_OI"},
            "gamma_magnet": magnet,
            "zones": zones,
            "clustered_zones": wall_zones(formal),
            "oi_concentration_call": concentration(&oi[0]),
            "oi_concentration_put": concentration(&oi[1]),
            "formal_calculation_strike_count": all.len(),
            "display_count": 15,
            "display_count_affects_formal_calculation": false,
        },
        "sensitivity": {
            "gamma_flip_level": exposure["gamma_flip_level"],
            "spot_scenario_curve": rows(&exposure["gex_scenario_curve"]),
            "opex_rolloff": exposure["opex_rolloff"],
            "models": summaries,
            "model_confidence": model_confidence(&flips, spot),
        },
        "interpretation_limit": "Walls, magnets and signed GEX are model outputs, not observed support/resistance or dealer inventory.",
    }))
}
