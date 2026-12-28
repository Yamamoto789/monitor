"""Point-in-time alignment for partial historical validation."""

from datetime import datetime
from bisect import bisect_right

from data_sources.publication import normalize_utc
from market_types import DailyBar
from mechanical.liquidity import liquidity_series
from mechanical.metrics import percentile, weighted
from mechanical.price import cta_series
from mechanical_flow_backtest import backtest_mechanical_scores


class _Releases:
    """Index each release once. Equal timestamps keep the provider's revision order."""

    def __init__(self, observations: list[dict]) -> None:
        rows = [
            (normalize_utc(row["published_at"]), row)
            for row in observations
            if str(row.get("published_at") or "").strip()
        ]
        self.rows = sorted(rows, key=lambda pair: pair[0])

    def latest(self, cutoff: datetime) -> dict | None:
        index = bisect_right(self.rows, cutoff, key=lambda pair: pair[0])
        return self.rows[index - 1][1] if index else None


def _leverage_releases(leverage: dict) -> tuple[_Releases, _Releases]:
    finra, cftc = leverage.get("finra") or {}, leverage.get("cftc") or {}
    finra_obs = [
        {"published_at": published, "score": score}
        for published, score in zip(finra.get("publicationDate") or [], finra.get("p10") or [])
        if score is not None
    ]
    cftc_obs = []

    def cftc_at(name: str, index: int) -> float | None:
        values = cftc.get(name) or []
        return values[index] if index < len(values) else None

    gross_scores = cftc.get("leveragedGrossP5y") or []
    for index, published in enumerate(cftc.get("availableAt") or cftc.get("publicationDate") or []):
        if index >= len(gross_scores) or gross_scores[index] is None:
            continue
        cftc_obs.append(
            {
                "published_at": published,
                "score": gross_scores[index],
                "gross": cftc_at("leveragedGross", index),
                "long_change": cftc_at("leveragedLongChange", index),
                "short_change": cftc_at("leveragedShortChange", index),
            }
        )
    return _Releases(finra_obs), _Releases(cftc_obs)


def _historical_row(
    bar: DailyBar,
    cta_score: float,
    cta_percentile: float | None,
    liquidity_score: float | None,
    latest_finra: dict | None,
    latest_cftc: dict | None,
) -> dict | None:
    day = bar["date"]
    known = {
        "cta": cta_score,
        "liquidity": liquidity_score,
        "retail_leverage": latest_finra["score"] if latest_finra else None,
        "futures_gross": latest_cftc["score"] if latest_cftc else None,
    }
    score, missing = weighted(
        known, {"cta": 0.35, "liquidity": 0.30, "retail_leverage": 0.20, "futures_gross": 0.15}
    )
    if score is None:
        return None
    coverage = 1 - len(missing) / 4
    return {
        "schema_version": "mechanical-flow-pit-snapshot/1.0",
        "date": day,
        "published_at": day,
        "score": score,
        "spot": bar["close"],
        "coverage": coverage,
        "cta_score": cta_score,
        "cta_percentile": cta_percentile,
        "momentum_unwind": None,
        "momentum_3m": None,
        "momentum_12m": None,
        "momentum_acceleration": None,
        "rotation_state": None,
        "retail_leverage": known["retail_leverage"],
        "cftc_gross": latest_cftc.get("gross") if latest_cftc else None,
        "cftc_long_reduction": (
            max(0.0, -latest_cftc["long_change"])
            if latest_cftc and latest_cftc.get("long_change") is not None
            else None
        ),
        "cftc_short_build": (
            max(0.0, latest_cftc["short_change"])
            if latest_cftc and latest_cftc.get("short_change") is not None
            else None
        ),
        "letf_stock": None,
        "letf_flow": None,
        "letf_rebalance": None,
        "dealer_gamma": None,
        "gamma_flip": None,
        "liquidity": liquidity_score,
        "current_mechanical_risk": score,
        "confidence": {"data_coverage": coverage, "model_validation": "PARTIAL"},
        "components": {**known, "dealer_gamma": None, "momentum": None, "leveraged_etf": None},
        "source_publication_dates": {
            "finra": latest_finra["published_at"] if latest_finra else None,
            "cftc": latest_cftc["published_at"] if latest_cftc else None,
        },
        "missing_components": missing,
    }


def build_historical_validation(
    spx: list[DailyBar],
    spy: list[DailyBar],
    params: dict,
    leverage: dict | None,
    *,
    cta_scores: dict,
    liquidity: dict,
) -> dict:
    """Build an EOD point-in-time score history using only reproducible channels."""
    leverage = leverage or {}
    finra, cftc = _leverage_releases(leverage)
    spy_by_date = {row["date"]: row for row in spy}
    spx_rows = [row for row in spx if row["date"] in spy_by_date]
    aligned = [spy_by_date[row["date"]] for row in spx_rows]
    # Reuse the current series only when the trading calendars actually match.
    if len(spx_rows) != len(spx):
        cta_scores = cta_series(spx_rows, params)
    if aligned != spy:
        liquidity = liquidity_series(aligned)
    model_rows, cta_history_scores = [], []
    for bar in spx_rows:
        day = bar["date"]
        if day not in cta_scores:
            continue
        cta_score = cta_scores[day]
        cta_history_scores.append(cta_score)
        liquidity_score = liquidity.get(day, {}).get("score")
        cutoff = normalize_utc(day)
        row = _historical_row(
            bar,
            cta_score,
            percentile(cta_score, cta_history_scores[-2520:]),
            liquidity_score,
            finra.latest(cutoff),
            cftc.latest(cutoff),
        )
        if row is not None:
            model_rows.append(row)
    result = backtest_mechanical_scores(model_rows, aligned)
    result.update(
        {
            "validation_scope": "PARTIAL",
            "model_scope": "CTA + daily liquidity + point-in-time FINRA retail leverage + CFTC leveraged-fund gross",
            "excluded_without_history": ["dealer gamma", "momentum cohorts", "leveraged ETF"],
            "history_start": model_rows[0]["date"] if model_rows else None,
            "history_end": model_rows[-1]["date"] if model_rows else None,
            "publication_policy": (leverage.get("provenance") or {}).get("publication_date_policy"),
            "lookahead_prohibited": True,
            "daily_snapshots": model_rows[-2520:],
            "snapshot_schema_version": "mechanical-flow-pit-snapshot/1.0",
            "completion_gate": {
                "status": "INCOMPLETE_MISSING_PIT_HISTORIES",
                "required_before_full_calibration": [
                    "historical option-chain/dealer-gamma snapshots",
                    "historical leveraged-ETF shares/NAV/liquidity snapshots",
                    "saved Momentum 2.0 lifecycle and rotation snapshots",
                ],
            },
        }
    )
    return result
