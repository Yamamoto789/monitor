import { dashboard } from './state.js';
import { renderPositioning } from './positioning.js';
import { renderDirectory } from './navigation.js';
import { dataDiagnosticsPanel, renderMacroLiquidity } from './macro.js';
import { $, esc, errorMessage } from './elements.js';
import { renderMomentumRoot } from './momentum.js';

/** @type {Promise<import("./state.js").Payload | null> | null} */
let flowRequest = null;
/** @type {Promise<import("./state.js").Payload | null> | null} */
let macroRequest = null;
/** @type {Promise<void> | null} */
let pendingRender = null;

// Cached feeds can settle together. Render their combined state once without waiting for slow feeds.
function scheduleLeverageRender() {
  pendingRender ??= Promise.resolve().then(() => {
    pendingRender = null;
    renderLeverageRoot();
  });
  return pendingRender;
}

function renderLeverageRoot() {
  if (dashboard.positioning) renderPositioning(dashboard.positioning, 'SPX');
}

function renderMacroRoot() {
  const host = $('macro');
  if (!host || !dashboard.macroLiquidity) return;
  host.innerHTML = `<div class="grid">${renderMacroLiquidity()}${dataDiagnosticsPanel(dashboard.macroLiquidity)}</div>`;
  renderDirectory();
}

async function monitorJson(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const data = await response.json();
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('Invalid API response');
  return data;
}

function loadMechanicalFlow(force = false) {
  if (flowRequest) return flowRequest;
  if (dashboard.positioning && !force) {
    renderLeverageRoot();
    return Promise.resolve(dashboard.positioning);
  }
  if (!$('leverage')) return Promise.resolve(null);
  const market = 'US_EQUITY',
    symbol = 'SPX';
  dashboard.leverageViewMarket ||= market;
  dashboard.positioning = {
    market,
    symbol,
    status: 'LOADING',
    observations: [],
    source_coverage: { sources: [] },
  };
  const query = new URLSearchParams({ market, symbol });
  /** @type {Array<[string, (data: object) => void]>} */
  const jobs = [
    [
      '/api/options/mechanical-flow?symbol=SPX' + (force ? '&refresh=sync' : ''),
      (data) => (dashboard.mechanicalFlow = data),
    ],
    [
      `/api/options/positioning?${query}`,
      (data) => (dashboard.positioning = { ...dashboard.positioning, ...data }),
    ],
    [`/api/options/leverage-series?${query}`, (data) => (dashboard.usLeverageSeries = data)],
    [`/api/market-structure/summary?${query}`, (data) => (dashboard.marketStructure = data)],
    ['/api/v1/leverage/single-stock-etf', (data) => (dashboard.singleStockLeverage = data)],
    ['/api/v1/leverage/health', (data) => (dashboard.leverageHealth = data)],
    ['/api/options/leverage-series?market=KR_EQUITY', (data) => (dashboard.leverageSeries = data)],
    [
      '/api/market-structure/summary?market=KR_EQUITY&symbol=KOSPI',
      (data) => (dashboard.krMarketStructure = data),
    ],
  ];
  flowRequest = Promise.all(
    jobs.map(async ([path, update]) => {
      let payload;
      try {
        payload = await monitorJson(path);
      } catch (error) {
        payload = { status: 'UNAVAILABLE', reason: errorMessage(error) };
      }
      update(payload);
      if (dashboard.macroLiquidity && payload === dashboard.mechanicalFlow) renderMacroRoot();
      await scheduleLeverageRender();
    }),
  )
    .then(() => dashboard.positioning)
    .finally(() => {
      flowRequest = null;
    });
  return flowRequest;
}

function loadMacroLiquidity(force = false) {
  if (macroRequest) return macroRequest;
  if (dashboard.macroLiquidity && !force) {
    renderMacroRoot();
    return Promise.resolve(dashboard.macroLiquidity);
  }
  macroRequest = monitorJson('/api/options/macro-liquidity')
    .then(
      async (data) => {
        dashboard.macroLiquidity = data;
        renderMacroRoot();
        await scheduleLeverageRender();
        return data;
      },
      async (error) => {
        dashboard.macroLiquidity = null;
        const host = $('macro');
        if (host)
          host.innerHTML = `<div class="errorbox">宏觀資料暫時不可用 · ${esc(errorMessage(error))}</div>`;
        await scheduleLeverageRender();
        return null;
      },
    )
    .finally(() => {
      macroRequest = null;
    });
  return macroRequest;
}

function loadMacroSections() {
  return Promise.allSettled([loadMechanicalFlow(), loadMacroLiquidity()]);
}

async function loadMomentumOptions(event) {
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = '載入動能期權中…';
  try {
    dashboard.momentumForwardSummaries = await monitorJson('/api/v1/momentum/forward-options?source=cboe');
    renderMomentumRoot();
    button.textContent = '更新動能期權';
  } catch (error) {
    button.textContent = `重試動能期權 (${errorMessage(error)})`;
  } finally {
    button.disabled = false;
  }
}

export {
  loadMacroLiquidity,
  loadMacroSections,
  loadMechanicalFlow,
  loadMomentumOptions,
  renderLeverageRoot,
  renderMacroRoot,
};
