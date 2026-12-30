"""CTA trend, cohort momentum and price-based stress proxies."""

from collections.abc import Sequence
import math
from statistics import mean, pstdev

from market_types import DailyBar
from mechanical.metrics import clamp, sample_rank, risk_state, zscore


def _pressure_state(signal: float) -> str:
    if signal <= -0.6:
        return "HIGH SELL"
    if signal <= -0.2:
        return "MODERATE SELL"
    if signal < 0.2:
        return "NEUTRAL"
    if signal < 0.6:
        return "MODERATE BUY"
    return "HIGH BUY"


def _cta_horizon(prices: list[float], horizon: int, k: float, vol_floor: float) -> dict:
    if len(prices) <= horizon or any(not math.isfinite(value) or value <= 0 for value in prices):
        raise ValueError(f"CTA {horizon}-day horizon requires {horizon + 1} positive closes")
    window = prices[-(horizon + 1) :]
    returns = [math.log(window[index] / window[index - 1]) for index in range(1, len(window))]
    realized_vol = pstdev(returns) * math.sqrt(252) if len(returns) > 1 else 0.0
    trigger = window[0]
    trend = math.log(window[-1] / trigger) / max(realized_vol, vol_floor)
    signal = math.tanh(k * trend)
    return {
        "horizon": horizon,
        "signal": signal,
        "sign": "LONG" if signal > 0.05 else "SHORT" if signal < -0.05 else "NEUTRAL",
        "trigger": trigger,
        "distance_to_trigger_pct": (trigger / window[-1] - 1) * 100,
        "annualized_realized_volatility": realized_vol,
    }


