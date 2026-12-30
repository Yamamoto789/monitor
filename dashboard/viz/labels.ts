import { UI_LANG } from './language.js';
import type { Text } from './payloads.js';

/** Copy in both interface languages. */
export type Pair = [zh: string, en: string];
type Labels = Record<string, Pair>;

function positioningStateLabel(value: string | undefined): string {
  const labels: Record<string, string> =
    UI_LANG === 'en'
      ? {
          normal: 'Normal',
          warning: 'Warning',
          critical: 'Critical',
          available: 'Available',
          partial: 'PARTIAL coverage',
          unavailable: 'UNAVAILABLE',
          COMPLETE: 'COMPLETE',
          PARTIAL: 'PARTIAL coverage',
          DEGRADED: 'DEGRADED',
          UNAVAILABLE: 'UNAVAILABLE',
        }
      : {
          normal: '正常',
          warning: '警戒',
          critical: '高位警報',
          available: '可用',
          partial: 'PARTIAL 部分覆蓋',
          unavailable: 'UNAVAILABLE 不可用',
          COMPLETE: 'COMPLETE 完整',
          PARTIAL: 'PARTIAL 部分覆蓋',
          DEGRADED: 'DEGRADED 降級',
          UNAVAILABLE: 'UNAVAILABLE 不可用',
        };
  return labels[value!] || value || (UI_LANG === 'en' ? 'Unknown' : '未知');
}

function positioningStageLabel(value: string | undefined): string {
  return (
    ({
      positioning_normalized: '已正常化',
      late_deleveraging: '去槓桿後段',
      mid_deleveraging: '去槓桿中段',
      early_deleveraging: '去槓桿初段',
      leverage_peak_or_build_up: '槓桿高位／累積',
      not_assessed_insufficient_coverage: '資料覆蓋不足，尚未評估',
      unknown: '尚無階段判定',
    } as Record<string, string>)[value!] ||
    value ||
    '尚無階段判定'
  );
}

function positioningTone(value: string | undefined): string {
  return value === 'critical'
    ? 'critical'
    : value === 'warning' || value === 'partial' || value === 'PARTIAL' || value === 'DEGRADED'
      ? 'warning'
      : value === 'normal' || value === 'available' || value === 'COMPLETE'
        ? 'good'
        : '';
}

const MACRO_COMPONENT_LABELS: Labels = {
  funding_stress: ['美元隔夜融資壓力', 'Funding Stress'],
  reserve_scarcity: ['銀行準備金稀缺度', 'Reserve Scarcity'],
  fed_liquidity_proxy: ['聯準會資產負債表流動性代理', 'Fed Balance Sheet Liquidity Proxy'],
  volatility_term: ['波動率期限壓力', 'Volatility Term Stress'],
  rates_stress: ['利率／實質利率壓力', 'Rate / Real Yield Stress'],
  dollar_stress: ['廣義美元壓力', 'Dollar Stress'],
  yen_carry: ['日圓套息交易 · 日圓套息去槓桿壓力', 'Yen Carry / Yen Carry Deleveraging Stress'],
  inflation_context: ['油價／通膨背景', 'Oil / Inflation Context'],
};

const DISPLAY_LABELS: Labels = {
  AVAILABLE: ['可用', 'AVAILABLE'],
  PARTIAL: ['部分可用', 'PARTIAL'],
  UNAVAILABLE: ['不可用', 'UNAVAILABLE'],
  CURRENT: ['目前有效', 'CURRENT'],
  STALE: ['資料過期', 'STALE'],
  LOW: ['低', 'LOW'],
  MEDIUM: ['中等', 'MEDIUM'],
  HIGH: ['高', 'HIGH'],
  EXTREME: ['極高', 'EXTREME'],
  RISING: ['上升', 'RISING'],
  FALLING: ['下降', 'FALLING'],
  STABLE: ['穩定', 'STABLE'],
  ELEVATED: ['偏高', 'ELEVATED'],
  NORMAL: ['正常', 'NORMAL'],
  'FLOW FRAGILE': ['機械流脆弱', 'FLOW FRAGILE'],
  'MACRO STRESS': ['宏觀壓力', 'MACRO STRESS'],
  'CASCADE RISK': ['連鎖放大風險', 'CASCADE RISK'],
  'HIGH SELL': ['高賣壓', 'HIGH SELL'],
  'MODERATE SELL': ['中度賣壓', 'MODERATE SELL'],
  NEUTRAL: ['中性', 'NEUTRAL'],
  'MODERATE BUY': ['中度買盤', 'MODERATE BUY'],
  'HIGH BUY': ['高買盤', 'HIGH BUY'],
  SOFTENING: ['轉弱', 'SOFTENING'],
  UNWIND: ['平倉／動能崩解', 'UNWIND'],
  'SEVERE UNWIND': ['嚴重平倉', 'SEVERE UNWIND'],
  DEEP: ['充足', 'DEEP'],
  THIN: ['偏薄', 'THIN'],
  FRAGILE: ['脆弱', 'FRAGILE'],
  DETERIORATING: ['惡化', 'DETERIORATING'],
  IMPROVING: ['改善', 'IMPROVING'],
  MIXED: ['混合', 'MIXED'],
  AMPLIFYING: ['放大', 'AMPLIFYING'],
  DAMPENING: ['抑制', 'DAMPENING'],
  SCENARIO: ['情境', 'SCENARIO'],
  'HELD CONSTANT': ['情境中維持不變', 'HELD CONSTANT'],
  '2D MATRIX': ['二維矩陣', '2D MATRIX'],
  NOT_SCORED: ['不計分', 'NOT SCORED'],
  HEURISTIC_UNCALIBRATED: ['啟發式、尚未校準', 'HEURISTIC / UNCALIBRATED'],
};

