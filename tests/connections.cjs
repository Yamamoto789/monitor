// Connection settings with synthetic files only. No provider traffic and no local market data.
// Add --browser to exercise the mounted panel with Chrome and playwright-core.
// MONITOR_WEB_DIR may point at a fresh tsc output directory instead of docs/.
const assert = require('node:assert/strict');
const { existsSync, readFileSync } = require('node:fs');
const { join, resolve } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const docs = join(__dirname, '..', 'docs');
const built = process.env.MONITOR_WEB_DIR ? resolve(process.env.MONITOR_WEB_DIR) : docs;
const asset = (name) => (existsSync(join(built, name)) ? join(built, name) : join(docs, name));

const now = Date.parse('2026-12-28T15:30:00Z');
const plain = (value) => JSON.parse(JSON.stringify(value));
// The page shares lexical globals between classic scripts, in this order.
function load(storage) {
  const listeners = {};
  const context = vm.createContext({
    localStorage: storage,
    window: { addEventListener: (type, handler) => (listeners[type] = handler) },
  });
  vm.runInContext(`Date.now = () => ${now}; const fmt = (v, d = 1) => v.toFixed(d);`, context);
  for (const name of ['greeks.js', 'delayed.js', 'focus.js', 'connections.js', 'options.js'])
    vm.runInContext(readFileSync(asset(name), 'utf8'), context, { filename: name });
  return { panel: vm.runInContext('ConnectionSettings', context), context, listeners };
}
const { panel, context, listeners } = load();
const read = (snapshot) => {
  context.input = JSON.stringify(snapshot);
  return vm.runInContext('readChain(input)', context);
};
const cause = (text) => (error) => {
  assert.match(error.cause, text);
  return true;
};

function licensed({ age = 5000, indexAge = 6000 } = {}) {
  const time = now - age;
  const options = [];
  for (const root of ['SPX', 'SPXW'])
    for (const strike of [99, 100, 101])
      for (const side of ['C', 'P']) {
        const mid = side === 'C' ? 3 + (100 - strike) : 3;
        options.push({
          option: root + '270115' + side + String(strike * 1000).padStart(8, '0'),
          bid: mid - 0.1, ask: mid + 0.1, open_interest: 5, bid_time: time, ask_time: time,
        });
      }
  const indices = { Trade: {}, Summary: {} };
  for (const eventSymbol of ['SPX', 'VIX'])
    indices.Trade[eventSymbol] = { eventSymbol, time: now - indexAge, price: 100 };
  return {
    source: 'licensed-spx-v1',
    timestamp: new Date(time).toISOString(),
    indices,
    coverage: { requested: 12, received: 12, priced: 12, valid: 12 },
    data: { symbol: 'SPX', options },
  };
}
const custom = () => ({
  meta: { as_of: '2026-12-28T15:29:00Z' },
  result: {
    contracts: [
      { symbol: 'SPXW  270115C07000000', quote: { bid: '10.5', ask: 11 }, openInterest: 7, greeks: { iv: 20, gamma: 0.001 } },
      { symbol: '.SPXW270115P7000', quote: { bid: 9, ask: 9.5 }, openInterest: null, greeks: { iv: 21, gamma: 0.001 } },
      { symbol: 'O:SPX270115C07000500', quote: { bid: 8, ask: 9 }, openInterest: 3, greeks: { iv: null, gamma: null } },
    ],
  },
});

test('saved preferences keep enumerated choices and field names only', () => {
  assert.equal(panel.clean(null), undefined);
  assert.equal(panel.clean({ source: 'https://example.com/feed.json' }), undefined);
  assert.deepEqual(plain(panel.clean({ source: 'demo', pace: 1, token: 'secret', url: 'https://example.com' })), {
    source: 'demo', pace: 30, autostart: true,
  });
  const fields = { rows: '$', timestamp: '*.time', option: 'symbol', bid: 'bid', ask: 'ask', oi: '', iv: '', gamma: '' };
  assert.deepEqual(plain(panel.clean({ source: 'file', pace: 300, autostart: false, fields })), {
    source: 'file', pace: 300, autostart: false, fields: { ...fields, percent: false },
  });
  for (const bid of ['https://example.com/a', 'a=b', 'x'.repeat(64), '', 7])
    assert.equal(panel.clean({ source: 'file', fields: { ...fields, bid } }).fields, undefined);
});

