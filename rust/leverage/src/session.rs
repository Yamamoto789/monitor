//! Independent cross-sectional metrics for one underlying on one date.
use super::*;
use records::{quality, ticker, valid};

pub struct Session {
    pub rows: Vec<V>,
    pub liquidity: V,
    pub volatility: V,
    pub coverage: V,
    pub capital: V,
    pub exposure: V,
}

pub fn beta(r: &V) -> f64 {
    let l = f(&r["leverage"]);
    f(&r["aum_usd"]) * (l * l - l)
}

fn coverage(key: &str, d: &str, rows: &[V], products: &[V]) -> V {
    let observed: Vec<_> = rows
        .iter()
        .filter(|r| !truth(&r["carried_forward"]))
        .collect();
    let mut known: Vec<_> = products
        .iter()
        .filter(|r| s(&r["underlying_key"]).to_uppercase() == key && valid(r, d))
        .collect();
    if known.is_empty() {
        known.clone_from(&observed)
    }
    let names = |list: &[&V]| list.iter().map(|x| ticker(x)).collect::<BTreeSet<_>>();
    let issuers = |list: &[&V]| {
        list.iter()
            .map(|x| pick(x, "issuer").as_str().unwrap_or("UNKNOWN").to_string())
            .collect::<BTreeSet<_>>()
    };
    let k = names(&known);
    let o = names(&observed);
    let count = k.intersection(&o).count();
    let ratio = count as f64 / k.len().max(1) as f64;
    json!({
        "known_active_products": k,
        "observed_products": o,
        "known_product_count": k.len(),
        "observed_product_count": count,
        "coverage_ratio": ratio,
        "missing_products": k.difference(&o).collect::<Vec<_>>(),
        "known_issuers": issuers(&known),
        "observed_issuers": issuers(&observed),
        "status": if ratio==1.{"COMPLETE"}else if ratio>0.{"PARTIAL"}else{"UNAVAILABLE"},
        "economic_stress_adjusted": false
    })
}

fn footprint(rows: &[V], amount: f64) -> V {
    let cap = |k: &str| {
        rows.iter()
            .filter_map(|r| n(&r[k]))
            .filter(|x| *x != 0.)
            .reduce(f64::max)
    };
    let free = cap("free_float_market_cap_usd");
    let denom = free.or_else(|| cap("full_market_cap_usd"));
    let value = denom.filter(|v| *v > 0.).map(|x| amount / x);
    json!({
        "value": value,
        "numerator_usd": amount,
        "denominator_usd": denom,
        "denominator_quality": if free.is_some(){"FREE_FLOAT_MARKET_CAP"}else if denom.is_some(){"FULL_MARKET_CAP_PROXY"}else{"UNAVAILABLE"},
        "status": status(value.is_some()),
        "reason": value.is_none().then_some("Free-float and full market cap are unavailable")
    })
}

fn liquidity(rows: &[V]) -> V {
    let mut caps = json!({});
    let mut selected = None;
    let mut capacity = None;
    let mut source = &V::Null;
    for (k, label) in LIQ {
        let cap = rows
            .iter()
            .filter_map(|r| n(&r[k]))
            .filter(|v| *v > 0.)
            .reduce(f64::max);
        caps[label] = json!(cap);
        if selected.is_none() && cap.is_some() {
            capacity = cap;
            selected = Some(label);
            source = rows
                .iter()
                .rev()
                .filter(|r| n(&r[k]) == cap)
                .max_by_key(|r| s(&r["available_at"]))
                .unwrap();
        }
    }
    json!({
        "capacities_usd": caps,
        "selected_capacity_usd": capacity,
        "denominator_type": selected,
        "denominator_underlying_key": rows[0]["underlying_key"],
        "denominator_source": pick(source,"liquidity_source source"),
        "denominator_observation_date": pick(source,"liquidity_observation_date observation_date"),
        "denominator_available_at": pick(source,"liquidity_available_at available_at"),
        "denominator_freshness": if selected.is_none(){"UNAVAILABLE"}else if truth(&source["stale"]){"STALE"}else{"FRESH"}
    })
}

fn volatility(rows: &[V]) -> V {
    let latest = |k: &str| rows.iter().rev().find_map(|r| n(&r[k]));
    let (sigma, definition, annualization) = if let Some(v) = latest("daily_sigma20") {
        (
            Some(v),
            "DAILY_REALIZED_VOLATILITY_20D",
            json!("already_daily_not_divided"),
        )
    } else if let Some(v) = latest("rv20_annualized") {
        (
            Some(v / 252f64.sqrt()),
            "RV20_ANNUALIZED_DIVIDED_BY_SQRT_252",
            json!(252),
        )
    } else {
        (None, "UNAVAILABLE", V::Null)
    };
    json!({
        "status": status(sigma.unwrap_or(0.)!=0.),
        "volatility_definition": definition,
        "lookback": 20,
        "annualization": annualization,
        "sigma_daily": sigma,
        "as_of": rows.iter().map(|r|s(&r["volatility_as_of"])).max()
    })
}

pub fn observed(rows: &[V]) -> Num {
    let mut values = rows.iter().filter_map(|r| n(&r["underlying_return_today"]));
    let first = values.next()?;
    values.all(|x| (x - first).abs() < 1e-12).then_some(first)
}

