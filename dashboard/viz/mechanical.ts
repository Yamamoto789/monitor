import * as tables from './mechanical_tables.js';
import { calibrationLabel, directionLabel, pairLabel, riskLevelLabel, statusLabel } from './labels.js';
import { esc, num, pct } from './elements.js';
import { UI_LANG, flowCopy } from './language.js';
import { MECHANICAL_COPY, formulaBoxes } from './methodology.js';
import { leverageKpi } from './leverage_charts.js';
import {
  crossRegimeState,
  flowGamma,
  flowPctLabel,
  flowRiskState,
  flowStateClass,
  flowUsd,
} from './flow_metrics.js';
import { dashboard } from './state.js';
import type { MethodCopy } from './methodology.js';
import type {
  MechanicalFlow,
  Methodology,
  Numeric,
  OptionContext,
  OptionExposure,
  PublicSnapshot,
  Text,
  UsLeverage,
} from './payloads.js';

function mechanicalMethodologyDrawer(
  id: string,
  method: Methodology = {},
  meta: { source?: string; asOf?: Text } = {},
): string {
  const copy: Partial<MethodCopy> = MECHANICAL_COPY[id] || {},
    parameters = method.parameters || {},
    lifecycle = parameters.lifecycle_thresholds;
  return /* HTML */ `<details class="leverage-method">
    <summary>${esc(flowCopy('來源、公式與限制', 'Sources, formulas & limitations'))}</summary>
    <div>
      <div class="method-grid">
        <div class="method-block">
          <strong>${esc(flowCopy('指標用途', 'Purpose'))}</strong>
          <p>${esc(pairLabel(copy.purpose) || '—')}</p>
        </div>
        <div class="method-block">
          <strong>${esc(flowCopy('如何解讀', 'How to read it'))}</strong>
          <p>
            ${esc(flowCopy('數值上升：', 'When it rises: '))}${esc(pairLabel(copy.up) || '—')}<br />${esc(flowCopy('數值下降：', 'When it falls: '))}${esc(pairLabel(copy.down) || '—')}
          </p>
        </div>
        <div class="method-block">
          <strong>${esc(flowCopy('可能的假訊號', 'Possible false signal'))}</strong>
          <p>${esc(pairLabel(copy.noise) || '—')}</p>
        </div>
        <div class="method-block">
          <strong>${esc(flowCopy('它不能證明什麼', 'What it cannot prove'))}</strong>
          <p>${esc(pairLabel(copy.cannot) || '—')}</p>
        </div>
      </div>
      <strong>${esc(flowCopy('公式與變數定義', 'Formulae and variable definitions'))}</strong>
      <div class="formula-list">${formulaBoxes(method)}</div>
      ${Object.keys(parameters).length ? `<div class="method-score"><strong>${esc(flowCopy('目前模型參數', 'Current model parameters'))}</strong><code>${esc(JSON.stringify(parameters))}</code></div>` : ''}${lifecycle ? `<div class="method-block"><strong>${esc(flowCopy('生命週期規則', 'Lifecycle rules'))}</strong><p>${esc(flowCopy('初期 → 加速 → 成熟 → 減速 → 衰竭候選 → 平倉／動能崩解 → 復甦；分類使用上列實際 threshold。', 'Early → Accelerating → Mature → Decelerating → Exhaustion Candidate → Unwind → Recovery; classification uses the displayed thresholds.'))}</p></div>` : ''}
      <div class="method-grid">
        <div class="method-block">
          <strong>${esc(flowCopy('來源／資料時效', 'Source / timing'))}</strong>
          <p>${esc(meta.source || '—')} · ${esc(meta.asOf || '—')}</p>
        </div>
        <div class="method-block">
          <strong>${esc(flowCopy('模型校準', 'Model calibration'))}</strong>
          <p>${esc(calibrationLabel(method.calibration_status))}</p>
        </div>
      </div>
    </div>
  </details>`;
}

