//! Per-contract anomaly scores, clustered signals and the expiry/strike matrix.
use crate::Result;
use crate::metrics::volume_oi_ratio;
use crate::py::{F, mean, num, or_num, round, rows, sort_asc, sort_desc, string, text};
use indexmap::IndexMap;
use serde_json::{Map, Value, json};
use std::collections::HashMap;

const FACTORS: [(&str, &str); 5] = [
    ("iv_deviation", "IV 異常偏離"),
    ("deep_otm_surge", "遠虛值 Volume/OI 突增"),
    ("volume_oi_ratio", "當日成交量遠高於持倉量"),
    ("relative_spread_width", "當前相對買賣價差偏寬"),
    ("volume_concentration", "成交量集中度過高"),
];

fn factor_label(key: &str) -> &'static str {
    FACTORS.iter().find(|f| f.0 == key).map_or("", |f| f.1)
}

fn by_side<'a>(
    options: impl IntoIterator<Item = &'a Value>,
) -> IndexMap<(String, String), Vec<&'a Value>> {
    let mut groups: IndexMap<_, Vec<_>> = IndexMap::new();
    for o in options {
        groups
            .entry((string(&o["expiration"]), string(&o["type"])))
            .or_default()
            .push(o);
    }
    groups
}

fn solve(matrix: [[f64; 3]; 3], vector: [f64; 3]) -> Option<[f64; 3]> {
    let mut a = [[0.0; 4]; 3];
    for i in 0..3 {
        a[i][..3].copy_from_slice(&matrix[i]);
        a[i][3] = vector[i];
    }
    for column in 0..3 {
        let pivot = crate::py::max_first(column..3, |r| a[*r][column].abs())?;
        if a[pivot][column].abs() < 1e-12 {
            return None;
        }
        a.swap(column, pivot);
        let divisor = a[column][column];
        a[column] = a[column].map(|v| v / divisor);
        for row in 0..3 {
            if row != column {
                let (factor, base) = (a[row][column], a[column]);
                for (value, pivot) in a[row].iter_mut().zip(base) {
                    *value -= factor * pivot;
                }
            }
        }
    }
    Some([a[0][3], a[1][3], a[2][3]])
}

/// Leave-one-out quadratic IV residuals in log-moneyness space.
fn smile_deviations(peers: &[&Value]) -> Vec<f64> {
    let coordinates: Vec<Option<f64>> = peers
        .iter()
        .map(|o| num(&o["moneyness"]).filter(|m| *m > 0.0).map(f64::ln))
        .collect();
    let points: Vec<Option<Point>> = peers
        .iter()
        .zip(&coordinates)
        .map(|(o, x)| {
            let (x, y) = ((*x)?, num(&o["iv"])?);
            Some((
                x,
                [1.0, x, x.powf(2.0), x.powf(3.0), x.powf(4.0)],
                y,
                format!("{:.12}", x + 0.0),
            ))
        })
        .collect();
    let mut distinct: HashMap<&str, usize> = HashMap::new();
    for p in points.iter().flatten() {
        *distinct.entry(&p.3).or_default() += 1;
    }
    let total = points.iter().flatten().count();
    let residual = |i: usize| -> Option<f64> {
        let (target, iv) = (coordinates[i]?, num(&peers[i]["iv"])?);
        let unique = points[i]
            .as_ref()
            .is_some_and(|p| distinct[p.3.as_str()] == 1);
        let count = total - usize::from(points[i].is_some());
        if count < 4 || distinct.len() - usize::from(unique) < 3 {
            return None;
        }
        let (mut sums, mut targets) = ([0.0; 5], [0.0; 3]);
        for (j, point) in points.iter().enumerate() {
            let Some((_, powers, y, _)) = point.as_ref().filter(|_| j != i) else {
                continue;
            };
            for (sum, power) in sums.iter_mut().zip(powers) {
                *sum += power;
            }
            for (sum, power) in targets.iter_mut().zip(powers) {
                *sum += power * y;
            }
        }
        let c = solve(
            [
                [sums[0], sums[1], sums[2]],
                [sums[1], sums[2], sums[3]],
                [sums[2], sums[3], sums[4]],
            ],
            targets,
        )?;
        let expected = c[0] + c[1] * target + c[2] * target * target;
        (expected.is_finite() && expected > 0.0).then(|| (iv - expected).abs())
    };
    (0..peers.len())
        .map(|i| residual(i).unwrap_or(0.0))
        .collect()
}

fn relative_spread(option: &Value, positive_ask: bool) -> Option<f64> {
    let (bid, ask, mid) = (
        num(&option["bid"])?,
        num(&option["ask"])?,
        num(&option["mid"])?,
    );
    (bid > 0.0 && (!positive_ask || ask > 0.0) && ask >= bid && mid > 0.0)
        .then(|| (ask - bid) / mid)
}

/// One peer observation used by the cross-section scores.
type Point = (f64, [f64; 5], f64, String);