def calculate_cta(prices: list[float], params: dict) -> dict:
    horizons = {
        name: _cta_horizon(prices, int(days), float(params["k"]), float(params["vol_floor"]))
        for name, days in params["horizons"].items()
    }
    signal = sum(horizons[name]["signal"] * float(params["weights"][name]) for name in horizons)
    nearest_name, nearest = min(horizons.items(), key=lambda item: abs(item[1]["distance_to_trigger_pct"]))
    bearish = [name for name, item in horizons.items() if item["sign"] == "SHORT"]
    return {
        "spot": prices[-1],
        "aggregate_signal": signal,
        "sell_pressure_score": (1 - signal) * 50,
        "state": _pressure_state(signal),
        "horizons": horizons,
        "bearish_horizons": bearish,
        "bearish_horizon_count": len(bearish),
        "nearest_trigger": {
            "horizon": nearest_name,
            "level": nearest["trigger"],
            "distance_pct": nearest["distance_to_trigger_pct"],
            "side": "BELOW_SPOT"
            if nearest["trigger"] < prices[-1]
            else "ABOVE_SPOT"
            if nearest["trigger"] > prices[-1]
            else "AT_SPOT",
        },
        "methodology": "Public CTA proxy: weighted 21/63/252-day volatility-normalized time-series momentum",
        "methodology_details": {
            "formulae": [
                {"id": "log_return", "expression": "r_t = ln(P_t / P_(t-1))", "units": "log return"},
                {
                    "id": "realized_volatility",
                    "expression": "RV_h = std(r_t over h sessions) * sqrt(252)",
                    "units": "annualized volatility",
                },
                {"id": "trigger", "expression": "Trigger_h = P_(t-h)", "units": "index points"},
                {
                    "id": "trend",
                    "expression": "Trend_h = ln(P_t / Trigger_h) / max(RV_h, VolFloor)",
                    "units": "normalized trend",
                },
                {"id": "horizon_signal", "expression": "Signal_h = tanh(k * Trend_h)", "units": "-1 to +1"},
                {
                    "id": "aggregate_signal",
                    "expression": "CTA Signal = sum(ConfigWeight_h * Signal_h)",
                    "units": "-1 to +1",
                },
                {
                    "id": "sell_pressure",
                    "expression": "CTA Sell Pressure = (1 - CTA Signal) * 50",
                    "units": "0-100",
                },
                {
                    "id": "trigger_distance",
                    "expression": "Distance to Trigger = (Trigger / Spot - 1) * 100",
                    "units": "%",
                },
            ],
            "parameters": {
                "horizons": dict(params["horizons"]),
                "weights": dict(params["weights"]),
                "k": float(params["k"]),
                "vol_floor": float(params["vol_floor"]),
            },
            "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
    }


def cta_scenarios(prices: list[float], params: dict) -> list[dict]:
    base = calculate_cta(prices, params)
    rows = []
    for shock in params["scenarios"]:
        scenario = base if shock == 0 else calculate_cta(prices[:-1] + [prices[-1] * (1 + shock)], params)
        crossed = [
            name
            for name, item in base["horizons"].items()
            if prices[-1] >= item["trigger"] > prices[-1] * (1 + shock)
        ]
        rows.append(
            {
                "scenario_pct": shock * 100,
                "spot": scenario["spot"],
                "state": scenario["state"],
                "sell_pressure_score": scenario["sell_pressure_score"],
                "aggregate_signal": scenario["aggregate_signal"],
                "triggers_crossed": crossed,
            }
        )
    return rows


def _common_dates(series: dict[str, dict[str, float]]) -> list[str]:
    return sorted(set.intersection(*(set(history) for history in series.values()))) if series else []


def _momentum_rank(
    series: dict[str, dict[str, float]],
    dates: list[str],
    index: int,
    lookback: int,
    skip: int,
    quantile: float,
) -> tuple[list[str], list[str]]:
    scores = {
        ticker: history[dates[index - skip]] / history[dates[index - lookback]] - 1
        for ticker, history in series.items()
    }
    ordered = sorted(scores, key=scores.__getitem__)
    size = max(1, int(len(ordered) * quantile))
    return ordered[-size:], ordered[:size]


def calculate_momentum(series: dict[str, dict[str, float]], params: dict, universe: dict) -> dict:
    dates = _common_dates(series)
    lookback, skip, quantile = int(params["lookback"]), int(params["skip"]), float(params["quantile"])
    if len(dates) <= lookback + 1:
        raise ValueError(f"12-1 momentum needs at least {lookback + 2} common dates")
    winners, losers = _momentum_rank(series, dates, len(dates) - 1, lookback, skip, quantile)

    def basket(tickers: Sequence[str], days: int) -> float:
        return mean(series[ticker][dates[-1]] / series[ticker][dates[-days - 1]] - 1 for ticker in tickers)

    factor_returns = []
    for index in range(lookback + 1, len(dates)):
        prior_winners, prior_losers = _momentum_rank(series, dates, index - 1, lookback, skip, quantile)
        factor_returns.append(
            mean(series[t][dates[index]] / series[t][dates[index - 1]] - 1 for t in prior_winners)
            - mean(series[t][dates[index]] / series[t][dates[index - 1]] - 1 for t in prior_losers)
        )
    one_day, five_day = basket(winners, 1) - basket(losers, 1), basket(winners, 5) - basket(losers, 5)
    z20 = zscore(factor_returns[-1], factor_returns[-20:])
    winner_paths = [mean(series[t][day] / series[t][dates[-21]] - 1 for t in winners) for day in dates[-21:]]
    winner_drawdown = winner_paths[-1] - max(winner_paths)
    below20 = mean(series[t][dates[-1]] < mean(series[t][day] for day in dates[-20:]) for t in winners) * 100
    below50 = mean(series[t][dates[-1]] < mean(series[t][day] for day in dates[-50:]) for t in winners) * 100
    current_cross = [series[t][dates[-1]] / series[t][dates[-2]] - 1 for t in series]
    dispersion_history = []
    for index in range(max(1, len(dates) - 252), len(dates)):
        cross = [series[t][dates[index]] / series[t][dates[index - 1]] - 1 for t in series]
        dispersion_history.append(pstdev(cross) if len(cross) > 1 else 0.0)
    dispersion = pstdev(current_cross) if len(current_cross) > 1 else 0.0
    components = {
        "negative_factor": clamp(50 - max(-3, min(3, z20)) / 3 * 50),
        "winner_drawdown": clamp(-winner_drawdown / 0.10 * 100),
        "loser_rebound": clamp(max(0, basket(losers, 5)) / 0.10 * 100),
        "breadth_deterioration": clamp((below20 + below50) / 2),
        "dispersion": sample_rank(dispersion, dispersion_history),
    }
    score = sum(components[name] * float(params["score_weights"][name]) for name in components)
    state = (
        "NORMAL" if score < 25 else "SOFTENING" if score < 50 else "UNWIND" if score < 75 else "SEVERE UNWIND"
    )
    return {
        "score": score,
        "state": state,
        "one_day_factor_return": one_day,
        "five_day_factor_return": five_day,
        "factor_20d_zscore": z20,
        "winner_basket_drawdown": winner_drawdown,
        "former_winners_below_20dma_pct": below20,
        "former_winners_below_50dma_pct": below50,
        "cross_sectional_dispersion": dispersion,
        "winners": winners,
        "losers": losers,
        "as_of": dates[-1],
        "components": components,
        "universe": {
            "name": universe["name"],
            "effective_date": universe["effective_date"],
            "source": universe["source"],
        },
        "methodology": "Cross-sectional 12-1 momentum; equal-weight winner-minus-loser quintiles",
        "methodology_details": {
            "formulae": [
                {
                    "id": "momentum_rank",
                    "expression": "Momentum_i = P_i(t-skip) / P_i(t-lookback) - 1",
                    "units": "return",
                },
                {
                    "id": "factor_return",
                    "expression": "FactorReturn = Return(Winners) - Return(Losers)",
                    "units": "return",
                },
                {
                    "id": "unwind_score",
                    "expression": "UnwindScore = sum(ConfigWeight_j * ComponentScore_j)",
                    "units": "0-100",
                },
            ],
            "parameters": {
                "lookback": lookback,
                "skip": skip,
                "quantile": quantile,
                "score_weights": dict(params["score_weights"]),
            },
            "score_components": list(components),
            "calibration_status": "HEURISTIC_UNCALIBRATED",
        },
    }


def _relative(left: list[DailyBar], right: list[DailyBar], days: int = 5) -> float | None:
    left_map, right_map = ({row["date"]: row["close"] for row in rows} for rows in (left, right))
    dates = sorted(set(left_map) & set(right_map))
    if len(dates) <= days:
        return None
    return (left_map[dates[-1]] / left_map[dates[-days - 1]] - 1) - (
        right_map[dates[-1]] / right_map[dates[-days - 1]] - 1
    )


def calculate_price_deleveraging(
    spx: list[DailyBar], assets: dict[str, list[DailyBar]], stock_matrix: dict[str, dict[str, float]]
) -> dict:
    closes, vix = [row["close"] for row in spx], [row["close"] for row in assets["VIX"]]
    log_returns = [math.log(closes[index] / closes[index - 1]) for index in range(1, len(closes))]
    rv5, rv20 = pstdev(log_returns[-5:]) * math.sqrt(252), pstdev(log_returns[-20:]) * math.sqrt(252)
    acceleration, latest_vix = rv5 / rv20 if rv20 else 1.0, vix[-1]
    vol_inputs = [clamp((acceleration - 0.75) / 1.5 * 100), clamp((latest_vix - 12) / 28 * 100)]
    if len(vix) >= 6:
        vol_inputs.append(clamp((vix[-1] - vix[-6]) / 15 * 100))
    vol_score = mean(vol_inputs)
    metrics = {
        "high_beta_vs_low_vol_5d": _relative(assets["SPHB"], assets["SPLV"]),
        "soxx_vs_spy_5d": _relative(assets["SOXX"], assets["SPY"]),
        "qqq_vs_spy_5d": _relative(assets["QQQ"], assets["SPY"]),
        "small_vs_large_5d": _relative(assets["IWM"], assets["SPY"]),
    }
    common = [bar["date"] for bar in assets["SPY"][-50:]]
    stock_matrix = {ticker: history for ticker, history in stock_matrix.items() if all(d in history for d in common)}
    if len(common) >= 50 and stock_matrix:
        metrics["above_20dma_pct"] = (
            mean(
                history[common[-1]] > mean(history[d] for d in common[-20:])
                for history in stock_matrix.values()
            )
            * 100
        )
        metrics["above_50dma_pct"] = (
            mean(
                history[common[-1]] > mean(history[d] for d in common[-50:])
                for history in stock_matrix.values()
            )
            * 100
        )
    mappings = {
        "high_beta_vs_low_vol_5d": lambda value: clamp(-value / 0.08 * 100 + 35),
        "soxx_vs_spy_5d": lambda value: clamp(-value / 0.06 * 100 + 35),
        "qqq_vs_spy_5d": lambda value: clamp(-value / 0.04 * 100 + 35),
        "small_vs_large_5d": lambda value: clamp(-value / 0.06 * 100 + 35),
        "above_20dma_pct": lambda value: clamp(100 - value),
        "above_50dma_pct": lambda value: clamp(100 - value),
    }
    risk_values = [mappings[name](value) for name, value in metrics.items() if value is not None]
    return {
        "vol_var": {
            "score": vol_score,
            "state": risk_state(vol_score),
            "details": {
                "vix": latest_vix,
                "vix_5d_change": vix[-1] - vix[-6] if len(vix) >= 6 else None,
                "rv_5d": rv5,
                "rv_20d": rv20,
                "rv_acceleration": acceleration,
            },
        },
        "risk_appetite": {
            "score": mean(risk_values) if risk_values else None,
            "state": risk_state(mean(risk_values)) if risk_values else "UNAVAILABLE",
            "details": metrics,
        },
    }


def cta_series(bars: list[DailyBar], params: dict) -> dict[str, float]:
    """Limit each calculation to the longest configured horizon plus its starting price."""
    prices = [row["close"] for row in bars]
    window = max(int(value) for value in params["horizons"].values()) + 1
    return {
        bars[end - 1]["date"]: calculate_cta(prices[end - window : end], params)["sell_pressure_score"]
        for end in range(window, len(prices) + 1)
    }
