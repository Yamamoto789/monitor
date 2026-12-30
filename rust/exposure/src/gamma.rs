//! Only the exposure fields returned by monitor_api.spx.analyze_csv are built.
//! Manual CSV has no dividend yield, per-contract multiplier or liquidity feed.
use crate::{
    Exposure, Market, Result,
    export::{Contract, Snapshot},
    rounded,
};
use serde_json::{Value, json};
use std::{collections::HashSet, f64::consts::TAU};

const HEURISTIC: &str = "heuristic_dealer_long_call_short_put";
const UNSIGNED: &str = "unsigned_absolute_gamma";

#[derive(Clone, Copy, PartialEq)]
pub enum Model {
    Heuristic,
    Unsigned,
}

impl Model {
    pub fn select(params: &Exposure, requested: Option<&str>) -> Result<Self> {
        let choice = match requested.filter(|s| !s.is_empty()) {
            Some(name)
                if name == "user_supplied_sign"
                    || !params.dealer_position_models.iter().any(|s| s == name) =>
            {
                return Err(
                    "CSV does not supply dealer positions. Select a supported scenario.".into(),
                );
            }
            Some(name) => name,
            None => &params.dealer_position_model,
        };
        match choice {
            HEURISTIC | "heuristic_dealer_short_options" => Ok(Self::Heuristic),
            UNSIGNED => Ok(Self::Unsigned),
            "user_supplied_sign" => {
                Err("user_supplied_sign requires dealer_sign=-1 or 1 on every contract".into())
            }
            _ => Err(format!("unknown dealer_position_model: {choice}")),
        }
    }

    fn regime(self, value: f64) -> &'static str {
        if self == Self::Unsigned {
            "unavailable"
        } else if value > 0.0 {
            "long"
        } else if value < 0.0 {
            "short"
        } else {
            "neutral"
        }
    }
}

pub fn gamma(s: f64, k: f64, t: f64, iv: f64, rate: f64, black76: bool) -> f64 {
    if t <= 0.0 || iv <= 0.0 || s <= 0.0 || k <= 0.0 {
        return 0.0;
    }
    let (drift, discount) = if black76 {
        (0.0, (-rate * t).exp())
    } else {
        (rate, 1.0)
    };
    let d1 = ((s / k).ln() + (drift + 0.5 * iv * iv) * t) / (iv * t.sqrt());
    let phi = (-0.5 * d1 * d1).exp() / TAU.sqrt();
    discount * phi / (s * iv * t.sqrt())
}

struct Portfolio<'a> {
    contracts: Vec<&'a Contract>,
    model: Model,
    multiplier: f64,
    rate: f64,
    black76: bool,
}

#[derive(Default)]
struct AtSpot {
    total: f64,
    gross: f64,
    local: [f64; 3],
}

impl AtSpot {
    fn concentration(&self, round_shares: bool) -> Option<f64> {
        if self.gross == 0.0 {
            return None;
        }
        Some(
            self.local
                .iter()
                .map(|n| {
                    let share = n / self.gross;
                    if round_shares {
                        rounded(share, 4)
                    } else {
                        share
                    }
                })
                .sum::<f64>()
                / 3.0,
        )
    }
}

impl Portfolio<'_> {
    fn at(&self, spot: f64, include_local: bool) -> Result<AtSpot> {
        let mut result = AtSpot::default();
        for c in &self.contracts {
            let gamma = gamma(spot, c.strike, c.years, c.iv, self.rate, self.black76);
            let magnitude = gamma * c.oi * self.multiplier * spot * spot * 0.01;
            result.total += if c.call || self.model == Model::Unsigned {
                magnitude
            } else {
                -magnitude
            };
            if include_local {
                result.gross += magnitude;
                let distance = (c.strike / spot - 1.0).abs();
                if distance <= 0.01 {
                    result.local[0] += magnitude;
                }
                if distance <= 0.02 {
                    result.local[1] += magnitude;
                }
                if c.years <= 7.0 / 365.0 {
                    result.local[2] += magnitude;
                }
            }
        }
        if !spot.is_finite() || !result.total.is_finite() || !result.gross.is_finite() {
            return Err("Non-finite SPX exposure".into());
        }
        Ok(result)
    }

    fn flip(&self, spot: f64, params: &Exposure) -> Result<Option<f64>> {
        let step = params.flip_scan_step;
        let steps = params.flip_scan_range / step;
        if step <= 0.0 || !(0.0..=10_000.0).contains(&steps) {
            return Err("Invalid flip scan parameters".into());
        }
        let n = steps as i32;
        let mut previous: Option<(f64, f64)> = None;
        for i in -n..=n {
            let level = spot * (1.0 + f64::from(i) * step);
            let total = self.at(level, false)?.total;
            if let Some((l1, g1)) = previous {
                if g1 == 0.0 {
                    return Ok(Some(rounded(l1, 2)));
                }
                if g1 * total < 0.0 {
                    let level = l1 + (level - l1) * (-g1) / (total - g1);
                    return Ok(Some(rounded(level, 2)));
                }
            }
            previous = Some((level, total));
        }
        Ok(None)
    }
}

