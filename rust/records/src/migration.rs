use crate::{V, array, json, number, round};
use std::collections::BTreeMap;

fn by_expiry(exposure: &V) -> BTreeMap<&str, &V> {
    array(&exposure["per_expiration"])
        .iter()
        .filter_map(|v| Some((v["expiration"].as_str().filter(|s| !s.is_empty())?, v)))
        .collect()
}

fn regime(exposure: &V) -> &'static str {
    if exposure["dealer_position_model"] == "unsigned_absolute_gamma" {
        return "unavailable";
    }
    match number(&exposure["total_gex_usd_per_pct"]) {
        Some(v) if v > 0. => "long",
        Some(v) if v < 0. => "short",
        Some(_) => "neutral",
        None => "unavailable",
    }
}

struct Leg {
    before: f64,
    after: f64,
    change: f64,
    net_change: f64,
}

impl Leg {
    fn new(before: Option<&&V>, after: Option<&&V>) -> Self {
        let amount = |row: Option<&&V>, key: &str| row.and_then(|r| number(&r[key])).unwrap_or(0.);
        let net_change =
            amount(after, "net_gex_usd_per_pct") - amount(before, "net_gex_usd_per_pct");
        let before = amount(before, "absolute_gex_usd_per_pct");
        let after = amount(after, "absolute_gex_usd_per_pct");
        Self {
            before,
            after,
            change: after - before,
            net_change,
        }
    }
}

pub(super) fn compare(previous: &V, latest: &V, min_change: f64) -> V {
    let (a, b) = (&previous["exposure"], &latest["exposure"]);
    let before = by_expiry(a);
    let after = by_expiry(b);
    if before.is_empty() || after.is_empty() {
        return json!({"status": "unavailable", "reason": "相鄰快照缺少按到期日拆分的 GEX。"});
    }
    if a["dealer_position_model"] != b["dealer_position_model"] {
        return json!({
            "status": "incompatible",
            "reason": "相鄰快照使用不同 Dealer position model，不能比較期限 GEX。",
            "previous_model": a["dealer_position_model"],
            "latest_model": b["dealer_position_model"],
        });
    }
    let mut expiries = before.keys().copied();
    let front = expiries.next().unwrap();
    let next = expiries
        .next()
        .or_else(|| after.keys().copied().find(|&date| date != front));
    let date = latest["timestamp"]
        .as_str()
        .unwrap_or("")
        .chars()
        .take(10)
        .collect::<String>();
    // A vanished leg can only be treated as rolled off after the listed expiry.
    let expired = !after.contains_key(front) && date.as_str() > front;
    if !after.contains_key(front) && !expired {
        return json!({
            "status": "unavailable",
            "reason": "最近到期在新快照中缺席，但尚不能確認已到期；不把缺資料當成 Gamma 歸零。",
            "front_expiration": front,
        });
    }
    if next.is_some_and(|n| !after.contains_key(n) && date.as_str() <= n) {
        return json!({
            "status": "unavailable",
            "reason": "次期限在新快照中缺席且尚未到期；不把缺資料當成 Gamma 歸零。",
            "front_expiration": front,
            "next_expiration": next,
        });
    }
    let f = Leg::new(before.get(front), after.get(front));
    let n = Leg::new(
        next.and_then(|k| before.get(k)),
        next.and_then(|k| after.get(k)),
    );
    let reduction = (-f.change).max(0.);
    let increase = n.change.max(0.);
    let floor = (f.before * min_change.max(0.)).max(1.);
    let ratio = (reduction >= floor && increase >= floor).then(|| increase / reduction);
    let (state, interpretation) = match ratio {
        Some(v) if v < 0.5 => (
            "partial_replacement",
            "近月模型 Gamma 明顯縮減，次期限同步增加但承接不足一半；整體敏感度可能下降。",
        ),
        Some(v) if v <= 1.5 => (
            "candidate_roll",
            "近月縮減與次期限增加同步出現，形成候選期限遷移；仍需以 ΔOI 驗證是否真實移倉。",
        ),
        Some(_) => (
            "expansion_beyond_roll",
            "次期限增加量明顯高於近月縮減量，較像承接之外還有新增 Gamma，而非單純等量移倉。",
        ),
        None if reduction >= floor => (
            "unreplaced_rolloff",
            "近月模型 Gamma 明顯縮減，但次期限沒有同步增加；目前較像未被承接的到期釋放。",
        ),
        None if f.change >= floor => (
            "front_expiry_building",
            "最近到期模型 Gamma 仍在增加，尚未出現 roll-off；臨近到期的 Gamma 重定價可能主導變化。",
        ),
        None => (
            "no_material_shift",
            "相鄰快照沒有形成足夠大的近月縮減與次期限增加，暫無明確期限遷移證據。",
        ),
    };
    let flip_change = number(&a["gamma_flip_level"])
        .zip(number(&b["gamma_flip_level"]))
        .map(|(old, new)| round(new - old, 6));
    let significance = &b["market_significance"];
    let adv = number(&significance["average_daily_dollar_volume_20d"]).filter(|x| *x > 0.);
    let depth = number(&significance["order_book_depth_usd_1pct"]).filter(|x| *x > 0.);
    let (old_regime, new_regime) = (regime(a), regime(b));
    json!({
        "status": "available",
        "classification": state,
        "candidate_expiry_migration": ratio.is_some(),
        "previous_timestamp": previous["timestamp"],
        "latest_timestamp": latest["timestamp"],
        "front_expiration": front,
        "front_expired_between_snapshots": expired,
        "next_expiration": next,
        "front_absolute_gex_before": round(f.before, 0),
        "front_absolute_gex_after": round(f.after, 0),
        "front_absolute_gex_change": round(f.change, 0),
        "front_net_gex_change": round(f.net_change, 0),
        "next_absolute_gex_before": next.map(|_| round(n.before, 0)),
        "next_absolute_gex_after": next.map(|_| round(n.after, 0)),
        "next_absolute_gex_change": next.map(|_| round(n.change, 0)),
        "next_net_gex_change": next.map(|_| round(n.net_change, 0)),
        "candidate_replacement_ratio": ratio.map(|r| round(r, 6)),
        "front_reduction_to_adv_20d_ratio": adv.map(|v| round(reduction / v, 6)),
        "next_increase_to_adv_20d_ratio": adv.map(|v| round(increase / v, 6)),
        "front_reduction_to_order_book_depth_1pct_ratio": depth.map(|v| round(reduction / v, 6)),
        "liquidity_hedge_instrument": significance["hedge_instrument"],
        "materiality_floor_usd_per_pct": round(floor, 0),
        "previous_total_gex_usd_per_pct": a["total_gex_usd_per_pct"],
        "latest_total_gex_usd_per_pct": b["total_gex_usd_per_pct"],
        "previous_regime": old_regime,
        "latest_regime": new_regime,
        "regime_changed": old_regime != new_regime,
        "gamma_flip_change": flip_change,
        "interpretation": interpretation,
        "confirmation": "候選承接需再確認相同到期日的 ΔOI、成交方向與開平倉；只看 GEX 變化不能證明資金真的移倉。",
        "limitations": ["Absolute GEX 會因現價、IV、剩餘時間和 Gamma 重定價改變，不只受 OI 影響。",
            "公開 OI 通常不是盤中即時值，兩份同日快照可能主要反映 Greeks 重估而不是持倉遷移。"],
    })
}
