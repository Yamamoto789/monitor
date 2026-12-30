import { flowCopy } from './language.js';
import { esc, num, pct, rows, signedNumber } from './elements.js';
import { flowUsd } from './flow_metrics.js';
import { leverageKpi } from './leverage_charts.js';
import { dashboard } from './state.js';
import type { Column } from './elements.js';
import type {
  NormalizationEvidence,
  Numeric,
  RebalanceScenario,
  SingleStockLeverage,
  SingleStockUnderlying,
  StressDistance,
} from './payloads.js';

type Underlying = SingleStockUnderlying;

function renderEmptySingleStock(): string {
  return /* HTML */ `<article class="card full leverage-story">
    <h2>${esc(flowCopy('單股槓桿 ETF', 'Single-Stock Leveraged ETF'))}</h2>
    <div class="empty">
      <strong
        >${esc(flowCopy('目前沒有已設定的單股 LETF 點時資料', 'No point-in-time single-stock LETF provider is configured'))}</strong
      ><span
        >${esc(flowCopy('缺失不會被填成 0 或中性；啟用發行商、授權 API、本地 CSV 或手動上傳後才計算。', 'Missing data are not replaced with zero or neutral. Configure issuer, licensed API, local CSV or manual-upload data to calculate.'))}</span
      >
    </div>
    <details class="leverage-method">
      <summary>${esc(flowCopy('來源、公式與限制', 'Sources, formulas & limitations'))}</summary>
      <div>
        <strong>${esc(flowCopy('限制：', 'Limitation: '))}</strong
        >${esc(flowCopy('目前 universe 未含已下市／清算產品，因此 survivorship_bias_risk = true。', 'Historical delisted/liquidated products are not yet populated, so survivorship_bias_risk = true.'))}<br /><strong
          >${esc(flowCopy('語義：', 'Semantics: '))}</strong
        >${esc(flowCopy('ETF 投資者贖回 ≠ 券商強制平倉；每日再平衡 ≠ 主動贖回；AUM 下跌不證明資金撤出。', 'ETF redemption is not broker forced liquidation; daily rebalance is not investor redemption; AUM decline does not prove capital withdrawal.'))}
      </div>
    </details>
  </article>`;
}

