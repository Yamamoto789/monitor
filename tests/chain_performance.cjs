// Optional Chrome benchmark. Real loopback HTTP bytes, fixed synthetic quotes, no market access.
const assert = require('node:assert/strict');
const { chromium } = require('playwright-core');
const { createServer } = require('node:http');
const { readFileSync } = require('node:fs');
const { gzipSync } = require('node:zlib');
const series = {};
for (let day = 1; day <= 30; day++) {
  const key = (day === 15 ? 'SPX' : 'SPXW') + '2701' + String(day).padStart(2, '0');
  series[key] = Array.from({ length: 500 }, (_, i) => 6750000 + 1000 * i);
}
const now = Date.parse('2026-12-28T15:30Z');
const stamp = now - 900000;
let stats, serveWasm;
const scripts = new Set(['/options.js', '/delayed.js', '/greeks.js', '/pricing.js']);
const server = createServer(async (request, response) => {
  const path = request.url.split('?')[0];
  if (path === '/') {
    response.setHeader('Content-Type', 'text/html; charset=utf-8');
    return response.end(
      '<button>Probe</button><script src="greeks.js"></script><script src="delayed.js"></script><script src="options.js"></script>',
    );
  }
  if (path === '/pricing.wasm') {
    if (!serveWasm) return response.writeHead(404).end();
    response.setHeader('Content-Type', 'application/wasm');
    return response.end(readFileSync('docs/pricing.wasm'));
  }
  if (scripts.has(path)) {
    response.setHeader('Content-Type', 'text/javascript; charset=utf-8');
    let js = readFileSync('docs' + path, 'utf8').replace(
      'https://demo.dxfeed.com/webservice/rest/events.json',
      '/events',
    );
    // Instrument the same production code on both paths without changing runtime APIs.
    if (path === '/pricing.js') {
      js = 'Date.now = () => ' + now + ';\n' + js + `
        let batchCalls = 0, batchRows = 0;
        pricingReady.then((engine) => {
          if (!engine) return;
          const solve = engine.run;
          engine.run = (rows, ...args) => {
            const result = solve(rows, ...args);
            if (result) {
              batchCalls++;
              batchRows += rows.length / 5;
            }
            return result;
          };
        });`;
    }
    if (path === '/options.js')
      js += `
      const parse = jsonChain, price = SpxRisk.analyze;
      let parseMs, priceMs;
      jsonChain = (s) => { const t=performance.now(); const out=parse(s); parseMs=performance.now()-t; return out; };
      SpxRisk.analyze = (...args) => { const t=performance.now(); const out=price(...args); priceMs=performance.now()-t; return out; };
      if (typeof document === 'undefined') {
        const send = self.postMessage.bind(self);
        self.postMessage = data => send({...data, parseMs, priceMs});
      }`;
    return response.end(js);
  }
  if (path !== '/events' && path !== '/series.json') return response.writeHead(404).end();
  const socket = request.socket;
  const before = socket.bytesWritten;
  let payload = { date: '2026-12-28', count: 30000, series };
  if (path === '/events') {
    let body = '';
    for await (const chunk of request) body += chunk;
    const params = new URLSearchParams(body);
    const Quote = {},
      Summary = {};
    const types = params.get('events');
    if (types === 'Quote,Summary') stats.oi++;
    if (types !== 'Trade,Summary') {
      for (const name of params.get('symbols').split(',')) {
        const [, side, strike] = /([CP])(\d+)$/.exec(name);
        const mid = 25 + Math.max(0, (side === 'C' ? 1 : -1) * (7000 - Number(strike)));
        Quote[name] = {
          eventSymbol: name,
          bidPrice: mid - 0.1,
          askPrice: mid + 0.1,
          bidTime: stamp,
          askTime: stamp,
        };
        if (types === 'Quote,Summary')
          Summary[name] = { eventSymbol: name, openInterest: side === 'C' ? 30 : 25 };
      }
    }
    payload = { status: 'OK', Quote, Summary };
  }
  const encoded = gzipSync(JSON.stringify(payload), { level: 1 });
  const round = stats;
  round.requests++;
  response.writeHead(200, {
    'Content-Type': 'application/json',
    'Content-Encoding': 'gzip',
    'Content-Length': encoded.length,
  });
  response.end(encoded, () => {
    round.bytes += socket.bytesWritten - before;
  });
});

