// Simulate the local origin and the passage of 15 minutes. No provider traffic.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const base = 'http://127.0.0.1:8788/';
const snapshot = (time, bid) => {
  const t = Date.parse(time);
  const options = ['SPX', 'SPXW'].flatMap((root) =>
    ['C', 'P'].map((right) => ({
      option: root + '270115' + right + '07000000',
      bid: right === 'P' ? 0 : bid,
      ask: 15,
      open_interest: 1,
      bid_time: t - (right === 'P' ? 86400000 : 2000),
      ask_time: t,
    })),
  );
  return {
    source: 'dxfeed-demo',
    timestamp: time,
    coverage: { requested: 4, received: 4, priced: 4, valid: 2 },
    data: { symbol: 'SPX', options },
  };
};
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 880 } });
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.clock.install({ time: new Date('2026-12-28T12:00:00Z') });
    let payload = snapshot('2026-12-28T11:45:00Z', 9),
      reads = 0;
    await page.route('**/*', (route) => {
      const r = route.request();
      if (r.url() === base + 'api/options/spx-test') {
        assert.equal(r.method(), 'POST');
        assert.equal(r.headers()['x-monitor-test'], 'SPX');
        reads++;
        return route.fulfill({ json: payload });
      }
      const path = new Map([
        ['spx-test', 'viz/spx_test.html'],
        ['spx-test/style.css', 'docs/style.css'],
        ['spx-test/greeks.js', 'docs/greeks.js'],
        ['spx-test/options.js', 'docs/options.js'],
      ]).get(r.url().slice(base.length));
      if (!path) return route.abort();
      return route.fulfill({ path });
    });
    await page.goto(base + 'spx-test');
    const status = (s) => page.locator('#file-status').filter({ hasText: s }).waitFor();
    await status('4 / 4');
    await status('零買價 2');
    const table = page.locator('#quotes-body');
    assert.match(await table.innerText(), /12-27 11:45:00 \*/);
    await page.selectOption('#expiry', { index: 1 });
    const chosen = await page.inputValue('#expiry');
    payload = snapshot('2026-12-28T12:00:00Z', 12);
    await page.clock.runFor(900001);
    await status('12:00:00 UTC');
    assert.match(await table.innerText(), /12\.00/);
    assert.equal(await page.inputValue('#expiry'), chosen);
    payload.data.options.pop();
    await page.clock.runFor(900001);
    await status('保留前次');
    assert.match(await table.innerText(), /12\.00/);
    assert.equal(reads, 3);
    await page.click('#clear-chain');
    await page.clock.runFor(900001);
    assert.equal(reads, 3);
    assert.equal(await table.count(), 0);
    assert.deepEqual(errors, []);
    console.log('dxFeed demo timer, quote ages, coverage, selection, fallback and stop OK');
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
