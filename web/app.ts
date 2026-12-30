'use strict';
function $(selector: '#reload'): HTMLButtonElement;
function $(selector: '#contracts' | '#occ-test' | '#strike-input'): HTMLInputElement;
function $(selector: '#expiry' | '#pace'): HTMLSelectElement;
function $(selector: '#quotes-body'): HTMLTableSectionElement;
function $(selector: 'meta[name="spx-public-feed"]'): HTMLMetaElement | null;
function $(selector: string): HTMLElement;
function $(selector: string) { return document.querySelector<HTMLElement>(selector); }
const pages = {
  market: ['PUBLIC MARKET DATA', '市場行情'],
  overview: ['MARKET OVERVIEW', '市場壓力總覽'],
  stress: ['SPX STRESS TEST', 'SPX 情境分析'],
  options: ['SPX OPTIONS', 'SPX 期權結構'],
  macro: ['MACRO LIQUIDITY', '美元流動性'],
};
const palette = ['#5de1be', '#76adff', '#f7c27a', '#b8a0ff'];
const fmt = (v: number, d = 1) => v.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
const signed = (v: number, d = 1) => (v > 0 ? '+' : '') + fmt(v, d);
const last = <T>(a: T[]) => a[a.length - 1];
function page(): keyof typeof pages {
  const key = location.hash.slice(1);
  return Object.hasOwn(pages, key) ? key as keyof typeof pages : 'market';
}
const priceNames = ['CTA 賣壓', '單日跌幅分位', '21 日波動分位', '63 日回撤分位'];
const sevenNames = [
  'CTA 賣壓',
  'ETF 再平衡',
  '融資流動性',
  '動能平倉',
  '板塊輪動',
  'ETF 槓桿存量',
  '被動賣壓確認',
];
const weights = [25, 20, 20, 10, 5, 10, 10];
let seven = 1,
  factorNames = sevenNames;
const levels = ['低壓', '中等壓力', '高壓', '極高壓力'];
const color = (v: number) => [palette[0], palette[1], palette[2], '#ff8a91'][Math.min(3, Math.floor(v / 25))];
const tag = (v: number) =>
  `<span class="level" style="--accent:${color(v)}">${levels[Math.min(3, Math.floor(v / 25))]}</span>`;
let period = 63,
  weeks = 26,
  shock = -2,
  metric = 0,
  priceHistory: DatedRow[] = [],
  macro: { date: string; values: number[] }[] = [],
  shocks: number[][] = [];
const switches = (name: string, labels: string[], values: number[], value: number) =>
  `<div class="switch small" role="group" aria-label="${name}">${labels.map((l, i) => `<button data-control="${name}" data-value="${values[i]}" aria-pressed="${values[i] === value}">${l}</button>`).join('')}</div>`;
const range = () => switches('觀察期', ['1M', '3M', '6M'], [21, 63, 126], period);
function points(values: number[], w: number, h: number, min: number, max: number, x = 0, y = 0) {
  return values
    .map((v, i) =>
      [x + (i * w) / (values.length - 1), y + h - ((v - min) * h) / (max - min || 1)]
        .map((a) => a.toFixed(2))
        .join(','),
    )
    .join(' ');
}
function kpi(name: string, values: number[], idx: number, unit = '', digits = 1) {
  const data = values.slice(-24),
    v = last(data),
    delta = v - data.at(-2)!,
    c = palette[idx];
  const path = points(data, 100, 36, Math.min(...data), Math.max(...data), 0, 2);
  return `<article class="kpi" style="--accent:${c}"><span>${name}</span>
 <strong>${fmt(v, digits)}<small> ${unit}</small></strong><b>${signed(delta, digits)}</b><span class="tiny">較前期</span>
 <svg aria-hidden="true" viewBox="0 0 100 42" preserveAspectRatio="none"><defs><linearGradient id="spark${idx}" x2="0" y2="1"><stop stop-color="${c}" stop-opacity=".24"/><stop offset="1" stop-color="${c}" stop-opacity="0"/></linearGradient></defs>
 <polygon points="0,42 ${path} 100,42" fill="url(#spark${idx})"/><polyline points="${path}" stroke="${c}" stroke-width="2" stroke-linejoin="round" fill="none"/></svg></article>`;
}
function bar(label: string, v: number, max = 100, tint = color(v), digits = 1) {
  return `<div class="factor" style="--accent:${tint}"><span>${label}</span><div class="bar"><i style="width:${(v / max) * 100}%"></i></div><b>${fmt(v, digits)}</b></div>`;
}
function explain(label: string, text: string, href: string, link: string) {
  return `<article class="desc"><strong>${label}</strong><p>${text}</p><a href="#${href}">${link} →</a></article>`;
}
const cards = (items: string[]) => `<div class="grid">${items.join('')}</div>`;
const stat = (name: string, value: string, caption: string, accent = palette[0]) =>
  `<article class="kpi"><span>${name}</span><strong style="color:${accent}">${value}</strong><span>${caption}</span></article>`;
