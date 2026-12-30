//! Contract selection, sizing and expiry scenarios for the user's selected playbook.
use crate::Query;
use monitor_analytics::{
    calendar::{Calendar, stamp},
    py::{norm_cdf, round, rows, text, truthy},
};
use serde_json::{Value as V, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

type Result<T> = std::result::Result<T, String>;
fn n(v: &V) -> f64 {
    v.as_f64().unwrap_or(0.)
}
fn range(v: &V, x: f64) -> bool {
    n(&v[0]) <= x && x <= n(&v[1])
}

#[derive(Clone)]
struct Candidate<'a> {
    option: &'a V,
    dte: f64,
    delta: f64,
    bid: f64,
    ask: f64,
    spread: f64,
    score: f64,
}
struct Selection<'a> {
    opts: &'a [V],
    days: BTreeMap<&'a str, f64>,
    book: &'a V,
    selector: &'a V,
    target: f64,
}
impl<'a> Selection<'a> {
    fn score(
        &self,
        o: &'a V,
        kind: &str,
        prefix: &str,
    ) -> std::result::Result<Candidate<'a>, &'static str> {
        if o["type"] != kind {
            return Err("wrong_option_type");
        }
        let dte = *self
            .days
            .get(text(&o["expiration"], ""))
            .ok_or("invalid_expiration")?;
        let bounds = &self.book["dte_range"];
        if !range(bounds, dte) {
            return Err("dte_out_of_range");
        }
        let delta = o["greeks"]["delta"].as_f64().ok_or("missing_delta")?;
        let target = n(&self.book[format!("{prefix}target_abs_delta")]);
        let deltas = &self.book[format!("{prefix}delta_range")];
        if !range(deltas, delta.abs()) {
            return Err("delta_out_of_range");
        }
        let (bid, ask) = (n(&o["bid"]), n(&o["ask"]));
        if bid <= 0. || ask < bid {
            return Err("invalid_two_sided_quote");
        }
        let spread = (ask - bid) / ((bid + ask) / 2.);
        let limit = n(&self.selector["max_spread_to_mid"]);
        if spread > limit {
            return Err("spread_too_wide");
        }
        if n(&o["volume"]) < n(&self.selector["min_volume"]) {
            return Err("volume_too_low");
        }
        if n(&o["open_interest"]) < n(&self.selector["min_open_interest"]) {
            return Err("open_interest_too_low");
        }
        let weights = &self.selector["weights"];
        let d_scale = (self.target - n(&bounds[0]))
            .max(n(&bounds[1]) - self.target)
            .max(1.);
        let delta_scale = (target - n(&deltas[0]))
            .max(n(&deltas[1]) - target)
            .max(0.01);
        let score = n(&weights["dte"]) * (dte - self.target).abs() / d_scale
            + n(&weights["delta"]) * (delta.abs() - target).abs() / delta_scale
            + n(&weights["spread"]) * spread / limit;
        Ok(Candidate {
            option: o,
            dte: round(dte, 6),
            delta,
            bid,
            ask,
            spread,
            score: round(score, 8),
        })
    }

