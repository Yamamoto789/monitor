"""Published formulae and the heuristic parameters behind each state."""

from __future__ import annotations

from copy import deepcopy

from letf.records import LIQUIDITY_FIELDS


DEFAULT_EPISODE_CONFIG = {
    "methodology_version": "single-stock-letf-episode/2.0",
    "baseline_lookback_sessions": 20,
    "minimum_history_sessions": 20,
    "building_percentile": 80.0,
    "minimum_drawup_from_baseline_pct": 25.0,
    "peak_tolerance_pct": 2.0,
    "complete_progress_pct": 95.0,
    "releveraging_flow_sessions": 5,
    "calibration_status": "HEURISTIC_UNCALIBRATED",
    "flow_heavy_percentile": 80.0,
    "flow_normal_percentile": 40.0,
    "flow_cessation_persistence_sessions": 3,
    "percentile_minimum_history": 20,
    "flow_regime_minimum_history": 20,
    "velocity_minimum_history": 20,
    "footprint_minimum_history": 20,
    "acceleration_percentile_threshold": 80.0,
    "normalization_percentile": 40.0,
    "crowding_percentile": 80.0,
    "stress_approaching_sigma": 1.0,
}

METHODOLOGY: dict = {
    "methodology_version": "us-letf-leverage/3.0",
    "formulae": [
        {"id": "estimated_net_capital_flow", "expression": "Flow_t = ReportedNetCreationRedemption_t; otherwise DeltaShares_adjusted * NAV_t", "units": "USD"},
        {"id": "capital_flow", "expression": "Flow_t = ReportedNetCreationRedemption_t; otherwise (Shares_t - Shares_(t-1) * SplitAdjustmentFactor_t) * NAV_t", "units": "USD"},
        {"id": "historical_cost_capital_stock", "expression": "CapitalStock_t = CapitalStock_anchor + sum(Flow_tau)", "units": "USD"},
        {"id": "gross_leveraged_exposure", "expression": "GrossExposure_u = sum(AUM_i * abs(L_i))", "units": "USD"},
        {"id": "gross_target_exposure", "expression": "GrossExposure_u = sum(AUM_i * abs(L_i))", "units": "USD"},
        {"id": "net_directional_exposure", "expression": "NetExposure_u = sum(AUM_i * L_i)", "units": "USD"},
        {"id": "structural_progress", "expression": "StructuralProgress = 100 * (Peak - Current) / (Peak - Baseline), when Peak > Baseline", "units": "%"},
        {"id": "deleveraging_progress", "expression": "StructuralProgress = 100 * (Peak - Current) / (Peak - Baseline), when Peak > Baseline", "units": "%"},
        {"id": "leverage_footprint", "expression": "CapitalFootprint = GrossCapitalStock / FreeFloatMarketCap", "units": "ratio"},
        {"id": "exposure_footprint", "expression": "ExposureFootprint = GrossTargetExposure / FreeFloatMarketCap", "units": "ratio"},
        {"id": "peak_reduction", "expression": "PeakReduction_h = 100 * (max(CapitalStock over PIT window h) - Current) / max(CapitalStock over PIT window h)", "units": "%"},
        {"id": "progress_velocity", "expression": "ProgressVelocity_h = StructuralProgress_t - StructuralProgress_(t-h)", "units": "percentage_points"},
        {"id": "redemption_intensity", "expression": "RedemptionIntensity_h = max(-CapitalFlow_h, 0) / BeginningOfWindowCapitalStock", "units": "ratio"},
        {"id": "flow_acceleration", "expression": "FlowAcceleration = CapitalFlow_5D / 5 - CapitalFlow_20D / 20", "units": "USD_per_session"},
        {"id": "remaining_overhang", "expression": "RemainingOverhang = max(Current - Baseline, 0)", "units": "USD"},
        {"id": "mechanical_beta", "expression": "MechanicalBeta_u = sum(AUM_i * (L_i^2 - L_i))", "units": "USD"},
        {"id": "mechanical_rebalance", "expression": "Rebalance_i = AUM_i * (L_i^2 - L_i) * r_underlying", "units": "USD"},
        {"id": "sigma_scenario", "expression": "r_sigma = sigma_multiple * DailySigma20; ExpectedRebalance = MechanicalBeta * r_sigma", "units": "USD"},
        {"id": "mechanical_pressure", "expression": "MechanicalPressure = abs(MechanicalBeta * r_underlying) / SameUnderlyingLiquidityCapacity", "units": "ratio"},
        {"id": "mechanical_stress_distance", "expression": "abs(r*_q) = q * SameUnderlyingLiquidityCapacity / abs(MechanicalBeta)", "units": "return_ratio"},
        {"id": "stress_distance_sigma", "expression": "StressDistanceSigma_q = abs(r*_q) / DailySigma", "units": "sigma"},
        {"id": "rebalance_pressure", "expression": "Pressure = abs(ExpectedRebalance_u) / LiquidityCapacity_u", "units": "ratio"},
        {"id": "liquidity_pressure", "expression": "Pressure = abs(ExpectedRebalance_u) / LiquidityCapacity_u", "units": "ratio"},
        {"id": "current_day_pressure_percentile", "expression": "Percentile of abs(Rebalance_t) / LiquidityCapacity_t among observed sessions; sell-side variant uses max(-Rebalance_t, 0) and is 0 on BUY or FLAT days", "units": "%"},
        {"id": "aum_identity", "expression": "DeltaAUM = MarketReturnEffect + CapitalCreationRedemption", "units": "USD"},
    ],
    "sign_convention": "positive rebalance is BUY; negative rebalance is SELL",
    "liquidity_priority": [label for _field, label in LIQUIDITY_FIELDS],
    "semantic_warnings": [
        "ETF investor redemption is not broker forced liquidation.",
        "Leveraged-ETF daily rebalancing is not investor redemption.",
        "An AUM decline does not prove capital withdrawal.",
        "High deleveraging progress does not imply low remaining mechanical selling.",
        "Historical-Cost Capital Proxy uses first observed AUM when no true capital-stock anchor exists; that AUM already contains market-price effects.",
        "High leverage footprint is not the same as high current mechanical pressure.",
        "Mechanical Stress Distance is not a broker margin-call or liquidation price.",
        "Public hedge-fund proxies are not prime-broker gross leverage.",
    ],
}


def episode_parameters(config: dict | None) -> dict:
    """Complete a partial configuration with the published defaults."""
    return {**DEFAULT_EPISODE_CONFIG, **(config or {})}


def methodology() -> dict:
    version = METHODOLOGY["methodology_version"]
    return {**deepcopy(METHODOLOGY), "formulae": [{
        **formula,
        "explanation_zh": f"{formula['id']} 的後端實際計算式。",
        "explanation_en": f"Backend runtime calculation for {formula['id']}.",
        "assumptions": [],
        "limitations": [],
        "source_fields": [],
        "methodology_version": version,
    } for formula in METHODOLOGY["formulae"]]}
