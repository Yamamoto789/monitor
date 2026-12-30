// JSON contracts read by the monitoring workspace. Every feed can be partial, stale or missing, so
// fields stay optional and nullable. The renderers keep the runtime checks for absent values.

/** A numeric observation. The backend sends null instead of zero when a value is unavailable. */
export type Numeric = number | null;
export type Text = string | null;

/** Properties shared by every feed, including the local fallback for a failed request. */
export interface Feed {
  status?: string;
  reason?: Text;
  stale_fallback?: boolean;
  as_of?: Text;
  timestamp?: Text;
  generated_at?: Text;
}

export interface Freshness {
  status?: Text;
  score?: Numeric;
  stale?: boolean | null;
}

export interface Formula {
  id: string;
  expression: string;
  series?: string[];
  units?: string;
}

export interface Methodology {
  formulae?: Formula[];
  score_expression?: string;
  historical_windows?: string | Record<string, string | string[]>;
  calibration_status?: string;
  parameters?: { lifecycle_thresholds?: Record<string, unknown>; [name: string]: unknown };
}

// Macro liquidity and funding stress

export interface FundingSpread {
  current_bps?: Numeric;
  sma_10_bps?: Numeric;
  z_90d?: Numeric;
  historical_percentile?: Numeric;
}

export interface YieldMetric {
  level_pct?: Numeric;
  changes?: Record<string, Numeric>;
}

/** Union of the metrics published by the individual macro components. */
export interface MacroMetrics {
  sofr_iorb?: FundingSpread;
  effr_iorb?: FundingSpread;
  tgcr_iorb?: FundingSpread;
  sofr_tgcr?: FundingSpread;
  reserve_level?: { value?: Numeric };
  reserve_to_bank_assets?: { value?: Numeric };
  reserve_changes_usd_bn?: Record<string, Numeric>;
  drawdown_from_52w_peak_pct?: Numeric;
  level_usd_mn?: Numeric;
  changes_usd_mn?: Record<string, Numeric>;
  rate_of_change_13w_pct?: Numeric;
  level_percentile?: Numeric;
  vix_vix3m?: { value?: Numeric; historical_percentile?: Numeric };
  vx_curve?: { vx1_vx3?: Numeric; state?: string };
  DGS10?: YieldMetric;
  DFII10?: YieldMetric;
  level?: Numeric;
  returns?: Record<string, Numeric>;
  realized_volatility_20d?: Numeric;
  rv20_percentile?: Numeric;
  usd_jpy?: Numeric;
  jpy_appreciation_5d?: Numeric;
  usd_jpy_rv20?: Numeric;
  us_jp_2y_differential_pct?: Numeric;
  jp10y_change_5d_bps?: Numeric;
  wti?: { level_usd_per_barrel?: Numeric; change_5d?: Numeric };
  breakeven_10y?: { change_5d_bps?: Numeric };
  real_10y?: { change_5d_bps?: Numeric };
}

/** Provenance and timing used by the methodology drawer. */
export interface DocumentedComponent {
  id?: string;
  methodology?: Methodology;
  limitations?: string[];
  assumptions?: string[];
  freshness?: Freshness;
  frequency?: Text;
  observation_date?: Text;
  published_at?: Text;
  publication_quality?: Text;
  source?: Text;
  units?: string[];
  heuristic_status?: string;
}

export interface MacroComponent extends DocumentedComponent {
  name?: string;
  status?: string;
  score?: Numeric;
  level?: string;
  direction?: string;
  metrics?: MacroMetrics;
}

export interface ComponentWeight {
  configured_weight?: Numeric;
  effective_weight?: Numeric;
  raw_score?: Numeric;
  freshness_multiplier?: Numeric;
  completeness_multiplier?: Numeric;
  source_quality_multiplier?: Numeric;
}

export interface ProviderDiagnostic {
  provider_type?: string;
  status?: string;
  circuit_state?: Text;
  observations?: Numeric;
  available_series?: Numeric;
  last_failure?: Text;
  last_success?: Text;
  retry_at?: Text;
  latest_observation?: Text;
  observation_date?: Text;
  available_at?: Text;
  last_fetch_error?: Text;
  reason?: Text;
  errors?: Record<string, string>;
}