    fn side(&self, kind: &str, prefix: &str, expiry: Option<&str>) -> (Option<Candidate<'a>>, V) {
        let mut rejected = BTreeMap::new();
        let mut candidates = Vec::new();
        for o in self
            .opts
            .iter()
            .filter(|o| expiry.is_none_or(|x| o["expiration"] == x))
        {
            match self.score(o, kind, prefix) {
                Ok(row) => candidates.push(row),
                Err(reason) => *rejected.entry(reason).or_insert(0) += 1,
            }
        }
        let count = candidates.len();
        let best = candidates.into_iter().min_by(|a, b| {
            a.score
                .total_cmp(&b.score)
                .then_with(|| a.spread.total_cmp(&b.spread))
                .then_with(|| {
                    n(&b.option["open_interest"]).total_cmp(&n(&a.option["open_interest"]))
                })
        });
        (
            best,
            json!({"eligible_contracts":count,"rejected_contracts":rejected}),
        )
    }
    fn select(&self, name: &str) -> (Vec<(Candidate<'a>, f64)>, V) {
        if name != "bullish_risk_reversal" {
            let (candidate, audit) =
                self.side(if name == "long_call" { "call" } else { "put" }, "", None);
            return (candidate.into_iter().map(|x| (x, 1.)).collect(), audit);
        }
        let mut pairs = Vec::new();
        let mut missing = 0;
        for (expiry, dte) in &self.days {
            if !range(&self.book["dte_range"], *dte) {
                continue;
            }
            match (
                self.side("call", "call_", Some(expiry)).0,
                self.side("put", "put_", Some(expiry)).0,
            ) {
                (Some(c), Some(p)) => pairs.push((
                    c.score + p.score,
                    (round(*dte, 6) - self.target).abs(),
                    c,
                    p,
                )),
                _ => missing += 1,
            }
        }
        let audit = json!({"eligible_pairs":pairs.len(),"rejected_expirations":if missing==0{json!({})}else{json!({"expiration_missing_eligible_pair":missing})}});
        let best = pairs
            .into_iter()
            .min_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.total_cmp(&b.1)));
        (
            best.map_or_else(Vec::new, |(_, _, c, p)| vec![(c, 1.), (p, -1.)]),
            audit,
        )
    }
}

fn gate(q: &V, policy: &V) -> V {
    if !truthy(q) {
        return json!({"status":"not_provided","blocked":false,"reasons":[]});
    }
    let mut reasons = Vec::new();
    let statuses = policy
        .get("block_statuses")
        .cloned()
        .unwrap_or_else(|| json!(["unavailable", "degraded"]));
    if rows(&statuses).contains(&q["status"]) {
        reasons.push(format!("data_quality.status={}", text(&q["status"], "")))
    }
    for (flag, test, message) in [
        (
            "block_if_stale",
            q["stale"] == true,
            "quote timestamp is stale",
        ),
        (
            "block_if_future_timestamp",
            n(&q["future_timestamp_seconds"]) > 0.,
            "quote timestamp is in the future",
        ),
        (
            "block_if_invalid_quotes",
            n(&q["invalid_bid_ask_ratio"]) > 0.,
            "invalid or crossed quotes are present",
        ),
    ] {
        if policy[flag].as_bool().unwrap_or(true) && test {
            reasons.push(message.to_owned())
        }
    }
    json!({"status":if reasons.is_empty(){"pass"}else{"blocked"},"blocked":!reasons.is_empty(),"reasons":reasons,"data_quality_status":q["status"],"warnings":rows(&q["warnings"])})
}

struct Leg<'a> {
    c: Candidate<'a>,
    side: f64,
    mult: f64,
    source: String,
    premium: f64,
}
impl Leg<'_> {
    fn execution(&self) -> f64 {
        if self.side > 0. {
            self.c.ask
        } else {
            self.c.bid
        }
    }
    fn strike(&self) -> f64 {
        n(&self.c.option["strike"])
    }
    fn public(&self, symbol: &str, qty: i64) -> V {
        let c = &self.c;
        let o = c.option;
        json!({"action":if self.side>0.{"buy"}else{"sell"},"contract":contract_id(symbol,o),"expiration":o["expiration"],"dte":c.dte,"type":o["type"],"strike":o["strike"],"delta":round(c.delta,6),"iv":o["iv"],"quantity":qty,"contract_multiplier":self.mult,"contract_multiplier_source":self.source,"execution_price":self.execution(),"bid":c.bid,"ask":c.ask,"spread_to_mid":round(c.spread,6),"volume":o["volume"],"open_interest":o["open_interest"],"selection_score":c.score,"premium_cash_flow":round(-self.premium*qty as f64,2)})
    }
}

