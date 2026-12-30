import { htmlNodes, $, card, esc, finiteNumber, num, pct, rows } from './elements.js';
import { momentumFocus, renderMomentumRoot } from './momentum.js';
import { dashboard } from './state.js';
import { renderDirectory } from './navigation.js';
import { UI_LANG, flowCopy } from './language.js';
import { positioningStageLabel, positioningStateLabel, positioningTone } from './labels.js';
import { renderMarketStructureOverview } from './market_structure.js';
import { renderUsLeverage } from './us_leverage.js';
import { renderSingleStockLeverage } from './single_stock.js';
import { renderMechanicalFlow } from './mechanical.js';
import { renderKimLeverage } from './korea.js';
import type { Numeric, Positioning, PositioningObservation } from './payloads.js';

const POSITIONING_MARKETS: Record<string, string> = {
  US_EQUITY: '美國股票',
  KR_EQUITY: '韓國股票',
  JP_EQUITY: '日本股票',
  CRYPTO: '加密資產',
  GLOBAL_EQUITY: '全球股票',
  FX: '外匯',
  RATES: '利率',
};

const POSITIONING_METRICS: Record<string, string> = {
  'kr.retail_margin_to_deposits': 'R2 融資／存管金',
  'kr.margin_financing_balance': '信用融資餘額',
  'kr.investor_deposits': '投資者存管金',
  'kr.forced_liquidation_daily': '每日強平金額',
  'kr.forced_liquidation_to_unsettled': '強平／未收比率',
  'kr.margin_to_market_cap_total': '融資／全市場市值',
  'kr.kospi_margin_to_market_cap': 'KOSPI 融資／市值',
  'kr.kosdaq_margin_to_market_cap': 'KOSDAQ 融資／市值',
  'kr.kospi_market_cap_to_gdp': 'KOSPI 市值／GDP',
  'kr.credit_supply_to_broker_equity': '信用供給／券商權益',
  'kr.retail_leverage_thermometer': '韓國槓桿溫度計',
  'kr.forced_liquidation_5d_mean': '五日強平均值',
  'finra.customer_net_debit_usd': 'FINRA 客戶淨融資負債',
  'finra.customer_net_debit_to_market_cap': '客戶淨融資／市場市值',
  'cftc.asset_manager_net_to_oi': 'CFTC 資產管理人淨倉／OI',
  'cftc.leveraged_funds_net_to_oi': 'CFTC 槓桿基金淨倉／OI',
  'cftc.asset_manager_plus_leveraged_net_to_oi': 'CFTC 機構與槓桿基金合計／OI',
};

function positioningMarketFor(symbol: string): string {
  const s = String(symbol || '').toUpperCase();
  if (['KOSPI', 'KOSDAQ', 'KS11', 'KQ11'].includes(s) || s.endsWith('.KS') || s.endsWith('.KQ'))
    return 'KR_EQUITY';
  if (['NIKKEI', 'NKY', 'TOPIX', 'N225'].includes(s) || s.endsWith('.T')) return 'JP_EQUITY';
  if (['BTC', 'ETH'].includes(s)) return 'CRYPTO';
  if (['EUR', 'JPY', 'GBP', 'AUD', 'CAD', 'CHF', 'DXY'].includes(s)) return 'FX';
  if (['ZN', 'ZF', 'ZB', 'ZT', 'UB'].includes(s)) return 'RATES';
  return 'US_EQUITY';
}

function positioningMetricName(metricId: string | undefined): string {
  return POSITIONING_METRICS[metricId!] || String(metricId || '未標示指標').replaceAll('_', ' ');
}

function positioningValue(observation: PositioningObservation = {}): string {
  const value = finiteNumber(observation.value),
    unit = observation.unit;
  if (value === null) return '—';
  if (unit === 'ratio' || unit === 'ratio_of_open_interest') return pct(value);
  if (unit === 'trillion_KRW') return `${num(value, 3)} 兆 KRW`;
  if (unit === 'hundred_million_KRW') return `${num(value, 1)} 億 KRW`;
  if (unit === 'billion_KRW') return `${num(value, 1)} 十億 KRW`;
  if (unit === 'USD') return `$${num(value, 0)}`;
  return `${num(value, 4)}${unit ? ` ${unit}` : ''}`;
}

