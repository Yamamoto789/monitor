"""可執行、可審計的期權策略規劃器。

本模組把主觀劇本轉成四個可量化步驟：
1. 依 DTE、Delta、價差、成交量與 OI 篩選合約；
2. 依權利金預算或現金擔保能力計算張數；
3. 聚合解析 Greeks，並計算到期損益情境；
4. 回傳參數化的離場／展期規則。

IV/VIX 只用作成本與風險濾網。方向由呼叫者選定的 playbook 表達，本模組不會
由波動率水位自行產生看多或看空訊號。
"""

from __future__ import annotations

from typing import Any
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from market_calendar import year_fraction_to_expiry


CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
SUPPORTED_PLAYBOOKS = {
    "long_call", "protective_put", "bullish_risk_reversal",
}


def load_strategy_params() -> dict:
    with open(CONFIG_DIR / "strategy_params.json", "r", encoding="utf-8") as handle:
        return json.load(handle)


def _number(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return float(default)
    number = float(value)
    return number if math.isfinite(number) else float(default)


def _days_to_expiry(expiration: str, as_of: str, market: str) -> float:
    """Use the market's exact expiry clock instead of date subtraction."""
    return year_fraction_to_expiry(as_of, expiration, market) * 365.0


def _contract_id(symbol: str, option: dict) -> str:
    side = "C" if option["type"] == "call" else "P"
    strike = float(option["strike"])
    strike_label = str(int(strike)) if strike.is_integer() else f"{strike:g}"
    return f"{symbol}-{option['expiration']}-{strike_label}-{side}"


def _quote(option: dict) -> dict | None:
    bid, ask = _number(option.get("bid")), _number(option.get("ask"))
    if bid <= 0 or ask <= 0 or ask < bid:
        return None
    mid = (bid + ask) / 2
    return {
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "spread": ask - bid,
        "spread_to_mid": (ask - bid) / mid,
    }


def _score_contract(
    option: dict,
    *,
    option_type: str,
    as_of: str,
    market: str,
    target_dte: int,
    dte_range: list,
    target_abs_delta: float,
    delta_range: list,
    selector: dict,
) -> tuple[dict | None, str | None]:
    if option.get("type") != option_type:
        return None, "wrong_option_type"
    try:
        dte = _days_to_expiry(option["expiration"], as_of, market)
    except (KeyError, TypeError, ValueError):
        return None, "invalid_expiration"
    if not dte_range[0] <= dte <= dte_range[1]:
        return None, "dte_out_of_range"

    delta = option.get("greeks", {}).get("delta")
    if isinstance(delta, bool) or not isinstance(delta, (int, float)):
        return None, "missing_delta"
    abs_delta = abs(float(delta))
    if not delta_range[0] <= abs_delta <= delta_range[1]:
        return None, "delta_out_of_range"

    quote = _quote(option)
    if quote is None:
        return None, "invalid_two_sided_quote"
    if quote["spread_to_mid"] > selector["max_spread_to_mid"]:
        return None, "spread_too_wide"
    if _number(option.get("volume")) < selector["min_volume"]:
        return None, "volume_too_low"
    if _number(option.get("open_interest")) < selector["min_open_interest"]:
        return None, "open_interest_too_low"

    dte_scale = max(target_dte - dte_range[0], dte_range[1] - target_dte, 1)
    delta_scale = max(
        target_abs_delta - delta_range[0],
        delta_range[1] - target_abs_delta,
        0.01,
    )
    weights = selector["weights"]
    score = (
        weights["dte"] * abs(dte - target_dte) / dte_scale
        + weights["delta"] * abs(abs_delta - target_abs_delta) / delta_scale
        + weights["spread"] * quote["spread_to_mid"] / selector["max_spread_to_mid"]
    )
    return {
        "option": option,
        "dte": round(dte, 6),
        "delta": float(delta),
        "quote": quote,
        "selection_score": round(score, 8),
    }, None


def select_contract(
    normalized: dict,
    *,
    option_type: str,
    target_dte: int,
    dte_range: list,
    target_abs_delta: float,
    delta_range: list,
    selector: dict,
    expiration: str | None = None,
) -> dict:
    """選出最低分的合約；分數越低代表越接近目標且價差越窄。"""
    as_of = normalized["timestamp"]
    market = normalized["market"]
    candidates = []
    rejected: Counter[str] = Counter()
    for option in normalized.get("options") or []:
        if expiration is not None and option.get("expiration") != expiration:
            continue
        candidate, reason = _score_contract(
            option,
            option_type=option_type,
            as_of=as_of,
            market=market,
            target_dte=target_dte,
            dte_range=dte_range,
            target_abs_delta=target_abs_delta,
            delta_range=delta_range,
            selector=selector,
        )
        if candidate is None:
            rejected[reason or "unspecified"] += 1
        else:
            candidates.append(candidate)
    candidates.sort(key=lambda row: (
        row["selection_score"],
        row["quote"]["spread_to_mid"],
        -_number(row["option"].get("open_interest")),
    ))
    return {
        "selected": candidates[0] if candidates else None,
        "eligible_contracts": len(candidates),
        "rejected_contracts": dict(sorted(rejected.items())),
    }


def _select_risk_reversal_pair(normalized: dict, config: dict, target_dte: int) -> dict:
    """同到期日配對 Call/Put，避免把兩個期限風險誤拼成單一策略。"""
    selector = config["selector"]
    as_of = normalized["timestamp"]
    market = normalized["market"]
    playbook = config["playbooks"]["bullish_risk_reversal"]
    by_expiration = sorted({
        option.get("expiration") for option in normalized.get("options") or []
        if option.get("expiration")
    })
    pairs = []
    rejected: Counter[str] = Counter()
    for expiration in by_expiration:
        try:
            dte = _days_to_expiry(expiration, as_of, market)
        except (TypeError, ValueError):
            continue
        if not playbook["dte_range"][0] <= dte <= playbook["dte_range"][1]:
            continue
        call = select_contract(
            normalized,
            option_type="call",
            target_dte=target_dte,
            dte_range=playbook["dte_range"],
            target_abs_delta=playbook["call_target_abs_delta"],
            delta_range=playbook["call_delta_range"],
            selector=selector,
            expiration=expiration,
        )
        put = select_contract(
            normalized,
            option_type="put",
            target_dte=target_dte,
            dte_range=playbook["dte_range"],
            target_abs_delta=playbook["put_target_abs_delta"],
            delta_range=playbook["put_delta_range"],
            selector=selector,
            expiration=expiration,
        )
        if call["selected"] and put["selected"]:
            pairs.append({
                "expiration": expiration,
                "dte": round(dte, 6),
                "call": call["selected"],
                "put": put["selected"],
                "selection_score": (
                    call["selected"]["selection_score"]
                    + put["selected"]["selection_score"]
                ),
            })
        else:
            rejected["expiration_missing_eligible_pair"] += 1
    pairs.sort(key=lambda row: (row["selection_score"], abs(row["dte"] - target_dte)))
    return {
        "selected": pairs[0] if pairs else None,
        "eligible_pairs": len(pairs),
        "rejected_expirations": dict(rejected),
    }


def _premium_unit_value(quote: float, spot: float, quote_mode: str) -> float:
    return quote * spot if quote_mode == "underlying_units" else quote


def _contract_multiplier(option: dict, market: str, config: dict) -> tuple[float | None, str | None]:
    for field in ("contract_multiplier", "contract_size"):
        value = option.get(field)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value > 0
        ):
            return float(value), f"option.{field}"
    configured = config["contract_multiplier"].get(market)
    if (
        isinstance(configured, (int, float))
        and not isinstance(configured, bool)
        and math.isfinite(configured)
        and configured > 0
    ):
        return float(configured), f"config.contract_multiplier.{market}"
    return None, None


