'use strict';
const $ = (selector) => document.querySelector(selector);
const pages = {
  market: ['PUBLIC MARKET DATA', '市場行情'],
  overview: ['MARKET OVERVIEW', '市場壓力總覽'],
  stress: ['SPX STRESS TEST', 'SPX 情境分析'],
  options: ['SPX OPTIONS', 'SPX 期權結構'],
  macro: ['MACRO LIQUIDITY', '美元流動性'],
};
const palette = ['#5de1be', '#76adff', '#f7c27a', '#b8a0ff'];
const fmt = (v, d = 1) => v.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
const signed = (v, d = 1) => (v > 0 ? '+' : '') + fmt(v, d);
const last = (a) => a[a.length - 1];
const page = () =>
  Object.hasOwn(pages, location.hash.slice(1))
    ? location.hash.slice(1)
    : location.protocol === 'file:'
      ? 'overview'
      : 'market';
const factorNames = [
  'CTA 賣壓',
  '槓桿 ETF 再平衡',
  '流動性壓力',
  '動能平倉',
  '板塊輪動',
  '槓桿存量',
  '被動賣出確認',
];
const levels = ['低壓', '中等壓力', '高壓', '極高壓力'];
const color = (v) => [palette[0], palette[1], palette[2], '#ff8a91'][Math.min(3, Math.floor(v / 25))];
const tag = (v) =>
  `<span class="level" style="--accent:${color(v)}">${levels[Math.min(3, Math.floor(v / 25))]}</span>`;
let mode = 0,
  period = 63,
  shock = -2,
  expiry = 0,
  strikeIndex = 12,
  hasSurface = 1,
  metric = 0;
const switches = (name, labels, values, value) =>
  `<div class="switch small" role="group" aria-label="${name}">${labels.map((l, i) => `<button data-control="${name}" data-value="${values[i]}" aria-pressed="${values[i] === value}">${l}</button>`).join('')}</div>`;
const range = () => switches('觀察期', ['1M', '3M', '6M'], [21, 63, 126], period);
function points(values, w, h, min, max, x = 0, y = 0) {
  return values
    .map((v, i) =>
      [x + (i * w) / (values.length - 1), y + h - ((v - min) * h) / (max - min || 1)]
        .map((a) => a.toFixed(2))
        .join(','),
    )
    .join(' ');
}
function kpi(name, values, idx, unit = '', digits = 1) {
  const data = values.slice(-24),
    v = last(data),
    delta = v - data.at(-2),
    c = palette[idx];
  const path = points(data, 100, 36, Math.min(...data), Math.max(...data), 0, 2);
  return `<article class="kpi" style="--accent:${c}"><span>${name}</span>
 <strong>${fmt(v, digits)}<small> ${unit}</small></strong><b>${signed(delta, digits)}</b><span class="tiny">較前期</span>
 <svg aria-hidden="true" viewBox="0 0 100 42" preserveAspectRatio="none"><defs><linearGradient id="spark${idx}" x2="0" y2="1"><stop stop-color="${c}" stop-opacity=".24"/><stop offset="1" stop-color="${c}" stop-opacity="0"/></linearGradient></defs>
 <polygon points="0,42 ${path} 100,42" fill="url(#spark${idx})"/><polyline points="${path}" stroke="${c}" stroke-width="2" stroke-linejoin="round" fill="none"/></svg></article>`;
}
function bar(label, v, max = 100, tint = color(v), digits = 1) {
  return `<div class="factor" style="--accent:${tint}"><span>${label}</span><div class="bar"><i style="width:${(v / max) * 100}%"></i></div><b>${fmt(v, digits)}</b></div>`;
}
function explain(label, text, href, link) {
  return `<article class="desc"><strong>${label}</strong><p>${text}</p><a href="#${href}">${link} →</a></article>`;
}
const cards = (items) => `<div class="grid">${items.join('')}</div>`;
const stat = (name, value, caption, accent = palette[0]) =>
  `<article class="kpi"><span>${name}</span><strong style="color:${accent}">${value}</strong><span>${caption}</span></article>`;
