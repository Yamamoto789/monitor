// Exercise the generated extension scripts and the inline test page without a browser or network.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join, resolve } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const root = resolve(__dirname, '..');
const read = (path) => readFileSync(join(root, path), 'utf8');
const settle = () => new Promise((done) => setImmediate(done));
const page = 'https://yamamoto789.github.io/monitor/';

function worker(respond) {
  const requests = [];
  let receive;
  const chrome = { runtime: { id: 'self', onMessage: { addListener: (listener) => (receive = listener) } } };
  const fetch = (url, options) => {
    requests.push({ url, options });
    return respond();
  };
  vm.runInNewContext(read('extension/occ/worker.js'), { chrome, fetch, URL, AbortSignal, Date });
  const send = (message, sender) =>
    new Promise((done) => {
      const open = receive(message, { id: 'self', frameId: 0, url: page, ...sender }, done);
      if (open !== true) done('ignored');
    });
  return { requests, send };
}
const report = (text, headers = {}) => ({ ok: true, headers: new Headers(headers), text: async () => text });

test('worker answers only the monitor page and requests one fixed report', async () => {
  const { requests, send } = worker(async () => report('Series Search Results for SPX\nrow'));
  for (const [message, sender] of [
    ['OTHER', {}],
    ['OCC-SPX', { id: 'other' }],
    ['OCC-SPX', { frameId: 1 }],
    ['OCC-SPX', { url: undefined }],
    ['OCC-SPX', { url: 'https://example.org/monitor/' }],
    ['OCC-SPX', { url: 'https://yamamoto789.github.io/other/' }],
  ])
    assert.equal(await send(message, sender), 'ignored');
  assert.equal(requests.length, 0);

  const replies = await Promise.all([send('OCC-SPX'), send('OCC-SPX')]);
  for (const reply of replies) assert.match(reply.text, /^Series Search Results for SPX/);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, 'https://marketdata.theocc.com/series-search?symbolType=U&symbol=SPX');
  assert.equal(requests[0].options.credentials, 'omit');
  assert.equal(requests[0].options.redirect, 'error');
  await send('OCC-SPX');
  assert.equal(requests.length, 2);
});

test('worker rejects failed, oversized and unexpected reports', async () => {
  for (const respond of [
    async () => ({ ...report(''), ok: false }),
    async () => report('Series Search Results for SPX', { 'content-length': '12000001' }),
    async () => report('<html>'),
    async () => Promise.reject(Error('offline')),
  ])
    assert.equal(await worker(respond).send('OCC-SPX'), null);
});

function bridge(sendMessage, { pathname = '/monitor/', hash = '#options' } = {}) {
  const listeners = {},
    events = [];
  const document = {
    hidden: false,
    documentElement: { dataset: {} },
    addEventListener: (type, listener) => (listeners[type] = listener),
    dispatchEvent: (event) => events.push(event),
  };
  const context = { document, location: { pathname, hash }, chrome: { runtime: { sendMessage } }, CustomEvent, Date };
  context.self = context.top = context;
  vm.runInNewContext(read('extension/occ/bridge.js'), context);
  return { context, document, events, listeners };
}

test('bridge stays idle elsewhere and reuses a recent report', async () => {
  assert.deepEqual(bridge(assert.fail, { pathname: '/other/' }).listeners, {});
  let calls = 0;
  const reply = { text: 'report', received: Date.now() };
  const { context, document, events, listeners } = bridge(async () => (calls++, reply));
  listeners['monitor-occ-probe']();
  assert.equal(document.documentElement.dataset.monitorOcc, '1');

  document.hidden = true;
  await listeners['monitor-occ-read']();
  document.hidden = false;
  assert.equal(calls, 0);
  await Promise.all([listeners['monitor-occ-read'](), listeners['monitor-occ-read']()]);
  await listeners['monitor-occ-read']();
  assert.equal(calls, 1);
  assert.deepEqual(events.map((event) => event.detail), [reply, reply, reply]);

  reply.received -= 20000;
  context.location.hash = '#other';
  await listeners['monitor-occ-read']();
  assert.equal(calls, 1);
  context.location.hash = '#options';
  await listeners['monitor-occ-read']();
  assert.equal(calls, 2);
});

test('bridge reports a missing extension worker as null', async () => {
  const { events, listeners } = bridge(async () => Promise.reject(Error('disconnected')));
  await listeners['monitor-occ-read']();
  assert.equal(events[0].type, 'monitor-occ-report');
  assert.equal(events[0].detail, null);
});

test('quote test page supplies the baseline before returning quotes', async () => {
  const [, script] = read('viz/spx_test.html').match(/<script>\n([\s\S]*?)\n *<\/script>/);
  for (const online of [true, false]) {
    let source,
      paints = 0;
    const quotes = {};
    const context = vm.createContext({
      AbortSignal,
      connectChain: (callback) => (source = callback),
      paintRisk: () => paints++,
      fetch: async (url, options) => {
        if (url === '/api/options/spx-test') {
          assert.equal(options.method, 'POST');
          assert.equal(options.headers['X-Monitor-Test'], 'SPX');
          return { ok: true, blob: async () => quotes };
        }
        assert.equal(url, page + 'market.json');
        if (!online) throw Error('offline');
        return { json: async () => ({ seven: { rows: [] }, rates: { curves: 'curves' } }) };
      },
    });
    // The page loads options.js first. Its lexical globals are shared between classic scripts.
    vm.runInContext('let riskBaseline, riskRates;', context);
    vm.runInContext(script, context);
    assert.equal(await source(), quotes);
    await settle();
    assert.equal(paints, 1);
    assert.equal(vm.runInContext('riskBaseline === null', context), !online);
    assert.equal(vm.runInContext('riskRates', context), online ? 'curves' : undefined);
    assert.equal(vm.runInContext('fmt(1234.5, 2)', context), '1,234.50');
  }
});

test('Traditional Chinese labels and the -1σ ranking use the displayed risk measure', async () => {
  globalThis.location = { search: '?lang=zh-Hant' };
  globalThis.document = { getElementById: () => null, querySelectorAll: () => [] };
  const { directionLabel, positioningStageLabel } = await import('../viz/labels.js');
  const { dashboard } = await import('../viz/state.js');
  const { renderSingleStockLeverage } = await import('../viz/single_stock.js');
  const { qualityTable } = await import('../viz/mechanical_tables.js');
  assert.equal(directionLabel('WITHDRAWING'), '撤出槓桿');
  assert.equal(directionLabel('ACTIVE'), '已啟動');
  assert.match(positioningStageLabel('not_assessed_insufficient_coverage'), /覆蓋不足/);
  const indicators = ['Momentum', 'FINRA Retail Leverage', 'CFTC Leveraged Funds'].map(indicator => ({ indicator }));
  const quality = qualityTable({ data_quality: { indicators } });
  for (const label of ['動能', 'FINRA 散戶槓桿', 'CFTC 槓桿基金']) assert.ok(quality.includes(label));
  dashboard.singleStockSort = 'highest_minus_1sigma_pressure';
  dashboard.singleStockSelected = '';
  const data = ['AAA', 'BBB'].map((underlying_key, i) => ({
    underlying_key,
    scenarios: [{ scenario_pct: -1, rebalance_pressure_ratio: 1 - i }],
    sigma_scenarios: [{ sigma_multiple: -1, rebalance_pressure_ratio: i }],
  }));
  const html = renderSingleStockLeverage({ data });
  assert.match(html, /最高 -1σ 壓力/);
  assert.equal(dashboard.singleStockSelected, 'BBB');
});
