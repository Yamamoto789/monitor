//! Observation normalization, availability masking and per-fund balances.
use super::*;
use chrono::{DateTime, Datelike, FixedOffset, NaiveDate, SecondsFormat, Timelike};
pub type Time = DateTime<FixedOffset>;
pub const CONTEXT: [&str; 7] = [
    "underlying_return_today",
    "daily_sigma20",
    "rv20_annualized",
    "closing_auction_notional_usd",
    "last_30m_notional_usd",
    "last_60m_notional_usd",
    "adv20_notional_usd",
];
pub fn date(x: &str) -> Result<NaiveDate> {
    let invalid = || format!("Invalid isoformat string: '{x}'");
    if x.len() != 10
        || x.as_bytes()[4] != b'-'
        || x.as_bytes()[7] != b'-'
        || !x
            .bytes()
            .enumerate()
            .all(|(i, b)| i == 4 || i == 7 || b.is_ascii_digit())
    {
        return Err(invalid());
    }
    let year = x[..4].parse().map_err(|_| invalid())?;
    let month = x[5..7].parse().map_err(|_| invalid())?;
    let day = x[8..].parse().map_err(|_| invalid())?;
    if year == 0 {
        return Err("year 0 is out of range".into());
    }
    if !(1..=12).contains(&month) {
        return Err("month must be in 1..12".into());
    }
    NaiveDate::from_ymd_opt(year, month, day).ok_or_else(|| "day is out of range for month".into())
}

pub fn timestamp(x: &str) -> Result<Time> {
    let x = x.trim();
    if x.is_empty() {
        return Err("market timestamp is empty".into());
    }
    if x.len() == 10 {
        return Ok(date(x)?
            .and_hms_micro_opt(23, 59, 59, 999999)
            .unwrap()
            .and_utc()
            .fixed_offset());
    }
    let text = x.replace('Z', "+00:00");
    // Match the monitor's Python 3.10 ISO parser. In particular a malformed
    // time must not cause an otherwise valid date to be used as a cutoff.
    let invalid = || format!("Invalid isoformat string: '{text}'");
    let day = text.get(..10).ok_or_else(invalid)?;
    let mut clock = text
        .get(10..)
        .and_then(|rest| rest.get(rest.chars().next()?.len_utf8()..))
        .ok_or_else(invalid)?;
    let mut zone = FixedOffset::east_opt(0).unwrap();
    if let Some(pos) = clock.find(['+', '-']) {
        let offset = &clock[pos..];
        clock = &clock[..pos];
        if !matches!(offset.len(), 6 | 9) || offset.as_bytes()[3] != b':' {
            return Err(invalid());
        }
        let fields = offset[1..]
            .split(':')
            .map(|v| v.parse::<i32>().map_err(|_| invalid()))
            .collect::<Result<Vec<_>>>()?;
        if fields.len() < 2 || fields.len() > 3 {
            return Err(invalid());
        }
        let seconds = fields[0] * 3600 + fields[1] * 60 + fields.get(2).copied().unwrap_or(0);
        zone = FixedOffset::east_opt(if offset.starts_with('-') {
            -seconds
        } else {
            seconds
        })
        .ok_or_else(invalid)?;
    }
    let (clock, sub) = clock.split_once('.').unwrap_or((clock, ""));
    if !matches!(sub.len(), 0 | 3 | 6) || !sub.bytes().all(|b| b.is_ascii_digit()) {
        return Err(invalid());
    }
    let micro = if sub.is_empty() {
        0
    } else {
        sub.parse::<u32>().map_err(|_| invalid())? * if sub.len() == 3 { 1000 } else { 1 }
    };
    let mut parts = [0; 3];
    if !matches!(clock.len(), 2 | 5 | 8) {
        return Err(invalid());
    }
    for (i, v) in clock.split(':').enumerate() {
        if i >= 3 || v.len() != 2 || !v.bytes().all(|b| b.is_ascii_digit()) {
            return Err(invalid());
        }
        parts[i] = v.parse::<u32>().map_err(|_| invalid())?;
    }
    let date = date(day)?;
    let [hour, minute, second] = parts;
    if hour > 23 {
        return Err("hour must be in 0..23".into());
    }
    if minute > 59 {
        return Err("minute must be in 0..59".into());
    }
    if second > 59 {
        return Err("second must be in 0..59".into());
    }
    let time = date
        .and_hms_micro_opt(hour, minute, second, micro)
        .ok_or_else(invalid)?;
    time.and_local_timezone(zone).single().ok_or_else(invalid)
}

