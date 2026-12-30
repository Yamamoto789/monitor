"""Deterministic, versioned Momentum 2.0 and leadership-rotation engine."""

from __future__ import annotations

from collections.abc import Sequence, Iterable
import math
from datetime import date
from statistics import mean

from mechanical.metrics import percentile, zscore


def _aligned(*histories: dict) -> list[str]:
    dates = sorted(set.intersection(*(set(history) for history in histories)))
    return dates


def _return(history: dict, dates: list[str], start: int, end: int = -1) -> float:
    return history[dates[end]]["close"] / history[dates[start]]["close"] - 1


def _risk_adjusted_series(
    closes: Sequence[float], log_returns: Sequence[float], lookback: int, *, skip: int = 0, limit: int
) -> tuple[tuple[float | None, float | None, float | None], list[float]]:
    """Return the latest window and the last valid observations for its z-score."""
    last = len(closes) - 1 - skip
    current: tuple[float | None, float | None, float | None] = (None, None, None)
    history = []
    for end in range(last, lookback - 1, -1):
        start = end - lookback
        sample = log_returns[start:end]
        # A centered sum avoids cancellation on nearly constant returns.
        center = math.fsum(sample) / lookback
        variance = (
            math.fsum((r - center) ** 2 for r in sample) / lookback if min(sample) != max(sample) else 0.0
        )
        volatility = math.sqrt(variance) * math.sqrt(252)
        raw = closes[end] / closes[start] - 1
        adjusted = raw / volatility if volatility else None
        if end == last:
            current = raw, volatility, adjusted
        if adjusted is not None:
            history.append(adjusted)
            if len(history) == limit:
                break
    history.reverse()
    return current, history


def acceleration_state(acceleration: float, m3: float, m12: float, threshold: float = 0.35) -> str:
    if m12 < 0 <= m3 and acceleration > threshold:
        return "REACCELERATING"
    if m12 > 0 >= m3 and acceleration < -threshold:
        return "REVERSING"
    if acceleration > threshold:
        return "ACCELERATING"
    if acceleration < -threshold:
        return "DECELERATING"
    return "STABLE"


def lifecycle_state(metrics: dict, config: dict) -> str:
    m3, m12, acceleration = (
        metrics.get(name) or 0.0 for name in ("momentum_3m_z", "momentum_12m_z", "acceleration")
    )
    rs = metrics.get("market_relative_strength_3m") or 0.0
    strong, positive = config["strong"], config["positive"]
    accel, reversal = config["acceleration"], config["reversal"]
    if m3 <= reversal and acceleration <= -accel:
        return "Unwind"
    if m12 > strong and m3 <= 0 and acceleration <= -accel:
        return "Exhaustion Candidate"
    if m12 > positive and m3 > 0 and acceleration <= -accel:
        return "Decelerating"
    if m12 >= strong and abs(acceleration) < accel:
        return "Mature"
    if m12 < 0 <= m3 and acceleration > accel:
        return "Recovery"
    if m3 > positive and acceleration > accel and rs > config["relative_strength"]:
        return "Accelerating" if m12 > positive else "Early"
    if m12 <= positive and m3 > positive:
        return "Early"
    return "Mature" if m12 > 0 else "Recovery" if m3 > 0 else "Unwind"