// This panel reads the exact published score vector. Private observations stay local.
const commonFactors: Array<[id: string, zh: string, en: string]> = [
  ['cta', 'CTA', 'CTA'],
  ['leveraged_etf_current_day', 'ETF 再平衡', 'ETF rebalance'],
  ['liquidity', '流動性', 'Liquidity'],
  ['momentum_unwind', '動能平倉', 'Momentum unwind'],
  ['leadership_rotation', '板塊輪動', 'Rotation'],
  ['leverage_stock', '槓桿存量', 'Leverage'],
  ['forced_flow_confirmation', '被動賣壓', 'Forced flow'],
];
document.addEventListener(
  'toggle',
  async (event) => {
    const target = event.target;
    if (!(target instanceof HTMLDetailsElement) || !target.open || target.id !== 'shared-baseline') return;
    const output = target.querySelector('div');
    const flow = dashboard.mechanicalFlow;
    if (!output || !flow) return;
    output.textContent = flowCopy('讀取共同基準…', 'Loading baseline…');
    try {
      const response = await fetch('https://yamamoto789.github.io/monitor/market.json', {
        credentials: 'omit',
        referrerPolicy: 'no-referrer',
        cache: 'no-store',
        signal: AbortSignal.timeout(12000),
      });
      if (!response.ok) throw Error();
      const { seven } = (await response.json()) as PublicSnapshot;
      const row = seven.rows.find((r) => r[0] === flow.as_of) ?? seven.rows.at(-1);
      if (!row || row.length < 9 || !(row.slice(1, 9) as number[]).every((x) => Number.isFinite(x) && x >= 0 && x <= 100))
        throw Error();
      const same = row[0] === flow.as_of;
      const state = flow.current_mechanical_state!;
      const labels = [
        flowCopy('因子', 'Factor'),
        flowCopy('共同基準', 'Public baseline') + ' · ' + row[0],
        flowCopy('本機擴充', 'Local extended') + ' · ' + flow.as_of,
        flowCopy('同日差額', 'Same-day delta'),
      ];
      const rows: Array<[name: string, score: Numeric | undefined]> = [
        [flowCopy('綜合分數', 'Score'), state.score],
        ...commonFactors.map(([k, c, e]): [string, Numeric | undefined] => [
          flowCopy(c, e),
          state.components?.[k],
        ]),
      ];
      output.innerHTML = `<p class="sub">${seven.fallback ? flowCopy('沿用前次基準。', 'Previous baseline. ') : ''}${esc(flowCopy('兩端共用公開七因子。擴充版另採 SPY 成交、較廣 ETF 和個股、FINRA 與 CFTC。缺項重分配權重，異日不相減。', 'Both clients share the public model. The extended version uses SPY turnover, broader ETFs and stocks, FINRA and CFTC. Missing weights are rescaled. Differences require matching dates.'))}</p>
    <div style="overflow:auto"><table><thead><tr>${labels.map((l) => `<th>${esc(l)}</th>`).join('')}</tr></thead><tbody>${rows.map(([name, v], i) => `<tr><th>${esc(name)}</th><td>${num(row[i + 1], 2)}</td><td>${Number.isFinite(v) ? num(v, 2) : '—'}</td><td>${same && Number.isFinite(v) ? num(v! - (row[i + 1] as number), 2) : '—'}</td></tr>`).join('')}</tbody></table></div>`;
    } catch {
      output.textContent = flowCopy('公開基準暫時無法取得。', 'Public baseline unavailable.');
    }
  },
  true,
);

