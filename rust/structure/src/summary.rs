use super::*;
use std::sync::LazyLock;
static CATALOG: LazyLock<V> = LazyLock::new(|| {
    serde_json::from_str(include_str!("catalog.json")).expect("structure catalog")
});

pub(super) struct Assembly {
    pub market: String,
    pub symbol: String,
    pub channels: V,
    pub errors: Vec<V>,
    pub now: DateTime<Utc>,
}
impl Assembly {
    fn empty(&self, spec: &V) -> V {
        let mut c = spec.clone();
        put(
            &mut c,
            json!({
                "market": self.market,
                "symbol": self.symbol,
                "status": if spec["source_type"]=="proprietary"{"proprietary_unavailable"}else{"public_unavailable"},
                "methodology_type": "interface_only",
                "frequency": "unknown",
                "as_of": null,
                "fetched_at": Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Micros, false),
                "stale_days": null,
                "current_value": null,
                "previous_value": null,
                "change": null,
                "percentile": null,
                "zscore": null,
                "peak": null,
                "baseline": null,
                "deleveraging_progress": null,
                "unit": null,
                "confidence": "none",
                "coverage_notes": [],
                "limitations": [],
                "raw_series": null,
                "derived_metrics": {}
            }),
        );
        c
    }
    fn placeholder(&self, spec: &V) -> V {
        let mut c = self.empty(spec);
        c["coverage_notes"] = json!([
            "provider contract is registered but no validated production series is configured"
        ]);
        c["limitations"] =
            json!(["No value is emitted; zero is not used as an unavailable placeholder."]);
        c
    }
    pub fn error(&mut self, id: &str, msg: &str) {
        self.errors.push(json!({"channel_id":id,"message":msg}))
    }
    pub fn set(&mut self, id: &str, values: V) {
        let spec = &CATALOG[&self.market][id];
        let mut channel = self.empty(spec);
        put(&mut channel, values);
        self.channels[id] = channel;
    }
    pub fn fail(&mut self, id: &str, method: &str, messages: V, source: Option<&str>) {
        if available(&self.channels[id]) {
            return;
        }
        let mut values = json!({"status":"error","methodology_type":method,"limitations":messages});
        if let Some(name) = source {
            values["source_name"] = json!(name);
            values["source_type"] = json!("user_supplied")
        }
        self.set(id, values)
    }
    fn finish(mut self) -> V {
        let today = self.now.date_naive();
        let mut latest = None;
        let mut as_of = V::Null;
        for (id, spec) in CATALOG[&self.market].as_object().unwrap() {
            let c = &mut self.channels[id];
            if let Some(day) = parse_day(s(&c["as_of"])) {
                if day > today {
                    self.error(id, "Observation after requested date");
                    self.channels[id] = self.placeholder(spec);
                    continue;
                }
                let age = (today - day).num_days();
                c["stale_days"] = json!(age);
                if !available(c) {
                    continue;
                }
                let freq = s(&c["frequency"]);
                if let Some(limit) =
                    threshold(freq).filter(|&limit| age > limit && c["status"] != "stale")
                {
                    let note = format!("stale_days={age} exceeds {freq} threshold {limit}");
                    c["status"] = json!("stale");
                    c["coverage_notes"]
                        .as_array_mut()
                        .unwrap()
                        .push(json!(note));
                }
                if latest.is_none_or(|old| day > old) {
                    latest = Some(day);
                    as_of = c["as_of"].clone()
                }
            }
        }
        let channels: Vec<V> = self
            .channels
            .as_object_mut()
            .unwrap()
            .values_mut()
            .map(V::take)
            .collect();
        let total = channels.len();
        let ids = |predicate: fn(&V) -> bool| {
            channels
                .iter()
                .filter(|c| predicate(c))
                .map(|c| &c["channel_id"])
                .collect::<Vec<_>>()
        };
        let live = ids(available);
        let stale = ids(|c| c["status"] == "stale");
        let missing = ids(|c| !available(c));
        let count = live.len();
        let ratio = count as f64 / total as f64;
        let aggregate =
            ratio >= 0.7 && ids(|c| c["status"] == "live").len() >= 4 && stale.is_empty();
        let status = if count == 0 {
            "UNAVAILABLE"
        } else if !stale.is_empty() || channels.iter().any(|c| c["status"] == "error") {
            "DEGRADED"
        } else if count == total {
            "COMPLETE"
        } else {
            "PARTIAL"
        };
        let confidence = if status == "COMPLETE" {
            "high"
        } else if ratio >= 0.7 && stale.is_empty() {
            "medium"
        } else if count > 0 {
            "low"
        } else {
            "none"
        };
        let single =
            self.market == US && !a(&CATALOG["INDEX_SYMBOLS"]).contains(&json!(self.symbol));
        let metadata = json!({
            "assessment_status": status,
            "available_channels": count,
            "total_channels": total,
            "coverage_ratio": ratio,
            "confidence": confidence,
            "live_channel_ids": live,
            "stale_channel_ids": stale,
            "missing_channel_ids": missing,
            "aggregate_allowed": aggregate,
            "as_of": as_of,
            "generated_at": Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Micros, false),
            "freshness_evaluated_as_of": today.to_string(),
            "symbol_scope": {
                "requested_symbol": self.symbol,
                "market_level_context": if single{"US equity-index futures basket"}else{"requested market/index"},
                "single_stock_crowding": if single{"unavailable_without_validated_short_interest_options_and_leveraged_etf_inputs"}else{"not_applicable"},
                "cftc_is_single_stock_positioning": false
            },
            "experimental_public_proxy": {
                "enabled": false,
                "components": {"FINRA":0.60,"CFTC":0.40},
                "historically_calibrated": false,
                "label": "experimental_public_proxy",
                "warning": "Not whole-market leverage pressure or JPM leverage score."
            }
        });
        let narrative = narrative(&self.market, &channels, status, count, aggregate);
        let sources: Vec<_> = channels
            .iter()
            .filter(|c| available(c))
            .map(|c| &c["source_name"])
            .collect();
        json!({
            "schema_version": "market-structure/1.0",
            "market": self.market,
            "symbol": self.symbol,
            "status": status,
            "data": {"channels":channels},
            "metadata": metadata,
            "source": sources,
            "as_of": as_of,
            "warnings": if aggregate{json!([])}else{json!(["Insufficient coverage for a whole-market deleveraging completion percentage."])},
            "limitations": narrative["limitations"],
            "errors": self.errors,
            "narrative": narrative
        })
    }
}