fn hybrid(values: &[f64], cap: f64, floor: f64, full: f64) -> Vec<f64> {
    let n = values.len();
    let mut relative = vec![0.0; n];
    if n > 1 {
        let average = mean(values);
        let squares: Vec<f64> = values.iter().map(|v| (v - average).powi(2)).collect();
        let deviation = mean(&squares).sqrt();
        if deviation != 0.0 {
            for (score, v) in relative.iter_mut().zip(values) {
                *score = ((v - average) / deviation / cap).clamp(0.0, 1.0);
            }
        }
    }
    values
        .iter()
        .zip(relative)
        .map(|(v, r)| r.min(((v - floor) / (full - floor)).clamp(0.0, 1.0)))
        .collect()
}

pub fn score_contracts(options: &[Value], config: &Value) -> Result<Vec<Value>> {
    let method = &config["normalization_method"];
    let cap = num(&method["z_score_cap"]).ok_or("scoring z_score_cap is required")?;
    let minimum = num(&method["min_confidence_peers"]).ok_or("scoring peers are required")?;
    let groups = by_side(options);
    // Later duplicates of one listed contract replace earlier raw inputs.
    let mut raw: HashMap<(&str, F, &str), [f64; 5]> = HashMap::new();
    let key = |o: &'_ Value| F(num(&o["strike"]).unwrap_or(0.0));
    for ((expiration, side), peers) in &groups {
        let deviations = smile_deviations(peers);
        let volume: f64 = peers.iter().map(|o| or_num(&o["volume"], 0.0)).sum();
        for (option, deviation) in peers.iter().zip(deviations) {
            let ratio = volume_oi_ratio(option);
            let components = [
                deviation,
                if option["moneyness_zone"] == "DEEP_OTM" {
                    ratio
                } else {
                    0.0
                },
                ratio,
                relative_spread(option, true).unwrap_or(0.0),
                if volume > 0.0 {
                    or_num(&option["volume"], 0.0) / volume
                } else {
                    0.0
                },
            ];
            raw.insert((expiration, key(option), side), components);
        }
    }
    let mut output = Vec::with_capacity(options.len());
    for ((expiration, side), peers) in &groups {
        let confidence = if minimum <= 1.0 {
            1.0
        } else {
            ((peers.len() as f64 - 1.0) / (minimum - 1.0)).clamp(0.0, 1.0)
        };
        let mut columns = Vec::new();
        for (i, (factor, _)) in FACTORS.iter().enumerate() {
            let scale = &method["absolute_magnitude"][*factor];
            let (floor, full) = num(&scale["floor"])
                .zip(num(&scale["full"]))
                .ok_or_else(|| format!("scoring scale is missing for {factor}"))?;
            if full <= floor {
                return Err("absolute magnitude full threshold must exceed floor".into());
            }
            let values: Vec<f64> = peers
                .iter()
                .map(|o| raw[&(expiration.as_str(), key(o), side.as_str())][i])
                .collect();
            columns.push(hybrid(&values, cap, floor, full));
        }
        for (row, option) in peers.iter().enumerate() {
            let (mut score, mut components) = (0.0, Map::new());
            for (column, (factor, _)) in columns.iter().zip(FACTORS) {
                let value = column[row] * confidence;
                score += value * num(&config["abnormal_activity_weights"][factor]).unwrap_or(0.0);
                components.insert(factor.into(), json!(round(value, 4)));
            }
            output.push(json!({
                "expiration": expiration,
                "strike": option["strike"],
                "type": side,
                "moneyness_zone": option["moneyness_zone"],
                "score": round(score, 2),
                "components": components,
                "peer_count": peers.len(),
            }));
        }
    }
    Ok(output)
}

fn describe(top: &Value, factors: &[(&String, f64)], zone: &str, category: &str) -> String {
    let put = top["type"] == "put";
    let prefix = format!(
        "{} 到期、履約價 {zone} 區間的{} {} 出現{}異常上升",
        string(&top["expiration"]),
        match text(&top["moneyness_zone"], "") {
            "DEEP_OTM" => "遠虛值",
            "OTM" => "價外",
            "ATM" => "價平",
            "ITM" => "價內",
            _ => "",
        },
        if put { "Put" } else { "Call" },
        factors
            .iter()
            .take(2)
            .map(|f| factor_label(f.0))
            .collect::<Vec<_>>()
            .join("和")
    );
    match category {
        "tail_risk" => format!(
            "{prefix}，{}活動升高；是否為避險或方向押注仍需逐筆成交方向驗證",
            if put {
                "左尾（下跌）"
            } else {
                "右尾（上漲）"
            }
        ),
        "volatility" => {
            format!("{prefix}，顯示該區波動率定價偏離同類合約；不直接代表價格方向")
        }
        "liquidity" => {
            format!("{prefix}，顯示該區報價流動性較弱；不代表已有方向性資金進場")
        }
        _ => format!("{prefix}，顯示成交／持倉活動異常；僅憑快照無法判斷主動買賣方向"),
    }
}