def _data_quality_gate(market_context: dict | None, config: dict) -> dict:
    quality = dict((market_context or {}).get("data_quality") or {})
    if not quality:
        return {
            "status": "not_provided",
            "blocked": False,
            "reasons": [],
        }
    policy = config.get("data_quality_gate") or {}
    reasons = []
    if quality.get("status") in policy.get(
        "block_statuses", ["unavailable", "degraded"]
    ):
        reasons.append(f"data_quality.status={quality.get('status')}")
    if policy.get("block_if_stale", True) and quality.get("stale") is True:
        reasons.append("quote timestamp is stale")
    if (
        policy.get("block_if_future_timestamp", True)
        and _number(quality.get("future_timestamp_seconds")) > 0
    ):
        reasons.append("quote timestamp is in the future")
    if (
        policy.get("block_if_invalid_quotes", True)
        and _number(quality.get("invalid_bid_ask_ratio")) > 0
    ):
        reasons.append("invalid or crossed quotes are present")
    return {
        "status": "blocked" if reasons else "pass",
        "blocked": bool(reasons),
        "reasons": reasons,
        "data_quality_status": quality.get("status"),
        "warnings": list(quality.get("warnings") or []),
    }


def _analytic_greeks(
    spot: float,
    strike: float,
    time_to_expiry: float,
    iv: float,
    rate: float,
    dividend_yield: float,
    option_type: str,
    *,
    black76: bool,
) -> dict:
    """統一單位的解析 Greeks；vega 為每 1 vol point，theta 為每日。"""
    t = max(time_to_expiry, 1 / 365 / 24)
    sigma = max(iv, 1e-9)
    sqrt_t = math.sqrt(t)
    if black76:
        d1 = (math.log(spot / strike) + 0.5 * sigma * sigma * t) / (sigma * sqrt_t)
        d2 = d1 - sigma * sqrt_t
        discount = math.exp(-rate * t)
        n_d1 = 0.5 * (1 + math.erf(d1 / math.sqrt(2)))
        n_d2 = 0.5 * (1 + math.erf(d2 / math.sqrt(2)))
        call_delta = discount * n_d1
        gamma = discount * math.exp(-0.5 * d1 * d1) / (
            math.sqrt(2 * math.pi) * spot * sigma * sqrt_t
        )
        if option_type == "call":
            price = discount * (spot * n_d1 - strike * n_d2)
        else:
            price = discount * (
                strike * (1 - n_d2) - spot * (1 - n_d1)
            )
    else:
        d1 = (
            math.log(spot / strike)
            + (rate - dividend_yield + 0.5 * sigma * sigma) * t
        ) / (sigma * sqrt_t)
        d2 = d1 - sigma * sqrt_t
        n_d1 = 0.5 * (1 + math.erf(d1 / math.sqrt(2)))
        n_d2 = 0.5 * (1 + math.erf(d2 / math.sqrt(2)))
        dividend_discount = math.exp(-dividend_yield * t)
        call_delta = dividend_discount * n_d1
        gamma = dividend_discount * math.exp(-0.5 * d1 * d1) / (
            math.sqrt(2 * math.pi) * spot * sigma * sqrt_t
        )
    delta = call_delta if option_type == "call" else call_delta - (
        math.exp(-rate * t) if black76 else math.exp(-dividend_yield * t)
    )
    density = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
    vega = (
        math.exp(-rate * t) if black76 else math.exp(-dividend_yield * t)
    ) * spot * density * sqrt_t
    theta_diffusion = -spot * density * sigma / (2 * sqrt_t)
    if black76:
        theta_annual = rate * price + math.exp(-rate * t) * theta_diffusion
    elif option_type == "call":
        theta_annual = (
            math.exp(-dividend_yield * t) * theta_diffusion
            - rate * strike * math.exp(-rate * t) * n_d2
            + dividend_yield * spot * math.exp(-dividend_yield * t) * n_d1
        )
    else:
        theta_annual = (
            math.exp(-dividend_yield * t) * theta_diffusion
            + rate * strike * math.exp(-rate * t) * (1 - n_d2)
            - dividend_yield * spot * math.exp(-dividend_yield * t) * (1 - n_d1)
        )
    return {
        "delta": delta,
        "gamma": gamma,
        "vega_per_1pct_iv": vega * 0.01,
        "theta_per_day": theta_annual / 365,
    }


