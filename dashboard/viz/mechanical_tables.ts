import { calibrationLabel, directionLabel, riskLevelLabel, statusLabel } from './labels.js';
import { esc, num, pct, rows, signedNumber } from './elements.js';
import { UI_LANG, flowCopy } from './language.js';
import { flowPctLabel, flowRiskState, flowStateClass, flowUsd } from './flow_metrics.js';
import type { GammaState } from './flow_metrics.js';
import type {
  CftcPositioning,
  FlowConfidence,
  HistoricalValidation,
  LeveragedEtf,
  MechanicalFlow,
  Numeric,
  OptionExposure,
  RetailLeverage,
  RiskLayer,
} from './payloads.js';

interface ScenarioInputs {
  flow: MechanicalFlow;
  exposure: OptionExposure;
  composite: Numeric;
  absorption: Numeric;
  macroScore: Numeric;
}

export function scenarioSummary({ flow, exposure, composite, absorption, macroScore }: ScenarioInputs) {
  const gammaCurve = exposure.gex_scenario_curve || [],
    scenarioRows = [...(flow.scenarios || [])]
      .sort((a, b) => a.scenario_pct - b.scenario_pct)
      .map((row) => {
        const gx = gammaCurve.find((item) => Math.abs(item.scenario_pct - row.scenario_pct) < 0.001),
          gammaScore = gx?.dealer_gamma_risk?.amplification_risk_score ?? null,
          scenarioComposite = row.scenario_pct === 0 ? composite : (row.conditional_pre_dealer_risk ?? null);
        return { ...row, gx, gammaScore, scenarioComposite, scenarioState: flowRiskState(scenarioComposite) };
      }),
    minusTwo = scenarioRows.find((row) => row.scenario_pct === -2),
    scenarioTable = rows(scenarioRows, [
      {
        label: flowCopy('狀態／情境', 'State / scenario'),
        render: (r) =>
          `<strong>${esc(r.scenario_pct === 0 ? statusLabel('CURRENT') : statusLabel('CONDITIONAL'))} · ${r.scenario_pct === 0 ? flowCopy('實際日內變動', 'observed day') : signedNumber(r.scenario_pct, 0) + '%'}</strong>`,
      },
      {
        label: 'CTA',
        render: (r) =>
          `${num(r.cta?.sell_pressure_score, 1)}<span class="leverage-metric-meta">${esc(statusLabel(r.cta?.state || 'UNAVAILABLE'))}</span>`,
      },
      {
        label: 'Dealer Gamma',
        render: (r) =>
          `${num(r.gammaScore, 1)}<span class="leverage-metric-meta">${esc(statusLabel(String(r.gx?.dealer_gamma_regime || 'UNAVAILABLE').toUpperCase()))} · GEX ${flowUsd(r.gx?.total_gex_usd_per_pct)}</span>`,
      },
      {
        label: flowCopy('LETF 再平衡', 'LETF rebalance'),
        render: (r) =>
          `${flowUsd(r.leveraged_etf?.expected_rebalance_usd)}<span class="leverage-metric-meta">${esc(directionLabel(r.leveraged_etf?.direction || 'UNAVAILABLE'))} · ${esc(flowCopy('壓力', 'pressure'))} ${num(r.leveraged_etf?.rebalance_pressure_ratio, 4)}</span>`,
      },
      {
        label: flowCopy('流動性', 'Liquidity'),
        render: (r) =>
          `${num(absorption, 1)} / 100<span class="leverage-metric-meta">LETF ${esc(flowCopy('壓力', 'pressure'))} ${num(r.liquidity_pressure, 1)} · ${esc(flowCopy('容量維持不變', 'held capacity'))}</span>`,
      },
      {
        label: flowCopy('機械性風險（Gamma 另列）', 'Mechanical risk (Gamma shown separately)'),
        render: (r) =>
          `<strong class="${flowStateClass(r.scenarioState)}">${esc(riskLevelLabel(r.scenarioState))} · ${num(r.scenarioComposite, 1)}</strong>`,
      },
      {
        label: 'Macro',
        render: () =>
          `<strong>${macroScore === null || macroScore === undefined ? statusLabel('UNAVAILABLE') : num(macroScore, 1)}</strong><span class="leverage-metric-meta">${esc(flowCopy('情境中維持不變', 'Held constant in scenario'))}</span>`,
      },
    ]);
  return { scenarioTable, minusTwo };
}

