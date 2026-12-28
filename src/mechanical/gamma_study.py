"""Compare independent gamma signals. No provider downloads or public price output."""

from __future__ import annotations

import csv
from datetime import date, datetime, time
import io
import json
import math
from zoneinfo import ZoneInfo

from market_calendar import calendar_override, is_us_session
from market_stats import midrank_ratio
from mechanical.forward_study import HORIZONS, outcome, summarize
from mechanical.weight_study import paired


def daily_csv(text: str) -> list[tuple[str, float, float]]:
    rows = []
    previous = None
    for r in csv.DictReader(io.StringIO(text)):
        day = date.fromisoformat(r["date"])
        price, net = float(r["price"]), float(r["gex"])
        if (
            not math.isfinite(price)
            or price <= 0
            or not math.isfinite(net)
            or day.weekday() >= 5
            or (previous and not 1 <= (day - previous).days <= 7)
        ):
            raise ValueError("Invalid or discontinuous net GEX series")
        rows.append((day.isoformat(), price, net))
        previous = day
    if len(rows) < 252 + max(HORIZONS) + 2:
        raise ValueError("Insufficient GEX history")
    return rows


def comparison(history: list[dict], signals: dict[str, float]) -> list[dict]:
    # The signal and old 7th factor both come from the session before the outcome anchor.
    prices = [r["close"] for r in history]
    results = []
    for h in HORIZONS:
        sample = []
        for i in range(1, len(history) - h):
            row = history[i - 1]
            if row["day"] not in signals:
                continue
            signal = signals[row["day"]]
            if not 0 <= signal <= 100:
                raise ValueError("Bad gamma component")
            base = row["score"]
            trial = base + 0.025 * (signal - row["factors"]["forced_flow_confirmation"])
            sample.append((base, trial, *outcome(prices[i : i + h + 1])))
        if len(sample) < 20:
            results.append(dict(days=h, n=len(sample), status="insufficient"))
        else:
            results.append(paired(sample, h))
    return results


def net_study(text: str, history: list[dict]) -> dict:
    rows = daily_csv(text)
    prices = [r[1] for r in rows]
    references = {r[0]: r[1] for r in rows}
    net = [r[2] for r in rows]
    # Signed net GEX cannot identify Put/(Call+Put). Test inverse rank separately.
    signals = {
        rows[i][0]: 100 * (1 - midrank_ratio(net[i], net[i - 252 : i])) for i in range(252, len(rows))
    }
    for r in history:
        if r["day"] in references and abs(references[r["day"]] / r["close"] - 1) > 0.001:
            raise ValueError("SPX reference prices disagree")
    standalone = []
    for h in HORIZONS:
        sample = [
            (signals[rows[i - 1][0]], *outcome(prices[i : i + h + 1])) for i in range(253, len(rows) - h)
        ]
        standalone.append(dict(days=h, total=summarize(sample), nonoverlap=summarize(sample[::h])))
    return dict(
        method="inverse net GEX rank vs prior 252 sessions",
        lag=1,
        observations=len(rows),
        start=rows[0][0],
        end=rows[-1][0],
        standalone=standalone,
        paired=comparison(history, signals),
    )


def native_signals(rows: list[tuple[str, str, str]]) -> dict[str, float]:
    """One eligible chain per date, in the final trading hour, captured before next day."""
    ny = ZoneInfo("America/New_York")
    signals = {}
    for stamp, archived, metrics in sorted(rows):
        dt = datetime.fromisoformat(stamp).astimezone(ny)
        received = datetime.fromisoformat(archived).astimezone(ny)
        if received < dt or received.date() != dt.date() or not is_us_session(dt.date()):
            continue
        close = time.fromisoformat(calendar_override("US_EQUITY", dt.date())["close"] or "16:00")
        if not 0 <= (datetime.combine(dt.date(), close, ny) - dt).total_seconds() <= 3600:
            continue
        data = json.loads(metrics)
        if not data["eligible"] or data.get("method") != "forward-v2":
            continue
        pair = data["curves"][3]
        c, p = pair["call"], pair["put"]
        if pair["shock"] == 0 and min(c, p) > 0 and math.isfinite(c + p):
            signals[dt.date().isoformat()] = 100 * p / (p + c)
    return signals


def split_csv(text: str) -> dict[str, float]:
    """Personal two-sided historical series. Don't infer either side from net GEX."""
    ny = ZoneInfo("America/New_York")
    result = {}
    for row in csv.DictReader(io.StringIO(text)):
        day = date.fromisoformat(row["date"])
        available = datetime.fromisoformat(row["available_at"].replace("Z", "+00:00"))
        call = float(row["call_gex"])
        put = abs(float(row["put_gex"]))
        key = day.isoformat()
        if (
            not available.tzinfo
            or available.astimezone(ny).date() != day
            or not is_us_session(day)
            or key in result
            or not math.isfinite(call + put)
            or min(call, put) <= 0
        ):
            raise ValueError("Invalid or late split GEX observation")
        result[key] = 100 * put / (call + put)
    if not result:
        raise ValueError("Empty split GEX series")
    return result
