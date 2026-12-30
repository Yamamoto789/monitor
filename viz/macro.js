import { esc, indicatorTitle, num, pct, rows, signedNumber } from './elements.js';
import { calibrationLabel, crossRegimeLabel, directionLabel, macroComponentLabel, macroFrequencyKind, macroFrequencyLabel, metricLabel, pairLabel, riskLevelLabel, statusLabel, } from './labels.js';
import { UI_LANG, flowCopy } from './language.js';
import { crossRegimeState, flowRiskState, flowStateClass, flowUsd } from './flow_metrics.js';
import { MACRO_COPY, methodologyDrawer } from './methodology.js';
import { renderYenCarry } from './yen_carry.js';
import { dashboard } from './state.js';
function macroMetricItems(component = {}) {
    const id = component.id, m = component.metrics || {}, out = [], push = (key, value, format = (v) => num(v, 3)) => {
        if (value !== null && value !== undefined && Number.isFinite(Number(value)))
            out.push(`${metricLabel(id, key)}：${format(value)}`);
    };
    if (id === 'funding_stress') {
        for (const key of ['sofr_iorb', 'effr_iorb', 'tgcr_iorb', 'sofr_tgcr']) {
            const row = m[key] || {};
            if (row.current_bps !== undefined) {
                push(key, row.current_bps, (v) => `${signedNumber(v, 1)} bp`);
                if (key === 'sofr_iorb') {
                    push('10 日均值', row.sma_10_bps, (v) => `${signedNumber(v, 1)} bp`);
                    push('90 日 Z-Score', row.z_90d, (v) => num(v, 2));
                    push('歷史分位', row.historical_percentile, (v) => `${num(v, 0)}%`);
                }
            }
        }
    }
    else if (id === 'reserve_scarcity') {
        push('reserve_level', m.reserve_level?.value, (v) => flowUsd(Number(v) * 1e6));
        push('reserve_to_bank_assets', m.reserve_to_bank_assets?.value, (v) => `${num(v * 100, 2)}%`);
        push('4 週變化', m.reserve_changes_usd_bn?.['4w'], (v) => flowUsd(Number(v) * 1e9));
        push('drawdown_from_52w_peak_pct', m.drawdown_from_52w_peak_pct, (v) => `${signedNumber(v, 2)}%`);
    }
    else if (id === 'fed_liquidity_proxy') {
        push('level_usd_mn', m.level_usd_mn, (v) => flowUsd(Number(v) * 1e6));
        push('13 週變化', m.changes_usd_mn?.['13w'], (v) => flowUsd(Number(v) * 1e6));
        push('rate_of_change_13w_pct', m.rate_of_change_13w_pct, (v) => `${signedNumber(v, 2)}%`);
        push('歷史分位', m.level_percentile, (v) => `${num(v, 0)}%`);
    }
    else if (id === 'volatility_term') {
        push('vix_vix3m', m.vix_vix3m?.value, (v) => num(v, 3));
        push('VIX 比率分位', m.vix_vix3m?.historical_percentile, (v) => `${num(v, 0)}%`);
        push('VX1／VX3', m.vx_curve?.vx1_vx3, (v) => num(v, 3));
        if (m.vx_curve?.state)
            out.push(`${flowCopy('VX 曲線', 'VX curve')}：${statusLabel(m.vx_curve.state)}`);
    }
    else if (id === 'rates_stress') {
        for (const key of ['DGS10', 'DFII10']) {
            push(key, m[key]?.level_pct, (v) => `${num(v, 2)}%`);
            push(`${metricLabel(id, key)} 5D`, m[key]?.changes?.['5d_bps'], (v) => `${signedNumber(v, 1)} bp`);
        }
    }
    else if (id === 'dollar_stress') {
        push('level', m.level);
        push('5 日報酬', m.returns?.['5d'], (v) => pct(v));
        push('realized_volatility_20d', m.realized_volatility_20d, (v) => pct(v));
        push('RV 分位', m.rv20_percentile, (v) => `${num(v, 0)}%`);
    }
    else if (id === 'yen_carry') {
        push('usd_jpy', m.usd_jpy);
        push('jpy_appreciation_5d', m.jpy_appreciation_5d, (v) => pct(v));
        push('usd_jpy_rv20', m.usd_jpy_rv20, (v) => pct(v));
        push('us_jp_2y_differential_pct', m.us_jp_2y_differential_pct, (v) => `${num(v, 2)}%`);
        push('jp10y_change_5d_bps', m.jp10y_change_5d_bps, (v) => `${signedNumber(v, 1)} bp`);
    }
    else if (id === 'inflation_context') {
        push('WTI', m.wti?.level_usd_per_barrel, (v) => `$${num(v, 2)}`);
        push('WTI 5D', m.wti?.change_5d, (v) => pct(v));
        push('10Y breakeven 5D', m.breakeven_10y?.change_5d_bps, (v) => `${signedNumber(v, 1)} bp`);
        push('10Y real 5D', m.real_10y?.change_5d_bps, (v) => `${signedNumber(v, 1)} bp`);
    }
    return out.slice(0, 5);
}
function macroMetricSummary(component = {}) {
    return macroMetricItems(component).join(' · ') || flowCopy('無可用觀測', 'No available observation');
}
function macroWeightTable(macro) {
    const values = Object.entries(macro.component_weighting || {}).map(([id, row]) => ({ id, ...row }));
    return rows(values, [
        {
            label: flowCopy('元件', 'Component'),
            render: (r) => `<strong>${esc(macroComponentLabel(r.id))}</strong>`,
        },
        {
            label: flowCopy('設定權重', 'Configured weight'),
            render: (r) => pct(r.configured_weight, 0),
        },
        {
            label: flowCopy('有效權重', 'Effective weight'),
            render: (r) => pct(r.effective_weight, 0),
        },
        { label: flowCopy('經濟狀態分數', 'Economic state score'), render: (r) => num(r.raw_score, 1) },
        {
            label: flowCopy('新鮮度', 'Freshness'),
            render: (r) => (r.freshness_multiplier === null ? '—' : `${num(r.freshness_multiplier, 1)}x`),
        },
        {
            label: flowCopy('完整度', 'Completeness'),
            render: (r) => (r.completeness_multiplier === null ? '—' : `${num(r.completeness_multiplier, 1)}x`),
        },
        {
            label: flowCopy('來源品質', 'Source quality'),
            render: (r) => (r.source_quality_multiplier === null ? '—' : `${num(r.source_quality_multiplier, 2)}x`),
        },
    ]);
}
function macroCompositeDrawer(macro) {
    const synthetic = {
        id: 'macro_composite',
        methodology: macro.methodology,
        frequency: flowCopy('混合頻率', 'mixed frequency'),
        observation_date: macro.as_of,
        published_at: macro.generated_at,
        source: flowCopy('各元件所列官方／公開來源', 'Official/public sources listed by component'),
        units: ['0-100'],
        freshness: { stale: false },
    }, copy = {
        purpose: [
            '以可用元件的設定權重、時效乘數與有效權重組成獨立 Macro 壓力分數。',
            'Combines available components using configured weights, freshness multipliers and effective weights.',
        ],
        up: [
            '分數上升代表外部宏觀／融資壓力共振增強。',
            'A rising score indicates stronger external macro/funding stress resonance.',
        ],
        down: ['分數下降代表外部壓力緩和。', 'A falling score indicates easing external stress.'],
        noise: [
            '元件頻率不同，單日變化可能由少數高頻元件主導。',
            'Mixed frequencies mean daily moves may be driven by a few higher-frequency components.',
        ],
        cannot: [
            '這不是概率、方向預測，也不併入內部機械風險標題分數。',
            'It is not a probability or direction forecast and is not folded into the internal mechanical headline.',
        ],
    };
    return methodologyDrawer(synthetic, copy);
}
function macroFrequencySummary(components = []) {
    const counts = { intraday: 0, daily: 0, weekly: 0, monthly: 0, mixed: 0, unknown: 0 };
    components.forEach((item) => counts[macroFrequencyKind(item?.frequency)]++);
    const labels = {
        intraday: ['盤中即時', 'intraday real-time'],
        daily: ['日頻', 'daily'],
        weekly: ['週頻', 'weekly'],
        monthly: ['月頻', 'monthly'],
        mixed: ['混合頻率', 'mixed cadence'],
        unknown: ['未標示', 'unlabelled'],
    }, cadence = Object.keys(counts)
        .filter((key) => counts[key])
        .map((key) => `${pairLabel(labels[key])} ${counts[key]}`)
        .join(UI_LANG === 'en' ? ', ' : '、'), timing = counts.intraday
        ? flowCopy(`含 ${counts.intraday} 個盤中即時元件；其餘依各來源原生頻率更新`, `${counts.intraday} intraday real-time; the rest update on their native cadence`)
        : flowCopy('目前無盤中即時元件；依各官方來源原生頻率更新', 'No intraday real-time components; official sources update on their native cadence');
    return `${cadence} · ${timing}`;
}
function macroComponentRows(components) {
    return rows(components, [
        {
            label: flowCopy('元件', 'Component'),
            render: (r) => `<strong>${esc(macroComponentLabel(r.id, r.name))}</strong><span class="leverage-metric-meta">${esc(statusLabel(r.status))} · ${esc(calibrationLabel(r.heuristic_status))}</span>`,
        },
        {
            label: flowCopy('層級／方向', 'Level / direction'),
            render: (r) => `<strong class="${flowStateClass(r.level)}">${esc(riskLevelLabel(r.level))}</strong><span class="leverage-metric-meta">${esc(directionLabel(r.direction))}</span>`,
        },
        {
            label: flowCopy('分數', 'Score'),
            render: (r) => (r.score === null || r.score === undefined ? '—' : `${num(r.score, 1)} / 100`),
        },
        {
            label: flowCopy('觀測日／發布日', 'Observed / Published'),
            render: (r) => `${esc(r.observation_date || '—')}<span class="leverage-metric-meta">${esc(r.published_at || '—')} · ${esc(statusLabel(r.freshness?.status || 'UNAVAILABLE'))}</span>`,
        },
        {
            label: flowCopy('來源／單位', 'Source / units'),
            render: (r) => `${esc(r.source || '—')}<span class="leverage-metric-meta">${esc((r.units || []).join(', ') || '—')} · ${esc(macroFrequencyLabel(r.frequency))}</span>`,
        },
    ]);
}
function macroDetailCards(components) {
    return components
        .filter((item) => item.id !== 'yen_carry')
        .map((item) =>
    /* HTML */ `<article class="card half leverage-story">
          <div class="leverage-story-head">
            <div>
              <h2>${esc(macroComponentLabel(item.id, item.name))}</h2>
              <div class="sub">${esc(pairLabel(MACRO_COPY[item.id]?.purpose) || '—')}</div>
            </div>
            <span
              class="leverage-badge ${item.level === 'LOW' ? 'good' : item.level === 'MEDIUM' ? 'warning' : 'critical'}"
              >${esc(riskLevelLabel(item.level))}</span
            >
          </div>
          <div class="leverage-source-note">
            <strong
              >${item.score === null || item.score === undefined ? '—' : num(item.score, 1) + ' / 100'} ·
              ${esc(directionLabel(item.direction))}</strong
            ><br />${esc(macroMetricSummary(item))}
          </div>
          ${methodologyDrawer(item)}
        </article>`)
        .join('');
}
function regimeMatrix(macro) {
    const flowThreshold = macro.cross_regime_thresholds?.mechanical_high ?? 50;
    const macroThreshold = macro.cross_regime_thresholds?.macro_high ?? 50;
    return [
        ['NORMAL', `Mechanical < ${flowThreshold} · Macro < ${macroThreshold}`],
        ['FLOW FRAGILE', `Mechanical ≥ ${flowThreshold} · Macro < ${macroThreshold}`],
        ['MACRO STRESS', `Mechanical < ${flowThreshold} · Macro ≥ ${macroThreshold}`],
        ['CASCADE RISK', `Mechanical ≥ ${flowThreshold} · Macro ≥ ${macroThreshold}`],
    ]
        .map(([state, note]) => `<div class="state-cell"><strong>${esc(crossRegimeLabel(state))}</strong><span>${esc(note)}</span></div>`)
        .join('');
}
function renderMacroLiquidity(macro = dashboard.macroLiquidity, flow = dashboard.mechanicalFlow) {
    if (!macro)
        return `<div class="empty">${esc(flowCopy('正在載入宏觀流動性與融資壓力…', 'Loading Macro Liquidity & Funding Stress…'))}</div>`;
    const mechanical = flow?.current_mechanical_state?.score ?? null, macroScore = macro.score ?? null, cross = crossRegimeState(mechanical, macroScore), confidence = macro.confidence || {}, components = Object.values(macro.components || {}), componentRows = macroComponentRows(components), detail = macroDetailCards(components), yenDetail = renderYenCarry(macro.components?.yen_carry || {}, flow ?? {}), inflation = macro.inflation_context || {}, matrix = regimeMatrix(macro);
    const overviewDetails = `<article class="card full leverage-story macro-detail-card"><details><summary><span class="macro-collapse-title">${esc(flowCopy('宏觀元件總覽', 'Macro component overview'))}</span><span class="macro-collapse-note">${esc(flowCopy(`${components.length} 個元件`, `${components.length} components`))} · ${esc(macroFrequencySummary(components))}</span></summary><div>${componentRows}</div></details></article>`;
    const compositeDetails = /* HTML */ `<article class="card full leverage-story macro-detail-card">
    <details>
      <summary>
        <span class="macro-collapse-title"
          >${esc(flowCopy('Macro 綜合分數 · 有效權重與信心度', 'Macro composite · effective weights and confidence'))}</span
        ><span class="macro-collapse-note"
          >${num(macroScore, 1)} / 100 ·
          ${esc(flowCopy('展開查看設定權重、新鮮度、完整度與來源品質', 'Expand for configured weights, freshness, completeness and source quality'))}</span
        >
      </summary>
      <div>
        <p class="sub">
          ${esc(flowCopy('無可用資料從分母排除；過期、不完整或來源品質較低只降低有效權重，不改寫經濟狀態分數。', 'Unavailable components are excluded; stale, incomplete or lower-quality inputs reduce effective weight without rewriting economic state scores.'))}
        </p>
        <div class="weight-table">${macroWeightTable(macro)}</div>
        ${macroCompositeDrawer(macro)}
      </div>
    </details>
  </article>`;
    return /* HTML */ `<div class="section-kicker">
      ${esc(flowCopy('宏觀流動性與融資壓力', 'Macro Liquidity & Funding Stress'))} ·
      ${esc(macro.as_of || '—')}
    </div>
    <article class="flow-hero">
      <div class="flow-hero-head">
        <div>
          <h2>
            ${esc(flowCopy('外部宏觀壓力與內部機械流是否共振？', 'Are external macro stress and internal mechanical flow resonating?'))}
          </h2>
          <p class="sub">
            ${esc(flowCopy('宏觀壓力與內部機械性風險獨立計分；二維狀態矩陣不是漲跌概率。', 'Macro Stress and Internal Mechanical Risk are scored independently; the 2D state matrix is not a direction probability.'))}
          </p>
        </div>
        <div>
          <div class="flow-score ${flowStateClass(macro.level)}">
            ${num(macroScore, 1)}<small>/ 100</small>
          </div>
          <span
            class="leverage-badge ${cross === 'NORMAL' ? 'good' : cross === 'FLOW FRAGILE' || cross === 'MACRO STRESS' ? 'warning' : 'critical'}"
            >${esc(crossRegimeLabel(cross))}</span
          >
        </div>
      </div>
      <div class="flow-module-grid">
        <div class="flow-module">
          <span>${esc(flowCopy('當前機械性風險', 'Current Mechanical Risk'))}</span
          ><strong>${esc(riskLevelLabel(flowRiskState(mechanical)))}</strong
          ><em>${num(mechanical, 1)} / 100</em>
        </div>
        <div class="flow-module">
          <span>${esc(flowCopy('宏觀壓力', 'Macro Stress'))}</span
          ><strong>${esc(riskLevelLabel(macro.level))}</strong><em>${num(macroScore, 1)} / 100</em>
        </div>
        <div class="flow-module">
          <span>${esc(flowCopy('機械流 × 宏觀交叉狀態', 'Mechanical × Macro Cross-Regime'))}</span
          ><strong>${esc(crossRegimeLabel(cross))}</strong
          ><em>${esc(flowCopy('二維狀態矩陣', '2D state matrix'))}</em>
        </div>
        <div class="flow-module">
          <span>${esc(flowCopy('資料覆蓋率', 'Data Coverage'))}</span
          ><strong>${num(confidence.data_coverage, 0)}%</strong
          ><em>${esc(flowCopy('資料不可用不等於中性', 'Unavailable ≠ neutral'))}</em>
        </div>
        <div class="flow-module">
          <span>${esc(flowCopy('整體信心度', 'Overall Confidence'))}</span
          ><strong>${num(confidence.overall_confidence, 0)}%</strong
          ><em>${esc(calibrationLabel(confidence.model_validation))}</em>
        </div>
      </div>
      <p class="flow-resonance">
        <strong>${esc(flowCopy('分數口徑：', 'Score semantics: '))}</strong
        >${esc(flowCopy('啟發式、尚未校準、不是概率。參考線只供情境理解，不是單獨買賣觸發器。', 'Heuristic, uncalibrated and not a probability. Reference lines are contextual, not standalone trading triggers.'))}
      </p>
      <div class="state-matrix">${matrix}</div>
    </article>
    ${detail}${yenDetail}
    <article class="card full leverage-story">
      <h2>${esc(macroComponentLabel('inflation_context', inflation.name))}</h2>
      <p class="sub">${esc(pairLabel(MACRO_COPY.inflation_context.purpose))}</p>
      <div class="leverage-source-note">${esc(macroMetricSummary(inflation))}</div>
      ${methodologyDrawer(inflation)}
    </article>
    ${overviewDetails}${compositeDetails}`;
}
function dataDiagnosticsPanel(macro = {}) {
    if (!macro)
        return '';
    const diagnostics = macro.data_diagnostics || {};
    const providers = Object.entries(diagnostics.providers || {}).map(([id, row]) => ({ id, ...row }));
    for (const row of dashboard.leverageHealth?.provider_diagnostics || [])
        providers.push({ id: `letf_${row.provider_type}`, ...row });
    const providerTable = rows(providers, [
        {
            label: flowCopy('提供者', 'Provider'),
            key: 'id',
            help: flowCopy('每個上游資料源獨立顯示；單一失敗不會覆蓋其他元件。', 'Each upstream source is reported independently; one failure does not overwrite other components.'),
        },
        {
            label: flowCopy('狀態', 'Status'),
            render: (r) => `<strong>${esc(statusLabel(r.status || 'UNAVAILABLE'))}</strong>`,
        },
        { label: flowCopy('熔斷狀態', 'Circuit state'), render: (r) => esc(r.circuit_state || '—') },
        {
            label: flowCopy('觀測數', 'Observations'),
            render: (r) => num(r.observations ?? r.available_series ?? 0, 0),
        },
        { label: flowCopy('最後失敗', 'Last failure'), render: (r) => esc(r.last_failure || '—') },
        { label: flowCopy('最後成功', 'Last success'), render: (r) => esc(r.last_success || '—') },
        { label: flowCopy('重試時間', 'Retry at'), render: (r) => esc(r.retry_at || '—') },
        {
            label: flowCopy('最新觀測', 'Latest observation'),
            render: (r) => esc(r.latest_observation || r.observation_date || '—'),
        },
        { label: 'Available At', render: (r) => esc(r.available_at || '—') },
        { label: flowCopy('最後錯誤', 'Last fetch error'), render: (r) => esc(r.last_fetch_error || '—') },
        {
            label: flowCopy('理由／錯誤', 'Reason / error'),
            render: (r) => esc(r.reason || Object.values(r.errors || {}).join('; ') || '—'),
        },
    ]);
    const components = Object.entries(diagnostics.components || {}).map(([id, row]) => ({ id, ...row }));
    const componentTable = rows(components, [
        {
            label: flowCopy('元件', 'Component'),
            render: (r) => `<strong>${esc(macroComponentLabel(r.id, r.id))}</strong>`,
        },
        { label: flowCopy('狀態', 'Status'), render: (r) => esc(statusLabel(r.availability || r.status)) },
        {
            label: flowCopy('原始分數', 'Raw score'),
            render: (r) => (r.raw_score === null || r.raw_score === undefined ? '—' : num(r.raw_score, 1)),
        },
        {
            label: flowCopy('方向', 'Direction'),
            render: (r) => esc(directionLabel(r.direction || 'UNAVAILABLE')),
        },
        {
            label: flowCopy('完整度', 'Completeness'),
            render: (r) => r.completeness === null || r.completeness === undefined ? '—' : `${num(r.completeness, 0)}%`,
        },
        {
            label: flowCopy('新鮮度', 'Freshness'),
            render: (r) => r.freshness?.score === null || r.freshness?.score === undefined
                ? esc(statusLabel('UNAVAILABLE'))
                : `${num(r.freshness.score, 0)}% · ${esc(statusLabel(r.freshness.status))}`,
        },
        {
            label: flowCopy('原始權重', 'Base weight'),
            render: (r) => (r.base_weight === null || r.base_weight === undefined ? '—' : num(r.base_weight, 3)),
        },
        {
            label: flowCopy('有效權重', 'Effective weight'),
            render: (r) => r.effective_weight === null || r.effective_weight === undefined ? '—' : num(r.effective_weight, 3),
        },
        {
            label: flowCopy('來源品質', 'Source quality'),
            render: (r) => r.source_quality === null || r.source_quality === undefined ? '—' : `${num(r.source_quality, 0)}%`,
        },
        {
            label: flowCopy('輸入數', 'Available inputs'),
            render: (r) => `${num(r.input_counts?.available, 0)} / ${num(r.input_counts?.expected, 0)}`,
        },
        {
            label: flowCopy('缺失輸入', 'Missing inputs'),
            render: (r) => esc((r.missing_inputs || []).join(', ') || '—'),
        },
        {
            label: flowCopy('過期輸入', 'Stale inputs'),
            render: (r) => esc((r.stale_inputs || []).join(', ') || '—'),
        },
        {
            label: flowCopy('觀測日期', 'Observation date'),
            render: (r) => esc(r.observation_date || r.latest_observation || '—'),
        },
        { label: 'Published At', render: (r) => esc(r.published_at || '—') },
        { label: 'Available At', render: (r) => esc(r.available_at || '—') },
        {
            label: flowCopy('發布品質', 'Publication quality'),
            render: (r) => esc(r.publication_quality || 'UNKNOWN'),
        },
        { label: 'Provider', render: (r) => esc(r.provider || '—') },
        { label: flowCopy('最後成功', 'Last success'), render: (r) => esc(r.last_success || '—') },
        {
            label: flowCopy('最後錯誤', 'Last error'),
            render: (r) => esc(r.last_error || r.last_fetch_error || '—'),
        },
        { label: flowCopy('校準', 'Calibration'), render: (r) => esc(calibrationLabel(r.calibration)) },
    ]);
    return /* HTML */ `<article class="card full leverage-story" data-render-owner="macro">
    <div class="leverage-story-head">
      <div>
        <h2>
          ${indicatorTitle(flowCopy('資料診斷', 'Data Diagnostics'), flowCopy('將可用性、完整度、新鮮度、來源品質與模型校準分開；缺失資料不會被填成 0。', 'Separates availability, completeness, freshness, source quality and calibration; missing data are never filled with zero.'))}
        </h2>
        <p class="sub">
          ${esc(flowCopy('提供者健康、輸入缺口與過期資料', 'Provider health, missing inputs and stale data'))}
        </p>
      </div>
    </div>
    <h2>${esc(flowCopy('提供者健康', 'Provider health'))}</h2>
    ${providerTable}
    <h2 style="margin-top:18px">${esc(flowCopy('元件診斷', 'Component diagnostics'))}</h2>
    ${componentTable}
  </article>`;
}
export { dataDiagnosticsPanel, renderMacroLiquidity };
