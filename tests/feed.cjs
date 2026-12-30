// Delayed feed and single-strike stream with synthetic data and a fake clock. No network access.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test, beforeEach, afterEach } = require('node:test');
const vm = require('node:vm');

const docs = join(__dirname, '..', 'docs');
global.SpxRisk = require('../docs/greeks.js');
const feed = require('../docs/delayed.js');
const source = (name) => readFileSync(join(docs, name), 'utf8');

const start = Date.parse('2026-12-28T15:30:00Z');
const original = { fetch: global.fetch, now: Date.now, document: global.document };
let now, calls, respond, listing;

function catalog(date = '2026-12-28') {
  const series = {};
  for (let i = 1; i <= 30; i++) {
    const key = (i === 15 ? 'SPX' : 'SPXW') + '2701' + String(i).padStart(2, '0');
    series[key] = Array.from({ length: 170 }, (_, j) => 7000125 + j * 5000);
  }
  return { date, count: 10200, series };
}
const reply = (body, { ok = true, length = null } = {}) => ({
  ok,
  headers: { get: () => length },
  json: async () => body,
});
const quote = (eventSymbol, extra) => ({
  eventSymbol,
  bidPrice: 1,
  askPrice: 2,
  bidTime: now - 900000,
  askTime: now - 899000,
  ...extra,
});
function market({ names, types }, oi = 31) {
  const Quote = {},
    Summary = {};
  for (const name of names) {
    Quote[name] = quote(name);
    if (types.includes('Summary')) Summary[name] = { eventSymbol: name, openInterest: oi };
  }
  return { status: 'OK', Quote, Summary };
}
const idle = () => new AbortController().signal;
const automatic = (cache, signal = idle(), progress = () => {}) => feed.automatic(signal, progress, cache);

beforeEach(() => {
  now = start;
  calls = [];
  listing = () => reply(catalog());
  respond = (call) => reply(market(call));
  Date.now = () => now;
  global.fetch = async (url, init) => {
    if (url === './series.json') return listing(init);
    assert.equal(url, 'https://demo.dxfeed.com/webservice/rest/events.json');
    const call = {
      names: init.body.get('symbols').split(','),
      types: init.body.get('events'),
      init,
    };
    calls.push(call);
    return respond(call, calls.length);
  };
});
afterEach(() => {
  Date.now = original.now;
  global.fetch = original.fetch;
  global.document = original.document;
});

test('classic script, worker and CommonJS entry points', () => {
  assert.deepEqual(Object.keys(feed).sort(), [
    'automatic',
    'directory',
    'fromExtension',
    'indices',
    'inventory',
    'nyDay',
    'request',
    'usable',
  ]);
  // Scripts share top-level bindings without module, window or document, as in importScripts.
  const context = vm.createContext({});
  for (const name of ['greeks.js', 'delayed.js', 'focus.js']) vm.runInContext(source(name), context);
  const kinds = '[typeof DelayedTest.automatic, typeof watchStrike, typeof quoteAge].join()';
  assert.equal(vm.runInContext(kinds, context), 'function,function,function');
  assert.deepEqual(Object.keys(context).sort(), ['quoteAge']);
});

test('full batches, anonymous requests, progress and snapshot shape', async () => {
  const steps = [];
  const snapshot = await automatic({}, idle(), (...step) => steps.push(step));
  assert.deepEqual(
    calls.map((c) => c.names.length),
    [4000, 4000, 2200],
  );
  assert.equal(new Set(calls.flatMap((c) => c.names)).size, 10200);
  for (const { init } of calls) {
    assert.equal(init.method, 'POST');
    assert.equal(init.credentials, 'omit');
    assert.equal(init.referrerPolicy, 'no-referrer');
    assert.equal(init.redirect, 'error');
    assert.equal(init.cache, 'no-store');
    assert.deepEqual([...init.body.keys()], ['events', 'symbols', 'timeout']);
  }
  assert.deepEqual(steps.at(-1), [10200, 10200]);
  assert.deepEqual(snapshot.coverage, { requested: 10200, received: 10200, priced: 10200, valid: 10200 });
  assert.equal(snapshot.source, 'dxfeed-demo');
  assert.equal(snapshot.directoryDate, '2026-12-28');
  assert.equal(snapshot.timestamp, new Date(start - 899000).toISOString());
  assert.deepEqual(snapshot.data.options[0], {
    option: 'SPXW270101C07000125',
    open_interest: 31,
    bid: 1,
    ask: 2,
    bid_time: start - 900000,
    ask_time: start - 899000,
  });
});

