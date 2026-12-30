//! Validate a complete channel before replacing a public observation.
use super::*;
use indexmap::{IndexMap, IndexSet};
use std::collections::{BTreeSet, HashSet};
use summary::Assembly;
const AGG: &str = "aggregate";
type Series = Vec<V>;
const NOTE: &str = "Loaded from an explicitly configured licensed/user CSV.";
const LIMIT: &str = "The project validates schema and calculations; data licence and population remain the supplier's responsibility.";

struct Row {
    market: String,
    metric: String,
    day: NaiveDate,
    date: String,
    entity: String,
    value: f64,
    published: Option<DateTime<Utc>>,
    unit: String,
    source: String,
    freq: String,
    method: String,
    limits: Vec<String>,
}

fn published(text: &str) -> Option<DateTime<Utc>> {
    if text.len() == 10 {
        return NaiveDate::parse_from_str(text, "%Y-%m-%d")
            .ok()?
            .and_hms_micro_opt(23, 59, 59, 999999)
            .map(|d| d.and_utc());
    }
    if text.len() == 8 {
        return parse_day(text)?.and_hms_opt(0, 0, 0).map(|d| d.and_utc());
    }
    let text = text.replace(' ', "T");
    if let Ok(dt) = DateTime::parse_from_rfc3339(&text) {
        return Some(dt.to_utc());
    }
    for fmt in ["%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%dT%H:%M", "%Y%m%dT%H%M%S%.f"] {
        if let Ok(dt) = DateTime::parse_from_str(&text.replace('Z', "+00:00"), &format!("{fmt}%#z"))
        {
            return Some(dt.to_utc());
        }
        if let Ok(dt) = chrono::NaiveDateTime::parse_from_str(&text, fmt) {
            return Some(dt.and_utc());
        }
    }
    None
}

fn parse_row<'a>(get: impl Fn(&str) -> &'a str) -> Result<Row> {
    let fallback = |key, default: &str| {
        if get(key).is_empty() {
            default.to_string()
        } else {
            get(key).to_string()
        }
    };
    let market = get("market").to_uppercase();
    if !matches!(market.as_str(), US | KR) {
        return Err(format!(
            "unsupported market {}",
            if market.is_empty() { "blank" } else { &market }
        ));
    }
    let metric = get("metric").to_string();
    if metric.is_empty() {
        return Err("metric is blank".into());
    }
    let date = get("as_of").to_string();
    let day =
        parse_day(&date).ok_or_else(|| format!("invalid as_of {}", fallback("as_of", "blank")))?;
    let time = get("published_at");
    let published = if time.is_empty() {
        None
    } else {
        Some(published(time).ok_or_else(|| format!("invalid published_at {time}"))?)
    };
    let value = get("value")
        .parse::<f64>()
        .map_err(|_| format!("could not convert string to float: '{}'", get("value")))?;
    if !value.is_finite() {
        return Err("value must be finite".into());
    }
    Ok(Row {
        market,
        metric,
        day,
        date,
        value,
        published,
        entity: fallback("entity", AGG),
        unit: get("unit").into(),
        source: fallback("source_name", "User-supplied market-structure CSV"),
        freq: fallback("frequency", "daily"),
        method: fallback("methodology_type", "user_supplied_observed"),
        limits: get("limitations")
            .split('|')
            .map(str::trim)
            .filter(|v| !v.is_empty())
            .map(String::from)
            .collect(),
    })
}