def _aggregate_greeks(
    legs: list,
    *,
    spot: float,
    rate: float,
    black76: bool,
    underlying_units: float = 0,
) -> dict:
    totals: dict[str, float] = defaultdict(float)
    totals["delta"] = underlying_units
    for leg in legs:
        option = leg["option"]
        greeks = _analytic_greeks(
            spot,
            float(option["strike"]),
            leg["dte"] / 365.0,
            _number(option.get("iv")),
            _number(option.get("risk_free_rate"), rate),
            _number(option.get("dividend_yield")),
            option["type"],
            black76=black76,
        )
        scale = leg["side"] * leg["quantity"] * leg["multiplier"]
        for name, value in greeks.items():
            totals[name] += value * scale
    return {
        "delta_underlying_units": round(totals["delta"], 6),
        "gamma_delta_change_per_price_unit": round(totals["gamma"], 8),
        "vega_currency_per_1pct_iv": round(totals["vega_per_1pct_iv"], 6),
        "theta_currency_per_day": round(totals["theta_per_day"], 6),
        "method": "analytic_black_76" if black76 else "analytic_black_scholes_merton",
        "unit_note": "Greeks 以統一解析模型重算；未混用交易所可能採不同單位的原生 Gamma/Vega/Theta。",
    }


def _scenario_rows(
    legs: list,
    *,
    spot: float,
    underlying_units: float,
    scenario_returns: list,
) -> list:
    rows = []
    for return_fraction in scenario_returns:
        terminal = max(0.0, spot * (1 + return_fraction))
        pnl = underlying_units * (terminal - spot)
        for leg in legs:
            option = leg["option"]
            intrinsic = (
                max(terminal - option["strike"], 0)
                if option["type"] == "call"
                else max(option["strike"] - terminal, 0)
            )
            pnl += (
                leg["side"] * intrinsic * leg["quantity"] * leg["multiplier"]
                - leg["premium_cash"]
            )
        rows.append({
            "underlying_return": round(return_fraction, 4),
            "terminal_price": round(terminal, 6),
            "pnl_at_expiry": round(pnl, 2),
        })
    return rows


