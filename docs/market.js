'use strict';
// One refresh cycle and one verified snapshot for all routes.
const openMarket = (() => {
    const interval = 15 * 60 * 1000;
    const symbols = ['SPX', 'SPY', 'QQQ', 'NDX'];
    const spread = (r) => Math.round((r[2] - r[1]) * 100);
    const net = (r) => (r[1] - r[2] - r[3]) / 1000;
    const series = [
        ['2 年', 'rates', (r) => r[1], '%'],
        ['10 年', 'rates', (r) => r[2], '%'],
        ['30 年', 'rates', (r) => r[3], '%'],
        ['利差', 'rates', spread, ' bp'],
        ['淨流動性', 'liquidity', net, ' 十億美元'],
    ];
    let snapshot, loading = false, failed = false, updated = 0, ticker = 0, curve = 1;
    function widget() {
        const symbol = symbols[ticker], key = symbol.toLowerCase();
        $('#embed').innerHTML =
            `<iframe src="https://gammatape.com/embed/${key}" title="${symbol} 0DTE gamma levels today" width="100%" height="310" style="border:0;max-width:540px;display:block" loading="lazy"></iframe>
      <p style="margin:6px 0 0;font:12px/1.4 system-ui,sans-serif"><a href="https://gammatape.com/${key}-gamma-levels">${symbol} gamma levels</a> today by GammaTape</p>`;
    }
    function dateLabel(group) {
        const source = snapshot?.[group];
        if (!source || !snapshot)
            return loading ? '讀取中…' : '資料暫缺';
        const date = last(source.rows)[0];
        if (['seven', 'pressure'].includes(group) && date < snapshot.completedSession)
            return date + (source.fallback ? ' · 沿用前次' : '') + ' · 資料尚未跟上最近收盤';
        const stale = Date.now() - Date.parse(date) > (['seven', 'pressure', 'rates'].includes(group) ? 6 : 15) * 86400000;
        return date + (source.fallback ? ' · 沿用前次' : stale ? ' · 觀測日偏舊' : '');
    }
    function trend() {
        const [label, group, value, unit] = series[curve];
        const rows = snapshot?.[group]?.rows;
        const host = $('#trend');
        if (!rows) {
            host.textContent = dateLabel(group);
            return;
        }
        const weekly = group === 'liquidity';
        const title = weekly ? '聯準會淨流動性代理值' : curve === 3 ? '10 年 − 2 年利差' : label + '期美債殖利率';
        const values = rows.map(value), latest = last(values);
        const low = Math.min(...values), high = Math.max(...values);
        const digits = weekly ? 1 : curve === 3 ? 0 : 2;
        const path = points(values, 496, 155, low, high, 2, 12);
        const change = (latest - values.at(-2)) * (curve < 3 ? 100 : 1);
        host.innerHTML = `<div class="sub">${title} · ${dateLabel(group)}</div>
      <div class="row"><strong class="big accent">${fmt(latest, digits)}${unit}</strong>
      <span class="sub">較上${weekly ? '週' : '期'} ${signed(change, weekly ? 1 : 0)}${weekly ? unit : ' bp'}</span></div>
      <div class="range sub">高 ${fmt(high, digits)}</div>
      <svg viewBox="0 0 500 180" preserveAspectRatio="none" role="img" aria-label="${title}，最近 ${rows.length} 筆">
        <defs><linearGradient id="wash" x2="0" y2="1"><stop stop-color="var(--mint)" stop-opacity=".23"/><stop offset="1" stop-color="var(--mint)" stop-opacity="0"/></linearGradient></defs>
        <path stroke="var(--line)" stroke-dasharray="4 4" d="M0 12 H500 M0 89 H500 M0 167 H500"/>
        <polygon points="2,180 ${path} 498,180" fill="url(#wash)"/>
        <polyline points="${path}" stroke="var(--mint)" vector-effect="non-scaling-stroke" stroke-width="2" stroke-linejoin="round" fill="none"/>
      </svg>
      <div class="sub">低 ${fmt(low, digits)}</div>
      <div class="row sub compact"><span>${rows[0][0]}</span><span>${rows.length} ${weekly ? '週' : '個交易日'}</span><span>${last(rows)[0]}</span></div>`;
    }
    function paint() {
        const checked = snapshot?.checked;
        const status = loading
            ? '檢查中…'
            : failed
                ? '更新失敗'
                : checked && Date.now() - Date.parse(checked) > 86400000
                    ? '超過一天未更新'
                    : '';
        $('#check').textContent = [
            status,
            checked && '官方資料檢查 ' + checked.slice(0, 16).replace('T', ' ') + ' UTC',
        ]
            .filter(Boolean)
            .join(' · ');
        $('#check').classList.toggle('warn', !!status && !loading);
        $('#reload').disabled = loading;
        if (page() === 'options')
            return paintOptions(snapshot, dateLabel);
        if (page() !== 'market')
            return paintAnalysis(snapshot, dateLabel);
        const rates = snapshot?.rates && last(snapshot.rates.rows);
        const fed = snapshot?.liquidity && last(snapshot.liquidity.rows);
        const pos = snapshot?.positions?.rows[0];
        $('#market-cards').innerHTML = cards([
            stat('美債 10 年期', rates ? fmt(rates[2], 2) + '%' : '—', dateLabel('rates')),
            stat('10 年 − 2 年利差', rates ? signed(spread(rates), 0) + ' bp' : '—', dateLabel('rates'), palette[1]),
            stat('淨流動性 · 十億美元', fed ? fmt(net(fed)) : '—', dateLabel('liquidity'), palette[2]),
            stat('標普期貨 · 槓桿基金淨口數', pos ? signed(pos[3], 0) : '—', dateLabel('positions'), palette[3]),
        ]);
        trend();
        $('#asof').textContent = dateLabel('positions');
        $('#holdings').innerHTML = pos
            ? ['S&P 500', 'Nasdaq-100', 'DJIA', 'VIX']
                .map((name, i) => {
                const [oi, asset, fund] = pos.slice(1 + i * 3, 4 + i * 3).map(Number);
                return `<tr><th scope="row">${name}</th><td>${fmt(oi, 0)}</td><td>${signed(asset, 0)}</td><td>${signed(fund, 0)}</td><td>${signed((fund / oi) * 100)}%</td></tr>`;
            })
                .join('')
            : '';
    }
    async function refresh() {
        if (loading || location.protocol === 'file:')
            return;
        loading = true;
        updated = Date.now();
        if ($('#embed'))
            widget();
        paint();
        try {
            const response = await fetch('./market.json', {
                cache: 'no-store',
                signal: AbortSignal.timeout(12000),
            });
            if (!response.ok)
                throw Error();
            const next = await response.json();
            if (next.version !== 1 ||
                !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$/.test(next.checked) ||
                (snapshot && next.checked < snapshot.checked))
                throw Error();
            for (const [key, count] of Object.entries({
                rates: 126,
                liquidity: 52,
                positions: 1,
                combined: 1,
                pressure: 126,
                seven: 126,
            })) {
                if (next[key] == null)
                    continue;
                const rows = next[key].rows;
                const stride = key === 'seven' ? 8 : key === 'pressure' ? 5 : 0;
                if (rows.length !== count ||
                    !rows.every((r, i) => r.length === (stride ? 1 + stride * (i === 125 ? 8 : 1) : count === 1 ? 13 : 4) &&
                        /^\d{4}-\d\d-\d\d$/.test(r[0]) &&
                        r.slice(1).every((v) => typeof v === 'number' && Number.isFinite(v) && (!stride || (v >= 0 && v <= 100)))))
                    throw Error();
            }
            snapshot = next;
            failed = false;
        }
        catch {
            failed = true;
        }
        finally {
            loading = false;
            paint();
        }
    }
    function whenDue() {
        if (!document.hidden && Date.now() - updated >= interval)
            refresh();
    }
    document.addEventListener('visibilitychange', whenDue);
    setInterval(whenDue, 30000);
    function controls(id, labels, active, select) {
        const group = $(id);
        group.innerHTML = labels
            .map((label, i) => `<button aria-pressed="${i === active}">${label}</button>`)
            .join('');
        const buttons = [...group.querySelectorAll('button')];
        buttons.forEach((button, i) => (button.onclick = () => {
            buttons.forEach((b) => b.setAttribute('aria-pressed', String(b === button)));
            select(i);
        }));
    }
    return () => {
        if (location.protocol === 'file:') {
            $('#panel').innerHTML =
                '<a class="accent" href="https://yamamoto789.github.io/monitor/">公開資料需要網路連線，開啟線上行情 ↗</a>';
            return;
        }
        $('#market-tools').hidden = false;
        $('#reload').onclick = refresh;
        if (page() === 'options') {
            ticker = 0;
            mountOptions();
        }
        else if (page() === 'market') {
            $('#panel').innerHTML = `<div id="market-cards"></div>
      <div class="grid markets">
        <article><div class="row"><h2>當日到期期權 · 0DTE</h2><div id="tickers" class="switch small" role="group" aria-label="標的"></div></div>
          <div id="embed"></div>
          <p class="note">盤中約每 15 分鐘更新，休市保留最近數值。Gamma 與 GEX 為第三方估算，時間以元件標示為準。</p></article>
        <article><div class="row"><h2>利率與流動性</h2><div id="curves" class="switch small" role="group" aria-label="時間序列"></div></div>
          <div id="trend"></div></article>
      </div>
      <article class="positions"><div class="row"><h2>期貨持倉 · CFTC</h2><span class="sub" id="asof"></span></div>
        <div class="scroll"><table><thead><tr><th>標的</th><th>未平倉口數</th><th>資產管理機構淨口數</th><th>槓桿基金淨口數</th><th>槓桿淨倉 / 未平倉</th></tr></thead><tbody id="holdings"></tbody></table></div>
        <p class="note compact"><a href="https://www.cftc.gov/dea/newcot/FinFutWk.txt">CFTC · TFF</a> 每週期貨報告，淨口數為多頭減空頭。手機可左右滑動表格。</p>
        <p class="note"><a href="https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve">美國財政部</a> 每日殖利率。淨流動性以每週三的總資產 <a href="https://fred.stlouisfed.org/series/WALCL">WALCL</a> 減財政部帳戶 <a href="https://fred.stlouisfed.org/series/WDTGAL">WDTGAL</a> 和其他逆回購 <a href="https://fred.stlouisfed.org/series/WLRRAOL">WLRRAOL</a> 估算。來源為 Board of Governors of the Federal Reserve System (US) · H.4.1，經 St. Louis Fed 的 FRED 取得。</p>
      </article>`;
            controls('#curves', series.map((s) => s[0]), curve, (i) => {
                curve = i;
                trend();
            });
        }
        if ($('#tickers'))
            controls('#tickers', symbols, ticker, (i) => {
                ticker = i;
                widget();
            });
        paint();
        whenDue();
        if ($('#embed') && !$('#embed iframe'))
            widget();
    };
})();