test('open interest cache reuse and every invalidation', async () => {
  const cache = {};
  let oi = 31;
  respond = (call) => reply(market(call, oi));
  async function round(expectedTypes, expectedOI) {
    calls = [];
    const { data } = await automatic(cache);
    assert.ok(calls.every((c) => c.types === expectedTypes));
    assert.ok(data.options.every((o) => o.open_interest === expectedOI));
  }
  await round('Quote,Summary', 31);
  oi = 32;
  now = start + 899999;
  await round('Quote', 31);
  now = start + 900000;
  await round('Quote,Summary', 32);
  // A clock that moves backwards cannot extend the cache.
  oi = 33;
  now = start + 899000;
  await round('Quote,Summary', 33);
  // Same date and size with one replaced strike.
  oi = 34;
  const moved = catalog();
  moved.series.SPX270115[0] = 7000100;
  listing = () => reply(moved);
  await round('Quote,Summary', 34);
  oi = 35;
  listing = () => reply({ ...moved, date: '2026-12-27' });
  await round('Quote,Summary', 35);
  await round('Quote', 35);
  // Midnight in New York, not UTC.
  now = Date.parse('2026-12-29T04:59:00Z');
  oi = 36;
  await round('Quote,Summary', 36);
  now += 120000;
  oi = 37;
  await round('Quote,Summary', 37);
  assert.equal(cache.day, '2026-12-29');
});

test('missing quotes are retried once and merged', async () => {
  const [lost, noOI] = ['.SPXW270101C7000.125', '.SPXW270101P7000.125'];
  respond = (call, n) => {
    const body = market(call);
    if (n <= 3) {
      delete body.Quote[lost];
      delete body.Summary[noOI];
    }
    return reply(body);
  };
  const { data } = await automatic({});
  assert.equal(calls.length, 4);
  assert.deepEqual(calls[3].names, [lost, noOI]);
  assert.equal(calls[3].types, 'Quote,Summary');
  assert.ok(data.options.every((o) => o.bid === 1 && o.open_interest === 31));
});

test('only a complete independent OCC universe can replace a failed C1 round', async () => {
  const occ = catalog();
  const c1 = { ...catalog(), occ, count: occ.count + 2 };
  c1.series.SPXW270101.push(9000000);
  listing = () => reply(c1);
  const cache = {};
  const lost = '.SPXW270101C9000';
  respond = call => {
    const b = market(call);
    delete b.Quote[lost];
    const extra = b.Quote['.SPXW270101P9000'];
    if (extra) extra.askTime = now;
    return reply(b);
  };
  const snapshot = await automatic(cache);
  assert.equal(snapshot.c1Count, c1.count);
  assert.equal(snapshot.coverage.priced, occ.count);
  assert.equal(snapshot.timestamp, new Date(now - 899000).toISOString());
  assert.equal(snapshot.data.options.length, occ.count);
  assert.ok(snapshot.data.options.every(row => !row.option.endsWith('09000000')));
  assert.equal(cache.oi.size, occ.count);
  calls = [];
  now += 30000;
  assert.equal((await automatic(cache)).c1Count, c1.count);
  assert.ok(calls.every(c => c.types === 'Quote' && !c.names.includes(lost)));
  now += 900000;
  respond = call => reply(market(call));
  const recovered = await automatic(cache);
  assert.equal(recovered.c1Count, undefined);
  assert.equal(recovered.coverage.priced, c1.count);
  assert.equal(cache.oi.size, c1.count);
});

