"""Public seven-factor proxies. Only scores leave the builder, never quote histories."""

from __future__ import annotations

import csv
import io
import math
from bisect import bisect_left
from datetime import date, datetime, timedelta
from statistics import mean

from letf.rebalance import mechanical_rebalance
from market_calendar import is_us_session, calendar_override
from market_stats import midrank_ratio
from mechanical import load_parameters
from mechanical.pages_pressure import DAYS, SHOCKS
from mechanical.price import calculate_cta, calculate_momentum
from momentum_rotation import build_rotation_engine

CONFIG = load_parameters()
SECTORS = (
    "NASDAQBANK",
    "NASDAQTRAN",
    "NASDAQINSR",
    "NASDAQINDS",
    "NASDAQIXCO",
    "NASDAQIXTC",
    "NASDAQNBI",
)
FUNDS = {"UPRO": 3, "SPXU": -3}
KEYS = (
    "cta",
    "leveraged_etf_current_day",
    "liquidity",
    "momentum_unwind",
    "leadership_rotation",
    "leverage_stock",
    "forced_flow_confirmation",
)
WEIGHTS = [CONFIG["composite_weights"][key] for key in KEYS]
WINDOW = 378
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
SOURCES = {
    "market": FRED + "SP500,VIXCLS",
    "sectors": FRED + ",".join(SECTORS),
    "SOFR": FRED + "SOFR",
    "IORB": FRED + "IORB",
    **{
        t: f"https://accounts.profunds.com/etfdata/ByFund/{t}-historical_nav.csv"
        for t in FUNDS
    },
}


def series(text: str, fields: tuple[str, ...]) -> dict[str, dict[str, float]]:
    result: dict[str, dict[str, float]] = {k: {} for k in fields}
    for row in csv.DictReader(io.StringIO(text)):
        day = date.fromisoformat(row["observation_date"]).isoformat()
        for k in fields:
            if row[k] in ("", "."):
                continue
            v = float(row[k])
            if (
                not math.isfinite(v)
                or day in result[k]
                or (k not in ("SOFR", "IORB") and v <= 0)
            ):
                raise ValueError("Invalid FRED observations")
            result[k][day] = v
    return result


def fund(text: str, ticker: str) -> dict[str, float]:
    amounts: dict[str, float] = {}
    for row in csv.DictReader(io.StringIO(text)):
        day = datetime.strptime(row["Date"], "%m/%d/%Y").date().isoformat()
        aum = float(row["Assets Under Management"])
        if (
            row["Ticker"] != ticker
            or not math.isfinite(aum)
            or aum <= 0
            or day in amounts
        ):
            raise ValueError("Invalid issuer assets")
        amounts[day] = aum
        if len(amounts) >= 3000:
            break
    return amounts


def sector_scores(
    matrix: dict[str, dict[str, float]], days: list[str]
) -> tuple[float, float, float]:
    sectors = {k: {d: matrix[k][d] for d in days} for k in SECTORS}
    meta = {
        "name": "Nasdaq sectors",
        "effective_date": days[-1],
        "source": "Nasdaq via FRED",
    }
    momentum = calculate_momentum(sectors, CONFIG["momentum"], meta)
    universe = {
        **meta,
        "market_benchmark": "SP500",
        "semiconductor_classifications": [],
        "sectors": [{"name": k, "benchmark": k, "tickers": []} for k in SECTORS],
    }
    histories = {
        k: {d: {"close": matrix[k][d]} for d in days} for k in (*SECTORS, "SP500")
    }
    rotation = build_rotation_engine(
        histories, universe, CONFIG["momentum"]["lifecycle"]
    )
    if len(rotation.get("sector_rotation", [])) != len(SECTORS):
        raise ValueError("Incomplete sector breadth")
    weak = (
        mean(s[days[-1]] < mean(s[d] for d in days[-50:]) for s in sectors.values())
        * 100
    )
    return momentum["score"], rotation["rotation_summary"]["risk_score"], weak


def intraday_inputs(
    day: date,
    prices: list[float],
    vix: list[float],
    sales: list[float],
    beta: float,
    funding: list[str],
    spreads: list[float],
    weak: float,
) -> dict:
    """Next-session sufficient statistics. No ordered index history or fund assets leave the builder."""
    session = day + timedelta(days=1)
    while not is_us_session(session):
        session += timedelta(days=1)
    j = bisect_left(funding, session.isoformat()) - 1
    if (
        not calendar_override("US_EQUITY", session)["covered"]
        or j < 252
        or (session - date.fromisoformat(funding[j])).days > 5
    ):
        return {}
    cta = CONFIG["cta"]
    windows = []
    for key, n in cta["horizons"].items():
        past = prices[-n:]
        logs = [math.log(b / a) for a, b in zip(past, past[1:])]
        windows.append([n, sum(logs), sum(x * x for x in logs), cta["weights"][key]])
    return dict(
        anchor=day.isoformat(),
        session=session.isoformat(),
        windows=windows,
        k=cta["k"],
        floor=cta["vol_floor"],
        weights=WEIGHTS,
        weak=weak,
        fundingDay=funding[j],
        funding=100 * midrank_ratio(spreads[j], spreads[j - 252 : j]),
        sales=sorted(x / beta for x in sales[-252:]),
        volatility=sorted(round(x / vix[-1], 8) for x in vix[-252:]),
    )