export interface ComponentDiagnostic {
  status?: string;
  availability?: string;
  raw_score?: Numeric;
  direction?: Text;
  completeness?: Numeric;
  freshness?: Freshness | null;
  base_weight?: Numeric;
  effective_weight?: Numeric;
  source_quality?: Numeric;
  input_counts?: { available?: Numeric; expected?: Numeric } | null;
  missing_inputs?: string[];
  stale_inputs?: string[];
  observation_date?: Text;
  latest_observation?: Text;
  published_at?: Text;
  available_at?: Text;
  publication_quality?: Text;
  provider?: Text;
  last_success?: Text;
  last_error?: Text;
  last_fetch_error?: Text;
  calibration?: Text;
}

export interface CrossRegimeThresholds {
  mechanical_high?: number;
  macro_high?: number;
}

export interface MacroLiquidity extends Feed {
  score?: Numeric;
  level?: string;
  components?: Record<string, MacroComponent> & { yen_carry?: YenCarry };
  inflation_context?: MacroComponent;
  component_weighting?: Record<string, ComponentWeight>;
  cross_regime_thresholds?: CrossRegimeThresholds;
  methodology?: Methodology;
  confidence?: { data_coverage?: Numeric; overall_confidence?: Numeric; model_validation?: string };
  data_diagnostics?: {
    providers?: Record<string, ProviderDiagnostic>;
    components?: Record<string, ComponentDiagnostic>;
  };
}

// Yen carry

export interface MarketObservation {
  observation_date?: Text;
  published_at?: Text;
  frequency?: Text;
  source?: Text;
  publication_quality?: Text;
  metadata?: { publication_quality?: Text } | null;
  units?: Text;
  freshness_status?: Text;
  freshness_score?: Numeric;
  stale?: boolean | null;
}

export interface StressMetric {
  value?: Numeric;
  z_score?: Numeric;
  historical_percentile?: Numeric;
  persistence?: Numeric;
  direction?: string;
  score?: Numeric;
}

/** One separately scored input. Its metrics mix scored horizons with plain context values. */
export interface YenPart {
  id?: string;
  status?: string;
  score?: Numeric;
  level?: string;
  direction?: string;
  metrics?: Record<string, StressMetric | number | string | null>;
  component_completeness?: Numeric;
  data_freshness?: Numeric;
  freshness?: Freshness;
  observation?: MarketObservation | null;
  observations?: Array<MarketObservation | null>;
  methodology?: Methodology;
  limitations?: string[];
  assumptions?: string[];
  heuristic_status?: string;
}

export interface DurationShock {
  yield_change_bp?: Numeric;
  standardized_pnl_usd?: Numeric;
  percentage_duration_shock_pct?: Numeric;
  z_score?: Numeric;
  loss_percentile?: Numeric;
}

export interface DurationInstrument {
  id?: string;
  status?: string;
  current_yield_pct?: Numeric;
  modified_duration?: Numeric;
  standardized_dv01_usd_per_bp?: Numeric;
  shocks?: Record<string, DurationShock>;
  score?: Numeric;
  observation?: MarketObservation | null;
}

export interface DurationMarket {
  status?: string;
  score?: Numeric;
  level?: string;
  instruments?: DurationInstrument[];
}

export interface YenDuration extends YenPart {
  ust?: DurationMarket;
  jgb?: DurationMarket;
  cross_market?: {
    ust_duration_stress?: Numeric;
    jgb_duration_stress?: Numeric;
    relative_duration_shock?: Numeric;
  };
}

export interface YenResonance extends YenPart {
  interactions?: Record<string, Numeric>;
}

export interface YenCarry extends MacroComponent {
  fx?: YenPart;
  funding?: YenPart;
  duration?: YenDuration;
  volatility?: YenPart;
  resonance?: YenResonance;
  portfolio_mode?: { active?: boolean };
  cross_asset_resonance_threshold?: number;
}

// Mechanical flow

export interface GammaRisk {
  amplification_risk_score?: Numeric;
  sign?: string;
  historical_percentile?: Numeric;
  methodology?: Methodology;
  magnitude_usd_per_pct?: Numeric;
  liquidity_ratio?: Numeric;
  local_gamma_concentration?: Numeric;
  gamma_flip_distance_pct?: Numeric;
  dealer_sign_confidence?: Numeric;
}