Object.assign(DISPLAY_LABELS, {
  LONG: ['偏多', 'LONG'],
  SHORT: ['偏空', 'SHORT'],
  BELOW_SPOT: ['低於現價', 'BELOW SPOT'],
  ABOVE_SPOT: ['高於現價', 'ABOVE SPOT'],
  AT_SPOT: ['等於現價', 'AT SPOT'],
  BACKWARDATION: ['逆價差', 'BACKWARDATION'],
  CONTANGO: ['正價差', 'CONTANGO'],
  FLAT_OR_MIXED: ['平坦／混合', 'FLAT OR MIXED'],
  REACCELERATING: ['重新加速', 'REACCELERATING'],
  REVERSING: ['反轉', 'REVERSING'],
  ACCELERATING: ['加速', 'ACCELERATING'],
  DECELERATING: ['減速', 'DECELERATING'],
  CONFIRMED: ['已確認', 'CONFIRMED'],
  WEAK_CONFIRMATION: ['確認偏弱', 'WEAK CONFIRMATION'],
  DELEVERAGING: ['多頭去槓桿', 'DELEVERAGING'],
  'BEARISH BUILD': ['偏空增倉', 'BEARISH BUILD'],
  NO: ['否', 'NO'],
  CONDITIONAL: ['條件式', 'CONDITIONAL'],
} satisfies Labels);

Object.assign(DISPLAY_LABELS, {
  ADDING: ['加槓桿', 'ADDING'],
  WITHDRAWING: ['撤出槓桿', 'WITHDRAWING'],
  ACTIVE: ['已啟動', 'ACTIVE'],
  REDUCING: ['撤槓桿', 'REDUCING'],
  BUYING: ['買入', 'BUYING'],
  SELLING: ['賣出', 'SELLING'],
  LIMITED: ['有限', 'LIMITED'],
  BROAD: ['廣泛', 'BROAD'],
  FLAT: ['持平', 'FLAT'],
  BUY: ['買入', 'BUY'],
  SELL: ['賣出', 'SELL'],
  FRESH: ['有效', 'FRESH'],
  WARNING: ['警告', 'WARNING'],
  EXPIRED: ['已失效', 'EXPIRED'],
} satisfies Labels);

Object.assign(DISPLAY_LABELS, {
  UNAVAILABLE: ['無可用資料', 'UNAVAILABLE'],
  COMPRESSING: ['收\u6582', 'COMPRESSING'],
  WIDENING: ['擴大', 'WIDENING'],
  HEURISTIC_UNCALIBRATED: ['啟發式權重，尚未經完整歷史校準', 'HEURISTIC / UNCALIBRATED'],
} satisfies Labels);

Object.assign(DISPLAY_LABELS, {
  HEALTHY: ['健康', 'HEALTHY'],
  DEGRADED: ['降級', 'DEGRADED'],
  DISABLED: ['未啟用', 'DISABLED'],
  LAST_KNOWN_GOOD: ['最近一次有效資料', 'LAST KNOWN GOOD'],
  SUPPLIED: ['已提供', 'SUPPLIED'],
} satisfies Labels);

