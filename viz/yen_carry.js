import { MACRO_COPY, formulaBoxes, methodologyDrawer } from './methodology.js';
import { esc, num, pct, rows, signedNumber } from './elements.js';
import { flowCopy } from './language.js';
import { directionLabel, formulaTitle, pairLabel, riskLevelLabel, statusLabel } from './labels.js';
import { flowGamma, flowPctLabel, flowStateClass, flowUsd } from './flow_metrics.js';
import { dashboard } from './state.js';
function yenPartForDrawer(part = {}, yen = {}) {
    const observations = [part.observation, ...(part.observations || [])].filter(Boolean), latest = observations.find(Boolean) || {};
    return {
        ...part,
        observation_date: latest.observation_date || yen.observation_date,
        published_at: latest.published_at || yen.published_at,
        frequency: latest.frequency || yen.frequency,
        source: latest.source || yen.source,
        publication_quality: latest.publication_quality || latest.metadata?.publication_quality || yen.publication_quality,
        units: latest.units ? [latest.units] : yen.units || [],
        freshness: part.freshness || {
            status: latest.freshness_status || (latest.stale ? 'STALE' : yen.freshness?.status),
            score: latest.freshness_score ?? yen.freshness?.score,
            stale: latest.stale ?? yen.freshness?.stale,
        },
    };
}
function yenPartCopy(id) {
    const copy = {
        fx: {
            purpose: [
                '日圓匯率壓力：同時衡量 1／5／20 日日圓升值速度、幅度、持續性、歷史極端度與 USDJPY RV20。',
                'JPY FX stress combines 1/5/20-day appreciation speed, magnitude, persistence, extremeness and USDJPY RV20.',
            ],
            up: [
                '升值越快、越持續且波動越高，壓力越高。',
                'Faster, more persistent appreciation and higher volatility raise stress.',
            ],
            down: [
                '日圓走弱或速度與波動降低時壓力緩和。',
                'JPY weakness or lower speed and volatility reduce stress.',
            ],
            noise: ['單次日圓升值可能是正常宏觀重定價。', 'A single JPY rise can be normal macro repricing.'],
            cannot: ['日圓升值本身不等於完整套息平倉。', 'JPY appreciation alone is not a full carry unwind.'],
        },
        funding: {
            purpose: [
                '日圓融資壓力：由美日 2 年利差收斂、TONAR 衝擊及日本短率情境衝擊組成。',
                'JPY funding stress combines US-Japan 2Y compression, TONAR shocks and Japan short-rate context shocks.',
            ],
            up: [
                '利差快速收斂或日本短端融資利率上升會提高套息經濟壓力。',
                'Fast spread compression or rising Japan short-end rates raises carry-economics pressure.',
            ],
            down: [
                '利差擴大或短端壓力緩和通常改善傳統套息經濟。',
                'A wider spread or easing short-end pressure generally improves carry economics.',
            ],
            noise: [
                '利率變化不能直接映射為股票買賣。',
                'Rate changes do not map directly to equity buying or selling.',
            ],
            cannot: [
                '缺少 JP2Y 或可靠 TONAR 時，不會用 JP10Y 假裝短端融資成本。',
                'JP10Y is never used to fabricate short-end funding cost when JP2Y or reliable TONAR is missing.',
            ],
        },
        duration: {
            purpose: [
                '全球久期壓力：分開美國公債與日本公債，以久期標準化殖利率衝擊。',
                'Global duration stress separates UST and JGB and duration-normalizes yield shocks.',
            ],
            up: [
                '殖利率上升對長久期部位造成較大負價格衝擊時，壓力上升。',
                'Stress rises when yield increases create larger negative shocks for long-duration positions.',
            ],
            down: [
                '殖利率衝擊緩和或價格衝擊轉正時，壓力下降。',
                'Stress falls when yield shocks ease or price shocks turn positive.',
            ],
            noise: [
                '設定久期是文件化代理，不是歷史逐日債券久期。',
                'Configured duration is a documented proxy, not daily historical bond duration.',
            ],
            cannot: [
                'DV01 不能證明會發生等額強制賣盤。',
                'DV01 cannot prove an equal amount of forced selling will occur.',
            ],
        },
        volatility: {
            purpose: [
                '波動率壓力：使用 USDJPY 20 日實現波動率的歷史極端度與持續性。',
                'Volatility stress uses USDJPY 20-day realized-volatility extremeness and persistence.',
            ],
            up: [
                'USDJPY 波動率升高且持續時，套息去槓桿放大風險上升。',
                'Persistent higher USDJPY volatility raises carry-deleveraging amplification risk.',
            ],
            down: ['波動率回落時放大壓力降低。', 'Amplification pressure eases when volatility falls.'],
            noise: ['高波動不等於已發生清算。', 'High volatility does not prove liquidation occurred.'],
            cannot: [
                '波動率是放大輸入，不是方向預測。',
                'Volatility is an amplification input, not a direction forecast.',
            ],
        },
        resonance: {
            purpose: [
                '套息平倉共振：只在 FX、融資、久期與波動子壓力同時存在時提高共振讀數。',
                'Carry-unwind resonance rises only when FX, funding, duration and volatility stresses coincide.',
            ],
            up: [
                '多個壓力通道同時升高時共振分數上升。',
                'The score rises when multiple stress channels are elevated together.',
            ],
            down: ['任一核心通道緩和都會降低交互項。', 'Easing in a core channel reduces interaction terms.'],
            noise: ['共同宏觀消息可造成短暫同步。', 'A common macro shock can create temporary co-movement.'],
            cannot: [
                '共振分數不是概率，也不是必然清算預測。',
                'Resonance is not a probability or deterministic liquidation forecast.',
            ],
        },
    };
    return copy[id] || MACRO_COPY.yen_carry;
}
function yenStressMetricTable(part, type) {
    const metrics = part.metrics || {}, items = Object.entries(metrics).filter(([key, value]) => value && typeof value === 'object' && key !== 'short_end_context');
    return rows(items.map(([key, value]) => ({ key, ...value })), [
        {
            label: flowCopy('週期／指標', 'Horizon / metric'),
            render: (r) => `<strong>${esc(r.key.replace('jpy_appreciation_', '').replace('spread_change_', '').replace('_pct', '').replace('usd_jpy_rv20', 'RV20').toUpperCase())}</strong>`,
        },
        {
            label: type === 'funding'
                ? flowCopy('利差變化', 'Spread change')
                : flowCopy('日圓升值／RV', 'JPY appreciation / RV'),
            render: (r) => r.value === null || r.value === undefined
                ? '—'
                : type === 'funding'
                    ? `${signedNumber(r.value, 3)}%`
                    : pct(r.value),
        },
        { label: 'Z-Score', render: (r) => num(r.z_score, 2) },
        {
            label: flowCopy('歷史分位', 'Historical percentile'),
            render: (r) => flowPctLabel(r.historical_percentile),
        },
        { label: flowCopy('持續性', 'Persistence'), render: (r) => flowPctLabel(r.persistence) },
        { label: flowCopy('方向', 'Direction'), render: (r) => esc(directionLabel(r.direction)) },
        { label: flowCopy('壓力分數', 'Stress score'), render: (r) => `${num(r.score, 1)} / 100` },
    ]);
}
function yenDurationTable(market = {}) {
    return rows(market.instruments || [], [
        {
            label: flowCopy('到期', 'Maturity'),
            render: (r) => `<strong>${esc(r.id)}</strong><span class="leverage-metric-meta">${esc(statusLabel(r.status))}</span>`,
        },
        {
            label: flowCopy('當前殖利率', 'Current yield'),
            render: (r) => (r.current_yield_pct === null ? '—' : `${num(r.current_yield_pct, 3)}%`),
        },
        { label: flowCopy('修正久期', 'Modified duration'), render: (r) => num(r.modified_duration, 1) },
        {
            label: flowCopy('標準化 DV01', 'Standardized DV01'),
            render: (r) => flowUsd(r.standardized_dv01_usd_per_bp) + '/bp',
        },
        { label: '1D', render: (r) => yenDurationShockCell(r.shocks?.['1d']) },
        { label: '5D', render: (r) => yenDurationShockCell(r.shocks?.['5d']) },
        { label: '20D', render: (r) => yenDurationShockCell(r.shocks?.['20d']) },
        {
            label: flowCopy('壓力分數', 'Stress score'),
            render: (r) => (r.score === null ? '—' : `${num(r.score, 1)} / 100`),
        },
    ]);
}
function yenDurationShockCell(shock) {
    if (!shock)
        return '—';
    return `${signedNumber(shock.yield_change_bp, 1)} bp<span class="leverage-metric-meta">${flowUsd(shock.standardized_pnl_usd)} · ${signedNumber(shock.percentage_duration_shock_pct, 2)}% · Z ${num(shock.z_score, 2)} · pctl ${num(shock.loss_percentile, 0)}</span>`;
}
function yenDurationCard(market = {}, kind = 'ust', duration = {}, yen = {}) {
    const labels = kind === 'ust'
        ? [
            flowCopy('美國公債久期壓力', 'UST Duration Stress'),
            flowCopy('FRED 美國公債 2Y／5Y／10Y／30Y 殖利率', 'FRED UST 2Y/5Y/10Y/30Y yields'),
        ]
        : [
            flowCopy('日本公債久期壓力', 'JGB Duration Stress'),
            flowCopy('需可靠時點化日本公債供應商；未設定時顯示無可用資料', 'Requires a reliable point-in-time JGB provider; unavailable when unconfigured'),
        ];
    const synthetic = yenPartForDrawer({
        ...duration,
        status: market.status,
        score: market.score,
        level: market.level,
        observation: (market.instruments || []).map((x) => x.observation).find(Boolean),
    }, yen);
    return /* HTML */ `<article class="card full leverage-story">
    <div class="leverage-story-head">
      <div>
        <h2>${esc(labels[0])}</h2>
        <p class="sub">${esc(labels[1])}</p>
      </div>
      <span
        class="leverage-badge ${market.level === 'LOW' ? 'good' : market.level === 'MEDIUM' ? 'warning' : 'critical'}"
        >${esc(riskLevelLabel(market.level))} · ${market.score === null ? '—' : num(market.score, 1)}</span
      >
    </div>
    ${yenDurationTable(market)}
    <div class="leverage-source-note">
      <strong
        >${esc(flowCopy('每 1 億美元假設部位的標準化久期損益', 'Standardized duration P&L per hypothetical $100m position'))}</strong
      ><br />${esc(flowCopy('不是「基金實際虧損」；負數代表假設多頭久期部位的價格衝擊。', 'Not an actual fund loss; negative values are price shocks for a hypothetical long-duration position.'))}
    </div>
    ${methodologyDrawer(synthetic, yenPartCopy('duration'))}
  </article>`;
}
function yenCrossAssetState(yen = {}, flow = {}) {
    const threshold = Number(yen.cross_asset_resonance_threshold ?? 50), values = [
        yen.score,
        flow?.cta?.sell_pressure_score,
        flowGamma(dashboard.options?.exposure || {}).score,
        flow?.leveraged_etf?.current_day_estimated_rebalance?.historical_percentile,
        flow?.liquidity?.score,
    ].filter((value) => value !== null && value !== undefined && Number.isFinite(Number(value))), high = values.filter((value) => Number(value) >= threshold).length;
    return !values.length ? 'UNAVAILABLE' : high >= 4 ? 'HIGH' : high >= 2 ? 'MEDIUM' : 'LOW';
}
function renderYenCarry(yen = {}, flow = {}) {
    const fx = yen.fx || {}, funding = yen.funding || {}, duration = yen.duration || {}, volatility = yen.volatility || {}, resonance = yen.resonance || {}, cross = duration.cross_market || {}, portfolio = yen.portfolio_mode || {}, fxTable = yenStressMetricTable(fx, 'fx'), fundingTable = yenStressMetricTable(funding, 'funding'), volatilityTable = yenStressMetricTable(volatility, 'volatility'), crossAsset = yenCrossAssetState(yen, flow), subCards = [
        ['fx', flowCopy('日圓匯率壓力', 'JPY FX Carry Stress'), fx, fxTable],
        ['funding', flowCopy('日圓融資壓力', 'JPY Funding Stress'), funding, fundingTable],
        ['volatility', flowCopy('波動率壓力', 'Volatility Stress'), volatility, volatilityTable],
        [
            'resonance',
            flowCopy('套息平倉共振', 'Carry-Unwind Resonance'),
            resonance,
            /* HTML */ `<div class="flow-module-grid">
          ${Object.entries(resonance.interactions || {})
                .map(([key, value]) => `<div class="flow-module"><span>${esc(formulaTitle(key === 'fx_duration' ? 'fx_duration_resonance' : key === 'fx_funding' ? 'fx_funding_resonance' : key === 'fx_volatility' ? 'fx_volatility_resonance' : 'full_resonance'))}</span><strong>${value === null ? '—' : num(value, 1)}</strong><em>${esc(flowCopy('非概率', 'not a probability'))}</em></div>`)
                .join('')}
        </div>`,
        ],
    ]
        .map(([id, title, part, body]) => {
        const synthetic = yenPartForDrawer(part, yen);
        return /* HTML */ `<article class="card ${id === 'resonance' ? 'full' : 'half'} leverage-story">
          <div class="leverage-story-head">
            <div>
              <h2>${esc(title)}</h2>
              <p class="sub">${esc(pairLabel(yenPartCopy(id).purpose))}</p>
            </div>
            <span
              class="leverage-badge ${part.level === 'LOW' ? 'good' : part.level === 'MEDIUM' ? 'warning' : 'critical'}"
              >${esc(riskLevelLabel(part.level))} · ${part.score === null ? '—' : num(part.score, 1)}</span
            >
          </div>
          ${body}
          <div class="leverage-source-note">
            ${esc(flowCopy('資料完整度', 'Completeness'))} ${pct(part.component_completeness, 0)} ·
            ${esc(flowCopy('資料新鮮度', 'Data Freshness'))} ${pct(part.data_freshness, 0)}
          </div>
          ${methodologyDrawer(synthetic, yenPartCopy(id))}
        </article>`;
    })
        .join('');
    const topSynthetic = { ...yen, methodology: yen.methodology };
    return /* HTML */ `<article class="card full leverage-story">
      <div class="leverage-story-head">
        <div>
          <div class="section-kicker">
            ${esc(flowCopy('宏觀放大器／跨資產去槓桿風險', 'Macro Amplifier / Cross-Asset Deleveraging Risk'))}
          </div>
          <h2>${esc(flowCopy('日圓套息去槓桿壓力', 'Yen Carry Deleveraging Stress'))}</h2>
          <p class="sub">
            ${esc(flowCopy('匯率、短端融資、久期與共振獨立計分；不屬於 CTA／Dealer／LETF 直接機械流。', 'FX, short-end funding, duration and resonance are scored separately; this is not direct CTA/dealer/LETF mechanical flow.'))}
          </p>
        </div>
        <div>
          <div class="flow-score ${flowStateClass(yen.level)}">${num(yen.score, 1)}<small>/ 100</small></div>
          <span
            class="leverage-badge ${yen.level === 'LOW' ? 'good' : yen.level === 'MEDIUM' ? 'warning' : 'critical'}"
            >${esc(riskLevelLabel(yen.level))}</span
          >
        </div>
      </div>
      <div class="flow-module-grid">
        <div class="flow-module">
          <span>${esc(flowCopy('日圓匯率壓力', 'JPY FX Carry Stress'))}</span
          ><strong>${num(fx.score, 1)}</strong><em>${esc(riskLevelLabel(fx.level))}</em>
        </div>
        <div class="flow-module">
          <span>${esc(flowCopy('日圓融資壓力', 'JPY Funding Stress'))}</span
          ><strong>${num(funding.score, 1)}</strong><em>${esc(statusLabel(funding.status))}</em>
        </div>
        <div class="flow-module">
          <span>${esc(flowCopy('全球久期壓力', 'Global Duration Stress'))}</span
          ><strong>${num(duration.score, 1)}</strong><em>${esc(statusLabel(duration.status))}</em>
        </div>
        <div class="flow-module">
          <span>${esc(flowCopy('波動率壓力', 'Volatility Stress'))}</span
          ><strong>${num(volatility.score, 1)}</strong><em>${esc(statusLabel(volatility.status))}</em>
        </div>
        <div class="flow-module">
          <span>${esc(flowCopy('套息平倉共振', 'Carry-Unwind Resonance'))}</span
          ><strong>${num(resonance.score, 1)}</strong><em>${esc(riskLevelLabel(resonance.level))}</em>
        </div>
        <div class="flow-module">
          <span>${esc(flowCopy('跨資產去槓桿共振', 'Cross-Asset Deleveraging Resonance'))}</span
          ><strong>${esc(riskLevelLabel(crossAsset))}</strong
          ><em
            >${esc(flowCopy('條件式放大狀態，非 SPX 必跌預測', 'conditional amplification, not an SPX forecast'))}</em
          >
        </div>
      </div>
      <div class="leverage-source-note">
        <strong
          >${esc(flowCopy('啟發式權重，尚未經完整歷史校準', 'Heuristic weights; not fully historically calibrated'))}</strong
        ><br />${esc(flowCopy('狀態與信心度分開：資料過期降低有效權重，不會把經濟壓力分數打折。', 'State and confidence are separate: stale data lower effective weight, not the economic stress score.'))}
      </div>
      ${methodologyDrawer(topSynthetic, MACRO_COPY.yen_carry)}
    </article>
    ${subCards}${yenDurationCard(duration.ust || {}, 'ust', duration, yen)}${yenDurationCard(duration.jgb || {}, 'jgb', duration, yen)}
    <article class="card half leverage-story">
      <h2>${esc(flowCopy('跨市場久期錯位', 'Cross-Market Duration Dislocation'))}</h2>
      <p class="sub">
        ${esc(flowCopy('DV01 中性比較使用標準化曝險，預設不假設多空方向。', 'DV01-neutral comparison uses normalized exposure and assumes no long/short direction by default.'))}
      </p>
      <div class="flow-module-grid">
        <div class="flow-module"><span>UST</span><strong>${num(cross.ust_duration_stress, 1)}</strong></div>
        <div class="flow-module"><span>JGB</span><strong>${num(cross.jgb_duration_stress, 1)}</strong></div>
        <div class="flow-module">
          <span>${esc(flowCopy('相對久期衝擊', 'Relative duration shock'))}</span
          ><strong>${num(cross.relative_duration_shock, 1)}</strong>
        </div>
      </div>
      <details class="leverage-method">
        <summary>${esc(flowCopy('來源、公式與限制', 'Sources, formulas & limitations'))}</summary>
        <div>
          ${esc(flowCopy('只顯示 UST 與 JGB 久期壓力差異；未設定部位方向時不計算假想組合損益。', 'Shows UST/JGB stress dislocation only; no portfolio P&L is calculated without a configured direction.'))}
        </div>
      </details>
    </article>
    <article class="card half leverage-story">
      <h2>${esc(flowCopy('真實組合選用模式', 'Optional Real-Portfolio Mode'))}</h2>
      <p class="sub">
        ${esc(portfolio.active ? flowCopy('只使用使用者明確提供的部位、DV01、NAV、槓桿、幣別與避險比率。', 'Uses only explicit user-supplied position, DV01, NAV, leverage, currency and hedge ratio.') : flowCopy('未啟用：需要使用者明確輸入；系統不推定對沖基金 AUM 或部位。', 'Inactive until explicit user input; hedge-fund AUM or positions are never inferred.'))}
      </p>
      <details class="leverage-method">
        <summary>${esc(flowCopy('來源、公式與限制', 'Sources, formulas & limitations'))}</summary>
        <div>
          <code class="formula-expression"
            >EstimatedDurationPnL = -DV01 × Δy_bp; DurationLossToNAV = EstimatedDurationPnL / NAV</code
          ><code class="formula-expression">FXPnLProxy = ForeignAssetExposure × FXReturn</code>
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <h2>${esc(flowCopy('傳導鏈與重要限制', 'Transmission Chain & Critical Limitation'))}</h2>
      <p>
        ${esc(flowCopy('日圓升值 → 借日圓的負債相對變貴 → 套息交易損益惡化。利率上升 → 長久期資產價格下降 → DV01 損失增加 → 保證金／抵押品壓力可能上升。若日圓升值、久期損失與波動上升同時發生，跨資產去槓桿風險上升；不代表必然清算。', 'JPY appreciation makes JPY liabilities relatively dearer and hurts carry P&L. Higher rates lower long-duration asset prices, increasing DV01 losses and potentially margin/collateral pressure. Simultaneous JPY appreciation, duration loss and volatility increase raise cross-asset deleveraging risk but do not imply deterministic liquidation.'))}
      </p>
      <div class="leverage-source-note">
        <strong
          >${esc(flowCopy('DV01 衡量殖利率每變動 1 個基點時，債券部位價值約改變多少。它是部位對利率變動的敏感度，不代表市場一定會出現等額買賣。', 'DV01 measures approximate position-value change per 1bp yield move. It is sensitivity, not proof of equal market buying or selling.'))}</strong
        >
      </div>
      <details class="leverage-method">
        <summary>${esc(flowCopy('來源、公式與限制', 'Sources, formulas & limitations'))}</summary>
        <div>${formulaBoxes(yen.methodology || {})}</div>
      </details>
    </article>`;
}
export { renderYenCarry };