def calculate_security_momentum(
    symbol: str, history: dict, market_history: dict, sector_history: dict | None, config: dict
) -> dict:
    histories = [history, market_history] + ([sector_history] if sector_history else [])
    dates = _aligned(*histories)
    if len(dates) < 253:
        raise ValueError(f"{symbol} requires 253 aligned sessions for Momentum 2.0")
    closes = [history[day]["close"] for day in dates]
    log_returns = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    (raw3, vol3, adjusted3), history3 = _risk_adjusted_series(closes, log_returns, 63, limit=756)
    (raw12, vol12, adjusted12), history12 = _risk_adjusted_series(
        closes, log_returns, 231, skip=21, limit=2520
    )
    if raw3 is None or raw12 is None or adjusted3 is None or adjusted12 is None:
        raise ValueError(f"{symbol} requires nonzero volatility in both momentum windows")
    z3, z12 = zscore(adjusted3, history3), zscore(adjusted12, history12)
    acceleration = z3 - z12
    market3 = _return(market_history, dates, -64)
    market12 = market_history[dates[-22]]["close"] / market_history[dates[-253]]["close"] - 1
    sector3 = _return(sector_history, dates, -64) if sector_history else None
    sector12 = (
        sector_history[dates[-22]]["close"] / sector_history[dates[-253]]["close"] - 1
        if sector_history
        else None
    )
    dollar_volume = [history[day]["close"] * history[day].get("volume", 0) for day in dates]
    avg20, avg60 = mean(dollar_volume[-20:]), mean(dollar_volume[-60:])
    volume_expansion = avg20 / avg60 if avg60 else None
    metrics = {
        "symbol": symbol,
        "as_of": dates[-1],
        "momentum_3m_raw_return": raw3,
        "momentum_3m_volatility": vol3,
        "momentum_3m_risk_adjusted": adjusted3,
        "momentum_3m_z": z3,
        "momentum_3m_percentile": percentile(adjusted3, history3),
        "momentum_12m_raw_return": raw12,
        "momentum_12m_volatility": vol12,
        "momentum_12m_risk_adjusted": adjusted12,
        "momentum_12m_z": z12,
        "momentum_12m_percentile": percentile(adjusted12, history12),
        "acceleration": acceleration,
        "acceleration_state": acceleration_state(acceleration, z3, z12, config["acceleration"]),
        "absolute_momentum": {"three_month": raw3, "twelve_minus_one_month": raw12},
        "sector_relative_strength_3m": raw3 - sector3 if sector3 is not None else None,
        "sector_relative_strength_12m": raw12 - sector12 if sector12 is not None else None,
        "market_relative_strength_3m": raw3 - market3,
        "market_relative_strength_12m": raw12 - market12,
        "volume_expansion": volume_expansion,
        "volume_confirmation": "CONFIRMED"
        if volume_expansion is not None and volume_expansion >= config["volume_confirmation"]
        else "WEAK_CONFIRMATION"
        if volume_expansion is not None
        else "UNAVAILABLE",
        "historical_window_sessions": len(dates),
    }
    metrics["lifecycle"] = lifecycle_state(metrics, config)
    return metrics


def _breadth(rows: list) -> float | None:
    available = [row for row in rows if row]
    if not available:
        return None
    return 100 * mean(
        row["momentum_3m_raw_return"] > 0 and row["market_relative_strength_3m"] > 0 for row in available
    )


def _mean_available(values: Iterable[float | None]) -> float | None:
    available = [value for value in values if value is not None]
    return mean(available) if available else None


def momentum_coverage(
    requested_eligible: list[str] | set[str], successfully_calculated: list[str] | set[str]
) -> dict:
    """Coverage of unique requested eligible securities, excluding helpers."""
    requested = {str(symbol).upper() for symbol in requested_eligible if symbol}
    calculated = {str(symbol).upper() for symbol in successfully_calculated if symbol}
    covered = requested & calculated
    ratio = len(covered) / len(requested) if requested else 0.0
    return {
        "coverage": min(1.0, max(0.0, ratio)),
        "numerator": len(covered),
        "denominator": len(requested),
        "covered": sorted(covered),
        "missing": sorted(requested - covered),
    }