function pairLabel(pair: Pair | undefined): string {
  return pair?.[UI_LANG === 'en' ? 1 : 0] || pair?.[0] || '';
}

function macroComponentLabel(id: string | undefined, name = ''): string {
  return pairLabel(MACRO_COMPONENT_LABELS[id!]) || (UI_LANG === 'en' ? name : id!);
}

function statusLabel(value: Text | undefined): string {
  return pairLabel(DISPLAY_LABELS[String(value ?? 'UNAVAILABLE')]) || String(value ?? '—');
}

function riskLevelLabel(value: Text | undefined): string {
  return statusLabel(value);
}

function directionLabel(value: Text | undefined): string {
  return statusLabel(value);
}

function crossRegimeLabel(value: Text | undefined): string {
  return statusLabel(value);
}

function calibrationLabel(value: Text | undefined): string {
  const labels: Labels = {
    UNAVAILABLE_PENDING_POINT_IN_TIME_BACKTEST: [
      '尚未完成完整時點資料回測驗證',
      'Full point-in-time backtest validation pending',
    ],
    UNAVAILABLE_NOT_BACKTESTED: ['尚未回測', 'Not backtested'],
    HEURISTIC_UNCALIBRATED: ['啟發式、尚未校準', 'Heuristic / uncalibrated'],
    CONTEXT_ONLY_NOT_SCORED: ['僅作背景、不計分', 'Context only / not scored'],
    NOT_APPLICABLE: ['不適用', 'Not applicable'],
  };
  return pairLabel(labels[value!]) || statusLabel(value);
}

const METRIC_LABELS: Labels = {
  sofr_iorb: ['SOFR−IORB', 'SOFR−IORB'],
  effr_iorb: ['EFFR−IORB', 'EFFR−IORB'],
  tgcr_iorb: ['TGCR−IORB', 'TGCR−IORB'],
  sofr_tgcr: ['SOFR−TGCR', 'SOFR−TGCR'],
  srf: ['SRF 使用量', 'SRF usage'],
  reserve_level: ['銀行準備金', 'Bank reserves'],
  reserve_to_bank_assets: ['準備金／銀行資產', 'Reserves / bank assets'],
  drawdown_from_52w_peak_pct: ['距 52 週高點回撤', 'Drawdown from 52W peak'],
  level_usd_mn: ['流動性代理水位', 'Liquidity-proxy level'],
  changes_usd_mn: ['代理變化', 'Proxy change'],
  rate_of_change_13w_pct: ['13 週變化率', '13W rate of change'],
  vix_vix3m: ['VIX／VIX3M', 'VIX / VIX3M'],
  vx_curve: ['VX 期貨曲線', 'VX futures curve'],
  DGS10: ['10 年名目殖利率', '10Y nominal yield'],
  DFII10: ['10 年實質殖利率', '10Y real yield'],
  T10YIE: ['10 年損益平衡通膨', '10Y breakeven'],
  DGS2: ['2 年名目殖利率', '2Y nominal yield'],
  level: ['廣義美元指數', 'Broad dollar index'],
  realized_volatility_20d: ['20 日實現波動', '20D realized volatility'],
  usd_jpy: ['USDJPY', 'USDJPY'],
  jpy_appreciation_5d: ['日圓 5 日升值', 'JPY 5D appreciation'],
  usd_jpy_rv20: ['USDJPY 20 日 RV', 'USDJPY 20D RV'],
  us_jp_2y_differential_pct: ['美日 2 年利差', 'US−JP 2Y differential'],
  jp10y_change_5d_bps: ['日本 10 年殖利率 5 日衝擊', 'JP10Y 5D shock'],
  wti: ['WTI 原油', 'WTI crude'],
  breakeven_10y: ['10 年損益平衡通膨', '10Y breakeven'],
  nominal_10y: ['10 年名目殖利率', '10Y nominal yield'],
  real_10y: ['10 年實質殖利率', '10Y real yield'],
  percentile: ['歷史分位', 'percentile'],
  z_score: ['Z-Score', 'Z-score'],
  persistence: ['持續性', 'persistence'],
  drawdown: ['回撤', 'drawdown'],
  direction: ['方向', 'direction'],
  level_percentile: ['水位分位', 'level percentile'],
  vix_ratio_percentile: ['VIX 比率分位', 'VIX ratio percentile'],
  shock_percentile: ['衝擊分位', 'shock percentile'],
  realized_volatility: ['實現波動', 'realized volatility'],
  confirmation: ['交叉確認', 'confirmation'],
  change: ['變化', 'change'],
};

