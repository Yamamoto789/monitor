"""Source coverage, freshness and confidence for the dashboard."""

from statistics import mean


def confidence_report(
    price_freshness: dict, provider_freshness: dict, combined: dict | None, etf: dict
) -> dict:
    coverage = 100 * mean(
        [
            float(not price_freshness["stale"]),
            float(bool(combined) and not price_freshness["stale"]),
            *(float(bool(item["effective_weight_multiplier"])) for item in provider_freshness.values()),
        ]
    )
    freshness = mean(
        [price_freshness["score"]]
        + [
            item["score"]
            for name, item in provider_freshness.items()
            if name != "leveraged_etf" or etf.get("status") == "AVAILABLE"
        ]
    )
    return {
        "data_coverage": coverage,
        "data_freshness": freshness,
        "overall_confidence": (coverage + freshness) / 2,
        "source_quality": "mixed_official_public_and_free_price_proxies",
        "model_calibration": "UNAVAILABLE_NOT_BACKTESTED",
        "dealer_sign_confidence": "SUPPLIED_BY_OPTION_EXPOSURE_MODEL",
    }


def data_quality_report(
    status: str,
    price_date: str,
    price_freshness: dict,
    leverage_layers: dict,
    etf: dict,
    rotation: dict,
    rotation_coverage: dict,
    options_policy: dict,
    *,
    price_source: str | None,
) -> dict:
    provider_freshness = leverage_layers["leverage_stock"]["freshness"]
    return {
        "status": status,
        "indicators": [
            {
                "indicator": "CTA",
                "source": price_source,
                "as_of": price_date,
                "publication_date": price_date,
                **price_freshness,
                "coverage": 1.0,
            },
            {
                "indicator": "Momentum",
                "source": "versioned price universe",
                "as_of": rotation.get("as_of"),
                "publication_date": rotation.get("as_of"),
                **price_freshness,
                **rotation_coverage,
            },
            {
                "indicator": "FINRA Retail Leverage",
                "source": "FINRA monthly customer balances",
                "as_of": leverage_layers["retail_leverage"].get("as_of"),
                "publication_date": (leverage_layers.get("retail_leverage") or {}).get("published_at"),
                **provider_freshness["finra"],
                "coverage": float(bool(provider_freshness["finra"]["effective_weight_multiplier"])),
            },
            {
                "indicator": "CFTC Leveraged Funds",
                "source": "CFTC TFF",
                "as_of": (leverage_layers.get("cftc_positioning") or {}).get("as_of"),
                "publication_date": (leverage_layers.get("cftc_positioning") or {}).get("published_at"),
                **provider_freshness["cftc"],
                "coverage": float(bool(provider_freshness["cftc"]["effective_weight_multiplier"])),
            },
            {
                "indicator": "Leveraged ETF",
                "source": etf.get("provider_type") or "not configured",
                "as_of": etf.get("as_of"),
                "publication_date": etf.get("published_at"),
                **provider_freshness["leveraged_etf"],
                "coverage": (
                    (etf.get("coverage") or {}).get("coverage_ratio", 0.0)
                    if etf.get("status") == "AVAILABLE"
                    else 0.0
                ),
                "capital_flow_coverage": (
                    etf.get("capital_flow_coverage") if etf.get("status") == "AVAILABLE" else 0.0
                ),
            },
            {
                "indicator": "Dealer Gamma",
                "source": "current option exposure payload",
                "as_of": None,
                "publication_date": None,
                "status": "JOINED_IN_DASHBOARD",
                "frequency": "intraday",
                "age_days": None,
                "stale": None,
                "score": None,
                "effective_weight_multiplier": None,
                "coverage": None,
                "policy": options_policy,
            },
        ],
        "unavailable_is_not_zero": True,
    }
