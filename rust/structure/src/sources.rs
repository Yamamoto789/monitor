//! Offline public-provider transformations.
use super::*;
pub(super) fn clean_date(value: &V) -> Option<String> {
    let text = if value.is_number() {
        value.to_string()
    } else {
        value.as_str()?.to_string()
    };
    if text.is_empty() {
        return None;
    }
    if text.len() == 8 && text.bytes().all(|b| b.is_ascii_digit()) {
        Some(format!("{}-{}-{}", &text[..4], &text[4..6], &text[6..]))
    } else {
        Some(text)
    }
}
/// Convert newest-first FINRA monthly observations (USD, already scaled) into metric records.
pub fn finra(rows: &[V], market_cap: Num) -> Result<Vec<V>> {
    let latest = rows
        .first()
        .ok_or("FINRA margin 頁面沒有找到可解析的月度資料列")?;
    let debit = |r: &V| -> Result<f64> {
        let amount = |field: &str| n(&r[field]).ok_or_else(|| format!("invalid FINRA {field}"));
        Ok(amount("debit_balance_usd")?
            - amount("cash_free_credit_usd")?
            - amount("margin_free_credit_usd")?)
    };
    let current = debit(latest)?;
    let history = rows[1..]
        .iter()
        .rev()
        .map(debit)
        .collect::<Result<Vec<_>>>()?;
    let mut common = json!({
        "participant": "retail_and_customer_margin",
        "channel": "margin_accounts",
        "as_of": latest["as_of"],
        "frequency": "monthly",
        "source_id": "finra_margin",
        "observed_or_proxy": "observed_aggregate",
        "risk_direction": "higher_is_more_leveraged",
        "limitations": ["月頻聚合資料，不代表即時 margin call。","FINRA 提醒月份變動也可能受會員申報方法調整影響。"]
    });
    let mut net = common.clone();
    put(
        &mut net,
        json!({
            "metric_id": "finra.customer_net_debit_usd",
            "value": current,
            "unit": "USD",
            "history": history,
            "components": {
                "debit_balance_usd": latest["debit_balance_usd"],
                "cash_free_credit_usd": latest["cash_free_credit_usd"],
                "margin_free_credit_usd": latest["margin_free_credit_usd"]
            }
        }),
    );
    let mut obs = vec![net];
    if let Some(cap) = market_cap {
        if cap <= 0. {
            return Err("market_cap_usd 必須大於 0".into());
        }
        common["limitations"]
            .as_array_mut()
            .unwrap()
            .push(json!("市場市值是外部輸入，必須核對日期與股票宇宙。"));
        put(
            &mut common,
            json!({
                "metric_id": "finra.customer_net_debit_to_market_cap",
                "value": current/cap,
                "unit": "ratio",
                "numerator": current,
                "denominator": cap,
                "observed_or_proxy": "derived_from_observed_aggregate"
            }),
        );
        obs.push(common)
    }
    Ok(obs)
}
/// Convert KimPremium summary and aligned series columns into positioning records.
pub fn korea(summary: &V, series: &V) -> Result<Vec<V>> {
    let data = series.get("data").unwrap_or(series);
    let days = data["d"]
        .as_array()
        .ok_or("KimPremium series 缺少 columnar data.d")?;
    let date = clean_date(days.last().ok_or("KimPremium series 沒有資料列")?);
    for (key, v) in data.as_object().unwrap() {
        if a(v).len() != days.len() {
            return Err(format!("KimPremium series 欄位長度不一致: {key}"));
        }
    }
    let common = json!({
        "as_of": date,
        "frequency": "daily",
        "source_id": "kimpremium_public_api",
        "observed_or_proxy": "secondary_publisher_aggregate",
        "risk_direction": "higher_is_more_leveraged",
        "source_lineage": {
            "publisher": "KimPremium public API",
            "claimed_original_sources": ["KOFIA FreeSIS","KSD SEIBro","Naver Finance"]
        },
        "limitations": ["這是 KimPremium 公開 API 的二次發布，不是本專案直接連接 KOFIA、KSD 或 Naver。","不同底層序列可能有不同發布時點；保留 API 的共同 as-of，不推定盤中同步。","此組指標描述韓國散戶融資結構，不應直接套用到散戶占比較低的市場。"]
    });
    let last = |k: &str| a(&data[k]).last().and_then(n);
    let history = |k: &str| {
        let vs = a(&data[k]);
        vs[vs.len().saturating_sub(2520)..vs.len().saturating_sub(1)]
            .iter()
            .filter_map(n)
            .collect::<Vec<_>>()
    };
    let (r2, fin, dep, p10) = (last("r2"), last("fin"), last("dep"), last("p10"));
    let mut margin = common.clone();
    put(
        &mut margin,
        json!({
            "metric_id": "kr.retail_margin_to_deposits",
            "participant": "korea_retail_margin_accounts",
            "channel": "margin_financing",
            "value": r2.map(|v|v/100.),
            "unit": "ratio",
            "numerator": fin,
            "denominator": dep,
            "history": history("r2").iter().map(|v|v/100.).collect::<Vec<_>>(),
            "provider_percentile_10y": p10.map(|v|v/100.),
            "components": {
                "margin_financing_trillion_krw": fin,
                "investor_deposits_trillion_krw": dep,
                "reported_r2_percent": r2,
                "reported_10y_percentile": p10
            }
        }),
    );
    let mut rows = vec![margin];
    let retail = "korea_retail_margin_accounts";
    for (field, id, participant, channel, unit, scale, direction) in [
        (
            "fin",
            "kr.margin_financing_balance",
            retail,
            "margin_financing",
            "trillion_KRW",
            1.,
            "higher_is_more_leveraged",
        ),
        (
            "dep",
            "kr.investor_deposits",
            "korea_retail_cash",
            "funding_capacity",
            "trillion_KRW",
            1.,
            "higher_is_more_funding_capacity",
        ),
        (
            "liq",
            "kr.forced_liquidation_daily",
            retail,
            "forced_liquidation",
            "hundred_million_KRW",
            1.,
            "higher_is_more_stress",
        ),
        (
            "liqR",
            "kr.forced_liquidation_to_unsettled",
            retail,
            "forced_liquidation",
            "ratio",
            0.01,
            "higher_is_more_stress",
        ),
        (
            "r1",
            "kr.margin_to_market_cap_total",
            retail,
            "market_capacity",
            "ratio",
            0.01,
            "higher_is_more_leveraged",
        ),
        (
            "r1p",
            "kr.kospi_margin_to_market_cap",
            retail,
            "market_capacity",
            "ratio",
            0.01,
            "higher_is_more_leveraged",
        ),
        (
            "r1q",
            "kr.kosdaq_margin_to_market_cap",
            retail,
            "market_capacity",
            "ratio",
            0.01,
            "higher_is_more_leveraged",
        ),
        (
            "mg",
            "kr.kospi_market_cap_to_gdp",
            "korea_equity_market",
            "valuation",
            "ratio",
            0.01,
            "higher_is_more_expensive",
        ),
        (
            "util",
            "kr.credit_supply_to_broker_equity",
            "korea_brokers",
            "credit_supply_capacity",
            "ratio",
            0.01,
            "higher_is_less_spare_capacity",
        ),
    ] {
        let Some(latest) = last(field) else { continue };
        let mut obs = common.clone();
        put(
            &mut obs,
            json!({
                "metric_id": id,
                "participant": participant,
                "channel": channel,
                "value": latest*scale,
                "unit": unit,
                "risk_direction": direction,
                "history": history(field).iter().map(|v|v*scale).collect::<Vec<_>>(),
                "history_window": "2520_trading_days_max"
            }),
        );
        if field == "r1"
            && let Some(cap) = last("mcap")
        {
            put(
                &mut obs,
                json!({
                    "numerator": fin,
                    "denominator": cap,
                    "components": {"margin_financing_trillion_krw":fin,"equity_market_cap_trillion_krw":cap}
                }),
            )
        }
        rows.push(obs)
    }
    let thermo = &summary["leverage_thermometer"];
    if let Some(x) = n(&thermo["value"]) {
        let mut obs = common.clone();
        obs["limitations"].as_array_mut().unwrap().extend([json!("槓桿 ETF 修正以現存 ETF universe 與錨定日累計申贖估計，存在 survivorship bias，宜視為下限。"),json!("40%／45% 是 KimPremium 的韓國市場監控門檻，不是跨市場通用風險閾值。")]);
        put(
            &mut obs,
            json!({
                "metric_id": "kr.retail_leverage_thermometer",
                "participant": "korea_retail_leveraged_products",
                "channel": "margin_and_leveraged_etf",
                "as_of": clean_date(&thermo["asof"]).or(date),
                "value": x/100.,
                "unit": "ratio",
                "components": {
                    "reported_percent": x,
                    "borrowing_weighted_percent": n(&thermo["weighted"]),
                    "anchor": clean_date(&thermo["anchor"]),
                    "formula": thermo["note"]
                }
            }),
        );
        rows.push(obs)
    }
    let liq = &summary["forced_liquidation"];
    if let Some(x) = n(&liq["liq_5d_bn_krw"]) {
        let mut obs = common;
        put(
            &mut obs,
            json!({
                "metric_id": "kr.forced_liquidation_5d_mean",
                "participant": retail,
                "channel": "forced_liquidation",
                "value": x,
                "unit": "hundred_million_KRW",
                "provider_percentile": n(&liq["pct_rank"]).map(|v|v/100.)
            }),
        );
        rows.push(obs)
    }
    Ok(rows)
}
/// Aggregate selected TFF contracts by report date before normalizing by open interest.
/// For historical reports, use the trailing five calendar years excluding the current report.
pub fn cftc(rows: &[V], semiweekly_start: &str, historical: bool) -> Result<Vec<V>> {
    use std::collections::BTreeMap;
    let mut groups: BTreeMap<&str, (Vec<&str>, [f64; 7])> = BTreeMap::new();
    for row in rows {
        let day = default_str(&row["as_of"], s(&row["report_date"]));
        let name = s(&row["market_name"]).trim();
        if day.is_empty() || name.is_empty() {
            continue;
        }
        let fields = [
            "open_interest",
            "asset_long",
            "asset_short",
            "asset_spread",
            "leveraged_long",
            "leveraged_short",
            "leveraged_spread",
        ];
        let Some(values) = fields
            .map(|k| n(&row[k]))
            .into_iter()
            .collect::<Option<Vec<_>>>()
        else {
            continue;
        };
        if values[0] == 0. {
            continue;
        }
        let (contracts, totals) = groups.entry(day).or_default();
        contracts.push(name);
        for (sum, x) in totals.iter_mut().zip(values) {
            *sum += x
        }
    }
    let Some((&day, (contracts, [oi, al, ash, asp, ll, ls, lsp]))) = groups.last_key_value() else {
        return Err(if historical {
            "CFTC historical aggregate is empty"
        } else {
            "CFTC 多合約聚合後無有效資料"
        }
        .into());
    };
    let year = day
        .get(..4)
        .and_then(|t| t.parse::<i32>().ok())
        .ok_or("invalid CFTC report date")?;
    let cutoff = format!("{:04}{}", year - 5, &day[4..]);
    let ratios = |[oi, al, ash, _, ll, ls, _]: [f64; 7]| {
        [
            (al - ash) / oi,
            (ll - ls) / oi,
            ((al - ash) + (ll - ls)) / oi,
        ]
    };
    let values = ratios([*oi, *al, *ash, *asp, *ll, *ls, *lsp]);
    let mut output = vec![];
    for (i, (metric, participant)) in [
        (
            "cftc.asset_manager_net_to_oi",
            "asset_manager_institutional",
        ),
        ("cftc.leveraged_funds_net_to_oi", "leveraged_funds"),
        (
            "cftc.asset_manager_plus_leveraged_net_to_oi",
            "institutional_and_leveraged_funds",
        ),
    ]
    .into_iter()
    .enumerate()
    {
        let mut obs = json!({
            "metric_id": metric,
            "participant": participant,
            "channel": "equity_index_futures",
            "value": values[i],
            "as_of": day,
            "frequency": if day>=semiweekly_start{"semiweekly"}else{"weekly"},
            "unit": "ratio_of_open_interest",
            "source_id": if historical{"cftc_historical_tff"}else{"cftc_tff"},
            "observed_or_proxy": "public_futures_positioning_proxy",
            "risk_direction": "two_sided_crowding",
            "contracts": contracts,
            "components": {
                "gross_long_to_oi": (al+ll)/oi,
                "gross_short_to_oi": (ash+ls)/oi,
                "spread_to_oi": (asp+lsp)/oi,
                "open_interest": oi
            }
        });
        if historical {
            let hist: Vec<_> = groups
                .iter()
                .filter(|(date, _)| **date > cutoff.as_str() && **date < day)
                .map(|(_, (_, v))| ratios(*v)[i])
                .collect();
            let (p, z) = math::rank(values[i], &hist);
            put(
                &mut obs,
                json!({
                    "history": hist,
                    "historical_percentile": p,
                    "zscore": z,
                    "limitations": ["Multi-index public futures proxy; not JPM Prime Book leverage.","CFTC positions follow the COT release calendar and are not intraday."]
                }),
            );
            if i == 2 {
                obs["equity_ls_beta_proxy"] = json!(z.map(|x| (0.5 + x / 6.).clamp(0., 1.)))
            }
        } else {
            obs["limitations"] = json!([
                "多股指合約聚合的公開期貨代理，不是 JPM Prime Book。",
                "這是市場層級背景，不是任一單股的 CFTC 倉位。"
            ]);
            if i == 2 {
                put(
                    &mut obs,
                    json!({"zscore":null,"historical_percentile":null,"equity_ls_beta_proxy":null}),
                )
            }
        }
        output.push(obs)
    }
    Ok(output)
}
/// Read a trusted positioning CSV stream. The HTTP route never accepts caller-selected paths.
pub fn positioning_csv(reader: impl std::io::Read) -> Result<Vec<V>> {
    let mut csv = csv::ReaderBuilder::new().flexible(true).from_reader(reader);
    let header = csv.headers().map_err(|e| e.to_string())?.clone();
    let mut groups: indexmap::IndexMap<String, Vec<V>> = Default::default();
    for record in csv.records() {
        let record = record.map_err(|e| e.to_string())?;
        let row: V = header
            .iter()
            .enumerate()
            .map(|(i, key)| (key.to_string(), json!(record.get(i))))
            .collect();
        groups
            .entry(s(&row["metric_id"]).into())
            .or_default()
            .push(row);
    }
    if groups.is_empty() {
        return Err("positioning CSV 沒有資料列".into());
    }
    let missing: Vec<_> = ["as_of", "channel", "metric_id", "participant", "value"]
        .into_iter()
        .filter(|key| !header.iter().any(|v| v == *key))
        .collect();
    if !missing.is_empty() {
        return Err(format!("positioning CSV 缺少欄位: {}", missing.join(", ")));
    }
    let number = |v: &V| -> Result<V> {
        if s(v).is_empty() {
            return Ok(V::Null);
        }
        s(v).trim()
            .parse::<f64>()
            .map(|v| json!(v))
            .map_err(|_| format!("could not convert string to float: '{}'", s(v)))
    };
    let mut result = vec![];
    for mut group in groups.into_values() {
        group.sort_by(|x, y| s(&x["as_of"]).cmp(s(&y["as_of"])));
        let mut latest = group.pop().unwrap();
        for key in ["value", "numerator", "denominator", "peak", "baseline"] {
            if latest.get(key).is_some() {
                latest[key] = number(&latest[key])?
            }
        }
        for (key, default) in [
            ("source_id", "user_supplied_csv"),
            ("frequency", "unknown"),
            ("unit", "ratio"),
            ("observed_or_proxy", "user_supplied"),
            ("risk_direction", "context_only"),
        ] {
            if s(&latest[key]).is_empty() {
                latest[key] = json!(default)
            }
        }
        latest["limitations"] = json!(
            s(&latest["limitations"])
                .split('|')
                .filter(|t| !t.is_empty())
                .collect::<Vec<_>>()
        );
        latest["history"] = json!(
            group
                .iter()
                .filter(|v| !s(&v["value"]).is_empty())
                .map(|v| number(&v["value"]))
                .collect::<Result<Vec<_>>>()?
        );
        result.push(latest)
    }
    Ok(result)
}