// Without liquidity, the risk model cannot produce a liquidity-adjusted index
// or amplification score. Preserve nulls and the methodology in every scenario.
fn risk(model: Model, at: &AtSpot, spot: f64, flip: Option<f64>, round_shares: bool) -> Value {
    json!({
        "sign":model.regime(at.total), "magnitude_usd_per_pct":at.total.abs(),
        "local_gamma_concentration":at.concentration(round_shares),
        "liquidity_ratio":null, "liquidity_significance":null,
        "gamma_flip_distance_pct":flip.map(|f|(f/spot-1.0)*100.0),
        "dealer_sign_confidence":(model==Model::Heuristic).then_some(0.35),
        "signed_liquidity_adjusted_index_usd":null, "amplification_risk_score":null,
        "historical_percentile":null, "model_calibration":"UNAVAILABLE_NOT_BACKTESTED",
        "formula":"sign × magnitude × liquidity significance × dealer sign confidence",
        "methodology":{
            "formulae":[
                {"id":"liquidity_ratio","expression":"LiquidityRatio = max(GEX/ADV20, GEX/OrderBookDepth+/-1%, GEX/BidDepthDown1%)","units":"ratio"},
                {"id":"liquidity_significance","expression":"LiquiditySignificance = 1 - exp(-10 * LiquidityRatio)","units":"0-1"},
                {"id":"local_concentration","expression":"LocalConcentration = mean(SpotBand1%Share, SpotBand2%Share, Near7DShare)","units":"0-1"},
                {"id":"flip_proximity","expression":"FlipProximity = exp(-abs(GammaFlipDistancePct) / 3)","units":"0-1"},
                {"id":"magnitude_liquidity_score","expression":"MagnitudeLiquidityScore = 100 * [0.60 * LiquiditySignificance + 0.25 * LocalConcentration + 0.15 * FlipProximity]","units":"0-100"},
                {"id":"amplification_risk","expression":"AmplificationRisk = MagnitudeLiquidityScore * DealerSignConfidence when short gamma; 0 when long gamma","units":"0-100"}
            ],
            "sign_confidence":{"heuristic_model":0.35,"user_supplied_sign":0.70,"unsigned":null},
            "calibration_status":"UNAVAILABLE_NOT_BACKTESTED"
        }
    })
}

pub fn compute(
    snapshot: &Snapshot,
    model: Model,
    params: &Exposure,
    market: &Market,
) -> Result<Value> {
    let portfolio = Portfolio {
        contracts: snapshot.contracts.iter().filter(|c| c.oi > 0.0).collect(),
        model,
        multiplier: params.multiplier()?,
        rate: market.risk_free_rate,
        black76: market.pricing_model == "black_76",
    };
    let contracts = &portfolio.contracts;
    if contracts.is_empty() {
        return Err("沒有具備有效買賣價、IV 和正未平倉量的合約。".into());
    }
    let spot = snapshot.spot;
    let base = portfolio.at(spot, true)?;
    let flip = portfolio.flip(spot, params)?;
    let mut scenarios = Vec::with_capacity(7);
    for shock in [-0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03] {
        let level = spot * (1.0 + shock);
        let at = portfolio.at(level, true)?;
        scenarios.push(json!({
            "scenario_pct":if shock==0.0 {json!(0)} else {json!(shock*100.0)},
            "spot":level,"total_gex_usd_per_pct":at.total.round_ties_even(),
            "dealer_gamma_regime":model.regime(at.total),
            "estimated_hedge_demand_usd":(-at.total*shock*100.0).round_ties_even(),
            "dealer_gamma_risk":risk(model,&at,level,flip,false)
        }));
    }
    let interest = contracts.iter().map(|c| c.oi).sum::<f64>();
    if !interest.is_finite() {
        return Err("Non-finite SPX open interest".into());
    }
    // Python's round(int, 0) remains an integer.
    let oi = if interest < u64::MAX as f64 {
        json!(interest as u64)
    } else {
        json!(interest)
    };
    Ok(json!({
        "dealer_position_model":if model==Model::Unsigned {UNSIGNED} else {HEURISTIC},
        "total_gex_usd_per_pct":base.total.round_ties_even(),
        "dealer_gamma_risk":risk(model,&base,spot,flip,true),
        "gex_scenario_curve":scenarios,
        "coverage":{
            "open_interest":oi, "contract_count":contracts.len(),
            "strike_count":contracts.iter().map(|c| c.strike.to_bits()).collect::<HashSet<_>>().len(),
            "expiration_count":contracts.iter().map(|c| c.expiry).collect::<HashSet<_>>().len(),
        }
    }))
}