async function run(browser, mobile, mode) {
  const legacy = mode === 'main';
  serveWasm = mode === 'rust-worker';
  const page = await browser.newPage({
    isMobile: mobile,
    viewport: { width: mobile ? 390 : 1440, height: 844 },
  });
  const cdp = await page.context().newCDPSession(page);
  if (mobile) await cdp.send('Emulation.setCPUThrottlingRate', { rate: 4 });
  await page.goto('http://127.0.0.1:' + server.address().port);
  await page.evaluate(
    ({ legacy, now }) => {
      Date.now = () => now;
      window.probes = 0;
      document.querySelector('button').onclick = () => window.probes++;
      const worker = legacy ? null : new Worker('./pricing.js');
      const cache = (window.oiCache = {});
      const signal = new AbortController().signal;
      window.round = async () => {
        const start = performance.now();
        const indices = DelayedTest.indices(signal);
        let out;
        if (worker) {
          out = await new Promise((resolve, reject) => {
            worker.onerror = reject;
            worker.onmessage = ({ data }) => {
              if (!data.progress) data.error ? reject(Error(data.error)) : resolve(data);
            };
            worker.postMessage({});
          });
        } else {
          const snapshot = await DelayedTest.automatic(signal, () => {}, cache);
          const t = performance.now();
          const file = new Blob([JSON.stringify(snapshot)]);
          const chain = jsonChain(JSON.parse(await file.text()));
          const result = SpxRisk.analyze(chain);
          out = { chain, result, parseMs: performance.now() - t - priceMs, priceMs };
        }
        await indices;
        const { chain, result } = out;
        window.output = out;
        return {
          totalMs: performance.now() - start,
          parseMs: out.parseMs,
          priceMs: out.priceMs,
          ageSec: (now - chain.time) / 1000,
          count: chain.count,
          used: result.summary.used,
        };
      };
    },
    { legacy, now },
  );
  const digests = [];
  for (const phase of ['cold', 'quotes', 'reload']) {
    if (phase === 'reload') {
      if (legacy)
        await page.evaluate(() => {
          window.oiCache.loaded -= 900000;
        });
      else
        await page.workers()[0].evaluate(() => {
          cache.loaded -= 900000;
        });
    }
    stats = { requests: 0, bytes: 0, oi: 0 };
    const delays = [];
    const before = await page.evaluate(() => window.probes);
    let done = false;
    const result = page
      .evaluate(() => window.round())
      .finally(() => {
        done = true;
      });
    while (!done) {
      const start = performance.now();
      await page.mouse.click(25, 15);
      assert.equal(await page.evaluate(() => window.probes), before + delays.length + 1);
      delays.push(performance.now() - start);
      await new Promise((r) => setTimeout(r, 16));
    }
    const metrics = await result;
    if (!legacy) {
      const actual = await page.workers()[0].evaluate(async () => {
        const sample = { active: Boolean((await pricingReady)?.active), batchCalls, batchRows };
        batchCalls = batchRows = 0;
        return sample;
      });
      assert.deepEqual(actual, {
        active: serveWasm, batchCalls: serveWasm ? 30 : 0, batchRows: serveWasm ? 15000 : 0,
      });
    }
    assert.equal(stats.requests, 10);
    assert.equal(stats.oi, phase === 'quotes' ? 0 : 8);
    assert.equal(metrics.count, 30000);
    assert.equal(metrics.used, 30000);
    console.log(
      JSON.stringify(
        {
          device: mobile ? 'mobile4x' : 'desktop',
          mode,
          phase,
          ...stats,
          ...metrics,
          clicks: delays.length,
          maxClickMs: Math.max(...delays),
        },
        (_, v) => (typeof v === 'number' ? Math.round(v) : v),
      ),
    );
    // Check all quotes, IV, gamma, GEX, coverage and shocks, outside the timed region.
    digests.push(
      await page.evaluate(async () => {
        const { chain, result } = window.output;
        const json = JSON.stringify([chain, result], (_, v) => (v instanceof Map ? [...v] : v));
        return Array.from(
          new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(json))),
        );
      }),
    );
  }
  await page.close();
  return digests;
}

(async () => {
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const browser = await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
  try {
    for (const mobile of [false, true]) {
      const reference = await run(browser, mobile, 'main');
      for (const mode of ['ts-worker', 'rust-worker'])
        assert.deepEqual(await run(browser, mobile, mode), reference);
    }
  } finally {
    await browser.close();
  }
})()
  .catch((e) => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(() => server.close());
