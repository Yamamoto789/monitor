//! Current leverage stock, signed flow and forced-flow evidence are distinct.
use super::{
    public::{CALENDAR, is_session},
    scoring::{risk_state, weighted, weighted_from},
    stats::rank,
    *,
};
use chrono::{DateTime, Datelike, NaiveTime, Utc};
use chrono_tz::America::New_York;
static RELEASES: LazyLock<V> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../config/cftc_release_calendar.json"))
        .expect("CFTC release calendar")
});

fn completed(now: DateTime<Utc>) -> Result<Date> {
    let local = now.with_timezone(&New_York);
    let mut d = local.date_naive();
    let close = CALENDAR["US_EQUITY"]["early_close"][d.to_string()]
        .as_str()
        .unwrap_or("16:00");
    if local.time() < NaiveTime::parse_from_str(close, "%H:%M").map_err(|e| e.to_string())? {
        d = d.pred_opt().ok_or("Unsupported model date")?;
    }
    while !is_session(d) {
        d = d.pred_opt().ok_or("Unsupported model date")?;
    }
    Ok(d)
}
fn age_days(s: &str, daily: bool, now: DateTime<Utc>) -> Option<i64> {
    let (d, age) = if s.len() == 10 {
        let d = date(s).ok()?;
        (
            d,
            (now.with_timezone(&New_York).date_naive() - d).num_days(),
        )
    } else {
        let t = DateTime::parse_from_rfc3339(s).ok()?;
        if t > now {
            return Some(-1);
        }
        (
            t.with_timezone(&New_York).date_naive(),
            (now - t.to_utc()).num_days(),
        )
    };
    if age < 0 || !daily {
        return Some(age);
    }
    let last = completed(now).ok()?;
    // Subtract weekday closures after counting full weeks. Long-stale provider
    // histories need not walk thousands of dates on every request.
    let span = (last - d).num_days().max(0);
    let mut sessions = 5 * (span / 7);
    for i in 1..=span % 7 {
        if (i + i64::from(d.weekday().num_days_from_monday())) % 7 < 5 {
            sessions += 1;
        }
    }
    for v in array(&CALENDAR["US_EQUITY"]["closed"]) {
        let t = date(v.as_str()?).ok()?;
        if d < t && t <= last && t.weekday().num_days_from_monday() < 5 {
            sessions -= 1
        }
    }
    Some(sessions)
}
pub fn freshness(stamp: &V, policy: &V, now: DateTime<Utc>) -> Result<V> {
    let days = |k: &str| policy[k].as_i64().ok_or_else(|| format!("Expected {k}"));
    let (fresh, warn, stale) = (
        days("fresh_days")?,
        days("warning_days")?,
        days("stale_days")?,
    );
    let s = stamp.as_str().unwrap_or_default();
    let age = age_days(s, policy["frequency"] == "daily", now);
    let (status, score, weight) = match age {
        None if s.is_empty() => ("UNAVAILABLE", 0., 0.),
        None => ("INVALID_DATE", 0., 0.),
        Some(n) if n < 0 => ("FUTURE", 0., 0.),
        Some(n) if n <= fresh => ("FRESH", 100., 1.),
        Some(n) if n <= warn => ("WARNING", 70., 0.75),
        Some(n) if n <= stale => ("STALE", 30., 0.25),
        _ => ("EXPIRED", 0., 0.),
    };
    Ok(
        json!({"score":score,"status":status,"stale":weight<0.75,"age_days":age.filter(|n|*n>=0),
        "frequency":policy["frequency"],"effective_weight_multiplier":weight,"policy":policy}),
    )
}
fn last(v: &V) -> &V {
    array(v).last().unwrap_or(&V::Null)
}
fn quality(req: &V, now: DateTime<Utc>) -> Result<V> {
    let s = &req["leverage"]["summary"];
    let policies = field(req, "freshness", &CONFIG["freshness"]);
    let retail = freshness(
        &s["retail_leverage"]["published_at"],
        &policies["finra"],
        now,
    )?;
    let summary = &s["cftc_leveraged_funds"];
    let mut cot = freshness(&summary["published_at"], &policies["cftc"], now)?;
    if let Some(d) = summary["as_of"].as_str() {
        cot["frequency"] = json!(if d >= text(&RELEASES["semiweekly_start"])? {
            "semiweekly"
        } else {
            "weekly"
        });
    }
    let etf = &req["etf"];
    let mut fund = freshness(&etf["published_at"], &policies["leveraged_etf"], now)?;
    if number(&fund["effective_weight_multiplier"])? > 0. && !etf["as_of"].is_null() {
        let observed = freshness(&etf["as_of"], &policies["leveraged_etf"], now)?;
        if number(&observed["effective_weight_multiplier"])?
            <= number(&fund["effective_weight_multiplier"])?
        {
            fund = observed;
        }
    }
    Ok(json!({"finra":retail,"cftc":cot,"leveraged_etf":fund}))
}
fn start(dates: &V) -> Result<usize> {
    let Some(last) = last(dates).as_str() else {
        return Ok(0);
    };
    let day = date(last)?;
    let cut = format!("{:04}{}", day.year() - 5, &last[4..]);
    Ok(array(dates).partition_point(|v| v.as_str().is_some_and(|d| d <= cut.as_str())))
}
pub fn now(req: &V) -> Result<DateTime<Utc>> {
    DateTime::parse_from_rfc3339(text(&req["now"])?)
        .map(|t| t.to_utc())
        .map_err(|_| "Expected now with timezone".into())
}
pub fn run(req: &V) -> Result<V> {
    let now = now(req)?;
    if req["op"] == "freshness" {
        return freshness(&req["published_at"], &req["policy"], now);
    }
    let empty = json!({});
    let lev = &req["leverage"];
    let retail = field(&lev["summary"], "retail_leverage", &empty);
    let summary = field(&lev["summary"], "cftc_leveraged_funds", &empty);
    let cot = &lev["cftc"];
    let etf = &req["etf"];
    let quality = quality(req, now)?;
    let f = number(&quality["finra"]["effective_weight_multiplier"])?;
    let c = number(&quality["cftc"]["effective_weight_multiplier"])?;
    let e = number(&quality["leveraged_etf"]["effective_weight_multiplier"])?;
    let live = if etf["status"] == "AVAILABLE" {
        etf
    } else {
        &V::Null
    };
    let stock_parts = json!({"retail_leverage_ratio":retail["percentile_10y"],"leveraged_funds_gross":last(&cot["leveragedGrossP5y"]),
        "leveraged_etf_gross_exposure":live["leverage_stock"]["gross_exposure_percentile"]});
    let stock_weights = json!({"retail_leverage_ratio":0.5*f,"leveraged_funds_gross":0.3*c,"leveraged_etf_gross_exposure":0.2*e});
    let (score, missing) = weighted(&stock_parts, &stock_weights)?;
    let stock = json!({"score":score,"level":risk_state(score),"direction":retail.get("direction").unwrap_or(&json!("UNAVAILABLE")),
        "historical_percentile":null,"as_of":retail["as_of"],"history_observations":array(&lev["finra"]["d"]).len(),
        "source":"FINRA + CFTC + configured LETF","stale":quality["finra"]["stale"]==true&&quality["cftc"]["stale"]==true,
        "components":stock_parts,"missing":missing,"effective_weights":stock_weights,"freshness":quality});

    let start = start(&cot["d"])?;
    let sample = |key: &str| array(&cot[key]).iter().skip(start).filter_map(V::as_f64);
    let gross = last(&cot["leveragedGrossChange"]).as_f64();
    let retail_change = retail["three_month_change_pct"].as_f64();
    let scale: Vec<_> = sample("leveragedGrossChange").map(f64::abs).collect();
    let flow = gross.filter(|_| !scale.is_empty()).map(|g| {
        if g == 0. {
            0.
        } else {
            rank(g.abs(), &scale).copysign(g)
        }
    });
    let mut confidence = &etf["confidence"];
    if confidence.as_object().is_none_or(|v| v.is_empty())
        && let Some(target) = array(&etf["underlyings"])
            .iter()
            .find(|v| v["underlying_key"] == etf["target_underlying_key"])
    {
        confidence = &target["confidence"];
    }
    let coverage = confidence["coverage"]
        .as_f64()
        .or_else(|| etf["capital_flow_coverage"].as_f64())
        .unwrap_or(0.);
    let source = confidence["source_quality"].as_f64().unwrap_or(1.);
    let flow_parts = json!({"finra_margin_change":retail_change.map(|v|(v*10.).clamp(-100.,100.)),
        "cftc_gross_change":flow,"letf_capital_flow":live["capital_flow_signal"]});
    let flow_weights = json!({"finra_margin_change":0.4*f,"cftc_gross_change":0.35*c,"letf_capital_flow":0.25*e*coverage*source});
    let (signal, _) = weighted_from(&flow_parts, &flow_weights, -100.)?;
    let missing: Vec<_> = flow_parts
        .as_object()
        .unwrap()
        .iter()
        .filter(|(_, v)| v.is_null())
        .map(|(k, _)| k)
        .collect();
    let direction = match signal {
        Some(s) if s > 10. => "ADDING",
        Some(s) if s < -10. => "WITHDRAWING",
        Some(_) => "STABLE",
        None => "UNAVAILABLE",
    };
    let flow = json!({"signal":signal,"direction":direction,"retail_ratio_change_3m_pct":retail_change,"leveraged_funds_gross_change_pct_oi":gross,
        "estimated_letf_net_capital_flow_usd":etf["estimated_net_capital_flow_usd"],"letf_creation_redemption_coverage":etf["capital_flow_coverage"],
        "components":flow_parts,"effective_weights":flow_weights,"missing":missing,"state_is_separate_from_confidence":true,"stale_reduces_weight_not_component_value":true});

    let reductions: Vec<_> = sample("leveragedLongChange")
        .map(|v| (-v).max(0.))
        .collect();
    let long = last(&cot["leveragedLongChange"])
        .as_f64()
        .filter(|_| c > 0.)
        .and_then(|v| {
            if v >= 0. {
                Some(0.)
            } else {
                (!reductions.is_empty()).then(|| rank(-v, &reductions))
            }
        });
    let rebalance = &live["current_day_estimated_rebalance"];
    let price = &req["price_deleveraging"];
    let parts = json!({"cftc_long_reduction":long,"volatility_stress_confirmation":price["vol_var"]["score"],
        "risk_appetite_stress_confirmation":price["risk_appetite"]["score"],"leveraged_etf_current_day_rebalance":
        if e>0. && rebalance["status"]=="AVAILABLE"{&rebalance["sell_pressure_percentile"]}else{&V::Null}});
    let (score, missing) = weighted(
        &parts,
        &json!({"cftc_long_reduction":0.35,"volatility_stress_confirmation":0.25,
        "risk_appetite_stress_confirmation":0.25,"leveraged_etf_current_day_rebalance":0.15}),
    )?;
    let forced = json!({"score":score,"level":risk_state(score),"direction":match score{Some(s)if s>=50.=>"ACTIVE",Some(_)=>"LIMITED",_=>"UNAVAILABLE"},
        "historical_percentile":null,"as_of":summary["as_of"],"history_observations":array(&cot["d"]).len(),"source":"CFTC long reduction + price stress confirmations",
        "stale":false,"components":parts,"missing":missing,"observed_forced_liquidation":false,
        "warning":"CFTC long reduction is deleveraging evidence, not proof of forced liquidation."});
    Ok(
        json!({"leverage_stock":stock,"leverage_flow":flow,"forced_flow":forced,"cftc_positioning":summary,"retail_leverage":retail}),
    )
}
