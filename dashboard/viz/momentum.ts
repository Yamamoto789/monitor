import { htmlNodes, $, esc, indicatorTitle, num, pct } from './elements.js';
import { dashboard } from './state.js';
import { flowCopy } from './language.js';
import { mechanicalMethodologyDrawer } from './mechanical.js';
import type {
  ForwardOptions,
  ForwardSummary,
  MomentumEvent,
  MomentumRotation,
  MomentumSecurity,
} from './payloads.js';

function renderMomentumDetail(
  row: MomentumSecurity,
  forward: ForwardOptions,
  rotation: MomentumRotation,
  agent: MomentumEvent,
): string {
  const diagnostics = forward?.diagnostics || {},
    delta = forward?.opening_directional_delta || {},
    vega = forward?.opening_directional_vega || {},
    directional =
      forward?.data_mode === 'DIRECTIONAL_OPEN_CLOSE_MODE' &&
      delta.status === 'AVAILABLE' &&
      vega.status === 'AVAILABLE',
    participants = directional ? Object.keys({ ...delta.by_participant, ...vega.by_participant }) : [],
    participantRows = participants
      .map(
        (name) =>
          `<tr><td>${esc(name)}</td><td>${num(delta.by_participant?.[name], 0)}</td><td>${num(vega.by_participant?.[name], 2)}</td></tr>`,
      )
      .join(''),
    filtered = diagnostics.filtered_reasons || {};
  return /* HTML */ `<div class="section-kicker">
      ${esc(row?.symbol || dashboard.momentumSelected || '—')} · Forward Options Detail
    </div>
    <div class="grid">
      <article class="card">
        <h3>A. Price Momentum</h3>
        <div class="principal-metrics">
          <span>Regime <strong>${esc(row?.lifecycle || 'UNAVAILABLE')}</strong></span
          ><span>Acceleration <strong>${num(row?.acceleration, 2)}</strong></span
          ><span>RS 3M vs ${esc(rotation.market_benchmark || '—')} <strong>${num(row?.market_relative_strength_3m, 2)}</strong></span>
        </div>
      </article>
      <article class="card">
        <h3>B. Forward Options Positioning</h3>
        <div class="principal-metrics">
          <span>Regime <strong>${esc(forward?.regime || 'UNAVAILABLE')}</strong></span
          ><span>Quality <strong>${esc(forward?.quality || 'UNAVAILABLE')}</strong></span
          ><span>Mode <strong>${esc(forward?.data_mode || 'UNAVAILABLE')}</strong></span>
        </div>
      </article>
      <article class="card">
        <h3>C. Directional Opening Activity</h3>
        ${
          directional
            ? /* HTML */ `<div class="principal-metrics">
                  <span>Opening Directional Delta <strong>${num(delta.value, 0)}</strong></span
                  ><span>Opening Directional Vega <strong>${num(vega.value, 2)}</strong></span
                  ><span
                    >Venue Coverage
                    <strong
                      >${diagnostics.venue_coverage == null ? 'NOT REPORTED' : pct(diagnostics.venue_coverage)}</strong
                    ></span
                  >
                </div>
                ${participantRows ? `<div class="scroll-table"><table><thead><tr><th>Participant</th><th>Delta</th><th>Vega / vol point</th></tr></thead><tbody>${participantRows}</tbody></table></div>` : ''}`
            : `<div class="empty">UNAVAILABLE · ${esc(delta.reason || vega.reason || 'valid provider Open-Close and Greek coverage required')}</div>`
        }
      </article>
      <article class="card">
        <h3>D. Leadership</h3>
        <div class="principal-metrics">
          <span
            >Regime
            <strong
              >${esc(forward?.price_options_matrix?.state || rotation?.rotation_summary?.direction || 'UNAVAILABLE')}</strong
            ></span
          ><span>Lead Days <strong>${num(forward?.lead_days?.value, 0)}</strong></span>
        </div>
      </article>
      <article class="card">
        <h3>E. Sector Breadth</h3>
        <div class="principal-metrics">
          <span>Price <strong>${num(rotation?.rotation_summary?.risk_score, 1)}</strong></span
          ><span>Forward Options <strong>${num(forward?.breadth?.value, 2)}</strong></span
          ><span>Status <strong>${esc(forward?.breadth?.status || 'UNAVAILABLE')}</strong></span>
        </div>
      </article>
      <article class="card">
        <h3>F. Agent Evidence</h3>
        <div class="principal-metrics">
          <span>Event <strong>${esc(agent.event || 'NO TRANSITION')}</strong></span
          ><span>Coverage <strong>${num(agent.coverage, 2)}</strong></span
          ><span
            >Confidence
            <strong>${esc(agent.confidence?.type || 'NOT CALIBRATED AS PROBABILITY')}</strong></span
          >
        </div>
        <div class="mode-banner">
          Drivers: ${esc((agent.drivers || []).join('; ') || '—')} · Contrary:
          ${esc((agent.contrary_evidence || []).join('; ') || '—')}
        </div>
      </article>
      <article class="card full">
        <h3>Forward Options Diagnostics</h3>
        <div class="principal-metrics">
          <span>Provider <strong>${esc(diagnostics.provider || 'UNAVAILABLE')}</strong></span
          ><span
            >Coverage <strong>${diagnostics.coverage == null ? '—' : pct(diagnostics.coverage)}</strong></span
          ><span>History <strong>${esc(diagnostics.history_status || 'UNAVAILABLE')}</strong></span
          ><span>OI available_at <strong>${esc(diagnostics.oi_available_at || 'NOT REPORTED')}</strong></span
          ><span
            >Eligible / Total
            <strong
              >${num(diagnostics.contracts_eligible, 0)} / ${num(diagnostics.contracts_total, 0)}</strong
            ></span
          ><span>Filtered <strong>${num(diagnostics.contracts_filtered, 0)}</strong></span
          ><span>Missing Delta <strong>${num(filtered.missing_delta, 0)}</strong></span
          ><span
            >Missing Vega / Unit
            <strong>${num((filtered.missing_vega || 0) + (filtered.missing_vega_unit || 0), 0)}</strong></span
          ><span>Revision <strong>${esc(diagnostics.revision_status || 'NOT REPORTED')}</strong></span>
        </div>
      </article>
    </div>`;
}