const plot = (name: string) =>
  `<div class="plot" tabindex="0" role="group" aria-label="${name}，左右鍵檢視各筆資料"><svg aria-hidden="true"></svg><div class="tip" hidden></div></div>`;
const legend = (c: string, label: string) => `<span><i style="color:${c}"></i>${label}</span>`;

function weightsPanel(dailyData: DailyBaseline) {
  const c = dailyData.study?.calibration;
  const fold = c?.folds?.at(-1);
  if (
    !c || !fold ||
    !Number.isFinite(c.candidate) ||
    !Array.isArray(fold.weights) ||
    fold.weights.length !== 7 ||
    ![fold.start, fold.end, fold.trainedThrough].every((s) => /^\d{4}-\d\d-\d\d$/.test(s)) ||
    fold.start < '2026-01-01' ||
    fold.end !== last(dailyData.rows)[0]
  )
    return '';
  const val = (n: number | null, d = 3) => (n !== null && Number.isFinite(n) ? fmt(n, d) : '—');
  const table = (rows: ValidationPeriod[]) => `<div class="scroll"><table>
    <thead><tr><th>未來</th><th>樣本數</th><th>原版 · 波動</th><th>候選 · 波動</th><th>波動相關差值 95% 區間</th><th>原版 · 回撤</th><th>候選 · 回撤</th></tr></thead>
    <tbody>${rows.map((r) => `<tr><th>${val(r.days, 0)} 日</th><td>${val(r.base.n, 0)}</td><td>${val(r.base.volCorr)}</td><td>${val(r.trial.volCorr)}</td><td>${r.volDelta95?.map((n) => val(n)).join(' ～ ') ?? '—'}</td><td>${val(r.base.lossCorr)}</td><td>${val(r.trial.lossCorr)}</td></tr>`).join('')}</tbody></table></div>`;
  return `<article id="weight-test" class="method compact">
    <div class="row"><h2>七因子權重 · 時間留出檢驗</h2><span class="sub">${fold.start} — ${fold.end}</span></div>
    <p class="note">用截至 ${fold.trainedThrough} 的 ${val(fold.train, 0)} 組樣本校準五日波動，再固定權重。下表比較分數與後續波動、回撤的相關係數。兩版都用前一交易日因子，與上表同日收盤口徑不同。</p>
    ${table(c.holdout)}
    <details><summary>查看候選權重、最新試算與早期滾動驗證</summary>
      <p class="note">${fold.end} · 正式 ${val(last(dailyData.rows)[1], 2)} 分 · 候選 ${val(c.candidate, 2)} 分。候選不會覆寫正式分數或警報。</p>
      <div class="scroll"><table><thead><tr><th>因子</th><th>原權重</th><th>候選權重</th></tr></thead><tbody>${sevenNames.map((name, i) => `<tr><th>${name}</th><td>${weights[i]}%</td><td>${val(fold.weights[i], 2)}%</td></tr>`).join('')}</tbody></table></div>
      <p class="note">留出期前的滾動檢驗 · 首批 504 組訓練樣本，每 63 個交易日重估一次。排除尚未走完的五日訓練標籤。</p>
      ${table(c.rolling)}
    </details>
    <p class="note compact">以最新修訂資料回算。區間用 20 日區塊配對重抽 500 次，僅表示樣本內的不確定性。這段歷史先前已檢視過，仍須用往後實際發布的資料驗證。</p>
  </article>`;
}

