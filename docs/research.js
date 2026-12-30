'use strict';
(() => {
    const { obj, day, stamp, eastern } = Journal;
    const el = (id) => document.getElementById(id);
    const view = el('view'), source = el('source');
    const esc = (v) => String(v)
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;');
    const num = (v, d = 2) => (typeof v === 'number' && Number.isFinite(v) ? fmt(v, d) : '—');
    const label = (v) => (day(v) ? v : '—');
    const pill = (text, ok) => `<span class="${ok ? 'good' : 'bad'}">${text}</span>`;
    const box = (title, body) => `<article><h2>${title}</h2>${body}</article>`;
    const note = (text) => `<p class="copy">${text}</p>`;
    const statBox = (name, value, detail, idx = 0) => stat(name, value, detail, palette[idx]);
    const table = (headers, rows) => `<div class="scroll"><table><thead><tr>${headers.map((h) => '<th>' + h + '</th>').join('')}</tr></thead><tbody>${rows.map((r) => '<tr>' + r.map((c) => '<td>' + c + '</td>').join('') + '</tr>').join('')}</tbody></table></div>`;
    const arr = (v) => (Array.isArray(v) ? v.map(obj) : []);
    const billion = (v) => num(v / 1e9, 3);
    const dateTime = (iso) => (stamp(iso) ? eastern(Date.parse(iso)) : '—');
    const empty = () => box('載入 SPX 歷史', note('選取本機的月誌檔，查看每個時段的 Gamma、波動率曲面和入庫當下可見的模型。公開站不包含私人報價。'));
    let book = Journal.read({}), market, calendar, directory = '', position = 0, count = 0, periodDays = 5, historyDays = 0, comparison = 'previous', timer = 0, generation = 0, importVersion = 0;
    let historyLabel = '';
    let files = new Map();
    const sources = [
        ['rates', '美國財政部 · 利率', 6],
        ['liquidity', '聯準會 · 流動性', 15],
        ['positions', 'CFTC · 期貨', 15],
        ['combined', 'CFTC · 合併持倉', 15],
        ['pressure', '價格模型', 6],
        ['seven', '七因子模型', 6],
    ];
    function sourceHealth(key) {
        const group = market?.[key], date = group?.rows.at(-1)?.[0];
        if (!day(date))
            return '未載入';
        if (group?.fallback)
            return '沿用前次';
        if ((key === 'seven' || key === 'pressure') && date < market.completedSession)
            return '落後收盤';
        const limit = sources.find((s) => s[0] === key)[2];
        return Date.now() - Date.parse(date) > limit * 86400000 ? '觀測偏舊' : '正常';
    }
    const sourceTitles = Object.fromEntries(sources);
    function dailyBrief() {
        const rows = market?.seven?.rows ?? [], latest = rows.at(-1), previous = rows.at(-2);
        const weekly = market?.liquidity?.rows ?? [];
        const liquidity = (r) => (r[1] - r[2] - r[3]) / 1000;
        const week = weekly.at(-1), priorWeek = weekly.at(-2);
        const f = book.frames.at(-1), dayOf = (s) => eastern(s.metrics.time).slice(0, 10);
        const prior = f &&
            book.frames
                .slice()
                .reverse()
                .find((s) => dayOf(s) < dayOf(f));
        const changes = latest && previous
            ? sevenNames
                .map((name, i) => ({
                name,
                value: Number(latest[i + 2]),
                change: Number(latest[i + 2]) - Number(previous[i + 2]),
                weight: weights[i],
                impact: ((Number(latest[i + 2]) - Number(previous[i + 2])) * weights[i]) / 100,
            }))
                .sort((a, b) => Math.abs(b.impact) - Math.abs(a.impact))
            : [];
        const stale = ['seven', 'pressure', 'rates', 'liquidity', 'positions', 'combined']
            .filter((key) => sourceHealth(key) !== '正常')
            .map((key) => sourceTitles[key] + ' · ' + sourceHealth(key));
        const fresh = latest && previous && changes.length === 7 && changes.every((c) => Number.isFinite(c.impact));
        view.innerHTML =
            box('每日市場摘要 · ' + label(latest?.[0]), note('公開快照 ' +
                dateTime(market?.checked) +
                ' ET。' +
                (stale.length ? esc(stale.join('、')) : '六項公開資料正常。')) +
                (fresh
                    ? '<p>七因子壓力 ' +
                        num(latest[1]) +
                        '，較 ' +
                        label(previous[0]) +
                        ' 變動 ' +
                        signed(latest[1] - previous[1], 2) +
                        ' 分。' +
                        (Math.abs(changes[0].impact) >= 0.005
                            ? '最大影響來自' + changes[0].name + '（' + signed(changes[0].impact, 2) + ' 分）。'
                            : '各因子變動均小於 0.005 分。') +
                        '</p>'
                    : note('尚無連續兩筆公開評分可比較。')) +
                (week && priorWeek
                    ? note('美元淨流動性代理 ' +
                        label(week[0]) +
                        ' 為 ' +
                        num(liquidity(week)) +
                        ' 十億美元，較 ' +
                        label(priorWeek[0]) +
                        ' 變動 ' +
                        signed(liquidity(week) - liquidity(priorWeek), 2) +
                        ' 十億美元。')
                    : note('流動性資料不足。'))) +
                (fresh
                    ? box('壓力變化拆解', table(['因子', '分數', '變化', '權重', '貢獻（分）'], changes.map((c) => [
                        c.name,
                        num(c.value),
                        signed(c.change, 2),
                        c.weight + '%',
                        signed(c.impact, 2),
                    ])) + note('以公開模型固定權重及已四捨五入的分數估算。正值表示壓力增加。'))
                    : '') +
                box('SPX · 私人觀測', f
                    ? note('最新報價 ' +
                        eastern(f.metrics.time) +
                        ' ET · 入庫延遲 ' +
                        num((Date.parse(f.archived) - f.metrics.time) / 60000, 1) +
                        ' 分鐘 · OI 覆蓋 ' +
                        num(f.metrics.coverage * 100, 1) +
                        '%') +
                        (f.metrics.eligible
                            ? '<p>淨 GEX ' +
                                billion(f.metrics.net) +
                                ' 十億美元 / 1%。' +
                                (prior?.metrics.eligible
                                    ? '較 ' +
                                        eastern(prior.metrics.time) +
                                        ' ET 變動 ' +
                                        signed((f.metrics.net - prior.metrics.net) / 1e9, 3) +
                                        ' 十億美元 / 1%。'
                                    : '缺少上一觀測日的合格末筆。') +
                                '</p>'
                            : note('最新報價不符合定價門檻。')) +
                        note('比較各日已載入的最後一筆，可能是不同盤中時點。') +
                        '<label class="upload">載入兩日重播檔<input type="file" multiple id="brief-files" accept=".gz"></label><div id="concentration" role="status"></div>'
                    : note('選取私人月誌後顯示 Gamma 與 0DTE 變化。公開快照不含私人報價。'));
        if (!f)
            return;
        const input = el('brief-files');
        const detail = async () => {
            const host = el('concentration'), id = ++generation;
            const results = [];
            for (const frame of [f, prior]) {
                if (!frame)
                    continue;
                const name = frame.fixture.name;
                const file = files.get(name);
                if (!file || !frame.metrics.eligible) {
                    results.push([dayOf(frame), frame.metrics.eligible ? '需要 ' + esc(name) : '未達門檻', '—', '—']);
                    continue;
                }
                host.textContent = '正在核對及重算…';
                try {
                    const { zero, zeroPeak, zeroCount } = await verifyFrame(frame, file, id);
                    if (id !== generation)
                        return;
                    results.push([
                        eastern(frame.metrics.time),
                        zeroCount ? billion(zero) : '無合格合約',
                        num(zeroPeak(0)),
                        num(zeroPeak(1)),
                    ]);
                }
                catch {
                    results.push([dayOf(frame), '檔案驗證失敗', '—', '—']);
                }
            }
            if (id === generation)
                host.innerHTML =
                    table(['報價 ET', '0DTE 淨 GEX（十億美元 / 1%）', 'Call 集中履約價', 'Put 集中履約價'], results) +
                        note('集中履約價取各側當日到期絕對 GEX 最大值。Call 正、Put 負為估算假設。');
        };
        input.onchange = () => {
            files = new Map(Array.from(input.files ?? []).map((file) => [file.name, file]));
            void detail();
        };
        void detail();
    }
    function health() {
        const frames = book.frames, latest = frames.at(-1), issues = [];
        const rows = sources.map(([key, title]) => {
            const group = market?.[key], date = group?.rows.at(-1)?.[0], reason = sourceHealth(key);
            if (reason !== '正常')
                issues.push(title);
            return [title, label(date), num(group?.rows.length, 0), pill(reason, reason === '正常')];
        });
        const delays = frames.map((f) => (Date.parse(f.archived) - f.metrics.time) / 60000).sort((a, b) => a - b);
        const slots = calendar ? Journal.slots(frames, calendar) : [], expected = slots.reduce((a, r) => a + r.expected, 0), missing = slots.reduce((a, r) => a + r.missing.length, 0);
        const rolling = (n) => {
            if (!slots.length)
                return '—';
            const cutoff = Date.parse(slots.at(-1).day) - (n - 1) * 86400000;
            const range = slots.filter((s) => Date.parse(s.day) >= cutoff);
            const total = range.reduce((a, s) => a + s.expected, 0);
            const observed = range.reduce((a, s) => a + s.observed, 0);
            return total ? observed + '/' + total + '（' + num((100 * observed) / total, 1) + '%）' : '—';
        };
        const ext = obj(obj(book.status.extended).result);
        const suspect = frames.filter((f, i) => !f.metrics.eligible ||
            f.metrics.coverage < 0.5 ||
            Date.parse(f.archived) - f.metrics.time > 1800000 ||
            (i && frames[i - 1].metrics.coverage - f.metrics.coverage > 0.1));
        view.innerHTML =
            cards([
                statBox('公開資料正常', market ? 6 - issues.length + ' / 6' : '—', '檢查 ' + dateTime(market?.checked) + ' ET'),
                statBox('SPX 入庫延遲', latest ? num((Date.parse(latest.archived) - latest.metrics.time) / 60000, 1) + ' 分' : '—', '最近一筆 · 中位 ' + num(delays[Math.floor(delays.length / 2)], 1) + ' 分', 1),
                statBox('時段覆蓋', expected ? num(100 * (1 - missing / expected), 1) + '%' : '—', expected ? '缺 ' + missing + ' / ' + expected + ' 個應有時段' : '需要月誌和交易日曆', 2),
                statBox('ETF 觀測日', num(ext.issuer_days, 0), label(ext.issuer_latest) + ' · ' + num(ext.issuer_latest_tickers, 0) + ' 檔', 3),
            ]) +
                '<div class="grid split">' +
                box('公開來源', table(['來源', '最新觀測', '筆數', '狀態'], rows) +
                    note('Cboe C1 目錄 ' +
                        label(directory) +
                        '。日資料超過 6 天、週報超過 15 天標記偏舊。來源沿用前次時優先提示。')) +
                box('私有排程', Object.keys(book.status).length
                    ? table(['工作', '成功時間 ET', '狀態'], ['spx', 'daily', 'extended', 'evaluation'].map((k) => {
                        const s = obj(book.status[k]), state = s.error
                            ? '失敗'
                            : !stamp(s.success)
                                ? '未知'
                                : obj(s.result).quality === 'DEGRADED'
                                    ? '降級'
                                    : '成功';
                        return [k, dateTime(s.success), pill(state, state === '成功')];
                    })) +
                        note('最近 SPX 報價 ' +
                            (latest ? eastern(latest.metrics.time) + ' ET' : '—') +
                            '。ETF 有效分位樣本 ' +
                            num(ext.rebalance_sessions, 0) +
                            '，至少需 20 個有報酬及流動性資料的交易日。')
                    : note('可同時選取 status.json 以核對各工作上次成功時間。')) +
                '</div>' +
                (frames.length
                    ? box('入庫缺口 · 紐約時間', note('截至最後入庫 · 近 7 日 ' + rolling(7) + ' · 近 30 日 ' + rolling(30)) +
                        table(['日期', '已收 / 應有', '缺少的時段起點'], slots.map((r) => [r.day, r.observed + ' / ' + r.expected, r.missing.join('、') || '無'])) +
                        note('只統計首末入庫之間的完整時段，按交易日曆排除休市、區分提早收盤和收盤前五分鐘。未載入的月份也會呈現為缺口。覆蓋率只代表時段有紀錄。')) +
                        box('報價異常 · ' + suspect.length + ' 筆', note('標記延遲超過 30 分鐘、未達定價要求或 OI 覆蓋率較前一筆下降超過 10 個百分點。') +
                            (suspect.length
                                ? table(['報價 ET', '入庫延遲（分）', 'OI 覆蓋率', '定價'], suspect.map((f) => [
                                    eastern(f.metrics.time),
                                    num((Date.parse(f.archived) - f.metrics.time) / 60000),
                                    num(f.metrics.coverage * 100) + '%',
                                    f.metrics.eligible ? '可用' : '不足',
                                ]))
                                : ''))
                    : empty());
    }
    function comparisonTable(raw) {
        const cells = arr(raw);
        return cells.length
            ? table(['視窗', '配對樣本', '原分數 ρ', '候選 ρ', '相關差 95% 區間', '原 / 候選回撤相關'], cells.map((r) => {
                const a = obj(r.base), b = obj(r.trial), ci = r.volDelta95;
                return [
                    num(r.days, 0) + ' 日',
                    num(a.n ?? r.n, 0),
                    num(a.volCorr, 3),
                    num(b.volCorr, 3),
                    Array.isArray(ci) ? ci.map((x) => num(x, 3)).join(' 至 ') : '樣本不足',
                    num(a.lossCorr, 3) + ' / ' + num(b.lossCorr, 3),
                ];
            }))
            : '<p class="sub">尚無這組驗證資料</p>';
    }
    function diagnostics(outcomes) {
        if (!calendar || !outcomes.length)
            return '';
        const rows = Journal.diagnostics(book, outcomes, calendar);
        const corr = (group, candidate = false) => num(Journal.correlation(group.map((r) => [candidate ? r.trial : r.base, r.vol])), 3);
        const regimes = [
            ['前 20 日上升或持平', rows.filter((r) => r.rising === true)],
            ['前 20 日下跌', rows.filter((r) => r.rising === false)],
            ['前 20 日波動 ≥ 20%', rows.filter((r) => r.priorVol !== undefined && r.priorVol >= 20)],
            ['前 20 日波動 < 20%', rows.filter((r) => r.priorVol !== undefined && r.priorVol < 20)],
        ];
        const valid = rows.filter((r) => r.factors);
        const exceptions = rows.filter((r) => r.base >= 75 && r.priorVol !== undefined && r.vol < r.priorVol);
        return (box('事前樣本 · 市場環境', table(['預測當時', '樣本', '原分數 ρ', '候選 ρ'], regimes.map(([name, g]) => [name, String(g.length), corr(g), corr(g, true)])) +
            note('研究分組以預測入庫當時可見的連續 20 日報酬方向與年化實現波動為準。方向與波動分組可重疊。每組至少 20 筆才顯示相關，視窗可能重疊。')) +
            box('逐項移除因子 · 敏感度檢查', note('使用預測當時可見且與原分數一致的 ' +
                valid.length +
                ' 組資料。移除一項後將其他權重按比例放大。僅供比較，不調整正式權重。') +
                table(['移除項目', '原分數 ρ', '移除後 ρ'], sevenNames.map((name, i) => [
                    name,
                    corr(valid),
                    num(Journal.correlation(valid.map((r) => [(100 * r.base - weights[i] * r.factors[i]) / (100 - weights[i]), r.vol])), 3),
                ]))) +
            box('反例 · 高壓力後波動回落', note('原分數至少 75，後續年化波動低於此前 20 日。符合 ' + exceptions.length + ' 筆，不代表交易損益。') +
                (exceptions.length
                    ? table(['日期', '壓力', '此前波動 %', '後續波動 %', '最大回撤 %'], exceptions
                        .slice()
                        .reverse()
                        .map((r) => [r.observed, num(r.base), num(r.priorVol), num(r.vol), num(r.loss)]))
                    : '')));
    }
    function performance() {
        const report = book.report, pros = obj(report.prospective), native = obj(report.native);
        const calibration = obj(report.calibration ?? market?.seven?.study?.calibration);
        const { outcomes, reasons } = Journal.evaluate(book, periodDays, calendar ?? { years_covered: [], closed: [], early_close: {} });
        const scores = new Map(outcomes.map((r) => [r.r, r]));
        const logged = new Map();
        for (const f of book.forecasts)
            if (!logged.has(f.observed))
                logged.set(f.observed, f);
        const dates = [...logged.values()].reverse();
        const size = outcomes.length, coverage = Math.min(100, size * 5);
        view.innerHTML =
            cards([
                statBox('已記錄預測', num(dates.length || pros.logged, 0), '每個觀測日採首次入庫'),
                statBox('可評估樣本', dates.length ? String(size) : '—', periodDays + ' 日視窗 · 最少 20 組', 1),
                statBox('合格 GEX 日', num(native.days, 0), '正式驗證報告', 2),
                statBox('歷史留出起點', label(calibration.freeze), '後見研究，與事前紀錄分列', 3),
            ]) +
                box('事前預測追蹤', `<div class="controls"><label>結果視窗 <select id="horizon">${[1, 5, 10, 20].map((n) => '<option value="' + n + '" ' + (periodDays === n ? 'selected' : '') + '>' + n + ' 個交易日</option>').join('')}</select></label>
      ${dates.length ? pill(size >= 20 ? '已達最低樣本數' : '尚缺 ' + (20 - size) + ' 組配對', size >= 20) : '請載入完整月誌'}</div><div class="meter"><i style="width:${coverage}%"></i></div>` +
                    note('以觀測日與入庫 UTC 日期較晚者之後的首個收盤為起點。同一起點只保留最後一組。分數表示壓力，並非預期報酬。依交易日曆逐日核對，缺日與日曆未涵蓋的區間均不計分。') +
                    (dates.length
                        ? table(['觀測日', '入庫 ET', '原分數', '候選', '計算區間', '報酬 %', '最大回撤 %', '實現波動 %'], dates.map((f) => {
                            const v = scores.get(f);
                            return [
                                f.observed,
                                dateTime(f.archived),
                                num(f.metrics.base),
                                num(f.metrics.candidate),
                                v ? v.start + ' → ' + v.end : esc(reasons.get(f) ?? '未採用'),
                                num(v?.ret),
                                num(v?.loss),
                                num(v?.vol),
                            ];
                        }))
                        : '')) +
                diagnostics(outcomes) +
                box('正式驗證 · 事前樣本', note('報告截止 ' +
                    label(report.baselineEnd) +
                    '。ρ 為分數與後續年化實現波動的相關係數。少於 20 組時不做比較。') + comparisonTable(pros.metrics)) +
                box('正式驗證 · 加入 GEX 前後', comparisonTable(native.paired)) +
                box('固定權重留出檢驗 · 歷史資料', note('原權重和候選權重使用相同觀測日配對。回顧性樣本不計入事前驗證。') +
                    comparisonTable(calibration.holdout));
        el('horizon').onchange = (e) => {
            periodDays = Number(e.target.value);
            performance();
        };
    }
    function figure(series, names, start, end, marker) {
        const vals = series.flat(), low = Math.min(...vals, 0), high = Math.max(...vals, 0);
        const y = (v) => 175 - (158 * (v - low)) / (high - low || 1);
        const x = (i) => (series[0].length === 1 ? 390 : 10 + (i * 760) / (series[0].length - 1));
        return `<figure><div class="legend">${names.map((name, i) => legend(palette[i], name)).join('')}</div>
      <svg viewBox="0 0 780 190" preserveAspectRatio="none" aria-label="${names.join('、')}" role="img">
      ${[0, 0.25, 0.5, 0.75, 1].map((d) => '<path stroke="#25384c" d="M10 ' + y(low + (high - low) * d) + 'h760"/>').join('')}
      <path d="M10 ${y(0)}h760" stroke="#65839d" stroke-dasharray="5 5"/>
      ${series.map((row, i) => '<polyline points="' + row.map((v, j) => x(j) + ',' + y(v)).join(' ') + '" stroke="' + palette[i] + '" stroke-width="2.3" vector-effect="non-scaling-stroke" fill="none"/>').join('')}
      ${marker == null ? '' : '<path stroke="#bac9d8" d="M' + x(marker) + ' 8v173"/><circle fill="#5de1be" cx="' + x(marker) + '" cy="' + y(series[0][marker]) + '" r="5"/>'}
      </svg><figcaption><span>${start}</span><span>${num(low, 3)} 至 ${num(high, 3)}</span><span>${end}</span></figcaption></figure>`;
    }
    function stop() {
        clearInterval(timer);
        timer = 0;
        if (el('play'))
            el('play').textContent = '播放';
    }
    function sequence(replay) {
        const frames = book.frames;
        if (!frames.length) {
            view.innerHTML = empty();
            return;
        }
        const days = [...new Set(frames.map((r) => eastern(r.metrics.time).slice(0, 10)))];
        const offset = historyDays
            ? frames.findIndex((r) => eastern(r.metrics.time).slice(0, 10) >= days[Math.max(0, days.length - historyDays)])
            : 0;
        position = Math.max(offset, Math.min(position, frames.length - 1));
        view.innerHTML = `<article class="block"><div class="row lab-row"><h2>${replay ? '歷史盤面' : '淨 Gamma 路徑'} · SPX / SPXW</h2>
      <label>範圍 <select id="range">${[0, 1, 5, 21].map((n) => '<option value="' + n + '" ' + (historyDays === n ? 'selected' : '') + '>' + (n ? '最近 ' + n + ' 個有資料日' : '全部時段') + '</option>').join('')}</select></label></div>
      <div id="trend-chart"></div><input id="seek" class="timeline" type="range" min="${offset}" max="${frames.length - 1}" value="${position}" aria-label="報價時間">
      <div class="controls"><button id="back" aria-label="前一筆">←</button><button id="play">播放</button><button id="next" aria-label="後一筆">→</button>
      <select id="pick" aria-label="選取歷史快照">${frames
            .slice(offset)
            .map((f, i) => '<option value="' +
            (offset + i) +
            '">' +
            eastern(f.metrics.time) +
            ' ET · ' +
            (i + offset + 1) +
            '</option>')
            .join('')}</select>
      <span id="clock"></span></div>
      <p class="sub">每點是一筆成功入庫的快照，按順序等距排列，缺口與休市不補值。單位為十億美元 / 1% 遠期變動。</p></article>
      <div id="frame"></div>`;
        const seek = el('seek'), pick = el('pick');
        const drawFrame = (i) => {
            generation++;
            position = Math.max(offset, Math.min(i, frames.length - 1));
            seek.value = pick.value = String(position);
            el('next').disabled = position === frames.length - 1;
            el('back').disabled = position === offset;
            el('clock').textContent = position + 1 + ' / ' + frames.length;
            if (position === frames.length - 1)
                stop();
            const segment = frames.slice(offset, replay ? position + 1 : undefined);
            el('trend-chart').innerHTML = figure([segment.map((f) => f.metrics.net / 1e9)], ['淨 GEX'], eastern(segment[0].metrics.time).slice(5), eastern(last(segment).metrics.time).slice(5), position - offset);
            detail(frames[position], position, replay);
        };
        drawFrame(position);
        el('range').onchange = (e) => {
            stop();
            historyDays = Number(e.target.value);
            paint();
        };
        seek.oninput = pick.onchange = (e) => {
            stop();
            drawFrame(Number(e.target.value));
        };
        el('next').onclick = () => {
            stop();
            drawFrame(position + 1);
        };
        el('back').onclick = () => {
            stop();
            drawFrame(position - 1);
        };
        el('play').onclick = () => {
            if (timer) {
                stop();
                return;
            }
            if (position === frames.length - 1)
                drawFrame(offset);
            if (position === frames.length - 1)
                return;
            el('play').textContent = '暫停';
            timer = window.setInterval(() => drawFrame(position + 1), 1100);
        };
    }
    let eodRows = [];
    function external() {
        el('clear').hidden = !count && !eodRows.length;
        const area = el('eod');
        area.innerHTML = box('外部日終期權鏈', `<label class="upload">匯入 NDJSON<input id="end-file" type="file" accept=".ndjson,.jsonl"></label>
      <button id="forget-eod" ${eodRows.length ? '' : 'hidden'}>移除日終檔</button>
      <div id="end-info" role="status"></div>` +
            note('支援 Unusual Whales Data Shop 公開樣例的 SPX 或 SPXW 欄位。每行一份合約。按日期分組，僅統計收到的合約。淨 Gamma 為 Call 減 Put 的 Gamma × 未平倉量 × 100，未換算美元 GEX。缺少 Gamma 時只計可用合約。獨立檢視，不併入盤中行情或驗證。') +
            (eodRows.length
                ? table(['日期', '合約', 'Call OI', 'Put OI', '有 Gamma', '淨 Gamma'], eodRows.map(([date, r]) => [
                    date,
                    num(r.legs, 0),
                    num(r.calls, 0),
                    num(r.puts, 0),
                    num(r.usable, 0),
                    r.usable ? num(r.gamma) : '—',
                ]))
                : ''));
        el('forget-eod').onclick = () => {
            eodRows = [];
            external();
        };
        el('end-file').onchange = async (e) => {
            const input = e.target, file = input.files?.[0];
            if (!file)
                return;
            try {
                Journal.valid(file.size <= 64 * 1024 * 1024);
                const parsed = Journal.eod(await file.text());
                if (!input.isConnected)
                    return;
                eodRows = parsed;
                external();
            }
            catch {
                if (input.isConnected)
                    el('end-info').textContent =
                        '檔案無法使用。請核對日期、標的、合約代碼、OI、重複合約或 64 MiB 大小限制。';
            }
        };
    }
    function detail(f, i, replay) {
        const m = f.metrics, at = Date.parse(f.archived), current = m.curves[3];
        const prior = book.frames
            .slice(0, i)
            .reverse()
            .find((r) => comparison === 'previous' || eastern(r.metrics.time).slice(0, 10) < eastern(m.time).slice(0, 10));
        const shift = Journal.flip(m.curves)
            .map((x) => signed(x, 2) + '%')
            .join('、') || '區間內無交點';
        const model = Journal.asOf(book.daily, at), extended = Journal.asOf(book.extended, at);
        el('frame').innerHTML =
            cards([
                statBox('淨 GEX', billion(m.net), m.eligible ? '通過定價門檻' : '覆蓋不足 · 僅供診斷'),
                statBox('Call / Put', billion(current.call) + ' / ' + billion(-current.put), '正負方向是假設', 1),
                statBox('OI 覆蓋', num(100 * m.coverage, 1) + '%', num(m.used, 0) + ' / ' + num(m.count, 0) + ' 份定價', 2),
                statBox('零 Gamma 情境', shift, '七點間線性插值，非指數點位', 3),
            ]) +
                note('報價 ' +
                    eastern(m.time) +
                    ' ET · 入庫 ' +
                    eastern(at) +
                    ' ET · 相差 ' +
                    num((at - m.time) / 60000, 1) +
                    ' 分鐘 · 引擎 ' +
                    esc(f.engine.slice(0, 8))) +
                (replay
                    ? box('入庫當下可見的模型', table(['模型', '觀測日', '入庫 ET', '壓力分數'], [
                        ['七因子', model],
                        ['擴充模型', extended],
                    ].map(([name, r]) => {
                        const row = r;
                        return [
                            String(name),
                            esc(row?.observed.slice(0, 10) ?? '—'),
                            dateTime(row?.archived),
                            num(row?.metrics.score),
                        ];
                    })) + note('缺資料時不借用後來回填的分數。')) +
                        box('逐約重播', `<label class="upload">選取重播檔<input type="file" id="fixture" multiple accept=".gz"></label>
    <p class="copy">${esc(f.fixture.name)} · 可一次選多筆。壓縮檔僅在本分頁解壓，依月誌核對 SHA-256。</p>
    <div id="verify" role="status"></div><div id="chain-replay"></div>`)
                    : '') +
                box('遠期變動情境', `<div class="controls">比較基準 <select id="compare"><option value="previous">前一筆</option><option value="prior">上一觀測日末筆</option></select>
    ${prior ? eastern(prior.metrics.time) + ' ET · 淨變化 ' + billion(m.net - prior.metrics.net) : '無較早基準'}</div>` +
                    figure([m, ...(prior ? [prior.metrics] : [])].map((p) => p.curves.map((c) => (c.call - c.put) / 1e9)), prior ? ['選定時段', '比較基準'] : ['選定時段'], '−3%', '+3%', 3) +
                    table(['遠期變化', 'Call', 'Put', '淨 GEX', '相對基準'], m.curves.map((c, j) => {
                        const p = prior?.metrics.curves[j];
                        return [
                            signed(c.shock, 0) + '%',
                            billion(c.call),
                            billion(-c.put),
                            billion(c.call - c.put),
                            p ? billion(c.call - c.put - p.call + p.put) : '—',
                        ];
                    }))) +
                box('波動率曲面', surfaceTable(m));
        const compare = el('compare');
        compare.value = comparison;
        compare.onchange = () => {
            stop();
            comparison = compare.value;
            generation++;
            detail(f, i, replay);
        };
        if (!replay)
            return;
        const input = el('fixture');
        input.onclick = stop;
        input.onchange = () => {
            files = new Map(Array.from(input.files ?? []).map((file) => [file.name, file]));
            generation++;
            void replayChain(f);
        };
        if (files.has(f.fixture.name))
            void replayChain(f);
    }
    async function verifyFrame(f, file, id) {
        Journal.valid(file.size > 0 && file.size <= 32 * 1024 * 1024);
        const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
        Journal.valid(Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('') ===
            f.fixture.sha256);
        const reader = file.stream().pipeThrough(new DecompressionStream('gzip')).getReader();
        let length = 0;
        const chunks = [];
        for (;;) {
            const { value, done } = await reader.read();
            if (done)
                break;
            length += value.byteLength;
            if (length > 128 * 1024 * 1024 || id !== generation) {
                await reader.cancel();
                throw Error();
            }
            chunks.push(value);
        }
        const snapshot = JSON.parse(await new Blob(chunks).text());
        Journal.valid(id === generation);
        Journal.valid(snapshot.timestamp === f.observed && snapshot.source === 'dxfeed-demo');
        const chain = jsonChain(snapshot);
        const { summary, series } = SpxRisk.analyze(chain, f.metrics.curve ? [f.metrics.curve] : []);
        const net = summary.curves[3].call - summary.curves[3].put;
        Journal.valid(summary.used === f.metrics.used &&
            summary.count === f.metrics.count &&
            summary.coverage === f.metrics.coverage &&
            net === f.metrics.net);
        const sameDay = eastern(f.metrics.time).slice(0, 10);
        const strikes = new Map();
        const expiry = new Map();
        let zero = 0, zeroCount = 0;
        for (const [key, r] of series) {
            if (key.startsWith(sameDay))
                zero += r.net;
            for (const [strike, pair] of r.strikes) {
                const v = strikes.get(strike) ?? [0, 0];
                for (const side of [0, 1])
                    v[side] += Math.abs(pair[side]?.gex ?? 0);
                strikes.set(strike, v);
                if (key.startsWith(sameDay)) {
                    const z = expiry.get(strike) ?? [0, 0];
                    for (const side of [0, 1]) {
                        const gex = pair[side]?.gex;
                        if (typeof gex === 'number' && Number.isFinite(gex)) {
                            z[side] += Math.abs(gex);
                            zeroCount++;
                        }
                    }
                    expiry.set(strike, z);
                }
            }
        }
        const peak = (side) => [...strikes].sort((a, b) => b[1][side] - a[1][side])[0]?.[0];
        const zeroPeak = (side) => [...expiry].filter((x) => x[1][side] > 0).sort((a, b) => b[1][side] - a[1][side])[0]?.[0];
        return { chain, series, zero, peak, zeroPeak, zeroCount };
    }
    async function replayChain(f) {
        const id = generation, host = el('chain-replay'), message = el('verify');
        host.replaceChildren();
        const file = files.get(f.fixture.name);
        if (!file) {
            message.textContent = '選取的檔案中沒有本時段的重播檔。';
            return;
        }
        message.textContent = '核對摘要與重算定價中…';
        try {
            const { chain, series, zero, peak } = await verifyFrame(f, file, id);
            if (id !== generation)
                return;
            message.textContent =
                '已核對雜湊、時間、合約數、OI 覆蓋與淨 GEX。0DTE 淨 GEX ' +
                    billion(zero) +
                    ' 十億美元 / 1%。全期限絕對 GEX 最大履約價 Call ' +
                    num(peak(0)) +
                    '、Put ' +
                    num(peak(1)) +
                    '。星號表示報價距現在超過 30 分鐘。';
            renderChain(host, chain, series, null);
        }
        catch {
            if (id === generation) {
                host.replaceChildren();
                message.textContent = '拒絕載入。請確認壓縮檔、時間、SHA-256 及定價版本與月誌一致。';
            }
        }
    }
    function paint() {
        stop();
        generation++;
        const tab = ['brief', 'gamma', 'performance', 'replay'].find((t) => location.hash === '#' + t) ?? 'health';
        document.querySelectorAll('#tabs a').forEach((a) => {
            if (a.getAttribute('href') === '#' + tab)
                a.setAttribute('aria-current', 'page');
            else
                a.removeAttribute('aria-current');
        });
        el('clear').hidden = !count && !eodRows.length;
        el('scope').textContent = count ? '本機資料' : '公開資料';
        source.textContent = count
            ? historyLabel +
                count +
                ' 份檔案 · ' +
                book.frames.length +
                ' 筆 SPX · ' +
                book.daily.length +
                ' 筆日線（含修訂）'
            : market
                ? '公開快照 · ' + dateTime(market.checked) + ' ET'
                : '尚無公開快照，可載入歷史檔';
        if (tab === 'brief')
            dailyBrief();
        else if (tab === 'health')
            health();
        else if (tab === 'performance')
            performance();
        else {
            sequence(tab === 'replay');
            if (tab === 'gamma') {
                view.insertAdjacentHTML('beforeend', '<div id="eod"></div>');
                external();
            }
        }
    }
    function install(input) {
        const parsed = Journal.read(input);
        book = parsed;
        historyLabel = '';
        count = Object.keys(input).length;
        position = Math.max(0, book.frames.length - 1);
        files.clear();
        historyDays = 0;
        paint();
    }
    el('files').onchange = async (e) => {
        const input = e.target, list = Array.from(input.files ?? []);
        if (!list.length)
            return;
        const id = ++importVersion;
        input.value = '';
        stop();
        try {
            Journal.valid(list.reduce((a, f) => a + f.size, 0) <= 96 * 1024 * 1024 &&
                new Set(list.map((f) => f.name)).size === list.length);
            const pairs = await Promise.all(list.map(async (file) => [file.name, await file.text()]));
            if (id === importVersion)
                install(Object.fromEntries(pairs));
        }
        catch {
            if (id === importVersion)
                source.textContent = '載入失敗，保留上次資料。請核對檔名、欄位、重複紀錄與總大小（上限 96 MiB）。';
        }
    };
    el('clear').onclick = () => {
        importVersion++;
        eodRows = [];
        install({});
    };
    window.addEventListener('hashchange', paint);
    window.addEventListener('pagehide', stop);
    document.addEventListener('visibilitychange', () => {
        if (document.hidden)
            stop();
    });
    async function start() {
        const seed = JSON.parse(el('seed').textContent ?? '{}');
        el('seed').remove();
        if (seed.files) {
            calendar = seed.calendar;
            market = seed.market;
            directory = seed.directory;
            install(seed.files);
            if (/^[a-f0-9]{40}$/.test(seed.revision))
                historyLabel = '版本 ' + seed.revision.slice(0, 7) + ' · ';
            for (const item of seed.fixtures ?? (seed.fixture ? [seed.fixture] : [])) {
                const { name, encoded } = item;
                files.set(name, new File([Uint8Array.from(atob(encoded), (c) => c.charCodeAt(0))], name));
            }
            if (files.size && ['#brief', '#replay'].includes(location.hash))
                paint();
            return;
        }
        paint();
        const load = async (name) => {
            try {
                const response = await fetch('./' + name + '.json', {
                    cache: 'no-store',
                    credentials: 'omit',
                    redirect: 'error',
                    signal: AbortSignal.timeout(12000),
                });
                if (response.ok)
                    return await response.json();
            }
            catch {
                /* File imports stay usable without a network. */
            }
        };
        const [m, c, s] = await Promise.all(['market', 'calendar', 'series'].map(load));
        market = m;
        calendar = c;
        directory = s?.date;
        if (!eodRows.length && (!count || !['#replay', '#gamma'].includes(location.hash)))
            paint();
    }
    void start().catch(() => {
        source.textContent = '資料格式不符，請重新選擇歷史檔。';
    });
})();