function renderMechanicalFlow(
  flow: MechanicalFlow | null,
  leverage: UsLeverage | null,
  data: OptionContext | null,
): string {
  if (flow?.stale_fallback)
    return `<article class="card full"><div class="errorbox">更新失敗，已停用當前評分。上次成功資料日期 ${esc(flow.as_of || '—')} · ${esc(flow.live_refresh_error || '')}</div></article>`;
  if (!flow || flow.status === 'not_applicable')
    return `<article class="card full"><div class="empty">${esc(flowCopy('機械性資金流目前僅適用 SPX，原槓桿與市場結構資料仍可在下方閱讀。', 'Mechanical-flow analysis currently applies to SPX; leverage and market-structure detail remains available below.'))}</div></article>`;
  if (!flow.cta)
    return `<article class="card full"><div class="empty">${esc(flowCopy('價格代理資料暫時不可用；不以中性分數代替。', 'Price proxies are unavailable; no neutral score has been substituted.'))}</div></article>`;
  const momentum = flow.momentum_combined,
    liquidity = flow.liquidity || {},
    layers = flow.leverage_layers || {},
    stock = layers.leverage_stock || {},
    leverageFlow = layers.leverage_flow || {},
    forcedBase = layers.forced_flow || {},
    retail = layers.retail_leverage || leverage?.summary?.retail_leverage || {},
    cftc = layers.cftc_positioning || leverage?.summary?.cftc_leveraged_funds || {},
    letf = flow.leveraged_etf || {},
    exposure: OptionExposure = data?.exposure || {},
    gamma = flowGamma(exposure),
    currentBase = flow.current_mechanical_state || {};
  const currentLetf = letf.current_day_estimated_rebalance || {},
    forced = forcedBase.score ?? null;
  const composite = currentBase.score ?? null,
    state = currentBase.state || flowRiskState(composite);
  const absorption = liquidity.score ?? null,
    macroScore = dashboard.macroLiquidity?.score ?? null;
  const crossState = crossRegimeState(composite, macroScore);
  const severe = Object.values(currentBase.components || {}).filter(
    (value) => Number.isFinite(value) && value! >= 50,
  ).length;
  const resonance =
    composite === null
      ? flowCopy('資料不足，暫停判讀。', 'Insufficient current data.')
      : severe >= 2
        ? flowCopy(
            '多個機械渠道壓力偏高，請對照情境表。',
            'Multiple components show elevated stress. See scenarios.',
          )
        : flowCopy('目前廣泛機械賣盤共振較弱。', 'Broad mechanical-selling resonance is currently limited.');
  const riskTile = (
    label: string,
    level: string | undefined,
    direction: string | undefined,
    score: Numeric | undefined,
    pctl: Numeric | undefined,
    note?: string,
  ) =>
    `<div class="flow-module"><span>${esc(label)}</span><strong class="${flowStateClass(flowRiskState(score))}">${esc(riskLevelLabel(level || flowRiskState(score)))}</strong><em>${esc(directionLabel(direction || '—'))} · ${score === null || score === undefined ? '—' : num(score, 1) + '/100'} · ${esc(flowCopy('分位', 'pctl'))} ${flowPctLabel(pctl)}${note ? ` · ${esc(note)}` : ''}</em></div>`;
  const confidence = flow.confidence || {};
  const confidenceScore = confidence.overall_confidence ?? null;
  const validation = flow.historical_validation || {};
  const { scenarioTable, minusTwo } = tables.scenarioSummary({
    flow,
    exposure,
    composite,
    absorption,
    macroScore,
  });
  return /* HTML */ `<article class="flow-hero">
      <div class="flow-hero-head">
        <div>
          <div class="section-kicker">
            SPX · ${esc(flowCopy('機械性放大風險', 'Mechanical Amplification Risk'))} ·
            ${esc(flow.as_of || '—')}
          </div>
          <h2>${esc(flowCopy('當前機械性資金流壓力', 'Current mechanical flow pressure'))}</h2>
          <p class="sub">
            ${esc(flowCopy('分開槓桿存量、槓桿流向、被迫／機械性資金流與市場承載力；不預測下一步漲跌。', 'Separates leverage stock, leverage flow, forced/mechanical flow and absorption capacity; it does not predict direction.'))}
          </p>
        </div>
        <div>
          <div class="flow-score ${flowStateClass(state)}">${num(composite, 1)}<small>/ 100</small></div>
          <span
            class="leverage-badge ${state === 'LOW' ? 'good' : state === 'MEDIUM' ? 'warning' : 'critical'}"
            >${esc(riskLevelLabel(state))}</span
          >
        </div>
      </div>
      <details id="shared-baseline" class="leverage-method">
        <summary>
          ${esc(flowCopy('七因子共同基準 · 逐項對照本機擴充版', 'Shared baseline · Compare local factors'))}
        </summary>
        <div></div>
      </details>
      <div class="flow-module-grid">
        ${riskTile(flowCopy('槓桿存量', 'Leverage Stock'), stock.level, stock.direction, stock.score, stock.historical_percentile)}
        ${riskTile(flowCopy('槓桿流向', 'Leverage Flow'), leverageFlow.direction, leverageFlow.direction, null, null, flowUsd(leverageFlow.estimated_letf_net_capital_flow_usd))}
        ${riskTile('CTA', flow.cta.state, flow.cta.direction, flow.cta.sell_pressure_score, flow.cta.historical_percentile)}
        ${riskTile('Dealer Gamma', gamma.state, gamma.direction, gamma.score, gamma.percentile)}
        ${riskTile(flowCopy('動能平倉壓力', 'Momentum Unwind'), momentum?.state, 'CURRENT', momentum?.score, momentum?.historical_percentile)}
        ${riskTile(flowCopy('市場承載力', 'Absorption Capacity'), liquidity.state, liquidity.direction, absorption, liquidity.historical_percentile)}
        ${riskTile(flowCopy('被迫／機械性資金流', 'Forced / Mechanical Flow'), flowRiskState(forced), forcedBase.direction, forced, null)}
        ${riskTile(flowCopy('SPX -2% 條件式風險', 'Conditional -2%'), minusTwo?.scenarioState, 'SCENARIO', minusTwo?.scenarioComposite, null)}
        ${riskTile(flowCopy('宏觀壓力', 'Macro Stress'), dashboard.macroLiquidity?.level, 'HELD CONSTANT', macroScore, null)}
        ${riskTile(flowCopy('機械流 × 宏觀交叉狀態', 'Cross-Regime'), crossState, '2D MATRIX', null, null)}
        ${riskTile(flowCopy('資料信心度', 'Data Confidence'), 'DATA', flowCopy('覆蓋率與時效', 'COVERAGE AND FRESHNESS'), null, null, num(confidenceScore, 1) + '/100')}
        ${riskTile(flowCopy('機械性放大風險', 'Mechanical Amplification'), state, 'CURRENT', composite, null)}
      </div>
      <p class="flow-resonance">
        <strong>${esc(flowCopy('共振判讀：', 'Resonance: '))}</strong>${esc(resonance)}
      </p>
      <div class="leverage-source-note">
        <strong>${esc(flowCopy('當前狀態：', 'Current state: '))}</strong
        >${esc(flowCopy('只使用當日實際變動與當前資料；不使用任何 ±1–3% 假設。', 'Uses observed/current inputs only; no ±1–3% shock is folded into the headline.'))}
        · ${esc(flowCopy('缺失項目', 'Missing inputs'))}
        ${esc((currentBase.missing_components || []).join(', ') || '—')}
      </div>
      <div style="margin-top:14px">${scenarioTable}</div>
    </article>
    <article class="card half leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">1</span>
          <div>
            <h2>
              ${esc(flowCopy('CTA 趨勢資金壓力', 'CTA Trend-Following Pressure'))} ·
              ${esc(statusLabel(flow.cta.state))}
            </h2>
            <div class="sub">
              ${esc(flowCopy('短、中、長期波動調整趨勢與下一個價格 trigger。', 'Short-, medium- and long-horizon volatility-adjusted trends and next price triggers.'))}
            </div>
          </div>
        </div>
        <span class="leverage-badge ${flow.cta.sell_pressure_score! >= 50 ? 'critical' : 'good'}"
          >${num(flow.cta.sell_pressure_score, 1)} / 100</span
        >
      </div>
      ${tables.ctaTable(flow)}${mechanicalMethodologyDrawer('cta', flow.cta.methodology_details || {}, { source: flowCopy('SPX 日線公開價格代理', 'Public SPX daily-price proxy'), asOf: flow.as_of })}
    </article>
    <article class="card half leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">2</span>
          <div>
            <h2>
              ${esc(flowCopy('動能平倉壓力', 'Momentum Unwind'))} ·
              ${esc(statusLabel(momentum?.state || 'UNAVAILABLE'))}
            </h2>
            <div class="sub">
              ${esc(flowCopy('12−1 winners 減 losers，檢查前期強勢股是否正在被集中賣出。', '12−1 winners minus losers tests whether former leaders are being sold as a group.'))}
            </div>
          </div>
        </div>
      </div>
      ${tables.momentumTable(flow)}${mechanicalMethodologyDrawer('momentum', Object.values(flow.momentum || {})[0]?.methodology_details || {}, { source: flowCopy('版本化靜態研究股票池與日線價格', 'Versioned research universe and daily prices'), asOf: flow.as_of })}
    </article>
    <article class="card full leverage-story">
      <h2>${esc(flowCopy('槓桿存量 · 美國散戶槓桿比率', 'Leverage Stock · US Retail Leverage Ratio'))}</h2>
      <p class="sub">Margin Debt / (Cash Free Credit + Margin Free Credit)</p>
      ${tables.retailTable(retail, stock)}
      <details class="leverage-method">
        <summary>${esc(flowCopy('來源、公式與限制', 'Sources, formulas & limitations'))}</summary>
        <div>
          <div class="formula-box">
            <div class="formula-title">${esc(flowCopy('散戶槓桿比率', 'Retail leverage ratio'))}</div>
            <code class="formula-expression"
              >Retail Leverage = Margin Debt / (Cash Free Credit + Margin Free Credit)</code
            >
            <div class="formula-reading">
              ${esc(flowCopy('高且繼續上升代表槓桿存量與流向同時偏強；高但快速下降則代表槓桿已高、但正在收縮。FINRA 為月資料，不是即時強平流。', 'High and rising differs from high and falling. FINRA is monthly and is not real-time forced liquidation flow.'))}
            </div>
          </div>
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <h2>${esc(flowCopy('槓桿流向 · CFTC Leveraged Funds', 'Leverage Flow · CFTC Leveraged Funds'))}</h2>
      <p class="sub">
        ${esc(flowCopy('多頭減倉才標為去槓桿；空頭增加標為偏空增倉；淨倉變化不單獨當成去槓桿。', 'Only long reduction is deleveraging; short increase is bearish short build; net change alone is not deleveraging.'))}
      </p>
      ${tables.cftcTable(cftc)}
      <details class="leverage-method">
        <summary>${esc(flowCopy('來源、公式與限制', 'Sources, formulas & limitations'))}</summary>
        <div>
          <div class="formula-list">
            <div class="formula-box">
              <div class="formula-title">Gross exposure change</div>
              <code class="formula-expression"
                >Gross Exposure = Long + Short (spread positions excluded)</code
              >
            </div>
            <div class="formula-box">
              <div class="formula-title">${esc(flowCopy('方向拆解', 'Position decomposition'))}</div>
              <code class="formula-expression">Long reduction ≠ Short increase ≠ Net position change</code>
              <div class="formula-reading">
                ${esc(flowCopy('CFTC Leveraged Funds 不是 CTA，也不識別個別基金的投機或避險意圖。', 'CFTC Leveraged Funds are not CTA and do not reveal individual-fund intent.'))}
              </div>
            </div>
          </div>
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <h2>
        ${esc(flowCopy('LETF · 存量、資金流與機械再平衡', 'LETF · Stock, Capital Flow & Mechanical Rebalance'))}
      </h2>
      <p class="sub">
        ΔAUM =
        ${esc(flowCopy('市場價格效果 + 淨申贖效果；不直接把 ΔAUM 當資金流。', 'market return effect + net creation/redemption; delta AUM is never treated directly as flow.'))}
      </p>
      <div class="leverage-kpis">
        ${leverageKpi(flowCopy('槓桿曝險存量', 'Gross leverage stock'), flowUsd(letf.leverage_stock?.gross_leveraged_exposure_usd), `<b>${esc(directionLabel(letf.leverage_stock?.direction || '—'))}</b><span>Σ AUM × |L| · ${esc(flowCopy('分位', 'pctl'))} ${flowPctLabel(letf.leverage_stock?.percentile_10y ?? letf.leverage_stock?.percentile_5y)}</span>`)}
        ${leverageKpi(flowCopy('當日估算再平衡', 'Current-day rebalance'), flowUsd(currentLetf.expected_rebalance_usd), `<b>${esc(statusLabel(currentLetf.status || 'UNAVAILABLE'))} · ${esc(directionLabel(currentLetf.direction || '—'))}</b><span>${esc(flowCopy('已觀測標的報酬', 'observed return'))} ${currentLetf.underlying_return === null || currentLetf.underlying_return === undefined ? '—' : pct(currentLetf.underlying_return)}</span>`)}
        ${leverageKpi(flowCopy('首選流動性比', 'Preferred liquidity ratio'), num(currentLetf.rebalance_pressure_ratio, 4), `<b>${esc(currentLetf.liquidity_method || statusLabel('UNAVAILABLE'))}</b><span>${esc(flowCopy('另保留收盤競價／最後 30m／最後 60m／ADV', 'also retains auction / last 30m / last 60m / ADV'))}</span>`)}
      </div>
      ${tables.letfTable(letf)}${mechanicalMethodologyDrawer('letf', letf.methodology || {}, { source: flowCopy('發行商／授權 shares、NAV 與流動性容量', 'Issuer/licensed shares, NAV and liquidity capacity'), asOf: letf.as_of || flow.as_of })}
    </article>
    <article class="card full leverage-story">
      <h2>
        ${esc(flowCopy('Dealer Gamma · 規模與流動性顯著度', 'Dealer Gamma · Magnitude & Liquidity Significance'))}
      </h2>
      ${tables.gammaNotice(gamma)}${mechanicalMethodologyDrawer('gamma', gamma.risk.methodology || {}, { source: flowCopy('目前期權曝險 payload 與市場容量代理', 'Current option-exposure payload and market-capacity proxies'), asOf: flow.as_of })}
    </article>
    <article class="card full leverage-story">
      <h2>${esc(flowCopy('信心度拆解', 'Confidence decomposition'))}</h2>
      ${tables.confidenceTable(confidence, gamma)}
    </article>
    <article class="card full leverage-story">
      <h2>${esc(flowCopy('資料品質 · 時效與覆蓋率', 'Data Quality · Freshness & Coverage'))}</h2>
      <p class="sub">
        ${esc(flowCopy('每個資料提供者使用自己的頻率與時效門檻；資料不可用會降低覆蓋率，但不會以 freshness=0 混入可用資料平均。', 'Each provider has its own frequency and freshness policy; unavailable inputs reduce coverage but do not enter the available-data freshness average as zero.'))}
      </p>
      ${tables.qualityTable(flow)}
    </article>
    <article class="card full leverage-story">
      <h2>${esc(flowCopy('歷史驗證 · 時點資料', 'Historical validation · Point-in-time'))}</h2>
      <p class="sub">
        ${UI_LANG === 'en' ? esc(validation.model_scope || '—') : esc('依真正 publication date 進入歷史模型')}
        · ${esc(validation.history_start || '—')} → ${esc(validation.history_end || '—')} ·
        N=${num(validation.observations, 0)} · ${esc(calibrationLabel(validation.calibration_status))}
      </p>
      ${tables.backtestTable(validation)}
      <div class="leverage-source-note">
        ${esc(flowCopy('FINRA／CFTC 只在發布日後進入歷史模型；Gamma、Momentum cohort 與 LETF 若無完整歷史就明確排除。', 'FINRA/CFTC enter history only after publication date; Gamma, momentum cohorts and LETF are explicitly excluded without complete history.'))}
      </div>
    </article>`;
}

export { mechanicalMethodologyDrawer, renderMechanicalFlow };
