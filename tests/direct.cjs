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
    const fallback = process.argv.includes('--fallback');
    if (fallback)
      await page.addInitScript(() => {
        window.Worker = undefined;
      });
    await page.addInitScript(() => {
      window.streams = [];
      window.EventSource = class {
        constructor(url) {
          this.url = String(url);
          window.streams.push(this);
        }
        close() {
          this.closed = true;
        }
      };
    });
    let round = 0,
      requests = 0;
    await page.route('**/*', (route) => {
      const r = route.request();
      if (r.url() === base + 'market.json') return route.abort(); // baseline is injected below
      if (r.url() === base + 'series.json') {
        round++;
        return route.fulfill({ json: round === 3 ? { ...data, date: '2026-12-01' } : data });
      }
      if (r.url() === 'https://demo.dxfeed.com/webservice/rest/events.json') {
        const body = new URLSearchParams(r.postData());
        if (body.get('events') === 'Trade,Summary') {
          assert.equal(body.get('symbols'), 'SPX,VIX');
          return route.abort();
        }
        requests++;
        assert.equal(body.get('events'), [1, 5].includes(round) ? 'Quote,Summary' : 'Quote');
        const names = body.get('symbols').split(',');
        assert.ok(names.length <= 4000 && !names.includes('.SPX261228C7000.125'));
        const Quote = {},
          Summary = {};
        const time = Date.parse('2026-12-28T15:14Z') + 60000 * round;
        for (const eventSymbol of names) {
          if (round === 2 && eventSymbol === '.SPXW261228C7000.125') continue;
          Quote[eventSymbol] = { eventSymbol, bidTime: time, askTime: time, bidPrice: 1, askPrice: 2 };
          if (body.get('events') === 'Quote,Summary')
            Summary[eventSymbol] = { eventSymbol, openInterest: 31 };
        }
        return route.fulfill({
          headers: { 'Access-Control-Allow-Origin': '*' },
          json: { status: 'OK', Quote, Summary },
        });
      }
      if (!r.url().startsWith(base)) return route.abort();
      const file = new URL(r.url()).pathname.slice(1) || 'index.html';
      // Playwright's page clock does not propagate to dedicated workers.
      if (file === 'pricing.js')
        return route.fulfill({
          contentType: 'text/javascript',
          body:
            "Date.now = () => Date.parse('2026-12-28T15:30Z');\n" +
            require('node:fs').readFileSync('docs/pricing.js', 'utf8'),
        });
      assert.match(file, /^[a-z]+\.(html|js|css|json|svg|wasm)$/);
      return route.fulfill({ path: 'docs/' + file });
    });
    const status = (s) => page.locator('#file-status').filter({ hasText: s }).waitFor();
    await page.goto(base + '#options');
    await status('有買賣價 10,202 / 10,202');
    assert.equal(requests, 3);
    assert.equal(page.workers().length, fallback ? 0 : 1);
    if (!fallback)
      assert.ok(await page.workers()[0].evaluate(async () => Boolean((await pricingReady)?.active)));
    await page.clock.runFor(500);
    const push = (bid, clock) =>
      page.evaluate(
        ([bid, time]) => {
          const stream = window.streams.at(-1);
          const eventSymbol = new URL(stream.url).searchParams.get('symbols').split(',')[0];
          stream.onmessage({
            data: JSON.stringify({
              status: 'OK',
              Quote: {
                [eventSymbol]: {
                  eventSymbol,
                  bidPrice: bid,
                  askPrice: 99,
                  bidTime: time,
                  askTime: time,
                },
              },
            }),
          });
          return eventSymbol;
        },
        [bid, Date.parse('2026-12-28T' + clock + 'Z')],
      );
    assert.equal(await push(11, '15:15:01'), '.SPXW261228C7000.125');
    await push(66, '15:14:30');
    await page.clock.runFor(1000);
    assert.match(await page.locator('#focus').innerText(), /11\.00/);
    assert.doesNotMatch(await page.locator('#quotes-body').innerText(), /11\.00/);
    await page.selectOption('#expiry', { index: 1 });
    await page.clock.runFor(500);
    assert.equal(await page.evaluate(() => window.streams[0].closed), true);
    assert.match(await push(12, '15:15:02'), /^\.SPXW270101C/);
    await page.clock.runFor(30050);
    await status('保留前次');
    await status('15:15:00');
    assert.equal(requests, 7);
    await page.clock.runFor(30050);
    await status('目錄過期');
    assert.equal(requests, 7);
    await page.clock.runFor(30050);
    await status('15:18:00');
    await page.click('nav [href="#overview"]');
    await page.clock.runFor(30050);
    assert.equal(round, 4);
    await page.click('nav [href="#options"]');
    await status('15:19:00');
    await page.clock.runFor(500);
    await page.evaluate(() => window.streams.at(-1).onerror());
    await status('15:19:00');
    assert.match(await page.locator('#focus small').innerText(), /30 秒後重試/);
    await page.clock.runFor(30050);
    await status('15:20:00');
    assert.equal(await page.evaluate(() => window.streams.at(-1).closed), undefined);
    await page.click('#clear-chain');
    await page.clock.runFor(30050);
    assert.equal(round, 6);
    assert.equal(await page.evaluate(() => window.streams.every((s) => s.closed)), true);
    assert.equal(await page.locator('#quote-age').innerText(), '');
    assert.equal(await page.locator('#quotes-body').count(), 0);
    // Synthetic personal file, with no network access. Expiry follows the oldest leg.
    const time = await page.evaluate(() => Date.now());
    const options = [];
    for (const root of ['SPX', 'SPXW'])
      for (const strike of [99, 100, 101])
        for (const side of ['C', 'P']) {
          const mid = side === 'C' ? 3 + (100 - strike) : 3;
          options.push({
            option: root + '270115' + side + String(strike * 1000).padStart(8, '0'),
            bid: mid - 0.1,
            ask: mid + 0.1,
            open_interest: 5,
            bid_time: time,
            ask_time: time,
          });
        }
    const dayId = Math.floor(time / 86400000);
    const indices = { Trade: {}, Summary: {} };
    for (const eventSymbol of ['SPX', 'VIX']) {
      indices.Trade[eventSymbol] = { eventSymbol, dayId, time: time - 12000, price: 100 };
      indices.Summary[eventSymbol] = { eventSymbol, dayId, prevDayId: dayId - 4, prevDayClosePrice: 99 };
    }
    await page.evaluate(() => {
      riskBaseline = {
        rows: [['2026-12-24', 0, 0, 0, 0, 20, 30, 40]],
        intraday: {
          anchor: '2026-12-24',
          session: '2026-12-28',
          fundingDay: '2026-12-23',
          volatility: Array(252).fill(1),
          sales: Array(252).fill(0),
          weights: [0.25, 0.2, 0.2, 0.1, 0.05, 0.1, 0.1],
          windows: [21, 63, 252].map((n) => [n, 0, 0, 1 / 3]),
          k: 1,
          floor: 0.01,
          weak: 20,
          funding: 50,
        },
      };
    });
    await page.evaluate(
      (snapshot) => {
        const file = new File([JSON.stringify(snapshot)], 'test.json');
        window.showOpenFilePicker = async () => [
          {
            getFile: async () => {
              if (window.offline) throw Error('offline');
              return file;
            },
          },
        ];
      },
      {
        source: 'licensed-spx-v1',
        timestamp: new Date(time).toISOString(),
        indices,
        coverage: { requested: 12, received: 12, priced: 12, valid: 12 },
        data: { symbol: 'SPX', options },
      },
    );
    await page.click('#watch');
    await status('授權鏈');
    await page.locator('#alignment').filter({ hasText: '授權快照' }).waitFor();
    assert.match(await page.locator('#quote-age').innerText(), /SPX .*VIX/);
    await page.evaluate(() => (window.offline = true));
    await page.clock.runFor(2001);
    await status('更新失敗');
    assert.equal(await page.locator('#alignment').count(), 0);
    await page.evaluate(() => (window.offline = false));
    await page.clock.runFor(2001);
    await page.locator('#alignment').waitFor();
    await page.clock.runFor(45000);
    assert.equal(await page.locator('#alignment').count(), 0);
    assert.match(await page.locator('#chain-risk').innerText(), /超過 60 秒/);
    assert.equal(round, 6);
    assert.equal(await page.evaluate(() => window.streams.every((s) => s.closed)), true);
    assert.deepEqual(errors, []);
    console.log(
      'Direct start, AM settlement, stream isolation, OI reuse, missing quote retry, recovery and stop OK',
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
