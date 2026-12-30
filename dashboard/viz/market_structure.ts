import { esc, num, pct, rows, signedNumber } from './elements.js';
import { leverageKpi } from './leverage_charts.js';
import { positioningStateLabel } from './labels.js';
import type { MarketStructure } from './payloads.js';

function renderMarketStructureOverview(payload: MarketStructure | null): string {
  if (!payload)
    return `<article class="card full"><div class="empty">市場結構 API 未返回；其他圖表仍可獨立顯示。</div></article>`;
  const meta = payload.metadata || {},
    channels = payload.data?.channels || [],
    narrative = payload.narrative || {};
  const health = /* HTML */ `<div class="leverage-kpis">
    ${[
      leverageKpi(
        '整體評估',
        esc(positioningStateLabel(payload.status)),
        `<b>${esc(meta.confidence || 'none')}</b><span>不是市場方向訊號</span>`,
      ),
      leverageKpi(
        '可用渠道',
        `${num(meta.available_channels, 0)}<small> / ${num(meta.total_channels, 0)}</small>`,
        `<b>${pct(meta.coverage_ratio)}</b><span>coverage ratio</span>`,
      ),
      leverageKpi(
        '過期渠道',
        `${num((meta.stale_channel_ids || []).length, 0)}`,
        `<b>${esc(payload.as_of || '—')}</b><span>latest as-of</span>`,
      ),
      leverageKpi(
        '缺失渠道',
        `${num((meta.missing_channel_ids || []).length, 0)}`,
        `<b>${meta.aggregate_allowed ? '可顯示實驗聚合' : '禁止全市場百分比'}</b><span>coverage gate</span>`,
      ),
    ].join('')}
  </div>`;
  const matrix = rows(channels, [
    {
      label: '參與者／渠道',
      render: (r) =>
        `<div class="leverage-metric"><span class="leverage-metric-id">${esc(r.participant)}</span><span class="leverage-metric-meta">${esc(r.channel_name)} · ${esc(r.transmission_channel)}</span></div>`,
    },
    { label: 'Stock / Flow / Stress / Capacity', render: (r) => esc(r.transmission_channel) },
    {
      label: '狀態',
      render: (r) =>
        `<span class="pill ${['live', 'delayed', 'proxy'].includes(r.status) ? 'good' : 'unavailable'}">${esc(r.status)}</span>`,
    },
    {
      label: 'Current / change',
      render: (r) =>
        `<strong>${num(r.current_value, 3)}</strong><span class="leverage-metric-meta">Δ ${r.change === null || r.change === undefined ? '—' : signedNumber(r.change, 3)} · pctl ${r.percentile === null || r.percentile === undefined ? '—' : num(r.percentile * 100, 0) + '%'}</span>`,
    },
    {
      label: 'As-of / 頻率',
      render: (r) =>
        `${esc(r.as_of || '—')}<span class="leverage-metric-meta">${esc(r.frequency)} · stale ${r.stale_days ?? '—'}d</span>`,
    },
    {
      label: '方法／來源',
      render: (r) =>
        `<div class="leverage-metric">${esc(r.methodology_type)}<span class="leverage-metric-meta">${esc(r.source_name)} · ${esc(r.source_type)}</span></div>`,
    },
  ]);
  const list = (items: string[] | undefined, empty = '無') =>
    (items || []).map((x) => `<li>${esc(x)}</li>`).join('') || `<li>${empty}</li>`;
  const drawers = channels
    .map(
      (r) =>
        /* HTML */ `<details>
          <summary>${esc(r.channel_name)} · ${esc(r.status)}</summary>
          <div class="leverage-source-note">
            <strong>變動語義：</strong>${esc(r.change_semantics || 'stock')} · higher means
            ${esc(r.higher_means || '—')}<br /><strong>公式：</strong
            >${esc(r.derived_metrics?.formula || '沒有未驗證公式；直接觀測或介面保留')}<br /><strong
              >來源：</strong
            >${esc(r.source_name)} · ${esc(r.frequency)} · as-of ${esc(r.as_of || '未提供')}<br /><strong
              >證據：</strong
            >${esc((r.evidence || []).map((x) => x.label || x.source || JSON.stringify(x)).join('；') || '未附額外證據')}<br /><strong
              >限制：</strong
            >${esc((r.limitations || []).join('；') || '無額外限制')}
          </div>
        </details>`,
    )
    .join('');
  return /* HTML */ `${health}
    <article class="card full">
      <h2>Participant Matrix · 渠道狀態</h2>
      <p class="sub">每個渠道保留自己的頻率、as-of 與可用性；不使用 0 假裝缺失資料。</p>
      ${matrix}
    </article>
    <article class="card full">
      <h2>動態解讀</h2>
      <p>${esc(narrative.synthesis || '覆蓋不足，無法形成強結論。')}</p>
      <div class="leverage-split">
        <div>
          <strong>Observed facts</strong>
          <ul>
            ${list(narrative.observed_facts, '無可用觀測')}
          </ul>
          <strong>Estimated / inference</strong>
          <ul>
            ${list(narrative.estimated)}
          </ul>
          <strong>Public proxies</strong>
          <ul>
            ${list(narrative.proxies)}
          </ul>
        </div>
        <div>
          <strong>Stale</strong>
          <ul>
            ${list(narrative.stale)}
          </ul>
          <strong>Unavailable / gaps</strong>
          <ul>
            ${list(narrative.unavailable)}
          </ul>
          <strong>Limitations</strong>
          <ul>
            ${list(narrative.limitations)}
          </ul>
        </div>
      </div>
      <div class="leverage-method">
        <strong>期權含義：</strong
        >${esc(narrative.implication_for_options || '只作市場結構背景，不改寫方向概率。')}
      </div>
    </article>
    <article class="card full">
      <h2>方法、證據與限制</h2>
      <p class="sub">每個渠道都可獨立展開；數值、公式和資料日期不做假同步。</p>
      ${drawers}
    </article>`;
}

export { renderMarketStructureOverview };