export function ctaTable(flow: MechanicalFlow): string {
  const horizons = Object.entries(flow.cta!.horizons || {}).map(([name, row]) => ({
    name,
    sign: row.sign,
    signal: row.signal,
    trigger: row.trigger,
    distance: row.distance_to_trigger_pct,
    vol: row.annualized_realized_volatility,
  }));
  return rows(horizons, [
    {
      label: flowCopy('週期', 'Horizon'),
      render: (r) => esc(flowCopy(({ short: '短期', medium: '中期', long: '長期' } as Record<string, string>)[r.name] || r.name, r.name)),
    },
    {
      label: flowCopy('方向', 'Direction'),
      render: (r) => `<strong>${esc(directionLabel(r.sign))}</strong>`,
    },
    { label: flowCopy('趨勢訊號', 'Trend signal'), render: (r) => num(r.signal, 3) },
    { label: flowCopy('觸發價', 'Trigger'), render: (r) => num(r.trigger, 2) },
    { label: flowCopy('距觸發價', 'To trigger'), render: (r) => `${signedNumber(r.distance, 2)}%` },
    { label: flowCopy('實現波動', 'Realized vol'), render: (r) => pct(r.vol) },
  ]);
}

export function momentumTable(flow: MechanicalFlow): string {
  const momentumRows = Object.entries(flow.momentum || {}).map(([name, row]) => ({
    name,
    coverage: row?.universe?.configured ? String(row.universe.used) + '/' + row.universe.configured : '—',
    excluded: row?.universe?.excluded?.join(', ') || flow.momentum_errors?.[name],
    state: row?.state || 'UNAVAILABLE',
    score: row?.score,
    one: row?.one_day_factor_return,
    five: row?.five_day_factor_return,
    winners: (row?.winners || []).join(', '),
    losers: (row?.losers || []).join(', '),
    asof: row?.as_of,
  }));
  return rows(momentumRows, [
    { label: flowCopy('股票池', 'Universe'), render: (r) => esc(r.name) },
    {
      label: flowCopy('納入成分', 'Included'),
      render: (r) =>
        esc(r.coverage) + (r.excluded ? '<br>' + flowCopy('排除 ', 'Excluded ') + esc(r.excluded) : ''),
    },
    {
      label: flowCopy('平倉狀態', 'Unwind state'),
      render: (r) => `<strong>${esc(statusLabel(r.state))}</strong>`,
    },
    { label: flowCopy('分數', 'Score'), render: (r) => num(r.score, 1) },
    { label: 'W−L 1D', render: (r) => pct(r.one) },
    { label: 'W−L 5D', render: (r) => pct(r.five) },
    {
      label: flowCopy('分組', 'Cohorts'),
      render: (r) =>
        `<span class="leverage-metric-meta">W: ${esc(r.winners || '—')}<br>L: ${esc(r.losers || '—')}</span>`,
    },
  ]);
}

export function retailTable(retail: RetailLeverage, stock: RiskLayer): string {
  return rows(
    [
      {
        name: flowCopy('美國散戶槓桿比率', 'US Retail Leverage Ratio'),
        value: retail.value,
        mom: retail.mom_change_pct,
        three: retail.three_month_change_pct,
        p5: retail.percentile_5y,
        p10: retail.percentile_10y,
        direction: retail.direction,
        asof: retail.as_of,
        published: retail.published_at,
        stale: stock.freshness?.finra?.stale,
      },
    ],
    [
      { label: flowCopy('指標', 'Metric'), key: 'name' },
      { label: flowCopy('當前值', 'Current'), render: (r) => num(r.value, 3) },
      { label: 'MoM / 3M', render: (r) => `${signedNumber(r.mom, 2)}% / ${signedNumber(r.three, 2)}%` },
      {
        label: flowCopy('5Y／10Y 分位', '5Y / 10Y percentile'),
        render: (r) => `${flowPctLabel(r.p5)} / ${flowPctLabel(r.p10)}`,
      },
      {
        label: flowCopy('方向', 'Direction'),
        render: (r) => `<strong>${esc(directionLabel(r.direction))}</strong>`,
      },
      {
        label: flowCopy('資料日／時效', 'As-of / stale'),
        render: (r) =>
          `${esc(r.asof || '—')} · ${esc(r.stale ? statusLabel('STALE') : statusLabel('CURRENT'))}<span class="leverage-metric-meta">${esc(flowCopy('發布日', 'published'))} ${esc(r.published || '—')}</span>`,
      },
    ],
  );
}

