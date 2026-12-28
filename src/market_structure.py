"""Market-structure channel schema and reproducible public-proxy methods.

The module is intentionally independent from option-direction scoring.  A channel
may be observed, estimated, a public proxy, unavailable, or failed; unavailable
values remain ``None`` and are never replaced with zeroes.
"""

from __future__ import annotations

import math
import calendar
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from statistics import mean, pstdev
from typing import Any

from market_stats import midrank_ratio


CHANNEL_STATUSES = {
    "live", "delayed", "proxy", "proprietary_unavailable",
    "public_unavailable", "stale", "error", "not_applicable",
}
ASSESSMENT_STATUSES = {"COMPLETE", "PARTIAL", "DEGRADED", "UNAVAILABLE"}
AVAILABLE_STATUSES = {"live", "delayed", "proxy", "stale"}
STALE_THRESHOLDS = {"daily": 5, "weekly": 14, "semiweekly": 14, "monthly": 75, "quarterly": 140, "annual": 550}


def finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def percent_to_ratio(value: Any) -> float | None:
    value = finite(value)
    return None if value is None else value / 100


def parse_as_of(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y%m%d"):
        try:
            parsed = datetime.strptime(text, fmt).date()
            if fmt == "%Y-%m":
                parsed = date(parsed.year, parsed.month, calendar.monthrange(parsed.year, parsed.month)[1])
            return parsed
        except ValueError:
            pass
    return None


def stale_days(as_of: str | None, today: date | None = None) -> int | None:
    parsed = parse_as_of(as_of)
    if parsed is None:
        return None
    return max(0, ((today or datetime.now(timezone.utc).date()) - parsed).days)


def staleness_note(status: str, frequency: str, age: int | None) -> str | None:
    """Explain why an available channel is too old for its native frequency."""
    threshold = STALE_THRESHOLDS.get(str(frequency).lower())
    if status not in AVAILABLE_STATUSES - {"stale"} or threshold is None or age is None or age <= threshold:
        return None
    return f"stale_days={age} exceeds {frequency} threshold {threshold}"


@dataclass
class LeverageChannelResult:
    market: str
    symbol: str | None
    channel_id: str
    channel_name: str
    participant: str
    transmission_channel: str
    status: str
    source_name: str
    source_type: str
    methodology_type: str
    frequency: str
    change_semantics: str = "stock"
    higher_means: str = "more_leverage"
    as_of: str | None = None
    fetched_at: str | None = None
    stale_days: int | None = None
    current_value: float | None = None
    previous_value: float | None = None
    change: float | None = None
    percentile: float | None = None
    zscore: float | None = None
    peak: float | None = None
    baseline: float | None = None
    deleveraging_progress: float | None = None
    unit: str | None = None
    confidence: str = "none"
    coverage_notes: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    raw_series: list[dict] | None = None
    derived_metrics: dict[str, Any] = field(default_factory=dict)
    evidence: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.status not in CHANNEL_STATUSES:
            raise ValueError(f"unsupported channel status: {self.status}")
        for name in (
            "current_value", "previous_value", "change", "percentile", "zscore",
            "peak", "baseline", "deleveraging_progress",
        ):
            setattr(self, name, finite(getattr(self, name)))
        if self.fetched_at is None:
            self.fetched_at = datetime.now(timezone.utc).isoformat()
        note = staleness_note(self.status, self.frequency, self.stale_days)
        if note:
            self.status = "stale"
            self.coverage_notes.append(note)
        if self.status not in AVAILABLE_STATUSES and self.current_value is not None:
            raise ValueError("unavailable/error channels cannot carry a current value")

    def to_dict(self) -> dict:
        return asdict(self)


def channel_normalization_progress(peak: float | None, current: float | None, baseline: float | None) -> dict:
    peak, current, baseline = map(finite, (peak, current, baseline))
    if peak is None or current is None or baseline is None:
        return {"status": "unavailable", "progress": None,
                "reason": "peak/current/baseline must all be finite"}
    if peak <= baseline:
        return {"status": "unavailable", "progress": None,
                "reason": "peak must be greater than baseline"}
    raw = (peak - current) / (peak - baseline)
    return {
        "status": "available", "progress": min(1.0, max(0.0, raw)),
        "raw_progress": raw, "peak": peak, "current": current,
        "baseline": baseline,
        "method": "(peak-current)/(peak-baseline)",
        "metric_name": "channel_normalization_progress",
        "whole_market_measure": False,
    }


def percentile_and_zscore(current: float | None, history: list[float]) -> tuple[float | None, float | None]:
    current = finite(current)
    values = [item for item in (finite(value) for value in history or []) if item is not None]
    if current is None or not values:
        return None, None
    percentile = midrank_ratio(current, values)
    deviation = pstdev(values) if len(values) > 1 else 0.0
    return percentile, ((current - mean(values)) / deviation if deviation else None)


def aggregate_cftc_contracts(rows: list[dict]) -> list[dict]:
    """Aggregate consistent TFF contracts by report date before normalising by OI."""
    grouped: dict[str, dict] = {}
    numeric = (
        "open_interest", "asset_long", "asset_short", "asset_spread",
        "leveraged_long", "leveraged_short", "leveraged_spread",
    )
    for row in rows:
        as_of = str(row.get("as_of") or row.get("report_date") or "")
        name = str(row.get("market_name") or "").strip()
        if not as_of or not name:
            continue
        values = {key: finite(row.get(key)) for key in numeric}
        if any(value is None for value in values.values()) or not values["open_interest"]:
            continue
        bucket = grouped.setdefault(as_of, {"as_of": as_of, "contracts": [], **{key: 0.0 for key in numeric}})
        bucket["contracts"].append(name)
        for key, value in values.items():
            bucket[key] += value
    output = []
    for as_of, bucket in sorted(grouped.items()):
        oi = bucket["open_interest"]
        asset_net = bucket["asset_long"] - bucket["asset_short"]
        leveraged_net = bucket["leveraged_long"] - bucket["leveraged_short"]
        output.append({
            **bucket,
            "asset_manager_net_to_oi": asset_net / oi,
            "leveraged_funds_net_to_oi": leveraged_net / oi,
            "combined_net_to_oi": (asset_net + leveraged_net) / oi,
            "gross_long_to_oi": (bucket["asset_long"] + bucket["leveraged_long"]) / oi,
            "gross_short_to_oi": (bucket["asset_short"] + bucket["leveraged_short"]) / oi,
            "spread_to_oi": (bucket["asset_spread"] + bucket["leveraged_spread"]) / oi,
        })
    return output


def equity_ls_beta_proxy(zscore: float | None) -> float | None:
    zscore = finite(zscore)
    return None if zscore is None else min(1.0, max(0.0, 0.5 + zscore / 6.0))


def estimated_rebalance_notional(
    leverage_multiple: float | None, aum: float | None, underlying_return: float | None
) -> dict:
    """Exact one-period target-reset estimate under a constant daily leverage target.

    Signed notional = L * AUM * (L - 1) * return.  Capital flow and market P&L
    are deliberately separate outputs; they cannot be inferred from AUM change alone.
    """
    leverage_multiple, aum, underlying_return = map(
        finite, (leverage_multiple, aum, underlying_return))
    if leverage_multiple is None or aum is None or underlying_return is None or aum < 0:
        raise ValueError("leverage_multiple, non-negative AUM and return are required")
    pnl = leverage_multiple * aum * underlying_return
    return {
        "estimated_rebalance_notional": leverage_multiple * aum * (leverage_multiple - 1) * underlying_return,
        "estimated_market_pnl": pnl,
        "investor_capital_flow": None,
        "formula": "L*AUM*(L-1)*underlying_return",
        "assumptions": ["daily constant-leverage reset", "no fees, distributions or intraday path adjustment"],
    }


def _finite_returns(values: list[float]) -> list[float]:
    result = [v for item in values if (v := finite(item)) is not None]
    if len(result) != len(values):
        raise ValueError("returns must be finite")
    return result


def risk_parity_implied_leverage(
    fund_returns: list[float], benchmark_returns: list[float], window: int = 63,
) -> dict:
    """Three-month realised-volatility ratio disclosed in the JPM framework."""
    if len(fund_returns) != len(benchmark_returns) or len(fund_returns) < window:
        raise ValueError(f"aligned return arrays with at least {window} observations are required")
    fund = _finite_returns(fund_returns[-window:])
    benchmark = _finite_returns(benchmark_returns[-window:])
    benchmark_vol = pstdev(benchmark)
    return {
        "implied_leverage": pstdev(fund) / benchmark_vol if benchmark_vol else None,
        "fund_realized_volatility": pstdev(fund),
        "benchmark_realized_volatility": benchmark_vol,
        "window": window,
        "methodology_type": "reproducible_calculation",
        "formula": "3m realised volatility of risk-parity fund returns / 3m realised volatility of benchmark returns",
    }


def bivariate_beta(fund_returns: list[float], equity_returns: list[float], bond_returns: list[float]) -> dict:
    """OLS with intercept: fund = alpha + beta_equity*equity + beta_bond*bond."""
    if not (len(fund_returns) == len(equity_returns) == len(bond_returns)) or len(fund_returns) < 3:
        raise ValueError("aligned return arrays with at least three observations are required")
    y = _finite_returns(fund_returns)
    x1 = _finite_returns(equity_returns)
    x2 = _finite_returns(bond_returns)
    my, m1, m2 = mean(y), mean(x1), mean(x2)
    s11 = sum((v - m1) ** 2 for v in x1)
    s22 = sum((v - m2) ** 2 for v in x2)
    s12 = sum((a - m1) * (b - m2) for a, b in zip(x1, x2))
    sy1 = sum((a - m1) * (b - my) for a, b in zip(x1, y))
    sy2 = sum((a - m2) * (b - my) for a, b in zip(x2, y))
    determinant = s11 * s22 - s12 * s12
    if abs(determinant) < 1e-18:
        raise ValueError("equity and bond regressors are collinear")
    beta_equity = (sy1 * s22 - sy2 * s12) / determinant
    beta_bond = (sy2 * s11 - sy1 * s12) / determinant
    alpha = my - beta_equity * m1 - beta_bond * m2
    return {"alpha": alpha, "beta_equity": beta_equity, "beta_bond": beta_bond,
            "sample_size": len(y), "window": "42_trading_days_when_production"}


def momentum_state(value: float) -> tuple[str, str]:
    """Directional state and the trading pressure it implies."""
    if abs(value) < .25:
        return "neutral", "none"
    return ("long", "buy") if value > 0 else ("short", "sell")


def cta_momentum_signal(prices: list[float], short_lookback: int = 84, long_lookback: int = 315) -> dict:
    values = [v for item in prices if (v := finite(item)) is not None and v > 0]
    if len(values) != len(prices) or len(values) <= long_lookback:
        return {"status": "unavailable", "reason": f"requires > {long_lookback} positive prices"}
    returns = [math.log(values[i] / values[i - 1]) for i in range(1, len(values))]
    def signal(lookback: int) -> float:
        sample = returns[-lookback:]
        vol = pstdev(sample)
        return sum(sample) / (vol * math.sqrt(lookback)) if vol else 0.0
    short_z, long_z = signal(short_lookback), signal(long_lookback)
    combined = .5 * short_z + .5 * long_z
    # Extreme signals are damped because the disclosed framework applies a
    # mean-reversion filter instead of treating ever-larger z as linear exposure.
    filtered = math.copysign(3 + (abs(combined) - 3) * .25, combined) if abs(combined) > 3 else combined
    state, pressure = momentum_state(filtered)
    return {
        "status": "proxy", "short_signal": short_z, "long_signal": long_z,
        "combined_zscore": combined, "filtered_zscore": filtered,
        "directional_state": state, "distance_to_flip": abs(filtered),
        "estimated_pressure_direction": pressure,
        "methodology_type": "model_proxy", "lookbacks": [short_lookback, long_lookback],
    }


def coverage_assessment(channels: list[dict], required_total: int | None = None) -> dict:
    total = required_total or len(channels)
    available = [c for c in channels if c.get("status") in AVAILABLE_STATUSES]
    stale = [c for c in channels if c.get("status") == "stale"]
    errors = [c for c in channels if c.get("status") == "error"]
    ratio = len(available) / total if total else 0.0
    if not available:
        status = "UNAVAILABLE"
    elif errors or stale:
        status = "DEGRADED"
    elif len(available) == total:
        status = "COMPLETE"
    else:
        status = "PARTIAL"
    confidence = "high" if status == "COMPLETE" else ("medium" if ratio >= .7 and not stale else ("low" if available else "none"))
    return {
        "assessment_status": status,
        "available_channels": len(available), "total_channels": total,
        "coverage_ratio": ratio, "confidence": confidence,
        "live_channel_ids": [c["channel_id"] for c in available],
        "stale_channel_ids": [c["channel_id"] for c in stale],
        "missing_channel_ids": [c["channel_id"] for c in channels if c.get("status") not in AVAILABLE_STATUSES],
        "aggregate_allowed": ratio >= .70 and len([c for c in available if c.get("status") == "live"]) >= 4 and not stale,
    }


def _change_phrase(channel: dict, change: float) -> str:
    label = channel.get("channel_name") or channel.get("channel_id")
    semantics = channel.get("change_semantics") or "stock"
    higher_means = channel.get("higher_means") or "context_dependent"
    positive = change > 0
    directional_phrases = {
        "broader_participation": ("市場廣度改善", "市場廣度轉弱"),
        "fundamentals_improve": ("基本面確認改善", "基本面確認轉弱"),
        "stress_worsens": ("波動壓力惡化", "波動壓力緩和"),
        "more_open_interest": ("未平倉量上升", "未平倉量下降"),
        "more_forced_deleveraging_pressure": ("強制去槓桿壓力上升", "強制去槓桿壓力緩和"),
        "capacity_improves": ("槓桿承受能力改善", "槓桿承受能力轉弱"),
    }
    phrases = {
        "leverage_stock": ("槓桿存量上升", "槓桿存量收縮"),
        "capital_flow": ("資金流入", "資金流出"),
        "forced_deleveraging": ("強制去槓桿壓力上升", "強制去槓桿壓力緩和"),
        "capacity": ("槓桿承受能力改善", "槓桿承受能力轉弱"),
        "stress_confirmation": ("壓力確認走強", "壓力確認降溫"),
        "two_sided_positioning": ("淨倉位指標上升", "淨倉位指標下降"),
        "stock": ("指標上升", "指標下降"),
    }
    selected = directional_phrases.get(higher_means, phrases.get(semantics, phrases["stock"]))
    return f"{label}：{selected[0 if positive else 1]} ({change:+.3g})"


def generate_narrative(
    market: str, channels: list[dict], coverage: dict, long_term: dict | None = None
) -> dict:
    observed, estimated, proxies, unavailable, stale = [], [], [], [], []
    for channel in channels:
        label = channel.get("channel_name") or channel.get("channel_id")
        status = channel.get("status")
        change = finite(channel.get("change"))
        percentile = finite(channel.get("percentile"))
        progress = finite(channel.get("deleveraging_progress"))
        fact = f"{label}：{status}"
        if percentile is not None:
            fact += f"，歷史分位 {percentile * 100:.0f}%"
        if change is not None:
            fact += f"，變動 {change:+.3g}"
        if progress is not None:
            fact += f"，渠道正常化進度 {progress * 100:.0f}%"
        if status in {"live", "delayed"}:
            observed.append(fact)
        elif status == "proxy":
            proxies.append(fact)
        elif status == "stale":
            stale.append(fact)
        elif status in {"proprietary_unavailable", "public_unavailable", "error", "not_applicable"}:
            unavailable.append(fact)
        if channel.get("methodology_type") in {"estimated", "model_proxy"}:
            estimated.append(fact)
    # A failed channel may still carry context metrics; it is never evidence.
    available = [c for c in channels if c.get("status") in AVAILABLE_STATUSES]
    elevated = max((c for c in available if (finite(c.get("percentile")) or 0) >= .8),
                   key=lambda c: float(c["percentile"]), default=None)
    change_facts = [
        _change_phrase(channel, change)
        for channel in available
        if (change := finite(channel.get("change"))) not in (None, 0)
    ]
    normalized = [c for c in available if (finite(c.get("deleveraging_progress")) or 0) >= .8]
    synthesis = (
        f"{market} 槓桿評估為 {coverage['assessment_status']}，覆蓋 "
        f"{coverage['available_channels']}/{coverage['total_channels']} 個渠道。"
    )
    if elevated:
        synthesis += f"最高擁擠證據來自 {elevated['channel_name']}。"
    if change_facts:
        synthesis += "；".join(change_facts[:4]) + "。"
    if normalized:
        synthesis += f"接近正常化的渠道包括 {'、'.join(c['channel_name'] for c in normalized[:3])}。"
    if not coverage.get("aggregate_allowed"):
        synthesis += "現有覆蓋不足以形成全市場去槓桿完成百分比。"
    implication = "槓桿資料只提供市場結構、流動性與尾部風險背景；不直接改寫期權方向概率、勝率、預期報酬或交易建議。"
    if long_term:
        implication += "長期需求/供給帳與短期去槓桿分開呈現，方向可能相反。"
    return {
        "language": "zh-TW", "synthesis": synthesis,
        "observed_facts": observed, "estimated": estimated, "proxies": proxies,
        "unavailable": unavailable, "stale": stale, "limitations": [
            "各渠道保留原生頻率與 as-of，不偽同步。",
            "proxy 不代表 JPM Prime Book 或其他私有倉位。",
        ],
        "implication_for_options": implication,
    }
