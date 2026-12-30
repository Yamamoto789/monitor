//! Point-in-time relative skew and sector breadth from supplied benchmark observations.
use crate::calendar::{Stamp, stamp};
use crate::py::{first, num, rows, text, truthy};
use serde_json::{Value, json};
use std::collections::BTreeSet;

fn observed(row: &Value) -> Option<Stamp> {
    let at = first(&[&row["benchmark_as_of"], &row["as_of"]]);
    stamp(at.as_str()?, None).ok()
}
fn kind(row: &Value) -> String {
    text(&first(&[&row["benchmark_type"], &row["context_type"]]), "").to_uppercase()
}
fn latest<'a>(items: impl Iterator<Item = &'a Value>) -> Option<&'a Value> {
    items
        .filter_map(|r| Some((observed(r)?, r)))
        .reduce(|a, b| if b.0 > a.0 { b } else { a })
        .map(|(_, r)| r)
}
pub fn skew(report: &mut Value, snapshot: &Value) {
    let cutoff = stamp(text(&snapshot["as_of"], ""), None).expect("validated snapshot time");
    let items: Vec<_> = rows(&snapshot["benchmark_snapshots"])
        .iter()
        .filter(|r| {
            let known = first(&[
                &r["available_at"],
                &r["fetched_at"],
                &r["benchmark_as_of"],
                &r["as_of"],
            ]);
            observed(r).is_some_and(|t| t <= cutoff)
                && stamp(text(&known, ""), None).is_ok_and(|t| t <= cutoff)
        })
        .collect();
    if let Some(b) = latest(items.iter().copied()) {
        let mut relative =
            json!({"status":"AVAILABLE","benchmark":b["symbol"],"constant_maturity":{}});
        for dte in ["7", "30", "90"] {
            for m in ["rr10", "rr25", "bf25", "atm_iv"] {
                let pair = num(&report["constant_maturity"][dte][m])
                    .zip(num(&b["constant_maturity"][dte][m]));
                relative["constant_maturity"][dte][m] = json!(pair.map(|(x, y)| x - y));
            }
        }
        report["relative_skew"] = relative;
    }
    for (role, key) in [
        ("INDEX", "rr25_vs_index"),
        ("SECTOR", "rr25_vs_sector"),
        ("PEER", "rr25_vs_peer"),
    ] {
        let mut group: Vec<_> = items.iter().copied().filter(|r| kind(r) == role).collect();
        if role == "PEER" && group.len() > 1 {
            group.retain(|r| {
                r["is_primary_peer"] == true
                    || text(&r["benchmark_role"], "").eq_ignore_ascii_case("PRIMARY_PEER")
            });
        }
        let Some(b) = latest(group.into_iter()) else {
            continue;
        };
        let mut ctx =
            json!({"symbol":b["symbol"],"type":role,"as_of":b["as_of"],"constant_maturity":{}});
        let mut count = 0;
        for dte in ["7", "30", "90"] {
            let pair = num(&report["constant_maturity"][dte]["rr25"])
                .zip(num(&b["constant_maturity"][dte]["rr25"]));
            ctx["constant_maturity"][dte] = json!({"rr25":pair.map(|(x,y)|x-y)});
            count += usize::from(pair.is_some());
        }
        ctx["coverage"] = json!(count as f64 / 3.0);
        ctx["status"] = json!(if count > 0 {
            "AVAILABLE"
        } else {
            "UNAVAILABLE"
        });
        report["relative_contexts"][key] = ctx;
    }
    let members: Vec<_> = items
        .iter()
        .copied()
        .filter(|r| matches!(kind(r).as_str(), "PEER_BASKET" | "PEER_BASKET_CONSTITUENT"))
        .collect();
    if members.is_empty() {
        return;
    }
    let mut symbols = BTreeSet::new();
    let mut ctx = json!({"type":"PEER_BASKET","constituents":members.iter().map(|r|&r["symbol"]).collect::<Vec<_>>(),
        "aggregation_method":"EQUAL_WEIGHTED_MEAN_RR25","as_of":members.iter().filter_map(|r|r["as_of"].as_str()).max(),"constant_maturity":{}});
    let mut populated = false;
    for dte in ["7", "30", "90"] {
        let values: Vec<_> = members
            .iter()
            .filter_map(|r| {
                let v = num(&r["constant_maturity"][dte]["rr25"])?;
                symbols.insert(r["symbol"].as_str());
                Some(v)
            })
            .collect();
        let aggregate =
            (!values.is_empty()).then(|| values.iter().sum::<f64>() / values.len() as f64);
        let rr = num(&report["constant_maturity"][dte]["rr25"])
            .zip(aggregate)
            .map(|(x, y)| x - y);
        ctx["constant_maturity"][dte] = json!({"rr25":rr,"peer_basket_rr25":aggregate,"eligible_constituent_count":values.len()});
        populated |= rr.is_some();
    }
    ctx["status"] = json!(if populated {
        "AVAILABLE"
    } else {
        "UNAVAILABLE"
    });
    ctx["coverage"] = json!(symbols.len() as f64 / members.len() as f64);
    ctx["eligible_constituents"] = json!(
        symbols
            .into_iter()
            .flatten()
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
    );
    report["relative_contexts"]["rr25_vs_peer_basket"] = ctx;
}