pub fn stress(beta: f64, cap: Num, fraction: f64, sigma: Num) -> V {
    let ret = cap
        .filter(|c| *c > 0. && beta > 0.)
        .map(|c| fraction * c / beta);
    let distance = ret.zip(sigma.filter(|s| *s != 0.)).map(|(x, y)| x / y);
    let reason = if ret.is_none() {
        Some("Mechanical Beta or same-underlying liquidity is unavailable")
    } else if distance.is_none() {
        Some("Daily volatility is unavailable")
    } else {
        None
    };
    json!({
        "status": status(ret.is_some()),
        "stress_fraction": fraction,
        "stress_return": ret,
        "stress_return_pct": ret.map(|x|x*100.),
        "stress_distance_sigma": distance,
        "reason": reason
    })
}

impl Session {
    pub fn trade(&self, mv: f64) -> f64 {
        sum(self.rows.iter().map(|r| beta(r) * mv))
    }
    pub fn rebalance(&self, mv: Num) -> V {
        let liq = &self.liquidity;
        let caps = &liq["capacities_usd"];
        let cap = &liq["selected_capacity_usd"];
        let method = &liq["denominator_type"];
        let funds: Vec<_> = self
            .rows
            .iter()
            .map(|r| json!({"ticker":r["ticker"],"expected_rebalance_usd":mv.map(|m|beta(r)*m)}))
            .collect();
        let amount = mv.map(|m| self.trade(m));
        let size = amount.map(f64::abs);
        let ratios: V = LIQ
            .iter()
            .map(|(_, k)| {
                (
                    k.to_string(),
                    json!(size.zip(n(&caps[*k])).map(|(v, c)| v / c)),
                )
            })
            .collect();
        json!({
            "underlying_return": mv,
            "expected_rebalance_usd": amount,
            "direction": match amount{None=>"UNAVAILABLE",Some(x) if x>0.=>"BUY",Some(x) if x<0.=>"SELL",_=>"FLAT"},
            "liquidity_capacity_usd": cap,
            "numerator_usd": size,
            "denominator_usd": cap,
            "liquidity_denominator_type": method,
            "liquidity_method": method,
            "liquidity_capacities_usd": caps,
            "liquidity_observation_date": liq["denominator_observation_date"],
            "liquidity_available_at": liq["denominator_available_at"],
            "liquidity_freshness": liq["denominator_freshness"],
            "liquidity_source": liq["denominator_source"],
            "rebalance_pressure_ratio": ratios[s(method)],
            "liquidity_ratios": ratios,
            "funds": funds
        })
    }
    pub fn build(key: &str, d: &str, rows: Vec<V>, products: &[V]) -> (Self, V) {
        let stock = sum(rows.iter().map(|r| f(&r["capital_stock_usd"])));
        let gross = sum(rows
            .iter()
            .map(|r| f(&r["aum_usd"]) * f(&r["leverage"]).abs()));
        let session = Self {
            capital: footprint(&rows, stock),
            exposure: footprint(&rows, gross),
            liquidity: liquidity(&rows),
            volatility: volatility(&rows),
            coverage: coverage(key, d, &rows, products),
            rows,
        };
        let rows = &session.rows;
        let mut carried: Vec<_> = rows
            .iter()
            .filter(|r| truth(&r["carried_forward"]))
            .map(ticker)
            .collect();
        carried.sort();
        let reb = session.rebalance(observed(rows));
        let flow = |side: i32| {
            total(
                rows.iter()
                    .filter(|r| side == 0 || f(&r["leverage"]) * side as f64 > 0.)
                    .map(|r| n(&r["estimated_net_capital_flow_usd"])),
            )
        };
        let position = |side: f64| {
            sum(rows
                .iter()
                .filter(|r| f(&r["leverage"]) * side > 0.)
                .map(|r| f(&r["capital_stock_usd"])))
        };
        let totals = json!({
            "date": d,
            "capital_stock_usd": stock,
            "long_capital_stock_usd": position(1.),
            "inverse_capital_stock_usd": position(-1.),
            "capital_flow_usd": flow(0),
            "long_capital_flow_usd": flow(1),
            "inverse_capital_flow_usd": flow(-1),
            "aum_usd": sum(rows.iter().map(|r|f(&r["aum_usd"]))),
            "gross_target_exposure_usd": gross,
            "net_directional_exposure_usd": sum(rows.iter().map(|r|f(&r["aum_usd"])*f(&r["leverage"]))),
            "mechanical_beta_usd": sum(rows.iter().map(beta)),
            "capital_footprint": session.capital["value"],
            "exposure_footprint": session.exposure["value"],
            "market_cap_denominator_usd": session.exposure["denominator_usd"],
            "denominator_quality": session.exposure["denominator_quality"],
            "liquidity_capacity_usd": session.liquidity["selected_capacity_usd"],
            "liquidity_denominator_type": session.liquidity["denominator_type"],
            "sigma_daily": session.volatility["sigma_daily"],
            "underlying_return": reb["underlying_return"],
            "rebalance_usd": reb["expected_rebalance_usd"],
            "rebalance_pressure_ratio": reb["rebalance_pressure_ratio"],
            "carried_forward_products": carried,
            "product_coverage_ratio": session.coverage["coverage_ratio"],
            "source_quality_score": sum(rows.iter().map(quality))/rows.len() as f64
        });
        (session, totals)
    }
}