const plot = (name) =>
  `<div class="plot" tabindex="0" role="group" aria-label="${name}，左右鍵檢視各筆資料"><svg aria-hidden="true"></svg><div class="tip" hidden></div></div>`;
const legend = (c, label) => `<span><i style="color:${c}"></i>${label}</span>`;
function overview({ history }) {
  const v = last(history);
  const series = (k) => history.map((r) => r[k]);
  return (
    cards([
      kpi('SPX 模擬指數', series(0), 0, '', 2),
      kpi('CTA 賣壓', series(2), 1),
      kpi('流動性壓力', series(4), 2),
      kpi('動能平倉', series(5), 3),
    ]) +
    `<div class="grid split"><article><div class="row"><h2>機械性資金壓力</h2>${range()}</div>
 <div class="key"><span class="big">${fmt(v[1])}<small> / 100</small></span>${tag(v[1])}</div>
 ${plot('機械性資金壓力')}<div class="legend">${legend(palette[0], '綜合分數')}${legend(palette[2], '高壓門檻 50')}<span>近 ${period} 個觀測日</span></div></article>
 <article><div class="row"><h2>壓力來源</h2><span class="sub">原始分數</span></div>
 ${factorNames.map((label, i) => bar(label, v[i + 2])).join('')}
 <p class="note border">七項因子依權重合成。長條代表各因子的壓力分數，數值愈高，壓力愈大。</p></article></div>` +
    explain(
      '如果 SPX 下跌 2%',
      `模型壓力由 ${fmt(v[1])} 變為 ${fmt(historyCase().shocks[1][4])} 分。切換漲跌幅，查看 CTA 與槓桿 ETF 的變化。`,
      'stress',
      '測試情境',
    ) +
    `<details><summary>查看七項因子的權重</summary><p class="note compact">${factorNames.map((n, i) => n + ' ' + samples.weights[i] + '%').join('　·　')}</p></details>`
  );
}
function stress({ shocks }) {
  const row = shocks[shock + 3],
    ref = shocks[3];
  return `<div class="grid split"><article><div class="row"><h2>選擇指數漲跌幅</h2><span class="sub">基準 ${fmt(ref[1], 2)}</span></div>
 <div class="picker" role="group" aria-label="SPX 漲跌幅">${shocks.map(([s]) => `<button class="pick" data-control="漲跌" data-value="${s}" aria-pressed="${shock === s}">${signed(s, 0)}%</button>`).join('')}</div>
 ${plot('各情境的壓力分數')}<p class="note">選取長條切換情境。0% 保留當前分數，其他漲跌幅使用條件式權重。</p></article>
 <article><div class="row"><h2>SPX ${signed(shock, 0)}% · ${shock ? '情境' : '基準'}壓力</h2>${tag(row[4])}</div>
 <div class="big">${fmt(row[4])}<small> / 100</small></div><p class="sub">相對基準 ${signed(row[4] - ref[4], 2)} 分</p>
 ${bar('CTA 賣壓', row[2])}${bar('ETF 賣壓分位', row[3])}
 <p class="note border">模擬指數 <strong>${fmt(row[1], 2)}</strong><br>維持流動性、動能與槓桿存量不變。ETF 分位為情境假設，不包含 Dealer Gamma。</p></article></div>
 <article><h2>七種情境對照</h2><div class="scroll"><table><thead><tr><th>漲跌幅</th><th>SPX</th><th>CTA 賣壓</th><th>ETF 賣壓分位</th><th>壓力分數</th></tr></thead><tbody>
 ${shocks
   .map(
     (r) =>
       `<tr class="${shock === r[0] ? 'chosen' : ''}"><td>${signed(r[0], 0)}%</td>${r
         .slice(1)
         .map((v, i) => `<td>${fmt(v, i ? 1 : 2)}</td>`)
         .join('')}</tr>`,
   )
   .join('')}
 </tbody></table></div></article>`;
}
const selectedExpiries = (oi) => oi.filter((group) => !expiry || group.days === expiry);
function oiValues(oi) {
  const groups = selectedExpiries(oi);
  return groups[0].rows.map(({ strike }, i) => {
    const series = groups.map((g) => g.rows[i]);
    const total = (field) => series.reduce((sum, row) => sum + row[field], 0);
    return [strike, total('call_oi'), total('put_oi')];
  });
}