function positioningPercentile(observation: PositioningObservation = {}): Numeric {
  const provider = finiteNumber(observation.provider_percentile_10y ?? observation.provider_percentile),
    calculated = finiteNumber(observation.history_statistics?.percentile);
  return provider ?? calculated;
}

function positioningPercentileVisual(observation: PositioningObservation = {}): string {
  const value = positioningPercentile(observation);
  if (value === null) return '<span class="muted">樣本不足</span>';
  const tone = value >= 0.95 ? 'critical' : value >= 0.8 ? 'high' : '',
    source =
      observation.provider_percentile_10y != null || observation.provider_percentile != null
        ? '上游'
        : '本系統';
  return `<div class="leverage-percentile ${tone}"><span class="leverage-percentile-track"><i style="width:${Math.max(0, Math.min(100, value * 100))}%"></i></span><strong>${pct(value)}</strong></div><div class="leverage-metric-meta">${source}分位 · n=${num(observation.history_statistics?.sample_size, 0)}</div>`;
}

function positioningRuntimeLabel(value: string | undefined): string {
  return (
    ({
      available: '可用',
      unavailable: '暫不可用',
      not_fetched: '未抓取',
      skipped: '已略過',
      not_applicable: '不適用',
      awaiting_user_or_licensed_data: '待自有／授權資料',
    } as Record<string, string>)[value!] ||
    value ||
    '未知'
  );
}

