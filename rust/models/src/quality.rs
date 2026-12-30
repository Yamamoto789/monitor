use super::*;

pub fn confidence(price: &V, providers: &V, combined: &V, etf: &V) -> Result<V> {
    let fresh = price["stale"] == false;
    let mut n = usize::from(fresh) + usize::from(fresh && !combined.is_null());
    let mut scores = vec![number(&price["score"])?];
    for (name, v) in providers.as_object().ok_or("Invalid quality report")? {
        n += usize::from(number(&v["effective_weight_multiplier"])? != 0.);
        if name != "leveraged_etf" || etf["status"] == "AVAILABLE" {
            scores.push(number(&v["score"])?);
        }
    }
    let coverage = 100. * (n as f64 / 5.);
    let freshness = stats::mean(&scores);
    Ok(
        json!({"data_coverage":coverage,"data_freshness":freshness,"overall_confidence":(coverage+freshness)/2.,
        "source_quality":"mixed_official_public_and_free_price_proxies","model_calibration":"UNAVAILABLE_NOT_BACKTESTED",
        "dealer_sign_confidence":"SUPPLIED_BY_OPTION_EXPOSURE_MODEL"}),
    )
}

pub fn quality(status: &str, bar: &V, price: &V, layers: &V, etf: &V, rotation: &V) -> V {
    let quality = &layers["leverage_stock"]["freshness"];
    let item =
        |indicator: &str, source: &V, as_of: &V, published: &V, freshness: &V, coverage: &V| {
            let mut data = freshness.clone();
            data["indicator"] = json!(indicator);
            data["source"] = source.clone();
            data["as_of"] = as_of.clone();
            data["publication_date"] = published.clone();
            data["coverage"] = coverage.clone();
            data
        };
    let price_source = bar
        .get("source")
        .cloned()
        .unwrap_or(json!("SPX daily prices"));
    let cta = item(
        "CTA",
        &price_source,
        &bar["date"],
        &bar["date"],
        price,
        &json!(1.),
    );
    let requested = eligible_symbols();
    let (covered, missing): (Vec<&str>, Vec<&str>) = requested
        .iter()
        .copied()
        .partition(|&s| rotation["securities"].get(s).is_some());
    let mut momentum = item(
        "Momentum",
        &json!("versioned price universe"),
        &rotation["as_of"],
        &rotation["as_of"],
        price,
        &json!(covered.len() as f64 / requested.len().max(1) as f64),
    );
    momentum["numerator"] = json!(covered.len());
    momentum["denominator"] = json!(requested.len());
    momentum["covered"] = json!(covered);
    momentum["missing"] = json!(missing);
    let provider = |name: &str, source: &str, layer: &str, key: &str| {
        let v = &layers[layer];
        let q = &quality[key];
        item(
            name,
            &json!(source),
            &v["as_of"],
            &v["published_at"],
            q,
            &json!(f64::from(
                q["effective_weight_multiplier"]
                    .as_f64()
                    .unwrap_or_default()
                    != 0.
            )),
        )
    };
    let finra = provider(
        "FINRA Retail Leverage",
        "FINRA monthly customer balances",
        "retail_leverage",
        "finra",
    );
    let cftc = provider(
        "CFTC Leveraged Funds",
        "CFTC TFF",
        "cftc_positioning",
        "cftc",
    );
    let available = etf["status"] == "AVAILABLE";
    let mut fund = item(
        "Leveraged ETF",
        &json!(
            etf["provider_type"]
                .as_str()
                .filter(|s| !s.is_empty())
                .unwrap_or("not configured")
        ),
        &etf["as_of"],
        &etf["published_at"],
        &quality["leveraged_etf"],
        &json!(if available {
            etf["coverage"]["coverage_ratio"].as_f64().unwrap_or(0.)
        } else {
            0.
        }),
    );
    fund["capital_flow_coverage"] = if available {
        etf["capital_flow_coverage"].clone()
    } else {
        json!(0.)
    };
    let gamma = json!({"indicator":"Dealer Gamma","source":"current option exposure payload","as_of":null,"publication_date":null,"status":"JOINED_IN_DASHBOARD",
        "frequency":"intraday","age_days":null,"stale":null,"score":null,"effective_weight_multiplier":null,"coverage":null,"policy":CONFIG["freshness"]["options"]});
    json!({"status":status,"indicators":[cta,momentum,finra,cftc,fund,gamma],"unavailable_is_not_zero":true})
}
