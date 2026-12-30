"""Stable, machine-readable formula metadata for macro-liquidity components.

The numerical implementations remain in their component modules.  This registry
only describes those calculations so API consumers can render methodology
without parsing prose or relying on translated display labels.
"""

from __future__ import annotations

from copy import deepcopy


COMPONENT_IDS = {
    "Funding Stress": "funding_stress",
    "Reserve Scarcity": "reserve_scarcity",
    "Fed Balance Sheet Liquidity Proxy": "fed_liquidity_proxy",
    "Volatility Term Stress": "volatility_term",
    "Rate / Real Yield Stress": "rates_stress",
    "Dollar Stress": "dollar_stress",
    "Yen Carry Stress": "yen_carry",
    "Oil / Inflation Context": "inflation_context",
}


METHODOLOGY: dict[str, dict] = {
    "funding_stress": {
        "formulae": [
            {"id": "sofr_iorb", "expression": "(SOFR - IORB) * 100", "units": "bp", "series": ["SOFR", "IORB"]},
            {"id": "effr_iorb", "expression": "(EFFR - IORB) * 100", "units": "bp", "series": ["EFFR", "IORB"]},
            {"id": "tgcr_iorb", "expression": "(TGCRRATE - IORB) * 100", "units": "bp", "series": ["TGCRRATE", "IORB"]},
            {"id": "sofr_tgcr", "expression": "(SOFR - TGCRRATE) * 100", "units": "bp", "series": ["SOFR", "TGCRRATE"]},
            {"id": "sma", "expression": "SMA_n = mean(Spread[t-n+1:t])", "units": "bp", "series": []},
            {"id": "z_score", "expression": "Z_n = (X_t - mean(X_n)) / std(X_n)", "units": "z-score", "series": []},
            {"id": "percentile", "expression": "Pctl(X) = 100 * [count(history < X) + 0.5 * count(history = X)] / N", "units": "%", "series": []},
            {"id": "persistence_20", "expression": "Persistence20 = 5 * count(Spread > 0 over last 20 days)", "units": "0-100", "series": []},
            {"id": "spread_stress", "expression": "SpreadStress = clamp(0.70 * Pctl(Spread) + 0.30 * Persistence20, 0, 100)", "units": "0-100", "series": []},
        ],
        "score_expression": "FundingStress = mean(available SpreadStress values and current SRF historical percentile, with zero stress at zero usage)",
        "historical_windows": {"percentile": "up to 2520 daily observations", "z_score": ["60D", "90D"], "persistence": "20D"},
        "calibration_status": "HEURISTIC_UNCALIBRATED",
    },
    "reserve_scarcity": {
        "formulae": [
            {"id": "reserve_assets_ratio", "expression": "Reserve/Assets = (WRESBAL / 1000) / TLAACBW027SBOG", "units": "ratio", "series": ["WRESBAL", "TLAACBW027SBOG"]},
            {"id": "reserve_drawdown", "expression": "Drawdown52W = (CurrentReserves / PeakReserves52W - 1) * 100", "units": "%", "series": ["WRESBAL"]},
            {"id": "reserve_scarcity_score", "expression": "ReserveScarcity = 100 - [0.40 * Pctl(Reserves) + 0.60 * Pctl(Reserve/Assets)]", "units": "0-100", "series": ["WRESBAL", "TLAACBW027SBOG"]},
        ],
        "score_expression": "ReserveScarcity = 100 - [0.40 * Pctl(Reserves) + 0.60 * Pctl(Reserve/Assets)]",
        "historical_windows": {"percentile": "up to 520 weekly observations", "drawdown": "52W", "direction": "4W"},
        "calibration_status": "HEURISTIC_UNCALIBRATED",
    },
    "fed_liquidity_proxy": {
        "formulae": [
            {"id": "fed_liquidity_proxy", "expression": "Proxy = WALCL_mn - WDTGAL_mn - (RRPONTSYD_bn * 1000)", "units": "USD mn", "series": ["WALCL", "WDTGAL", "RRPONTSYD"]},
            {"id": "change_13w", "expression": "Change13W = Proxy_t - Proxy_(t-13)", "units": "USD mn", "series": []},
            {"id": "rate_of_change_13w", "expression": "ROC13W = Change13W / Proxy_(t-13) * 100", "units": "%", "series": []},
            {"id": "fed_liquidity_score", "expression": "FedLiquidityStress = 100 - Pctl(Change13W versus historical 13W changes)", "units": "0-100", "series": []},
        ],
        "score_expression": "FedLiquidityStress = 100 - Pctl(Change13W versus historical 13W changes)",
        "historical_windows": {"percentile": "all point-in-time 13W changes", "level_percentile": "up to 520 weekly observations"},
        "calibration_status": "HEURISTIC_UNCALIBRATED",
    },
    "volatility_term": {
        "formulae": [
            {"id": "vix_vix3m", "expression": "VIX Term Ratio = VIX / VIX3M", "units": "ratio", "series": ["VIX", "VIX3M"]},
            {"id": "vx_ratios", "expression": "VX1/VX2 and VX1/VX3 use actual standard-month VX settlements", "units": "ratio", "series": ["VX1", "VX2", "VX3"]},
            {"id": "vx_curve_score", "expression": "VXCurveStress = clamp(50 + (VX1/VX3 - 1) * 1000, 0, 100)", "units": "0-100", "series": ["VX1", "VX3"]},
        ],
        "score_expression": "VolatilityTermStress = mean(available Pctl(VIX/VIX3M) and VXCurveStress)",
        "historical_windows": {"vix_ratio_percentile": "up to 2520 daily observations", "persistence": "20D"},
        "calibration_status": "HEURISTIC_UNCALIBRATED",
    },
    "rates_stress": {
        "formulae": [
            {"id": "yield_change", "expression": "YieldChange_n(bp) = (Yield_t - Yield_(t-n)) * 100", "units": "bp", "series": ["DGS10", "DFII10", "T10YIE", "DGS2"]},
            {"id": "absolute_shock_percentile", "expression": "ShockPctl = Pctl(abs(YieldChange_5D) versus abs historical 5D changes)", "units": "%", "series": []},
            {"id": "yield_shock_score", "expression": "YieldStress = ShockPctl when Change5D > 0, otherwise 0", "units": "0-100", "series": ["DGS10", "DFII10"]},
            {"id": "yield_identity", "expression": "DGS10 approximately equals DFII10 + T10YIE", "units": "%", "series": ["DGS10", "DFII10", "T10YIE"]},
        ],
        "score_expression": "RatesStress = mean(available DGS10 and DFII10 YieldStress values)",
        "historical_windows": {"shock_percentile": "up to 2520 daily observations", "z_score": "252 daily 5D changes"},
        "calibration_status": "HEURISTIC_UNCALIBRATED",
    },
    "dollar_stress": {
        "formulae": [
            {"id": "log_return", "expression": "r_t = ln(DTWEXBGS_t / DTWEXBGS_(t-1))", "units": "log return", "series": ["DTWEXBGS"]},
            {"id": "dollar_return", "expression": "Return_n = DTWEXBGS_t / DTWEXBGS_(t-n) - 1", "units": "return", "series": ["DTWEXBGS"]},
            {"id": "dollar_rv20", "expression": "RV20 = std(log returns over 20 sessions) * sqrt(252)", "units": "annualized volatility", "series": ["DTWEXBGS"]},
            {"id": "dollar_score", "expression": "DollarStress = 0.65 * Pctl(Return_5D) + 0.35 * Pctl(RV20)", "units": "0-100", "series": ["DTWEXBGS"]},
        ],
        "score_expression": "DollarStress = 0.65 * Pctl(Return_5D) + 0.35 * Pctl(RV20)",
        "historical_windows": {"percentile": "up to 2520 daily observations", "z_score": "252 daily observations", "realized_volatility": "20D"},
        "calibration_status": "HEURISTIC_UNCALIBRATED",
    },
    "yen_carry": {
        "formulae": [
            {"id": "jpy_appreciation", "expression": "JPYAppreciation_h = -(USDJPY_t / USDJPY_(t-h) - 1)", "units": "return", "series": ["DEXJPUS"]},
            {"id": "usdjpy_rv20", "expression": "RV20 = std(ln(FX_t / FX_(t-1)), 20D) * sqrt(252)", "units": "annualized volatility", "series": ["DEXJPUS"]},
            {"id": "us_jp_2y", "expression": "USJP2YSpread = US2Y - JP2Y", "units": "%", "series": ["DGS2", "JP2Y"]},
            {"id": "spread_compression", "expression": "SpreadCompression_h = Spread_t - Spread_(t-h)", "units": "%", "series": ["DGS2", "JP2Y"]},
            {"id": "tonar_shock", "expression": "DeltaTONAR_h = TONAR_t - TONAR_(t-h)", "units": "%", "series": ["TONAR"]},
            {"id": "jp_short_rate_shock", "expression": "DeltaJPShortRate_h = BOJPolicyContext_t - BOJPolicyContext_(t-h)", "units": "%", "series": ["BOJ_POLICY"]},
            {"id": "standardized_dv01", "expression": "DV01_standardized ≈ ModifiedDuration * MarketValue * 0.0001", "units": "USD/bp", "series": []},
            {"id": "duration_pnl", "expression": "StandardizedDurationPnL ≈ -DV01_standardized * YieldChange_bp", "units": "USD", "series": []},
            {"id": "duration_percentage_shock", "expression": "DeltaP/P ≈ -ModifiedDuration * DeltaYield", "units": "return", "series": []},
            {"id": "fx_duration_resonance", "expression": "FXDurationResonance = S_FX * S_Duration / 100", "units": "0-100", "series": []},
            {"id": "fx_funding_resonance", "expression": "FXFundingResonance = S_FX * S_Funding / 100", "units": "0-100", "series": []},
            {"id": "fx_volatility_resonance", "expression": "FXVolatilityResonance = S_FX * S_Volatility / 100", "units": "0-100", "series": []},
            {"id": "full_resonance", "expression": "FullResonance = (S_FX * S_Funding * S_Duration * S_Volatility)^(1/4)", "units": "0-100", "series": []},
            {"id": "yen_carry_composite", "expression": "YenCarryStress = sum(w_i * availability_i * freshness_i * completeness_i * source_quality_i * S_i) / sum(w_i * availability_i * freshness_i * completeness_i * source_quality_i)", "units": "0-100", "series": []},
        ],
        "score_expression": "YenCarryStress = effective-weighted mean of S_FX, S_Funding, S_Duration and S_Resonance",
        "historical_windows": {"percentile": "up to 2520 PIT daily observations", "realized_volatility": "20D", "shocks": ["1D", "5D", "20D"]},
        "calibration_status": "HEURISTIC_UNCALIBRATED",
    },
    "inflation_context": {
        "formulae": [
            {"id": "wti_return", "expression": "WTIReturn_n = WTI_t / WTI_(t-n) - 1, n in {5, 20}", "units": "return", "series": ["DCOILWTICO"]},
            {"id": "inflation_yield_change", "expression": "YieldChange_n(bp) = (Yield_t - Yield_(t-n)) * 100, n in {5, 20}", "units": "bp", "series": ["T10YIE", "DGS10", "DFII10"]},
        ],
        "score_expression": None,
        "historical_windows": {"change": ["5D", "20D"]},
        "calibration_status": "CONTEXT_ONLY_NOT_SCORED",
    },
}


def component_id(name: str) -> str:
    """Return the stable API identifier for a display name."""
    return COMPONENT_IDS[name]


def methodology_for(name: str) -> dict:
    """Return an isolated metadata copy so callers cannot mutate the registry."""
    return enrich_methodology(deepcopy(METHODOLOGY[component_id(name)]))


def enrich_methodology(methodology: dict, *, version: str = "macro-methodology/2.0") -> dict:
    """Fill the bilingual runtime metadata contract without duplicating formulae."""
    output = deepcopy(methodology)
    output.setdefault("methodology_version", version)
    for formula in output.get("formulae", []):
        formula.setdefault("explanation_zh", f"{formula['id']} 的後端實際計算式。")
        formula.setdefault("explanation_en", f"Backend runtime calculation for {formula['id']}.")
        formula.setdefault("assumptions", [])
        formula.setdefault("limitations", [])
        formula.setdefault("source_fields", list(formula.get("series", [])))
        formula.setdefault("methodology_version", output["methodology_version"])
    return output
