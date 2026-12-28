// Exercise the automatic Pages path with a deterministic clock and no provider traffic.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const base = 'https://monitor.test/';
const series = {};
for (let i = 1; i <= 30; i++) {
  const root = i === 15 ? 'SPX' : 'SPXW';
  series[root + '2701' + String(i).padStart(2, '0')] = Array.from(
    { length: 170 },
    (_, j) => 7000125 + j * 5000,
  );
}
series.SPX261228 = [7000125]; // already settled at 09:30 New York
series.SPXW261228 = [7000125];
const data = { date: '2026-12-28', count: 10204, series };
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.setDefaultTimeout(6000);
    await page.clock.install({ time: new Date('2026-12-28T15:30Z') });
    let round = 0,
      requests = 0;
    await page.route('**/*', (route) => {
      const r = route.request();
      if (r.url() === base + 'series.json') {
        round++;
        return route.fulfill({ json: round === 3 ? { ...data, date: '2026-12-01' } : data });
      }
      if (r.url() === 'https://demo.dxfeed.com/webservice/rest/events.json') {
        requests++;
        const body = new URLSearchParams(r.postData());
        assert.equal(body.get('events'), 'Quote,Summary');
        const names = body.get('symbols').split(',');
        assert.ok(names.length <= 4000 && !names.includes('.SPX261228C7000.125'));
        const Quote = {},
          Summary = {};
        const time = Date.parse('2026-12-28T15:00Z') + 900000 * round;
        for (const eventSymbol of names) {
          Quote[eventSymbol] = { eventSymbol, bidTime: time, askTime: time, bidPrice: 1, askPrice: 2 };
          if (round !== 2 || eventSymbol !== '.SPXW261228C7000.125')
            Summary[eventSymbol] = { eventSymbol, openInterest: 31 };
        }
        return route.fulfill({
          headers: { 'Access-Control-Allow-Origin': '*' },
          json: { status: 'OK', Quote, Summary },
        });
      }
      if (!r.url().startsWith(base)) return route.abort();
      const file = new URL(r.url()).pathname.slice(1) || 'index.html';
      assert.match(file, /^[a-z]+\.(html|js|css|json|svg)$/);
      return route.fulfill({ path: 'docs/' + file });
    });
    const status = (s) => page.locator('#file-status').filter({ hasText: s }).waitFor();
    await page.goto(base + '#options');
    await status('10,202 / 10,202');
    assert.equal(requests, 3);
    await page.clock.runFor(900050);
    await status('保留前次');
    await status('15:15:00');
    assert.equal(requests, 7);
    await page.clock.runFor(900050);
    await status('目錄過期');
    assert.equal(requests, 7);
    await page.clock.runFor(900050);
    await status('16:00:00');
    await page.click('nav [href="#overview"]');
    await page.clock.runFor(900050);
    assert.equal(round, 4);
    await page.click('nav [href="#options"]');
    await status('16:15:00');
    await page.click('#clear-chain');
    await page.clock.runFor(900050);
    assert.equal(round, 5);
    assert.equal(await page.locator('#quotes-body').count(), 0);
    assert.deepEqual(errors, []);
    console.log(
      'Direct start, AM settlement, missing OI retry, stale index, recovery, navigation and stop OK',
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