test('missing OCC events, stale or foreign directories cannot mask C1 gaps', async () => {
  const c1 = catalog();
  const occ = catalog();
  occ.series.SPXW270101.shift();
  occ.count -= 2;
  const foreign = structuredClone(occ);
  foreign.series.SPXW270101[0] = 6999000;
  for (const scope of [occ, foreign, { ...occ, date: '2026-12-27' }, { ...occ, count: 10000 }]) {
    listing = () => reply({ ...c1, occ: scope });
    respond = call => {
      const b = market(call);
      delete b.Quote['.SPXW270101C7000.125'];
      if (scope === occ) delete b.Summary['.SPXW270102P7000.125'];
      return reply(b);
    };
    const cache = {};
    await assert.rejects(automatic(cache), { message: 'DX' });
    assert.deepEqual(cache, {});
  }
});

test('a second gap fails the whole snapshot, stops siblings and leaves the cache empty', async () => {
  const lost = '.SPXW270101C7000.125';
  const cache = {};
  let stopped = 0;
  respond = (call, n) => {
    if (n === 2 || n === 3)
      return new Promise((_, reject) =>
        call.init.signal.addEventListener('abort', () => {
          stopped++;
          reject(call.init.signal.reason);
        }),
      );
    const body = market(call);
    delete body.Quote[lost];
    return reply(body);
  };
  await assert.rejects(automatic(cache), { message: 'DX' });
  assert.equal(calls.length, 4);
  assert.deepEqual(calls[3].names, [lost]);
  assert.equal(stopped, 2);
  assert.deepEqual(cache, {});
});

test('abort in flight and abort after the response both discard the round', async () => {
  const cache = {};
  let controller = new AbortController();
  respond = ({ init }) =>
    new Promise((_, reject) =>
      init.signal.addEventListener('abort', () => reject(init.signal.reason), { once: true }),
    );
  const pending = automatic(cache, controller.signal);
  while (calls.length < 3) await new Promise(setImmediate);
  controller.abort();
  await assert.rejects(pending, { name: 'AbortError' });
  assert.ok(calls.every((c) => c.init.signal.aborted));

  controller = new AbortController();
  const steps = [];
  respond = (call) => {
    controller.abort();
    return reply(market(call));
  };
  await assert.rejects(
    automatic(cache, controller.signal, (...step) => steps.push(step)),
    { name: 'AbortError' },
  );
  assert.deepEqual(steps, []);
  assert.deepEqual(cache, {});
});

test('invalid catalogs stop before any provider request', async () => {
  const base = catalog();
  const strikes = (value) => ({ ...base, series: { ...base.series, SPXW270101: value } });
  const list = base.series.SPXW270101;
  const bad = [
    null,
    [],
    'text',
    {},
    { ...base, series: null },
    { ...base, date: undefined },
    { ...base, date: ['2026-12-28'] },
    { ...base, date: '2026-12-29' },
    { ...base, date: '2026-12-21' },
    { ...base, date: '2026-02-31' },
    { ...base, count: '10200' },
    { ...base, count: 10202 },
    strikes([]),
    strikes('7000125'),
    strikes([String(list[0]), ...list.slice(1)]),
    strikes([list[0] + 0.5, ...list.slice(1)]),
    strikes([list[1], ...list.slice(1)]),
    strikes([-1, ...list.slice(1)]),
    { ...base, series: { ...base.series, XSP270101: [1] } },
    { ...base, series: { ...base.series, SPXW270231: [1] } },
  ];
  const responses = [
    ...bad.map((body) => reply(body)),
    reply(base, { ok: false }),
    reply(base, { length: '1000001' }),
  ];
  for (const response of responses) {
    listing = () => response;
    await assert.rejects(automatic({}), { message: 'C1' });
  }
  listing = () => Promise.reject(Error('offline'));
  await assert.rejects(automatic({}), { message: 'C1' });
  assert.equal(calls.length, 0);
});

