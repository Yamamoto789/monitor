//! Interpret provider-native v3 envelopes, exchange-local timestamps and condition codes.
use crate::{Result, Value, json};
use chrono::{DateTime, Duration, NaiveDate, SecondsFormat, TimeZone, Utc};
use chrono_tz::America::New_York;
use serde_json::Map;

fn text(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        _ => value.to_string(),
    }
}

fn rows(payload: &Value) -> Vec<Value> {
    let body = payload.get("response").unwrap_or(payload);
    let data = body.as_array().or_else(|| {
        ["data", "records", "results"]
            .iter()
            .find_map(|k| body[k].as_array().filter(|a| !a.is_empty()))
    });
    let Some(data) = data else { return Vec::new() };
    if data.iter().any(|row| row["data"].is_array()) {
        return data
            .iter()
            .flat_map(|group| {
                group["data"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(|row| {
                        let mut fields = group["contract"].as_object().cloned().unwrap_or_default();
                        fields.extend(row.as_object()?.clone());
                        Some(Value::Object(fields))
                    })
            })
            .collect();
    }
    let columns = [
        &body["header"]["format"],
        &body["header"]["columns"],
        &payload["header"]["format"],
        &payload["header"]["columns"],
        &payload["format"],
    ]
    .into_iter()
    .find_map(Value::as_array);
    data.iter()
        .filter_map(|row| {
            if row.is_object() {
                return Some(row.clone());
            }
            let fields: Map<_, _> = columns?
                .iter()
                .zip(row.as_array()?)
                .filter_map(|(k, v)| Some((k.as_str()?.into(), v.clone())))
                .collect();
            Some(Value::Object(fields))
        })
        .collect()
}

fn parse_stamp(value: &Value, endpoint: &str) -> Result<DateTime<Utc>> {
    if let Some(n) = value.as_f64() {
        let divisor = if n > 1e16 {
            1e9
        } else if n > 1e13 {
            1e6
        } else if n > 1e10 {
            1e3
        } else {
            1.
        };
        return DateTime::from_timestamp_micros((n / divisor * 1e6).round() as i64)
            .ok_or_else(|| "invalid ThetaData epoch".into());
    }
    crate::normalize::instant(
        value.as_str().unwrap_or("").trim(),
        (endpoint == super::ENDPOINT).then_some("America/New_York"),
        "ThetaData",
    )
}

type Stamp = (Option<DateTime<Utc>>, Value, Option<&'static str>);

fn timestamp(row: &Value, keys: &[&str], date: &str, endpoint: &str) -> Result<Stamp> {
    let documented = (endpoint == super::ENDPOINT).then_some("America/New_York");
    for key in keys {
        let v = &row[key];
        if v.is_number() || v.as_str().is_some_and(|s| !s.is_empty()) {
            return Ok((Some(parse_stamp(v, endpoint)?), v.clone(), documented));
        }
    }
    let ms = row.get("ms_of_day").unwrap_or(&row["ms"]);
    if let Some(n) = ms.as_f64() {
        let supplied = text(&row["date"]);
        let local_date = if supplied.is_empty() { date } else { &supplied };
        let day = NaiveDate::parse_from_str(&local_date.replace('-', ""), "%Y%m%d")
            .map_err(|_| "invalid ThetaData session date")?;
        let local = day
            .and_hms_opt(0, 0, 0)
            .unwrap()
            .checked_add_signed(Duration::microseconds((n * 1000.).round() as i64))
            .ok_or("invalid ThetaData time")?;
        let stamp = New_York
            .from_local_datetime(&local)
            .earliest()
            .ok_or("invalid local ThetaData time")?
            .with_timezone(&Utc);
        return Ok((Some(stamp), ms.clone(), Some("America/New_York")));
    }
    Ok((None, Value::Null, documented))
}

fn iso(stamp: DateTime<Utc>) -> String {
    let precision = if stamp.timestamp_subsec_micros() == 0 {
        SecondsFormat::Secs
    } else {
        SecondsFormat::Micros
    };
    stamp.to_rfc3339_opts(precision, true)
}

fn condition(code: i64) -> Option<(&'static str, &'static [&'static str])> {
    Some(match code {
        95 => ("INTERMARKET_SWEEP", &["ISO", "INTERMARKET_SWEEP"]),
        125 => ("SINGLE_LEG_AUCTION_NON_ISO", &["AUCTION"]),
        126 => (
            "SINGLE_LEG_AUCTION_ISO",
            &["AUCTION", "ISO", "INTERMARKET_SWEEP"],
        ),
        127 => ("SINGLE_LEG_CROSS_NON_ISO", &["CROSS"]),
        128 => (
            "SINGLE_LEG_CROSS_ISO",
            &["CROSS", "ISO", "INTERMARKET_SWEEP"],
        ),
        130 => ("MULTI_LEG_AUTOELEC_TRADE", &["MULTI_LEG"]),
        131 => ("MULTI_LEG_AUCTION", &["MULTI_LEG", "AUCTION"]),
        132 => ("MULTI_LEG_CROSS", &["MULTI_LEG", "CROSS"]),
        133 => ("MULTI_LEG_FLOOR_TRADE", &["MULTI_LEG", "FLOOR"]),
        134 => ("ML_AUTO_ELEC_TRADE_AGSL", &["MULTI_LEG"]),
        135 => ("STOCK_OPTIONS_AUCTION", &["MULTI_LEG", "AUCTION"]),
        136 => ("ML_AUCTION_AGSL", &["MULTI_LEG", "AUCTION"]),
        137 => ("ML_FLOOR_TRADE_AGSL", &["MULTI_LEG", "FLOOR"]),
        138 => ("STK_OPT_AUTO_ELEC_TRADE", &["MULTI_LEG"]),
        139 => ("STOCK_OPTIONS_CROSS", &["MULTI_LEG", "CROSS"]),
        140 => ("STOCK_OPTIONS_FLOOR_TRADE", &["MULTI_LEG", "FLOOR"]),
        141 => ("STK_OPT_AE_TRD_AGSL", &["MULTI_LEG"]),
        142 => ("STK_OPT_AUCTION_AGSL", &["MULTI_LEG", "AUCTION"]),
        143 => ("STK_OPT_FLOOR_TRADE_AGSL", &["MULTI_LEG", "FLOOR"]),
        144 => ("ML_FLOOR_TRADE_OF_PP", &["MULTI_LEG", "FLOOR"]),
        _ => return None,
    })
}

fn conditions(row: &Value) -> (Vec<Value>, Vec<String>) {
    let mut details = Vec::new();
    let mut canonical = Vec::new();
    for key in [
        "condition",
        "ext_condition1",
        "ext_condition2",
        "ext_condition3",
        "ext_condition4",
    ] {
        let supplied = &row[key];
        let value = text(supplied);
        if value.is_empty() || value == "255" {
            continue;
        }
        if let Some(code) = supplied.as_i64().or_else(|| value.parse().ok()) {
            let mapping = condition(code);
            details
                .push(json!({"code":code,"name":mapping.map(|m|m.0),"mapped":mapping.is_some()}));
            if let Some((_, tags)) = mapping {
                for tag in tags {
                    if !canonical.iter().any(|s| s == tag) {
                        canonical.push((*tag).to_owned());
                    }
                }
            }
        } else {
            let name = value.trim().to_ascii_uppercase();
            details.push(json!({"code":supplied,"name":name,"mapped":false}));
            if matches!(
                name.as_str(),
                "ISO" | "INTERMARKET_SWEEP" | "AUCTION" | "CROSS"
            ) && !canonical.contains(&name)
            {
                canonical.push(name);
            }
        }
    }
    (details, canonical)
}

pub(super) fn convert(raw: &Value) -> Result<Vec<Value>> {
    let req = &raw["request"];
    let endpoint = req["endpoint"].as_str().unwrap_or(super::ENDPOINT);
    let date = req["date"]
        .as_str()
        .or_else(|| req["start_date"].as_str())
        .unwrap_or("19700101");
    let received = raw
        .get("fetched_at")
        .filter(|v| !v.is_null())
        .map(|v| parse_stamp(v, endpoint))
        .transpose()?;
    let mut output = Vec::new();
    for row in rows(raw.get("payload").unwrap_or(raw)) {
        let field = |key: &str, alias: &str| row.get(key).unwrap_or(&row[alias]).clone();
        let mut exp = [&row["expiration"], &row["exp"], &req["expiration"]]
            .into_iter()
            .map(text)
            .find(|s| !s.is_empty())
            .unwrap_or_default();
        if exp.len() == 8 && exp.bytes().all(|c| c.is_ascii_digit()) {
            exp = format!("{}-{}-{}", &exp[..4], &exp[4..6], &exp[6..]);
        }
        let Some(strike) = row.get("strike").unwrap_or(&req["strike"]).as_f64() else {
            continue;
        };
        let right = match row["right"]
            .as_str()
            .or_else(|| req["right"].as_str())
            .unwrap_or("both")
            .trim()
            .to_ascii_lowercase()
            .as_str()
        {
            "p" | "put" => "put",
            "c" | "call" => "call",
            "both" | "*" => continue,
            _ => return Err("invalid ThetaData contract right".into()),
        };
        let (Some(price), Some(size)) = (
            field("price", "trade_price").as_f64(),
            field("size", "trade_size").as_f64(),
        ) else {
            continue;
        };
        let (traded, trade_raw, trade_zone) = timestamp(
            &row,
            &[
                "trade_timestamp",
                "timestamp",
                "trade_time",
                "sip_timestamp",
            ],
            date,
            endpoint,
        )?;
        let (quoted, quote_raw, quote_zone) =
            timestamp(&row, &["quote_timestamp", "quote_time"], date, endpoint)?;
        let age = if row["quote_age_ms"].is_null() {
            json!(
                traded
                    .zip(quoted)
                    .map(|(t, q)| (t - q).num_milliseconds().max(0))
            )
        } else {
            row["quote_age_ms"].clone()
        };
        let (details, tags) = conditions(&row);
        let multi = tags.iter().any(|s| s == "MULTI_LEG");
        let empty = Value::Null;
        let primary = details.first().unwrap_or(&empty);
        let symbol = [&row["symbol"], &req["symbol"], &req["root"]]
            .into_iter()
            .find_map(|v| v.as_str().filter(|s| !s.is_empty()))
            .unwrap_or("");
        let latency = received
            .zip(traded)
            .and_then(|(r, t)| (r - t).num_microseconds())
            .map(|us| us.max(0) as f64 / 1e6);
        // Split canonical fields and classifier aliases to keep the macro expansion modest.
        let mut trade = json!({"underlying":symbol.to_ascii_uppercase(),"expiration":exp,"strike":strike,"option_type":right,
            "trade_timestamp_utc":traded.map(iso),"source_timestamp_raw":trade_raw,"source_timezone":trade_zone,
            "source_timestamp_utc":traded.map(iso),"received_at_utc":received.map(iso),"observed_latency_seconds":latency,
            "trade_price":price,"contracts":size,"bid":field("bid","bid_price"),"ask":field("ask","ask_price"),
            "bid_size":row["bid_size"],"ask_size":row["ask_size"],"exchange":field("exchange","exchange_code"),
            "condition":row["condition"],"provider_condition_code":primary["code"],"provider_condition_name":primary["name"],
            "provider_conditions":details,"canonical_conditions":tags,"quote_timestamp_utc":quoted.map(iso),
            "quote_source_timestamp_raw":quote_raw,"quote_source_timezone":quote_zone,"quote_age_ms":age,"provider":"thetadata",
            "multi_leg_candidate":multi,"multi_leg_candidate_confidence":if multi{0.75}else{0.0}});
        let aliases = json!({"type":right,"price":price,"size":size,"timestamp":traded.map(|t|t.timestamp_millis()),"conditions":tags,
            "underlying_price":field("underlying_price","underlying"),"iv":row["iv"],"delta":row["delta"],"gamma":row["gamma"],
            "vega":row["vega"],"vega_unit":row["vega_unit"],"side_source":"OPRA_QUOTE_INFERENCE_REQUIRED",
            "quote_match":if req["exclusive_quote_match"]==true{"exclusive_prior_nbbo"}else{"provider_default"}});
        trade
            .as_object_mut()
            .unwrap()
            .extend(aliases.as_object().unwrap().clone());
        output.push(trade);
    }
    Ok(output)
}