test('startup never replaces a personal source with the demo', () => {
  const start = (saved, controls = {}) => plain(panel.startup(saved, controls));
  const feed = () => {};
  assert.equal(start(undefined).start, 'demo');
  assert.equal(start(undefined, { feed }).start, 'feed');
  assert.deepEqual(start({ source: 'demo', pace: 300, autostart: true }, { feed }), { start: 'demo', message: '', pace: 300 });
  for (const saved of [
    { source: 'file', pace: 30, autostart: true },
    { source: 'demo', pace: 30, autostart: false },
    { source: 'occ', pace: 30, autostart: true },
    { source: 'feed', pace: 30, autostart: true },
  ]) {
    const result = start(saved);
    assert.equal(result.start, undefined);
    assert.ok(result.message);
  }
});

test('custom JSON fields are found, mapped and parsed by the page reader', () => {
  const source = custom();
  const found = panel.discover(source);
  assert.deepEqual(plain(found.tables.map((t) => [t.path, t.count])), [['result.contracts', 3]]);
  const map = { ...plain(panel.suggest(found)), percent: true };
  assert.deepEqual(map, {
    rows: 'result.contracts', timestamp: 'meta.as_of', option: 'symbol', bid: 'quote.bid', ask: 'quote.ask',
    oi: 'openInterest', iv: 'greeks.iv', gamma: 'greeks.gamma', percent: true,
  });
  const snapshot = panel.convert(source, map);
  assert.equal(snapshot.source, undefined);
  assert.deepEqual(plain(snapshot.data.options.map((o) => o.option)), [
    'SPXW270115C07000000', 'SPXW270115P07000000', 'SPX270115C07000500',
  ]);
  const chain = read(snapshot);
  assert.equal(chain.time, Date.parse('2026-12-28T15:29:00Z'));
  assert.deepEqual(plain(chain.groups.get('2027-01-15 SPXW').get(7000)), [10.5, 11, 7, 20, 0.001, 9, 9.5, null, 21, 0.001]);
  assert.equal(panel.inspect(chain, false, now).some((c) => c.level === 'bad'), false);

  // A root array takes the newest contract time. Unix seconds and milliseconds are both accepted.
  const rows = [
    { contract: 'SPXW270115C07000000', bid: 1, ask: 2, time: now / 1000 - 60 },
    { contract: 'SPXW270115P07000000', bid: 1, ask: 2, time: now - 30000 },
  ];
  const direct = panel.suggest(panel.discover(rows));
  assert.equal(direct.rows, '$');
  assert.equal(direct.timestamp, '*.time');
  assert.equal(Date.parse(panel.convert(rows, direct).timestamp), now - 30000);
});

test('a mapped file reports the exact bad record and cannot claim a licensed source', () => {
  const map = panel.suggest(panel.discover(custom()));
  const broken = (edit) => {
    const source = custom();
    edit(source.result.contracts[1], source);
    return () => panel.convert(source, map);
  };
  assert.throws(broken((row) => delete row.quote.bid), cause(/第 2 筆缺少買價/));
  assert.throws(broken((row) => (row.quote.bid = 99)), cause(/第 2 筆買價高於賣價/));
  assert.throws(broken((row) => (row.quote.ask = 'soon')), cause(/第 2 筆賣價不是有效數字/));
  assert.throws(broken((row) => (row.symbol = 'AAPL270115C00200000')), cause(/第 2 筆不是 SPX/));
  assert.throws(broken((_, source) => (source.meta.as_of = 'today')), cause(/ISO 8601/));
  assert.throws(broken((_, source) => (source.result.contracts = [])), cause(/找不到合約資料陣列/));
  const source = { ...custom(), source: 'licensed-spx-v1', indices: licensed().indices };
  const chain = read(panel.convert(source, map));
  assert.equal(Boolean(chain.licensed || chain.dx || chain.indices), false);
});