pub fn iso(t: Time) -> String {
    t.to_rfc3339_opts(
        if t.nanosecond() == 0 {
            SecondsFormat::Secs
        } else {
            SecondsFormat::Micros
        },
        false,
    )
}

pub fn day(row: &V) -> &str {
    let d = s(pick(row, "observation_date date"));
    d.get(..10).unwrap_or(d)
}

pub fn ticker(r: &V) -> String {
    s(pick(r, "ticker symbol")).trim().to_uppercase()
}

pub fn canonical(k: &str) -> String {
    index(&k.to_uppercase().replace("-LINKED", "")).to_owned()
}

fn index(k: &str) -> &str {
    match k {
        "S&P 500" | "SPY" | "ES" => "SPX",
        "NASDAQ-100" | "QQQ" => "NDX",
        "SOXX" | "SEMICONDUCTORS" => "SOX",
        _ => k,
    }
}

pub fn valid(r: &V, d: &str) -> bool {
    ["inception_date", "effective_from"]
        .iter()
        .all(|k| s(&r[*k]) <= d)
        && ["termination_date", "effective_to"]
            .iter()
            .all(|k| !truth(&r[*k]) || d <= s(&r[*k]))
}

pub fn quality(r: &V) -> f64 {
    match s(&r["source_quality"]) {
        "official" | "issuer" => 1.,
        "licensed" => 0.9,
        "reliable_api" => 0.85,
        "local_csv" => 0.7,
        "user_supplied" => 0.65,
        "manual" => 0.55,
        _ => 0.4,
    }
}

pub fn normalize(raw: &V) -> Result<V> {
    let mut r = raw.clone();
    let d = day(raw);
    let published = s(&raw["published_at"]).trim();
    let available = s(pick(raw, "available_at published_at")).trim();
    if date(d).is_err() || published.is_empty() || available.is_empty() {
        return Err("observation_date/date, published_at and available_at must be valid".into());
    }
    for (k, v) in [("published_at", published), ("available_at", available)] {
        r[k] = json!(iso(timestamp(v).map_err(
            |_| "published_at and available_at must be timezone-aware compatible timestamps"
        )?))
    }
    let symbol = ticker(raw);
    let key = s(pick(raw, "underlying_key underlying"))
        .trim()
        .to_uppercase();
    let key = index(&key);
    let explicit = s(&raw["underlying_class"]).trim().to_lowercase();
    let class = match explicit.as_str() {
        "index" | "single-stock" | "other" => explicit.as_str(),
        _ => match key {
            "SPX" | "NDX" | "SOX" => "index",
            "" => "other",
            _ => "single-stock",
        },
    };
    let key = if key.is_empty() { "OTHER" } else { key };
    let invalid = "ticker, underlying_key, leverage, NAV and shares must be valid";
    if symbol.is_empty() {
        return Err(invalid.into());
    }
    let lev = n(&raw["leverage"]).filter(|v| *v != 0.).ok_or(invalid)?;
    let nav = n(&raw["nav"]).filter(|v| *v > 0.).ok_or(invalid)?;
    let shares = n(&raw["shares_outstanding"])
        .filter(|v| *v >= 0.)
        .ok_or(invalid)?;
    let factor = n(&raw["split_adjustment_factor"]).unwrap_or(1.);
    if factor <= 0. {
        return Err("split_adjustment_factor must be positive".into());
    }
    for k in CONTEXT.into_iter().chain([
        "net_creation_redemption_usd",
        "free_float_market_cap_usd",
        "capital_stock_anchor_usd",
    ]) {
        r[k] = json!(n(&raw[k]))
    }
    for k in [
        "fund_name",
        "issuer",
        "volatility_source",
        "liquidity_available_at",
        "liquidity_source",
        "market_context_symbol",
        "market_context_fetched_at",
    ] {
        r[k] = raw[k].clone()
    }
    for k in [
        "volatility_as_of",
        "market_cap_as_of",
        "liquidity_observation_date",
        "inception_date",
        "termination_date",
        "effective_from",
        "effective_to",
    ] {
        let x = s(&raw[k]);
        let x = x.get(..10).unwrap_or(x);
        r[k] = if date(x).is_ok() {
            json!(x)
        } else {
            match k {
                "volatility_as_of" | "market_cap_as_of" => json!(d),
                "effective_from" => json!(r["inception_date"].as_str().unwrap_or(d)),
                _ => V::Null,
            }
        };
    }
    let alias = |k: &str, alt: &str| n(if raw[k].is_null() { &raw[alt] } else { &raw[k] });
    let source = |keys: &str| s(pick(raw, keys)).to_owned();
    put(
        &mut r,
        json!({
            "date": d,
            "observation_date": d,
            "symbol": symbol,
            "ticker": symbol,
            "underlying": key,
            "underlying_key": key,
            "underlying_class": class,
            "underlying_group": if class=="index"{format!("{key}-linked")}else{class.to_owned()},
            "leverage": lev,
            "direction": if lev>0.{"long"}else{"inverse"},
            "nav": nav,
            "shares_outstanding": shares,
            "aum_usd": n(&raw["aum_usd"]).unwrap_or(nav*shares),
            "split_adjustment_factor": factor,
            "split_adjustment": pick(raw,"split_adjustment").as_str().unwrap_or(if factor==1.{"none"}else{"provider_reported_factor"}),
            "reported_net_creation_redemption_usd": n(raw.get("reported_net_creation_redemption_usd").unwrap_or(&raw["net_creation_redemption_usd"])),
            "full_market_cap_usd": alias("full_market_cap_usd","market_cap_usd"),
            "daily_sigma20": alias("daily_sigma20","sigma_daily"),
            "source": source("source source_name"),
            "source_name": source("source_name source"),
            "source_quality": pick(raw,"source_quality").as_str().unwrap_or("unknown").trim().to_lowercase(),
            "frequency": pick(raw,"frequency").as_str().unwrap_or("daily"),
            "stale": truth(&raw["stale"]),
            "revision_status": pick(raw,"revision_status").as_str().unwrap_or("as_reported"),
            "survivorship_bias_risk": raw["survivorship_bias_risk"].is_null()||truth(&raw["survivorship_bias_risk"])
        }),
    );
    if !truth(&r["source"]) {
        r["source"] = json!("User-supplied ETF dataset");
        r["source_name"] = r["source"].clone()
    }
    Ok(r)
}