function renderSingleStockLeverage(payload: SingleStockLeverage | null): string {
  const data = payload?.data || [],
    methods = payload?.methodology?.formulae || [];
  if (!data.length) return renderEmptySingleStock();
  const ep = (row: Underlying) => row.episode || {},
    stress = (row: Underlying, q: number): StressDistance =>
      (row.mechanical_stress_distances || []).find((item) => item.stress_fraction === q) || {},
    sigma = (row: Underlying, m: number): RebalanceScenario =>
      (row.sigma_scenarios || []).find((item) => item.sigma_multiple === m) || {};
  const progress = (v: Numeric | undefined) => (v === null || v === undefined ? '—' : `${num(v, 1)}%`),
    ratio = (v: Numeric | undefined) => (v === null || v === undefined ? '—' : pct(v)),
    method = (id: string) => methods.find((item) => item.id === id)?.expression || 'UNAVAILABLE_FROM_BACKEND';
  const sorters: Record<string, (a: Underlying, b: Underlying) => number> = {
    highest_footprint: (a, b) =>
      (b.exposure_footprint?.value ?? -Infinity) - (a.exposure_footprint?.value ?? -Infinity),
    highest_remaining_overhang: (a, b) =>
      (ep(b).remaining_overhang_usd ?? -Infinity) - (ep(a).remaining_overhang_usd ?? -Infinity),
    fastest_deleveraging: (a, b) =>
      (b.progress_velocity?.['5d_pp'] ?? -Infinity) - (a.progress_velocity?.['5d_pp'] ?? -Infinity),
    strongest_redemption_acceleration: (a, b) =>
      (a.flow_acceleration_usd_per_session ?? Infinity) - (b.flow_acceleration_usd_per_session ?? Infinity),
    highest_minus_1sigma_pressure: (a, b) =>
      (sigma(b, -1).rebalance_pressure_ratio ?? -Infinity) -
      (sigma(a, -1).rebalance_pressure_ratio ?? -Infinity),
    nearest_stress_distance: (a, b) =>
      (stress(a, 0.5).stress_distance_sigma ?? Infinity) - (stress(b, 0.5).stress_distance_sigma ?? Infinity),
    strongest_releveraging: (a, b) =>
      (b.capital_flow_5d_usd ?? -Infinity) - (a.capital_flow_5d_usd ?? -Infinity),
  };
  const sorted = [...data].sort(sorters[dashboard.singleStockSort] || sorters.highest_remaining_overhang),
    selected = sorted.find((row) => row.underlying_key === dashboard.singleStockSelected) || sorted[0];
  dashboard.singleStockSelected = selected.underlying_key;
  const agent = (row: Underlying) => row.agent_event || {},
    coverage = (row: Underlying) => row.coverage || {},
    velocity = (row: Underlying) => row.progress_velocity || {},
    intensity = (row: Underlying) => row.redemption_intensity || {};
  const topColumns: Column<Underlying>[] = [
    {
      label: flowCopy('標的', 'Underlying'),
      render: (r) =>
        `<button type="button" class="button" data-single-underlying="${esc(r.underlying_key)}">${esc(r.underlying_key)}</button>`,
    },
    {
      label: flowCopy('結構性進度', 'Structural Progress'),
      render: (r) => progress(ep(r).deleveraging_progress_pct),
    },
    {
      label: flowCopy('5D 去槓桿速度', '5D Progress Velocity'),
      render: (r) =>
        `${velocity(r)['5d_pp'] === null || velocity(r)['5d_pp'] === undefined ? '—' : signedNumber(velocity(r)['5d_pp'], 1) + ' pp'}`,
    },
    {
      label: flowCopy('剩餘超額槓桿', 'Remaining Overhang'),
      render: (r) => flowUsd(ep(r).remaining_overhang_usd),
    },
    {
      label: flowCopy('槓桿曝險足跡', 'Exposure Footprint'),
      render: (r) => ratio(r.exposure_footprint?.value),
    },
    { label: flowCopy('5D 贖回強度', '5D Redemption Intensity'), render: (r) => ratio(intensity(r)['5d']) },
    { label: flowCopy('資金流狀態', 'Flow State'), render: (r) => esc(r.flow_state || 'UNAVAILABLE') },
    {
      label: flowCopy('標的每變動 1% 的預估再平衡', 'Rebalance per 1%'),
      render: (r) => flowUsd(r.rebalance_per_1pct_move_usd),
    },
    { label: '-1σ', render: (r) => ratio(sigma(r, -1).rebalance_pressure_ratio) },
    { label: '-2σ', render: (r) => ratio(sigma(r, -2).rebalance_pressure_ratio) },
    {
      label: flowCopy('50% 壓力距離', '50% Stress Distance'),
      render: (r) => progress(stress(r, 0.5).stress_return_pct),
    },
    {
      label: flowCopy('壓力距離 σ', 'Stress Distance σ'),
      render: (r) =>
        stress(r, 0.5).stress_distance_sigma === null || stress(r, 0.5).stress_distance_sigma === undefined
          ? '—'
          : `${num(stress(r, 0.5).stress_distance_sigma, 2)}σ`,
    },
    {
      label: flowCopy('正常化狀態', 'Normalization State'),
      render: (r) => esc(r.normalization_state || 'UNAVAILABLE'),
    },
    {
      label: flowCopy('覆蓋率', 'Coverage'),
      render: (r) =>
        `${coverage(r).observed_product_count ?? 0}/${coverage(r).known_product_count ?? 0} · ${ratio(coverage(r).coverage_ratio)}`,
    },
    { label: 'Agent Event', render: (r) => esc(agent(r).event || '—') },
  ];
  const controls = /* HTML */ `<div class="leverage-story-head">
    <div>
      <h2>${esc(flowCopy('單股槓桿 ETF 2.0', 'Single-Stock LETF 2.0'))}</h2>
      <p class="sub">
        ${esc(flowCopy('槓桿存量 → 資金流 → 機械性資金流 → 流動性承接 → 跨策略傳導 → 正常化 → Agent 事件', 'Leverage stock → capital flow → mechanical flow → absorption → transmission → normalization → Agent events'))}
      </p>
    </div>
    <label class="field"
      ><span>${esc(flowCopy('排序', 'Sort'))}</span
      ><select data-single-stock-sort>
        <option value="highest_footprint">${esc(flowCopy('最高足跡', 'Highest footprint'))}</option>
        <option value="highest_remaining_overhang">
          ${esc(flowCopy('最高剩餘超額槓桿', 'Highest overhang'))}
        </option>
        <option value="fastest_deleveraging">${esc(flowCopy('最快去槓桿', 'Fastest deleveraging'))}</option>
        <option value="strongest_redemption_acceleration">
          ${esc(flowCopy('最強贖回加速', 'Strongest redemption acceleration'))}
        </option>
        <option value="highest_minus_1sigma_pressure">
          ${esc(flowCopy('最高 -1σ 壓力', 'Highest -1σ pressure'))}
        </option>
        <option value="nearest_stress_distance">
          ${esc(flowCopy('最近壓力距離', 'Nearest stress distance'))}
        </option>
        <option value="strongest_releveraging">
          ${esc(flowCopy('最強再加槓桿', 'Strongest releveraging'))}
        </option>
      </select></label
    >
  </div>`;
  const head = `<article class="card full leverage-story">${controls}<div class="tablewrap">${rows(sorted, topColumns)}</div></article>`;
  const peak = selected.peak_reduction || {},
    matrix = selected.normalization || {},
    transition = selected.normalization_transition || {},
    event = selected.agent_event || {},
    vol = selected.volatility || {},
    liq = selected.liquidity || {},
    cross = selected.cross_strategy_transmission || {};
  const peakControls = `<div class="leverage-market-switch" role="group" aria-label="${esc(flowCopy('高峰縮減視窗', 'Peak reduction window'))}">${[
    ['1m', '1M'],
    ['3m', '3M'],
    ['6m', '6M'],
    ['all', flowCopy('全期', 'All')],
  ]
    .map(
      ([value, label]) =>
        `<button type="button" data-single-stock-window="${value}" aria-pressed="${String(dashboard.singleStockPeakWindow === value)}">${esc(label)}</button>`,
    )
    .join('')}</div>`;
  const sigmaControls = `<div class="leverage-market-switch" role="group" aria-label="${esc(flowCopy('波動率情境', 'Sigma scenario'))}">${[-0.5, -1, -1.5, -2].map((value) => `<button type="button" data-single-stock-sigma="${value}" aria-pressed="${String(dashboard.singleStockSigma === value)}">${value}σ</button>`).join('')}</div>`;
  const selectedSigma = sigma(selected, dashboard.singleStockSigma),
    selectedStress = stress(selected, 0.5);
  const section = (title: string, body: string) =>
    `<article class="card full leverage-story"><h2>${esc(title)}</h2>${body}</article>`;
  const detail = [
    section(
      `A. ${flowCopy('槓桿存量', 'Leverage Stock')}`,
      /* HTML */ `<div class="leverage-kpis">
        ${leverageKpi(selected.historical_cost_capital_label_zh_hant || '歷史成本資本存量代理', flowUsd(selected.historical_cost_capital_stock_usd), `<b>${esc(selected.anchor_method || '—')}</b><span>${esc(selected.anchor_date || '—')} · ${esc(selected.anchor_quality || '—')}</span>`)}
        ${leverageKpi(flowCopy('多方／反向資本', 'Long / Inverse Capital'), `${flowUsd(selected.long_capital_stock_usd)} / ${flowUsd(selected.inverse_capital_stock_usd)}`, `<b>${flowCopy('總目標曝險', 'Gross Target Exposure')} ${flowUsd(selected.gross_target_exposure_usd)}</b><span>${flowCopy('淨方向曝險', 'Net Directional Exposure')} ${flowUsd(selected.net_directional_exposure_usd)}</span>`)}
        ${leverageKpi(flowCopy('槓桿資本足跡', 'Capital Footprint'), ratio(selected.capital_footprint?.value), `<b>${esc(selected.capital_footprint?.denominator_quality || 'UNAVAILABLE')}</b><span>${flowCopy('歷史分位', 'percentile')} ${progress(selected.capital_footprint?.historical_percentile)}</span>`)}
        ${leverageKpi(flowCopy('槓桿曝險足跡', 'Exposure Footprint'), ratio(selected.exposure_footprint?.value), `<b>${esc(selected.exposure_footprint?.denominator_quality || 'UNAVAILABLE')}</b><span>1M ${ratio(selected.exposure_footprint?.change_1m)} · 3M ${ratio(selected.exposure_footprint?.change_3m)}</span>`)}
      </div>`,
    ),
    section(
      `B. ${flowCopy('去槓桿進度', 'Deleveraging Progress')}`,
      /* HTML */ `${peakControls}
        <div class="leverage-kpis">
          ${leverageKpi(flowCopy('結構性去槓桿進度', 'Structural Deleveraging Progress'), progress(ep(selected).deleveraging_progress_pct), `<b>${esc(ep(selected).baseline_method || '—')}</b><span>${esc(ep(selected).baseline_window_start || '—')} → ${esc(ep(selected).baseline_window_end || '—')} · N=${ep(selected).baseline_observation_count ?? 0}</span>`)}
          ${leverageKpi(`${String(dashboard.singleStockPeakWindow).toUpperCase()} ${flowCopy('高峰至今縮減幅度', 'Peak-to-Current Reduction')}`, progress(peak[dashboard.singleStockPeakWindow]), `<b>1M ${progress(peak['1m'])} · 3M ${progress(peak['3m'])}</b><span>6M ${progress(peak['6m'])} · ${flowCopy('全期', 'All')} ${progress(peak.all)}</span>`)}
          ${leverageKpi(flowCopy('去槓桿速度', 'Progress Velocity'), `5D ${velocity(selected)['5d_pp'] === null || velocity(selected)['5d_pp'] === undefined ? '—' : signedNumber(velocity(selected)['5d_pp'], 1) + ' pp'}`, `<b>1D ${velocity(selected)['1d_pp'] === null || velocity(selected)['1d_pp'] === undefined ? '—' : signedNumber(velocity(selected)['1d_pp'], 1) + ' pp'}</b><span>20D ${velocity(selected)['20d_pp'] === null || velocity(selected)['20d_pp'] === undefined ? '—' : signedNumber(velocity(selected)['20d_pp'], 1) + ' pp'}</span>`)}
          ${leverageKpi(flowCopy('剩餘超額槓桿', 'Remaining Overhang'), flowUsd(ep(selected).remaining_overhang_usd), `<b>${progress(ep(selected).remaining_overhang_pct_of_peak_excess)}</b><span>${flowCopy('分位', 'percentile')} ${progress(selected.remaining_overhang_percentile)}</span>`)}
        </div>`,
    ),
    section(
      `C. ${flowCopy('資金流', 'Capital Flow')}`,
      /* HTML */ `<div class="leverage-kpis">
        ${leverageKpi(flowCopy('多方資金流', 'Long Flow'), `5D ${flowUsd(selected.long_flow_5d_usd)}`, `<b>1D ${flowUsd(selected.long_flow_1d_usd)}</b><span>20D ${flowUsd(selected.long_flow_20d_usd)}</span>`)}
        ${leverageKpi(flowCopy('反向資金流', 'Inverse Flow'), `5D ${flowUsd(selected.inverse_flow_5d_usd)}`, `<b>${esc(selected.flow_regime || 'UNAVAILABLE')}</b><span>${flowCopy('長多贖回 + 反向申購是偏空輪動，不是純去槓桿', 'Long redemption + inverse creation is bearish rotation, not pure deleveraging')}</span>`)}
        ${leverageKpi(flowCopy('贖回強度', 'Redemption Intensity'), `5D ${ratio(intensity(selected)['5d'])}`, `<b>${esc(selected.redemption_intensity_reference || '—')}</b><span>1D ${ratio(intensity(selected)['1d'])} · 20D ${ratio(intensity(selected)['20d'])}</span>`)}
        ${leverageKpi(flowCopy('資金流加速度', 'Flow Acceleration'), flowUsd(selected.flow_acceleration_usd_per_session), `<b>${esc(selected.flow_state || 'UNAVAILABLE')}</b><span>${flowCopy('單位：每日美元；不是價格加速度', 'USD per session; not price acceleration')}</span>`)}
      </div>`,
    ),
    section(
      `D. ${flowCopy('機械性壓力', 'Mechanical Pressure')}`,
      `${sigmaControls}<div class="leverage-kpis">${leverageKpi(flowCopy('機械再平衡敏感度', 'Mechanical Beta'), flowUsd(selected.mechanical_beta_usd), `<b>${flowCopy('標的每變動 1% 的預估再平衡', 'Rebalance per 1%')} ${flowUsd(selected.rebalance_per_1pct_move_usd)}</b><span>${esc(selected.balance_sheet_shrinkage_state || '—')}</span>`)}
        ${leverageKpi(`${dashboard.singleStockSigma}σ ${flowCopy('情境再平衡', 'Scenario Rebalance')}`, flowUsd(selectedSigma.expected_rebalance_usd), `<b>${selectedSigma.scenario_pct === null || selectedSigma.scenario_pct === undefined ? '—' : progress(selectedSigma.scenario_pct)}</b><span>${esc(vol.volatility_definition || 'UNAVAILABLE')} · σ ${ratio(vol.sigma_daily)}</span>`)}</div>`,
    ),
    section(
      `E. ${flowCopy('流動性承接', 'Liquidity Absorption')}`,
      /* HTML */ `<div class="leverage-kpis">
        ${leverageKpi(flowCopy('首選同標的流動性', 'Preferred Same-Underlying Liquidity'), flowUsd(liq.selected_capacity_usd), `<b>${esc(liq.denominator_type || 'UNAVAILABLE')}</b><span>${esc(liq.denominator_observation_date || '—')} · ${esc(liq.denominator_freshness || 'UNAVAILABLE')}</span>`)}
        ${leverageKpi(flowCopy('機械性壓力距離', 'Mechanical Stress Distance'), selectedStress.stress_return_pct === null || selectedStress.stress_return_pct === undefined ? '—' : progress(selectedStress.stress_return_pct), `<b>50% ${selectedStress.stress_distance_sigma === null || selectedStress.stress_distance_sigma === undefined ? '—' : num(selectedStress.stress_distance_sigma, 2) + 'σ'}</b><span>25% ${stress(selected, 0.25).stress_distance_sigma ?? '—'}σ · 100% ${stress(selected, 1).stress_distance_sigma ?? '—'}σ</span>`)}
      </div>`,
    ),
    section(
      `F. ${flowCopy('跨策略確認', 'Cross-Strategy Confirmation')}`,
      rows(
        [
          { name: 'Momentum', value: cross.momentum_unwind },
          { name: 'High Beta', value: cross.high_beta_unwind },
          { name: 'Breadth', value: cross.breadth },
          { name: 'Dealer Gamma', value: cross.dealer_gamma },
          { name: 'CTA', value: cross.cta },
          { name: 'Public HF Deleveraging Proxy', value: cross.public_hf_deleveraging_proxy },
        ],
        [
          { label: flowCopy('證據', 'Evidence'), key: 'name' },
          { label: flowCopy('狀態', 'State'), render: (r) => esc(r.value || 'UNAVAILABLE') },
        ],
      ) +
        `<div class="leverage-source-note">${esc(cross.limitation || flowCopy('公開代理不等於 prime-broker gross leverage。', 'Public proxies are not prime-broker gross leverage.'))}</div>`,
    ),
    section(
      `G. ${flowCopy('去槓桿正常化', 'Normalization')}`,
      rows(
        Object.entries(matrix)
          .filter(([, value]) => value && typeof value === 'object' && value.state)
          .map(([name, value]) => ({
            name,
            state: (value as NormalizationEvidence).state,
            evidence: JSON.stringify((value as NormalizationEvidence).evidence),
          })),
        [
          { label: flowCopy('維度', 'Dimension'), key: 'name' },
          { label: flowCopy('狀態', 'State'), key: 'state' },
          {
            label: flowCopy('證據', 'Evidence'),
            render: (r) => `<span class="leverage-metric-meta">${esc(r.evidence)}</span>`,
          },
        ],
      ),
    ),
    section(
      'H. Agent',
      /* HTML */ `<div class="leverage-kpis">
        ${leverageKpi(flowCopy('目前狀態', 'Current State'), esc(selected.normalization_state || 'UNAVAILABLE'), `<b>${esc(transition.previous_state || '—')} → ${esc(transition.current_state || '—')}</b><span>${esc((transition.drivers || []).join('；') || '—')}</span>`)}
        ${leverageKpi(flowCopy('目前事件', 'Current Event'), esc(event.event || flowCopy('無新通知', 'No notification')), `<b>${esc(event.severity || '—')}</b><span>${esc((event.contrary_evidence || transition.contrary_evidence || []).join('；') || '—')}</span>`)}
        ${leverageKpi(flowCopy('信心／覆蓋', 'Confidence / Coverage'), `${pct(event.confidence ?? selected.confidence?.confidence)} / ${ratio(coverage(selected).coverage_ratio)}`, `<b>${coverage(selected).observed_product_count ?? 0}/${coverage(selected).known_product_count ?? 0}</b><span>${esc((coverage(selected).missing_products || []).join(', ') || flowCopy('無缺失產品', 'No missing products'))}</span>`)}
      </div>`,
    ),
  ].join('');
  const formulas = /* HTML */ `<article class="card full leverage-story">
    <details class="leverage-method">
      <summary>
        ${esc(flowCopy('後端公式、產品警告與資料限制', 'Backend formulas, warnings & limitations'))}
      </summary>
      <div>
        <div class="formula-list">
          ${['leverage_footprint', 'exposure_footprint', 'structural_progress', 'peak_reduction', 'progress_velocity', 'redemption_intensity', 'flow_acceleration', 'mechanical_beta', 'sigma_scenario', 'mechanical_stress_distance', 'stress_distance_sigma'].map((id) => `<div class="formula-box"><div class="formula-title">${esc(id)}</div><code class="formula-expression">${esc(method(id))}</code></div>`).join('')}
        </div>
        <div class="warning">
          ${esc(flowCopy('ETF 投資者贖回 ≠ 券商強制平倉；LETF 每日再平衡 ≠ 投資者贖回；AUM 下跌 ≠ 投資者流出；高去槓桿進度 ≠ 低剩餘超額槓桿；高槓桿足跡 ≠ 高當前機械壓力；機械性壓力距離 ≠ 券商追繳保證金價；公開 HF 代理 ≠ PB gross leverage。', 'ETF redemption != broker forced liquidation; LETF rebalance != redemption; AUM decline != outflow; high progress != low overhang; high footprint != high pressure; stress distance != margin-call price; public HF proxy != PB gross leverage.'))}
        </div>
      </div>
    </details>
  </article>`;
  return `${head}${detail}${formulas}`;
}

export { renderSingleStockLeverage };
