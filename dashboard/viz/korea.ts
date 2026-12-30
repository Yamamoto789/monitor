import {
  leverageComboSvg,
  leverageKpi,
  leverageLatest,
  leverageLegend,
  leverageMicro,
  leverageRangeButtons,
  leverageRolling,
  leverageRows,
  leverageWindow,
} from './leverage_charts.js';
import { esc, finiteNumber, num, rows, signedNumber } from './elements.js';
import { positioningStateLabel, positioningTone } from './labels.js';
import type { KoreanLeverage } from './payloads.js';

function renderKimLeverage(payload: KoreanLeverage | null, selectedMarket: string): string {
  if (!payload || !['available', 'AVAILABLE', 'PARTIAL'].includes(payload.status!))
    return `<div class="leverage-loading">韓國公開歷史序列目前不可用；上方當前市場定位資料仍可使用。</div>`;
  const series = payload.series || {},
    allRows = leverageRows(series),
    windowRows = leverageWindow(allRows),
    summary = payload.summary || {},
    thermo = summary.leverage_thermometer || {},
    r2 = summary.r2_financing_ratio || {},
    liqSummary = summary.forced_liquidation || {},
    etf = payload.etf || {},
    etfRows = leverageRows(etf),
    etfKpi = etf.kpi || {},
    liqR = leverageLatest(series, 'liqR'),
    mg = leverageLatest(series, 'mg'),
    fin = leverageLatest(series, 'fin'),
    dep = leverageLatest(series, 'dep'),
    util = leverageLatest(series, 'util'),
    os = etf.osHist || {},
    osLatest = Array.isArray(os.total) ? finiteNumber(os.total.at(-1)) : null;
  const deposits = windowRows.map((row, i) => ({
      ...row,
      depDelta:
        i && finiteNumber(row.dep) !== null && finiteNumber(windowRows[i - 1].dep) !== null
          ? (row.dep as number) - (windowRows[i - 1].dep as number)
          : null,
    })),
    forced = leverageRolling(windowRows, 'liq', 5);
  const bases: Record<string, number> = {};
  ['kospi', 'kosdaq', 'spx'].forEach((key) => {
    bases[key] =
      (windowRows.find((row) => (finiteNumber(row[key]) ?? 0) > 0)?.[key] as number | undefined) || 1;
  });
  const panorama = windowRows.map((row) => ({
    ...row,
    kospiN: finiteNumber(row.kospi) !== null ? ((row.kospi as number) / bases.kospi) * 100 : null,
    kosdaqN: finiteNumber(row.kosdaq) !== null ? ((row.kosdaq as number) / bases.kosdaq) * 100 : null,
    spxN: finiteNumber(row.spx) !== null ? ((row.spx as number) / bases.spx) * 100 : null,
  }));
  const scopeTitle = selectedMarket === 'KR_EQUITY' ? '韓國市場口徑' : '韓國散戶樣本 · 與當前市場分開解讀',
    scopeBody =
      selectedMarket === 'KR_EQUITY'
        ? '這組圖直接描述韓國散戶融資、槓桿 ETF 與強平鏈條。'
        : '當前標的是機構占比較高的市場；下列韓國模組用來學習監控方法，40%／45% 門檻不跨市場使用，10% 爆倉日門檻也不套到當前標的。';
  const kpis = [
    leverageKpi(
      '槓桿溫度計',
      `${num(thermo.value, 2)}<small>%</small>`,
      `<b>${esc(summary.alert?.level || '—')}</b><span>R2 + ETF 累計淨申贖</span>`,
      summary.alert?.level === 'critical',
    ),
    leverageKpi(
      '強平金額 · 5日均',
      `${num(liqSummary.liq_5d_bn_krw, 0)}<small>億 KRW</small>`,
      `<b>10年 ${num(liqSummary.pct_rank, 0)} 分位</b><span>壓力速度</span>`,
    ),
    leverageKpi(
      '強平／未收',
      `${num(liqR, 1)}<small>%</small>`,
      `<b>爆倉閾值 10%</b><span>最新日</span>`,
      liqR !== null && liqR >= 10,
    ),
    leverageKpi(
      'KOSPI 市值／GDP',
      `${num(mg, 0)}<small>%</small>`,
      `<b>估值容量</b><span>非短線方向訊號</span>`,
      mg !== null && mg >= 170,
    ),
    leverageKpi(
      'R2 融資／存管金',
      `${num(r2.value ?? leverageLatest(series, 'r2'), 2)}<small>%</small>`,
      `<b>10年 ${num(r2.pct_rank_10y ?? leverageLatest(series, 'p10'), 1)} 分位</b><span>顯性融資</span>`,
    ),
    leverageKpi(
      '信用供給／券商自本',
      `${num(util, 1)}<small>%</small>`,
      `<b>法定上限 100%</b><span>供給餘量</span>`,
    ),
    leverageKpi(
      '多頭槓桿 ETF AUM',
      `${num(etfKpi.aum, 2)}<small>兆 KRW</small>`,
      `<b>${num(etfKpi.n, 0)} 檔</b><span>現存 universe · 下限</span>`,
    ),
    leverageKpi(
      '信用融資餘額',
      `${num(fin, 2)}<small>兆 KRW</small>`,
      `<b>KOSPI ${num(leverageLatest(series, 'finKospi'), 1)}</b><span>KOSDAQ ${num(leverageLatest(series, 'finKosdaq'), 1)}</span>`,
    ),
    leverageKpi('投資者存管金', `${num(dep, 1)}<small>兆 KRW</small>`, `<b>R2 分母</b><span>場邊現金</span>`),
  ].join('');
  const thermoChart = leverageComboSvg(etfRows, {
    topLines: [
      { key: 'r2', color: 'var(--ink-2)', width: 1.4 },
      { key: 'thermo', color: 'var(--red)', width: 2 },
    ],
    bottomBars: [{ key: 'flow', colorBySign: true, opacity: 0.65 }],
    topThresholds: [40, 45],
    topLabel: '%',
    bottomLabel: '億 KRW／日',
    thresholdSuffix: '%',
    aria: '韓國槓桿溫度計與 ETF 每日淨申贖',
  });
  const forcedChart = leverageComboSvg(forced, {
    topBars: [{ key: 'liq', color: 'var(--ink-2)', opacity: 0.45 }],
    topLines: [{ key: 'liqMean5', color: 'var(--amber)', width: 1.8 }],
    bottomLines: [{ key: 'liqR', color: 'var(--red)', width: 1.4 }],
    bottomThresholds: [10],
    topLabel: '億 KRW',
    bottomLabel: '%',
    thresholdSuffix: '%',
    priority: 'liq',
    aria: '每日強平金額、五日均值與強平未收比',
  });
  const panoramaChart = leverageComboSvg(panorama, {
    topLines: [
      { key: 'r2', color: 'var(--ink-2)', width: 1.8 },
      { key: 'p10', color: 'var(--red)', width: 1.2 },
    ],
    topThresholds: [95],
    bottomLines: [
      { key: 'kospiN', color: 'var(--blue)' },
      { key: 'kosdaqN', color: 'var(--green)' },
      { key: 'spxN', color: 'var(--amber)' },
    ],
    topLabel: 'R2 / 分位 %',
    bottomLabel: '起點=100',
    thresholdSuffix: '',
    aria: 'R2、十年分位與市場指數全景',
  });
  const depositChart = leverageComboSvg(deposits, {
    topLines: [{ key: 'dep', color: 'var(--green)', width: 1.8 }],
    bottomBars: [{ key: 'depDelta', colorBySign: true, opacity: 0.58 }],
    topLabel: '兆 KRW',
    bottomLabel: '日變動',
    aria: '投資者存管金與每日變動',
  });
  const osRows = leverageRows({ ...os, ...(os.by || {}) }),
    osChart = osRows.length
      ? leverageComboSvg(osRows, {
          topLines: [
            { key: 'total', color: 'var(--blue)', width: 2 },
            { key: 'SOXL', color: 'var(--red)' },
            { key: 'TQQQ', color: 'var(--green)' },
            { key: 'QLD', color: 'var(--amber)' },
            { key: 'TSLL', color: 'var(--ink-2)' },
          ],
          topLabel: '$bn',
          aria: 'KSD 海外槓桿 ETF top50 持倉',
        }).replace('class="leverage-svg"', 'class="leverage-svg" style="min-width:480px"')
      : '';
  const etfDrilldown = rows(etf.universe || [], [
    {
      label: 'ETF',
      render: (r) =>
        `<div class="leverage-metric"><span class="leverage-metric-id">${esc(r.name || r.code || '—')}</span><span class="leverage-metric-meta">${esc(r.code || '')}</span></div>`,
    },
    { label: 'AUM', render: (r) => num(r.aum, 2) },
    { label: '5日流量', render: (r) => signedNumber(r.f5, 1) },
    { label: '20日流量', render: (r) => signedNumber(r.f20, 1) },
    { label: '累計流量', render: (r) => signedNumber(r.cum ?? r.cumFlow, 1) },
  ]);
  return /* HTML */ `<div class="leverage-scope">
      <div>
        <strong>${esc(scopeTitle)}</strong>${esc(scopeBody)}
        ${esc(payload.market_scope?.cross_market_rule || '')}
      </div>
      <span class="leverage-scope-tag">KR retail only</span>
    </div>
    <div class="leverage-kpis">${kpis}</div>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">1</span>
          <div>
            <h2>槓桿溫度計 · 錨定 2024</h2>
            <div class="sub">顯性融資 R2 加上槓桿 ETF 累計淨申贖；下格觀察每日 ETF 資金流。</div>
          </div>
        </div>
        <span class="leverage-badge ${positioningTone(summary.alert?.level)}"
          >${esc(positioningStateLabel(summary.alert?.level))}</span
        >
      </div>
      ${leverageLegend([{ label: 'R2 顯性融資', tone: 'ink' }, { label: '槓桿溫度計', tone: 'red' }, { label: 'ETF 淨申購／贖回' }])}${thermoChart}
      <div class="leverage-os">
        ${osChart}
        <div class="leverage-os-summary">
          <span>海外槓桿 ETF · KSD top50 內</span><strong>$${num(osLatest, 2)}bn</strong
          ><span>SOXL／TQQQ／QLD／TSLL；只代表 top50 內可識別持倉，因此是下限。</span>
        </div>
      </div>
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>來源：</strong>KimPremium 公開二次發布（上游聲明 KOFIA／KSD）。<br /><strong>口徑：</strong
          >(融資餘額 + 槓桿 ETF 自 2024-01-02 起累計淨申贖＠歷史成本)／投資者存管金。現存 ETF 名單有
          survivorship bias。
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">2</span>
          <div>
            <h2>強平 · 爆倉壓力</h2>
            <div class="sub">把槓桿存量和實際壓力事件分開：柱狀看每日強平，線看五日均值與強平／未收比。</div>
          </div>
        </div>
        ${leverageRangeButtons()}
      </div>
      ${leverageLegend([
        { label: '每日強平', tone: 'ink' },
        { label: '5日均', tone: 'amber' },
        { label: '強平／未收', tone: 'red' },
      ])}${forcedChart}
      <div class="leverage-story-foot">
        <div class="leverage-story-stat"><span>最新比率</span><strong>${num(liqR, 1)}%</strong></div>
        <div class="leverage-story-stat"><span>爆倉日門檻</span><strong>≥ 10%</strong></div>
        <div class="leverage-story-stat">
          <span>5日強平均</span><strong>${num(liqSummary.liq_5d_bn_krw, 0)} 億 KRW</strong>
        </div>
      </div>
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>來源：</strong>KimPremium 公開二次發布。<br /><strong>判讀：</strong
          >高槓桿不等於正在去槓桿；只有強平金額與比率同步上升，才更接近壓力實現階段；10% 門檻僅適用韓國。
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">3</span>
          <div>
            <h2>融資率全景 · R2、分位與市場</h2>
            <div class="sub">
              上格看融資相對資金承載力與十年分位；下格把 KOSPI、KOSDAQ、S&amp;P 500 在窗口起點標準化為 100。
            </div>
          </div>
        </div>
        ${leverageRangeButtons()}
      </div>
      ${leverageLegend([{ label: 'R2', tone: 'ink' }, { label: '10年分位', tone: 'red' }, { label: 'KOSPI' }, { label: 'KOSDAQ', tone: 'green' }, { label: 'S&P 500', tone: 'amber' }])}${panoramaChart}${leverageMicro(windowRows)}
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>公式：</strong>R2 = 融資餘額／投資者存管金。<br /><strong>用途：</strong
          >分解壓力來自融資分子、資金分母、估值或券商供給容量；各序列以發布者 payload 日期呈現。
        </div>
      </details>
    </article>
    <article class="card full leverage-story">
      <div class="leverage-story-head">
        <div class="leverage-story-title">
          <span class="leverage-story-index">4</span>
          <div>
            <h2>投資者存管金 · R2 分母</h2>
            <div class="sub">場邊現金水位與每日淨變動；分母快速縮水時，即使融資不增，R2 也會被動升高。</div>
          </div>
        </div>
        ${leverageRangeButtons()}
      </div>
      ${leverageLegend([{ label: '投資者存管金', tone: 'green' }, { label: '日流入／流出' }])}${depositChart}
      <details class="leverage-method">
        <summary>來源、公式與限制</summary>
        <div>
          <strong>來源：</strong>KimPremium 公開二次發布。<br /><strong>口徑：</strong
          >投資者存管金是不含衍生品保證金的券商閒置現金；單日變動不等同股票淨買入。
        </div>
      </details>
    </article>
    <article class="card full">
      <details>
        <summary>槓桿 ETF 明細 · 現存 universe</summary>
        <div>
          <p class="sub">
            可逐檔核對 AUM 與 5／20 日申贖流量；因全 universe 歷史 AUM
            未公開，peak／baseline／去槓桿進度保留為不可用。
          </p>
          ${etfDrilldown}
        </div>
      </details>
    </article>`;
}

export { renderKimLeverage };