pub fn forward(report: &mut Value, snapshot: &Value) {
    let items = rows(&snapshot["benchmark_snapshots"]);
    if let Some(b) = latest(
        items
            .iter()
            .filter(|r| r["atm_1y_iv_change_20d"].is_number()),
    ) {
        for (key, field) in [
            ("relative_iv_benchmark", "symbol"),
            ("relative_iv_benchmark_type", "benchmark_type"),
            ("relative_iv_benchmark_as_of", "as_of"),
            ("relative_iv_benchmark_coverage", "coverage"),
        ] {
            report[key] = b[field].clone();
        }
        report["relative_iv_momentum_20d"] = json!(
            num(&report["iv_momentum"]["20d"])
                .zip(num(&b["atm_1y_iv_change_20d"]))
                .map(|(x, y)| x - y)
        );
    }
    let universe: Vec<_> = items
        .iter()
        .filter(|r| {
            (r["eligible_options_universe"] == true || r["universe_eligible"] == true)
                && matches!(
                    text(&r["universe_type"], "").to_uppercase().as_str(),
                    "SECTOR" | "SECTOR_ELIGIBLE_OPTIONS"
                )
        })
        .collect();
    let eligible: Vec<_> = universe
        .iter()
        .filter(|r| truthy(&r["options_coverage"]) && r["options_coverage"] != "UNAVAILABLE")
        .collect();
    let yes = eligible
        .iter()
        .filter(|r| {
            matches!(
                text(&r["forward_options_regime"], "")
                    .to_uppercase()
                    .as_str(),
                "POSITIONING_BUILDING" | "CONFIRMED_ACCUMULATION"
            )
        })
        .count();
    let n = eligible.len();
    let u = universe.len();
    report["breadth"] = json!({"value":(n>0).then(||yes as f64/n as f64),"numerator":yes,"denominator":n,"excluded_missing_coverage":u-n,
        "input_record_count":items.len(),"eligible_universe_record_count":u,"universe_type":(u>0).then_some("SECTOR_ELIGIBLE_OPTIONS"),
        "status":if n>0 {"AVAILABLE"}else if u>0 {"INSUFFICIENT_COVERAGE"}else{"PROVIDER_REQUIRED"},
        "reason":if n>0{None}else if u>0{Some("eligible sector records lack options coverage")}else{Some("real eligible sector options universe was not supplied")},
        "eligible_count":n,"qualifying_count":yes,"coverage":(u>0).then(||n as f64/u as f64),"excluded_missing_data":u-n});
}