fn contract_id(symbol: &str, o: &V) -> String {
    let x = n(&o["strike"]);
    let label = if x.fract() == 0. {
        format!("{x:.0}")
    } else {
        let scientific = format!("{x:.5e}");
        let (digits, exp) = scientific.split_once('e').unwrap();
        let exp: i32 = exp.parse().unwrap();
        if !(-4..6).contains(&exp) {
            format!(
                "{}e{exp:+03}",
                digits.trim_end_matches('0').trim_end_matches('.')
            )
        } else {
            let v = format!("{x:.p$}", p = (5 - exp) as usize);
            if v.contains('.') {
                v.trim_end_matches('0').trim_end_matches('.').to_owned()
            } else {
                v
            }
        }
    };
    format!(
        "{symbol}-{}-{label}-{}",
        text(&o["expiration"], ""),
        if o["type"] == "call" { 'C' } else { 'P' }
    )
}

fn greeks(legs: &[Leg], spot: f64, units: f64, qty: f64, params: &V) -> V {
    let black = params["pricing_model"] == "black_76";
    let mut totals = [units, 0., 0., 0.];
    for leg in legs {
        let o = leg.c.option;
        let k = leg.strike();
        let t = (leg.c.dte / 365.).max(1. / 365. / 24.);
        let sigma = n(&o["iv"]).max(1e-9);
        let rate = o["risk_free_rate"]
            .as_f64()
            .unwrap_or(n(&params["risk_free_rate"]));
        let q = n(&o["dividend_yield"]);
        let d1 = ((spot / k).ln()
            + ((if black { 0. } else { rate - q }) + 0.5 * sigma * sigma) * t)
            / (sigma * t.sqrt());
        let d2 = d1 - sigma * t.sqrt();
        let (p1, p2) = (norm_cdf(d1), norm_cdf(d2));
        let discount = (-rate * t).exp();
        let div = if black { discount } else { (-q * t).exp() };
        let density = (-0.5 * d1 * d1).exp() / (2. * std::f64::consts::PI).sqrt();
        let call = o["type"] == "call";
        let delta = if call { div * p1 } else { div * p1 - div };
        let gamma = div * density / (spot * sigma * t.sqrt());
        let vega = div * spot * density * t.sqrt() * 0.01;
        let diffusion = div * (-spot * density * sigma / (2. * t.sqrt()));
        let theta = if black {
            let price = discount
                * if call {
                    spot * p1 - k * p2
                } else {
                    k * (1. - p2) - spot * (1. - p1)
                };
            rate * price + diffusion
        } else if call {
            diffusion - rate * k * discount * p2 + q * spot * div * p1
        } else {
            diffusion + rate * k * discount * (1. - p2) - q * spot * div * (1. - p1)
        };
        for (tot, v) in totals.iter_mut().zip([delta, gamma, vega, theta / 365.]) {
            *tot += v * (leg.side * qty * leg.mult)
        }
    }
    json!({"delta_underlying_units":round(totals[0],6),"gamma_delta_change_per_price_unit":round(totals[1],8),"vega_currency_per_1pct_iv":round(totals[2],6),"theta_currency_per_day":round(totals[3],6),"method":if black{"analytic_black_76"}else{"analytic_black_scholes_merton"},"unit_note":"Greeks 以統一解析模型重算；未混用交易所可能採不同單位的原生 Gamma/Vega/Theta。"})
}

fn scenarios(legs: &[Leg], spot: f64, units: f64, qty: f64, returns: &V) -> Vec<V> {
    rows(returns).iter().map(|raw|{
        let r=n(raw);
        let terminal=(spot*(1.+r)).max(0.);
        let mut pnl=units*(terminal-spot);
        for l in legs{
            let diff=terminal-l.strike();
            let intrinsic=(if l.c.option["type"]=="call"{diff}else{-diff}).max(0.);
            pnl+=l.side*intrinsic*qty*l.mult-l.premium*qty;
        }
        json!({"underlying_return":round(r,4),"terminal_price":round(terminal,6),"pnl_at_expiry":round(pnl,2)})
    }).collect()
}