export interface GammaScenario {
  scenario_pct: number;
  dealer_gamma_risk?: GammaRisk;
  dealer_gamma_regime?: string;
  total_gex_usd_per_pct?: Numeric;
}

export interface OptionExposure {
  total_gex_usd_per_pct?: Numeric;
  dealer_gamma_risk?: GammaRisk;
  gex_scenario_curve?: GammaScenario[];
}

export interface CtaHorizon {
  sign?: string;
  signal?: Numeric;
  trigger?: Numeric;
  distance_to_trigger_pct?: Numeric;
  annualized_realized_volatility?: Numeric;
}

export interface CtaPressure {
  state?: string;
  direction?: string;
  sell_pressure_score?: Numeric;
  historical_percentile?: Numeric;
  horizons?: Record<string, CtaHorizon>;
  methodology_details?: Methodology;
}

export interface MomentumUnwind {
  state?: string;
  score?: Numeric;
  historical_percentile?: Numeric;
  one_day_factor_return?: Numeric;
  five_day_factor_return?: Numeric;
  winners?: string[];
  losers?: string[];
  as_of?: Text;
  universe?: { configured?: number; used?: number; excluded?: string[] };
  methodology_details?: Methodology;
}

export interface EtfRebalance {
  status?: string;
  direction?: string;
  expected_rebalance_usd?: Numeric;
  underlying_return?: Numeric;
  rebalance_pressure_ratio?: Numeric;
  liquidity_method?: Text;
  historical_percentile?: Numeric;
}

export interface EtfFund {
  symbol?: string;
  leverage?: Numeric;
  aum_usd?: Numeric;
  shares_outstanding?: Numeric;
  shares_change?: Numeric;
  estimated_net_capital_flow_usd?: Numeric;
  capital_flow_method?: Text;
}

export interface LeveragedEtf {
  status?: string;
  reason?: Text;
  as_of?: Text;
  leverage_stock?: {
    gross_leveraged_exposure_usd?: Numeric;
    direction?: string;
    percentile_5y?: Numeric;
    percentile_10y?: Numeric;
  };
  current_day_estimated_rebalance?: EtfRebalance;
  funds?: EtfFund[];
  methodology?: Methodology;
}

export interface MechanicalScenario {
  scenario_pct: number;
  conditional_pre_dealer_risk?: Numeric;
  cta?: { sell_pressure_score?: Numeric; state?: string };
  leveraged_etf?: EtfRebalance;
  liquidity_pressure?: Numeric;
}

export interface RiskLayer {
  level?: string;
  direction?: string;
  score?: Numeric;
  historical_percentile?: Numeric;
  freshness?: Record<string, Freshness | undefined>;
}

export interface RetailLeverage {
  value?: Numeric;
  mom_change_pct?: Numeric;
  three_month_change_pct?: Numeric;
  percentile_5y?: Numeric;
  percentile_10y?: Numeric;
  direction?: string;
  as_of?: Text;
  published_at?: Text;
}

export interface CftcPositioning {
  gross_exposure_change_pct_oi?: Numeric;
  long_reduction_contracts?: Numeric;
  short_increase_contracts?: Numeric;
  net_position_change_pct_oi?: Numeric;
  deleveraging?: boolean;
  bearish_short_build?: boolean;
  as_of?: Text;
}

export interface FlowConfidence {
  data_coverage?: Numeric;
  data_freshness?: Numeric;
  overall_confidence?: Numeric;
  source_quality?: string;
  model_calibration?: string;
}

export interface QualityIndicator {
  indicator: string;
  source?: Text;
  as_of?: Text;
  publication_date?: Text;
  frequency?: Text;
  age_days?: Numeric;
  status?: string;
  effective_weight_multiplier?: Numeric;
  coverage?: Numeric;
  policy?: { fresh_days?: number; warning_days?: number; stale_days?: number };
}

export interface ValidationBucket {
  bucket?: string;
  observations?: Numeric;
  next_day_realized_volatility?: Numeric;
  next_5d_realized_volatility?: Numeric;
  next_day_downside_pct?: Numeric;
  next_5d_max_drawdown_pct?: Numeric;
  next_day_intraday_range_pct?: Numeric;
  tail_event_frequency?: Numeric;
}

