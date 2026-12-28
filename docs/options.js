'use strict';

function mountOptions() {
  $('#panel').innerHTML = `<div class="grid markets">
    <article><div class="row"><h2>當日到期 · 0DTE</h2><div id="tickers" class="switch small" role="group" aria-label="標的"></div></div>
      <div id="embed"></div>
      <p class="note">現價與 Gamma 關鍵位來自 GammaTape，盤中約每 15 分鐘更新。GEX 是供應商估算，休市請看元件日期。</p></article>
    <article><h2>標普 500 期貨選擇權 · 每週部位</h2>
      <div id="equivalent"></div>
      <p class="note border">CFTC 以 Delta 把期貨選擇權換算成期貨等值。下表比較同日的
      <a href="https://www.cftc.gov/dea/newcot/FinComWk.txt">合併報告</a> 和
      <a href="https://www.cftc.gov/dea/newcot/FinFutWk.txt">純期貨報告</a>。差額不等同於 SPX 指數期權的合約口數。</p>
      <p class="note compact">切換上方標的只影響 0DTE 元件。</p></article>
    </div>
    <article id="quotes"><div class="row"><h2>SPX / SPXW · 逐履約價報價</h2>
      <a class="accent" href="https://www.cboe.com/delayed_quotes/spx/quote_table">開啟 Cboe 報價鏈 ↗</a></div>
      <p class="note compact">可讀取有權使用的 Cboe 格式 CSV 或 JSON。追蹤模式只讀取你選定的檔案，由報價軟體更新同一檔案後自動重讀。離開此頁即停止，檔案不會上傳。</p>
      <input type="file" id="contracts" accept=".csv,.json" aria-label="選擇 SPX 報價檔">
      <button id="watch" class="accent" hidden>追蹤報價檔 ↻</button>
      <button id="clear-chain" class="accent" hidden>停止並清除</button>
      <p id="file-status" class="note" role="status"></p><div id="chain-view"></div></article>`;
  connectChain();
}
function paintOptions(snapshot, dateLabel) {
  const futures = snapshot?.positions?.rows[0],
    combined = snapshot?.combined?.rows[0];
  const zone = $('#equivalent');
  if (!futures || !combined || futures[0] !== combined[0] || combined[1] < futures[1]) {
    zone.textContent = `暫不計算差額。期貨 ${dateLabel('positions')}，合併 ${dateLabel('combined')}`;
    return;
  }
  const fallback = snapshot.positions.fallback || snapshot.combined.fallback;
  zone.innerHTML = `<p class="sub compact">${dateLabel('combined')}${fallback && !snapshot.combined.fallback ? ' · 期貨沿用前次' : ''}</p>
    <strong class="big accent">${signed(combined[3] - futures[3], 0)}</strong>
    <span class="note">槓桿基金 · 選擇權淨部位（期貨等值口數）</span>
    <div class="scroll"><table><thead><tr><th>部位</th><th>純期貨</th><th>合併</th><th>差額</th></tr></thead><tbody>
    ${['未平倉量', '資管淨倉', '槓桿基金淨倉'].map((label, i) => `<tr><th>${label}</th><td>${fmt(futures[i + 1], 0)}</td><td>${fmt(combined[i + 1], 0)}</td><td>${signed(combined[i + 1] - futures[i + 1], 0)}</td></tr>`).join('')}
    </tbody></table></div>`;
}