function momentumRow(
  row: MomentumSecurity,
  forward: ForwardOptions,
  summary: ForwardSummary,
  rotation: MomentumRotation,
  selection: string,
): string {
  const coverage = forward.diagnostics?.coverage ?? summary.coverage;
  return /* HTML */ `<tr
    data-momentum-symbol="${esc(row.symbol)}"
    ${row.symbol === selection ? ' aria-selected="true"' : ''}
  >
    <td><button type="button" class="momentum-select" aria-pressed="${row.symbol === selection}">${esc(row.symbol)}</button></td>
    <td>${esc(row.sector || '—')}</td>
    <td>${esc(row.lifecycle || 'UNAVAILABLE')}</td>
    <td>${num(row.acceleration, 2)}</td>
    <td>${num(row.market_relative_strength_3m, 2)}</td>
    <td>${esc(forward.regime || summary.forward_options_regime || 'UNAVAILABLE')}</td>
    <td>
      ${esc(forward.price_options_matrix?.state || summary.leadership_regime || rotation.rotation_summary?.direction || 'UNAVAILABLE')}
    </td>
    <td>${coverage == null ? '—' : pct(coverage)}</td>
  </tr>`;
}

function momentumFocus(): string | undefined {
  const active = document.activeElement;
  return active?.matches('.momentum-select') ? active.closest('tr')?.dataset.momentumSymbol : undefined;
}