pub(super) fn add(out: &mut Assembly, root: &Path) -> Result<()> {
    let config = read_config(root, "market_structure_inputs.json")?;
    let env = std::env::var("MARKET_STRUCTURE_CSV")
        .ok()
        .filter(|x| !x.is_empty());
    let selected = match env {
        Some(path) => path,
        None if config["enabled"] == true && !s(&config["csv_path"]).is_empty() => {
            s(&config["csv_path"]).into()
        }
        _ => return Ok(()),
    };
    let path = root.join(selected);
    let file = std::fs::File::open(&path).map_err(|e| io_error(&path, e))?;
    let mut reader = csv::ReaderBuilder::new().flexible(true).from_reader(file);
    let header = reader.headers().map_err(|e| e.to_string())?.clone();
    if header.is_empty() {
        return Err("market-structure CSV 沒有表頭".into());
    }
    let missing: Vec<_> = ["as_of", "channel_id", "market", "metric", "value"]
        .into_iter()
        .filter(|name| !header.iter().any(|x| x == *name))
        .collect();
    if !missing.is_empty() {
        return Err(format!(
            "market-structure CSV 缺少欄位: {}",
            missing.join(", ")
        ));
    }
    let mut groups: IndexMap<String, Vec<Row>> = IndexMap::new();
    let mut errors: IndexMap<String, Vec<String>> = IndexMap::new();
    let mut seen = HashSet::new();
    let mut empty = true;
    for (idx, record) in reader.records().enumerate() {
        empty = false;
        let record = record.map_err(|e| e.to_string())?;
        let field = |key: &str| {
            header
                .iter()
                .position(|x| x == key)
                .and_then(|i| record.get(i))
                .unwrap_or("")
                .trim()
        };
        let id = field("channel_id");
        let result = parse_row(field).and_then(|row| {
            if !seen.insert((
                id.to_string(),
                row.entity.clone(),
                row.metric.clone(),
                row.date.clone(),
            )) {
                return Err(format!(
                    "duplicate entity/metric/as_of ('{}', '{}', '{}')",
                    row.entity, row.metric, row.date
                ));
            }
            Ok(row)
        });
        match result {
            Ok(row) => groups.entry(id.into()).or_default().push(row),
            Err(msg) => errors
                .entry(id.into())
                .or_default()
                .push(format!("line {}: {msg}", idx + 2)),
        }
    }
    if empty {
        return Err("market-structure CSV 沒有資料列".into());
    }
    for (id, mut rows) in groups {
        if errors.contains_key(&id) || out.channels.get(&id).is_none() {
            continue;
        }
        if rows.iter().any(|r| r.market != rows[0].market) {
            errors.insert(id, vec!["channel rows must share one market".into()]);
            continue;
        }
        if rows.iter().any(|r| r.freq != rows[0].freq) {
            errors.insert(
                id,
                vec!["channel rows must share one native frequency".into()],
            );
            continue;
        }
        if rows[0].market != out.market {
            let msg = format!(
                "configured channel market {} does not match {}",
                rows[0].market, out.market
            );
            out.error(&id, &msg);
            out.fail(&id, "configured_input_error", json!([msg]), None);
            continue;
        }
        rows.sort_by(|x, y| (&x.date, &x.entity, &x.metric).cmp(&(&y.date, &y.entity, &y.metric)));
        let source = rows.last().unwrap().source.clone();
        let method = rows.last().unwrap().method.clone();
        let freq = rows[0].freq.clone();
        let limits: IndexSet<_> = rows.iter().flat_map(|r| r.limits.iter().cloned()).collect();
        let count = rows.len();
        rows.retain(|r| r.day <= out.now.date_naive() && r.published.is_none_or(|p| p <= out.now));
        let result = (|| {
            if rows.is_empty() {
                return Err("No configured observations available as of requested date".into());
            }
            let mut seen = HashSet::new();
            for r in &mut rows {
                if !seen.insert((r.entity.clone(), r.metric.clone(), r.day)) {
                    return Err(format!(
                        "duplicate {} for {} at {}",
                        r.metric, r.entity, r.day
                    ));
                }
                if r.date.matches('-').count() != 1 {
                    r.date = r.day.to_string()
                }
            }
            if rows.len() < count {
                out.error(&id, "Excluded future or invalid dates")
            }
            rows.sort_by_key(|r| r.day);
            let data = Data {
                rows,
                freq,
                method,
                limits: limits.into_iter().collect(),
            };
            data.build(&id)
        })();
        match result {
            Ok(mut values) => {
                put(
                    &mut values,
                    json!({"source_name":source,"source_type":"user_supplied"}),
                );
                out.set(&id, values)
            }
            Err(msg) => {
                out.error(&id, &format!("configured input: {msg}"));
                out.fail(&id, "configured_input_error", json!([msg]), Some(&source))
            }
        }
    }
    for (id, messages) in errors {
        if out.channels.get(&id).is_none() && id != "_configured_input" {
            continue;
        }
        for msg in &messages {
            out.error(&id, &format!("configured input: {msg}"))
        }
        if id != "_configured_input" {
            out.fail(&id, "configured_input_error", json!(messages), None)
        }
    }
    Ok(())
}