function studyPanel(report?: Study) {
  if (
    !report ||
    ![report.start, report.end].every((s) => /^\d{4}-\d\d-\d\d$/.test(s)) ||
    !Array.isArray(report.horizons) ||
    report.horizons.length !== 4
  )
    return '<article class="method"><h2>七因子歷史檢驗</h2><p class="note">本輪未取得可核對的歷史結果。</p></article>';
  const val = (v: number | null, d = 2) => (v !== null && Number.isFinite(v) ? fmt(v, d) : '—');
  const outcomes = (h: string, r: Outcomes, band = '全部') =>
    `<tr><th>${h} 日</th><td>${band}</td><td>${val(r.n, 0)}</td>${r.n < 20 ? '<td colspan="3">樣本不足</td>' : `<td>${val(r.ret)}%</td><td>${val(r.drawdown)}%</td><td>${val(r.vol)}%</td>`}</tr>`;
  const table = (rows: string) =>
    `<div class="scroll"><table><thead><tr><th>未來</th><th>分數</th><th>樣本數</th><th>平均報酬</th><th>平均最大回撤</th><th>平均年化波動</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  const names = ['0–<25', '25–<50', '50–<75', '75–100'];
  const H = report.horizons;
  return `<article class="method compact" id="forward-study"><div class="row"><h2>七因子歷史檢驗</h2><span class="sub">${report.start} — ${report.end} · ${val(report.observations, 0)} 個交易日</span></div>
  <p class="note">分數愈高，後續回撤或波動是否愈大？正相關代表兩者傾向同時升高，接近零表示線性關係弱。</p>
  <div class="scroll"><table><thead><tr><th>未來</th><th>樣本數</th><th>回撤相關</th><th>波動相關</th><th>不重疊樣本</th><th>回撤相關</th><th>波動相關</th></tr></thead>
  <tbody>${H.map(({ days, total: t, nonoverlap: n }) => `<tr><th>${val(days, 0)} 日</th><td>${val(t.n, 0)}</td><td>${val(t.lossCorr, 3)}</td><td>${val(t.volCorr, 3)}</td><td>${val(n.n, 0)}</td><td>${val(n.lossCorr, 3)}</td><td>${val(n.volCorr, 3)}</td></tr>`).join('')}</tbody></table></div>
  <details><summary>按壓力分數查看報酬、回撤與波動</summary>${table(H.map(({ days, bands, total }) => outcomes(val(days, 0), total) + bands.map((r, i) => outcomes(val(days, 0), r, names[i])).join('')).join(''))}</details>
  <p class="note compact">最新修訂日線回算，未含 GEX。以當日收盤為起點，僅統計已走完的區間。回撤取峰至谷跌幅的正值，波動採每日對數報酬均方根年化。左側樣本重疊，右側自首日起分段。分組少於 20 筆時隱藏均值。</p></article>`;
}

function overview() {
  const v = last(priceHistory);
  return (
    cards(
      factorNames.slice(0, 4).map((label, i) =>
        kpi(
          label,
          priceHistory.map((r) => Number(r[i + 2])),
          i,
        ),
      ),
    ) +
    `<div class="grid split"><article><div class="row"><h2>${seven ? '七因子壓力' : 'SPX 價格壓力'}</h2>${range()}</div>
  <div class="key"><span class="big">${fmt(v[1])}<small> / 100</small></span>${tag(v[1])}</div>
  ${plot('價格壓力')}<div class="legend">${legend(palette[0], '綜合分數')}${legend(palette[2], '中線 50')}<span>近 ${period} 個觀測日</span></div></article>
  <article class="factors"><h2>壓力來源 · ${seven ? '權重與分數' : '各 25%'}</h2>${factorNames.map((n, i) => bar(seven ? n + ' ' + weights[i] + '%' : n, Number(v[i + 2]))).join('')}
  ${
    seven
      ? '<p class="note border">數值為模型分數。ETF 涵蓋 UPRO 和 SPXU，板塊涵蓋七個 Nasdaq 產業指數。</p>'
      : `
  <p class="note border">CTA 以 21、63、252 日趨勢估算。其餘三項與各自之前 252 個交易日比較，數值越高表示壓力越大。</p>
  <p class="note compact">這是價格模型，無法直接量測機構交易、槓桿 ETF 再平衡或強制平倉金額。</p>`
  }</article></div>` +
    explain(
      '如果 SPX 再跌 2%',
      `以上述觀測日收盤為基準，模型分數由 ${fmt(v[1])} 變為 ${fmt(shocks[1][1])}。`,
      'stress',
      '測試情境',
    )
  );
}
function stress() {
  const row = shocks[shock + 3],
    ref = shocks[3];
  return `<div class="grid split"><article><div class="row"><h2>選擇指數漲跌幅</h2><span class="sub">基準 ${fmt(ref[1])} 分</span></div>
  <div class="picker" role="group" aria-label="SPX 漲跌幅">${shocks.map(([s]) => `<button class="pick" data-control="漲跌" data-value="${s}" aria-pressed="${shock === s}">${signed(s, 0)}%</button>`).join('')}</div>
  ${plot('各情境的壓力分數')}<p class="note">0% 為收盤基準。其他情境只調整最後一筆收盤價，再以相同公式重算。漲跌幅是假設，並非已發生的行情。</p></article>
  <article><div class="row"><h2>SPX ${signed(shock, 0)}% · ${shock ? '情境' : '基準'}壓力</h2>${tag(row[1])}</div>
  <div class="big">${fmt(row[1])}<small> / 100</small></div><p class="sub">相對基準 ${signed(row[1] - ref[1], 2)} 分</p>
  ${factorNames.map((n, i) => bar(n, row[i + 2])).join('')}</article></div>
  <article><h2>七種情境對照</h2><div class="scroll"><table><thead><tr><th>漲跌幅</th><th>壓力分數</th>${factorNames.map((n) => '<th>' + n + '</th>').join('')}</tr></thead><tbody>
  ${shocks
    .map(
      (r) =>
        `<tr class="${shock === r[0] ? 'chosen' : ''}"><td>${signed(r[0], 0)}%</td>${r
          .slice(1)
          .map((v) => `<td>${fmt(v)}</td>`)
          .join('')}</tr>`,
    )
    .join('')}
  </tbody></table></div></article>`;
}
function macroView() {
  const labels = ['淨流動性代理', '聯準會總資產', '財政部一般帳戶', '其他逆回購'];
  const series = (k: number) => macro.map((r) => r.values[k]);
  const v = last(macro).values;
  const scale = Math.max(...v) || 1;
  return (
    cards(labels.map((n, i) => kpi(n, series(i), i, '', 2))) +
    `<div class="grid split"><article><div class="row"><h2>${labels[metric]}</h2>${switches('週數', ['13 週', '26 週', '52 週'], [13, 26, 52], weeks)}</div>
 <div class="big">${fmt(v[metric], 2)}<small> 十億美元</small></div>
 ${plot('美元流動性變化')}${switches('指標', ['淨額', '資產', 'TGA', 'RRP'], [0, 1, 2, 3], metric)}</article>
 <article><h2>淨流動性拆解</h2><p class="sub compact">單位 · 十億美元</p>
 ${labels.map((n, i) => bar(n, v[i], scale, palette[i], 2)).join('')}
 <p class="note border">總資產 − TGA − 其他逆回購<br>${fmt(v[1], 2)} − ${fmt(v[2], 2)} − ${fmt(v[3], 2)} = <b class="accent">${fmt(v[0], 2)}</b></p></article></div>` +
    explain(
      '讀圖提示',
      '聯準會 H.4.1 週三餘額，淨額為代理值。其他逆回購 WLRRAOL 的口徑與每日隔夜逆回購不同。',
      'overview',
      '返回總覽',
    )
  );
}

function paintAnalysis(snapshot: MarketSnapshot | undefined, dateLabel: DateLabel) {
  const key = page(),
    weekly = key === 'macro',
    group = weekly ? 'liquidity' : seven ? 'seven' : 'pressure';
  factorNames = seven ? sevenNames : priceNames;
  const chooser = weekly
    ? ''
    : `<div class="model-switch">${switches('模型', ['七因子 · 公開版', '四因子 · 價格'], [1, 0], seven)}</div>`;
  const rows = snapshot?.[group]?.rows;
  if (!snapshot || !rows) {
    $('#panel').innerHTML =
      chooser +
      `<article>${dateLabel(group)} · ${weekly ? '聯準會 H.4.1' : seven ? '七因子需全部資料齊備，可另查四因子價格模型。' : 'SPX 收盤資料'}</article>`;
    return;
  }
  if (weekly) macro = rows.map(([date, a, t, r]) => ({
    date, values: [(a - t - r) / 1000, a / 1000, t / 1000, r / 1000],
  }));
  else {
    const stride = factorNames.length + 1;
    priceHistory = rows.map(([date, ...values]) => [date, ...values.slice(0, stride)]);
    shocks = Array.from({ length: 7 }, (_, i) => [
      i - 3,
      ...last(rows).slice(1 + (i + 1) * stride, 1 + (i + 2) * stride).map(Number),
    ]);
  }
  const source = weekly
    ? '聯準會 H.4.1 · WALCL / WDTGAL / WLRRAOL'
    : seven
      ? 'SPX、Nasdaq、VIX、SOFR、IORB 與 ProShares · 共同觀測日' +
        (snapshot.seven?.study?.cboeCloses?.length ? ' · Cboe 收盤備援' : '')
      : 'S&P Dow Jones Indices LLC · SPX 收盤模型';
  $('#panel').innerHTML =
    chooser +
    `<p class="note provenance"><a class="accent" href="${!weekly && seven ? 'https://github.com/Yamamoto789/monitor#seven' : 'https://fred.stlouisfed.org/series/' + (weekly ? 'WALCL' : 'SP500')}">${source} ↗</a>　${dateLabel(group)}</p>` +
    (!weekly && seven
      ? riskSummary
        ? `<article class="risk-block"><div id="chain-risk" data-shock="${key === 'stress' ? shock : 0}">${riskPanel(riskSummary, snapshot.seven, key === 'stress' ? shock : 0)}</div><button class="accent" id="discard-risk">清除報價鏈試算</button></article>`
        : '<p class="note risk-block"><a class="accent" href="#options">載入 SPX 報價鏈，對照含 GEX 的七因子試算 →</a></p>'
      : '') +
    (weekly ? macroView() : key === 'overview' ? overview() : stress()) +
    (key === 'overview' && seven && snapshot.seven ? studyPanel(snapshot.seven.study) + weightsPanel(snapshot.seven) : '') +
    (weekly || !seven
      ? ''
      : `<article class="method compact"><h2>七因子怎麼算？</h2>
    <p class="note compact">公開版沿用本機模型權重，使用日線代理指標。分數衡量壓力，無法直接證明機構交易或強制平倉。</p>
    <div class="scroll"><table><thead><tr><th>因子</th><th>權重</th><th>資料與算法</th></tr></thead><tbody>${[
      'SPX 收盤 · 21、63、252 日波動調整趨勢',
      'UPRO、SPXU 前日資產 × 每日槓桿重設係數 × SPX 報酬，估算賣出額分位',
      '前一可用日 SOFR 減 IORB 的歷史分位，反映融資壓力',
      'Nasdaq 七產業 · 過去一年扣除最近一個月的強弱分組',
      '七產業中動能減速、耗盡或平倉的比例',
      '兩檔 ETF 的槓桿總曝險分位，未涵蓋全市場融資',
      'VIX 分位、跌破 50 日均線的產業比例與 ETF 賣壓平均',
    ]
      .map((v, i) => `<tr><th>${factorNames[i]}</th><td>${weights[i]}%</td><td>${v}</td></tr>`)
      .join('')}</tbody></table></div>
    <p class="note compact">各分位採用先前 252 筆觀測。情境試算只改變 SPX 最後收盤，重算 CTA、ETF 再平衡及其對被動賣壓的影響。其他輸入固定。</p></article>`);

  if ($('#discard-risk')) {
    riskBaseline = snapshot.seven;
    $('#discard-risk').onclick = () => {
      setSummary(null);
      render();
    };
  }
  draw();
}
function render() {
  if (document.querySelector('#lab')) return;
  releaseChain?.();
  releaseChain = undefined;
  const key = page();
  document.querySelectorAll<HTMLAnchorElement>('nav a').forEach((a) => {
    if (a.hash === '#' + key) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  $('#eyebrow').textContent = pages[key][0];
  $('h1').textContent = pages[key][1];
  $('.badge').textContent = {
    market: '延遲行情',
    overview: '模型估算',
    stress: '情境試算',
    options: '延遲行情',
    macro: '官方週報',
  }[key];
  $('#panel').replaceChildren();
  openMarket();
}
function draw() {
  const host = $('.plot');
  if (!host) return;
  const svg = host.querySelector('svg')!,
    tip = host.querySelector<HTMLElement>('.tip')!;
  const w = host.clientWidth,
    h = w < 500 ? 217 : 252,
    x0 = w < 500 ? 35 : 44,
    x1 = w - 24,
    y0 = 16,
    y1 = h - 32,
    key = page();

  const isLine = key !== 'stress',
    isMacro = key === 'macro';
  const data = isMacro
    ? macro.slice(-weeks).map(({ date, values }) => ({ label: date, value: values[metric] }))
    : isLine
      ? priceHistory.slice(-period).map(([date, value]) => ({ label: date, value }))
      : shocks.map(([move, value]) => ({ label: signed(move, 0) + '%', value }));
  const values = data.map((r) => r.value);
  const min = isMacro ? Math.max(0, Math.floor((Math.min(...values) - 1) / 4) * 4) : 0;
  const max = isMacro ? Math.ceil((Math.max(...values) + 1) / 4) * 4 : 100;
  const gap = (x1 - x0) / (values.length - (isLine ? 1 : 0)),
    x = (i: number) => x0 + gap * (i + (isLine ? 0 : 0.5)),
    y = (v: number) => y1 - ((y1 - y0) * (v - min)) / (max - min);
  const accent = isMacro ? palette[metric] : palette[0];
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  let html = '';
  for (let i = 0; i <= 4; i++) {
    const v = min + ((max - min) * i) / 4,
      threshold = !isMacro && v === 50;
    html += `<path d="M${x0} ${y(v)}H${x1}" stroke="${threshold ? '#bd9156' : '#293749'}" stroke-dasharray="${threshold ? '5 5' : '0'}"/><text x="${x0 - 8}" y="${y(v) + 4}" text-anchor="end">${v}</text>`;
  }
  const label = (i: number) => data[i].label;
  const ticks = isLine
    ? Array.from({ length: w < 430 ? 4 : 6 }, (_, i) =>
        Math.round(((values.length - 1) * i) / (w < 430 ? 3 : 5)),
      )
    : values.map((_, i) => i);
  for (const i of ticks)
    html += `<text x="${x(i)}" y="${h - 9}" text-anchor="middle">${isLine ? label(i).slice(5) : label(i)}</text>`;
  if (isLine) {
    const line = points(values, x1 - x0, y1 - y0, min, max, x0, y0);
    html += `<defs><linearGradient id="fade" x2="0" y2="1"><stop stop-color="${accent}" stop-opacity=".35"/><stop offset="1" stop-color="${accent}" stop-opacity=".015"/></linearGradient></defs><polygon points="${x0},${y1} ${line} ${x1},${y1}" fill="url(#fade)"/><polyline points="${line}" fill="none" stroke="${accent}" stroke-width="2.6" stroke-linejoin="round"/><circle cx="${x1}" cy="${y(last(values))}" r="9" fill="${accent}" opacity=".18"/><circle cx="${x1}" cy="${y(last(values))}" r="4" fill="${accent}"/>`;
  } else {
    values.forEach((v, i) => {
      const width = gap * 0.62;
      html += `<rect x="${x(i) - width / 2}" y="${y(v)}" width="${width}" height="${y1 - y(v)}" rx="4" fill="${shocks[i][0] === shock ? accent : '#486284'}"/><text x="${x(i)}" y="${Math.max(10, y(v) - 8)}" text-anchor="middle">${fmt(v)}</text>`;
    });
  }
  svg.innerHTML = html + `<line stroke="#adbaca" stroke-dasharray="3 4" y1="${y0}" y2="${y1}" opacity="0"/>`;
  const rule = svg.querySelector('line')!;
  let idx = data.length - 1;
  function show(i: number) {
    idx = Math.max(0, Math.min(i, data.length - 1));
    rule.setAttribute('x1', String(x(idx)));
    rule.setAttribute('x2', String(x(idx)));
    rule.setAttribute('opacity', '0.7');
    tip.textContent = label(idx) + ' · ' + fmt(values[idx], 2);
    tip.hidden = false;
    tip.style.left = Math.max(0, Math.min(w - tip.offsetWidth, x(idx) - tip.offsetWidth / 2)) + 'px';
  }
  const nearest = (e: MouseEvent) => Math.round((e.clientX - svg.getBoundingClientRect().left - x(0)) / gap);
  svg.onpointermove = (e) => show(nearest(e));
  svg.onclick = (e) => {
    show(nearest(e));

    if (key === 'stress') {
      shock = shocks[idx][0];
      render();
    }
  };
  host.onkeydown = (e) => {
    if (['ArrowLeft', 'ArrowRight'].includes(e.key)) {
      e.preventDefault();
      show(idx + (e.key === 'ArrowLeft' ? -1 : 1));
    }
  };
  host.onblur = svg.onpointerleave = () => {
    tip.hidden = true;
    rule.setAttribute('opacity', '0');
  };
}
document.addEventListener('click', (e) => {
  if (!(e.target instanceof Element)) return;
  const b = e.target.closest('button');
  if (!b?.dataset.control) return;
  const control = b.dataset.control,
    v = Number(b.dataset.value);
  if (control === '模型') seven = v;
  if (control === '觀察期') period = v;
  if (control === '漲跌') shock = v;
  if (control === '週數') weeks = v;
  if (control === '指標') metric = v;
  render();
  $(`[data-control="${control}"][data-value="${v}"]`).focus({ preventScroll: true });
});
window.addEventListener('hashchange', () => {
  render();
  window.scrollTo(0, 0);
});
window.addEventListener('resize', draw);
if (page() === 'options' && new URLSearchParams(location.search).get('connections') === '1')
  window.dispatchEvent(new Event('monitor-connections'));
render();
