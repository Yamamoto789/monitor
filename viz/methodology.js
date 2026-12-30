import { calibrationLabel, formulaTitle, macroFrequencyLabel, metricLabel, pairLabel, statusLabel, } from './labels.js';
import { esc, indicatorTitle } from './elements.js';
import { UI_LANG, flowCopy } from './language.js';
const MACRO_COPY = {
    funding_stress: {
        purpose: [
            '衡量隔夜有擔保與無擔保融資利率相對政策利率的壓力。',
            'Measures overnight secured and unsecured funding rates relative to administered rates.',
        ],
        up: [
            '利差上升且持續，代表隔夜融資條件相對收緊。',
            'A persistent rise indicates tighter relative overnight funding conditions.',
        ],
        down: ['利差回落代表相對壓力緩和。', 'A decline indicates easing relative pressure.'],
        noise: [
            '月底、季底或年末的單日跳升可能是資產負債表技術性雜訊。',
            'Month-, quarter- or year-end jumps may be balance-sheet technical noise.',
        ],
        cannot: [
            '不能單獨證明股市會下跌，也不是已驗證危機門檻。',
            'It cannot by itself prove equities will fall or establish a validated crisis threshold.',
        ],
    },
    reserve_scarcity: {
        purpose: [
            '以銀行準備金水位及其相對銀行資產的比例衡量準備金稀缺度。',
            'Uses reserve levels and reserves relative to bank assets to measure scarcity.',
        ],
        up: [
            '分數上升表示準備金水位或比例偏低、稀缺壓力增加。',
            'A rising score means reserve levels or ratios are lower and scarcity stress is increasing.',
        ],
        down: ['分數下降表示準備金緩衝相對改善。', 'A falling score indicates an improving reserve buffer.'],
        noise: [
            '週資料與發布落差可能使短期市場變化先於指標。',
            'Weekly frequency and release lag can leave the metric behind fast market moves.',
        ],
        cannot: [
            '不能直接代表特定銀行的準備金分布或即時美元融資狀況。',
            'It cannot show individual-bank reserve distribution or real-time dollar funding conditions.',
        ],
    },
    fed_liquidity_proxy: {
        purpose: [
            '把聯準會資產、TGA 與 RRP 依一致單位組成透明的資產負債表代理。',
            'Combines Fed assets, TGA and RRP in consistent units as a transparent balance-sheet proxy.',
        ],
        up: [
            '代理水位增加通常降低本模型的流動性壓力。',
            'An increase generally lowers this model’s liquidity stress.',
        ],
        down: ['代理收縮會提高壓力分數。', 'A contraction raises the stress score.'],
        noise: [
            'TGA 與 RRP 的短期調度可能造成不等同風險資產流向的變化。',
            'Short-term TGA and RRP operations may move the proxy without matching risky-asset flows.',
        ],
        cannot: [
            '這不是聯準會官方或「真實淨流動性」，也不證明因果。',
            'This is not an official or “true net liquidity” measure and does not prove causality.',
        ],
    },
    volatility_term: {
        purpose: [
            '分開觀察 SPX implied-vol 指數期限比與實際標準月 VX 期貨曲線。',
            'Separately observes the SPX implied-vol index ratio and actual standard-month VX futures.',
        ],
        up: [
            'VIX／VIX3M 或 VX1／VX3 上升，表示近端波動壓力相對增強。',
            'A rising VIX/VIX3M or VX1/VX3 indicates stronger front-end volatility pressure.',
        ],
        down: ['比率下降通常表示期限結構壓力緩和。', 'A falling ratio generally indicates easing term pressure.'],
        noise: [
            '事件日前的近端 IV 可短暫上升，且 VIX／VIX3M 不等於實際 VX backwardation。',
            'Event-related front-end IV can rise temporarily, and VIX/VIX3M is not actual VX backwardation.',
        ],
        cannot: ['曲線倒掛不是保證見底或抄底訊號。', 'Inversion is not a guaranteed bottom or buy signal.'],
    },
    rates_stress: {
        purpose: [
            '衡量名目與實質殖利率的 5 日衝擊，並拆解實質利率與通膨預期驅動。',
            'Measures 5-day nominal and real-yield shocks and decomposes real-rate versus breakeven drivers.',
        ],
        up: ['殖利率向上衝擊且歷史分位高，壓力分數上升。', 'A high-percentile upward yield shock raises stress.'],
        down: [
            '殖利率下降按較低權重計入，通常代表壓力緩和。',
            'Falling yields enter at reduced weight and generally indicate easing stress.',
        ],
        noise: [
            '避險買盤也會壓低殖利率，單一方向不等於股市訊號。',
            'Flight-to-quality demand can lower yields, so direction alone is not an equity signal.',
        ],
        cannot: [
            '10 年殖利率特定水位只是參考，不是股災觸發器。',
            'A particular 10Y yield level is contextual, not a crash trigger.',
        ],
    },
    dollar_stress: {
        purpose: [
            '用廣義美元 5 日升值速度與 20 日 RV 組成美元壓力代理。',
            'Combines broad-dollar 5-day appreciation and 20-day realized volatility.',
        ],
        up: [
            '美元快速升值或波動升高會推升壓力。',
            'Rapid dollar appreciation or higher volatility raises stress.',
        ],
        down: [
            '美元回落且波動下降表示壓力緩和。',
            'A weaker dollar with lower volatility indicates easing stress.',
        ],
        noise: [
            '價格指數可能受到利差與避險需求影響，未必是融資短缺。',
            'The price index can reflect rate differentials and safe-haven demand rather than funding shortage.',
        ],
        cannot: [
            '它不是實際跨境美元融資流或 basis。',
            'It is not observed cross-border dollar funding flow or basis.',
        ],
    },
    yen_carry: {
        purpose: [
            '分開日圓匯率、日圓短端融資、全球久期與套息平倉共振，衡量跨資產去槓桿壓力。',
            'Separates JPY FX, short-end funding, global duration and carry-unwind resonance to measure cross-asset deleveraging stress.',
        ],
        up: [
            '日圓快速升值、美日利差收旂、久期損失與波動同時上升，共振壓力較高。',
            'Pressure rises when rapid JPY appreciation, spread compression, duration losses and volatility coincide.',
        ],
        down: [
            '匯率速度、短端融資或久期衝擊緩和時，整體壓力下降。',
            'Pressure falls when FX speed, short-end funding or duration shocks ease.',
        ],
        noise: [
            '日圓升值或單一市場殖利率上升均可來自獨立宏觀因素，不必然代表套息平倉。',
            'JPY appreciation or a single-market yield rise can have independent macro causes and need not mean a carry unwind.',
        ],
        cannot: [
            'DV01 是部位敏感度，不是因果性資金流；標準化損益不是基金實際虧損。',
            'DV01 is position sensitivity, not causal flow; standardized P&L is not an actual fund loss.',
        ],
    },
    inflation_context: {
        purpose: [
            '提供 WTI、損益平衡通膨、名目與實質殖利率的背景。',
            'Provides WTI, breakeven, nominal-yield and real-yield context.',
        ],
        up: [
            '油價或通膨補償上升可提示通膨背景轉強。',
            'Rising oil or inflation compensation may indicate firmer inflation context.',
        ],
        down: ['回落可提示通膨背景緩和。', 'Declines may indicate easing inflation context.'],
        noise: ['短期共振可能來自共同宏觀消息。', 'Short-term co-movement may reflect common macro news.'],
        cannot: [
            '本區不進入 Macro 綜合分數，共振也不證明油價對股市的單一路徑因果。',
            'This panel does not enter the Macro composite, and co-movement does not prove a single causal path from oil to equities.',
        ],
    },
};
function methodologyWindows(method = {}) {
    const windows = method.historical_windows;
    if (!windows)
        return '—';
    if (typeof windows === 'string')
        return windows;
    return Object.entries(windows)
        .map(([key, value]) => `${metricLabel('', key)}: ${Array.isArray(value) ? value.join(' / ') : value}`)
        .join(' · ');
}
function formulaBoxes(method = {}) {
    return (method.formulae || [])
        .map((formula) =>
    /* HTML */ `<div class="formula-box">
          <div class="formula-title">
            ${indicatorTitle(formulaTitle(formula.id), `${flowCopy('具體公式：', 'Formula: ')}${formula.expression}`)}
          </div>
          <code class="formula-expression">${esc(formula.expression)}</code>
          <div class="formula-vars">
            ${esc(flowCopy('變數／序列', 'Variables / series'))}:
            ${esc((formula.series || []).join(', ') || flowCopy('衍生值', 'derived values'))} ·
            ${esc(flowCopy('單位', 'Units'))}: ${esc(formula.units || '—')}
          </div>
        </div>`)
        .join('');
}
function methodologyDrawer(component = {}, copy = MACRO_COPY[component.id] || {}) {
    const method = component.methodology || {}, limits = UI_LANG === 'en' ? component.limitations || [] : [], assumptions = UI_LANG === 'en' ? component.assumptions || [] : [], freshnessStatus = component.freshness?.status || (component.freshness?.stale ? 'STALE' : 'UNAVAILABLE');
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
      ${method.score_expression ? `<div class="method-score"><strong>${esc(flowCopy('分數算法', 'Score calculation'))}</strong><code>${esc(method.score_expression)}</code></div>` : ''}
      <div class="method-grid">
        <div class="method-block">
          <strong>${esc(flowCopy('歷史分位／Z-Score 視窗', 'Percentile / Z-score window'))}</strong>
          <p>${esc(methodologyWindows(method))}</p>
        </div>
        <div class="method-block">
          <strong>${esc(flowCopy('資料時效', 'Data timing'))}</strong>
          <p>
            ${esc(macroFrequencyLabel(component.frequency))} · ${esc(flowCopy('觀測日', 'Observed'))}
            ${esc(component.observation_date || '—')} · ${esc(flowCopy('發布日', 'Published'))}
            ${esc(component.published_at || '—')} · ${esc(statusLabel(freshnessStatus))} ·
            ${esc(statusLabel(component.publication_quality || 'UNKNOWN'))}
          </p>
        </div>
        <div class="method-block">
          <strong>${esc(flowCopy('來源／單位', 'Source / units'))}</strong>
          <p>${esc(component.source || '—')} · ${esc((component.units || []).join(', ') || '—')}</p>
        </div>
        <div class="method-block">
          <strong>${esc(flowCopy('模型校準', 'Model calibration'))}</strong>
          <p>${esc(calibrationLabel(method.calibration_status || component.heuristic_status))}</p>
        </div>
      </div>
      ${assumptions.length ? `<p><strong>Assumptions:</strong> ${esc(assumptions.join(' '))}</p>` : ''}${limits.length ? `<p><strong>Limits:</strong> ${esc(limits.join(' '))}</p>` : ''}
    </div>
  </details>`;
}
const MECHANICAL_COPY = {
    cta: {
        purpose: [
            '以 21／63／252 日波動調整趨勢估算公開 CTA 方向與下一個 trigger。',
            'Uses 21/63/252-day volatility-normalized trends as a public CTA proxy.',
        ],
        up: [
            '賣壓分數上升代表趨勢訊號更偏空。',
            'A rising sell-pressure score means the trend signal is more bearish.',
        ],
        down: [
            '賣壓下降代表趨勢壓力緩和或轉多。',
            'A falling score indicates easing pressure or a more bullish trend.',
        ],
        noise: [
            '急跌後的高波動可能使波動調整訊號反應較慢。',
            'Higher volatility after a sharp move can slow the normalized signal.',
        ],
        cannot: [
            '不是私有 CTA 倉位，也不估算美元賣盤。',
            'It is not proprietary CTA positioning or a dollar sell-program estimate.',
        ],
    },
    momentum: {
        purpose: [
            '比較前期 winners 與 losers，辨識強勢股是否被集中賣出。',
            'Compares former winners and losers to detect concentrated selling of prior leaders.',
        ],
        up: [
            '負因子、winner 回撤、loser 反彈、廣度惡化與離散度上升會提高分數。',
            'Negative factor returns, winner drawdown, loser rebound, breadth deterioration and dispersion raise the score.',
        ],
        down: [
            'Winners 恢復領先且廣度改善時，平倉壓力下降。',
            'Pressure falls when winners regain leadership and breadth improves.',
        ],
        noise: [
            '版本化靜態股票池有 survivorship 與成分偏差。',
            'The versioned static universe has survivorship and membership limitations.',
        ],
        cannot: [
            '它是價格型平倉代理，不是已觀測基金資金流。',
            'It is a price-based unwind proxy, not observed fund flow.',
        ],
    },
    momentum2: {
        purpose: [
            '以風險調整 3M 與 12−1 動能、相對強弱、廣度及量能判讀領導輪動。',
            'Uses risk-adjusted 3M and 12−1 momentum, relative strength, breadth and volume to classify leadership rotation.',
        ],
        up: [
            '加速度與相對強弱上升、量能確認，代表領導動能改善。',
            'Rising acceleration and relative strength with volume confirmation indicate improving leadership.',
        ],
        down: [
            '3M 動能低於 12−1、廣度惡化時，生命週期向減速或平倉移動。',
            'When 3M momentum trails 12−1 and breadth worsens, lifecycle shifts toward deceleration or unwind.',
        ],
        noise: [
            '排名變化需要保存 PIT 快照；當前橫截面不能重建過去成分。',
            'Ranking changes require saved PIT snapshots; today’s cross-section cannot reconstruct historical membership.',
        ],
        cannot: [
            'Leadership Rotation 不是資金流，也不包含尚未接入的盈餘修正。',
            'Leadership Rotation is not capital flow and does not include unavailable earnings revisions.',
        ],
    },
    letf: {
        purpose: [
            '分開 LETF 槓桿存量、淨申贖與因標的變動產生的機械再平衡。',
            'Separates LETF leverage stock, net creations/redemptions and return-driven mechanical rebalance.',
        ],
        up: [
            '槓桿曝險、再平衡絕對額或相對流動性比上升，代表機械交易壓力提高。',
            'Higher gross exposure, rebalance notional or liquidity ratio means greater mechanical pressure.',
        ],
        down: [
            '曝險或再平衡壓力下降表示機械需求較容易被市場吸收。',
            'Lower exposure or pressure means mechanical demand is easier to absorb.',
        ],
        noise: [
            'NAV、shares 與流動性容量若不同步，估算會有時點誤差。',
            'Unsynchronized NAV, shares and liquidity capacity can create timing error.',
        ],
        cannot: [
            'ΔAUM 不能直接視為資金流；情境值也不是已發生交易。',
            'Delta AUM is not direct flow, and scenario values are not observed trades.',
        ],
    },
    gamma: {
        purpose: [
            '把條件式 Dealer Gamma 方向與 GEX 規模、局部集中、flip 距離及市場流動性結合。',
            'Combines conditional Dealer Gamma sign with GEX magnitude, local concentration, flip distance and liquidity.',
        ],
        up: [
            'Short gamma 下，GEX 相對容量越大且越貼近 spot，放大風險越高。',
            'Under short gamma, larger GEX relative to capacity and closer local concentration raise amplification risk.',
        ],
        down: [
            'Long gamma 的目前實作給 0 放大分數；代表條件式抑制，不是零風險。',
            'The current long-gamma implementation assigns zero amplification; that means conditional damping, not zero risk.',
        ],
        noise: [
            '掛單深度可撤銷，成交額也不等於可立即承接的簿深。',
            'Displayed depth can be cancelled, and traded volume is not immediate executable depth.',
        ],
        cannot: [
            '方向來自模型或使用者輸入，不是真實 Dealer inventory。',
            'The sign is model- or user-supplied, not observed dealer inventory.',
        ],
    },
};
export { MACRO_COPY, MECHANICAL_COPY, formulaBoxes, methodologyDrawer };