/// Select the largest open-interest contract per index family in an official TFF text file.
/// Historical inputs have named columns and retain one contract per family *per date*.
/// The current weekly file is headerless. Decompression and transport belong to the host.
pub fn tff_contracts(reader: impl std::io::Read, historical: bool) -> Result<Vec<V>> {
    const FAMILIES: [&str; 3] = [
        "S&P 500 CONSOLIDATED",
        "NASDAQ-100 CONSOLIDATED",
        "DJIA CONSOLIDATED",
    ];
    const COLUMNS: [(&str, usize, &str); 7] = [
        ("open_interest", 7, "Open_Interest_All"),
        ("asset_long", 11, "Asset_Mgr_Positions_Long_All"),
        ("asset_short", 12, "Asset_Mgr_Positions_Short_All"),
        ("asset_spread", 13, "Asset_Mgr_Positions_Spread_All"),
        ("leveraged_long", 14, "Lev_Money_Positions_Long_All"),
        ("leveraged_short", 15, "Lev_Money_Positions_Short_All"),
        ("leveraged_spread", 16, "Lev_Money_Positions_Spread_All"),
    ];
    let mut csv = csv::ReaderBuilder::new()
        .flexible(true)
        .has_headers(historical)
        .from_reader(reader);
    let headers = csv.headers().map_err(|e| e.to_string())?.clone();
    let index = |raw: usize, name: &str| {
        if historical {
            headers.iter().position(|h| h == name)
        } else {
            Some(raw)
        }
    };
    let name_index = index(0, "Market_and_Exchange_Names");
    let date_index = index(2, "Report_Date_as_YYYY-MM-DD");
    let fields = COLUMNS.map(|(k, i, col)| (k, index(i, col)));
    let mut selected: std::collections::BTreeMap<(usize, String), V> = Default::default();
    for record in csv.records() {
        let row = record.map_err(|e| e.to_string())?;
        if !historical && row.len() < 87 {
            continue;
        }
        let field = |i: Option<usize>| i.and_then(|i| row.get(i)).unwrap_or("").trim();
        let market = field(name_index);
        let upper = market.to_uppercase();
        let Some(family) = FAMILIES.iter().position(|k| upper.contains(k)) else {
            continue;
        };
        let date = field(date_index);
        if historical && date.is_empty() {
            continue;
        }
        let mut item = json!({"market_name":market});
        if historical {
            item["as_of"] = json!(date)
        } else {
            item["report_date"] = json!(date);
            item["contract_code"] = json!(field(Some(3)))
        }
        for (key, col) in fields {
            let raw = field(col);
            item[key] = if historical {
                json!(raw.parse::<f64>().ok().filter(|v| v.is_finite()))
            } else {
                json!(raw.parse::<i64>().ok())
            };
        }
        let Some(oi) = n(&item["open_interest"]).filter(|x| *x != 0.) else {
            continue;
        };
        if historical && fields.iter().any(|(k, _)| item[k].is_null()) {
            continue;
        }
        let group = (
            family,
            if historical {
                date.into()
            } else {
                String::new()
            },
        );
        if selected
            .get(&group)
            .is_none_or(|prev| n(&prev["open_interest"]).is_none_or(|old| oi > old))
        {
            selected.insert(group, item);
        }
    }
    if selected.is_empty() {
        return Err(if historical {
            "CFTC 美國股指多合約歷史無有效資料"
        } else {
            "CFTC TFF 找不到美國主要股指合約"
        }
        .into());
    }
    Ok(selected.into_values().collect())
}
