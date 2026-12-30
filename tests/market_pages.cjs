// Build docs/market.json first, or pass --online for the deployed GitHub Pages site.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const online = process.argv.includes('--online');
const offline = process.argv.includes('--offline');
assert.ok(!(online && offline));
const base = online ? 'https://yamamoto789.github.io/monitor/' : 'https://monitor.test/';
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
  try {
    const errors = [];
    const page = await browser.newPage({ viewport: { width: 1320, height: 1040 } });
    page.on('pageerror', (err) => errors.push(err.message));
    page.setDefaultTimeout(12000);
    if (!online) {
      await page.route(base + '**', (route) => {
        const file = new URL(route.request().url()).pathname.slice(1) || 'index.html';
        assert.match(file, /^[a-z]+\.(html|json|js|css|svg|wasm)$/);
        return route.fulfill({ path: 'docs/' + file });
      });
    }
    if (offline) {
      await page.route(base + 'series.json', (route) => route.abort());
      await page.route('https://demo.dxfeed.com/**', (route) => route.abort());
      await page.route('https://gammatape.com/**', (route) => {
        const path = new URL(route.request().url()).pathname;
        const symbol = /^\/embed\/(spx|spy|qqq|ndx)$/.exec(path)?.[1].toUpperCase();
        assert.ok(symbol);
        return route.fulfill({ contentType: 'text/html', body: '<b>' + symbol + '</b>Net GEX' });
      });
    }
    await page.clock.install();
    const response = page.waitForResponse(base + 'market.json');
    await page.goto(base);
    const data = await (await response).json();
    console.log(
      data.checked,
      ...['rates', 'liquidity', 'positions'].map((k) => [k, data[k]?.rows.at(-1)[0], data[k]?.fallback]),
    );
    await page.locator('#holdings tr').first().waitFor();
    const values = page.locator('#market-cards strong');
    const first = await values.allTextContents();
    assert.equal(first[0], data.rates.rows.at(-1)[2].toFixed(2) + '%');
    assert.equal(await page.locator('#holdings tr').count(), 4);
    assert.equal(await page.locator('[data-mode]').count(), 0);
    const frame = page.frameLocator('#embed iframe');
    for (const symbol of ['SPX', 'SPY', 'QQQ', 'NDX', 'SPX']) {
      if ((await page.locator('#tickers [aria-pressed=true]').innerText()) !== symbol)
        await page.getByRole('button', { name: symbol, exact: true }).click();
      await frame.getByText(symbol, { exact: true }).first().waitFor();
      assert.match(await frame.locator('body').innerText(), /Net GEX/);
      console.log(symbol, offline ? 'widget URL OK (mock)' : 'widget OK');
    }
    for (const width of [1320, 1024, 820, 390, 320]) {
      await page.setViewportSize({ width, height: 1040 });
      for (const b of await page.locator('#curves button').all()) {
        await b.click();
        await page.locator('#trend svg').waitFor();
        assert.doesNotMatch(await page.locator('#panel').innerText(), /NaN|undefined|Infinity/);
        assert.ok(
          await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
          'overflow ' + width,
        );
      }
      assert.match(await page.locator('#trend').innerText(), /52 週/);
      console.log(width, 'OK');
    }
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.locator('nav [href="#options"]').click();
    await page.locator('#contracts').waitFor();
    assert.equal(await page.locator('.badge').innerText(), '延遲行情');
    assert.equal(await page.locator('iframe').count(), 1);
    await page.locator('nav [href="#market"]').click();
    await page.locator('#reload:enabled').waitFor();
    await page.route(base + 'market.json', (r) => r.abort());
    await page.locator('#holdings tr').first().waitFor();
    await page.clock.runFor(16 * 60000);
    await page.locator('#check').filter({ hasText: '更新失敗' }).waitFor();
    assert.deepEqual(await values.allTextContents(), first);
    data.positions = null;
    data.liquidity.fallback = true;
    await page.route(base + 'market.json', (r) => r.fulfill({ json: data }));
    await page.locator('#reload').click();
    await page.locator('#asof').filter({ hasText: '資料暫缺' }).waitFor();
    assert.equal(await values.last().textContent(), '—');
    assert.match(await page.locator('#trend').innerText(), /沿用前次/);
    assert.deepEqual(errors, []);
    console.log('Navigation, scheduled refresh, outage and partial data OK');
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