function metricLabel(_componentId: string | undefined, metricId: string): string {
  return pairLabel(METRIC_LABELS[metricId]) || String(metricId).replaceAll('_', ' ');
}

const FORMULA_TITLES: Labels = {
  sofr_iorb: ['SOFR−IORB', 'SOFR−IORB'],
  effr_iorb: ['EFFR−IORB', 'EFFR−IORB'],
  tgcr_iorb: ['TGCR−IORB', 'TGCR−IORB'],
  sofr_tgcr: ['SOFR−TGCR', 'SOFR−TGCR'],
  sma: ['移動平均', 'Moving average'],
  z_score: ['標準分數', 'Z-score'],
  percentile: ['歷史分位', 'Historical percentile'],
  persistence_20: ['20 日持續性', '20-day persistence'],
  spread_stress: ['利差壓力分數', 'Spread stress score'],
  reserve_assets_ratio: ['準備金／銀行資產', 'Reserves / bank assets'],
  reserve_drawdown: ['52 週高點回撤', '52W peak drawdown'],
  reserve_scarcity_score: ['準備金稀缺度分數', 'Reserve-scarcity score'],
  fed_liquidity_proxy: ['資產負債表流動性代理', 'Balance-sheet liquidity proxy'],
  change_13w: ['13 週變化', '13-week change'],
  rate_of_change_13w: ['13 週變化率', '13-week rate of change'],
  fed_liquidity_score: ['流動性代理壓力分數', 'Liquidity-proxy stress score'],
  vix_vix3m: ['VIX 期限比', 'VIX term ratio'],
  vx_ratios: ['實際 VX 期貨比率', 'Actual VX futures ratios'],
  vx_curve_score: ['VX 曲線壓力分數', 'VX curve stress score'],
  yield_change: ['殖利率變化', 'Yield change'],
  absolute_shock_percentile: ['絕對衝擊分位', 'Absolute shock percentile'],
  yield_shock_score: ['殖利率衝擊分數', 'Yield shock score'],
  yield_identity: ['名目／實質／通膨拆解', 'Nominal / real / breakeven identity'],
  log_return: ['對數報酬', 'Log return'],
  dollar_return: ['美元報酬', 'Dollar return'],
  dollar_rv20: ['美元 20 日 RV', 'Dollar 20D RV'],
  dollar_score: ['美元壓力分數', 'Dollar stress score'],
  jpy_appreciation: ['日圓升值', 'JPY appreciation'],
  usdjpy_rv20: ['USDJPY 20 日 RV', 'USDJPY 20D RV'],
  us_jp_2y: ['美日 2 年利差', 'US−JP 2Y differential'],
  differential_change: ['利差 5 日變化', '5D differential change'],
  jp10y_shock: ['日本 10 年殖利率衝擊', 'JP10Y shock'],
  wti_return: ['WTI 報酬', 'WTI return'],
  inflation_yield_change: ['通膨／殖利率變化', 'Inflation / yield change'],
  freshness_adjustment: ['時效調整', 'Freshness adjustment'],
  macro_composite: ['Macro 綜合分數', 'Macro composite'],
  overall_confidence: ['整體信心度', 'Overall confidence'],
};

Object.assign(FORMULA_TITLES, {
  spread_compression: ['利差收\u6582', 'Spread compression'],
  standardized_dv01: ['標準化 DV01', 'Standardized DV01'],
  duration_pnl: ['標準化久期損益', 'Standardized Duration P&L'],
  duration_percentage_shock: ['價格百分比衝擊', 'Percentage duration shock'],
  global_duration: ['全球久期壓力', 'Global Duration Stress'],
  fx_duration_resonance: ['FX × 久期共振', 'FX × Duration resonance'],
  fx_funding_resonance: ['FX × 融資共振', 'FX × Funding resonance'],
  full_resonance: ['完整套息共振', 'Full carry resonance'],
  yen_carry_design_weights: ['日圓套息設計權重', 'Yen Carry design weights'],
  yen_carry_composite: ['日圓套息綜合壓力', 'Yen Carry composite'],
} satisfies Labels);

Object.assign(FORMULA_TITLES, {
  tonar_shock: ['TONAR 衝擊', 'TONAR shock'],
  jp_short_rate_shock: ['日本短率情境衝擊', 'Japan short-rate context shock'],
  fx_volatility_resonance: ['FX × 波動率共振', 'FX × Volatility resonance'],
} satisfies Labels);

