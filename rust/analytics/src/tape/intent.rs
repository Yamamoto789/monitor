//! Deterministic provider groups and conservative two-leg candidate clustering.
use super::{Classified, identity, raw_time, time};
use crate::{
    calendar::{aware_iso, stamp, utc_offset},
    py::{first, num, rows, string, truthy},
};
use chrono::{DateTime, Utc};
use indexmap::IndexMap;
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

fn structure(group: &[&Value]) -> (&'static str, f64) {
    if group.len() < 2 {
        return ("SINGLE_LEG", 0.5);
    }
    if group.len() != 2 {
        return ("UNKNOWN_MULTI_LEG", 0.1);
    }
    let (a, b) = (group[0], group[1]);
    if a["strike"].is_null()
        || b["strike"].is_null()
        || !truthy(&a["expiration"])
        || !truthy(&b["expiration"])
    {
        return ("UNKNOWN_MULTI_LEG", 0.1);
    }
    let x = a["expiration"] == b["expiration"];
    let k = num(&a["strike"]) == num(&b["strike"]);
    let same = a["type"] == b["type"];
    if !same
        && x
        && matches!(a["type"].as_str(), Some("call" | "put"))
        && matches!(b["type"].as_str(), Some("call" | "put"))
    {
        if k {
            return ("STRADDLE", 0.9);
        }
        return (
            if a["side"] == b["side"] {
                "STRANGLE"
            } else {
                "RISK_REVERSAL"
            },
            0.85,
        );
    }
    match (same, x, k) {
        (true, true, false) => ("VERTICAL", 0.9),
        (true, false, true) => ("CALENDAR", 0.9),
        (true, false, false) => ("DIAGONAL", 0.8),
        _ => ("UNKNOWN_MULTI_LEG", 0.25),
    }
}
fn pair(a: &Value, b: &Value) -> bool {
    if time(a, None).zip(time(b, None)).is_none_or(|(a, b)| {
        (a - b)
            .num_microseconds()
            .unwrap_or(i64::MAX)
            .unsigned_abs()
            > 100000
    }) || identity(a) == identity(b)
    {
        return false;
    }
    let (x, y) = (
        num(&a["amount"]).unwrap_or(0.0),
        num(&b["amount"]).unwrap_or(0.0),
    );
    if x <= 0.0 || y <= 0.0 {
        return false;
    }
    let ratio = x.max(y) / x.min(y);
    let nearest = ratio.round_ties_even();
    if (ratio - nearest).abs() > 0.05 || !(1.0..=4.0).contains(&nearest) {
        return false;
    }
    match structure(&[a, b]).0 {
        "UNKNOWN_MULTI_LEG" | "SINGLE_LEG" => false,
        "VERTICAL" | "CALENDAR" | "DIAGONAL" | "RISK_REVERSAL" => a["side"] != b["side"],
        _ => true,
    }
}
fn validate(group: &[&Value], snapshot: &Value, cutoff: DateTime<Utc>) -> Value {
    let mut validations = Vec::new();
    let mut total = 0.0;
    let mut unverified = false;
    let strict = snapshot["pit_mode"] == "STRICT_RESEARCH_PIT";
    let at = |v: &Value| {
        aware_iso(v, None)
            .ok()
            .flatten()
            .and_then(|s| stamp(&s, None).ok())
            .map(|t| t.to_utc())
    };
    for leg in group {
        let Some(traded) = time(leg, None) else {
            continue;
        };
        let (mut before, mut after) = (None, None);
        for r in rows(&snapshot["oi_history"]) {
            if identity(r) != identity(leg) {
                continue;
            }
            let Some(observed) = at(&r["as_of"]) else {
                continue;
            };
            let known = first(&[&r["oi_available_at"], &r["open_interest_available_at"]]);
            if strict && known.is_null() {
                unverified = true;
                continue;
            }
            let Some(available) = at(if known.is_null() { &r["as_of"] } else { &known }) else {
                continue;
            };
            let Some(oi) = num(&r["open_interest"]) else {
                continue;
            };
            if available > cutoff {
                continue;
            }
            if strict && !r["oi_pit_status"].is_null() && r["oi_pit_status"] != "PIT_VERIFIED" {
                unverified = true;
                continue;
            }
            if observed <= traded
                && available <= traded
                && before.is_none_or(|(p, _, _)| observed >= p)
            {
                before = Some((observed, available, oi));
            }
            if observed > traded && available > traded && after.is_none_or(|(p, _, _)| observed < p)
            {
                after = Some((observed, available, oi));
            }
        }
        if let (Some((a, _, old)), Some((b, known, new))) = (before, after) {
            total += new - old;
            validations.push(json!({"trade_timestamp":utc_offset(traded),"pre_trade_observation":utc_offset(a),"post_trade_observation":utc_offset(b),"post_trade_available_at":utc_offset(known),"open_interest_change":new-old}));
        }
    }
    if validations.is_empty() {
        return json!({"status":if unverified{"PIT_AVAILABILITY_UNVERIFIED"}else{"PENDING"},
        "reason":if unverified{"OI publication timing is missing or not PIT-verified"}else{"a PIT-eligible OI observation does not bracket the trade"},
        "live_intent_changed":false,"validations":[]});
    }
    json!({"status":"OBSERVED","net_oi_change":total,"live_intent_changed":false,"validations":validations,"interpretation":if total>0.0{"supports opening"}else if total<0.0{"supports closing"}else{"inconclusive"}})
}
pub fn infer(tape: &Classified, snapshot: &Value, cutoff: DateTime<Utc>) -> Value {
    if tape.legs.is_empty() {
        return json!({"status":"UNAVAILABLE","groups":[],"coverage":{"trade_count":0}});
    }
    let mut legs = tape.legs.clone();
    // The intent reference pairs classifier (millisecond) order with source microsecond order.
    let mut sources = tape.source.clone();
    sources.sort_by(|a, b| {
        identity(a)
            .cmp(&identity(b))
            .then_with(|| time(a, None).cmp(&time(b, None)))
    });
    let mut provider = IndexMap::<String, Vec<usize>>::new();
    let mut singles = Vec::new();
    for (i, r) in sources.iter().enumerate() {
        legs[i]["trade_id"] = r["trade_id"].clone();
        let id = first(&[&r["complex_order_id"], &r["group_id"], &r["order_id"]]);
        if id.is_null() {
            singles.push(i)
        } else {
            provider.entry(string(&id)).or_default().push(i)
        }
    }
    singles.sort_by_key(|i| time(&legs[*i], None));
    let mut groups: Vec<_> = provider
        .into_iter()
        .map(|(id, group)| {
            (
                id,
                group,
                "PROVIDER_GROUP_ID",
                vec!["provider-supplied complex/order group identifier"],
                1.0,
            )
        })
        .collect();
    let mut used = BTreeSet::new();
    let mut clustered = 0;
    for (i, left) in singles.iter().enumerate() {
        if used.contains(&i) {
            continue;
        }
        let mut candidates = singles
            .iter()
            .enumerate()
            .skip(i + 1)
            .take_while(|(_, r)| {
                time(&legs[**r], None)
                    .zip(time(&legs[*left], None))
                    .is_none_or(|(b, a)| (b - a).num_microseconds().unwrap_or(i64::MAX) <= 100000)
            })
            .filter(|(j, r)| !used.contains(j) && pair(&legs[*left], &legs[**r]));
        let Some((j, right)) = candidates.next() else {
            continue;
        };
        if candidates.next().is_some() {
            continue;
        }
        let mut reasons = vec![
            "timestamp_within_100ms",
            "compatible_integer_size_ratio",
            "recognized_two_leg_pattern",
        ];
        let multileg = [*left, *right].iter().any(|i| {
            rows(&legs[*i]["conditions"])
                .iter()
                .any(|c| c == "MULTI_LEG")
        });
        if multileg {
            reasons.push("provider_multileg_condition");
        }
        groups.push((
            format!("candidate:{i}:{j}"),
            vec![*left, *right],
            "CONSERVATIVE_TAPE_CANDIDATE",
            reasons,
            if multileg { 0.8 } else { 0.65 },
        ));
        used.extend([i, j]);
        clustered += 1;
    }
    for (i, leg) in singles.iter().enumerate() {
        if !used.contains(&i) {
            groups.push((
                format!("single:{}:{i}", string(raw_time(&legs[*leg]))),
                vec![*leg],
                "NO_CLUSTER",
                vec!["no unique compatible leg candidate"],
                0.0,
            ));
        }
    }
    let oc: BTreeMap<_, _> = rows(&snapshot["open_close"])
        .iter()
        .filter(|r| !r["trade_id"].is_null())
        .map(|r| {
            (
                string(&r["trade_id"]),
                string(&first(&[&r["open_close"], &r["intent"]])).to_uppercase(),
            )
        })
        .collect();
    let (mut reports, mut identified, mut classified) = (Vec::new(), 0, 0);
    for (id, g, method, reasons, confidence) in groups {
        let group: Vec<_> = g.iter().map(|i| &legs[*i]).collect();
        let (legacy, sc) = structure(&group);
        let shape = match legacy {
            "SINGLE_LEG" => "SINGLE",
            "UNKNOWN_MULTI_LEG" => "UNKNOWN_COMPLEX",
            s => s,
        };
        let intents: BTreeSet<_> = group
            .iter()
            .filter_map(|r| oc.get(&string(&r["trade_id"])))
            .filter(|v| !v.is_empty())
            .map(String::as_str)
            .collect();
        let calendar = matches!(shape, "CALENDAR" | "DIAGONAL");
        let (intent, ic, how) = if intents == BTreeSet::from(["OPEN"]) {
            ("OPENING", 1.0, "PROVIDER_OPEN_CLOSE")
        } else if intents == BTreeSet::from(["CLOSE"]) {
            ("CLOSING", 1.0, "PROVIDER_OPEN_CLOSE")
        } else if calendar && intents == BTreeSet::from(["CLOSE", "OPEN"]) {
            ("ROLL", 1.0, "PROVIDER_CLOSE_OPEN")
        } else if !intents.is_empty() {
            ("MIXED", 0.9, "PROVIDER_OPEN_CLOSE")
        } else if calendar {
            ("POSSIBLE_ROLL", 0.35, "GEOMETRY_ONLY_NOT_POSITION_INTENT")
        } else {
            ("UNKNOWN", 0.0, "NOT_IDENTIFIABLE_FROM_TRADE_SIDE")
        };
        let validation = validate(&group, snapshot, cutoff);
        reports.push(json!({"group_id":id,"structure":shape,"legacy_structure":legacy,"structure_confidence":sc,"intent":intent,"intent_confidence":ic,"intent_method":how,
            "possible_roll":intent=="POSSIBLE_ROLL","roll_confirmed":intent=="ROLL","live_position_effect_inference":{"state":intent,"confidence":ic,"method":how,"uses_future_oi":false},
            "clustering_method":method,"clustering_confidence":confidence,"evidence":reasons,"leg_count":group.len(),"legs":group,"oi_validation":validation,"post_trade_oi_validation":validation}));
        identified += usize::from(!matches!(shape, "SINGLE" | "UNKNOWN_COMPLEX"));
        classified += usize::from(how == "PROVIDER_OPEN_CLOSE");
    }
    json!({"status":"AVAILABLE","implementation_status":"PARTIAL","data_mode":snapshot["data_mode"],"groups":reports,"coverage":{"trade_count":legs.len(),"group_count":reports.len(),"identified_multi_leg_groups":identified,
        "provider_open_close_coverage":classified as f64/reports.len() as f64,"candidate_clustered_group_count":clustered},
        "interpretation_limit":"Trade side alone cannot establish opening versus closing inventory intent."})
}