export function cftcTable(cftc: CftcPositioning): string {
  return rows(
    [
      {
        gross: cftc.gross_exposure_change_pct_oi,
        long: cftc.long_reduction_contracts,
        short: cftc.short_increase_contracts,
        net: cftc.net_position_change_pct_oi,
        delev: cftc.deleveraging,
        shortBuild: cftc.bearish_short_build,
        asof: cftc.as_of,
      },
    ],
    [
      {
        label: flowCopy('CFTC 參與者', 'CFTC participant'),
        render: () =>
          `<strong>CFTC Leveraged Funds</strong><span class="leverage-metric-meta">${esc(flowCopy('不是 CTA', 'Not CTA'))}</span>`,
      },
      {
        label: flowCopy('Gross 曝險變化', 'Gross exposure change'),
        render: (r) => `${signedNumber(r.gross, 2)} % OI`,
      },
      {
        label: flowCopy('多頭減倉', 'Long reduction'),
        render: (r) =>
          `${num(r.long, 0)} ${esc(flowCopy('口合約', 'contracts'))} · ${esc(statusLabel(r.delev ? 'DELEVERAGING' : 'NO'))}`,
      },
      {
        label: flowCopy('空頭增加', 'Short increase'),
        render: (r) =>
          `${num(r.short, 0)} ${esc(flowCopy('口合約', 'contracts'))} · ${esc(statusLabel(r.shortBuild ? 'BEARISH BUILD' : 'NO'))}`,
      },
      { label: flowCopy('淨倉變化', 'Net change'), render: (r) => `${signedNumber(r.net, 2)} % OI` },
      { label: flowCopy('資料日', 'As-of'), key: 'asof' },
    ],
  );
}

export function letfTable(letf: LeveragedEtf): string {
  const letfRows = letf.status === 'AVAILABLE' ? letf.funds || [] : [];
  return letfRows.length
    ? rows(letfRows, [
        { label: 'LETF', key: 'symbol' },
        { label: 'L', render: (r) => `${num(r.leverage, 1)}x` },
        { label: 'AUM', render: (r) => flowUsd(r.aum_usd) },
        {
          label: 'Shares / Δ shares',
          render: (r) => `${num(r.shares_outstanding, 0)} / ${signedNumber(r.shares_change, 0)}`,
        },
        {
          label: flowCopy('淨資金流', 'Net capital flow'),
          render: (r) => flowUsd(r.estimated_net_capital_flow_usd),
        },
        { label: flowCopy('方法', 'Method'), key: 'capital_flow_method' },
      ])
    : `<div class="empty">${esc(letf.reason || flowCopy('未設定 issuer/licensed shares + NAV 資料；不以 ΔAUM 代替。', 'Issuer/licensed shares + NAV data is not configured; delta AUM is not substituted.'))}</div>`;
}

export function confidenceTable(confidence: FlowConfidence, gamma: GammaState): string {
  return rows(
    [
      {
        coverage: confidence.data_coverage,
        freshness: confidence.data_freshness,
        source: confidence.source_quality,
        calibration: confidence.model_calibration,
        sign: gamma.risk.dealer_sign_confidence,
      },
    ],
    [
      { label: flowCopy('資料覆蓋率', 'Data Coverage'), render: (r) => `${num(r.coverage, 0)}%` },
      { label: flowCopy('資料時效', 'Data Freshness'), render: (r) => `${num(r.freshness, 0)}%` },
      {
        label: flowCopy('來源品質', 'Source Quality'),
        render: (r) => esc(UI_LANG === 'en' ? r.source || '—' : statusLabel(r.source)),
      },
      {
        label: flowCopy('模型校準', 'Model Calibration'),
        render: (r) => esc(calibrationLabel(r.calibration)),
      },
      {
        label: flowCopy('Dealer 方向信心度', 'Dealer Sign Confidence'),
        render: (r) => flowPctLabel(r.sign === null || r.sign === undefined ? null : r.sign * 100),
      },
    ],
  );
}