// Cboe's export has one paired contract per line. Reject malformed or shifted columns.
function csvLine(line) {
  const fields = [];
  let value = '',
    quoted = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (ch === '"') {
      if (quoted && line[i + 1] === '"') {
        value += '"';
        i++;
      } else quoted = !quoted;
    } else if (ch === ',' && !quoted) {
      fields.push(value.trim());
      value = '';
    } else value += ch;
  }
  if (quoted) throw Error();
  return [...fields, value.trim()];
}
function quoteNumber(value) {
  if (['', '-', '--', 'N/A'].includes(value)) return null;
  if (!/^(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$/.test(value)) throw Error();
  const number = Number(value.replaceAll(',', ''));
  if (!Number.isFinite(number)) throw Error();
  return number;
}
function parseQuotes(text) {
  const lines = text.trim().split(/\r?\n/).filter(Boolean);
  const side = 'last sale,net,bid,ask,volume,iv,delta,gamma,open interest';
  if (
    lines.length < 4 ||
    !/(?:\bSPX\b|S&P 500|Standard & Poor'?s 500)/i.test(csvLine(lines[0])[0]) ||
    !/^Date:/i.test(csvLine(lines[1])[0]) ||
    csvLine(lines[2]).join(',').toLowerCase() !== `expiration date,calls,${side},strike,puts,${side}`
  )
    throw Error();
  const groups = new Map();
  for (const line of lines.slice(3)) {
    const r = csvLine(line),
      strike = quoteNumber(r[11]);
    const m = /^(SPXW?)(\d{6})C(\d{8})$/.exec(r[1]);
    if (
      !m ||
      r.length !== 22 ||
      !strike ||
      Number(m[3]) / 1000 !== strike ||
      r[12] !== r[1].replace('C', 'P')
    )
      throw Error();
    const day = '20' + m[2].slice(0, 2) + '-' + m[2].slice(2, 4) + '-' + m[2].slice(4);
    if (new Date(day).toISOString().slice(0, 10) !== day || Date.parse(r[0] + ' UTC') !== Date.parse(day))
      throw Error();
    const key = day + ' ' + m[1];
    if (!groups.has(key)) groups.set(key, new Map());
    const group = groups.get(key);
    if (group.has(strike)) throw Error();
    const quote = (offset) => {
      const [bid, ask, oi, gamma] = [3, 4, 9, 8].map((i) => quoteNumber(r[offset + i]));
      const raw = r[offset + 6],
        vol = quoteNumber(raw.replace(/%$/, ''));
      if ((bid !== null && ask !== null && bid > ask) || (oi !== null && !Number.isSafeInteger(oi)))
        throw Error();
      return [bid, ask, oi, vol === null ? null : vol * (raw.endsWith('%') ? 1 : 100), gamma];
    };
    group.set(strike, [...quote(1), ...quote(12)]);
  }
  return groups;
}
function renderChain(zone, groups) {
  const previous = $('#expiry')?.value,
    target = $('#strike-input')?.value;
  const scroll = zone.querySelector('.scroll')?.scrollTop;
  zone.innerHTML = `<div class="row compact"><label>到期日 <select id="expiry"></select></label>
      <label>定位履約價 <input id="strike-input" type="number" min="0" step="any"></label></div>
      <div class="scroll"><table><thead><tr><th>履約價</th>${['Call', 'Put'].map((side) => ['Bid', 'Ask', 'OI', 'IV %', 'Gamma'].map((k) => `<th>${side} ${k}</th>`).join('')).join('')}</tr></thead>
      <tbody id="quotes-body"></tbody></table></div>`;
  const select = $('#expiry'),
    search = $('#strike-input');
  for (const name of [...groups.keys()].sort()) select.add(new Option(name, name));
  if (groups.has(previous)) select.value = previous;
  if (target) search.value = target;
  function show(event) {
    const group = groups.get(select.value),
      strikes = [...group.keys()].sort((a, b) => a - b);
    const target = search.valueAsNumber;
    const selected = Number.isFinite(target)
      ? strikes.reduce((a, b) => (Math.abs(a - target) <= Math.abs(b - target) ? a : b))
      : null;
    $('#quotes-body').innerHTML = strikes
      .map(
        (k) =>
          `<tr class="${k === selected ? 'chosen' : ''}"><th>${k}</th>${group
            .get(k)
            .map((v, i) => `<td>${v === null ? '—' : fmt(v, [2, 2, 0, 2, 6][i % 5])}</td>`)
            .join('')}</tr>`,
      )
      .join('');
    if (event) $('#quotes-body .chosen')?.scrollIntoView({ block: 'nearest' });
  }
  select.onchange = search.onchange = show;
  show();

  if (scroll && select.value === previous) zone.querySelector('.scroll').scrollTop = scroll;
}

function jsonChain(snapshot) {
  const { timestamp, data } = snapshot;
  if (
    !/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?$/.test(timestamp) ||
    !['SPX', '_SPX'].includes(data.symbol) ||
    !Array.isArray(data.options) ||
    !data.options.length
  )
    throw Error();
  const time = Date.parse(timestamp.replace(' ', 'T') + (/(Z|[+-]\d\d:\d\d)$/.test(timestamp) ? '' : 'Z'));
  const groups = new Map();
  for (const record of data.options) {
    const m = /^(SPXW?)(\d\d)(\d\d)(\d\d)([CP])(\d{8})$/.exec(record.option);
    if (!m) throw Error();
    const expiry = `20${m[2]}-${m[3]}-${m[4]}`,
      strike = Number(m[6]) / 1000;
    if (new Date(expiry).toISOString().slice(0, 10) !== expiry || !strike) throw Error();
    const key = expiry + ' ' + m[1];
    if (!groups.has(key)) groups.set(key, new Map());
    const group = groups.get(key),
      pair = group.get(strike) ?? Array(10).fill(null);
    const { bid, ask, open_interest: oi, iv, gamma } = record;
    if (
      [bid, ask, oi, iv, gamma].some((v) => v != null && (!Number.isFinite(v) || v < 0)) ||
      (oi != null && !Number.isSafeInteger(oi)) ||
      !Number.isFinite(bid) ||
      !Number.isFinite(ask) ||
      bid > ask
    )
      throw Error();
    const offset = m[5] === 'C' ? 0 : 5;
    if (pair[offset] !== null) throw Error();
    pair.splice(offset, 5, bid, ask, oi ?? null, iv == null ? null : iv * 100, gamma ?? null);
    group.set(strike, pair);
  }
  return { groups, time };
}
function readChain(text) {
  if (text.trimStart().startsWith('{')) return jsonChain(JSON.parse(text));
  const groups = parseQuotes(text);
  const stamp = csvLine(text.trim().split(/\r?\n/, 2)[1])[0]
    .replace(/^Date:\s*/i, '')
    .replace(/,\s*/g, ' ');
  // Require the explicit Eastern offset for ambiguous clock times.
  if (!/ (EDT|EST)$/i.test(stamp)) throw Error();
  return { groups, time: Date.parse(stamp.replace(/ EDT$/i, ' -0400').replace(/ EST$/i, ' -0500')) };
}

let releaseChain;
function connectChain() {
  const input = $('#contracts'),
    watch = $('#watch'),
    clear = $('#clear-chain');
  const zone = $('#chain-view'),
    status = $('#file-status');
  const url = $('meta[name="spx-public-feed"]')?.content;
  let timer,
    version = 0,
    lastTime = 0,
    caption = '',
    reading = false;
  function reset() {
    version++;
    clearInterval(timer);
    lastTime = 0;
    caption = '';
    reading = false;
    zone.replaceChildren();
    clear.hidden = true;
    status.textContent = '';
  }
  function connect(label, source, delay) {
    reset();
    const current = version;
    clear.hidden = false;
    async function update() {
      if (reading || current !== version || !zone.isConnected || document.hidden) return;
      reading = true;
      try {
        const file = await source();
        if (!file.size || file.size > 12 * 1024 * 1024) throw Error();
        const text = await file.text();
        if (current !== version || !zone.isConnected) return;
        const { groups, time } = readChain(text);
        if (!Number.isFinite(time) || time < lastTime || time > Date.now() + 300000) throw Error();
        let total = 0,
          valid = 0;
        for (const group of groups.values())
          for (const pair of group.values())
            for (const k of [0, 5]) {
              if (pair[k] !== null || pair[k + 1] !== null) total++;
              if (pair[k] > 0 && pair[k + 1] >= pair[k]) valid++;
            }
        if (!valid) throw Error();
        const stale = Date.now() - time > 86400000;
        caption = `${label} · ${new Date(time).toISOString().slice(0, 19).replace('T', ' ')} UTC · ${groups.size} 組到期系列 · 有效雙向報價 ${fmt(valid, 0)} / ${fmt(total, 0)}${stale ? ' · 超過一天，僅供歷史檢視' : ''}`;
        status.textContent = caption;
        if (time !== lastTime) renderChain(zone, groups);
        lastTime = time;
      } catch {
        if (current === version)
          status.textContent = caption
            ? '更新失敗，保留前次 · ' + caption
            : '無法讀取有效 SPX 雙向報價。請核對格式、時間與權限。';
      } finally {
        if (current === version) reading = false;
      }
    }
    if (delay) timer = setInterval(update, delay);
    update();
  }
  clear.onclick = () => {
    reset();
    input.value = '';
  };
  input.onchange = () => {
    const file = input.files[0];
    if (file) connect('單次快照', () => file, 0);
  };
  watch.hidden = !window.showOpenFilePicker;
  watch.onclick = async () => {
    try {
      const [handle] = await window.showOpenFilePicker({
        multiple: false,
        types: [{ description: 'SPX', accept: { 'text/csv': ['.csv'], 'application/json': ['.json'] } }],
      });
      if (!zone.isConnected) return;
      input.value = '';
      connect('本機追蹤 · 每 60 秒檢查', () => handle.getFile(), 60000);
    } catch (e) {
      if (e.name !== 'AbortError') status.textContent = '未能開啟檔案。' + caption;
    }
  };
  releaseChain = reset;
  if (!url) {
    status.textContent = '尚無授權公開的自動報價鏈。可開啟交易所報價頁，或選取本機檔案。';
    return;
  }
  connect(
    '授權公開來源 · 每 15 分鐘檢查',
    async () => {
      const response = await fetch(url, {
        cache: 'no-store',
        credentials: 'omit',
        redirect: 'error',
        referrerPolicy: 'no-referrer',
        signal: AbortSignal.timeout(15000),
      });
      if (!response.ok) throw Error();
      return response.blob();
    },
    900000,
  );
}