function strikeDetails() {
  const { oi, history } = historyCase();
  const [strike, calls, puts] = oiValues(oi)[strikeIndex];
  const rows = selectedExpiries(oi).map(({ root, days, expiry: date, rows }) => {
    const { estimated_iv: iv, estimated_gamma: gamma, estimated_gex_usd_per_pct: gex } = rows[strikeIndex];
    const available = hasSurface && iv !== null;
    return `<tr>
      <td>${days} 天 <small>${root} · ${date.slice(5)}</small></td>
      <td>${available ? fmt(iv * 100, 2) + '%' : '—'}</td>
      <td>${available ? fmt(gamma, 6) : '—'}</td>
      <td style="color:${!available ? 'var(--dim)' : gex < 0 ? 'var(--rose)' : 'var(--mint)'}">${available ? signed(gex / 1e8, 2) : '—'}</td>
    </tr>`;
  });
  const available = hasSurface && oi[0].rows[strikeIndex].estimated_iv !== null;
  return `<div class="row"><strong class="strike">${fmt(strike, 0)}</strong><span class="sub">距指數 ${signed(100 * (strike / last(history)[0] - 1), 2)}%</span></div>
    <div class="row contracts"><span>Call　${fmt(calls, 0)}</span><span>Put　${fmt(puts, 0)}</span></div>
    <div class="ratio"><i style="width:${(100 * calls) / (calls + puts)}%"></i></div>
    <div class="scroll"><table aria-label="選定履約價的估算明細"><thead><tr><th>到期</th><th>IV</th><th>Gamma</th><th>GEX</th></tr></thead><tbody>${rows.join('')}</tbody></table></div>
    <p class="note compact">${!hasSurface ? '曲面已關閉，僅保留未平倉量。' : !available ? '此履約價超出模擬曲面範圍，估算留空。' : 'IV、Gamma 和 GEX 為模型估算。GEX 單位為指數變動 1% 時的億美元。'}</p>`;
}
function selectStrike(index) {
  strikeIndex = index;
  $('#strike-details').innerHTML = strikeDetails();
  $('#strike-input').value = historyCase().oi[0].rows[index].strike;
  document.querySelectorAll('.plot [data-strike]').forEach((r) => {
    r.setAttribute('opacity', +r.dataset.strike === index ? 1 : 0);
  });
}
function options({ oi, history }) {
  const groups = selectedExpiries(oi);
  const rows = groups.flatMap((group) => group.rows);
  const covered = rows.filter((row) => row.estimated_iv !== null);
  const total = (items, field) => items.reduce((sum, r) => sum + r[field], 0);
  const calls = total(rows, 'call_oi'),
    puts = total(rows, 'put_oi');
  const coverage = (total(covered, 'call_oi') + total(covered, 'put_oi')) / (calls + puts);
  const gex = total(covered, 'estimated_gex_usd_per_pct') / 1e8;
  const selected = oi[0].rows[strikeIndex].strike;
  return (
    cards([
      stat('Call 未平倉量', fmt(calls, 0), '口 · 選定到期範圍'),
      stat('Put 未平倉量', fmt(puts, 0), 'Put / Call　' + fmt(puts / calls, 2), '#ff909c'),
      stat(
        '估算淨 GEX',
        hasSurface ? signed(gex, 2) : '—',
        hasSurface ? '億美元 / 指數變動 1%' : '缺少 IV 曲面',
        palette[2],
      ),
      stat(
        '未平倉量覆蓋率',
        hasSurface ? fmt(coverage * 100, 1) + '%' : '—',
        hasSurface ? `納入 ${covered.length} / ${rows.length} 個系列` : '僅顯示未平倉量',
        palette[1],
      ),
    ]) +
    `<div class="grid split chain">
    <article><div class="row"><h2>履約價分布</h2>${switches('到期日', ['全部', ...oi.map((g) => g.days + ' 天')], [0, ...oi.map((g) => g.days)], expiry)}</div>
    <div class="legend compact">${legend(palette[0], 'Call')}${legend('#ff909c', 'Put')}<span>單位 · 千口</span><span class="spot">SPX　${fmt(last(history)[0], 2)}</span></div>
    ${plot('各履約價的 Call 及 Put 未平倉量')}
    <p class="note">點選長條或用左右鍵定位履約價，查看各到期日的估算。</p></article>
    <article class="inspector"><div class="row"><h2>履約價明細</h2>
    <label class="search"><span aria-hidden="true">⌕</span><input id="strike-input" type="number" inputmode="numeric" aria-label="定位履約價" step="50" value="${selected}" /></label></div>
    <div id="strike-details" aria-live="polite">${strikeDetails()}</div></article>
    </div>
    <article class="desc model"><strong>模擬資料來源</strong>
    ${switches('波動率曲面', ['含 IV 曲面', '僅未平倉量'], [1, 0], hasSurface)}
    <p>${hasSurface ? '假設做市商持有多頭 Call、空頭 Put。曲面外的合約不估算 GEX。' : '模擬波動率來源中斷。未平倉量仍可查詢，缺失的估算以「—」顯示。'}</p></article>
    <details><summary>如何解讀這些數字？</summary><p class="note compact">以 2026-02-18 為模擬基準日，使用三個到期日的合成持倉與波動率曲面。覆蓋率按口數計算，無法代表已涵蓋的 Gamma 風險比例。此頁不提供買賣報價，估算不納入機械壓力分數。 <a class="accent" href="#macro">查看美元流動性 →</a></p></details>`
  );
}
function macro({ macro }) {
  const labels = ['淨流動性代理', '聯準會總資產', '財政部一般帳戶', '隔夜逆回購'];
  const series = (k) => macro.map((r) => r[k]);
  const v = last(macro);
  return (
    cards(labels.map((n, i) => kpi(n, series(i), i, '', 0))) +
    `<div class="grid split"><article><div class="row"><h2>${labels[metric]}</h2>${range()}</div>
 <div class="big">${fmt(v[metric], 0)}<small> 十億美元</small></div>
 ${plot('美元流動性變化')}${switches('指標', ['淨額', '資產', 'TGA', 'RRP'], [0, 1, 2, 3], metric)}</article>
 <article><h2>淨流動性拆解</h2><p class="sub compact">單位 · 十億美元</p>
 ${labels.map((n, i) => bar(n, v[i], Math.max(...v), palette[i], 0)).join('')}
 <p class="note border">總資產 − TGA − 隔夜逆回購<br>${fmt(v[1], 0)} − ${fmt(v[2], 0)} − ${fmt(v[3], 0)} = <b class="accent">${fmt(v[0], 0)}</b></p></article></div>` +
    explain(
      '讀圖提示',
      '這是簡化的美元流動性代理。各序列均為合成樣本，與資金總覽中的交易流動性壓力分開計算。',
      'overview',
      '返回總覽',
    )
  );
}
const historyCase = () => samples.cases[mode];
const renderers = { overview, stress, options, macro };
function render() {
  const key = page();
  document.querySelectorAll('nav a').forEach((a) => {
    if (a.hash === '#' + key) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  document
    .querySelectorAll('[data-mode]')
    .forEach((b) => b.setAttribute('aria-pressed', String(+b.dataset.mode === mode)));
  $('#eyebrow').textContent = pages[key][0];
  $('h1').textContent = pages[key][1];
  const real = key === 'market';
  $('.modes').style.display = real ? 'none' : '';
  $('#market-tools').hidden = !real;
  $('.badge').textContent = real ? '延遲行情' : '模擬資料';
  $('footer span').textContent = real
    ? '公開行情有延遲，請核對各來源的觀測日期。其餘四頁使用模擬資料。'
    : 'Macro Monitor / 本頁使用合成樣本，無即時行情或交易功能。';
  if (real) return openMarket();
  $('#panel').innerHTML = renderers[key](historyCase());
  if (key === 'options') {
    const input = $('#strike-input');
    input.onfocus = () => input.select();
    input.onchange = () => {
      const target = input.valueAsNumber,
        rows = historyCase().oi[0].rows;
      const distance = (i) => Math.abs(rows[i].strike - target);
      selectStrike(rows.reduce((best, _, i) => (distance(i) < distance(best) ? i : best), strikeIndex));
    };
    input.onkeydown = (e) => {
      if (e.key === 'Enter') input.blur();
    };
  }
  draw();
}
function draw() {
  if (page() === 'market') return;
  const host = $('.plot'),
    svg = host.querySelector('svg'),
    tip = host.querySelector('.tip');
  const w = host.clientWidth,
    h = w < 500 ? 217 : 252,
    x0 = w < 500 ? 35 : 44,
    x1 = w - 18,
    y0 = 16,
    y1 = h - 32,
    key = page();
  const { history, macro, oi, shocks } = historyCase();
  const isLine = key === 'overview' || key === 'macro',
    isOI = key === 'options',
    isMacro = key === 'macro';
  const data = isOI ? oiValues(oi) : isLine ? (isMacro ? macro : history).slice(-period) : shocks;
  const values = data.map((row) =>
    isOI ? Math.max(row[1], row[2]) / 1000 : row[isMacro ? metric : isLine ? 1 : 4],
  );
  const min = isMacro ? Math.max(0, Math.floor((Math.min(...values) - 5) / 20) * 20) : 0;
  const max = isOI
    ? Math.ceil(Math.max(...values) / 20) * 20
    : isMacro
      ? Math.ceil((Math.max(...values) + 5) / 20) * 20
      : 100;
  const gap = (x1 - x0) / (values.length - (isLine ? 1 : 0)),
    x = (i) => x0 + gap * (i + (isLine ? 0 : 0.5)),
    y = (v) => y1 - ((y1 - y0) * (v - min)) / (max - min);
  const accent = isMacro ? palette[metric] : palette[0];
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  let html = '';
  for (let i = 0; i <= 4; i++) {
    const v = min + ((max - min) * i) / 4,
      threshold = !isOI && !isMacro && v === 50;
    html += `<path d="M${x0} ${y(v)}H${x1}" stroke="${threshold ? '#bd9156' : '#293749'}" stroke-dasharray="${threshold ? '5 5' : '0'}"/><text x="${x0 - 8}" y="${y(v) + 4}" text-anchor="end">${v}</text>`;
  }
  const label = (i) =>
    isLine
      ? i === data.length - 1
        ? 'T'
        : 'T−' + (data.length - 1 - i)
      : isOI
        ? String(data[i][0])
        : signed(data[i][0], 0) + '%';
  const ticks = isLine
    ? Array.from({ length: w < 430 ? 4 : 6 }, (_, i) =>
        Math.round(((values.length - 1) * i) / (w < 430 ? 3 : 5)),
      )
    : values.map((_, i) => i).filter((i) => !isOI || i % (w < 500 ? 6 : 3) === 0);
  for (const i of ticks) html += `<text x="${x(i)}" y="${h - 9}" text-anchor="middle">${label(i)}</text>`;
  if (isLine) {
    const line = points(values, x1 - x0, y1 - y0, min, max, x0, y0);
    html += `<defs><linearGradient id="fade" x2="0" y2="1"><stop stop-color="${accent}" stop-opacity=".35"/><stop offset="1" stop-color="${accent}" stop-opacity=".015"/></linearGradient></defs><polygon points="${x0},${y1} ${line} ${x1},${y1}" fill="url(#fade)"/><polyline points="${line}" fill="none" stroke="${accent}" stroke-width="2.6" stroke-linejoin="round"/><circle cx="${x1}" cy="${y(last(values))}" r="9" fill="${accent}" opacity=".18"/><circle cx="${x1}" cy="${y(last(values))}" r="4" fill="${accent}"/>`;
  } else {
    values.forEach((v, i) => {
      if (isOI)
        html += `<rect data-strike="${i}" x="${x(i) - gap / 2}" y="${y0}" width="${gap}" height="${y1 - y0}" fill="#76adff" fill-opacity=".18" stroke="#76adff" stroke-opacity=".68" rx="4" opacity="${i === strikeIndex ? 1 : 0}"/>`;
      const selected = !isOI && data[i][0] === shock;
      const width = gap * (isOI ? 0.36 : 0.62);
      (isOI ? [data[i][1] / 1000, data[i][2] / 1000] : [v]).forEach((num, j) => {
        html += `<rect x="${x(i) + (isOI ? (j ? 0.04 : -0.4) * gap : -width / 2)}" y="${y(num)}" width="${width}" height="${y1 - y(num)}" rx="${isOI ? 1.5 : 4}" fill="${isOI ? (j ? '#ff909c' : accent) : selected ? accent : '#486284'}"/>`;
      });
      if (!isOI)
        html += `<text x="${x(i)}" y="${y(v) - 8}" text-anchor="middle" style="fill:${selected ? accent : 'white'}">${fmt(v)}</text>`;
    });
  }
  svg.innerHTML = html + `<line stroke="#adbaca" stroke-dasharray="3 4" y1="${y0}" y2="${y1}" opacity="0"/>`;
  const rule = svg.querySelector('line');
  let idx = isOI ? strikeIndex : data.length - 1;
  function show(i) {
    idx = Math.max(0, Math.min(i, data.length - 1));
    rule.setAttribute('x1', x(idx));
    rule.setAttribute('x2', x(idx));
    rule.setAttribute('opacity', 0.7);
    tip.textContent =
      label(idx) +
      '  ·  ' +
      (isOI
        ? `Call ${fmt(data[idx][1], 0)} / Put ${fmt(data[idx][2], 0)}`
        : fmt(values[idx], isMacro ? 0 : 1));
    tip.hidden = false;
    tip.style.left = Math.max(0, Math.min(w - tip.offsetWidth, x(idx) - tip.offsetWidth / 2)) + 'px';
  }
  const nearest = (e) => Math.round((e.clientX - svg.getBoundingClientRect().left - x(0)) / gap);
  svg.onpointermove = (e) => show(nearest(e));
  svg.onclick = (e) => {
    show(nearest(e));
    if (isOI) selectStrike(idx);
    if (key === 'stress') {
      shock = data[idx][0];
      render();
    }
  };
  host.onkeydown = (e) => {
    if (['ArrowLeft', 'ArrowRight'].includes(e.key)) {
      e.preventDefault();
      show((isOI ? strikeIndex : idx) + (e.key === 'ArrowLeft' ? -1 : 1));
      if (isOI) selectStrike(idx);
    }
  };
  host.onblur = svg.onpointerleave = () => {
    tip.hidden = true;
    rule.setAttribute('opacity', 0);
  };
}
document.addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b || page() === 'market') return;
  if (b.dataset.mode !== undefined) {
    mode = +b.dataset.mode;
    render();
    return;
  }
  const control = b.dataset.control,
    v = +b.dataset.value;
  if (control === '觀察期') period = v;
  if (control === '漲跌') shock = v;
  if (control === '到期日') expiry = v;
  if (control === '波動率曲面') hasSurface = v;
  if (control === '指標') metric = v;
  render();
  $(`[data-control="${control}"][data-value="${v}"]`).focus({ preventScroll: true });
});
window.addEventListener('hashchange', () => {
  render();
  window.scrollTo(0, 0);
});
window.addEventListener('resize', draw);
render();