def momentum_transition_event(current: dict, previous: dict | None) -> dict:
    """Emit only lifecycle transitions; ordinary numeric refreshes are silent."""
    from cross_strategy import build_momentum_agent_event

    state = str(current.get("lifecycle") or "UNAVAILABLE")
    prior = str((previous or {}).get("lifecycle") or "UNAVAILABLE")
    event = None
    if state in {"Unwind", "Exhaustion Candidate"} and prior not in {"Unwind", "Exhaustion Candidate"}:
        event = "MOMENTUM_EXHAUSTION_RISK"
    elif state == "Accelerating" and prior != "Accelerating":
        event = "PRICE_MOMENTUM_CONFIRMED"
    elif state in {"Early", "Recovery"} and prior not in {"Early", "Recovery"}:
        event = (
            "OPTIONS_LED_EARLY_MOMENTUM"
            if current.get("forward_options_regime") == "CONFIRMED_ACCUMULATION"
            else None
        )
    evidence = {
        "price_regime": state,
        "momentum_acceleration": current.get("acceleration"),
        "relative_strength": current.get("market_relative_strength_3m"),
        "forward_options_regime": current.get("forward_options_regime"),
    }
    drivers = [f"Price Momentum changed from {prior} to {state}"] if state != prior else []
    contrary = list(current.get("contrary_evidence") or [])
    record = build_momentum_agent_event(
        event=event,
        underlying=current.get("symbol", "UNKNOWN"),
        sector=current.get("sector"),
        previous_state=prior,
        current_state=state,
        evidence=evidence,
        drivers=drivers,
        contrary_evidence=contrary,
        coverage=current.get("coverage"),
        confidence={
            "type": "EVIDENCE_QUALITY_NOT_DIRECTION_PROBABILITY",
            "data_quality": current.get("coverage"),
            "regime_persistence": current.get("regime_persistence"),
            "independent_confirmation": bool(current.get("forward_options_regime")),
        },
        as_of=current.get("as_of"),
        previous_state_hash=(previous or {}).get("state_hash"),
    )
    record["state"] = state
    record["transition"] = state != prior
    return record


def _eligible_version(record: dict, session: date, default: str = "") -> bool:
    """Use inclusive starts and exclusive ends. Undated or malformed records cannot verify membership."""
    try:
        start = date.fromisoformat(record.get("effective_date", default))
        end = date.fromisoformat(record.get("end_date", "9999-12-31"))
    except (TypeError, ValueError):
        return False
    return start <= session < end


