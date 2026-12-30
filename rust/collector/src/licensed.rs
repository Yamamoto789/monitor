//! Opt-in dxFeed snapshots. All quote and index timestamps are checked before persistence.
use crate::{
    calendar::{Calendar, Day, Stamp, iso, timestamp},
    provider::{price, transfer},
    quotes,
};
use anyhow::{Context, Result, ensure};
use chrono::{NaiveTime, Utc};
use chrono_tz::America::New_York;
use serde_json::{Value, json};
use std::{collections::HashSet, env, ops::RangeInclusive, path::Path, process::Command};

const REGULAR_OPEN: NaiveTime = NaiveTime::from_hms_opt(9, 30, 0).unwrap();

pub struct Feed {
    host: String,
    token: String,
    reference: Option<(Stamp, Value)>,
}

impl Feed {
    pub fn from_env() -> Result<Self> {
        Self::new(
            env::var("DXFEED_HOST").unwrap_or_default(),
            env::var("DXFEED_TOKEN").unwrap_or_default(),
        )
    }
    fn new(host: String, token: String) -> Result<Self> {
        let suffix = host
            .strip_suffix(".dxfeed.com")
            .context("Expected a licensed dxFeed host")?;
        ensure!(
            host.len() <= 253
                && suffix.split('.').all(|label| !label.is_empty()
                    && label.len() <= 63
                    && !label.starts_with('-')
                    && !label.ends_with('-')
                    && label
                        .bytes()
                        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-'))
                && !matches!(host.as_str(), "demo.dxfeed.com" | "tools.dxfeed.com"),
            "Expected a licensed dxFeed host"
        );
        ensure!(
            !token.is_empty() && token.len() <= 8192 && token.bytes().all(|c| c.is_ascii_graphic()),
            "Invalid DXFEED_TOKEN"
        );
        Ok(Self {
            host,
            token,
            reference: None,
        })
    }

    fn events(&self, names: &[String], types: &str) -> Result<Value> {
        let url = format!("https://{}/webservice/rest/events.json", self.host);
        let body = format!("events={types}&symbols={}&timeout=5", names.join("%2C"));
        let mut cmd = Command::new("curl");
        cmd.env_clear().args([
            "-q",
            "-fsS",
            "--proto",
            "=https",
            "--noproxy",
            "*",
            "--max-time",
            "15",
            "--header",
            "@-",
            "--data-raw",
            &body,
            "--url",
            &url,
        ]);
        let header = format!("Authorization: Bearer {}\n", self.token);
        let data = transfer(&mut cmd, Some(header.as_bytes()), 16_000_000)?;
        let payload: Value =
            serde_json::from_slice(&data).map_err(|_| anyhow::anyhow!("Invalid dxFeed JSON"))?;
        ensure!(
            matches!(payload["status"].as_str(), Some("OK" | "TIMED_OUT")),
            "dxFeed unavailable"
        );
        Ok(payload)
    }

    pub(crate) fn snapshot(&mut self, root: &Path, verify: bool) -> Result<(Value, Option<Value>)> {
        let cal = Calendar::load(root)?;
        let now = Utc::now();
        let day = regular(&cal, now)?;
        if self.reference.as_ref().is_none_or(|(loaded, _)| {
            !(0..900).contains(&(now - *loaded).num_seconds())
                || loaded.with_timezone(&New_York).date_naive() != day
        }) {
            self.reference = Some((now, quotes::fetch_series(root)?));
        }
        let (loaded, report) = self.reference.as_ref().context("No OCC reference")?;
        let mut chain = quotes::price_chain(report, |names| self.events(names, "Quote"), Utc::now)?;
        chain["source"] = json!("licensed-spx-v1");
        chain["occ_received_at"] = json!(iso(*loaded));
        let payload = self.events(&["SPX".into(), "VIX".into()], "Trade%2CSummary")?;
        let received = Utc::now();
        ensure!(regular(&cal, received)? == day, "Trading session ended");
        chain["indices"] = indices(&chain, &payload, &cal, received)?;
        chain["received_at"] = json!(iso(received));
        let verified = if verify {
            let summary = price(root, &chain, &json!([]))?;
            Some(verification(&summary, Utc::now())?)
        } else {
            None
        };
        Ok((chain, verified))
    }
}

fn regular(cal: &Calendar, now: Stamp) -> Result<Day> {
    let local = now.with_timezone(&New_York);
    let day = local.date_naive();
    ensure!(
        cal.session(day) && (REGULAR_OPEN..cal.close_clock(day)).contains(&local.time()),
        "Outside regular US session"
    );
    Ok(day)
}
fn fresh_times(now: Stamp) -> Result<RangeInclusive<i64>> {
    let ms = now.timestamp_millis();
    let open = now
        .with_timezone(&New_York)
        .date_naive()
        .and_time(REGULAR_OPEN)
        .and_local_timezone(New_York)
        .single()
        .context("Invalid regular session open")?
        .timestamp_millis();
    Ok(open.max(ms - 60_000)..=ms)
}

fn indices(chain: &Value, payload: &Value, cal: &Calendar, now: Stamp) -> Result<Value> {
    let session = regular(cal, now)?;
    let times = fresh_times(now)?;
    let fresh = |t: Option<i64>| t.is_some_and(|t| times.contains(&t));
    let latest =
        timestamp(chain["timestamp"].as_str().context("Missing chain time")?)?.timestamp_millis();
    let mut sides = HashSet::new();
    for row in chain["data"]["options"]
        .as_array()
        .context("Missing options")?
    {
        ensure!(row["open_interest"].is_u64(), "Missing OCC open interest");
        if row["bid"]
            .as_f64()
            .zip(row["ask"].as_f64())
            .is_some_and(|(b, a)| b > 0. && b <= a)
            && ["bid_time", "ask_time"]
                .iter()
                .all(|k| fresh(row[k].as_i64()))
        {
            let code = row["option"].as_str().context("Missing code")?;
            let root = code
                .strip_prefix("SPXW")
                .map(|s| ("SPXW", s))
                .or_else(|| code.strip_prefix("SPX").map(|s| ("SPX", s)))
                .context("Invalid root")?;
            let side = *root
                .1
                .as_bytes()
                .get(6)
                .filter(|s| matches!(s, b'C' | b'P'))
                .context("Invalid right")?;
            sides.insert((root.0, side));
        }
    }
    ensure!(
        fresh(Some(latest)) && sides.len() == 4,
        "Missing recent SPX/SPXW call/put quotes"
    );
    let epoch = Day::from_ymd_opt(1970, 1, 1).unwrap();
    let day = (session - epoch).num_days();
    let previous = (cal.completed(now)? - epoch).num_days();
    let mut out = json!({"Trade":{},"Summary":{}});
    for name in ["SPX", "VIX"] {
        let t = &payload["Trade"][name];
        let s = &payload["Summary"][name];
        ensure!(
            t["eventSymbol"] == name
                && s["eventSymbol"] == name
                && (t["extendedTradingHours"].is_null() || t["extendedTradingHours"] == false)
                && t["dayId"] == day
                && s["dayId"] == day
                && s["prevDayId"] == previous
                && fresh(t["time"].as_i64())
                && [&t["price"], &s["prevDayClosePrice"]]
                    .into_iter()
                    .all(|v| v.as_f64().is_some_and(|n| n > 0.)),
            "Stale or inconsistent {name} index evidence"
        );
        for k in ["eventSymbol", "dayId", "time", "price"] {
            out["Trade"][name][k] = t[k].clone();
        }
        for k in ["eventSymbol", "dayId", "prevDayId", "prevDayClosePrice"] {
            out["Summary"][name][k] = s[k].clone();
        }
    }
    Ok(out)
}

fn verification(s: &Value, now: Stamp) -> Result<Value> {
    ensure!(
        s["synchronized"] == true
            && s["eligible"] == true
            && s["coverage"].as_f64().is_some_and(|v| v >= 0.5),
        "Insufficient synchronized pricing or OI coverage"
    );
    let mut ages = json!({});
    let ms = now.timestamp_millis();
    let times = fresh_times(now)?;
    for (label, stamp) in [
        ("chain", &s["time"]),
        ("options", &s["evidenceTime"]),
        ("SPX", &s["indices"]["Trade"]["SPX"]["time"]),
        ("VIX", &s["indices"]["Trade"]["VIX"]["time"]),
    ] {
        let stamp = stamp.as_i64().context("Missing pricing timestamp")?;
        ensure!(times.contains(&stamp), "Stale pricing evidence");
        ages[label] = json!(ms - stamp);
    }
    Ok(json!({"age_ms":ages,"used":s["used"],"count":s["count"],"oi_coverage":s["coverage"]}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn credentials_stay_on_licensed_endpoint() {
        for host in [
            "dxfeed.com",
            "demo.dxfeed.com",
            "tools.dxfeed.com",
            "host.dxfeed.com@other",
            "https://host.dxfeed.com",
            "host..dxfeed.com",
            "bad/host.dxfeed.com",
        ] {
            assert!(Feed::new(host.into(), "example".into()).is_err());
        }
        assert!(Feed::new("paid.dxfeed.com".into(), "a\nexample".into()).is_err());
        assert!(Feed::new("paid.dxfeed.com".into(), "synthetic".into()).is_ok());
    }
    #[test]
    fn indices_and_options_all_require_fresh_evidence() -> Result<()> {
        let cal = Calendar::default();
        let now = timestamp("2026-12-29T14:30:30Z")?;
        let ms = now.timestamp_millis();
        let open = ms - 30_000;
        let epoch = Day::from_ymd_opt(1970, 1, 1).unwrap();
        let day = (now.date_naive() - epoch).num_days();
        let mut events = json!({});
        for name in ["SPX", "VIX"] {
            events["Trade"][name] = json!({"eventSymbol":name,"dayId":day,"price":100,"time":ms});
            events["Summary"][name] =
                json!({"eventSymbol":name,"dayId":day,"prevDayId":day-1,"prevDayClosePrice":101});
        }
        let mut rows = vec![];
        for root in ["SPX", "SPXW"] {
            for side in ['C', 'P'] {
                rows.push(json!({"option":format!("{root}270115{side}00100000"),"bid":1,"ask":2,"bid_time":open,"ask_time":ms,"open_interest":2}));
            }
        }
        let mut chain = json!({"timestamp":iso(now),"data":{"options":rows}});
        assert!(indices(&chain, &events, &cal, now).is_ok());
        for invalid_time in [open - 1, ms + 1] {
            events["Trade"]["VIX"]["time"] = json!(invalid_time);
            assert!(indices(&chain, &events, &cal, now).is_err());
        }
        events["Trade"]["VIX"]["time"] = json!(ms);
        chain["data"]["options"][2]["bid_time"] = json!(open - 1);
        assert!(indices(&chain, &events, &cal, now).is_err());
        Ok(())
    }

    #[test]
    fn verifies_pricing_age_after_computation() -> Result<()> {
        let now = timestamp("2026-12-29T16:00:00Z")?;
        let ms = now.timestamp_millis();
        let mut s = json!({"synchronized":true,"eligible":true,"coverage":0.5,"used":4,"count":5,"time":ms,"evidenceTime":ms-60000,"indices":{"Trade":{"SPX":{"time":ms},"VIX":{"time":ms}}}});
        assert_eq!(verification(&s, now)?["age_ms"]["options"], 60000);
        s["coverage"] = json!(0.49);
        assert!(verification(&s, now).is_err());
        s["coverage"] = json!(0.51);
        s["indices"]["Trade"]["SPX"]["time"] = json!(ms - 60001);
        assert!(verification(&s, now).is_err());

        let near_open = timestamp("2026-12-29T14:30:30Z")?;
        let ms = near_open.timestamp_millis();
        s["time"] = json!(ms);
        s["evidenceTime"] = json!(ms - 30_000);
        for index in ["SPX", "VIX"] {
            s["indices"]["Trade"][index]["time"] = json!(ms);
        }
        assert!(verification(&s, near_open).is_ok());
        s["evidenceTime"] = json!(ms - 30_001);
        assert!(verification(&s, near_open).is_err());
        Ok(())
    }
}