test('the RT label needs a fresh licensed chain, SPX and VIX, and expires by itself', () => {
  const state = (snapshot, at = now, extra = {}) => {
    const chain = read(snapshot);
    context.chain = chain;
    const { summary } = vm.runInContext('SpxRisk.analyze(chain)', context);
    return panel.describe({ kind: 'file', phase: 'connected', seconds: 2, chain, summary, ...extra }, at);
  };
  assert.equal(state(licensed()).tone, 'live');
  assert.equal(state(licensed(), now + 56000).tone, 'file');
  assert.equal(state(licensed({ age: 61000 })).tone, 'file');
  assert.equal(state(licensed({ indexAge: 61000 })).tone, 'file');
  for (const name of ['SPX', 'VIX']) {
    const missing = licensed();
    delete missing.indices.Trade[name];
    assert.equal(state(missing).tone, 'file');
  }
  assert.equal(state(licensed(), now, { phase: 'retrying' }).tone, 'bad');
  assert.equal(state(licensed(), now, { kind: 'demo' }).tone, 'demo');
  const demo = { ...licensed(), source: 'dxfeed-demo' };
  assert.match(state(demo).label, /示範/);
  assert.equal(panel.describe(undefined).label, '未連線');
});

test('diagnostics apply the live reader rules', () => {
  const levels = (snapshot, feed = false) =>
    Object.fromEntries(panel.inspect(read(snapshot), feed, now).map((c) => [c.label, c.level]));
  assert.ok(Object.values(levels(licensed(), true)).every((level) => level === 'ok'));
  assert.equal(levels({ ...licensed(), source: 'dxfeed-demo' })['即時條件'], 'warn');
  assert.equal(levels({ ...licensed(), source: 'dxfeed-demo' }, true)['讀取規則'], 'bad');
  const late = licensed({ indexAge: 90000 });
  assert.equal(levels(late)['VIX 指數'], 'warn');
  assert.equal(levels(late)['即時條件'], 'warn');
  const half = licensed();
  half.data.options = half.data.options.filter((o) => o.option.startsWith('SPXW'));
  half.coverage = { requested: 6, received: 6, priced: 6, valid: 6 };
  assert.equal(levels(half)['讀取規則'], 'bad');
  // Create the errors in the page realm, as fetch, JSON.parse and the readers do.
  const reason = (code, kind) => panel.reason(vm.runInContext(code, context), kind);
  assert.match(reason("Error('C1')", 'demo'), /目錄/);
  assert.match(reason("SyntaxError('x')", 'file'), /JSON/);
  assert.match(reason("TypeError('fetch')", 'demo'), /網路/);
  assert.match(reason("TypeError('x')", 'file'), /格式/);
});