test('provider status, HTTP errors and optional index leg', async () => {
  respond = (call) => reply({ ...market(call), status: 'TIMED_OUT' });
  assert.equal((await automatic({})).coverage.received, 10200);
  for (const response of [
    reply({ status: 'ERROR' }),
    reply({}),
    reply(null),
    reply({ status: 'OK' }, { ok: false }),
  ]) {
    respond = () => response;
    const cache = {};
    await assert.rejects(automatic(cache));
    assert.deepEqual(cache, {});
    assert.equal(await feed.indices(idle()), null);
  }
  const body = { status: 'OK', Trade: { SPX: { price: 7100 } } };
  respond = () => reply(body);
  assert.equal(await feed.indices(idle()), body);
  assert.deepEqual(calls.at(-1).names, ['SPX', 'VIX']);
  assert.equal(calls.at(-1).types, 'Trade,Summary');
});

test('quote and open interest validation', () => {
  const name = '.SPXW270101C7000';
  const summary = { eventSymbol: name, openInterest: 0 };
  assert.equal(feed.usable(name, quote(name)), true);
  assert.equal(feed.usable(name, quote(name, { bidPrice: 0 })), true);
  assert.equal(feed.usable(name, quote(name, { askTime: now + 5000 })), true);
  assert.equal(feed.usable(name, quote(name), summary, true), true);
  assert.equal(feed.usable(name, undefined), false);
  for (const extra of [
    { eventSymbol: 'SPX' },
    { bidPrice: 3 },
    { bidPrice: -1 },
    { bidPrice: 'NaN' },
    { bidPrice: NaN },
    { bidPrice: 0, askPrice: 0 },
    { askPrice: '2' },
    { askPrice: Infinity },
    { bidTime: 0 },
    { bidTime: String(now) },
    { askTime: now + 5001 },
    { askTime: undefined },
  ])
    assert.equal(feed.usable(name, quote(name, extra)), false, JSON.stringify(extra));
  for (const extra of [
    { eventSymbol: 'SPX' },
    { openInterest: -1 },
    { openInterest: 1.5 },
    { openInterest: '1' },
  ])
    assert.equal(feed.usable(name, quote(name), { ...summary, ...extra }, true), false);
  assert.equal(feed.usable(name, quote(name), undefined, true), false);
});

test('OCC file keeps its own open interest and must be from the same New York day', async () => {
  const text =
    'Series Search Results for SPX\nProductSymbol year Month Day Integer Dec C/P Call Put Position Limit\n' +
    ['SPX', 'SPXW'].map((root) => root + '\t2027\t1\t15\t7100\t125\tC P\t2\t3\t0').join('\n');
  const file = (lastModified, body = text) => new File([body], 'OCC.txt', { lastModified });
  const blob = await feed.request(file(now), idle(), () => {});
  const { data, directoryDate } = JSON.parse(await blob.text());
  assert.equal(directoryDate, undefined);
  assert.deepEqual(
    data.options.map((o) => [o.option, o.open_interest]),
    [
      ['SPX270115C07100125', 2],
      ['SPX270115P07100125', 3],
      ['SPXW270115C07100125', 2],
      ['SPXW270115P07100125', 3],
    ],
  );
  assert.deepEqual(
    calls.map((c) => c.types),
    ['Quote'],
  );
  for (const invalid of [file(now, ''), file(now - 86400000), file(now + 60001)])
    await assert.rejects(
      feed.request(invalid, idle(), () => {}),
      { message: 'OCC_DATE' },
    );
  await assert.rejects(feed.request(file(now, 'other report'), idle(), () => {}));
  assert.equal(calls.length, 1);
});

test('extension report, stale or malformed replies, abort and timeout', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const listeners = new Set();
  const target = new EventTarget();
  global.document = {
    addEventListener(type, listener) {
      listeners.add(listener);
      target.addEventListener(type, listener);
    },
    removeEventListener(type, listener) {
      listeners.delete(listener);
      target.removeEventListener(type, listener);
    },
    dispatchEvent: (event) => target.dispatchEvent(event),
  };
  let detail;
  target.addEventListener('monitor-occ-read', () => {
    if (detail !== undefined) target.dispatchEvent(new CustomEvent('monitor-occ-report', { detail }));
  });
  detail = { text: 'report', received: now - 30000 };
  const file = await feed.fromExtension(idle());
  assert.equal(await file.text(), 'report');
  assert.equal(file.lastModified, now - 30000);
  for (detail of [
    null,
    {},
    { text: 1, received: now },
    { text: 'x', received: String(now) },
    { text: 'x', received: now - 30001 },
  ])
    await assert.rejects(feed.fromExtension(idle()), { message: 'OCC_READ' });
  detail = undefined;
  const controller = new AbortController();
  const aborted = feed.fromExtension(controller.signal);
  controller.abort();
  await assert.rejects(aborted, { message: 'OCC_READ' });
  const expired = feed.fromExtension(idle());
  t.mock.timers.tick(25000);
  await assert.rejects(expired, { message: 'OCC_READ' });
  assert.equal(listeners.size, 0);
});