function formulaTitle(id: string): string {
  return pairLabel(FORMULA_TITLES[id]) || String(id).replaceAll('_', ' ');
}

export type FrequencyKind = 'intraday' | 'daily' | 'weekly' | 'monthly' | 'mixed' | 'unknown';

function macroFrequencyKind(value: Text | undefined): FrequencyKind {
  const text = String(value || '').toLowerCase();
  if (/real[ -]?time|realtime|streaming|intraday/.test(text)) return 'intraday';
  if (text.includes('weekly')) return 'weekly';
  if (text.includes('daily')) return 'daily';
  if (text.includes('monthly')) return 'monthly';
  if (text.includes('mixed')) return 'mixed';
  return 'unknown';
}

function macroFrequencyLabel(value: Text | undefined): string {
  const kind = macroFrequencyKind(value),
    labels: Record<FrequencyKind, Pair> = {
      intraday: ['盤中即時', 'Intraday real-time'],
      daily: ['日頻（非盤中）', 'Daily (not intraday)'],
      weekly: ['週頻（非盤中）', 'Weekly (not intraday)'],
      monthly: ['月頻（非盤中）', 'Monthly (not intraday)'],
      mixed: ['混合頻率', 'Mixed cadence'],
      unknown: ['頻率未標示', 'Cadence unavailable'],
    };
  return pairLabel(labels[kind]);
}

Object.assign(FORMULA_TITLES, {
  realized_volatility: ['實現波動率', 'Realized volatility'],
  trigger: ['趨勢觸發價', 'Trend trigger'],
  trend: ['波動調整趨勢', 'Volatility-normalized trend'],
  horizon_signal: ['各週期訊號', 'Horizon signal'],
  aggregate_signal: ['CTA 綜合訊號', 'CTA aggregate signal'],
  sell_pressure: ['CTA 賣壓分數', 'CTA sell-pressure score'],
  trigger_distance: ['距觸發價', 'Distance to trigger'],
  momentum_rank: ['12−1 動能排名', '12−1 momentum ranking'],
  factor_return: ['Winners−Losers 因子報酬', 'Winners−Losers factor return'],
  unwind_score: ['動能平倉分數', 'Momentum-unwind score'],
  raw_3m: ['3 個月原始動能', 'Raw 3-month momentum'],
  vol_3m: ['3 個月波動', '3-month volatility'],
  risk_adjusted_3m: ['風險調整 3 個月動能', 'Risk-adjusted 3-month momentum'],
  m3_z: ['3 個月動能 Z-Score', '3-month momentum Z-score'],
  raw_12_1: ['12−1 原始動能', 'Raw 12−1 momentum'],
  risk_adjusted_12_1: ['風險調整 12−1 動能', 'Risk-adjusted 12−1 momentum'],
  m12_z: ['12−1 動能 Z-Score', '12−1 momentum Z-score'],
  acceleration: ['動能加速度', 'Momentum acceleration'],
  relative_strength: ['相對強弱', 'Relative strength'],
  volume_expansion: ['量能擴張', 'Volume expansion'],
  breadth: ['市場廣度', 'Breadth'],
  gross_leveraged_exposure: ['LETF 槓桿曝險存量', 'LETF gross leveraged exposure'],
  estimated_net_capital_flow: ['估算淨資金流', 'Estimated net capital flow'],
  aum_identity: ['AUM 變化恆等式', 'AUM change identity'],
  mechanical_rebalance: ['機械再平衡', 'Mechanical rebalance'],
  rebalance_pressure: ['再平衡壓力', 'Rebalance pressure'],
  liquidity_ratio: ['GEX 流動性比', 'GEX liquidity ratio'],
  liquidity_significance: ['流動性顯著度', 'Liquidity significance'],
  local_concentration: ['局部 Gamma 集中度', 'Local Gamma concentration'],
  flip_proximity: ['Gamma Flip 接近度', 'Gamma flip proximity'],
  magnitude_liquidity_score: ['規模 × 流動性分數', 'Magnitude × liquidity score'],
  amplification_risk: ['Dealer 放大風險', 'Dealer amplification risk'],
} satisfies Labels);

export {
  calibrationLabel,
  crossRegimeLabel,
  directionLabel,
  formulaTitle,
  macroComponentLabel,
  macroFrequencyKind,
  macroFrequencyLabel,
  metricLabel,
  pairLabel,
  positioningStageLabel,
  positioningStateLabel,
  positioningTone,
  riskLevelLabel,
  statusLabel,
};