def scores(
    inputs: dict[str, str],
    cutoff: date,
    count: int = DAYS,
    *,
    history: list[dict] | None = None,
    intraday: dict | None = None,
) -> list[list]:
    matrix = series(inputs["market"], ("SP500", "VIXCLS"))
    matrix.update(series(inputs["sectors"], SECTORS))
    for ticker in FUNDS:
        matrix[ticker] = fund(inputs[ticker], ticker)
    prices = matrix["SP500"]
    end = min(cutoff.isoformat(), *(max(column) for column in matrix.values()))
    if (cutoff - date.fromisoformat(end)).days > 7:
        raise ValueError("Stale common date")
    sofr = series(inputs["SOFR"], ("SOFR",))["SOFR"]
    iorb = series(inputs["IORB"], ("IORB",))["IORB"]
    funding = sorted(sofr.keys() & iorb.keys())
    if count == 0:
        if len(funding) <= 252:
            raise ValueError("Insufficient funding history")
        count = min(2500, sum(funding[252] < d <= end for d in prices))
        if count < DAYS:
            raise ValueError("Insufficient price history")
    days = sorted(d for d in prices if d <= end)[-(WINDOW + count - 1) :]
    if (
        len(days) != WINDOW + count - 1
        or any(not set(days).issubset(column) for column in matrix.values())
        or any(
            (date.fromisoformat(b) - date.fromisoformat(a)).days > 7
            for a, b in zip(days, days[1:])
        )
    ):
        raise ValueError("Missing session in market or issuer history")
    spreads = [round((sofr[d] - iorb[d]) * 100, 4) for d in funding]
    gross = [sum(abs(k) * matrix[t][d] for t, k in FUNDS.items()) for d in days]

    def reset(i: int, change: float) -> float:
        # Prior close assets prevent the day's creations from entering the estimate.
        return sum(
            mechanical_rebalance(matrix[t][days[i - 1]], k, change)
            for t, k in FUNDS.items()
        )

    sales = [0.0] + [
        max(0, -reset(i, prices[d] / prices[days[i - 1]] - 1))
        for i, d in enumerate(days)
        if i
    ]
    output = []
    for i in range(WINDOW - 1, len(days)):
        d = days[i]
        # SOFR for a business day is normally published on the following business day.
        j = bisect_left(funding, d) - 1
        if j < 252 or (date.fromisoformat(d) - date.fromisoformat(funding[j])).days > 5:
            raise ValueError("Missing recent funding spread")
        liquidity = 100 * midrank_ratio(spreads[j], spreads[j - 252 : j])
        stock = 100 * midrank_ratio(gross[i], gross[i - 252 : i])
        vol = 100 * midrank_ratio(
            matrix["VIXCLS"][d], [matrix["VIXCLS"][x] for x in days[i - 252 : i]]
        )
        momentum, rotation, weak = sector_scores(matrix, days[i - WINDOW + 1 : i + 1])
        base = [prices[x] for x in days[i - 252 : i + 1]]

        def scenario(pct: int) -> list[float]:
            spot = base[-1] * (1 + pct / 100)
            cta = calculate_cta(base[:-1] + [spot], CONFIG["cta"])[
                "sell_pressure_score"
            ]
            sale = -reset(i, spot / base[-2] - 1)
            etf = 100 * midrank_ratio(sale, sales[i - 252 : i]) if sale > 0 else 0.0
            forced = mean((vol, weak, etf))
            parts = [cta, etf, liquidity, momentum, rotation, stock, forced]
            return [
                round(v, 2)
                for v in [sum(x * w for x, w in zip(parts, WEIGHTS)), *parts]
            ]

        row = [d, *scenario(0)]
        if history is not None:
            history.append(dict(day=d, close=prices[d], score=row[1], factors=dict(zip(KEYS, row[2:])),
                                assets={k: matrix[k][d] for k in FUNDS}, funding_day=funding[j],
                                rebalance=reset(i, base[-1] / base[-2] - 1)))
        if i == len(days) - 1:
            if intraday is not None and d == cutoff.isoformat():
                intraday.update(
                    intraday_inputs(
                        cutoff,
                        base,
                        [matrix["VIXCLS"][x] for x in days[-252:]],
                        sales,
                        reset(i + 1, 1.0),
                        funding,
                        spreads,
                        weak,
                    )
                )
            for pct in SHOCKS:
                row.extend(scenario(pct))
        output.append(row)
    return output