// Run focus.js as a classic script against a fake clock, document and EventSource.
function follow({ supported = true } = {}) {
  const timers = new Map(),
    streams = [];
  let id = 0;
  class Stream {
    constructor(url) {
      this.url = new URL(url);
      this.closed = false;
      streams.push(this);
    }
    close() {
      this.closed = true;
    }
    send(payload) {
      this.onmessage({ data: typeof payload === 'string' ? payload : JSON.stringify(payload) });
    }
  }
  const schedule = (every) => (run, wait) => {
    timers.set(++id, { run, at: now + wait, every: every ? wait : 0 });
    return id;
  };
  const document = Object.assign(new EventTarget(), { hidden: false });
  const nodes = { b: {}, small: {} },
    spans = [{}, {}];
  const panel = {
    hidden: true,
    querySelector: (selector) => nodes[selector],
    querySelectorAll: () => spans,
  };
  const context = vm.createContext({
    Date,
    URL,
    URLSearchParams,
    DelayedTest: feed,
    EventSource: Stream,
    window: supported ? { EventSource: Stream } : {},
    document,
    setTimeout: schedule(false),
    setInterval: schedule(true),
    clearTimeout: (key) => timers.delete(key),
    clearInterval: (key) => timers.delete(key),
  });
  vm.runInContext(source('focus.js'), context);
  const controller = new AbortController();
  const choose = vm.runInContext('watchStrike', context)(controller.signal, panel);
  function advance(ms) {
    const end = now + ms;
    for (;;) {
      const due = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      const [key, timer] = due;
      now = Math.max(now, timer.at);
      if (timer.every) timer.at += timer.every;
      else timers.delete(key);
      timer.run();
    }
    now = end;
  }
  function show(visible) {
    document.hidden = !visible;
    document.dispatchEvent(new Event('visibilitychange'));
  }
  const age = vm.runInContext('quoteAge', context);
  return { age, advance, choose, controller, nodes, panel, show, spans, streams, timers };
}
const call = '.SPXW270101C7000.125';
const put = '.SPXW270101P7000.125';
const push = (stream, name, extra) =>
  stream.send({ status: 'OK', Quote: { [name]: quote(name, extra) } });

test('quote age', () => {
  const { age } = follow();
  assert.equal(age(now - 125999), '2 分 5 秒');
  assert.equal(age(now), '0 分 0 秒');
  for (const invalid of [0, -1, now + 1, 1.5, NaN, null, undefined, String(now)])
    assert.equal(age(invalid), '時間無效');
});