fn volatility(name: &str, regime: &V, vix: &V) -> V {
    let mut cautions = vec![];
    if regime == "high" && name != "bullish_risk_reversal" {
        cautions.push("高 IV 會提高買方權利金與 Vega 回落風險，需比較替代結構或縮小部位。")
    }
    if !vix.is_null() {
        cautions.push("VIX 僅描述波動率定價環境，不作為本策略的方向訊號。")
    }
    json!({"volatility_regime":regime,"vix":vix,"directional_signal_from_volatility":false,"status":if cautions.is_empty(){"pass"}else{"review"},"cautions":cautions})
}

struct Sizing {
    capital: f64,
    units: f64,
    requested: Option<i64>,
    target: Option<i64>,
}
fn sizing(query: &Query) -> Result<Sizing> {
    let name = query.get("playbook").map(String::as_str).unwrap_or("");
    if !matches!(
        name,
        "long_call" | "protective_put" | "bullish_risk_reversal"
    ) {
        return Err(format!("unsupported playbook: {name}"));
    }
    let capital = query
        .get("capital")
        .ok_or("--playbook 必須同時提供 --capital")?
        .trim()
        .parse::<f64>()
        .map_err(|_| "invalid capital")?;
    if !capital.is_finite() || capital <= 0. {
        return Err("capital must be positive".into());
    }
    let units = query
        .get("underlying_units")
        .map(|s| s.trim().parse::<f64>())
        .transpose()
        .map_err(|_| "invalid underlying_units")?
        .unwrap_or(0.);
    if !units.is_finite() || units < 0. {
        return Err("underlying_units cannot be negative".into());
    }
    let requested = query
        .get("quantity")
        .map(|s| s.trim().parse::<i64>())
        .transpose()
        .map_err(|_| "quantity must be a positive integer")?;
    if requested.is_some_and(|v| v < 1) {
        return Err("quantity must be a positive integer".into());
    }
    let target = query
        .get("target_dte")
        .map(|s| s.trim().parse::<i64>())
        .transpose()
        .map_err(|_| "invalid target_dte")?;
    Ok(Sizing {
        capital,
        units,
        requested,
        target,
    })
}
pub fn validate(query: &Query) -> Result<()> {
    sizing(query).map(|_| ())
}
pub fn plan(root: &Path, normalized: &V, report: &V, query: &Query) -> Result<V> {
    let name = query.get("playbook").map(String::as_str).unwrap_or("");
    let pair = name == "bullish_risk_reversal";
    let protective = name == "protective_put";
    let Sizing {
        capital,
        units,
        requested,
        target,
    } = sizing(query)?;
    let cfg: V = serde_json::from_slice(
        &std::fs::read(root.join("config/strategy_params.json")).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;
    let book = &cfg["playbooks"][name];
    let selector = &cfg["selector"];
    let quality = gate(&report["data_quality"], &cfg["data_quality_gate"]);
    if quality["blocked"] == true {
        return Ok(
            json!({"status":"data_quality_blocked","playbook":name,"data_quality_gate":quality,"message":"行情品質未通過策略規劃閘門，不生成可執行部位。"}),
        );
    }
    let target = target
        .filter(|v| *v != 0)
        .or(book["target_dte"].as_i64())
        .ok_or("Missing target DTE")?;
    if !range(&book["dte_range"], target as f64) {
        return Err("target_dte must be inside the configured dte_range".into());
    }
    let market = normalized["market"].as_str().ok_or("Missing market")?;
    let symbol = normalized["symbol"].as_str().ok_or("Missing symbol")?;
    let spot = normalized["underlying_price"]
        .as_f64()
        .filter(|v| *v > 0.)
        .ok_or("Expected a positive underlying price")?;
    let calendar = Calendar::load(root, market)?;
    let now = stamp(
        normalized["timestamp"]
            .as_str()
            .ok_or("Missing timestamp")?,
        None,
    )?
    .to_utc();
    let opts = rows(&normalized["options"]);
    let expirations: BTreeSet<_> = opts
        .iter()
        .filter_map(|o| o["expiration"].as_str())
        .collect();
    let days = expirations
        .into_iter()
        .filter_map(|e| calendar.years(now, e, &V::Null).ok().map(|t| (e, t * 365.)))
        .collect();
    let selection = Selection {
        opts,
        days,
        book,
        selector,
        target: target as f64,
    };
    let (selected, audit) = selection.select(name);
    if selected.is_empty() {
        return Ok(
            json!({"status":"no_eligible_contract","playbook":name,"selection_audit":audit}),
        );
    }
    let metadata = &report["provenance"]["source_metadata"];
    let metadata = if truthy(metadata) {
        metadata
    } else {
        &normalized["context"]["source_metadata"]
    };
    let mode = cfg["premium_quote_mode"]
        .get(market)
        .unwrap_or(&cfg["premium_quote_mode"]["default"]);
    let currency = metadata["quote_currency"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| cfg["quote_currency"][market].as_str())
        .unwrap_or(text(&cfg["quote_currency"]["default"], "account_currency"));
    let mut legs = Vec::new();
    for (c, side) in selected {
        let multiplier = ["contract_multiplier", "contract_size"]
            .into_iter()
            .find_map(|k| {
                c.option[k]
                    .as_f64()
                    .filter(|m| *m > 0.)
                    .map(|m| (m, format!("option.{k}")))
            })
            .or_else(|| {
                cfg["contract_multiplier"][market]
                    .as_f64()
                    .filter(|m| *m > 0.)
                    .map(|m| (m, format!("config.contract_multiplier.{market}")))
            });
        let Some((mult, source)) = multiplier else {
            return Ok(
                json!({"status":"requires_market_configuration","playbook":name,"market":market,"contract":contract_id(symbol,c.option),"message":"所選合約與市場配置都沒有明確合約乘數；為避免錯誤部位規模，不生成交易計畫。","selection_audit":audit}),
            );
        };
        let execution = if side > 0. { c.ask } else { c.bid };
        let premium =
            side * (if mode == "underlying_units" {
                execution * spot
            } else {
                execution
            }) * mult;
        legs.push(Leg {
            c,
            side,
            mult,
            source,
            premium,
        });
    }
    if pair && legs[0].mult != legs[1].mult {
        let mut values = [legs[0].mult, legs[1].mult];
        values.sort_by(f64::total_cmp);
        return Ok(
            json!({"status":"incompatible_contract_multipliers","playbook":name,"multipliers":values,"message":"Risk Reversal 兩腿合約乘數不同，無法形成一比一標準結構。","selection_audit":audit}),
        );
    }
    let debit: f64 = legs.iter().map(|l| l.premium).sum();
    let budget = if pair {
        "cash_secured_short_put"
    } else {
        "premium_budget"
    };
    let max_qty = if pair {
        (capital / (legs[1].strike() * legs[1].mult + debit.max(0.))).floor()
    } else {
        let max = (capital * n(&book["premium_budget_fraction"]) / debit).floor();
        if protective {
            if units <= 0. {
                return Ok(
                    json!({"status":"requires_underlying_units","playbook":name,"message":"protective_put 需要 underlying_units 才能計算對沖張數與剩餘尾部風險。","selection_audit":audit}),
                );
            }
            max.min((units / legs[0].mult).floor())
        } else {
            max
        }
    };
    if !max_qty.is_finite() || max_qty >= i64::MAX as f64 {
        return Err("Position exceeds supported quantity".into());
    }
    let max_qty = max_qty as i64;
    let quantity = requested.unwrap_or(max_qty);
    if quantity > max_qty {
        return Ok(
            json!({"status":"budget_exceeded","playbook":name,"requested_quantity":quantity,"maximum_quantity":max_qty,"budget_method":budget,"selection_audit":audit}),
        );
    }
    if quantity < 1 {
        return Ok(
            json!({"status":"insufficient_capital","playbook":name,"maximum_quantity":0,"budget_method":budget,"selection_audit":audit}),
        );
    }
    let qty = quantity as f64;
    let net: f64 = legs.iter().map(|l| l.premium * qty).sum();
    let mut risk = json!({"capital":round(capital,2),"currency":currency,"budget_method":budget,"maximum_quantity":max_qty,"selected_quantity":quantity,"net_premium_debit":round(net,2)});
    let extras = if pair {
        let put = &legs[1];
        let collateral = put.strike() * put.mult * qty;
        json!({"cash_secured_collateral":round(collateral,2),"maximum_loss_at_zero":round((collateral+net).max(0.),2),"maximum_profit":"unlimited","downside_break_even_at_expiry":round(put.strike()+net/(qty*put.mult),6),"structure_note":"近零成本不等於低風險；Short Put 在標的歸零情境仍承擔主要尾部虧損。"})
    } else if protective {
        let protection = qty * legs[0].mult;
        let zero_pnl = -units * spot + (legs[0].strike() * qty * legs[0].mult - net);
        json!({"protected_underlying_units":protection,"hedge_ratio":round(protection/units,6),"maximum_loss_at_zero":round((-zero_pnl).max(0.),2),"remaining_unprotected_units":(units-protection).max(0.)})
    } else {
        json!({"maximum_loss":round(net,2),"maximum_profit":"unlimited","break_even_at_expiry":round(legs[0].strike()+net/(qty*legs[0].mult),6)})
    };
    risk.as_object_mut()
        .unwrap()
        .extend(extras.as_object().unwrap().clone());
    let mut warnings = Vec::new();
    if mode == "underlying_units" {
        warnings.push(
            "權利金以標的幣計價，已按當前現貨折算入場現金流；到期實際結算仍受交易所規則影響。"
                .to_owned(),
        );
    }
    if let Some(v) = metadata["open_interest_freshness"]
        .as_str()
        .filter(|s| !s.is_empty())
    {
        warnings.push(format!("OI 資料時效：{v}"));
    }
    if protective && n(&risk["remaining_unprotected_units"]) > 0. {
        warnings.push("部分標的未被 Put 覆蓋，最大虧損仍包含未覆蓋部位。".into());
    }
    let mut constraints = json!({"dte_range":book["dte_range"],"max_spread_to_mid":selector["max_spread_to_mid"],"min_volume":selector["min_volume"],"min_open_interest":selector["min_open_interest"]});
    for key in [
        "target_abs_delta",
        "delta_range",
        "call_target_abs_delta",
        "call_delta_range",
        "put_target_abs_delta",
        "put_delta_range",
    ] {
        if let Some(v) = book.get(key) {
            constraints[key] = v.clone()
        }
    }
    let units = if protective { units } else { 0. };
    Ok(
        json!({"status":"ready","playbook":name,"direction_source":"user_selected_playbook","target_dte":target,"spot":spot,"quote_currency":currency,"legs":legs.iter().map(|l|l.public(symbol,quantity)).collect::<Vec<_>>(),"selection_constraints":constraints,"selection_audit":audit,"risk":risk,"portfolio_greeks":greeks(&legs,spot,units,qty,&normalized["market_params_used"]),"expiry_scenarios":scenarios(&legs,spot,units,qty,&cfg["scenario_returns"]),"data_quality_gate":quality,"volatility_filter":volatility(name,&report["summary"]["volatility_regime"],&normalized["context"]["vix"]),"exit_rules":book["exit_rules"],"warnings":warnings,"assumptions":["買入腿按 ask、賣出腿按 bid，未計佣金、滑點、稅費與保證金利息。","情境表是到期損益，不模擬到期前 IV、Gamma、Vega 或流動性變化。","合約乘數優先使用逐合約資料，缺失時才使用 config/strategy_params.json 的市場配置。"]}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> (V, V, Query) {
        let mut options = vec![];
        for (kind, k, delta, bid, ask) in
            [("call", 103., 0.39, 2., 2.2), ("put", 95., -0.26, 1.5, 1.6)]
        {
            options.push(json!({"expiration":"2026-02-20","type":kind,"strike":k,"greeks":{"delta":delta},"iv":0.22,"bid":bid,"ask":ask,"volume":7,"open_interest":35}));
        }
        let chain = json!({"timestamp":"2026-01-05T15:00:00Z","market":"US_EQUITY","underlying_price":100,"symbol":"TEST","market_params_used":{"risk_free_rate":0.04},"context":{"vix":22.0},"options":options});
        let report = json!({"data_quality":{"status":"available","warnings":[]},"summary":{"volatility_regime":"high"},"provenance":{"source_metadata":{"open_interest_freshness":"prior close"}}});
        let query = Query::from([
            ("playbook".into(), "long_call".into()),
            ("capital".into(), "50000".into()),
            ("underlying_units".into(), "250".into()),
            ("quantity".into(), "1".into()),
        ]);
        (chain, report, query)
    }

    fn root() -> &'static Path {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
    }

    #[test]
    fn playbooks_price_at_the_executable_side_and_respect_collateral() {
        let (chain, report, mut q) = sample();
        for (name, net, maximum, legs) in [
            ("long_call", 220., 4, 1),
            ("protective_put", 160., 2, 1),
            ("bullish_risk_reversal", 70., 5, 2),
        ] {
            q.insert("playbook".into(), name.into());
            let v = plan(root(), &chain, &report, &q).unwrap();
            assert_eq!(v["status"], "ready");
            assert_eq!(v["risk"]["net_premium_debit"], net);
            assert_eq!(v["risk"]["maximum_quantity"], maximum);
            assert_eq!(rows(&v["legs"]).len(), legs);
            assert_eq!(v["expiry_scenarios"][3]["pnl_at_expiry"], -net);
        }
    }

    #[test]
    fn quality_budget_and_same_expiry_gates() {
        let (mut chain, mut report, mut q) = sample();
        report["data_quality"]["stale"] = json!(true);
        assert_eq!(
            plan(root(), &chain, &report, &q).unwrap()["status"],
            "data_quality_blocked"
        );
        report["data_quality"]["stale"] = json!(false);
        q.insert("quantity".into(), "5".into());
        assert_eq!(
            plan(root(), &chain, &report, &q).unwrap()["status"],
            "budget_exceeded"
        );
        q.insert("playbook".into(), "bullish_risk_reversal".into());
        chain["options"][1]["expiration"] = json!("2026-02-21");
        let v = plan(root(), &chain, &report, &q).unwrap();
        assert_eq!(v["status"], "no_eligible_contract");
        assert_eq!(
            v["selection_audit"]["rejected_expirations"]["expiration_missing_eligible_pair"],
            2
        );
    }

    // Run explicitly on a checkout with the archived reference and Python installed.
    #[test]
    #[ignore = "optional offline Python parity comparison"]
    fn matches_reference_for_all_three_playbooks_and_both_pricing_models() {
        use std::{
            io::Write,
            process::{Command, Stdio},
        };
        let (mut chain, report, mut q) = sample();
        for market in ["US_EQUITY", "CRYPTO"] {
            chain["market"] = json!(market);
            if market == "CRYPTO" {
                chain["market_params_used"]["pricing_model"] = json!("black_76");
            }
            for name in ["long_call", "protective_put", "bullish_risk_reversal"] {
                q.insert("playbook".into(), name.into());
                let v = plan(root(), &chain, &report, &q).unwrap();
                assert_eq!(v["status"], "ready");
                let mut child=Command::new("python3").current_dir(root()).args(["-IB","-c",r#"
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path('src').resolve()))
from strategy_planner import plan_strategy
chain, report, name, actual = json.load(sys.stdin)
context = dict(volatility_regime=report['summary']['volatility_regime'], vix=chain['context']['vix'], data_quality=report['data_quality'], source_metadata=report['provenance']['source_metadata'])
expected = plan_strategy(chain, playbook=name, capital=50000, underlying_units=250, quantity=1, market_context=context)
for k in expected.keys() | actual.keys():
    assert expected.get(k) == actual.get(k), (name, k, expected.get(k), actual.get(k))
"#]).stdin(Stdio::piped()).spawn().unwrap();
                child
                    .stdin
                    .take()
                    .unwrap()
                    .write_all(&serde_json::to_vec(&json!([chain, report, name, v])).unwrap())
                    .unwrap();
                assert!(child.wait().unwrap().success());
            }
        }
    }
}