/// Assemble a summary at a UTC cutoff. Passing None disables public acquisition.
pub fn build_market_structure(
    root: &Path,
    market: &str,
    symbol: &str,
    providers: Option<&V>,
    now: DateTime<Utc>,
) -> Result<V> {
    let market = market.to_uppercase();
    if !matches!(market.as_str(), US | KR) {
        return Err("market-structure currently supports US_EQUITY and KR_EQUITY".into());
    }
    let symbol = if !symbol.is_empty() {
        symbol.to_uppercase()
    } else if market == US {
        "SPX".into()
    } else {
        "KOSPI".into()
    };
    let mut out = Assembly {
        market,
        symbol,
        channels: json!({}),
        errors: vec![],
        now,
    };
    for (id, spec) in CATALOG[&out.market].as_object().unwrap() {
        out.channels[id] = out.placeholder(spec)
    }
    if let Some(inputs) = providers {
        public::add(&mut out, inputs)
    }
    if let Err(e) = configured::add(&mut out, root) {
        out.error("_configured_input", &format!("configured input: {e}"))
    }
    Ok(out.finish())
}

fn change_phrase(c: &V, x: f64) -> &'static str {
    let pair = match s(&c["higher_means"]) {
        "broader_participation" => ("市場廣度改善", "市場廣度轉弱"),
        "fundamentals_improve" => ("基本面確認改善", "基本面確認轉弱"),
        "stress_worsens" => ("波動壓力惡化", "波動壓力緩和"),
        "more_open_interest" => ("未平倉量上升", "未平倉量下降"),
        "more_forced_deleveraging_pressure" => ("強制去槓桿壓力上升", "強制去槓桿壓力緩和"),
        "capacity_improves" => ("槓桿承受能力改善", "槓桿承受能力轉弱"),
        _ => match s(&c["change_semantics"]) {
            "leverage_stock" => ("槓桿存量上升", "槓桿存量收縮"),
            "capital_flow" => ("資金流入", "資金流出"),
            "stress_confirmation" => ("壓力確認走強", "壓力確認降溫"),
            "two_sided_positioning" => ("淨倉位指標上升", "淨倉位指標下降"),
            _ => ("指標上升", "指標下降"),
        },
    };
    if x > 0. { pair.0 } else { pair.1 }
}
// Match Python's signed three-significant-digit general format, including exponent padding.
fn signed(x: f64) -> String {
    let rep = format!("{x:+.2e}");
    let (base, exp) = rep.split_once('e').unwrap();
    let power = exp.parse::<i32>().unwrap();
    let trim = |v: &str| v.trim_end_matches('0').trim_end_matches('.').to_string();
    if !(-4..3).contains(&power) {
        format!("{}e{power:+03}", trim(base))
    } else if power == 2 {
        format!("{x:+.0}")
    } else {
        trim(&format!("{x:+.digits$}", digits = (2 - power) as usize))
    }
}