function renderPositioning(payload: Positioning, symbol: string) {
  const host = $('leverage');
  if (!host) return;
  const market = payload.market || positioningMarketFor(symbol),
    viewMarket = dashboard.leverageViewMarket || market,
    showKorea = viewMarket === 'KR_EQUITY',
    showUnitedStates = viewMarket === 'US_EQUITY',
    coverage = payload.source_coverage || {},
    observations = payload.observations || [],
    kr = payload.korea_retail_leverage,
    currentState = kr?.status || payload.status || 'UNAVAILABLE',
    available = coverage.available_now || 0,
    configured = coverage.configured || 0,
    summary = payload.state_summary || {},
    usSummary = dashboard.usLeverageSeries?.summary || {},
    viewStructure = showKorea ? dashboard.krMarketStructure : dashboard.marketStructure,
    viewState =
      viewStructure?.status ||
      (showKorea
        ? dashboard.leverageSeries?.status || 'UNAVAILABLE'
        : showUnitedStates
          ? usSummary.assessment_status || dashboard.usLeverageSeries?.status || currentState
          : currentState);
  const headerText = showKorea
    ? flowCopy(
        '韓國散戶融資、槓桿 ETF、強平與場邊資金的獨立市場視圖；所有門檻均為韓國專用。',
        'A separate view of Korean retail margin, leveraged ETFs, forced liquidation and cash capacity; all thresholds are Korea-specific.',
      )
    : showUnitedStates
      ? flowCopy(
          'CTA、動能平倉、公開去槓桿代理、Dealer Gamma 與流動性的共振視圖；原 FINRA／CFTC 明細保留在下方。',
          'Resonance across CTA, momentum unwind, public deleveraging proxies, Dealer Gamma and liquidity; the original FINRA/CFTC detail remains below.',
        )
      : summary.interpretation ||
        flowCopy(
          '資金流資料只作市場結構背景，不直接轉成方向概率。',
          'Flow data provide market-structure context and do not directly alter directional probabilities.',
        );
  const summaryCards =
    showKorea || showUnitedStates
      ? ''
      : [
          card(
            '去槓桿階段',
            esc(positioningStageLabel(summary.deleveraging_state)),
            `${summary.progress_metric_count || 0} 個進度指標`,
            'quarter',
          ),
          card(
            '中位去槓桿進度',
            pct(summary.median_unwind_progress),
            '需要 peak／current／baseline',
            'quarter',
          ),
          card('可用觀測', num(observations.length, 0), '不同頻率不做偽同步', 'quarter'),
          card('資料源覆蓋', `${available} / ${configured}`, '可用／已設定', 'quarter'),
        ].join('');
  const observationRows = rows(observations, [
    {
      label: '指標',
      render: (row) =>
        `<div class="leverage-metric"><span class="leverage-metric-id">${esc(positioningMetricName(row.metric_id))}</span><span class="leverage-metric-meta">${esc(row.metric_id)} · ${esc(row.as_of)}</span></div>`,
    },
    { label: '觀測值', num: true, render: (row) => `<strong>${esc(positioningValue(row))}</strong>` },
    { label: '歷史分位', render: (row) => positioningPercentileVisual(row) },
    {
      label: '參與者／渠道',
      render: (row) =>
        `<div class="leverage-metric">${esc(row.participant)}<span class="leverage-metric-meta">${esc(row.channel)}</span></div>`,
    },
    {
      label: '來源',
      render: (row) =>
        `<div class="leverage-metric">${esc(row.source_id)}<span class="leverage-metric-meta">${esc(row.observed_or_proxy)}</span></div>`,
    },
  ]);
  const sources = rows(coverage.sources || [], [
    {
      label: '資料源',
      render: (row) =>
        `<div class="leverage-metric"><span class="leverage-metric-id">${esc(row.name || row.source_id)}</span><span class="leverage-metric-meta">${esc(row.owner || row.source_id)}</span></div>`,
    },
    {
      label: '運行狀態',
      render: (row) =>
        `<span class="pill ${row.runtime_status === 'available' ? 'good' : row.runtime_status === 'unavailable' ? 'unavailable' : ''}">${esc(positioningRuntimeLabel(row.runtime_status))}</span>`,
    },
    { label: '存取方式', key: 'access' },
    { label: '限制／替代', render: (row) => esc((row.limitations || [])[0] || row.replacement_notes || '—') },
  ]);
  const reasons = kr?.reasons?.length
    ? `<div class="leverage-source-note"><strong>目前判讀：</strong>${kr.reasons.map(esc).join('；')}。${esc(kr.cross_market_limit || '')}</div>`
    : '';
  const boundaries = (payload.model_boundaries || [])
    .map(
      (item) =>
        `<div class="assumption-item caution"><div><div class="assumption-title">模型邊界</div><div class="assumption-body">${esc(item)}</div></div></div>`,
    )
    .join('');
  const details = `<article class="card full"><details><summary>指標、資料源與模型邊界</summary><div><h2>當前市場指標明細</h2>${observationRows}<h2 style="margin-top:18px">資料源覆蓋與缺口</h2>${sources}${reasons}<h2 style="margin-top:18px">模型邊界</h2><div class="assumption-list">${boundaries || '<div class="empty">目前沒有額外限制說明</div>'}</div></div></details></article>`;
  const kimProvenance = dashboard.leverageSeries?.provenance || {},
    kimDetails = /* HTML */ `<article class="card full">
      <details>
        <summary>韓國資料源與模型邊界</summary>
        <div class="leverage-source-note">
          <strong>直接讀取：</strong>${esc(kimProvenance.publisher || 'KimPremium public API')} ·
          ${esc(kimProvenance.access || 'public read-only')} · 最新
          ${esc(dashboard.leverageSeries?.as_of || '—')}<br /><strong>上游聲明原始源：</strong
          >${esc((kimProvenance.claimed_original_sources || []).join('、') || '—')}<br /><strong
            >限制：</strong
          >本專案沒有把二次發布標成官方直連；現存 ETF universe、海外 top50
          與韓國警戒門檻均不可外推到其他市場。
        </div>
      </details>
    </article>`;
  const marketChoices =
    market === 'KR_EQUITY'
      ? [['KR_EQUITY', '韓國股票']]
      : [
          [market, POSITIONING_MARKETS[market] || market],
          ['KR_EQUITY', '韓國股票'],
        ];
  const marketSwitch = /* HTML */ `<div class="leverage-market-bar">
    <span class="leverage-market-label">${esc(flowCopy('市場視圖', 'Market view'))}</span>
    <div
      class="leverage-market-switch"
      role="group"
      aria-label="${esc(flowCopy('資金流監控器市場', 'Mechanical Flow Monitor market'))}"
    >
      ${marketChoices.map(([value, label]) => `<button type="button" data-leverage-market="${esc(value)}" aria-pressed="${String(viewMarket === value)}">${esc(label)}</button>`).join('')}
    </div>
  </div>`;
  const content = showKorea
    ? `${renderMarketStructureOverview(viewStructure)}${renderKimLeverage(dashboard.leverageSeries, 'KR_EQUITY')}${kimDetails}`
    : showUnitedStates
      ? `${renderMechanicalFlow(dashboard.mechanicalFlow, dashboard.usLeverageSeries, dashboard.options)}${renderSingleStockLeverage(dashboard.singleStockLeverage)}${renderMarketStructureOverview(viewStructure)}${renderUsLeverage(dashboard.usLeverageSeries)}${details}`
      : `${renderMarketStructureOverview(viewStructure)}${summaryCards}${details}`;
  const viewTitle = showKorea
    ? flowCopy('韓國資金流與散戶槓桿', 'Korean flows and retail leverage')
    : showUnitedStates
      ? flowCopy('資金流監控器', 'Mechanical Flow Monitor')
      : flowCopy('資金流與承載力', 'Flows and funding capacity');
  const viewMarketName =
    UI_LANG === 'en'
      ? ({ US_EQUITY: 'US equities', KR_EQUITY: 'Korean equities' } as Record<string, string>)[viewMarket] || viewMarket
      : POSITIONING_MARKETS[viewMarket] || viewMarket;
  const focusSymbol = momentumFocus();
  host.innerHTML = `${marketSwitch}<div class="section-kicker">${esc(flowCopy('機械性資金流與部位結構', 'Mechanical Flows & Positioning'))} · ${esc(viewMarketName)}</div><div class="leverage-heading"><div><h2>${viewTitle}</h2><p>${esc(headerText)}</p></div><span class="leverage-badge ${positioningTone(viewState)}">${esc(positioningStateLabel(viewState))}</span></div><div class="grid">${content}</div>${showUnitedStates ? '<div id="momentum-leadership" class="momentum-leadership" data-render-owner="mechanical"></div>' : ''}`;
  renderDirectory();
  const onChoice = (selector: string, apply: (data: DOMStringMap) => void) => {
    htmlNodes(selector, host).forEach((button) => {
      button.addEventListener('click', () => {
        apply(button.dataset);
        renderPositioning(dashboard.positioning!, symbol);
      });
    });
  };
  onChoice('[data-leverage-market]', (data) => (dashboard.leverageViewMarket = data.leverageMarket!));
  onChoice('[data-leverage-range]', (data) => (dashboard.leverageRange = data.leverageRange!));
  onChoice('[data-leverage-micro]', (data) => (dashboard.leverageMicro = data.leverageMicro!));
  onChoice('[data-single-underlying]', (data) => (dashboard.singleStockSelected = data.singleUnderlying!));
  onChoice(
    '[data-single-stock-window]',
    (data) => (dashboard.singleStockPeakWindow = data.singleStockWindow!),
  );
  onChoice(
    '[data-single-stock-sigma]',
    (data) => (dashboard.singleStockSigma = Number(data.singleStockSigma)),
  );
  const singleSort = host.querySelector<HTMLSelectElement>('[data-single-stock-sort]');
  if (singleSort) {
    singleSort.value = dashboard.singleStockSort;
    singleSort.addEventListener('change', () => {
      dashboard.singleStockSort = singleSort.value;
      renderPositioning(dashboard.positioning!, symbol);
    });
  }
  renderMomentumRoot(focusSymbol);
}

export { renderPositioning };
