'use strict';
// Data connection settings for the options page. The panel drives the page's own feeds and files.
// It has no text input: credentials belong to the local collector, and addresses are fixed.
const ConnectionSettings = (() => {
    const storageKey = 'monitor-connection-v1';
    const kinds = ['demo', 'file', 'occ', 'feed'];
    const paces = [30, 60, 300, 900];
    const names = {
        demo: '示範延遲行情',
        file: '個人 RT 或本機檔案',
        occ: 'OCC 清單與延遲報價',
        feed: '網站授權來源',
    };
    const segment = /^[A-Za-z_][\w -]{0,39}$/;
    const fail = (text) => {
        throw Error('', { cause: text });
    };
    // ---- Preferences: enumerated choices and JSON field names only.
    const isPath = (value) => typeof value === 'string' && value.length <= 90 && value.split('.').every((key) => segment.test(key));
    const isRecord = (value) => typeof value === 'object' && value !== null && !Array.isArray(value);
    function cleanFields(value) {
        if (!isRecord(value))
            return;
        const text = (key) => value[key];
        const { rows, timestamp } = value;
        if (rows !== '$' && !isPath(rows))
            return;
        if (typeof timestamp !== 'string' || !isPath(timestamp.replace(/^\*\./, '')))
            return;
        if (!['option', 'bid', 'ask'].every((key) => isPath(value[key])))
            return;
        if (!['oi', 'iv', 'gamma'].every((key) => value[key] === '' || isPath(value[key])))
            return;
        return {
            rows, timestamp, option: text('option'), bid: text('bid'), ask: text('ask'),
            oi: text('oi'), iv: text('iv'), gamma: text('gamma'), percent: value.percent === true,
        };
    }
    function clean(value) {
        if (!isRecord(value) || !kinds.includes(value.source))
            return;
        const fields = cleanFields(value.fields);
        return {
            source: value.source,
            pace: paces.includes(value.pace) ? value.pace : 30,
            autostart: value.autostart !== false,
            ...(fields && { fields }),
        };
    }
    function loadPreferences() {
        try {
            return clean(JSON.parse(localStorage.getItem(storageKey) ?? 'null'));
        }
        catch { }
    }
    function savePreferences(value) {
        try {
            if (value)
                localStorage.setItem(storageKey, JSON.stringify(clean(value)));
            else
                localStorage.removeItem(storageKey);
            return true;
        }
        catch {
            return false;
        }
    }
    // ---- Custom JSON. Only field names found in the selected file are offered.
    function at(value, path) {
        for (const key of path.split('.')) {
            if (!isRecord(value) || !Object.hasOwn(value, key))
                return;
            value = value[key];
        }
        return value;
    }
    function discover(source) {
        const tables = [], scalars = [];
        const queue = [[source, '', 0]];
        for (let i = 0; i < queue.length && i < 400; i++) {
            const [value, path, depth] = queue[i];
            if (Array.isArray(value)) {
                const sample = value.slice(0, 20);
                if (!sample.length || !sample.every(isRecord))
                    continue;
                const fields = new Set();
                for (const row of sample)
                    for (const key of Object.keys(row).filter((k) => segment.test(k))) {
                        const inner = row[key];
                        if (isRecord(inner)) {
                            for (const child of Object.keys(inner))
                                if (segment.test(child))
                                    fields.add(key + '.' + child);
                        }
                        else if (!Array.isArray(inner))
                            fields.add(key);
                    }
                tables.push({ path: path || '$', count: value.length, fields: [...fields].filter(isPath).slice(0, 200) });
            }
            else if (isRecord(value)) {
                if (depth < 3)
                    for (const key of Object.keys(value).slice(0, 200))
                        if (segment.test(key))
                            queue.push([value[key], path ? path + '.' + key : key, depth + 1]);
            }
            else if (path && value !== null)
                scalars.push(path);
        }
        return { tables: tables.sort((a, b) => b.count - a.count), scalars: scalars.filter(isPath) };
    }
    const aliases = {
        option: ['option', 'optionsymbol', 'contractsymbol', 'contract', 'occsymbol', 'osi', 'symbol', 'ticker'],
        bid: ['bid', 'bidprice'],
        ask: ['ask', 'askprice', 'offer'],
        oi: ['openinterest', 'oi'],
        iv: ['iv', 'impliedvolatility', 'midiv'],
        gamma: ['gamma'],
        time: ['timestamp', 'asof', 'quotetime', 'updated', 'updatedat', 'lastupdated', 'datetime', 'time'],
    };
    function pickAlias(fields, wanted) {
        const paths = [...fields].sort((a, b) => a.split('.').length - b.split('.').length);
        const short = (path) => path.split('.').at(-1).toLowerCase().replace(/[^a-z0-9]/g, '');
        for (const alias of wanted) {
            const found = paths.find((path) => short(path) === alias);
            if (found)
                return found;
        }
        return '';
    }
    function suggest({ tables, scalars }, rows = tables[0]?.path ?? '') {
        const fields = tables.find((table) => table.path === rows)?.fields ?? [];
        const rowTime = pickAlias(fields, aliases.time);
        return {
            rows,
            timestamp: pickAlias(scalars, aliases.time) || (rowTime && '*.' + rowTime),
            option: pickAlias(fields, aliases.option),
            bid: pickAlias(fields, aliases.bid),
            ask: pickAlias(fields, aliases.ask),
            oi: pickAlias(fields, aliases.oi),
            iv: pickAlias(fields, aliases.iv),
            gamma: pickAlias(fields, aliases.gamma),
            percent: false,
        };
    }
    function moment(value) {
        if (typeof value === 'string' && /^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?$/.test(value))
            return Date.parse(value.replace(' ', 'T') + (/(Z|[+-]\d\d:\d\d)$/.test(value) ? '' : 'Z'));
        const number = typeof value === 'string' && /^\d{10,13}(?:\.\d+)?$/.test(value) ? Number(value) : value;
        if (typeof number !== 'number' || !(number >= 1e9 && number < 1e13))
            return NaN;
        return Math.round(number < 1e11 ? number * 1000 : number);
    }
    function contract(value) {
        if (typeof value !== 'string')
            return;
        const text = value.trim().replace(/^O:/, '');
        const occ = /^(SPXW?) *(\d{6}[CP]\d{8})$/.exec(text);
        if (occ)
            return occ[1] + occ[2];
        const short = /^\.(SPXW?\d{6}[CP])(\d{1,5}(?:\.\d{1,3})?)$/.exec(text);
        if (short)
            return short[1] + String(Math.round(Number(short[2]) * 1000)).padStart(8, '0');
    }
    // The result carries no provider label, so a mapped file can never claim to be licensed or live.
    function convert(source, map) {
        const rows = map.rows === '$' ? source : at(source, map.rows);
        if (!Array.isArray(rows) || !rows.length)
            return fail('找不到合約資料陣列「' + map.rows + '」');
        const perRow = map.timestamp.startsWith('*.') ? map.timestamp.slice(2) : '';
        let latest = perRow ? 0 : moment(at(source, map.timestamp));
        const options = rows.map((row, i) => {
            const where = '第 ' + (i + 1) + ' 筆';
            const number = (path, label, required = false) => {
                const raw = path ? at(row, path) : null;
                if (raw == null || raw === '')
                    return required ? fail(where + '缺少' + label) : null;
                const value = typeof raw === 'string' && /^\d+(?:\.\d+)?$/.test(raw.trim()) ? Number(raw) : raw;
                if (typeof value !== 'number' || !Number.isFinite(value) || value < 0)
                    return fail(where + label + '不是有效數字');
                return value;
            };
            const option = contract(at(row, map.option)) ?? fail(where + '不是 SPX 或 SPXW 的 OCC 合約代碼');
            if (perRow) {
                const stamp = moment(at(row, perRow));
                if (!Number.isFinite(stamp))
                    return fail(where + '時間無效');
                latest = Math.max(latest, stamp);
            }
            const bid = number(map.bid, '買價', true), ask = number(map.ask, '賣價', true), iv = number(map.iv, 'IV');
            if (bid > ask)
                return fail(where + '買價高於賣價');
            return {
                option, bid, ask,
                open_interest: number(map.oi, '未平倉量'),
                iv: iv !== null && map.percent ? iv / 100 : iv,
                gamma: number(map.gamma, 'Gamma'),
            };
        });
        if (!Number.isFinite(latest))
            return fail('資料時間須為 ISO 8601 或 Unix 時間');
        return { timestamp: new Date(latest).toISOString(), data: { symbol: 'SPX', options } };
    }
    const isNative = (source) => isRecord(source) && isRecord(source.data) && Array.isArray(source.data.options);
    // ---- State and diagnostics.
    // Licensed quotes count as live only while the chain, SPX and VIX are all inside 60 seconds.
    function realtime(summary, now = Date.now()) {
        if (!summary?.synchronized || !summary.eligible || summary.time > now)
            return false;
        const stamps = ['SPX', 'VIX'].map((name) => summary.indices?.Trade?.[name]?.time);
        return (stamps.every((time) => typeof time === 'number' && Number.isSafeInteger(time) && time <= now) &&
            now <= SpxRisk.expiresAt(summary));
    }
    function describe(report, now = Date.now()) {
        if (!report || report.phase === 'stopped')
            return { tone: 'off', label: '未連線' };
        if (report.phase === 'connecting')
            return { tone: 'off', label: '連線中' };
        if (report.phase === 'failed')
            return { tone: 'bad', label: '讀取失敗' };
        if (report.phase === 'retrying')
            return { tone: 'bad', label: '連線中斷 · 重試中' };
        if (report.kind === 'demo' || report.kind === 'occ')
            return { tone: 'demo', label: '示範 · 延遲行情' };
        const { chain, summary } = report;
        if (chain?.licensed) {
            const feed = report.kind === 'feed';
            return realtime(summary, now)
                ? { tone: 'live', label: (feed ? '授權來源' : '個人') + ' RT · 60 秒內' }
                : { tone: 'file', label: (feed ? '授權來源' : '個人授權快照') + ' · 非即時' };
        }
        if (chain?.dx)
            return { tone: 'demo', label: '示範 · 延遲測試檔' };
        if (chain?.inventory)
            return { tone: 'file', label: '本機檔 · 僅未平倉量' };
        if (chain?.theta)
            return { tone: 'file', label: chain.intraday ? '本機檔 · 盤中快照' : '本機檔 · 日終報價' };
        return { tone: 'file', label: report.kind === 'feed' ? '網站來源 · 檢視用' : '本機檔 · 檢視用' };
    }
    function reason(error, kind) {
        if (!(error instanceof Error))
            return '未知錯誤';
        if (typeof error.cause === 'string')
            return error.cause;
        const known = {
            C1: 'C1 合約目錄過期或無法讀取',
            DX: '部分合約缺少延遲報價或未平倉量',
            OCC_DATE: '需要紐約當日的 OCC 清單',
            OCC_READ: '擴充功能未回傳 OCC 清單',
        };
        if (known[error.message])
            return known[error.message];
        if (error.name === 'TimeoutError')
            return '連線逾時';
        if (error.name === 'NotFoundError')
            return '檔案已移動或刪除';
        if (error.name === 'NotReadableError')
            return '檔案正在寫入或無法讀取';
        if (error.name === 'NotAllowedError')
            return '瀏覽器已撤回讀檔權限，請重新選取';
        if (error.name === 'SyntaxError')
            return 'JSON 內容不完整或格式錯誤';
        if (kind !== 'file' && error.name === 'TypeError')
            return '網路中斷或來源拒絕連線';
        return kind === 'file' ? '格式、欄位或合約內容不符' : '來源回應不完整或格式不符';
    }
    function age(time) {
        const minutes = typeof time === 'number' ? Math.floor((Date.now() - time) / 60000) : 0;
        if (minutes < 60)
            return quoteAge(time);
        if (minutes < 1440)
            return Math.floor(minutes / 60) + ' 小時 ' + (minutes % 60) + ' 分';
        return Math.floor(minutes / 1440) + ' 天 ' + Math.floor((minutes % 1440) / 60) + ' 小時';
    }
    function inspect(chain, publicFeed, now = Date.now()) {
        const facts = chainFacts(chain);
        const problem = chainProblem(chain, facts, publicFeed, now);
        const elapsed = now - chain.time;
        const checks = [
            problem
                ? { level: 'bad', label: '讀取規則', text: problem }
                : { level: 'ok', label: '讀取規則', text: '格式與合約通過頁面檢查' },
            {
                level: facts.roots.length === 2 ? 'ok' : 'warn',
                label: '合約',
                text: fmt(chain.count, 0) + ' 份 · ' + facts.roots.join(' + '),
            },
        ];
        if (!chain.inventory)
            checks.push({
                level: facts.valid ? 'ok' : 'bad',
                label: '雙向報價',
                text: fmt(facts.valid, 0) + ' / ' + fmt(chain.count || facts.total, 0) + ' 份有效',
            });
        if (Number.isFinite(chain.time) && elapsed >= 0)
            checks.push({
                level: elapsed <= (chain.licensed ? 60000 : 1800000) ? 'ok' : 'warn',
                label: '資料時間',
                text: '最新資料距今 ' + age(chain.time),
            });
        if (!chain.dx) {
            checks.push({ level: 'warn', label: '用途', text: '此格式僅供檢視，不計算盤中合併分數，也不標示為 RT' });
            return checks;
        }
        const { summary } = SpxRisk.analyze(chain, riskRates);
        checks.push({
            level: summary.eligible ? 'ok' : 'warn',
            label: 'Gamma 與 GEX',
            text: '可定價未平倉量 ' + fmt(summary.coverage * 100, 0) + '%' + (summary.eligible ? '' : '，未達完整試算條件'),
        });
        if (!chain.licensed) {
            checks.push({ level: 'warn', label: '即時條件', text: '延遲測試資料，不是 RT' });
            return checks;
        }
        for (const name of ['SPX', 'VIX']) {
            const time = chain.indices?.Trade?.[name]?.time;
            const fresh = typeof time === 'number' && time <= now && now - time <= 60000;
            checks.push({
                level: fresh ? 'ok' : 'warn',
                label: name + ' 指數',
                text: time == null ? '檔案未附指數報價' : '距今 ' + age(time),
            });
        }
        checks.push(realtime(summary, now)
            ? { level: 'ok', label: '即時條件', text: '全鏈、SPX 與 VIX 均在 60 秒內' }
            : { level: 'warn', label: '即時條件', text: '未同時符合 60 秒時限，可檢視但不標示為 RT' });
        return checks;
    }
    // Ask the delayed service for six listed contracts, with the same request the full chain uses.
    async function probeQuotes(listed, withOI, signal) {
        const label = '延遲報價';
        const sample = [...new Set([1, 3, 5, 7, 9, 11].map((i) => listed[Math.floor((i * listed.length) / 12)]))];
        try {
            const response = await fetch('https://demo.dxfeed.com/webservice/rest/events.json', {
                method: 'POST',
                body: new URLSearchParams({
                    events: withOI ? 'Quote,Summary' : 'Quote', symbols: sample.join(','), timeout: '5',
                }),
                cache: 'no-store',
                credentials: 'omit',
                referrerPolicy: 'no-referrer',
                redirect: 'error',
                signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
            });
            if (!response.ok)
                return { level: 'bad', label, text: '服務回應 HTTP ' + response.status };
            const { Quote = {}, Summary = {} } = await response.json();
            const times = [];
            for (const name of sample) {
                const quote = Quote[name];
                if (DelayedTest.usable(name, quote, Summary[name], withOI))
                    times.push(quote.bidTime, quote.askTime);
            }
            const found = times.length / 2;
            const text = '抽查 ' + sample.length + ' 份，' + found + ' 份完整';
            if (!found)
                return { level: 'bad', label, text };
            return {
                level: found === sample.length ? 'ok' : 'warn', label,
                text: text + ' · 最新一側距今 ' + age(Math.max(...times)),
            };
        }
        catch (error) {
            signal.throwIfAborted();
            return { level: 'bad', label, text: reason(error, 'demo') };
        }
    }
    async function testDemo(signal) {
        const checks = [];
        let listed, data;
        const label = '合約目錄';
        try {
            const response = await fetch('./series.json', {
                cache: 'no-cache',
                credentials: 'omit',
                redirect: 'error',
                signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
            });
            if (!response.ok)
                return [{ level: 'bad', label, text: '網站回應 HTTP ' + response.status }];
            data = await response.json();
        }
        catch (error) {
            signal.throwIfAborted();
            return [{ level: 'bad', label, text: reason(error, 'demo') }];
        }
        try {
            listed = [...DelayedTest.directory(data, Date.now()).keys()];
        }
        catch {
            return [{ level: 'bad', label, text: reason(Error('C1'), 'demo') }];
        }
        const today = data.date === DelayedTest.nyDay(Date.now());
        checks.push({
            level: today ? 'ok' : 'warn', label,
            text: data.date + (today ? '' : '（沿用較早目錄）') + ' · ' + fmt(listed.length, 0) + ' 份合約',
        });
        const [quotes, indices] = await Promise.all([
            probeQuotes(listed, true, signal),
            DelayedTest.indices(signal),
        ]);
        signal.throwIfAborted();
        const stamps = ['SPX', 'VIX'].map((name) => indices?.Trade?.[name]?.time);
        const complete = stamps.every((time) => Number.isSafeInteger(time));
        checks.push(quotes, {
            level: complete ? 'ok' : 'warn', label: 'SPX 與 VIX',
            text: complete
                ? 'SPX 距今 ' + age(stamps[0]) + ' · VIX 距今 ' + age(stamps[1])
                : '缺少指數，逐約報價仍可用，但不計算盤中合併分數',
        });
        checks.push({ level: 'warn', label: '即時條件', text: '測試服務約延遲 15 分鐘，不是 RT' });
        return checks;
    }
    async function testOCC(signal) {
        let listed;
        try {
            const file = await DelayedTest.fromExtension(signal);
            listed = [...DelayedTest.inventory(await file.text(), Date.now()).keys()];
            if (!listed.length)
                throw Error('OCC_READ');
        }
        catch (error) {
            signal.throwIfAborted();
            return [{ level: 'bad', label: 'OCC 清單', text: reason(error, 'occ') }];
        }
        return [
            { level: 'ok', label: 'OCC 清單', text: fmt(listed.length, 0) + ' 份合約與未平倉量' },
            await probeQuotes(listed, false, signal),
            { level: 'warn', label: '即時條件', text: '測試服務約延遲 15 分鐘，不是 RT' },
        ];
    }
    async function readText(file) {
        if (!file.size)
            return fail('檔案沒有內容');
        if (file.size > 48 * 1024 * 1024)
            return fail('檔案超過 48 MiB');
        return file.text();
    }
    function startup(saved, controls) {
        if (!saved)
            return { start: controls.feed ? 'feed' : 'demo', message: '' };
        const { source, pace } = saved;
        const wait = (message) => ({ message, pace });
        if (source === 'file')
            return wait('已設為個人或本機檔案。請在「資料連線設定」選取檔案，頁面不會改用示範行情。');
        if (!saved.autostart)
            return wait('自動連線已關閉。可在「資料連線設定」按「連線」。');
        if (source === 'occ' && !controls.occ)
            return wait('未偵測到 OCC 擴充功能。請在「資料連線設定」改選其他來源。');
        if (source === 'feed' && !controls.feed)
            return wait('此網站目前沒有授權公開來源。請在「資料連線設定」改選其他來源。');
        return { start: source, message: '', pace };
    }
    // ---- Panel. File names and field names are written as text, never as markup.
    let latest, selectedFile, expanded = false, reveal = false, view;
    const card = (kind, chip, tone, text) => `<label class="connection-source" data-source="${kind}"><input type="radio" name="connection-source" value="${kind}">
      <span><b>${names[kind]}</b><i class="connection-chip" data-tone="${tone}">${chip}</i><small>${text}</small></span></label>`;
    const fieldSelect = (name, label) => `<label>${label}<select data-field="${name}"></select></label>`;
    const markup = `<div class="row"><h2>資料連線設定</h2><span class="connection-chip" data-part="mode"></span></div>
    <p class="note compact" data-part="state"></p>
    <div class="connection-actions"><button type="button" data-part="reconnect"></button><button type="button" data-part="stop">停止並清除</button></div>
    <details data-part="settings"><summary>選擇來源、測試與偏好</summary>
      <fieldset class="connection-sources"><legend>資料來源</legend>
      ${card('demo', 'DEMO', 'demo', '免帳號。瀏覽器直接查詢 C1 合約目錄與 dxFeed 測試服務，約延遲 15 分鐘。')}
      ${card('file', '本機', 'file', '讀取你選取的授權快照、ThetaData、OCC、Cboe CSV 或自訂 JSON。符合 60 秒時限才標示為 RT。')}
      ${card('occ', 'DEMO', 'demo', '以選用擴充功能取得 OCC 清單與未平倉量，報價仍來自延遲測試服務。')}
      ${card('feed', '授權', 'file', '由網站維護者設定的公開來源。時效依檔案時間判斷。')}</fieldset>
      <div data-for="demo" class="connection-options"><label>更新間隔 <select data-part="pace"><option value="30">每 30 秒</option><option value="60">每分鐘</option><option value="300">每 5 分鐘</option><option value="900">每 15 分鐘</option></select></label></div>
      <div data-for="file" class="connection-options">
        <ol class="note"><li>dxFeed 或 ThetaData 憑證只在本機收集器設定。<a class="accent" href="https://github.com/Yamamoto789/monitor#spx-sync">設定步驟 ↗</a></li>
          <li>需有正式即時權限，執行 <code>monitor-collector sync dx-live --watch</code>。</li>
          <li>選取收集器寫入的 <code>runtime/spx/dx-live.json</code>，頁面每 2 秒檢查更新。</li></ol>
        <button type="button" data-part="pick">選取並追蹤檔案</button>
        <label data-part="upload">選取檔案（此瀏覽器僅支援單次讀取）<input type="file" accept=".csv,.json"></label>
        <p class="note compact" data-part="file"></p>
        <fieldset class="connection-fields" data-part="mapping" hidden><legend>自訂 JSON 欄位</legend>
          ${fieldSelect('rows', '合約陣列')}${fieldSelect('timestamp', '資料時間')}${fieldSelect('option', 'OCC 合約代碼')}
          ${fieldSelect('bid', '買價')}${fieldSelect('ask', '賣價')}${fieldSelect('oi', '未平倉量（選填）')}
          ${fieldSelect('iv', 'IV（選填）')}<label>IV 單位<select data-field="percent"><option value="">小數，0.2 = 20%</option><option value="1">百分比，20 = 20%</option></select></label>${fieldSelect('gamma', 'Gamma（選填）')}
          <p class="note compact">每筆須有買價和賣價。自訂檔僅供檢視，不標示為 RT，也不計算盤中合併分數。</p></fieldset>
        <p class="note compact">檔案只在此瀏覽器讀取，不會上傳。來源標記由檔案自述，頁面無法證明授權。</p></div>
      <label class="connection-auto"><input type="checkbox" data-part="autostart"> 開啟期權頁時自動連線</label>
      <div class="connection-actions"><button type="button" data-part="test">測試連線</button><button type="button" data-part="apply">儲存並連線</button><button type="button" data-part="defaults" class="plain">還原預設</button></div>
      <p class="note compact" data-part="message" role="status"></p>
      <ul class="connection-checks" data-part="checks"></ul>
      <p class="note compact">測試不會更換目前的行情。偏好只存在此瀏覽器，僅含來源、更新間隔、自動連線與欄位名稱。</p>
    </details>`;
    function mount(host, controls) {
        const saved = loadPreferences();
        host.innerHTML = markup;
        const part = (name) => host.querySelector(`[data-part="${name}"]`);
        const field = (name) => host.querySelector(`[data-field="${name}"]`);
        const button = (name) => part(name);
        const radios = [...host.querySelectorAll('[name="connection-source"]')];
        const details = part('settings');
        const pace = part('pace');
        const autostart = part('autostart');
        const upload = part('upload').querySelector('input');
        let source = 'demo', fields = saved?.fields, found, testing;
        function select(kind) {
            source = kind;
            for (const radio of radios)
                radio.checked = radio.value === kind;
            for (const zone of host.querySelectorAll('[data-for]'))
                zone.hidden = zone.dataset.for !== kind;
            // A browser cannot reopen a personal file by itself.
            autostart.closest('label').hidden = kind === 'file';
        }
        function showChecks(checks, message = '') {
            const marks = { ok: '通過', warn: '注意', bad: '未通過' };
            part('message').textContent = message;
            part('checks').replaceChildren(...checks.map(({ level, label, text }) => {
                const row = document.createElement('li');
                row.dataset.level = level;
                for (const [tag, value] of [['b', marks[level]], ['strong', label], ['span', text]]) {
                    const cell = document.createElement(tag);
                    cell.textContent = value;
                    row.append(cell);
                }
                return row;
            }));
        }
        function paint() {
            const { tone, label } = describe(latest);
            const mode = part('mode');
            if (mode.textContent !== label)
                mode.textContent = label;
            mode.dataset.tone = tone;
            const active = latest && latest.phase !== 'stopped';
            const text = !latest
                ? '尚未連線。'
                : [
                    names[latest.kind],
                    { connecting: '正在核對資料', connected: '', retrying: '', failed: '', stopped: '已停止' }[latest.phase],
                    latest.detail,
                    latest.phase === 'retrying' && latest.seconds + ' 秒後重試' + (latest.time ? '，保留前次資料' : ''),
                    latest.phase !== 'stopped' && latest.time && '最新資料距今 ' + age(latest.time),
                    latest.phase === 'connected' && (latest.seconds ? '每 ' + latest.seconds + ' 秒檢查' : '單次快照'),
                ].filter(Boolean).join(' · ');
            if (part('state').textContent !== text)
                part('state').textContent = text;
            button('reconnect').textContent = active ? '重新連線' : '連線';
            button('stop').hidden = !active;
            const file = selectedFile;
            part('file').textContent = file
                ? '已選取 ' + (file.name || '檔案') + (file.tracked ? ' · 追蹤更新' : ' · 單次讀取') +
                    (file.convert ? ' · 使用自訂欄位' : '')
                : '尚未選取檔案。重新整理頁面後須再次選取。';
        }
        function currentFields() {
            const value = (name) => field(name).value;
            return {
                rows: value('rows'), timestamp: value('timestamp'), option: value('option'), bid: value('bid'),
                ask: value('ask'), oi: value('oi'), iv: value('iv'), gamma: value('gamma'), percent: value('percent') === '1',
            };
        }
        function fillFields(map) {
            if (!found)
                return;
            const rows = found.tables.find((table) => table.path === map.rows)?.fields ?? [];
            const fill = (name, options, value) => {
                const list = field(name);
                list.replaceChildren(new Option('未選取', ''), ...options.map(([id, text]) => new Option(text, id)));
                list.value = options.some(([id]) => id === value) ? value : '';
            };
            fill('rows', found.tables.map((t) => [t.path, (t.path === '$' ? '最外層陣列' : t.path) + ' · ' + fmt(t.count, 0) + ' 筆']), map.rows);
            fill('timestamp', [
                ...found.scalars.map((path) => [path, path]),
                ...rows.map((path) => ['*.' + path, '各合約 ' + path + ' 的最新時間']),
            ], map.timestamp);
            for (const name of ['option', 'bid', 'ask', 'oi', 'iv', 'gamma'])
                fill(name, rows.map((path) => [path, path]), map[name]);
            field('percent').value = map.percent ? '1' : '';
        }
        // Never mutate the choice used by the live connection. A mapping applies on the next connection.
        function applyFields() {
            const map = cleanFields(currentFields());
            if (map)
                fields = map;
            if (selectedFile)
                selectedFile = {
                    ...selectedFile,
                    convert: map && ((text) => ({ ...jsonChain(convert(JSON.parse(text), map)), origin: '自訂 JSON 欄位' })),
                };
            paint();
            return Boolean(map);
        }
        function prepare(text) {
            const json = /^\s*[{[]/.test(text) ? JSON.parse(text) : undefined;
            const custom = json !== undefined && !isNative(json);
            part('mapping').hidden = !custom;
            if (!custom) {
                found = undefined;
                if (selectedFile?.convert)
                    selectedFile = { ...selectedFile, convert: undefined };
                paint();
                return true;
            }
            const previous = found && currentFields();
            found = discover(json);
            const fits = (map) => {
                const table = found.tables.find((t) => t.path === map?.rows);
                return map && table && [map.option, map.bid, map.ask].every((path) => table.fields.includes(path));
            };
            fillFields([previous, fields].find(fits) ?? suggest(found));
            return applyFields();
        }
        function takeFile(choice) {
            selectedFile = choice;
            found = undefined;
            part('mapping').hidden = true;
            paint();
        }
        // Resolves to true when the selected source can be read under the page's rules.
        async function runTest() {
            testing?.abort();
            const task = (testing = new AbortController());
            const kind = source;
            showChecks([], '正在測試' + names[kind] + '…');
            button('test').disabled = true;
            let checks;
            try {
                if (kind === 'demo')
                    checks = await testDemo(task.signal);
                else if (kind === 'occ')
                    checks = await testOCC(task.signal);
                else {
                    const file = kind === 'feed' ? await controls.readFeed(task.signal) : await selectedFile?.read();
                    if (!file)
                        checks = [{ level: 'bad', label: '檔案', text: '請先選取檔案' }];
                    else {
                        const text = await readText(file);
                        if (task.signal.aborted)
                            return false;
                        if (kind === 'file' && !prepare(text))
                            checks = [{ level: 'bad', label: '欄位對應', text: '請選取合約陣列、資料時間、合約代碼、買價與賣價' }];
                        else {
                            const convertText = kind === 'file' ? selectedFile?.convert : undefined;
                            checks = inspect(convertText ? convertText(text) : readChain(text), kind === 'feed');
                        }
                    }
                }
            }
            catch (error) {
                checks = [{ level: 'bad', label: '讀取', text: reason(error, kind) }];
            }
            finally {
                if (testing === task)
                    button('test').disabled = false;
            }
            if (task.signal.aborted || !host.isConnected)
                return false;
            const clock = new Date().toISOString().slice(11, 19) + ' UTC';
            const failed = checks.some((c) => c.level === 'bad');
            const verdict = failed
                ? '測試未通過'
                : checks.some((c) => c.level === 'warn') ? '可以連線，請留意下列項目' : '測試通過';
            showChecks(checks, verdict + ' · ' + clock);
            return !failed;
        }
        async function choose() {
            if (!controls.pick) {
                showChecks([], '選取檔案後，再按一次「儲存並連線」。');
                upload.click();
                return false;
            }
            try {
                const choice = await controls.pick();
                if (!host.isConnected)
                    return false;
                takeFile(choice);
                return await runTest();
            }
            catch (error) {
                if (!(error instanceof Error && error.name === 'AbortError'))
                    showChecks([], reason(error, 'file'));
                return false;
            }
        }
        async function start(kind) {
            if (kind === 'file') {
                if (!selectedFile && !(await choose()))
                    return;
                // A custom file without a complete mapping has no reader yet.
                if (found && !selectedFile?.convert)
                    return showChecks([], '請先完成自訂 JSON 欄位對應。');
                controls.file(selectedFile);
            }
            else if (kind === 'demo')
                controls.demo(Number(pace.value));
            else if (kind === 'occ' && controls.occ)
                controls.occ();
            else if (kind === 'feed' && controls.feed)
                controls.feed();
            else
                showChecks([], '此來源目前無法使用。');
        }
        for (const radio of radios) {
            const kind = radio.value;
            const box = radio.closest('label');
            if (kind === 'feed')
                box.hidden = !controls.feed;
            if (kind === 'occ' && !controls.occ) {
                radio.disabled = true;
                box.querySelector('small').textContent = '未偵測到擴充功能。安裝連結在下方「其他資料來源與本機檔案」。';
            }
            radio.onchange = () => {
                testing?.abort();
                button('test').disabled = false;
                select(kind);
                showChecks([]);
            };
        }
        part('pick').hidden = !controls.pick;
        part('upload').hidden = Boolean(controls.pick);
        button('pick').onclick = () => void choose();
        upload.onchange = () => {
            const file = upload.files?.[0];
            if (!file)
                return;
            takeFile({ name: file.name, tracked: false, read: async () => file });
            void runTest();
        };
        for (const list of host.querySelectorAll('[data-field]'))
            list.onchange = () => {
                if (list.dataset.field === 'rows' && found)
                    fillFields(suggest(found, list.value));
                showChecks([], applyFields() ? '欄位已變更，請重新測試或連線。' : '尚有必要欄位未選取。');
            };
        button('test').onclick = () => void runTest();
        button('reconnect').onclick = () => {
            if (controls.reconnect())
                return;
            details.open = true;
            void start(latest?.kind ?? source);
        };
        button('stop').onclick = () => controls.stop();
        button('apply').onclick = async () => {
            const remember = () => savePreferences({ source, pace: Number(pace.value), autostart: autostart.checked, fields });
            showChecks([], remember() ? '偏好已儲存。' : '此瀏覽器未允許儲存偏好，本次仍會連線。');
            const before = fields;
            await start(source);
            // Selecting a file inside start() may have completed a new field mapping.
            if (fields !== before)
                remember();
        };
        button('defaults').onclick = () => {
            const kept = savePreferences(null);
            fields = undefined;
            pace.value = '30';
            autostart.checked = true;
            select(controls.feed ? 'feed' : 'demo');
            showChecks([], kept ? '已還原預設，下次開啟頁面時生效。目前連線不變。' : '此瀏覽器未允許變更儲存的偏好。');
        };
        details.ontoggle = () => {
            expanded = details.open;
        };
        const first = startup(saved, controls);
        pace.value = String(saved?.pace ?? controls.pace);
        autostart.checked = saved?.autostart ?? true;
        select(saved && (saved.source !== 'feed' || controls.feed) ? saved.source : controls.feed ? 'feed' : 'demo');
        details.open = expanded;
        view = {
            host,
            paint,
            open() {
                details.open = expanded = true;
                host.scrollIntoView({ block: 'start' });
                details.querySelector('summary').focus({ preventScroll: true });
            },
            adopt(report) {
                if (report.kind === 'demo')
                    pace.value = String(report.seconds);
                if (report.choice && report.choice !== selectedFile)
                    takeFile(report.choice);
            },
        };
        const mounted = view;
        paint();
        // Age and the RT label must expire even when no new report arrives.
        const clock = setInterval(() => {
            if (!host.isConnected) {
                clearInterval(clock);
                testing?.abort();
                if (view === mounted)
                    view = undefined;
            }
            else if (!document.hidden)
                paint();
        }, 1000);
        if (reveal) {
            reveal = false;
            // The router scrolls to the top after a page change, so wait for the next frame.
            requestAnimationFrame(() => {
                if (host.isConnected)
                    mounted.open();
            });
        }
        return first;
    }
    function report(next) {
        latest = next;
        if (next.phase === 'connecting') {
            view?.adopt(next);
            if (next.choice)
                selectedFile = next.choice;
        }
        view?.paint();
    }
    // Opens the mounted panel. If the options page is not mounted yet, the next mount opens it.
    function open() {
        if (view?.host.isConnected)
            view.open();
        else
            reveal = true;
    }
    if (typeof window !== 'undefined')
        window.addEventListener('monitor-connections', open);
    return {
        mount, report, reason, open,
        clean, discover, suggest, convert, describe, realtime, inspect, startup,
    };
})();
if (typeof module !== 'undefined')
    module.exports = ConnectionSettings;