export function qualityTable(flow: MechanicalFlow): string {
  const qualityRows = flow.data_quality?.indicators || [];
  return rows(qualityRows, [
    {
      label: flowCopy('指標', 'Indicator'),
      render: (r) =>
        `<strong>${esc(UI_LANG === 'en' ? r.indicator : ({ CTA: 'CTA', Momentum: '動能', 'FINRA Retail Leverage': 'FINRA 散戶槓桿', 'CFTC Leveraged Funds': 'CFTC 槓桿基金', 'Momentum unwind': '動能平倉壓力', 'Dealer Gamma': 'Dealer Gamma', 'Leveraged ETF': 'LETF' } as Record<string, string>)[r.indicator] || r.indicator)}</strong><span class="leverage-metric-meta">${esc(r.source || '—')}</span>`,
    },
    {
      label: flowCopy('觀測日／發布日', 'Observed / Published'),
      render: (r) =>
        `${esc(r.as_of || '—')}<span class="leverage-metric-meta">${esc(r.publication_date || '—')}</span>`,
    },
    {
      label: flowCopy('頻率／年齡', 'Frequency / age'),
      render: (r) =>
        `${esc(r.frequency || '—')} · ${r.age_days === null || r.age_days === undefined ? '—' : num(r.age_days, 0) + 'd'}`,
    },
    {
      label: flowCopy('資料時效', 'Freshness'),
      render: (r) =>
        `<strong>${esc(statusLabel(r.status || 'UNAVAILABLE'))}</strong><span class="leverage-metric-meta">${esc(flowCopy('有效權重', 'effective weight'))} ${r.effective_weight_multiplier === null || r.effective_weight_multiplier === undefined ? '—' : num(r.effective_weight_multiplier * 100, 0) + '%'}</span>`,
    },
    {
      label: flowCopy('覆蓋率', 'Coverage'),
      render: (r) => (r.coverage === null || r.coverage === undefined ? '—' : flowPctLabel(r.coverage * 100)),
    },
    {
      label: flowCopy('門檻／備援', 'Threshold / fallback'),
      render: (r) =>
        `<span class="leverage-metric-meta">${esc(flowCopy('有效', 'fresh'))} ${r.policy?.fresh_days ?? '—'}d · ${esc(flowCopy('警告', 'warning'))} ${r.policy?.warning_days ?? '—'}d · ${esc(flowCopy('過期', 'stale'))} ${r.policy?.stale_days ?? '—'}d<br>${r.status === 'UNAVAILABLE' ? flowCopy('沒有資料，不填 0', 'Unavailable; no zero fill') : flowCopy('無靜默 forward-fill', 'No silent forward-fill')}</span>`,
    },
  ]);
}

export function backtestTable(validation: HistoricalValidation): string {
  return rows(validation.buckets || [], [
    { label: flowCopy('風險區間', 'Risk bucket'), key: 'bucket' },
    { label: 'N', key: 'observations' },
    { label: 'Next-day RV', render: (r) => `${num(r.next_day_realized_volatility, 2)}%` },
    { label: 'Next-5d RV', render: (r) => `${num(r.next_5d_realized_volatility, 2)}%` },
    { label: 'Next-day downside', render: (r) => `${num(r.next_day_downside_pct, 2)}%` },
    { label: 'Next-5d max DD', render: (r) => `${num(r.next_5d_max_drawdown_pct, 2)}%` },
    { label: 'Intraday range', render: (r) => `${num(r.next_day_intraday_range_pct, 2)}%` },
    {
      label: 'Tail freq',
      render: (r) =>
        flowPctLabel(r.tail_event_frequency === null ? r.tail_event_frequency : r.tail_event_frequency! * 100),
    },
  ]);
}

export function gammaNotice(gamma: GammaState): string {
  return gamma.state === 'UNAVAILABLE'
    ? `<div class="empty"><strong>${esc(flowCopy('尚未載入期權鏈', 'Option chain not loaded'))}</strong><br>${esc(flowCopy('請按「載入 SPX 期權脈絡」；成功取得 SPX 期權鏈後，Dealer Gamma、GEX 情境與流動性顯著度會自動接入本監控器。', 'Use “Load SPX option context” above. After the SPX option chain loads, Dealer Gamma, GEX scenarios and liquidity significance are joined automatically.'))}</div>`
    : /* HTML */ `<div class="leverage-source-note">
        <strong>${esc(statusLabel(gamma.state))}</strong> · GEX ${flowUsd(gamma.risk.magnitude_usd_per_pct)} /
        1% · GEX／${esc(flowCopy('流動性', 'liquidity'))} ${num(gamma.risk.liquidity_ratio, 4)} ·
        ${esc(flowCopy('局部集中', 'local concentration'))}
        ${flowPctLabel(gamma.risk.local_gamma_concentration === null ? null : gamma.risk.local_gamma_concentration! * 100)}
        · flip ${esc(flowCopy('距離', 'distance'))}
        ${gamma.risk.gamma_flip_distance_pct === null || gamma.risk.gamma_flip_distance_pct === undefined ? '—' : signedNumber(gamma.risk.gamma_flip_distance_pct, 2) + '%'}
        · ${esc(flowCopy('方向信心度', 'sign confidence'))}
        ${flowPctLabel(gamma.risk.dealer_sign_confidence === null || gamma.risk.dealer_sign_confidence === undefined ? null : gamma.risk.dealer_sign_confidence * 100)}
      </div>`;
}