fn narrative(market: &str, channels: &[V], status: &str, count: usize, aggregate: bool) -> V {
    let mut result = json!({
        "language": "zh-TW",
        "observed_facts": [],
        "estimated": [],
        "proxies": [],
        "unavailable": [],
        "stale": [],
        "limitations": ["各渠道保留原生頻率與 as-of，不偽同步。","proxy 不代表 JPM Prime Book 或其他私有倉位。"],
        "implication_for_options": "槓桿資料只提供市場結構、流動性與尾部風險背景；不直接改寫期權方向概率、勝率、預期報酬或交易建議。"
    });
    let mut synthesis = format!(
        "{market} 槓桿評估為 {status}，覆蓋 {count}/{} 個渠道。",
        channels.len()
    );
    let (mut best, mut changes, mut normalized) = (None, vec![], vec![]);
    for c in channels {
        let label = s(&c["channel_name"]);
        let status = s(&c["status"]);
        let mut fact = format!("{label}：{status}");
        if let Some(x) = n(&c["percentile"]) {
            fact += &format!("，歷史分位 {:.0}%", x * 100.);
            if available(c) && x >= 0.8 && best.is_none_or(|(rank, _)| x > rank) {
                best = Some((x, label))
            }
        }
        if let Some(x) = n(&c["change"]) {
            fact += &format!("，變動 {}", signed(x));
            if available(c) && x != 0. && changes.len() < 4 {
                changes.push(format!("{label}：{} ({})", change_phrase(c, x), signed(x)))
            }
        }
        if let Some(x) = n(&c["deleveraging_progress"]) {
            fact += &format!("，渠道正常化進度 {:.0}%", x * 100.);
            if available(c) && x >= 0.8 && normalized.len() < 3 {
                normalized.push(label)
            }
        }
        let bucket = match status {
            "live" | "delayed" => "observed_facts",
            "proxy" => "proxies",
            "stale" => "stale",
            _ => "unavailable",
        };
        result[bucket].as_array_mut().unwrap().push(json!(fact));
        if matches!(s(&c["methodology_type"]), "estimated" | "model_proxy") {
            result["estimated"]
                .as_array_mut()
                .unwrap()
                .push(json!(fact))
        }
    }
    if let Some((_, label)) = best {
        synthesis += &format!("最高擁擠證據來自 {label}。")
    }
    if !changes.is_empty() {
        synthesis += &format!("{}。", changes.join("；"))
    }
    if !normalized.is_empty() {
        synthesis += &format!("接近正常化的渠道包括 {}。", normalized.join("、"))
    }
    if !aggregate {
        synthesis += "現有覆蓋不足以形成全市場去槓桿完成百分比。"
    }
    result["synthesis"] = json!(synthesis);
    result
}