export interface HistoricalValidation {
  model_scope?: string;
  history_start?: Text;
  history_end?: Text;
  observations?: Numeric;
  calibration_status?: string;
  buckets?: ValidationBucket[];
}

export interface MechanicalFlow extends Feed {
  live_refresh_error?: Text;
  cta?: CtaPressure;
  scenarios?: MechanicalScenario[];
  current_mechanical_state?: {
    score?: Numeric;
    state?: string;
    components?: Record<string, Numeric>;
    missing_components?: string[];
  };
  momentum?: Record<string, MomentumUnwind | null>;
  momentum_combined?: MomentumUnwind | null;
  momentum_errors?: Record<string, string>;
  momentum_rotation?: MomentumRotation;
  liquidity?: { score?: Numeric; state?: string; direction?: string; historical_percentile?: Numeric };
  leverage_layers?: {
    leverage_stock?: RiskLayer;
    leverage_flow?: { direction?: string; estimated_letf_net_capital_flow_usd?: Numeric };
    forced_flow?: RiskLayer;
    retail_leverage?: RetailLeverage;
    cftc_positioning?: CftcPositioning;
  };
  leveraged_etf?: LeveragedEtf;
  confidence?: FlowConfidence;
  data_quality?: { indicators?: QualityIndicator[] };
  historical_validation?: HistoricalValidation;
}

/** A published row holds the session date, the total score and the seven factor scores. */
export type BaselineRow = [date: string, ...scores: number[]];

export interface PublicSnapshot {
  seven: { rows: BaselineRow[]; fallback?: boolean };
}

// Momentum, leadership and forward options

export interface MomentumSecurity {
  symbol: string;
  sector?: Text;
  lifecycle?: string;
  acceleration?: Numeric;
  market_relative_strength_3m?: Numeric;
}

export interface MomentumRotation {
  status?: string;
  as_of?: Text;
  market_benchmark?: string;
  membership_scope?: string;
  securities?: Record<string, MomentumSecurity>;
  rotation_summary?: { direction?: string; risk_score?: Numeric };
  methodology?: Methodology;
  methodology_details?: Methodology;
}

export interface DirectionalActivity {
  status?: string;
  reason?: Text;
  value?: Numeric;
  by_participant?: Record<string, Numeric>;
}

export interface ForwardOptions {
  regime?: string;
  quality?: string;
  data_mode?: string;
  opening_directional_delta?: DirectionalActivity;
  opening_directional_vega?: DirectionalActivity;
  price_options_matrix?: { state?: string };
  lead_days?: { value?: Numeric };
  breadth?: { value?: Numeric; status?: string };
  diagnostics?: {
    provider?: Text;
    coverage?: Numeric;
    venue_coverage?: Numeric;
    history_status?: string;
    oi_available_at?: Text;
    contracts_eligible?: Numeric;
    contracts_total?: Numeric;
    contracts_filtered?: Numeric;
    filtered_reasons?: Record<string, number>;
    revision_status?: string;
  };
}

export interface MomentumEvent {
  event?: Text;
  coverage?: Numeric;
  confidence?: { type?: string };
  drivers?: string[];
  contrary_evidence?: string[];
}

export interface ForwardSummary {
  forward_options?: ForwardOptions;
  forward_options_regime?: string;
  leadership_regime?: string;
  coverage?: Numeric;
  agent_event?: MomentumEvent | null;
}

export interface MomentumOptions extends Feed {
  symbols?: Record<string, ForwardSummary>;
}

// Option context

export interface SourceMetadata {
  transport?: string;
  contracts_received?: number;
  contracts_kept?: number;
  roots?: string[];
}

export interface OptionContext extends Feed {
  symbol?: string;
  error?: string;
  exposure?: OptionExposure;
  provenance?: {
    source?: string;
    provider?: string;
    source_timestamp?: Text;
    as_of?: Text;
    source_metadata?: SourceMetadata;
  };
  data_quality?: { status?: string; source_timestamp?: Text; as_of?: Text };
  options_intelligence?: {
    forward_options?: ForwardOptions;
    momentum_cross_strategy?: { agent_event?: MomentumEvent | null };
  };
}