test('entry points: page event, scripts without the panel, and no free-text input', () => {
  assert.equal(typeof listeners['monitor-connections'], 'function');
  listeners['monitor-connections']();
  const worker = vm.createContext({});
  for (const name of ['greeks.js', 'delayed.js', 'options.js'])
    vm.runInContext(readFileSync(asset(name), 'utf8'), worker);
  assert.equal(vm.runInContext('connectionPanel', worker), undefined);
  const source = readFileSync(asset('connections.js'), 'utf8');
  const types = [...source.matchAll(/<input[^>]*type="([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual([...new Set(types)].sort(), ['checkbox', 'file', 'radio']);
  assert.doesNotMatch(source, /<textarea|contenteditable/i);
  const targets = [...source.matchAll(/fetch\('([^']+)'/g)].map((m) => m[1]);
  assert.deepEqual(targets.sort(), ['./series.json', 'https://demo.dxfeed.com/webservice/rest/events.json']);
});

if (process.argv.includes('--browser'))
  test('mounted panel: demo test, mapping, personal RT, stop, reconnect and preferences', async () => {
    const { chromium } = require('playwright-core');
    const base = 'https://monitor.test/';
    const series = {};
    for (let i = 1; i <= 30; i++)
      series[(i === 15 ? 'SPX' : 'SPXW') + '2701' + String(i).padStart(2, '0')] =
        Array.from({ length: 170 }, (_, j) => 7000125 + j * 5000);
    const browser = await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
    try {
      const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
      page.setDefaultTimeout(6000);
      const errors = [], batches = [];
      page.on('pageerror', (e) => errors.push(e.message));
      await page.clock.install({ time: new Date(now) });
      await page.addInitScript(() => {
        window.Worker = undefined;
        // Chrome can route a click made right after a scroll into the cross-origin 0DTE widget. Not under test.
        new MutationObserver(() => document.querySelectorAll('iframe').forEach((frame) => frame.remove()))
          .observe(document, { childList: true, subtree: true });
        window.EventSource = undefined;
        window.personal = null;
        window.showOpenFilePicker = async () => [{ name: 'dx-live.json', getFile: async () => window.personal }];
      });
      await page.route('**/*', (route) => {
        const r = route.request();
        if (r.url() === base + 'market.json') return route.abort();
        if (r.url() === base + 'series.json')
          return route.fulfill({ json: { date: '2026-12-28', count: 10200, series } });
        if (r.url() === 'https://demo.dxfeed.com/webservice/rest/events.json') {
          const body = new URLSearchParams(r.postData());
          const symbols = body.get('symbols').split(',');
          const Quote = {}, Summary = {}, Trade = {};
          const time = now - 900000;
          if (body.get('events') === 'Trade,Summary')
            for (const eventSymbol of symbols) Trade[eventSymbol] = { eventSymbol, time };
          else {
            batches.push(symbols.length);
            for (const eventSymbol of symbols) {
              Quote[eventSymbol] = { eventSymbol, bidPrice: 1, askPrice: 2, bidTime: time, askTime: time };
              Summary[eventSymbol] = { eventSymbol, openInterest: 3 };
            }
          }
          return route.fulfill({
            headers: { 'Access-Control-Allow-Origin': '*' }, json: { status: 'OK', Quote, Summary, Trade },
          });
        }
        if (!r.url().startsWith(base)) return route.abort();
        const file = new URL(r.url()).pathname.slice(1) || 'index.html';
        assert.match(file, /^[a-z]+\.(html|js|css|json|svg|wasm)$/);
        return route.fulfill({ path: asset(file) });
      });
      const part = (name) => page.locator(`#connections [data-part="${name}"]`);
      const says = (name, text) => part(name).filter({ hasText: text }).waitFor();
      const shot = async (name) => {
        if (process.env.MONITOR_SHOTS)
          await page.locator('#connections').screenshot({ path: join(process.env.MONITOR_SHOTS, name + '.png') });
      };
      const useFile = (body) => page.evaluate((text) => {
        window.personal = new File([text], 'dx-live.json', { lastModified: Date.now() });
      }, JSON.stringify(body));

      await page.goto(base + '#options');
      await says('mode', '示範 · 延遲行情');
      const loaded = batches.length;
      await page.evaluate(() => window.dispatchEvent(new Event('monitor-connections')));
      assert.equal(await part('settings').evaluate((d) => d.open), true);
      await part('test').click();
      await says('message', '可以連線');
      assert.deepEqual(batches.slice(loaded), [6]);
      assert.match(await part('checks').innerText(), /抽查 6 份，6 份完整/);
      await shot('demo');

      // A custom file is mapped before use and never labelled RT.
      await useFile(custom());
      await page.locator('#connections [value="file"]').check();
      await part('pick').click();
      await says('message', '可以連線');
      assert.equal(await part('mapping').isVisible(), true);
      assert.equal(await page.locator('#connections [data-field="bid"]').inputValue(), 'quote.bid');
      await page.locator('#connections [data-field="percent"]').selectOption('1');
      await says('mode', '示範 · 延遲行情');
      await part('apply').click();
      await says('mode', '本機檔 · 檢視用');
      await page.locator('#file-status').filter({ hasText: '自訂 JSON 欄位' }).waitFor();
      await shot('custom');
      const saved = await page.evaluate(() => localStorage.getItem('monitor-connection-v1'));
      assert.equal(JSON.parse(saved).source, 'file');
      assert.equal(JSON.parse(saved).fields.bid, 'quote.bid');
      assert.doesNotMatch(saved, /7000|dx-live|http/);

      // A licensed file is RT only inside 60 seconds. Withdrawal does not need a new report.
      await page.evaluate((snapshot) => {
        const time = Date.now() - 5000;
        const shift = time - Date.parse(snapshot.timestamp);
        snapshot.timestamp = new Date(time).toISOString();
        for (const o of snapshot.data.options) { o.bid_time += shift; o.ask_time += shift; }
        for (const t of Object.values(snapshot.indices.Trade)) t.time += shift;
        window.personal = new File([JSON.stringify(snapshot)], 'dx-live.json', { lastModified: Date.now() });
      }, licensed());
      await part('pick').click();
      await says('message', '測試通過');
      assert.equal(await part('mapping').isVisible(), false);
      await part('apply').click();
      await says('mode', '個人 RT');
      await shot('live');
      await page.clock.runFor(70000);
      await says('mode', '個人授權快照 · 非即時');

      await part('stop').click();
      await says('mode', '未連線');
      assert.equal(await page.locator('#quotes-body').count(), 0);
      await part('reconnect').click();
      await says('mode', '個人授權快照');
      await page.evaluate(() => (window.personal = new File(['{'], 'dx-live.json', { lastModified: 1 })));
      await page.clock.runFor(2100);
      await says('mode', '重試中');
      await says('state', 'JSON 內容不完整');

      // A saved personal source waits for a file after reload instead of loading the demo.
      const before = batches.length;
      await page.reload();
      await page.locator('#file-status').filter({ hasText: '頁面不會改用示範行情' }).waitFor();
      assert.equal(batches.length, before);
      await page.setViewportSize({ width: 320, height: 800 });
      await part('settings').locator('summary').click();
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await shot('narrow');
      await part('defaults').click();
      assert.equal(await page.evaluate(() => localStorage.getItem('monitor-connection-v1')), null);

      // The maintainer's feed starts by default. Stop holds after leaving and returning to the page.
      let reads = 0;
      await page.route(base + 'feed.json', (route) => {
        reads++;
        return route.fulfill({ json: licensed() });
      });
      await page.route(base, (route) => route.fulfill({
        contentType: 'text/html',
        body: readFileSync(asset('index.html'), 'utf8').replace('</head>',
          `<meta name="spx-public-feed" content="${base}feed.json" data-seconds="30"></head>`),
      }));
      await page.reload();
      await says('state', '網站授權來源');
      await says('state', '每 30 秒檢查');
      assert.equal(reads, 1);
      await part('stop').click();
      await page.click('nav [href="#overview"]');
      await page.click('nav [href="#options"]');
      await page.locator('#file-status').filter({ hasText: '自動更新已暫停' }).waitFor();
      assert.equal(reads, 1);
      await part('reconnect').click();
      await says('state', '每 30 秒檢查');
      assert.equal(reads, 2);
      assert.deepEqual(errors, []);
    } finally {
      await browser.close();
    }
  });