test('stream accepts only valid quotes that do not move backwards', () => {
  const view = follow();
  view.choose('2027-01-01 SPXW', 7000.125);
  assert.equal(view.panel.hidden, false);
  assert.equal(view.nodes.b.textContent, '2027-01-01 SPXW · 7000.125');
  assert.equal(view.spans[0].textContent, 'Call  —');
  view.advance(299);
  assert.equal(view.streams.length, 0);
  view.advance(1);
  const [stream] = view.streams;
  assert.equal(
    stream.url.origin + stream.url.pathname,
    'https://demo.dxfeed.com/webservice/rest/eventSource.json',
  );
  assert.equal(stream.url.searchParams.get('symbols'), call + ',' + put);
  assert.equal(stream.url.searchParams.get('events'), 'Quote');

  const time = Date.parse('2026-12-28T15:15:00Z');
  push(stream, call, { bidPrice: 11, askPrice: 12.5, bidTime: time, askTime: time + 4000 });
  for (const extra of [
    { bidPrice: 66, askPrice: 67, bidTime: time - 1, askTime: time + 9000 },
    { bidPrice: 66, askPrice: 67, bidTime: time + 9000, askTime: time + 3999 },
    { bidPrice: 66, askPrice: 65, bidTime: time + 9000, askTime: time + 9000 },
    { bidPrice: '66', askPrice: 67, bidTime: time + 9000, askTime: time + 9000 },
    { eventSymbol: put, bidPrice: 66, askPrice: 67, bidTime: time + 9000, askTime: time + 9000 },
  ])
    push(stream, call, extra);
  view.advance(1000);
  // Both the displayed clock and the age use the older side.
  assert.match(view.spans[0].textContent, /^Call  11\.00 \/ 12\.50 · 15:15:00 UTC · 15 分 \d+ 秒前$/);
  assert.equal(view.spans[1].textContent, 'Put  —');
  assert.match(view.nodes.small.textContent, /^延遲串流/);
  assert.equal(stream.closed, false);
  view.choose('2027-01-01 SPXW', 7000.125);
  view.advance(1000);
  assert.equal(view.streams.length, 1);
});

test('stream errors, bad payloads and late events reconnect once after 30 seconds', () => {
  const view = follow();
  view.choose('2027-01-01 SPXW', 7000.125);
  view.advance(300);
  for (const fail of [
    (stream) => stream.onerror(),
    (stream) => stream.send('not json'),
    (stream) => stream.send({ status: 'ERROR' }),
    (stream) => stream.send('null'),
  ]) {
    const stream = view.streams.at(-1),
      count = view.streams.length;
    fail(stream);
    assert.equal(stream.closed, true);
    assert.match(view.nodes.small.textContent, /30 秒後重試/);
    // Events queued by a closed connection neither paint nor schedule another retry.
    stream.onerror();
    push(stream, call, { bidPrice: 66, askPrice: 67 });
    view.advance(29999);
    assert.equal(view.streams.length, count);
    assert.equal(view.spans[0].textContent, 'Call  —');
    view.advance(1);
    assert.equal(view.streams.length, count + 1);
  }
});

test('visibility, strike change and abort release the stream and timers', () => {
  const view = follow();
  view.choose('2027-01-01 SPXW', 7000.125);
  view.advance(300);
  view.show(false);
  assert.equal(view.streams[0].closed, true);
  view.advance(60000);
  assert.equal(view.streams.length, 1);
  view.show(true);
  assert.equal(view.streams.length, 2);
  push(view.streams[1], call);
  view.choose('2027-01-15 SPX', 7100);
  assert.equal(view.streams[1].closed, true);
  assert.equal(view.spans[0].textContent, 'Call  —');
  view.advance(300);
  assert.equal(view.streams[2].url.searchParams.get('symbols'), '.SPX270115C7100,.SPX270115P7100');
  view.controller.abort();
  assert.equal(view.streams[2].closed, true);
  assert.equal(view.panel.hidden, true);
  assert.equal(view.timers.size, 0);
  view.show(true);
  assert.equal(view.streams.length, 3);
});

test('at most eight stream starts a minute', () => {
  const view = follow();
  for (let i = 0; i < 9; i++) {
    view.choose('2027-01-01 SPXW', 7000 + i);
    view.advance(300);
  }
  assert.equal(view.streams.length, 8);
  view.advance(1000);
  assert.equal(view.nodes.small.textContent, '切換頻繁，稍後自動連線');
  view.advance(60000);
  assert.equal(view.streams.length, 9);
  assert.match(view.streams[8].url.searchParams.get('symbols'), /C7008,/);
  assert.equal(view.streams.filter((s) => !s.closed).length, 1);
});

test('no EventSource support', () => {
  const view = follow({ supported: false });
  view.choose('2027-01-01 SPXW', 7000);
  view.advance(1000);
  assert.equal(view.nodes.small.textContent, '瀏覽器不支援串流');
  assert.equal(view.streams.length, 0);
});