// Leverage history

/** Column-oriented history. "d" holds the dates shared by the numeric columns. */
export interface SeriesColumns {
  d?: Array<string | number>;
  [column: string]: unknown;
}

export interface NormalizationProgress {
  progress?: Numeric;
  formula?: string;
  warning?: string;
}

export interface UsLeverage extends Feed {
  finra?: SeriesColumns;
  cftc?: SeriesColumns;
  summary?: {
    assessment_status?: string;
    available_channels?: Numeric;
    total_channels?: Numeric;
    confidence?: string;
    finra_as_of?: Text;
    cftc_as_of?: Text;
    retail_leverage?: RetailLeverage;
    cftc_leveraged_funds?: CftcPositioning;
    deleveraging?: { components_diverge?: boolean; stage?: string };
    margin_debt_deleveraging?: NormalizationProgress;
    retail_leverage_ratio_normalization?: NormalizationProgress;
  };
  jpm_translation?: {
    beta_proxy_limit?: string;
    channels?: Array<{ channel?: string; status?: string; source?: string; use?: string }>;
  };
  market_scope?: { forced_liquidation_gap?: string };
}

export interface KoreanEtf {
  name?: string;
  code?: string;
  aum?: Numeric;
  f5?: Numeric;
  f20?: Numeric;
  cum?: Numeric;
  cumFlow?: Numeric;
}

export interface KoreanEtfHistory extends SeriesColumns {
  kpi?: { aum?: Numeric; n?: Numeric };
  universe?: KoreanEtf[];
  osHist?: SeriesColumns & { total?: Numeric[]; by?: Record<string, Numeric[]> };
}

export interface KoreanLeverage extends Feed {
  series?: SeriesColumns;
  etf?: KoreanEtfHistory;
  summary?: {
    alert?: { level?: string };
    leverage_thermometer?: { value?: Numeric };
    r2_financing_ratio?: { value?: Numeric; pct_rank_10y?: Numeric };
    forced_liquidation?: { liq_5d_bn_krw?: Numeric; pct_rank?: Numeric };
  };
  market_scope?: { cross_market_rule?: string };
  provenance?: { publisher?: string; access?: string; claimed_original_sources?: string[] };
}

// Positioning

export interface PositioningObservation {
  metric_id?: string;
  as_of?: Text;
  value?: Numeric;
  unit?: string;
  provider_percentile?: Numeric;
  provider_percentile_10y?: Numeric;
  history_statistics?: { percentile?: Numeric; sample_size?: Numeric };
  participant?: string;
  channel?: string;
  source_id?: string;
  observed_or_proxy?: string;
}

export interface PositioningSource {
  source_id?: string;
  name?: string;
  owner?: string;
  runtime_status?: string;
  access?: string;
  limitations?: string[];
  replacement_notes?: string;
}

export interface Positioning extends Feed {
  market?: string;
  symbol?: string;
  observations?: PositioningObservation[];
  source_coverage?: { available_now?: number; configured?: number; sources?: PositioningSource[] };
  korea_retail_leverage?: { status?: string; reasons?: string[]; cross_market_limit?: string } | null;
  state_summary?: {
    interpretation?: string;
    deleveraging_state?: string;
    median_unwind_progress?: Numeric;
    progress_metric_count?: number;
  };
  model_boundaries?: string[];
}

// Market structure

export interface StructureChannel {
  participant?: string;
  channel_name?: string;
  transmission_channel?: string;
  status: string;
  current_value?: Numeric;
  change?: Numeric;
  percentile?: Numeric;
  as_of?: Text;
  frequency?: string;
  stale_days?: Numeric;
  methodology_type?: string;
  source_name?: string;
  source_type?: string;
  change_semantics?: string;
  higher_means?: string;
  derived_metrics?: { formula?: string };
  evidence?: Array<{ label?: string; source?: string }>;
  limitations?: string[];
}