def _public_leg(symbol: str, leg: dict) -> dict:
    option, quote = leg["option"], leg["quote"]
    return {
        "action": "buy" if leg["side"] > 0 else "sell",
        "contract": _contract_id(symbol, option),
        "expiration": option["expiration"],
        "dte": leg["dte"],
        "type": option["type"],
        "strike": option["strike"],
        "delta": round(leg["delta"], 6),
        "iv": option.get("iv"),
        "quantity": leg["quantity"],
        "contract_multiplier": leg["multiplier"],
        "contract_multiplier_source": leg["multiplier_source"],
        "execution_price": quote["ask"] if leg["side"] > 0 else quote["bid"],
        "bid": quote["bid"],
        "ask": quote["ask"],
        "spread_to_mid": round(quote["spread_to_mid"], 6),
        "volume": option.get("volume"),
        "open_interest": option.get("open_interest"),
        "selection_score": leg["selection_score"],
        "premium_cash_flow": round(-leg["premium_cash"], 2),
    }


def _volatility_filter(playbook: str, market_context: dict | None) -> dict:
    context = market_context or {}
    regime, vix = context.get("volatility_regime", "unknown"), context.get("vix")
    cautions = []
    if regime == "high" and playbook in {"long_call", "protective_put"}:
        cautions.append("高 IV 會提高買方權利金與 Vega 回落風險，需比較替代結構或縮小部位。")
    if vix is not None:
        cautions.append("VIX 僅描述波動率定價環境，不作為本策略的方向訊號。")
    return {
        "volatility_regime": regime,
        "vix": vix,
        "directional_signal_from_volatility": False,
        "status": "review" if cautions else "pass",
        "cautions": cautions,
    }