struct Data {
    rows: Vec<Row>,
    freq: String,
    method: String,
    limits: Vec<String>,
}
struct Headline<'a> {
    series: Series,
    metrics: V,
    unit: Option<&'a str>,
    method: &'a str,
    status: &'a str,
    note: &'a str,
    limit: &'a str,
    extra_limit: Option<&'a str>,
    comparable: bool,
    keep: usize,
}
impl Data {
    fn metric(&self, key: &str) -> Vec<&Row> {
        let mut rows: Vec<_> = self.rows.iter().filter(|r| r.metric == key).collect();
        if rows.iter().any(|r| r.entity == AGG) {
            rows.retain(|r| r.entity == AGG)
        }
        rows
    }
    fn points(&self, key: &str, sum: bool) -> Result<(Series, bool)> {
        let rows = self.metric(key);
        if !sum {
            if rows.iter().any(|r| r.entity != rows[0].entity) {
                return Err(format!(
                    "{key} has several entities but no aggregate series"
                ));
            }
            return Ok((
                rows.iter()
                    .map(|r| json!({"as_of":r.date,"value":r.value}))
                    .collect(),
                true,
            ));
        }
        let units: BTreeSet<_> = rows
            .iter()
            .map(|r| r.unit.as_str())
            .filter(|u| !u.is_empty())
            .collect();
        if units.len() > 1 {
            return Err(format!(
                "{key} mixes units and cannot be summed: {}",
                units.into_iter().collect::<Vec<_>>().join(", ")
            ));
        }
        let mut by_date: IndexMap<&str, IndexMap<&str, f64>> = IndexMap::new();
        for r in rows {
            by_date
                .entry(&r.date)
                .or_default()
                .insert(&r.entity, r.value);
        }
        let mut latest = by_date.values().rev();
        let comparable = match (latest.next(), latest.next()) {
            (Some(current), Some(prior)) => {
                current.len() == prior.len() && current.keys().all(|k| prior.contains_key(k))
            }
            _ => true,
        };
        Ok((
            by_date
                .into_iter()
                .map(|(day, values)| json!({"as_of":day,"value":values.values().sum::<f64>()}))
                .collect(),
            comparable,
        ))
    }
    fn unit(&self, key: &str) -> Option<&str> {
        self.rows
            .iter()
            .rev()
            .find(|r| r.metric == key && !r.unit.is_empty())
            .map(|r| r.unit.as_str())
    }
    fn aligned<const N: usize>(&self, keys: [&str; N]) -> Vec<(&str, [f64; N])> {
        let cols = keys.map(|key| {
            self.rows
                .iter()
                .filter(|r| r.metric == key && r.entity == AGG)
                .map(|r| (r.date.as_str(), r.value))
                .collect::<IndexMap<_, _>>()
        });
        cols[0]
            .keys()
            .filter(|day| cols.iter().all(|c| c.contains_key(**day)))
            .map(|&day| (day, std::array::from_fn(|i| cols[i][day])))
            .collect()
    }
    fn finish(&self, h: Headline) -> V {
        let mut notes = vec![h.note];
        if !h.comparable {
            notes.push("Reporting entities differ from the previous date; change, percentile and z-score are withheld.")
        }
        let mut limits = self.limits.clone();
        if let Some(limit) = h.extra_limit {
            limits.push(limit.into());
        }
        limits.push(h.limit.into());
        let mut v = math::statistics(&h.series, h.comparable, h.keep);
        put(
            &mut v,
            json!({
                "status": h.status,
                "methodology_type": h.method,
                "frequency": self.freq,
                "unit": h.unit,
                "confidence": "medium",
                "derived_metrics": h.metrics,
                "coverage_notes": notes,
                "limitations": limits
            }),
        );
        v
    }
    fn build(&self, id: &str) -> Result<V> {
        let mut h = Headline {
            extra_limit: None,
            series: vec![],
            metrics: json!({}),
            unit: None,
            method: &self.method,
            status: "live",
            note: NOTE,
            limit: LIMIT,
            comparable: true,
            keep: 520,
        };
        let (metric, sum, context) = match id {
            "us_cta" => return self.cta(),
            "us_risk_parity" | "us_balanced_funds" => return self.funds(id == "us_risk_parity"),
            "us_leveraged_etfs" | "kr_leveraged_etfs" => return self.etfs(),
            "us_occ_retail_options" => {
                let buys = "opening_call_buys_lt10";
                let rows = self.aligned([
                    buys,
                    "opening_call_sells_lt10",
                    "attest_customer_lt10",
                    "attest_individual_equities_only",
                    "attest_opening_only",
                ]);
                if rows.is_empty() || rows.iter().any(|(_, v)| v[2..].iter().any(|&x| x != 1.)) {
                    return Err("OCC input must attest customer <10, individual-equity-only and opening-only filters on every date".into());
                }
                h.series = rows
                    .iter()
                    .map(|(day, v)| json!({"as_of":day,"value":v[0]-v[1]}))
                    .collect();
                h.unit = self.unit(buys);
                h.method = "configured_licensed_occ_opening_imbalance";
                h.metrics = json!({
                    "formula": "customer <10-contract opening call buys - opening call sells",
                    "population_attested": {"customer_lt10":true,"individual_equities_only":true,"opening_only":true}
                });
                return Ok(self.finish(h));
            }
            "kr_vkospi_vix" => {
                let mut rows = self.aligned(["vkospi", "vix"]);
                rows.retain(|(_, v)| v[1] != 0.);
                let (_, v) = rows
                    .last()
                    .ok_or("requires aligned non-zero vkospi and vix")?;
                h.series = rows
                    .iter()
                    .map(|(day, v)| json!({"as_of":day,"value":v[0]/v[1]}))
                    .collect();
                h.method = "configured_ratio";
                h.unit = Some("ratio");
                h.metrics = json!({
                    "numerator": "vkospi",
                    "denominator": "vix",
                    "formula": "vkospi / vix",
                    "latest_components": {"vkospi":v[0],"vix":v[1]}
                });
                return Ok(self.finish(h));
            }
            "kr_foreign_flows" if self.metric("net_flow").is_empty() => {
                let rows = self.aligned(["cash_flow", "futures_flow"]);
                let (day, v) = rows
                    .last()
                    .ok_or("requires net_flow or aligned cash_flow and futures_flow")?;
                h.extra_limit =
                    Some("Cash and futures values are not summed because their units may differ.");
                h.metrics = json!({
                    "cash_flow": v[0],
                    "futures_flow": v[1],
                    "components_as_of": day,
                    "formula": "cash and futures flows remain separate; current_value is cash_flow"
                });
                ("cash_flow", true, None)
            }
            "us_fund_flows" | "kr_foreign_flows" => ("net_flow", true, None),
            "us_short_interest" => ("short_interest_ratio", false, None),
            "us_long_term_ledger" => ("net_demand", true, None),
            "kr_single_stock_futures" => ("open_interest", true, None),
            "kr_hf_public_proxy" => {
                h.status = "proxy";
                ("factor_unwind", false, None)
            }
            "kr_breadth" => ("breadth", false, Some("concentration")),
            "kr_fundamentals" => ("earnings_revision", false, Some("valuation")),
            _ => return Err(format!("no configured channel builder for {id}")),
        };
        (h.series, h.comparable) = self.points(metric, sum)?;
        if h.series.is_empty() {
            return Err(format!("required metric {metric} is missing"));
        }
        if h.metrics == json!({}) {
            h.metrics = json!({"metric":metric})
        }
        if let Some(key) = context {
            h.metrics[key] = self
                .points(key, false)?
                .0
                .last()
                .map(|v| v["value"].clone())
                .unwrap_or(V::Null)
        }
        h.unit = self.unit(metric);
        Ok(self.finish(h))
    }
    fn etfs(&self) -> Result<V> {
        let (series, comparable) = self.points("aum", true)?;
        let latest_day = series
            .last()
            .and_then(|v| parse_day(s(&v["as_of"])))
            .ok_or("leveraged ETF channel requires aum rows")?;
        let mut entities: BTreeSet<_> = self
            .rows
            .iter()
            .filter(|r| r.metric == "aum")
            .map(|r| r.entity.as_str())
            .collect();
        if entities.len() > 1 {
            entities.remove(AGG);
        }
        let mut cohorts = vec![];
        let mut rebalances = vec![];
        let mut latest = HashMap::new();
        for r in &self.rows {
            latest.insert((r.entity.as_str(), r.metric.as_str()), r);
        }
        for entity in entities {
            let last = |key| latest.get(&(entity, key)).copied();
            let fresh = |r: &&Row| {
                threshold(&self.freq).is_none_or(|limit| (latest_day - r.day).num_days() <= limit)
            };
            let aum = last("aum").unwrap();
            let multiple = last("leverage_multiple").map(|r| r.value);
            let ret = last("underlying_return");
            let cap = last("market_cap").map(|r| r.value);
            let rebalance = if let (Some(l), Some(balance), Some(change)) =
                (multiple, Some(aum).filter(fresh), ret.filter(fresh))
            {
                if balance.value < 0. {
                    return Err(
                        "leverage_multiple, non-negative AUM and return are required".into(),
                    );
                }
                let v = l * balance.value * (l - 1.) * change.value;
                rebalances.push(v);
                Some(v)
            } else {
                None
            };
            cohorts.push(json!({
                "entity": entity,
                "aum": aum.value,
                "capital_flow": last("capital_flow").map(|r|r.value),
                "market_cap": cap,
                "leverage_multiple": multiple,
                "underlying_return": ret.map(|r|r.value),
                "aum_as_of": aum.date,
                "aum_to_market_cap": cap.filter(|&c|c!=0.).map(|c|aum.value/c),
                "estimated_rebalance_notional": rebalance
            }));
        }
        let metrics = json!({
            "cohorts": cohorts,
            "cohort_count": cohorts.len(),
            "estimated_rebalance_notional": (!rebalances.is_empty()).then(||rebalances.iter().sum::<f64>()),
            "rebalance_components": rebalances.len(),
            "formula": "sum cohort AUM; optional L*AUM*(L-1)*underlying return, kept separate from capital flow"
        });
        Ok(self.finish(Headline{extra_limit:None,series,comparable,metrics,method:"configured_issuer_or_licensed_etf_observations",unit:Some("supplier_currency_aum"),status:"live",keep:520,
 note:"Configured issuer/licensed cohort history; AUM, capital flow and rebalance remain separate.",limit:"Coverage is limited to the supplied ETF universe and may have survivorship bias."}))
    }
    fn funds(&self, risk: bool) -> Result<V> {
        let rows = if risk {
            self.aligned([
                "fund_return",
                "equity_return",
                "bond_return",
                "benchmark_return",
            ])
        } else {
            self.aligned(["fund_return", "equity_return", "bond_return"])
                .into_iter()
                .map(|(d, [y, x, z])| (d, [y, x, z, 0.]))
                .collect()
        };
        if risk && rows.len() < 64 {
            return Err("risk parity requires at least 64 aligned daily return rows".into());
        }
        if rows.len() < 43 {
            return Err("balanced-fund beta requires at least 43 aligned daily return rows".into());
        }
        let cols: [Vec<f64>; 4] = std::array::from_fn(|i| rows.iter().map(|(_, v)| v[i]).collect());
        let beta = |end: usize| {
            math::beta(
                &cols[0][end - 42..end],
                &cols[1][end - 42..end],
                &cols[2][end - 42..end],
            )
        };
        let mut series = vec![];
        if risk {
            for end in 63..=rows.len() {
                let vol = math::stddev(&cols[3][end - 63..end]);
                if vol > 0. {
                    series.push(json!({"as_of":rows[end-1].0,"value":math::stddev(&cols[0][end-63..end])/vol}))
                }
            }
            if series.len() < 2 {
                return Err(
                    "risk parity benchmark volatility is zero or history is insufficient".into(),
                );
            }
            let mut metrics = beta(rows.len())?;
            put(
                &mut metrics,
                json!({
                    "implied_leverage": series.last().unwrap()["value"],
                    "formula": "63d fund realised volatility / 63d benchmark realised volatility; 42d fund ~ equity + bond OLS"
                }),
            );
            return Ok(self.finish(Headline{extra_limit:None,series,metrics,method:"configured_risk_parity_returns_model",unit:Some("implied_leverage_ratio"),status:"proxy",keep:260,comparable:true,
 note:"Computed from explicitly configured, date-aligned fund and benchmark returns.",limit:"Result describes the supplied fund index population, not the full risk-parity industry."}));
        }
        for end in 42..=rows.len() {
            let b = beta(end)?;
            series.push(json!({
                "as_of": rows[end-1].0,
                "value": b["beta_equity"],
                "beta_bond": b["beta_bond"],
                "alpha": b["alpha"]
            }));
        }
        let last = series.last().unwrap();
        let metrics = json!({
            "beta_equity": last["value"],
            "beta_bond": last["beta_bond"],
            "alpha": last["alpha"],
            "sample_size": 42,
            "formula": "42d fund return ~ alpha + beta_equity*equity + beta_bond*bond"
        });
        Ok(self.finish(Headline {
            extra_limit: None,
            series,
            metrics,
            method: "configured_balanced_fund_bivariate_beta",
            unit: Some("equity_beta"),
            status: "proxy",
            keep: 260,
            comparable: true,
            note: "Computed from explicitly configured, date-aligned returns.",
            limit: "Result describes only the supplied balanced-fund index population.",
        }))
    }
    fn cta(&self) -> Result<V> {
        let mut prices = std::collections::BTreeMap::new();
        for row in self.rows.iter().filter(|r| r.metric == "price") {
            prices
                .entry(row.entity.as_str())
                .or_insert_with(std::collections::BTreeMap::new)
                .insert(row.date.as_str(), row.value);
        }
        let names: Vec<_> = prices.keys().copied().collect();
        if names.len() < 5 {
            return Err(
                "CTA requires price history for at least five independently named indices".into(),
            );
        }
        let sp: Vec<_> = names
            .iter()
            .copied()
            .filter(|name| {
                matches!(
                    name.to_uppercase().replace(['&', ' ', '_'], "").as_str(),
                    "SP500" | "SPX" | "SANDP500"
                )
            })
            .collect();
        if sp.len() != 1 {
            return Err(
                "CTA requires exactly one S&P 500 entity (for example SP500 or SPX)".into(),
            );
        }
        let days: Vec<_> = prices[names[0]]
            .keys()
            .copied()
            .filter(|day| prices.values().all(|p| p.contains_key(day)))
            .collect();
        if days.len() <= 315 {
            return Err("CTA requires more than 315 aligned positive daily prices".into());
        }
        let mut weights = json!({});
        let mut data = vec![];
        for &name in &names {
            let weight = if name == sp[0] {
                0.5
            } else {
                0.5 / (names.len() - 1) as f64
            };
            weights[name] = json!(weight);
            data.push((
                weight,
                days.iter().map(|&d| prices[name][d]).collect::<Vec<_>>(),
            ));
        }
        let mut series = vec![];
        'window: for end in 315..days.len() {
            let mut signal = [0.; 3];
            for (weight, values) in &data {
                let Some(xs) = math::cta(&values[end - 315..=end]) else {
                    continue 'window;
                };
                for (acc, x) in signal.iter_mut().zip(xs) {
                    *acc += weight * x
                }
            }
            series.push(json!({
                "as_of": days[end],
                "value": signal[0],
                "short_signal": signal[1],
                "long_signal": signal[2]
            }));
        }
        let last = series
            .last()
            .ok_or("CTA aligned history did not produce a valid signal")?;
        let current =
            n(&last["value"]).ok_or("CTA aligned history did not produce a valid signal")?;
        let (state, pressure) = if current.abs() < 0.25 {
            ("neutral", "none")
        } else if current > 0. {
            ("long", "buy")
        } else {
            ("short", "sell")
        };
        let metrics = json!({
            "index_count": names.len(),
            "indices": names,
            "index_weights": weights,
            "short_signal": last["short_signal"],
            "long_signal": last["long_signal"],
            "filtered_zscore": current,
            "directional_state": state,
            "estimated_pressure_direction": pressure,
            "lookbacks": [84,315],
            "formula": "50% S&P 500 + 50% equally across other configured indices; each index is 50% short-horizon + 50% long-horizon momentum"
        });
        Ok(self.finish(Headline {
            extra_limit: None,
            series,
            metrics,
            method: "configured_five_index_cta_model",
            unit: Some("zscore"),
            status: "proxy",
            keep: 260,
            comparable: true,
            note: "Configured point-in-time price histories; five-index minimum enforced.",
            limit: "Public price proxy, not a CTA prime-book position observation.",
        }))
    }
}
