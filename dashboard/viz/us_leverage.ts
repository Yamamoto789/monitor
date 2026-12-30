import { esc, num, rows, signedNumber } from './elements.js';
import {
  leverageComboSvg,
  leverageKpi,
  leverageLatest,
  leverageLegend,
  leverageRangeButtons,
  leverageRows,
  leverageWindow,
} from './leverage_charts.js';
import { positioningStageLabel, positioningStateLabel, positioningTone } from './labels.js';
import type { UsLeverage } from './payloads.js';

function renderUsLeverage(payload: UsLeverage | null): string {
  if (!payload || !['available', 'PARTIAL', 'DEGRADED'].includes(payload.status!))
    return `<div class="leverage-loading">美國官方歷史序列目前不可用；可展開下方資料源明細查看 FINRA／CFTC 狀態。</div>`;
  const finra = payload.finra || {},
    cftc = payload.cftc || {},
    finraRows = leverageWindow(leverageRows(finra)),
    cftcRows = leverageWindow(leverageRows(cftc)),
    summary = payload.summary || {},
    jpm = payload.jpm_translation || {},
    deleveraging = summary.deleveraging || {},
    debtEpisode = summary.margin_debt_deleveraging || {},
    r2Normalization = summary.retail_leverage_ratio_normalization || {},
    unwindLabel = deleveraging.components_diverge ? '渠道分化' : positioningStageLabel(deleveraging.stage),
    debit = leverageLatest(finra, 'debit'),
    freeTotal = leverageLatest(finra, 'freeTotal'),
    r2 = leverageLatest(finra, 'r2'),
    p10 = leverageLatest(finra, 'p10'),
    debtChange = leverageLatest(finra, 'debtChange'),
    drawdown = leverageLatest(finra, 'drawdown12m'),
    assetNet = leverageLatest(cftc, 'assetNet'),
    leveragedNet = leverageLatest(cftc, 'leveragedNet'),
    crowding = leverageLatest(cftc, 'leveragedCrowdingP5y'),
    betaProxy = leverageLatest(cftc, 'equityLsBetaProxy');
  const kpis = [
    leverageKpi(
      '資料覆蓋',
      `${num(summary.available_channels, 0)}<small> / ${num(summary.total_channels, 0)}</small>`,
      `<b>${esc(positioningStateLabel(summary.assessment_status))}</b><span>置信度 ${esc(summary.confidence || '—')}</span>`,
    ),
    leverageKpi(
      '客戶融資借方餘額',
      `$${num(debit, 1)}<small>bn</small>`,
      `<b>FINRA 月頻</b><span>${esc(summary.finra_as_of)}</span>`,
    ),
    leverageKpi(
      '客戶自由貸方餘額',
      `$${num(freeTotal, 1)}<small>bn</small>`,
      `<b>Cash + margin</b><span>可即時提取負債</span>`,
    ),
    leverageKpi(
      '融資／自由貸方餘額',
      `${num(r2, 2)}<small>×</small>`,
      `<b>韓國 R2 的美國對應</b><span>不用韓國門檻</span>`,
    ),
    leverageKpi(
      '融資壓力 · 10年分位',
      `${num(p10, 1)}<small>%</small>`,
      `<b>120 個月滾動</b><span>只和美國自身比較</span>`,
      p10 !== null && p10 >= 95,
    ),
    leverageKpi(
      '融資月變動',
      `${signedNumber(debtChange, 1)}<small>%</small>`,
      `<b>槓桿流向</b><span>下降才是融資收縮；不是強平</span>`,
    ),
    leverageKpi(
      '相對12月峰值',
      `${num(drawdown, 1)}<small>%</small>`,
      `<b>融資 drawdown</b><span>0% 表示窗口新高</span>`,
    ),
    leverageKpi(
      '資產管理人淨倉／OI',
      `${num(assetNet, 1)}<small>%</small>`,
      `<b>CFTC TFF 週頻</b><span>${esc(summary.cftc_as_of)}</span>`,
    ),
    leverageKpi(
      '槓桿基金淨倉／OI',
      `${num(leveragedNet, 1)}<small>%</small>`,
      `<b>絕對擁擠 ${num(crowding, 0)} 分位</b><span>方向與擁擠分開</span>`,
    ),
    leverageKpi(
      '融資餘額去槓桿進度',
      `${num(debtEpisode.progress, 0)}<small>%</small>`,
      `<b>直接使用 Margin Debt</b><span>Peak Debt → fixed Baseline Debt</span>`,
    ),
    leverageKpi(
      '散戶槓桿率正常化進度',
      `${num(r2Normalization.progress, 0)}<small>%</small>`,
      `<b>R2 peak → fixed baseline</b><span>不等同融資餘額去槓桿</span>`,
    ),
    leverageKpi(
      'Equity L/S beta 代理',
      `${num(betaProxy, 2)}<small>β</small>`,
      `<b>0.5 + z / 6</b><span>S&amp;P + Nasdaq + Dow 公開期貨代理</span>`,
    ),
  ].join('');
  const r2Chart = leverageComboSvg(finraRows, {
    topLines: [{ key: 'r2', color: 'var(--ink-2)', width: 1.8 }],
    bottomLines: [{ key: 'p10', color: 'var(--red)', width: 1.4 }],
    bottomThresholds: [80, 95],
    topLabel: '倍數 ×',
    bottomLabel: '10年分位 %',
    thresholdSuffix: '',
    aria: '美國融資與自由貸方餘額比及十年分位',
  });
  const balanceChart = leverageComboSvg(finraRows, {
    topLines: [
      { key: 'debit', color: 'var(--red)', width: 1.8 },
      { key: 'freeTotal', color: 'var(--green)', width: 1.8 },
      { key: 'netDebit', color: 'var(--blue)', width: 1.3 },
    ],
    bottomLines: [
      { key: 'debtChange', color: 'var(--red)' },
      { key: 'creditChange', color: 'var(--green)' },
    ],
    topLabel: '$bn',
    bottomLabel: '月變動 %',
    aria: 'FINRA 客戶融資與自由貸方餘額',
  });
  const cftcChart = leverageComboSvg(cftcRows, {
    topLines: [
      { key: 'assetNet', color: 'var(--blue)', width: 1.7 },
      { key: 'leveragedNet', color: 'var(--red)', width: 1.7 },
      { key: 'combinedNet', color: 'var(--ink-2)', width: 1.2 },
    ],
    bottomLines: [
      { key: 'assetGross', color: 'var(--blue)' },
      { key: 'leveragedGross', color: 'var(--amber)' },
    ],
    topLabel: '淨倉 / OI %',
    bottomLabel: 'Gross / OI %',
    aria: 'CFTC 資產管理人與槓桿基金倉位',
  });
  const stressChart = leverageComboSvg(finraRows, {
    topBars: [{ key: 'debtChange', colorBySign: true, opacity: 0.65 }],
    bottomLines: [{ key: 'drawdown12m', color: 'var(--amber)', width: 1.8 }],
    topLabel: '融資月變動 %',
    bottomLabel: '距12月峰值 %',
    aria: '美國融資收縮與峰值回撤代理',
  });
  const marginUnwindChart = leverageComboSvg(finraRows, {
    topLines: [
      { key: 'r2', color: 'var(--red)', width: 1.8 },
      { key: 'r2Peak10y', color: 'var(--ink-2)', width: 1.1 },
      { key: 'r2Baseline10y', color: 'var(--green)', width: 1.3 },
    ],
    bottomLines: [{ key: 'r2UnwindProgress10y', color: 'var(--blue)', width: 1.8 }],
    bottomThresholds: [50, 80, 100],
    topLabel: '融資／自由貸方 ×',
    bottomLabel: '進度 %',
    aria: 'FINRA 融資壓力峰值基準與去槓桿進度',
  });
  const futuresBetaChart = leverageComboSvg(cftcRows, {
    topLines: [{ key: 'combinedNet', color: 'var(--ink-2)', width: 1.6 }],
    bottomLines: [{ key: 'equityLsBetaProxy', color: 'var(--blue)', width: 1.8 }],
    bottomThresholds: [0.5],
    topLabel: 'AM + LF net/OI %',
    bottomLabel: 'L/S beta 代理',
    aria: 'CFTC Equity Long Short beta 公開代理',
  });
  const channelRows = rows(jpm.channels || [], [
    { label: 'JPM 分析渠道', key: 'channel' },
    {
      label: '本項目狀態',
      render: (row) =>
        `<span class="pill ${String(row.status || '').includes('已接') ? 'good' : String(row.status || '').includes('私有') ? 'unavailable' : ''}">${esc(row.status)}</span>`,
    },
    { label: '原數據源', key: 'source' },
    { label: '用途／口徑', key: 'use' },
  ]);
  return /* HTML */ `<div class="leverage-scope">
      <div>
        <strong>美國市場口徑 · 客戶融資 + 機構期貨</strong
        >借鑑韓國的「分子／分母、歷史分位、壓力實現、參與者拆分」，但資料改用 FINRA 月度客戶餘額與 CFTC 週度
        TFF；沒有使用任何韓國數值或門檻。
      </div>
      <span class="leverage-scope-tag">US only</span>
    </div>
    <div class="leverage-kpis">${kpis}</div>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">1</span>
          <div>
            <h2>美國 R2 對應 · 融資／自由貸方餘額</h2>
            <div class="sub">
              用客戶證券融資借方餘額除以 cash 與 margin accounts 的自由貸方餘額；下格只按美國自身 120
              個月窗口計算分位。
            </div>
          </div>
        </div>
        ${leverageRangeButtons()}
      </div>
      ${leverageLegend([
        { label: '融資／自由貸方', tone: 'ink' },
        { label: '10年分位', tone: 'red' },
      ])}${r2Chart}
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>來源：</strong>FINRA 月度客戶餘額。<br /><strong>公式：</strong>margin debit／(cash free
          credit + margin free credit)，按 120 個月窗口計算分位；不用韓國 40%／45% 門檻。
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">2</span>
          <div>
            <h2>融資存量與資金承載力</h2>
            <div class="sub">上格拆開客戶融資、自由貸方和淨融資；下格比較融資與現金承載力的月度變化。</div>
          </div>
        </div>
        ${leverageRangeButtons()}
      </div>
      ${leverageLegend([{ label: '融資借方', tone: 'red' }, { label: '自由貸方', tone: 'green' }, { label: '淨融資' }, { label: '融資月變動', tone: 'red' }, { label: '自由貸方月變動', tone: 'green' }])}${balanceChart}
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>來源：</strong>FINRA 月度客戶餘額。<br /><strong>口徑：</strong>net debit = margin debit −
          cash free credit − margin free credit；市場聚合，不代表指定券商或即時資金流。
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">3</span>
          <div>
            <h2>機構與槓桿基金擁擠 · CFTC TFF</h2>
            <div class="sub">
              上格看淨方向，下格看 long + short 相對 OI 的 gross exposure；spread 另列，不混入 gross。
            </div>
          </div>
        </div>
        ${leverageRangeButtons()}
      </div>
      ${leverageLegend([{ label: '資產管理人淨倉' }, { label: '槓桿基金淨倉', tone: 'red' }, { label: '合計淨倉', tone: 'ink' }, { label: '資產管理人 gross' }, { label: '槓桿基金 gross', tone: 'amber' }])}${cftcChart}
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>來源：</strong>CFTC TFF，S&amp;P 500／NASDAQ-100／DJIA consolidated families。<br /><strong
            >限制：</strong
          >分類不識別個別基金或投機／對沖意圖；倉位按正式發布日曆與例外日期進入模型。
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">4</span>
          <div>
            <h2>FINRA 融資去槓桿與 R2 正常化 · 分開判讀</h2>
            <div class="sub">
              融資餘額去槓桿直接使用 Margin Debt；R2 正常化另看 Margin Debt／Free
              Credit，可能因分母上升而下降。圖中滾動 R2 只作歷史背景，不冒充固定週期狀態。
            </div>
          </div>
        </div>
        <span class="leverage-badge ${positioningTone(summary.assessment_status)}">${esc(unwindLabel)}</span>
      </div>
      <div class="leverage-split">
        <div>
          ${leverageLegend([{ label: 'R2 current', tone: 'red' }, { label: '10年 rolling peak', tone: 'ink' }, { label: '10年 rolling median', tone: 'green' }, { label: 'R2 正常化背景' }])}${marginUnwindChart}
        </div>
        <div>
          ${leverageLegend([{ label: 'AM + LF net/OI', tone: 'ink' }, { label: 'L/S beta 代理' }])}${futuresBetaChart}
        </div>
      </div>
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>融資餘額去槓桿：</strong
          >${esc(debtEpisode.formula || '(PeakDebt-CurrentDebt)/(PeakDebt-BaselineDebt)×100')}<br /><strong
            >散戶槓桿率正常化：</strong
          >${esc(r2Normalization.formula || '(PeakR2-CurrentR2)/(PeakR2-BaselineR2)×100')}<br /><strong
            >限制：</strong
          >${esc(r2Normalization.warning || 'R2 下降不一定代表融資餘額下降。')} CFTC Leveraged Funds 不是
          CTA；CFTC beta 是公開期貨代理，不是 Prime Book。
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">5</span>
          <div>
            <h2>槓桿流 · FINRA 融資擴張／收縮</h2>
            <div class="sub">
              融資月變動與距 12 個月峰值回撤只描述融資正在增加還是收縮；不當作 forced liquidation。
            </div>
          </div>
        </div>
        ${leverageRangeButtons()}
      </div>
      ${leverageLegend([{ label: '融資月變動' }, { label: '距12月峰值', tone: 'amber' }])}${stressChart}
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>來源：</strong>FINRA 月度客戶餘額。<br /><strong>不可等同：</strong
          >${esc(payload.market_scope?.forced_liquidation_gap || '沒有美國每日強平公開彙總。')}
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">6</span>
          <div>
            <h2>JPM 報告方法 → 本項目資料渠道</h2>
            <div class="sub">
              報告把短期去槓桿與長期供需分開；此表逐項標示已接公開代理、可重建資料和必須取得授權的原始源。
            </div>
          </div>
        </div>
      </div>
      ${channelRows}
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>邊界：</strong>${esc(jpm.beta_proxy_limit || '公開代理不能標成 JPM Prime Book。')} FINRA 的
          JPM 原圖另使用 net debit／S&amp;P 500 market cap；尚無一致歷史市值分母，因此不偽造該序列。
        </div>
      </details>
    </article>
    <article class="card half">
      <h2>槓桿 ETF provider 狀態</h2>
      <p>
        已支援按
        <code>underlying_key</code>
        聚合發行商／授權／CSV／手動資料，並計算拆股調整申贖、歷史成本資本存量與同標的流動性壓力；未設定
        provider 時明確顯示不可用，不用 ΔAUM 或價格成交量冒充申贖。
      </p>
    </article>
    <article class="card half">
      <h2>尚缺 · 每日 forced liquidation</h2>
      <p>
        沒有等同韓國券商強平統計的公開全市場序列。可接 broker margin-call、portfolio margin deficiency 或授權
        forced-sale 資料；在取得之前只展示上方月度融資收縮代理。
      </p>
    </article>`;
}

export { renderUsLeverage };
