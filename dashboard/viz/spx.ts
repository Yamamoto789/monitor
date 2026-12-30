import { $, esc, errorMessage, num } from './elements.js';
import { flowCopy } from './language.js';
import { flowUsd } from './flow_metrics.js';
import type { Numeric } from './payloads.js';

interface SeriesEstimate {
  root: string;
  strike: number;
  call_oi: Numeric;
  put_oi: Numeric;
  estimated_iv: Numeric;
  estimated_gamma: Numeric;
  estimated_gex_usd_per_pct: Numeric;
}
interface SpxEstimate {
  symbol: string;
  kind: string;
  quote_chain: boolean;
  estimated_gex_usd_per_pct: Numeric;
  oi_coverage: number;
  oi_archived?: boolean;
  oi_received_at: string;
  surface_as_of: string | null;
  series_used: number;
  series_total: number;
  nearest_included_expiry: string | null;
  expirations: string[];
  spot: Numeric;
}
/** Response for one selected expiry. */
interface SeriesPage {
  expiration: string;
  surface_as_of: string | null;
  oi_received_at: string;
  quote_chain: boolean;
  series: SeriesEstimate[];
}

/** Render only in the estimate panel. Never assign this data to dashboard.options. */
export function renderEstimate(data: SpxEstimate): string {
  const oiOnly = data.kind === 'OI_ONLY';
  if (
    data.symbol !== 'SPX' ||
    (!oiOnly && data.kind !== 'MODEL_ESTIMATE') ||
    data.quote_chain !== false ||
    (!oiOnly && !Number.isFinite(data.estimated_gex_usd_per_pct)) ||
    !Number.isFinite(data.oi_coverage) ||
    (!oiOnly && data.oi_coverage <= 0) ||
    data.oi_coverage > 1
  )
    throw new Error('Invalid SPX estimate');
  const archive = data.oi_archived ? flowCopy('本機備援', 'local fallback') : 'OCC';
  const summary = oiOnly
    ? `<strong>SPX · OCC</strong> · ${flowCopy('僅顯示未平倉量，波動率曲面過期或無法取得。', 'Open interest only. IV surface stale or unavailable.')} ${data.oi_archived ? archive : ''}`
    : `<strong>${flowCopy('SPX 模型估算', 'SPX model estimate')} · GEX ${flowUsd(data.estimated_gex_usd_per_pct)} / 1%</strong>
    · ${flowCopy('未平倉量覆蓋', 'OI covered')} ${num(data.oi_coverage * 100, 1)}%
    · ${flowCopy('曲面時間', 'Surface as of')} ${esc(data.surface_as_of)}
    · ${flowCopy('無逐合約報價', 'No contract quotes')}${data.oi_archived ? ' · ' + archive : ''}`;
  return `<details>
    <summary>${summary}</summary>
    ${
      oiOnly
        ? ''
        : `FlashAlpha IV × OCC · ${num(data.series_used, 0)} / ${num(data.series_total, 0)} ${flowCopy('系列', 'series')}
    · ${flowCopy('最近納入到期日', 'First included expiry')} ${esc(data.nearest_included_expiry)}<br>`
    }
    ${archive} · ${flowCopy('未平倉量擷取時間', 'OI retrieved')} ${esc(data.oi_received_at)} ·
    ${flowCopy('結算日未提供。曲面以外不外推，假設做市商持有多頭 Call、空頭 Put。估算不納入壓力評分。', 'Settlement date unavailable. No extrapolation. Assumes dealers long calls and short puts. Excluded from the pressure score.')}
    <div class="spx-chain">
      <label>${flowCopy('到期日', 'Expiry')} <select>${data.expirations
        .map(
          (day) =>
            `<option${day === data.nearest_included_expiry ? ' selected' : ''}>${esc(day)}</option>`,
        )
        .join('')}</select></label>
      <label>${flowCopy('定位履約價', 'Find strike')} <input type="number" step="any" min="0" placeholder="${num(data.spot)}"></label>
      <div class="spx-scroll" tabindex="0"></div>
    </div>
  </details>`;
}