def build_rotation_engine(
    histories: dict[str, dict], universe: dict, config: dict, *, as_of: str | None = None
) -> dict:
    market_symbol = universe["market_benchmark"]
    if as_of is not None:
        cutoff = date.fromisoformat(as_of).isoformat()
        histories = {
            symbol: {day: bar for day, bar in history.items() if day <= cutoff}
            for symbol, history in histories.items()
        }
    market = histories.get(market_symbol)
    if not market:
        return {"status": "UNAVAILABLE", "reason": f"{market_symbol} history missing"}
    latest = max(market)
    session = date.fromisoformat(latest)
    if not _eligible_version(universe, session):
        return {
            "status": "UNAVAILABLE",
            "reason": "No research universe effective for the observed market session",
            "membership_scope": "NO_EFFECTIVE_SAMPLE",
            "as_of": latest,
            "market_benchmark": market_symbol,
            "securities": {},
            "sector_rotation": [],
            "semiconductor_rotation": [],
        }
    sectors_by_benchmark: dict[str, dict] = {}
    default = universe["effective_date"]
    for sector in universe["sectors"]:
        if _eligible_version(sector, session, default):
            prior = sectors_by_benchmark.get(sector["benchmark"])
            if not prior or sector.get("effective_date", default) > prior.get("effective_date", default):
                sectors_by_benchmark[sector["benchmark"]] = sector
    sectors = list(sectors_by_benchmark.values())
    # A later change in one taxonomy must not change membership in another.
    by_ticker: dict[str, dict] = {}
    for row in universe["semiconductor_classifications"]:
        if _eligible_version(row, session):
            previous = by_ticker.get(row["ticker"])
            if not previous or row["effective_date"] > previous["effective_date"]:
                by_ticker[row["ticker"]] = row
    classifications = list(by_ticker.values())
    securities, sector_rows = {}, []
    ticker_sector = {ticker: sector for sector in sectors for ticker in sector["tickers"]}
    semiconductor_tickers = set(by_ticker)
    benchmarks = {sector["benchmark"] for sector in sectors}
    universe_symbols = set(ticker_sector) | benchmarks | semiconductor_tickers
    for symbol, history in histories.items():
        if symbol == market_symbol or symbol not in universe_symbols:
            continue
        sector = ticker_sector.get(symbol)
        # SOXX is the sector benchmark for the semiconductor taxonomy even when a
        # name is intentionally absent from the broad Technology constituent set.
        sector_history = (
            histories.get(sector["benchmark"])
            if sector
            else histories.get("SOXX")
            if symbol in semiconductor_tickers
            else None
        )
        try:
            securities[symbol] = calculate_security_momentum(symbol, history, market, sector_history, config)
            if securities[symbol]["as_of"] != latest:
                del securities[symbol]
                continue
            if symbol in semiconductor_tickers and histories.get("SOXX"):
                dates = _aligned(history, histories["SOXX"])
                if len(dates) >= 64 and dates[-1] == latest:
                    securities[symbol]["soxx_relative_strength_3m"] = _return(history, dates, -64) - _return(
                        histories["SOXX"], dates, -64
                    )
            securities[symbol]["sector"] = (
                sector["name"] if sector else ("Semiconductors" if symbol in semiconductor_tickers else None)
            )
        except ValueError:
            continue
    if not securities:
        return {
            "status": "UNAVAILABLE",
            "reason": "No aligned securities for the latest market session",
            "securities": {},
            "as_of": None,
        }
    for sector in sectors:
        benchmark = securities.get(sector["benchmark"])
        constituents = [securities.get(ticker) for ticker in sector["tickers"]]
        if not benchmark:
            continue
        sector_rows.append(
            {
                "sector": sector["name"],
                "benchmark": sector["benchmark"],
                "momentum_3m": benchmark["momentum_3m_z"],
                "momentum_12m": benchmark["momentum_12m_z"],
                "acceleration": benchmark["acceleration"],
                "market_relative_strength": benchmark["market_relative_strength_3m"],
                "strength_source": "BENCHMARK",
                "breadth_scope": "RESEARCH_SAMPLE" if any(constituents) else "UNAVAILABLE",
                "members_observed": sum(member is not None for member in constituents),
                "members_expected": len(constituents),
                "breadth": _breadth(constituents),
                "volume_confirmation": benchmark["volume_confirmation"],
                "momentum_percentile": benchmark["momentum_3m_percentile"],
                "lifecycle": benchmark["lifecycle"],
            }
        )
    sector_rows.sort(key=lambda row: (row["momentum_3m"], row["market_relative_strength"]), reverse=True)
    for rank, row in enumerate(sector_rows, 1):
        row["ranking"] = rank
        row["ranking_change_1m"] = None  # requires a saved PIT snapshot; never inferred from today's ranking.

    category_rows = []
    for category in dict.fromkeys(row["category"] for row in classifications):
        members = [row for row in classifications if row["category"] == category]
        metrics = [item for row in members if (item := securities.get(row["ticker"]))]
        if not metrics:
            continue
        market_rs = mean(row["market_relative_strength_3m"] for row in metrics)
        category_rows.append(
            {
                "category": category,
                "tickers": [row["symbol"] for row in metrics],
                "momentum_3m": mean(row["momentum_3m_z"] for row in metrics),
                "momentum_12m": mean(row["momentum_12m_z"] for row in metrics),
                "acceleration": mean(row["acceleration"] for row in metrics),
                "rs_vs_soxx": _mean_available(row.get("soxx_relative_strength_3m") for row in metrics),
                "market_benchmark": market_symbol,
                "rs_vs_market": market_rs,
                "rs_vs_spx": market_rs,  # Legacy alias, irrespective of the configured benchmark.
                "members_expected": len(members),
                "breadth": _breadth(metrics),
                "volume_expansion": _mean_available(row["volume_expansion"] for row in metrics),
                "lifecycle": max(
                    (row["lifecycle"] for row in metrics),
                    key=lambda state: [
                        "Unwind",
                        "Exhaustion Candidate",
                        "Decelerating",
                        "Mature",
                        "Recovery",
                        "Early",
                        "Accelerating",
                    ].index(state),
                ),
                "classification_effective_date": max(row["effective_date"] for row in members),
                "classification_source": sorted(set(row["source"] for row in members)),
            }
        )
    category_rows.sort(key=lambda row: (row["momentum_3m"], row["rs_vs_market"]), reverse=True)
    for rank, row in enumerate(category_rows, 1):
        row["ranking"] = rank
    stressed = [
        row for row in sector_rows if row["lifecycle"] in {"Decelerating", "Exhaustion Candidate", "Unwind"}
    ]
    emerging = [row for row in sector_rows if row["lifecycle"] in {"Early", "Accelerating", "Recovery"}]
    rotation_risk = 100 * len(stressed) / len(sector_rows) if sector_rows else None
    return {
        "status": "AVAILABLE",
        "as_of": latest,
        "market_benchmark": market_symbol,
        "membership_scope": "RESEARCH_SAMPLE",
        "label": "Leadership Rotation",
        "not_capital_flow": True,
        "methodology": {
            "formulae": [
                {"id": "raw_3m", "expression": "Raw3M = P_t / P_(t-63) - 1", "units": "return"},
                {
                    "id": "vol_3m",
                    "expression": "Vol3M = std(log returns over 63 sessions) * sqrt(252)",
                    "units": "annualized volatility",
                },
                {
                    "id": "risk_adjusted_3m",
                    "expression": "RiskAdjusted3M = Raw3M / Vol3M",
                    "units": "risk-adjusted return",
                },
                {
                    "id": "m3_z",
                    "expression": "M3M_Z = Z(RiskAdjusted3M, historical RiskAdjusted3M)",
                    "units": "z-score",
                },
                {"id": "raw_12_1", "expression": "Raw12-1 = P_(t-21) / P_(t-252) - 1", "units": "return"},
                {
                    "id": "risk_adjusted_12_1",
                    "expression": "RiskAdjusted12-1 = Raw12-1 / annualized volatility over the same 231-session return window",
                    "units": "risk-adjusted return",
                },
                {
                    "id": "m12_z",
                    "expression": "M12_Z = Z(RiskAdjusted12-1, historical RiskAdjusted12-1)",
                    "units": "z-score",
                },
                {
                    "id": "acceleration",
                    "expression": "Momentum Acceleration = M3M_Z - M12_Z",
                    "units": "z-score difference",
                },
                {
                    "id": "relative_strength",
                    "expression": "RS_sector_3M = Raw3M_stock - Raw3M_sector; RS_market_3M = Raw3M_stock - Raw3M_market_benchmark",
                    "units": "return spread",
                },
                {
                    "id": "volume_expansion",
                    "expression": "VolumeExpansion = Avg20D(Close * Volume) / Avg60D(Close * Volume)",
                    "units": "ratio",
                },
                {
                    "id": "breadth",
                    "expression": "Breadth = 100 * mean(Raw3M > 0 and RS_market_3M > 0)",
                    "units": "%",
                },
            ],
            "parameters": {
                "lookback_3m_sessions": 63,
                "lookback_12m_sessions": 231,
                "skip_12m_sessions": 21,
                "lifecycle_thresholds": dict(config),
            },
            "lifecycle_order": [
                "Early",
                "Accelerating",
                "Mature",
                "Decelerating",
                "Exhaustion Candidate",
                "Unwind",
                "Recovery",
            ],
            "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
        "securities": securities,
        "sector_rotation": sector_rows,
        "semiconductor_rotation": category_rows,
        "rotation_summary": {
            "risk_score": rotation_risk,
            "direction": "DETERIORATING"
            if len(stressed) > len(emerging)
            else "IMPROVING"
            if len(emerging) > len(stressed)
            else "MIXED",
            "stressed_sectors": [row["sector"] for row in stressed],
            "emerging_leadership": [row["sector"] for row in emerging],
            "historical_percentile": None,
            "percentile_reason": "Saved point-in-time rotation snapshots are required",
        },
        "classification_effective_date": universe["effective_date"],
        "classification_source": universe["source"],
        "earnings_revision_breadth": {
            "status": "UNAVAILABLE",
            "reason": "Licensed point-in-time analyst-estimate revisions are not configured",
        },
        "fundamental_momentum": {
            "status": "UNAVAILABLE",
            "reason": "Low-frequency SEC/XBRL confirmation pipeline is reserved and remains separate from price momentum",
        },
    }