def plan_strategy(
    normalized: dict,
    *,
    playbook: str,
    capital: float,
    underlying_units: float = 0,
    quantity: int | None = None,
    target_dte: int | None = None,
    config: dict | None = None,
    market_context: dict | None = None,
) -> dict:
    """建立策略計畫；capital 是可投入／擔保的帳戶計價貨幣金額。"""
    if playbook not in SUPPORTED_PLAYBOOKS:
        raise ValueError(f"unsupported playbook: {playbook}")
    if capital <= 0:
        raise ValueError("capital must be positive")
    if quantity is not None and (
        isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1
    ):
        raise ValueError("quantity must be a positive integer")
    if underlying_units < 0:
        raise ValueError("underlying_units cannot be negative")

    config = config or load_strategy_params()
    playbook_config = config["playbooks"][playbook]
    quality_gate = _data_quality_gate(market_context, config)
    if quality_gate["blocked"]:
        return {
            "status": "data_quality_blocked",
            "playbook": playbook,
            "data_quality_gate": quality_gate,
            "message": "行情品質未通過策略規劃閘門，不生成可執行部位。",
        }
    target_dte = int(target_dte or playbook_config["target_dte"])
    if not playbook_config["dte_range"][0] <= target_dte <= playbook_config["dte_range"][1]:
        raise ValueError("target_dte must be inside the configured dte_range")
    market = normalized["market"]
    spot = float(normalized["underlying_price"])
    quote_mode = config["premium_quote_mode"].get(
        market, config["premium_quote_mode"]["default"]
    )
    source_metadata = dict(
        (market_context or {}).get("source_metadata")
        or normalized.get("context", {}).get("source_metadata")
        or {}
    )
    quote_currency = (
        source_metadata.get("quote_currency")
        or config.get("quote_currency", {}).get(
            market, config.get("quote_currency", {}).get("default", "account_currency")
        )
    )
    rate = _number(normalized.get("market_params_used", {}).get("risk_free_rate"))
    black76 = (
        normalized.get("market_params_used", {}).get("pricing_model") == "black_76"
    )
    selector = config["selector"]

    selection_audit = {}
    if playbook == "bullish_risk_reversal":
        pair_result = _select_risk_reversal_pair(normalized, config, target_dte)
        selection_audit = {
            "eligible_pairs": pair_result["eligible_pairs"],
            "rejected_expirations": pair_result["rejected_expirations"],
        }
        if not pair_result["selected"]:
            return {
                "status": "no_eligible_contract",
                "playbook": playbook,
                "selection_audit": selection_audit,
            }
        selected_rows = [
            (pair_result["selected"]["call"], 1),
            (pair_result["selected"]["put"], -1),
        ]
    else:
        option_type = "call" if playbook == "long_call" else "put"
        selected = select_contract(
            normalized,
            option_type=option_type,
            target_dte=target_dte,
            dte_range=playbook_config["dte_range"],
            target_abs_delta=playbook_config["target_abs_delta"],
            delta_range=playbook_config["delta_range"],
            selector=selector,
        )
        selection_audit = {
            "eligible_contracts": selected["eligible_contracts"],
            "rejected_contracts": selected["rejected_contracts"],
        }
        if not selected["selected"]:
            return {
                "status": "no_eligible_contract",
                "playbook": playbook,
                "selection_audit": selection_audit,
            }
        selected_rows = [(selected["selected"], 1)]

    resolved_rows = []
    for row, side in selected_rows:
        multiplier, multiplier_source = _contract_multiplier(
            row["option"], market, config
        )
        if multiplier is None:
            return {
                "status": "requires_market_configuration",
                "playbook": playbook,
                "market": market,
                "contract": _contract_id(normalized["symbol"], row["option"]),
                "message": (
                    "所選合約與市場配置都沒有明確合約乘數；"
                    "為避免錯誤部位規模，不生成交易計畫。"
                ),
                "selection_audit": selection_audit,
            }
        resolved_rows.append((row, side, multiplier, multiplier_source))
    if playbook == "bullish_risk_reversal":
        pair_multipliers = {item[2] for item in resolved_rows}
        if len(pair_multipliers) != 1:
            return {
                "status": "incompatible_contract_multipliers",
                "playbook": playbook,
                "multipliers": sorted(pair_multipliers),
                "message": "Risk Reversal 兩腿合約乘數不同，無法形成一比一標準結構。",
                "selection_audit": selection_audit,
            }

    def premium_per_unit(row: dict, side: int) -> float:
        execution_quote = row["quote"]["ask"] if side > 0 else row["quote"]["bid"]
        return _premium_unit_value(execution_quote, spot, quote_mode)

    per_contract_debit = sum(
        side * premium_per_unit(row, side) * multiplier
        for row, side, multiplier, _source in resolved_rows
    )
    warnings = []
    if playbook == "bullish_risk_reversal":
        put_row, _side, put_multiplier, _source = next(
            item for item in resolved_rows if item[1] < 0
        )
        collateral_per_contract = (
            float(put_row["option"]["strike"]) * put_multiplier
        )
        capital_per_contract = collateral_per_contract + max(per_contract_debit, 0)
        max_by_budget = math.floor(capital / capital_per_contract)
        budget_method = "cash_secured_short_put"
    else:
        premium_budget = capital * playbook_config["premium_budget_fraction"]
        max_by_budget = (
            math.floor(premium_budget / per_contract_debit)
            if per_contract_debit > 0 else 0
        )
        budget_method = "premium_budget"
        if playbook == "protective_put":
            if underlying_units <= 0:
                return {
                    "status": "requires_underlying_units",
                    "playbook": playbook,
                    "message": "protective_put 需要 underlying_units 才能計算對沖張數與剩餘尾部風險。",
                    "selection_audit": selection_audit,
                }
            put_multiplier = resolved_rows[0][2]
            max_by_coverage = math.floor(underlying_units / put_multiplier)
            max_by_budget = min(max_by_budget, max_by_coverage)

    chosen_quantity = quantity if quantity is not None else max_by_budget
    if chosen_quantity > max_by_budget:
        return {
            "status": "budget_exceeded",
            "playbook": playbook,
            "requested_quantity": chosen_quantity,
            "maximum_quantity": max_by_budget,
            "budget_method": budget_method,
            "selection_audit": selection_audit,
        }
    if chosen_quantity < 1:
        return {
            "status": "insufficient_capital",
            "playbook": playbook,
            "maximum_quantity": 0,
            "budget_method": budget_method,
            "selection_audit": selection_audit,
        }

    legs = []
    for row, side, multiplier, multiplier_source in resolved_rows:
        premium_cash = (
            side * premium_per_unit(row, side) * multiplier * chosen_quantity
        )
        legs.append({
            **row,
            "side": side,
            "quantity": chosen_quantity,
            "premium_cash": premium_cash,
            "multiplier": multiplier,
            "multiplier_source": multiplier_source,
        })

    net_debit = sum(leg["premium_cash"] for leg in legs)
    scenarios = _scenario_rows(
        legs,
        spot=spot,
        underlying_units=underlying_units if playbook == "protective_put" else 0,
        scenario_returns=config["scenario_returns"],
    )
    risk = {
        "capital": round(capital, 2),
        "currency": quote_currency,
        "budget_method": budget_method,
        "maximum_quantity": max_by_budget,
        "selected_quantity": chosen_quantity,
        "net_premium_debit": round(net_debit, 2),
    }
    if playbook == "long_call":
        strike = float(legs[0]["option"]["strike"])
        premium_unit = net_debit / (
            chosen_quantity * legs[0]["multiplier"]
        )
        risk.update({
            "maximum_loss": round(net_debit, 2),
            "maximum_profit": "unlimited",
            "break_even_at_expiry": round(strike + premium_unit, 6),
        })
    elif playbook == "protective_put":
        protected_units = chosen_quantity * legs[0]["multiplier"]
        zero_pnl = -underlying_units * spot
        for leg in legs:
            zero_pnl += (
                leg["side"] * leg["option"]["strike"]
                * leg["quantity"] * leg["multiplier"]
                - leg["premium_cash"]
            )
        risk.update({
            "protected_underlying_units": protected_units,
            "hedge_ratio": round(protected_units / underlying_units, 6),
            "maximum_loss_at_zero": round(max(-zero_pnl, 0), 2),
            "remaining_unprotected_units": max(underlying_units - protected_units, 0),
        })
    else:
        put_leg = next(leg for leg in legs if leg["side"] < 0)
        collateral = (
            put_leg["option"]["strike"]
            * put_leg["multiplier"]
            * chosen_quantity
        )
        risk.update({
            "cash_secured_collateral": round(collateral, 2),
            "maximum_loss_at_zero": round(max(collateral + net_debit, 0), 2),
            "maximum_profit": "unlimited",
            "downside_break_even_at_expiry": round(
                put_leg["option"]["strike"]
                + net_debit / (
                    chosen_quantity * put_leg["multiplier"]
                ),
                6,
            ),
            "structure_note": "近零成本不等於低風險；Short Put 在標的歸零情境仍承擔主要尾部虧損。",
        })

    if quote_mode == "underlying_units":
        warnings.append("權利金以標的幣計價，已按當前現貨折算入場現金流；到期實際結算仍受交易所規則影響。")
    oi_freshness = source_metadata.get("open_interest_freshness")
    if oi_freshness:
        warnings.append(f"OI 資料時效：{oi_freshness}")
    if playbook == "protective_put" and risk["remaining_unprotected_units"] > 0:
        warnings.append("部分標的未被 Put 覆蓋，最大虧損仍包含未覆蓋部位。")

    public_legs = [
        _public_leg(normalized["symbol"], leg) for leg in legs
    ]
    selection_constraints = {
        "dte_range": playbook_config["dte_range"],
        "max_spread_to_mid": selector["max_spread_to_mid"],
        "min_volume": selector["min_volume"],
        "min_open_interest": selector["min_open_interest"],
    }
    if playbook == "bullish_risk_reversal":
        selection_constraints.update({
            "call_target_abs_delta": playbook_config["call_target_abs_delta"],
            "call_delta_range": playbook_config["call_delta_range"],
            "put_target_abs_delta": playbook_config["put_target_abs_delta"],
            "put_delta_range": playbook_config["put_delta_range"],
        })
    else:
        selection_constraints.update({
            "target_abs_delta": playbook_config["target_abs_delta"],
            "delta_range": playbook_config["delta_range"],
        })
    return {
        "status": "ready",
        "playbook": playbook,
        "direction_source": "user_selected_playbook",
        "target_dte": target_dte,
        "spot": spot,
        "quote_currency": quote_currency,
        "legs": public_legs,
        "selection_constraints": selection_constraints,
        "selection_audit": selection_audit,
        "risk": risk,
        "portfolio_greeks": _aggregate_greeks(
            legs,
            spot=spot,
            rate=rate,
            black76=black76,
            underlying_units=(
                underlying_units if playbook == "protective_put" else 0
            ),
        ),
        "expiry_scenarios": scenarios,
        "data_quality_gate": quality_gate,
        "volatility_filter": _volatility_filter(playbook, market_context),
        "exit_rules": playbook_config["exit_rules"],
        "warnings": warnings,
        "assumptions": [
            "買入腿按 ask、賣出腿按 bid，未計佣金、滑點、稅費與保證金利息。",
            "情境表是到期損益，不模擬到期前 IV、Gamma、Vega 或流動性變化。",
            "合約乘數優先使用逐合約資料，缺失時才使用 config/strategy_params.json 的市場配置。",
        ],
    }
