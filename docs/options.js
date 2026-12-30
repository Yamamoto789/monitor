'use strict';
let riskSummary, riskBaseline, riskTimeout, riskRates;
function surfaceTable(summary) {
    if (!summary.surface?.length)
        return '';
    const when = summary.rateDate ? '美債期限插值 · ' + summary.rateDate : '無合用的歷史曲線 · 暫用 4.5%';
    const rows = summary.surface
        .map(([key, rate, ...ivs]) => `<tr><th>${key}</th><td>${fmt(rate * 100, 2)}%</td>${ivs.map((iv) => `<td>${iv === null ? '—' : fmt(iv * 100, 2) + '%'}</td>`).join('')}</tr>`)
        .join('');
    return `<details class="note compact"><summary>IV 曲面與利率期限結構 · ${when}</summary>
  <p>各欄為履約價相對遠期的比例。價外 Put 與 Call 依對數履約價插值，跨度超過 3% 或缺邊留空。美債票面殖利率作折現代理。</p>
  <div class="scroll"><table><thead><tr><th>到期系列</th><th>年利率</th><th>90%</th><th>95%</th><th>平價</th><th>105%</th><th>110%</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
}
const billions = (n) => fmt(n / 1e9, 3);
function riskPanel(summary, baseline, selected = 0) {
    if (!summary)
        return '';
    const { time, coverage, used, count, curves, groups, solved } = summary;
    const base = Array.isArray(baseline?.rows) ? baseline.rows.at(-1) : null;
    const scores = SpxRisk.overlay(summary, baseline);
    const local = SpxRisk.local(summary, summary.local);
    const missing = (summary.local?.missing ?? []).map((k) => ({
        cta: 'CTA',
        leveraged_etf_current_day: 'ETF 再平衡',
        liquidity: '流動性',
        momentum_unwind: '動能',
        leadership_rotation: '板塊輪動',
        leverage_stock: '槓桿存量',
    }[k] ?? '缺項'));
    const row = curves[selected + 3], score = scores?.[selected + 3];
    const valid = used > 0 && row.call + row.put > 0;
    const stats = [
        ['淨 GEX', valid ? billions(row.call - row.put) : '—', '十億美元 / 1%'],
        ['Call GEX', valid ? billions(row.call) : '—', '假設多頭'],
        ['Put GEX', valid ? billions(-row.put) : '—', '假設空頭'],
        [
            '盤中七因子＋GEX',
            score ? fmt(score.score, 2) : '—',
            score ? '未含 GEX ' + fmt(score.base, 2) : '未併入評分',
        ],
    ];
    const unavailable = !summary.eligible
        ? '報價或 OI 覆蓋不足'
        : summary.synchronized && Date.now() > SpxRisk.expiresAt(summary)
            ? '授權鏈或指數超過 60 秒，僅顯示快照'
            : Date.now() - time > 1800000
                ? '報價超過 30 分鐘，僅顯示歷史估算'
                : !baseline?.intraday || baseline.fallback
                    ? '等待上一交易日的完整七因子資料'
                    : !summary.indices
                        ? '缺少同步的 SPX 與 VIX 指數，請使用盤中自動同步'
                        : '指數與期權時間差超過 60 秒、已過期或交易日不符';
    const when = new Date(time).toISOString().slice(0, 19).replace('T', ' ');
    return `<div class="risk">
    <div class="row"><h2>SPX 報價鏈 · ${selected ? (selected > 0 ? '+' : '') + selected + '% 情境' : '基準'}</h2>
      <span class="note">${when} UTC</span></div>
    <div class="risk-stats">${stats.map(([label, value, unit]) => `<div><span>${label}</span><b>${value}</b><small>${unit}</small></div>`).join('')}</div>
    <p class="note">IV 與 Gamma 可解 ${fmt(used, 0)} / ${fmt(count, 0)} 份 · OI 覆蓋 ${fmt(100 * coverage, 1)}% · ${solved} / ${groups} 組系列</p>
    ${score
        && summary.indices?.Trade?.SPX && summary.indices.Trade.VIX && base && baseline?.intraday
        ? `<p class="note compact" id="alignment">${summary.synchronized ? '授權快照' : '延遲行情'} · 盤中同步 · SPX ${fmt(Number(summary.indices.Trade.SPX.price), 2)} · VIX ${fmt(Number(summary.indices.Trade.VIX.price), 2)} · 兩指數與鏈最新價相差至多 ${Math.ceil(score.skew / 1000)} 秒</p>
    <p class="note compact">沿用 ${base[0]} 收盤的動能、輪動、板塊廣度與槓桿存量 · 融資利差 ${baseline.intraday.fundingDay}。盤中重算 CTA ${fmt(score.cta, 2)}、ETF 再平衡 ${fmt(score.etf, 2)}、VIX 分位 ${fmt(score.vol, 2)}。Put 曝險占比 ${fmt(score.share, 1)}% · 第七因子 ${fmt(score.old, 2)} → ${fmt(score.forced, 2)}。</p>`
        : `<p class="note compact">${unavailable}，不調整七因子。</p>`}
    ${summary.local !== undefined ? `<p class="note compact">${local && summary.local ? `本機 ${7 - missing.length}/7 項 ${summary.local.date}${missing.length ? '（缺 ' + missing.join('、') + '）' : ''} · 第七項有效權重 ${fmt(summary.local.weight * 100, 1)}% · ${fmt(local.base, 2)} → ${fmt(local.score, 2)}（原第七項 75% ＋ Put 曝險占比 25%）` : '本機基準或第七項缺失、時間不符，暫停本機版試算。'}</p>` : ''}
    ${valid
        ? `<div class="scroll"><table><thead><tr><th>變動</th><th>淨 GEX（十億美元）</th>${scores ? '<th>盤中基準</th><th>含 GEX</th><th>差額</th>' : ''}</tr></thead><tbody>${curves
            .map((c, i) => {
            const r = scores?.[i];
            return `<tr class="${c.shock === selected ? 'chosen' : ''}"><th>${c.shock}%</th><td>${billions(c.call - c.put)}</td>${r ? `<td>${fmt(r.base, 2)}</td><td>${fmt(r.score, 2)}</td><td>${r.score > r.base ? '+' : ''}${fmt(r.score - r.base, 2)}</td>` : ''}</tr>`;
        })
            .join('')}</tbody></table></div>`
        : ''}
    ${surfaceTable(summary)}
    <details class="note compact"><summary>反推方法與限制</summary>
      逐系列以近價平 Call／Put 中價推算遠期，按各到期日的利率用 Black–76 反推年化 IV 與遠期 Gamma。排除過期、零買價、相對價差超過 50%、落後鏈內最新報價逾 ${summary.synchronized ? '60 秒' : '15 分鐘'}或無解的合約。
      GEX 按每份 100 美元、遠期平移 1% 估算。Call 正、Put 負只是假設，OI 無法確認做市商方向。各情境固定 IV 與 OI，按相同比例移動遠期與盤中 SPX，VIX 固定。
      盤中第七因子用重算後的三項和 Put 絕對曝險占比等權平均，總權重仍為 10%。此試算未回測，不改動原始歷史分數。
    </details></div>`;
}
function paintRisk() {
    const target = $('#chain-risk');
    if (target) {
        const opened = [...target.querySelectorAll('details')].map((d) => d.open);
        target.innerHTML = riskPanel(riskSummary, riskBaseline, Number(target.dataset.shock || 0));
        target.querySelectorAll('details').forEach((d, i) => {
            d.open = !!opened[i];
        });
    }
}
function setSummary(summary) {
    riskSummary = summary;
    clearTimeout(riskTimeout);
    if (summary) {
        const remaining = (summary.local ? summary.time + 3600000 : SpxRisk.expiresAt(summary)) + 1 - Date.now();
        if (remaining > 0)
            riskTimeout = setTimeout(paintRisk, remaining);
    }
    paintRisk();
}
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
    <article id="connections"></article>
    <article id="quotes"><div class="row"><h2>SPX / SPXW · 逐履約價報價</h2>
      <a class="accent" href="https://www.cboe.com/delayed_quotes/spx/quote_table">開啟 Cboe 報價鏈 ↗</a></div>
      <p class="note compact" id="auto-note">瀏覽器直接向 <a href="https://demo.dxfeed.com/webservice/rest-demo.jsp">dxFeed 測試服務</a>查詢延遲買賣價與未平倉量。優先核對 Cboe C1，缺報價時可切換至完整的 OCC 清單範圍。行情約延遲 15 分鐘。每 30 秒更新（省流量或 2G／3G 連線為 5 分鐘），每 15 分鐘重查 C1 全目錄及 OI，離頁暫停。當日新掛牌合約可能尚未收錄。</p>
      <label class="note">全鏈更新 <select id="pace"><option value="30">每 30 秒</option><option value="60">每分鐘</option><option value="300">每 5 分鐘</option><option value="900">每 15 分鐘</option></select></label>
      <button class="accent" id="start-direct">重新同步全鏈</button>
      <button id="clear-chain" class="accent" hidden>停止並清除</button>
      <p id="quote-age" class="note compact"></p>
      <p id="file-status" class="note" role="status"></p>
      <details class="personal"><summary>其他資料來源與本機檔案</summary>
      <p class="note compact"><a href="https://github.com/Yamamoto789/monitor#spx-sync">本機同步設定 ↗</a> · 支援 dxFeed 延遲測試檔、ThetaData 報價、OCC 清單（僅 OI）及 Cboe 格式 CSV 或 JSON。追蹤模式會重讀指定檔案，離開此頁即停止，檔案不會上傳。</p>
      <p class="note compact">載入 dxFeed 測試檔即可反推 IV、Gamma、GEX。盤中七因子可用延遲自動同步，或讀取同時含 SPX、VIX 的授權鏈。後者三項時間須在最近 60 秒內。離頁僅保留本分頁的彙總結果。<a class="accent" href="http://127.0.0.1:8788/spx-test" target="_blank" rel="noopener noreferrer">已啟動本機監控台？開啟自動試算 ↗</a></p>
      <div id="occ-extension" class="personal" hidden>
        <button class="accent" id="occ-auto">自動同步 OCC 與延遲報價</button>
        <p class="note compact">擴充功能直接向 OCC 取得清單與 OI，再向 dxFeed 查詢代碼。啟用後在本分頁回到期權頁即自動開始，每 15 分鐘更新。停止並清除可取消。</p>
      </div>
      <p class="note compact" id="occ-install">備用 OCC 來源 · <a class="accent" href="./occ-monitor.zip" download>下載 Chrome 選用擴充套件</a> · <a href="https://github.com/Yamamoto789/monitor#occ-auto">安裝方式與權限</a></p>
      <details class="personal"><summary>手動選取 OCC 清單</summary>
        <p class="note compact">先<a class="accent" target="_blank" rel="noreferrer" href="https://marketdata.theocc.com/series-search?symbolType=U&amp;symbol=SPX">下載今天的 OCC SPX 清單 ↗</a>，再選取原始文字檔。只將合約代碼送至 <a href="https://kb.dxfeed.com/en/getting-started.html">dxFeed 測試服務</a>，不傳送檔案或持倉量。測試期間每 15 分鐘更新延遲買賣價，清單及 OI 沿用選檔內容，紐約換日後請重新下載。覆蓋率僅相對該檔。</p>
        <label>選取 OCC 清單並開始測試 <input id="occ-test" type="file"></label>
      </details>
      </details>
      <input type="file" id="contracts" accept=".csv,.json" aria-label="選擇 SPX 報價檔">
      <button id="watch" class="accent" hidden>追蹤報價檔 ↻</button>
      <div id="chain-risk"></div>
      <div id="focus" hidden><div class="row"><b></b><small></small></div><span></span><span></span></div>
      <div id="chain-view"></div></article>`;
    connectChain();
    if (riskSummary)
        $('#clear-chain').hidden = false;
}
function paintOptions(snapshot, dateLabel) {
    riskBaseline = snapshot?.seven;
    riskRates = snapshot?.rates?.curves;
    paintRisk();
    const futures = snapshot?.positions?.rows[0], combined = snapshot?.combined?.rows[0];
    const zone = $('#equivalent');
    if (!futures || !combined || futures[0] !== combined[0] || combined[1] < futures[1]) {
        zone.textContent = `暫不計算差額。期貨 ${dateLabel('positions')}，合併 ${dateLabel('combined')}`;
        return;
    }
    const fallback = snapshot.positions?.fallback || snapshot.combined?.fallback;
    zone.innerHTML = `<p class="sub compact">${dateLabel('combined')}${fallback && !snapshot.combined?.fallback ? ' · 期貨沿用前次' : ''}</p>
    <strong class="big accent">${signed(combined[3] - futures[3], 0)}</strong>
    <span class="note">槓桿基金 · 選擇權淨部位（期貨等值口數）</span>
    <div class="scroll"><table><thead><tr><th>部位</th><th>純期貨</th><th>合併</th><th>差額</th></tr></thead><tbody>
    ${['未平倉量', '資管淨倉', '槓桿基金淨倉'].map((label, i) => `<tr><th>${label}</th><td>${fmt(Number(futures[i + 1]), 0)}</td><td>${fmt(Number(combined[i + 1]), 0)}</td><td>${signed(Number(combined[i + 1]) - Number(futures[i + 1]), 0)}</td></tr>`).join('')}
    </tbody></table></div>`;
}
// Cboe's export has one paired contract per line. Reject malformed or shifted columns.
function csvLine(line) {
    const fields = [];
    let value = '', quoted = false;
    for (let i = 0; i < line.length; i++) {
        const ch = line[i];
        if (ch === '"') {
            if (quoted && line[i + 1] === '"') {
                value += '"';
                i++;
            }
            else
                quoted = !quoted;
        }
        else if (ch === ',' && !quoted) {
            fields.push(value.trim());
            value = '';
        }
        else
            value += ch;
    }
    if (quoted)
        throw Error();
    return [...fields, value.trim()];
}
function quoteNumber(value) {
    if (['', '-', '--', 'N/A'].includes(value))
        return null;
    if (!/^(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$/.test(value))
        throw Error();
    const number = Number(value.replaceAll(',', ''));
    if (!Number.isFinite(number))
        throw Error();
    return number;
}
function parseQuotes(text) {
    const lines = text.trim().split(/\r?\n/).filter(Boolean);
    const side = 'last sale,net,bid,ask,volume,iv,delta,gamma,open interest';
    if (lines.length < 4 ||
        !/(?:\bSPX\b|S&P 500|Standard & Poor'?s 500)/i.test(csvLine(lines[0])[0]) ||
        !/^Date:/i.test(csvLine(lines[1])[0]) ||
        csvLine(lines[2]).join(',').toLowerCase() !== `expiration date,calls,${side},strike,puts,${side}`)
        throw Error();
    const groups = new Map();
    for (const line of lines.slice(3)) {
        const r = csvLine(line), strike = quoteNumber(r[11]);
        const m = /^(SPXW?)(\d{6})C(\d{8})$/.exec(r[1]);
        if (!m ||
            r.length !== 22 ||
            !strike ||
            Number(m[3]) / 1000 !== strike ||
            r[12] !== r[1].replace('C', 'P'))
            throw Error();
        const day = '20' + m[2].slice(0, 2) + '-' + m[2].slice(2, 4) + '-' + m[2].slice(4);
        if (new Date(day).toISOString().slice(0, 10) !== day || Date.parse(r[0] + ' UTC') !== Date.parse(day))
            throw Error();
        const key = day + ' ' + m[1];
        if (!groups.has(key))
            groups.set(key, new Map());
        const group = groups.get(key);
        if (group.has(strike))
            throw Error();
        const quote = (offset) => {
            const [bid, ask, oi, gamma] = [3, 4, 9, 8].map((i) => quoteNumber(r[offset + i]));
            const raw = r[offset + 6], vol = quoteNumber(raw.replace(/%$/, ''));
            if ((bid !== null && ask !== null && bid > ask) || (oi !== null && !Number.isSafeInteger(oi)))
                throw Error();
            return [bid, ask, oi, vol === null ? null : vol * (raw.endsWith('%') ? 1 : 100), gamma];
        };
        group.set(strike, [...quote(1), ...quote(12)]);
    }
    return groups;
}
function renderChain(zone, { groups, inventory, theta, intraday, dx }, series, choose) {
    const columns = dx
        ? ['Bid', 'Ask', 'OI', 'IV %', '遠期 Gamma', 'GEX 百萬美元', '買價 UTC', '賣價 UTC']
        : inventory
            ? ['OI']
            : intraday
                ? ['Bid', 'Ask', '時間 UTC']
                : theta
                    ? ['Bid', 'Ask']
                    : ['Bid', 'Ask', 'OI', 'IV %', 'Gamma'];
    const fields = dx
        ? [0, 1, 2, 3, 4, 5, 10, 12]
        : inventory
            ? [2]
            : intraday
                ? [0, 1, 10]
                : theta
                    ? [0, 1]
                    : [0, 1, 2, 3, 4];
    function cells(pair, offset, greek) {
        return fields
            .map((i) => {
            if (dx && i >= 3 && i <= 5) {
                if (!greek)
                    return '<td>—</td>';
                return ('<td>' + fmt([greek.iv * 100, greek.gamma, greek.gex / 1e6][i - 3], [2, 7, 3][i - 3]) + '</td>');
            }
            const value = pair[i >= 10 ? i + offset / 5 : offset + i];
            if (value == null)
                return '<td>—</td>';
            if (i >= 10) {
                const iso = new Date(value).toISOString();
                const old = Date.now() - value > 1800000;
                const stamp = dx ? iso.slice(5, 19).replace('T', ' ') : iso.slice(11, 19);
                return `<td title="${iso}">${stamp}${old && dx ? ' *' : ''}</td>`;
            }
            return '<td>' + fmt(value, [2, 2, 0, 2, 6][i]) + '</td>';
        })
            .join('');
    }
    const previous = $('#expiry')?.value, target = $('#strike-input')?.value;
    const scroller = zone.querySelector('.scroll');
    const focused = document.activeElement === $('#strike-input');
    const scroll = scroller?.scrollTop, left = scroller?.scrollLeft;
    zone.innerHTML = `<div class="row compact"><label>到期日 <select id="expiry"></select></label>
      <label>定位履約價 <input id="strike-input" type="number" min="0" step="any"></label></div>
      <p class="note" id="expiry-risk"></p><div class="scroll"><table><thead><tr><th>履約價</th>${['Call', 'Put'].map((side) => columns.map((k) => `<th>${side} ${k}</th>`).join('')).join('')}</tr></thead>
      <tbody id="quotes-body"></tbody></table></div>`;
    const select = $('#expiry'), search = $('#strike-input');
    for (const name of [...groups.keys()].sort())
        select.add(new Option(name, name));
    if (groups.has(previous))
        select.value = previous;
    if (target)
        search.value = target;
    function show(event) {
        const group = groups.get(select.value), strikes = [...group.keys()].sort((a, b) => a - b);
        const target = search.valueAsNumber;
        const selected = Number.isFinite(target)
            ? strikes.reduce((a, b) => (Math.abs(a - target) <= Math.abs(b - target) ? a : b))
            : null;
        const detail = series?.get(select.value);
        const near = detail && strikes.reduce((a, b) => (Math.abs(a - detail.f) < Math.abs(b - detail.f) ? a : b));
        if (choose)
            choose(select.value, selected ?? near ?? strikes[Math.floor(strikes.length / 2)]);
        $('#expiry-risk').textContent = dx
            ? detail
                ? `本系列隱含遠期 ${fmt(detail.f, 2)} · 利率 ${fmt(detail.rate * 100, 2)}% · 淨 GEX ${fmt(detail.net / 1e6, 2)} 百萬美元 / 1% · ${detail.used} 份可解`
                : '本系列有效報價不足或已結算'
            : '';
        $('#quotes-body').innerHTML = strikes
            .map((k) => {
            const pair = group.get(k), legs = detail?.strikes.get(k);
            return `<tr class="${k === selected ? 'chosen' : ''}"><th>${k}</th>${cells(pair, 0, legs?.[0])}${cells(pair, 5, legs?.[1])}</tr>`;
        })
            .join('');
        if (event)
            $('#quotes-body .chosen')?.scrollIntoView({ block: 'nearest' });
        if (near !== undefined && !selected) {
            const nearest = near;
            const tr = $('#quotes-body').rows[strikes.indexOf(nearest)];
            const scroller = zone.querySelector('.scroll');
            scroller.scrollTop +=
                tr.getBoundingClientRect().top - scroller.getBoundingClientRect().top - scroller.clientHeight / 2;
        }
    }
    select.onchange = search.onchange = show;
    show();
    if (scroll != null && select.value === previous)
        zone.querySelector('.scroll').scrollTo(left ?? 0, scroll);
    if (focused)
        search.focus({ preventScroll: true });
}
function jsonChain(snapshot) {
    const { timestamp, data } = snapshot;
    if (!/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?$/.test(timestamp) ||
        !['SPX', '_SPX'].includes(data.symbol) ||
        !Array.isArray(data.options) ||
        !data.options.length)
        throw Error();
    const time = Date.parse(timestamp.replace(' ', 'T') + (/(Z|[+-]\d\d:\d\d)$/.test(timestamp) ? '' : 'Z'));
    const groups = new Map();
    const licensed = snapshot.source === 'licensed-spx-v1';
    const dx = snapshot.source === 'dxfeed-demo' || licensed;
    let priced = 0, zeroBid = 0, old = 0;
    const inventory = snapshot.source === 'occ-series';
    const intraday = snapshot.source === 'theta-snapshot';
    const theta = intraday || snapshot.source === 'theta-eod';
    const seen = new Set();
    let latest = 0;
    for (const record of data.options) {
        if (typeof record.option !== 'string' || seen.has(record.option))
            throw Error();
        seen.add(record.option);
        const m = /^(SPXW?)(\d\d)(\d\d)(\d\d)([CP])(\d{8})$/.exec(record.option);
        if (!m)
            throw Error();
        const expiry = `20${m[2]}-${m[3]}-${m[4]}`, strike = Number(m[6]) / 1000;
        if (new Date(expiry).toISOString().slice(0, 10) !== expiry || !strike)
            throw Error();
        const key = expiry + ' ' + m[1];
        if (!groups.has(key))
            groups.set(key, new Map());
        const group = groups.get(key), pair = group.get(strike) ?? Array(10).fill(null);
        const { bid, ask, open_interest: oi, iv, gamma } = record;
        if ([bid, ask, oi, iv, gamma].some((v) => v != null && (!Number.isFinite(v) || v < 0)) ||
            (oi != null && !Number.isSafeInteger(oi)) ||
            (!dx &&
                (inventory
                    ? oi == null || bid != null || ask != null || iv != null || gamma != null
                    : !(theta && bid === null && ask === null) &&
                        (bid == null || ask == null || !Number.isFinite(bid) || !Number.isFinite(ask) || bid > ask))))
            throw Error();
        const offset = m[5] === 'C' ? 0 : 5;
        if (dx) {
            if (oi == null || (bid != null && ask != null && bid > ask))
                throw Error();
            const { bid_time: bt, ask_time: at } = record;
            for (const [price, stamp, index] of [
                [bid, bt, 10],
                [ask, at, 12],
            ]) {
                if (price === null && stamp === null)
                    continue;
                if (stamp == null || !Number.isFinite(price) || !Number.isSafeInteger(stamp) || stamp <= 0 || stamp > time)
                    throw Error();
                pair[index + offset / 5] = stamp;
                latest = Math.max(latest, stamp);
            }
            if (bid != null && ask != null && ask > 0 && bt != null && at != null) {
                priced++;
                if (bid === 0)
                    zeroBid++;
                if (Date.now() - Math.min(bt, at) > 1800000)
                    old++;
            }
        }
        if (intraday) {
            const stamp = Date.parse(record.quoted_at ?? '');
            if (!Number.isFinite(stamp) || stamp > time || time - stamp >= 86400000)
                throw Error();
            latest = Math.max(latest, stamp);
            pair[10 + offset / 5] = stamp;
        }
        pair.splice(offset, 5, bid ?? null, ask ?? null, oi ?? null, iv == null ? null : iv * 100, gamma ?? null);
        group.set(strike, pair);
    }
    if ((intraday || dx) && latest !== time)
        throw Error();
    if (dx &&
        (snapshot.coverage?.requested !== seen.size ||
            snapshot.coverage.priced !== priced ||
            snapshot.coverage.valid !== priced - zeroBid ||
            snapshot.coverage.received < priced ||
            !Number.isInteger(snapshot.coverage.received) ||
            snapshot.coverage.received > seen.size))
        throw Error();
    const origin = dx
        ? licensed
            ? '授權鏈 · 最新一側'
            : 'dxFeed 延遲測試 · 最新一側'
        : inventory
            ? 'OCC 清單 · 僅未平倉量，無買賣價 · 擷取於'
            : theta
                ? intraday
                    ? 'ThetaData 盤中 · 最新一筆'
                    : 'ThetaData 日終 · 報告產生於'
                : '';
    return {
        groups,
        time,
        inventory,
        theta,
        intraday,
        origin,
        dx,
        licensed,
        indices: licensed ? snapshot.indices : undefined,
        directoryDate: snapshot.directoryDate,
        local: snapshot.local_baseline,
        priced,
        zeroBid,
        old,
        count: seen.size,
        verified: theta && snapshot.verified === true,
    };
}
async function calculateChain(signal, progress, cache, rates, pricing) {
    const snapshot = await DelayedTest.automatic(signal, progress, cache);
    const chain = jsonChain(snapshot);
    chain.c1Count = snapshot.c1Count;
    // WebAssembly loads concurrently with the catalog and quotes, once per worker.
    return { chain, result: SpxRisk.analyze(chain, rates, await pricing) };
}
function readChain(text) {
    if (text.trimStart().startsWith('{'))
        return jsonChain(JSON.parse(text));
    const groups = parseQuotes(text);
    const stamp = csvLine(text.trim().split(/\r?\n/, 2)[1])[0]
        .replace(/^Date:\s*/i, '')
        .replace(/,\s*/g, ' ');
    // Require the explicit Eastern offset for ambiguous clock times.
    if (!/ (EDT|EST)$/i.test(stamp))
        throw Error();
    return { groups, count: [...groups.values()].reduce((n, group) => n + 2 * group.size, 0), priced: 0, time: Date.parse(stamp.replace(/ EDT$/i, ' -0400').replace(/ EST$/i, ' -0500')) };
}
// The live connection and the connection test accept a chain by the same rules.
function chainFacts({ groups }) {
    let total = 0, valid = 0;
    for (const group of groups.values())
        for (const pair of group.values())
            for (const k of [0, 5]) {
                total++;
                const bid = pair[k], ask = pair[k + 1];
                if (bid != null && ask != null && bid > 0 && ask >= bid)
                    valid++;
            }
    const roots = [...new Set([...groups.keys()].map((key) => key.split(' ')[1]))].sort();
    return { total, valid, roots };
}
function chainProblem(chain, { valid, roots }, publicFeed, now = Date.now()) {
    const { time, inventory, theta, dx, licensed } = chain;
    if (publicFeed && (inventory || theta || (dx && !licensed) || (licensed && chain.priced !== chain.count)))
        return '網站授權來源不接受個人檔案格式或不完整的報價鏈';
    if (!Number.isFinite(time) || time > now + 300000 || (licensed && chain.indices && time > now))
        return '資料時間無效或晚於現在';
    if (!inventory && !valid)
        return '沒有任何有效雙向報價';
    if ((theta || inventory || dx) && roots.length !== 2)
        return '缺少 SPX 或 SPXW 其中一個系列';
}
// connections.js is loaded only by the Pages site. The worker, CLI and local test page run without it.
const connectionPanel = typeof ConnectionSettings === 'undefined' ? undefined : ConnectionSettings;
let releaseChain, directPaused = false;
function connectChain(localSource) {
    const input = $('#contracts'), watch = $('#watch'), clear = $('#clear-chain');
    const zone = $('#chain-view'), status = $('#file-status');
    const feed = $('meta[name="spx-public-feed"]');
    const url = feed?.content;
    let controller, timer, resume, version = 0, lastTime = 0, caption = '', reading = false, kind, restart;
    function reset() {
        controller?.abort();
        if (kind)
            connectionPanel?.report({ kind, phase: 'stopped', seconds: 0 });
        kind = undefined;
        version++;
        clearInterval(timer);
        if (resume)
            document.removeEventListener('visibilitychange', resume);
        lastTime = 0;
        caption = '';
        reading = false;
        zone.replaceChildren();
        clear.hidden = true;
        status.textContent = '';
    }
    function connect(label, source, delay, type, choice) {
        reset();
        setSummary(null);
        controller = new AbortController();
        const current = version;
        const direct = type === 'demo';
        const seconds = delay / 1000;
        let accepted;
        kind = type;
        if (type)
            connectionPanel?.report({ kind: type, phase: 'connecting', seconds, choice });
        const choose = direct ? watchStrike(controller.signal, $('#focus')) : null;
        const age = $('#quote-age');
        let clocks;
        function paintClocks() {
            if (!age || !clocks || document.hidden)
                return;
            age.textContent = [
                '全鏈最新一側距今 ' + quoteAge(clocks.time),
                ...['SPX', 'VIX'].map((name) => {
                    const stamp = clocks?.indices?.Trade?.[name]?.time;
                    return name + ' ' + (stamp == null ? '缺資料' : quoteAge(stamp));
                }),
                '各合約時間見下表',
            ].join(' · ');
        }
        if (age) {
            const tick = setInterval(paintClocks, 1000);
            controller.signal.addEventListener('abort', () => {
                clearInterval(tick);
                age.textContent = '';
            }, { once: true });
        }
        let lastFile = null, nextCheck = 0, lastDirectory = '';
        clear.hidden = false;
        async function update() {
            if (reading || current !== version || !zone.isConnected || document.hidden)
                return;
            reading = true;
            nextCheck = Date.now() + delay;
            try {
                const [file, indices] = await Promise.all([
                    source(controller.signal),
                    direct ? DelayedTest.indices(controller.signal) : null,
                ]);
                if (current !== version || !zone.isConnected)
                    return;
                if (lastFile && file instanceof File && lastFile.lastModified === file.lastModified && lastFile.size === file.size) {
                    status.textContent = caption;
                    if (accepted)
                        connectionPanel?.report(accepted);
                    return;
                }
                let chain;
                if (!(file instanceof Blob)) {
                    chain = file.chain;
                }
                else {
                    if (!file.size || file.size > 48 * 1024 * 1024)
                        throw Error();
                    const text = await file.text();
                    if (current !== version || !zone.isConnected)
                        return;
                    chain = choice?.convert ? choice.convert(text) : readChain(text);
                }
                const { groups, time, inventory, theta, origin, verified } = chain;
                if (localSource && (!chain.dx || chain.licensed || chain.priced !== chain.count))
                    throw Error();
                const facts = chainFacts(chain);
                const { total, valid, roots } = facts;
                const problem = chainProblem(chain, facts, type === 'feed') ??
                    (time < lastTime ? '資料時間早於前次，未採用倒退的快照' : undefined);
                if (problem)
                    throw Error('', { cause: problem });
                const elapsed = Date.now() - time;
                const stale = elapsed > 86400000
                    ? '超過一天，僅供歷史檢視'
                    : (chain.intraday || chain.dx) && elapsed > 1800000
                        ? '最新報價已超過 30 分鐘'
                        : '';
                const scope = roots.length === 1 ? '僅 ' + roots[0] + '，缺另一系列' : 'SPX + SPXW';
                if (direct && (!chain.directoryDate || chain.directoryDate < lastDirectory))
                    throw Error('C1');
                const directory = direct && chain.c1Count
                    ? `C1 目錄 ${chain.directoryDate} 共 ${fmt(chain.c1Count, 0)} 份，行情未齊 · 改用 OCC 核對範圍（少 ${fmt(chain.c1Count - chain.count, 0)} 份）`
                    : direct
                        ? 'C1 目錄 ' +
                            chain.directoryDate +
                            (chain.directoryDate < DelayedTest.nyDay(Date.now()) ? '（沿用較早目錄）' : ' ')
                        : 'OCC 清單';
                const quality = chain.dx
                    ? `${chain.licensed ? '來源清單' : directory}中有買賣價 ${fmt(chain.priced, 0)} / ${fmt(chain.count, 0)} · 有效雙向報價 ${fmt(valid, 0)} · 零買價 ${fmt(chain.zeroBid, 0)} · 至少一側超過 30 分鐘 ${fmt(chain.old, 0)}（*）`
                    : inventory
                        ? `${fmt(chain.count, 0)} 份合約`
                        : `有效雙向報價 ${fmt(valid, 0)} / ${fmt(chain.count ?? total, 0)} · ${verified ? '檔案標示已核對同日報價清單' : '未核對全市場清單'}`;
                caption = [
                    label,
                    origin,
                    new Date(time).toISOString().slice(0, 19).replace('T', ' ') + ' UTC',
                    scope,
                    groups.size + ' 組到期系列',
                    quality,
                    stale,
                ]
                    .filter(Boolean)
                    .join(' · ');
                status.textContent = caption;
                const result = !(file instanceof Blob) ? file.result : chain.dx ? SpxRisk.analyze(chain, riskRates) : null;
                if (result && direct)
                    result.summary.indices = indices ?? undefined;
                if (result && localSource)
                    result.summary.local = chain.local ?? null;
                renderChain(zone, chain, result?.series, choose);
                clocks = direct || chain.licensed ? { time, indices: result?.summary.indices } : null;
                if (age && !clocks)
                    age.textContent = '';
                paintClocks();
                setSummary(result?.summary);
                lastTime = time;
                if (file instanceof File && delay)
                    lastFile = file;
                if (direct)
                    lastDirectory = chain.directoryDate;
                if (type) {
                    const { dx, licensed, intraday } = chain;
                    accepted = {
                        kind: type, phase: 'connected', seconds, time,
                        chain: { dx, licensed, theta, intraday, inventory }, summary: result?.summary,
                    };
                    connectionPanel?.report(accepted);
                }
            }
            catch (error) {
                if (current !== version)
                    return;
                if (type)
                    connectionPanel?.report({
                        kind: type, phase: delay ? 'retrying' : 'failed', seconds,
                        time: lastTime || undefined, detail: connectionPanel.reason(error, type),
                    });
                if (riskSummary?.synchronized) {
                    // Keep the timestamped table, but withdraw the live score on a known disconnect.
                    lastFile = null;
                    setSummary(null);
                }
                if (direct) {
                    const reason = error instanceof Error && error.message === 'C1' ? 'C1 合約目錄過期或無法讀取' : '未取得完整的延遲報價與未平倉量';
                    status.textContent =
                        reason + '，' + delay / 1000 + ' 秒後重試。' + (caption ? '保留前次 · ' + caption : '');
                    return;
                }
                status.textContent =
                    error instanceof Error && error.message === 'OCC_READ'
                        ? 'OCC 自動同步失敗，請核對擴充功能或改用下方選檔。' + caption
                        : error instanceof Error && error.message === 'OCC_DATE'
                            ? '請重新下載並選取紐約當日的 OCC 原始清單。前次報價未更新。'
                            : caption
                                ? '更新失敗，保留前次 · ' + caption
                                : localSource
                                    ? '無法取得完整測試鏈。請檢查網路或稍後重試，未以估算值填補。'
                                    : '無法讀取 SPX 報價或清單。請核對格式、時間與權限。';
            }
            finally {
                if (current === version)
                    reading = false;
            }
        }
        if (delay) {
            timer = setInterval(update, delay);
            resume = () => {
                if (!document.hidden && Date.now() >= nextCheck) {
                    clearInterval(timer);
                    timer = setInterval(update, delay);
                    update();
                }
            };
            document.addEventListener('visibilitychange', resume);
        }
        update();
    }
    releaseChain = reset;
    if (localSource) {
        const start = $('#start-test');
        start.onclick = () => {
            start.hidden = true;
            connect('每 15 分鐘檢查', localSource, 900000);
            status.textContent = '正在依 OCC 清單分批核對 SPX 和 SPXW，首次需約半分鐘…';
        };
        clear.onclick = () => {
            reset();
            setSummary(null);
            start.hidden = false;
        };
        start.click();
        return;
    }
    const auto = $('#occ-auto');
    const cancelAuto = () => {
        directPaused = true;
        try {
            sessionStorage.removeItem('auto-occ');
        }
        catch { }
    };
    function stop() {
        cancelAuto();
        reset();
        setSummary(null);
        input.value = '';
    }
    clear.onclick = stop;
    function startFile(choice) {
        cancelAuto();
        restart = () => startFile(choice);
        if (choice.tracked)
            connect('本機追蹤 · 每 2 秒檢查修改時間', choice.read, 2000, 'file', choice);
        else
            connect('單次快照', choice.read, 0, 'file', choice);
    }
    input.onchange = () => {
        const file = input.files?.[0];
        if (file)
            startFile({ name: file.name, tracked: false, read: async () => file });
    };
    async function pickFile() {
        const [handle] = await window.showOpenFilePicker({
            multiple: false,
            types: [{ description: 'SPX', accept: { 'text/csv': ['.csv'], 'application/json': ['.json'] } }],
        });
        return { name: handle.name, tracked: true, read: () => handle.getFile() };
    }
    watch.hidden = !window.showOpenFilePicker;
    watch.onclick = async () => {
        try {
            const choice = await pickFile();
            if (!zone.isConnected)
                return;
            input.value = '';
            startFile(choice);
        }
        catch (e) {
            if (!(e instanceof Error) || e.name !== 'AbortError')
                status.textContent = '未能開啟檔案。' + caption;
        }
    };
    const occInput = $('#occ-test');
    function progress(signal) {
        return (done, total) => {
            if (!signal.aborted && !caption)
                status.textContent = '分批核對延遲報價 · ' + fmt(done, 0) + ' / ' + fmt(total, 0);
        };
    }
    const defaultNote = $('#auto-note').textContent;
    const pace = $('#pace');
    const network = navigator.connection;
    if (network?.saveData || ['slow-2g', '2g', '3g'].includes(network?.effectiveType ?? ''))
        pace.value = '300';
    let worker, cache;
    function directSource(signal) {
        if (!cache) {
            cache = {};
            try {
                worker = new Worker('./pricing.js?v=lab1');
            }
            catch {
                worker = null;
            }
            signal.addEventListener('abort', () => {
                worker?.terminate();
                worker = cache = null;
            }, { once: true });
        }
        const report = progress(signal);
        if (!worker)
            return calculateChain(signal, report, cache, riskRates);
        // connect() allows only one outstanding refresh. Stop both the fetch and computation on exit.
        const active = worker, currentCache = cache;
        return new Promise((resolve, reject) => {
            const cancel = () => reject(signal.reason);
            signal.addEventListener('abort', cancel, { once: true });
            active.onmessage = ({ data }) => {
                if (signal.aborted)
                    return;
                if ('progress' in data)
                    return report(...data.progress);
                signal.removeEventListener('abort', cancel);
                if ('error' in data)
                    reject(Error(data.error));
                else
                    resolve(data);
            };
            active.onerror = (event) => {
                event.preventDefault();
                if (signal.aborted)
                    return;
                signal.removeEventListener('abort', cancel);
                active.terminate();
                worker = null;
                resolve(calculateChain(signal, report, currentCache, riskRates));
            };
            active.postMessage({ rates: riskRates });
        });
    }
    function startDirect() {
        cancelAuto();
        restart = startDirect;
        directPaused = false;
        input.value = '';
        if (feed)
            $('#auto-note').textContent = defaultNote;
        const seconds = Number(pace.value);
        connect('自動同步 · 每 ' + seconds + ' 秒檢查', directSource, seconds * 1000, 'demo');
        status.textContent = '正在核對 C1 合約目錄與延遲報價，請稍候…';
    }
    pace.onchange = $('#start-direct').onclick = startDirect;
    function startTest(file) {
        input.value = '';
        directPaused = true;
        restart = () => startTest(file);
        connect(file ? '個人連線測試 · OI 來自所選檔案' : '個人連線測試 · OCC 自動同步', async (signal) => {
            const batch = file ?? (await DelayedTest.fromExtension(signal));
            return DelayedTest.request(batch, signal, progress(signal));
        }, 900000, 'occ');
        status.textContent = '正在檢查 OCC 合約清單…';
    }
    occInput.onchange = () => {
        const file = occInput.files?.[0];
        if (!file)
            return;
        cancelAuto();
        occInput.value = '';
        startTest(file);
    };
    document.dispatchEvent(new Event('monitor-occ-probe'));
    const extension = document.documentElement.dataset.monitorOcc === '1';
    function startExtension() {
        try {
            sessionStorage.setItem('auto-occ', '1');
        }
        catch { }
        startTest(null);
    }
    async function readFeed(signal) {
        const response = await fetch(url, {
            cache: 'no-store',
            credentials: 'omit',
            redirect: 'error',
            referrerPolicy: 'no-referrer',
            signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
        });
        if (!response.ok)
            throw Error();
        return response.blob();
    }
    function startFeed() {
        cancelAuto();
        restart = startFeed;
        directPaused = false;
        input.value = '';
        const seconds = Number(feed.dataset.seconds || 900);
        const feedLabel = '授權公開來源 · 每 ' + seconds + ' 秒檢查';
        $('#auto-note').textContent = feedLabel + '。按「重新同步全鏈」切換為 C1 與 dxFeed 延遲測試。';
        connect(feedLabel, readFeed, seconds * 1000, 'feed');
    }
    const first = connectionPanel?.mount($('#connections'), {
        demo(seconds) {
            pace.value = String(seconds);
            startDirect();
        },
        feed: url ? startFeed : undefined,
        readFeed,
        occ: extension ? startExtension : undefined,
        file(choice) {
            input.value = '';
            startFile(choice);
        },
        pick: window.showOpenFilePicker ? pickFile : undefined,
        stop,
        reconnect() {
            restart?.();
            return Boolean(restart);
        },
        pace: Number(pace.value),
    }) ?? { start: url ? 'feed' : 'demo', message: '' };
    if (first.pace)
        pace.value = String(first.pace);
    if (extension) {
        $('#occ-extension').hidden = false;
        $('#occ-install').hidden = true;
        auto.onclick = startExtension;
        let resumeAuto = false;
        try {
            resumeAuto = sessionStorage.getItem('auto-occ') === '1';
        }
        catch { }
        if (resumeAuto) {
            startTest(null);
            return;
        }
    }
    if (directPaused)
        status.textContent = url
            ? '自動更新已暫停。可在「資料連線設定」重新連線。'
            : '自動更新已暫停。按「重新同步全鏈」恢復。';
    else if (first.start === 'demo')
        startDirect();
    else if (first.start === 'feed')
        startFeed();
    else if (first.start === 'occ')
        startExtension();
    else
        status.textContent = first.message;
}
if (typeof module !== 'undefined')
    module.exports = { jsonChain };