export interface MarketStructure extends Feed {
  data?: { channels?: StructureChannel[] };
  metadata?: {
    confidence?: string;
    available_channels?: Numeric;
    total_channels?: Numeric;
    coverage_ratio?: Numeric;
    stale_channel_ids?: string[];
    missing_channel_ids?: string[];
    aggregate_allowed?: boolean;
  };
  narrative?: {
    synthesis?: string;
    observed_facts?: string[];
    estimated?: string[];
    proxies?: string[];
    stale?: string[];
    unavailable?: string[];
    limitations?: string[];
    implication_for_options?: string;
  };
}

// Single-stock leveraged ETFs

export interface Footprint {
  value?: Numeric;
  denominator_quality?: string;
  historical_percentile?: Numeric;
  change_1m?: Numeric;
  change_3m?: Numeric;
}

export interface RebalanceScenario {
  scenario_pct?: Numeric;
  sigma_multiple?: number;
  expected_rebalance_usd?: Numeric;
  rebalance_pressure_ratio?: Numeric;
}

export interface StressDistance {
  stress_fraction?: number;
  stress_return_pct?: Numeric;
  stress_distance_sigma?: Numeric;
}

export interface NormalizationEvidence {
  state?: string;
  evidence?: unknown;
}

export interface SingleStockUnderlying {
  underlying_key: string;
  episode?: {
    deleveraging_progress_pct?: Numeric;
    remaining_overhang_usd?: Numeric;
    remaining_overhang_pct_of_peak_excess?: Numeric;
    baseline_method?: string;
    baseline_window_start?: Text;
    baseline_window_end?: Text;
    baseline_observation_count?: number;
  };
  scenarios?: RebalanceScenario[];
  sigma_scenarios?: RebalanceScenario[];
  mechanical_stress_distances?: StressDistance[];
  capital_footprint?: Footprint;
  exposure_footprint?: Footprint;
  progress_velocity?: Record<string, Numeric>;
  redemption_intensity?: Record<string, Numeric>;
  redemption_intensity_reference?: Text;
  flow_acceleration_usd_per_session?: Numeric;
  capital_flow_5d_usd?: Numeric;
  flow_state?: string;
  flow_regime?: string;
  rebalance_per_1pct_move_usd?: Numeric;
  mechanical_beta_usd?: Numeric;
  balance_sheet_shrinkage_state?: string;
  normalization_state?: string;
  normalization?: Record<string, NormalizationEvidence | string | null>;
  normalization_transition?: {
    previous_state?: Text;
    current_state?: Text;
    drivers?: string[];
    contrary_evidence?: string[];
  } | null;
  coverage?: {
    observed_product_count?: number;
    known_product_count?: number;
    coverage_ratio?: Numeric;
    missing_products?: string[];
  };
  confidence?: { confidence?: Numeric };
  agent_event?: {
    event?: Text;
    severity?: Text;
    confidence?: Numeric;
    contrary_evidence?: string[];
  } | null;
  peak_reduction?: Record<string, Numeric>;
  volatility?: { sigma_daily?: Numeric; volatility_definition?: string };
  liquidity?: {
    selected_capacity_usd?: Numeric;
    denominator_type?: Text;
    denominator_observation_date?: Text;
    denominator_freshness?: Text;
  };
  cross_strategy_transmission?: {
    momentum_unwind?: Text;
    high_beta_unwind?: Text;
    breadth?: Text;
    dealer_gamma?: Text;
    cta?: Text;
    public_hf_deleveraging_proxy?: Text;
    limitation?: string;
  };
  historical_cost_capital_label_zh_hant?: string;
  historical_cost_capital_stock_usd?: Numeric;
  anchor_method?: string;
  anchor_date?: Text;
  anchor_quality?: string;
  long_capital_stock_usd?: Numeric;
  inverse_capital_stock_usd?: Numeric;
  gross_target_exposure_usd?: Numeric;
  net_directional_exposure_usd?: Numeric;
  remaining_overhang_percentile?: Numeric;
  long_flow_1d_usd?: Numeric;
  long_flow_5d_usd?: Numeric;
  long_flow_20d_usd?: Numeric;
  inverse_flow_5d_usd?: Numeric;
}

export interface SingleStockLeverage extends Feed {
  data?: SingleStockUnderlying[];
  methodology?: Methodology;
}

export interface LeverageHealth extends Feed {
  provider_diagnostics?: ProviderDiagnostic[];
}
