import { flowCopy } from './language.js';
import { dashboard } from './state.js';
import { renderPositioning } from './positioning.js';
import { renderDirectory } from './navigation.js';
import { dataDiagnosticsPanel, renderMacroLiquidity } from './macro.js';
import { $, errorMessage } from './elements.js';
import { renderMomentumRoot } from './momentum.js';
import type { Feed, MacroLiquidity, Positioning } from './payloads.js';

interface FeedCheck {
  at: number;
  last: string;
  failed: boolean;
  until: number;
}
type FeedJob = [name: string, path: string, lifetimeSeconds: number, update: (data: Feed) => void];

let flowRequest: Promise<Positioning | null> | null = null;
let macroRequest: Promise<MacroLiquidity | null> | null = null;
let pendingRender: Promise<void> | null = null;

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

async function monitorJson(path: string): Promise<Feed> {
  const response = await fetch(path, { cache: 'no-store' });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const data: unknown = await response.json();
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('Invalid API response');
  return data;
}

// Match the server's per-feed lifetimes. A failed request cannot renew a previous score.
const checks = new Map<string, FeedCheck>();
function due(key: string, force: boolean): boolean {
  const check = checks.get(key);
  return force || !check || Date.now() < check.at || Date.now() >= check.until;
}

async function refreshFeed(key: string, path: string, seconds: number): Promise<Feed> {
  let data: Feed;
  try {
    data = await monitorJson(path);
  } catch (error) {
    data = { status: 'UNAVAILABLE', reason: errorMessage(error) };
  }
  const at = Date.now();
  const failed = data.stale_fallback || ['UNAVAILABLE', 'DEGRADED_STALE_FALLBACK'].includes(data.status!);
  const last = failed
    ? checks.get(key)?.last || data.as_of || data.timestamp || '—'
    : data.as_of || data.timestamp || data.generated_at || new Date(at).toISOString();
  checks.set(key, { at, last, failed, until: at + 1000 * (failed ? 30 : seconds) });
  const warnings = $('feed-warnings');
  if (warnings) {
    const messages: string[] = [];
    for (const [name, check] of checks) {
      if (check.failed)
        messages.push(
          `${name} · ${flowCopy('更新失敗，上次資料或接收時間', 'Update failed, last observation or receipt')} ${check.last}`,
        );
    }
    warnings.textContent = messages.join(' / ');
    warnings.hidden = !messages.length;
  }
  return data;
}

function loadMechanicalFlow(force = false) {
  if (flowRequest) return flowRequest;
  if (!$('leverage')) return Promise.resolve(null);
  const market = 'US_EQUITY',
    symbol = 'SPX';
  dashboard.leverageViewMarket ||= market;
  dashboard.positioning ??= {
    market,
    symbol,
    status: 'LOADING',
    observations: [],
    source_coverage: { sources: [] },
  };
  const query = new URLSearchParams({ market, symbol });
  const jobs: FeedJob[] = [
    [
      'Mechanical',
      '/api/options/mechanical-flow?symbol=SPX' + (force ? '&refresh=sync' : ''),
      1800,
      (data) => (dashboard.mechanicalFlow = data),
    ],
    [
      'Positioning',
      `/api/options/positioning?${query}`,
      1800,
      (data) => (dashboard.positioning = { market, symbol, ...data }),
    ],
    [
      'US leverage',
      `/api/options/leverage-series?${query}`,
      3600,
      (data) => (dashboard.usLeverageSeries = data),
    ],
    [
      'US structure',
      `/api/market-structure/summary?${query}`,
      1800,
      (data) => (dashboard.marketStructure = data),
    ],
    ['ETF', '/api/v1/leverage/single-stock-etf', 300, (data) => (dashboard.singleStockLeverage = data)],
    ['ETF health', '/api/v1/leverage/health', 300, (data) => (dashboard.leverageHealth = data)],
    [
      'KR leverage',
      '/api/options/leverage-series?market=KR_EQUITY',
      600,
      (data) => (dashboard.leverageSeries = data),
    ],
    [
      'KR structure',
      '/api/market-structure/summary?market=KR_EQUITY&symbol=KOSPI',
      600,
      (data) => (dashboard.krMarketStructure = data),
    ],
  ];
  const expired = jobs.filter(([key]) => due(key, force));
  if (!expired.length) return Promise.resolve(dashboard.positioning);
  flowRequest = Promise.all(
    expired.map(async ([key, path, seconds, update]) => {
      const payload = await refreshFeed(key, path, seconds);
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
  if (!due('Macro', force)) return Promise.resolve(dashboard.macroLiquidity);
  macroRequest = refreshFeed('Macro', '/api/options/macro-liquidity', 1800)
    .then(async (data) => {
      dashboard.macroLiquidity = data;
      renderMacroRoot();
      await scheduleLeverageRender();
      return data;
    })
    .finally(() => {
      macroRequest = null;
    });
  return macroRequest;
}

function loadMacroSections() {
  return Promise.allSettled([loadMechanicalFlow(), loadMacroLiquidity()]);
}

async function loadMomentumOptions(event: Event) {
  const button = event.currentTarget as HTMLButtonElement;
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