pub fn generate(scored: &[Value], config: &Value) -> Vec<Value> {
    let limit = |k: &str| num(&config["severity_thresholds"][k]).unwrap_or(f64::INFINITY);
    let gap = num(&config["signal_grouping"]["max_strike_gap_pct"]).unwrap_or(0.0);
    let score = |c: &&Value| num(&c["score"]).unwrap_or(0.0);
    let strike = |c: &&Value| num(&c["strike"]).unwrap_or(0.0);
    let flagged = scored
        .iter()
        .filter(|c| score(c) >= limit("medium").min(limit("high")));
    let mut signals = Vec::new();
    for ((expiration, _), mut contracts) in by_side(flagged) {
        sort_asc(&mut contracts, strike);
        let mut clusters: Vec<Vec<&Value>> = Vec::new();
        for contract in contracts {
            let near = clusters.last().and_then(|c| c.last()).is_some_and(|p| {
                let previous = strike(p);
                previous != 0.0 && (strike(&contract) - previous) / previous <= gap
            });
            match clusters.last_mut() {
                Some(cluster) if near => cluster.push(contract),
                _ => clusters.push(vec![contract]),
            }
        }
        for cluster in clusters {
            let Some(top) = crate::py::max_first(cluster.iter().copied(), score) else {
                continue;
            };
            let high = cluster.iter().any(|c| score(c) >= limit("high"));
            let (low, last) = (cluster[0], cluster[cluster.len() - 1]);
            let zone = if strike(&low) == strike(&last) {
                string(&low["strike"])
            } else {
                format!("{}-{}", string(&low["strike"]), string(&last["strike"]))
            };
            let mut factors: Vec<(&String, f64)> = top["components"]
                .as_object()
                .into_iter()
                .flatten()
                .map(|(k, v)| (k, num(v).unwrap_or(0.0)))
                .collect();
            sort_desc(&mut factors, |f| f.1);
            let triggers: Vec<Value> = factors
                .iter()
                .filter(|f| f.1 > 0.0)
                .map(|(k, v)| json!({"factor": k, "label": factor_label(k), "score": round(*v, 4)}))
                .collect();
            let deep = top["moneyness_zone"] == "DEEP_OTM";
            let dominant = triggers.first().map_or("", |t| text(&t["factor"], ""));
            let (category, label) = match dominant {
                _ if deep => ("tail_risk", "尾部風險"),
                "deep_otm_surge" => ("tail_risk", "尾部風險"),
                "iv_deviation" => ("volatility", "波動率"),
                "relative_spread_width" => ("liquidity", "流動性"),
                _ => ("directional", "方向性資金流"),
            };
            let side = match (category, top["type"] == "put") {
                ("tail_risk", true) => json!("left_tail"),
                ("tail_risk", false) => json!("right_tail"),
                _ => top["type"].clone(),
            };
            signals.push(json!({
                "type": if deep { "tail_risk_change" } else { "abnormal_activity" },
                "category": category,
                "category_label": label,
                "side": side,
                "option_type": top["type"],
                "severity": if high { "high" } else { "medium" },
                "expiration": expiration,
                "strike_zone": zone,
                "triggers": triggers,
                "description": describe(top, &factors, &zone, category),
            }));
        }
    }
    signals.sort_by_key(|s| s["severity"] != "high");
    signals
}

pub fn matrix(options: &[Value], tails: &Value, scored: &[Value]) -> Value {
    let mut empty = Map::new();
    let keys = |o: &Value| (string(&o["expiration"]), string(&o["strike"]));
    for option in options {
        let (expiration, strike) = keys(option);
        empty.entry(expiration).or_insert_with(|| json!({}))[strike] =
            json!({"call": null, "put": null});
    }
    let empty = Value::Object(empty);
    let fill = |items: &[Value], value: &dyn Fn(&Value) -> Option<Value>| {
        let mut out = empty.clone();
        for item in items {
            if let (Some(v), Some(side)) = (value(item), item["type"].as_str()) {
                let (expiration, strike) = keys(item);
                out[expiration][strike][side] = v;
            }
        }
        out
    };
    let scores: HashMap<&str, &Value> = rows(tails)
        .iter()
        .filter_map(|t| Some((t["expiration"].as_str()?, t)))
        .collect();
    json!({
        "rows": "expiration",
        "columns": "strike",
        "values": {
            "iv": fill(options, &|o| Some(o["iv"].clone())),
            "open_interest": fill(options, &|o| Some(o["open_interest"].clone())),
            "volume": fill(options, &|o| Some(o["volume"].clone())),
            "relative_spread_width": fill(options, &|o| Some(json!(relative_spread(o, false)))),
            "tail_risk_score": fill(options, &|o| {
                let side = if o["type"] == "put" { "left_tail_risk_score" } else { "right_tail_risk_score" };
                (o["moneyness_zone"] == "DEEP_OTM")
                    .then(|| scores.get(o["expiration"].as_str()?).map(|t| t[side].clone()))
                    .flatten()
            }),
            "abnormal_activity_score": fill(scored, &|o| Some(o["score"].clone())),
        },
    })
}