pub fn revision(row: &V) -> Result<i64> {
    if !truth(&row["revision_number"]) {
        return Ok(1);
    }
    n(&row["revision_number"]).map(|x| x as i64).ok_or_else(|| {
        format!(
            "invalid literal for int() with base 10: '{}'",
            s(&row["revision_number"])
        )
    })
}

pub fn is_session(d: NaiveDate, holidays: &V) -> bool {
    d.weekday().num_days_from_monday() < 5
        && !a(&holidays["US_EQUITY"]["closed"])
            .iter()
            .any(|v| v == &d.to_string())
}

fn missed(prev: &V, cur: &V, holidays: &V) -> bool {
    let mut next = date(day(prev)).unwrap().succ_opt().unwrap();
    let end = date(day(cur)).unwrap();
    while next < end {
        if is_session(next, holidays) {
            return true;
        }
        next = next.succ_opt().unwrap()
    }
    false
}

fn balance(r: &mut V, prev: Option<&V>, capital: &mut f64, holidays: &V) {
    let shares = f(&r["shares_outstanding"]);
    let nav = f(&r["nav"]);
    let split = f(&r["split_adjustment_factor"]);
    let reported = n(&r["reported_net_creation_redemption_usd"]);
    let prior = prev.map(|p| f(&p["shares_outstanding"]));
    let expected = prior.map(|x| x * split);
    let economic = expected.filter(|_| reported.is_none()).map(|x| shares - x);
    let flow = reported.or_else(|| economic.map(|x| x * nav));
    let mut method = if reported.is_some() {
        "reported_net_creation_redemption"
    } else if prev.is_none() {
        "unavailable_no_prior_observation"
    } else if split == 1. {
        "delta_shares_times_current_nav"
    } else {
        "split_adjusted_shares_change_times_nav"
    };
    let mut attribution = json!({
        "aum_change_usd": null,
        "investor_capital_flow_usd": flow,
        "market_return_effect_usd": null,
        "residual_usd": null,
        "residual_label": "fees / distributions / timing / data residual",
        "status": "UNAVAILABLE"
    });
    let mut market = None;
    let mut daily = flow;
    if let Some(p) = prev {
        let amount = flow.unwrap();
        *capital += amount;
        let change = f(&r["aum_usd"]) - f(&p["aum_usd"]);
        let ret = nav * split / f(&p["nav"]) - 1.;
        let effect = f(&p["aum_usd"]) * ret;
        market = expected.map(|x| x * (nav - f(&p["nav"]) / split));
        put(
            &mut attribution,
            json!({
                "aum_change_usd": change,
                "fund_nav_return": ret,
                "market_return_effect_usd": effect,
                "residual_usd": change-amount-effect,
                "status": "AVAILABLE"
            }),
        );
        if reported.is_none() && missed(p, r, holidays) {
            r["gap_flow_usd"] = json!(amount);
            daily = None;
            method = "multi_session_change"
        }
    }
    put(
        r,
        json!({
            "shares_change": prior.map(|x|shares-x),
            "expected_shares_after_split": expected,
            "economic_shares_change": economic,
            "estimated_net_capital_flow_usd": daily,
            "capital_flow_method": method,
            "aum_change_usd": attribution["aum_change_usd"],
            "estimated_market_effect_usd": market,
            "aum_attribution": attribution,
            "aum_attribution_residual_usd": attribution["residual_usd"],
            "capital_stock_usd": *capital
        }),
    );
}