function bindSeries(host: HTMLElement, data: SpxEstimate) {
  const details = host.querySelector('details'),
    select = host.querySelector('select'),
    strike = host.querySelector('input'),
    panel = host.querySelector<HTMLElement>('.spx-scroll')!;
  if (!details || !select || !strike || !panel) return;

  function locateStrike() {
    const target = strike?.valueAsNumber;
    const price = Number.isFinite(target) ? target! : data.spot;
    if (!Number.isFinite(price)) return;
    const rows = Array.from(panel.querySelectorAll<HTMLElement>('tbody tr'));
    if (!rows.length) return;
    const distance = (row: HTMLElement) => Math.abs(Number(row.dataset.strike) - price!);
    const nearest = rows.reduce((a, b) => (distance(a) <= distance(b) ? a : b));
    panel.querySelector('[aria-current]')?.removeAttribute('aria-current');
    nearest.setAttribute('aria-current', 'true');
    panel.scrollTop +=
      nearest.getBoundingClientRect().top - panel.getBoundingClientRect().top - panel.clientHeight / 2;
  }
  let request = 0;
  const load = async () => {
    const id = ++request;
    panel.textContent = flowCopy('正在載入系列…', 'Loading series…');
    try {
      const response = await fetch(
        '/api/options/spx-estimate?' + new URLSearchParams({ symbol: 'SPX', expiration: select.value }),
      );
      const next = (await response.json()) as SeriesPage;
      if (id !== request) return;
      if (
        !response.ok ||
        next.expiration !== select.value ||
        next.surface_as_of !== data.surface_as_of ||
        next.oi_received_at !== data.oi_received_at ||
        next.quote_chain !== false
      ) {
        throw new Error(
          flowCopy('資料版本已變更，請重新整理。', 'Snapshot changed. Refresh to reload.'),
        );
      }
      panel.innerHTML = `<table><thead><tr><th>${flowCopy('系列', 'Root')}</th><th>${flowCopy('履約價', 'Strike')}</th><th>Call OI</th><th>Put OI</th><th>${flowCopy('估算 IV', 'IV est.')}</th><th>${flowCopy('估算 Gamma', 'Gamma est.')}</th><th>${flowCopy('估算 GEX', 'GEX est.')} / 1%</th></tr></thead><tbody>${next.series
        .map(
          (row) =>
            `<tr data-strike="${esc(row.strike)}"><td>${esc(row.root)}</td><td>${num(row.strike, 3)}</td><td>${num(row.call_oi, 0)}</td><td>${num(row.put_oi, 0)}</td><td>${row.estimated_iv == null ? '—' : num(row.estimated_iv * 100) + '%'}</td><td>${num(row.estimated_gamma, 6)}</td><td>${flowUsd(row.estimated_gex_usd_per_pct)}</td></tr>`,
        )
        .join('')}</tbody></table>`;
      locateStrike();
    } catch (error) {
      if (id === request) panel.textContent = errorMessage(error);
    }
  };
  details.addEventListener('toggle', () => {
    if (details.open && !panel.querySelector('table')) load();
  });
  select.addEventListener('change', load);
  strike.addEventListener('input', locateStrike);
}

export function initEstimate() {
  const host = $('spx-estimate');
  if (!host) return;
  let busy = false;
  async function update() {
    if (!host || busy || document.hidden) return;
    busy = true;
    try {
      const response = await fetch('/api/options/spx-estimate?symbol=SPX', { cache: 'no-store' });
      const data = (await response.json()) as SpxEstimate & { error?: string };
      if (!response.ok) throw new Error(data.error || response.statusText);
      const opened = host.querySelector('details')?.open;
      const expiry = host.querySelector('select')?.value,
        strike = host.querySelector('input')?.value;
      host.innerHTML = renderEstimate(data);
      const selected = host.querySelector('select'),
        input = host.querySelector('input');
      if (selected && expiry && data.expirations.includes(expiry)) selected.value = expiry;
      if (input && strike) input.value = strike;
      bindSeries(host, data);
      if (opened) host.querySelector('details')?.setAttribute('open', '');
    } catch (error) {
      host.textContent =
        flowCopy('SPX 估算暫不可用', 'SPX estimate unavailable') + ' · ' + errorMessage(error);
    } finally {
      busy = false;
    }
  }
  update();
  document.addEventListener('visibilitychange', update);
  window.setInterval(update, 900000);
}