function renderMomentumRoot(focusSymbol = momentumFocus()) {
  const host = $('momentum-leadership');
  if (!host) return;
  const rotation: MomentumRotation = dashboard.mechanicalFlow?.momentum_rotation || {},
    securities = rotation.securities || {},
    rowsData = Object.values(securities),
    currentForward = dashboard.options?.options_intelligence?.forward_options || {},
    batch = dashboard.momentumForwardSummaries?.symbols || {};
  if (rotation.membership_scope === 'NO_EFFECTIVE_SAMPLE') {
    host.innerHTML = `<div class="empty">${esc(rotation.as_of)} · ${flowCopy('當日沒有已生效的研究名單，暫不提供排名。', 'No effective research sample for this session. Rankings unavailable.')}</div>`;
    return;
  }
  if (!rowsData.length) {
    host.innerHTML = `<div class="section-kicker">Momentum</div><div class="empty">${esc(flowCopy('Momentum 歷史資料暫時不可用；Price Momentum、Forward Options 與 Mechanical Flow 仍是獨立概念。', 'Momentum history is unavailable; Price Momentum, Forward Options and Mechanical Flow remain independent concepts.'))}</div>`;
    return;
  }
  const benchmark = rotation.market_benchmark || '—';
  const optionSymbol = dashboard.options?.symbol;
  const preferred = dashboard.momentumSelected || optionSymbol;
  const selected = rowsData.find((row) => row.symbol === preferred) || rowsData[0];
  dashboard.momentumSelected = selected.symbol;
  const forwardFor = (row: MomentumSecurity): ForwardOptions =>
    batch[row.symbol]?.forward_options || (row.symbol === optionSymbol ? currentForward : {});
  const body = rowsData
    .map((row) => momentumRow(row, forwardFor(row), batch[row.symbol] || {}, rotation, selected.symbol))
    .join('');
  const selectedForward = forwardFor(selected);
  const agent =
    selected.symbol === optionSymbol
      ? dashboard.options?.options_intelligence?.momentum_cross_strategy?.agent_event
      : batch[selected.symbol]?.agent_event;
  host.innerHTML = /* HTML */ `<div class="section-kicker">Momentum</div>
    <article class="card full" data-momentum-summary>
      <div class="card-head">
        <div>
          <h2>
            ${indicatorTitle('Momentum', 'Price Momentum 與 Forward Options 是跨策略確認證據；它們不是直接資金流，也不加入 Mechanical Amplification Composite。')}
          </h2>
          <div class="sub">${flowCopy('市場基準', 'Market benchmark')} ${esc(benchmark)} · ${esc(rotation.as_of || '—')}<br>
            ${flowCopy('板塊強度取自基準走勢。廣度只計有資料的研究樣本，缺少成分時不提供廣度。', 'Sector strength tracks the benchmark. Breadth covers observed research members only and is unavailable without constituents.')}</div>
        </div>
      </div>
      <div class="mode-banner">
        ${esc(flowCopy('Momentum / Forward Options 是跨策略證據，不是直接資金流，也不會修改 Mechanical Amplification Composite。', 'Momentum / Forward Options are cross-strategy evidence. They are not direct capital-flow measurements and do not modify the Mechanical Amplification Composite.'))}
      </div>
      <div class="scroll-table">
        <table class="momentum-table">
          <thead>
            <tr>
              <th>Symbol</th>
              <th>Sector</th>
              <th>Price Regime</th>
              <th>Acceleration</th>
              <th>RS 3M vs ${esc(benchmark)}</th>
              <th>Forward Options Regime</th>
              <th>Leadership Regime</th>
              <th>Coverage</th>
            </tr>
          </thead>
          <tbody>
            ${body}
          </tbody>
        </table>
      </div>
      ${mechanicalMethodologyDrawer('momentum2', rotation.methodology || rotation.methodology_details || {}, { source: flowCopy('每日價格、相對強弱與期權前瞻摘要', 'Daily prices, relative strength and forward-options summaries'), asOf: rotation.as_of })}
    </article>
    ${renderMomentumDetail(selected, selectedForward, rotation, agent ?? {})}`;
  htmlNodes('[data-momentum-symbol]', host).forEach(
    (tr) =>
      (tr.onclick = () => {
        dashboard.momentumSelected = tr.dataset.momentumSymbol ?? null;
        renderMomentumRoot(tr.dataset.momentumSymbol);
      }),
  );
  if (focusSymbol) {
    const target = Array.from(htmlNodes('[data-momentum-symbol]', host)).find(
      (tr) => tr.dataset.momentumSymbol === focusSymbol,
    );
    target?.querySelector('button')?.focus();
  }
}

export { momentumFocus, renderMomentumRoot };