pub fn mask_future_context(r: &mut V, cutoff: Time) -> Result<()> {
    for (stamp, keys) in [
        ("market_context_fetched_at", &CONTEXT[..]),
        ("liquidity_available_at", &CONTEXT[3..]),
    ] {
        if truth(&r[stamp]) && timestamp(s(&r[stamp]))? > cutoff {
            for k in keys {
                r[*k] = V::Null
            }
        }
    }
    Ok(())
}
type FundHistory = BTreeMap<String, ((Time, i64), V)>;
type Daily = BTreeMap<String, Vec<V>>;
pub fn snapshots(rows: &[V], cutoff: Time, holidays: &V) -> Result<BTreeMap<String, Daily>> {
    let end = cutoff.date_naive().to_string();
    let mut funds: BTreeMap<String, FundHistory> = BTreeMap::new();
    for raw in rows {
        let mut r = normalize(raw)?;
        let available = timestamp(s(&r["available_at"]))?;
        if available > cutoff || day(&r) > end.as_str() || !valid(&r, day(&r)) {
            continue;
        }
        mask_future_context(&mut r, cutoff)?;
        let rank = (available, revision(&r)?);
        let history = funds.entry(ticker(&r)).or_default();
        if history.get(day(&r)).is_none_or(|(old, _)| rank >= *old) {
            history.insert(day(&r).to_owned(), (rank, r));
        }
    }
    let mut daily = Daily::new();
    for history in funds.into_values() {
        let first = &history.first_key_value().unwrap().1.1;
        let anchor = n(&first["capital_stock_anchor_usd"]);
        let mut capital = anchor.unwrap_or(f(&first["aum_usd"]));
        let mut prev = None;
        for (d, (_, mut r)) in history {
            balance(&mut r, prev.as_ref(), &mut capital, holidays);
            r["capital_stock_anchor_method"] = json!(if anchor.is_some() {
                "PROVIDER_REPORTED_CAPITAL_STOCK"
            } else {
                "FIRST_OBSERVED_AUM_PROXY"
            });
            prev = Some(r.clone());
            daily.entry(d).or_default().push(r)
        }
    }
    // preserve order of first appearance, including when new funds join later
    let mut latest = serde_json::Map::new();
    let mut out = BTreeMap::<String, Daily>::new();
    for (d, group) in daily {
        let mut keys = BTreeSet::new();
        for r in group {
            keys.insert(s(&r["underlying_key"]).to_owned());
            latest.insert(ticker(&r), r);
        }
        for key in keys {
            let rows=latest.values().filter(|r|r["underlying_key"]==key&&valid(r,&d)).map(|r|{
                let mut row=r.clone();
                if day(r)!=d{for k in CONTEXT{row[k]=V::Null}put(&mut row,json!({"estimated_net_capital_flow_usd":null,"stale":true,"carried_forward":true}))}row
            }).collect();
            out.entry(key).or_default().insert(d.clone(), rows);
        }
    }
    Ok(out)
}
