// Optional full-chain end-to-end verification. Drop all network requests after file selection.
const fs = require('node:fs'),
  assert = require('node:assert/strict');
const { chromium } = require('playwright-core');
const online = process.argv.includes('--online');
const base = online ? 'https://yamamoto789.github.io/monitor/' : 'https://monitor.test/';
const file = 'runtime/spx/dx-demo-verified.json';
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.setDefaultTimeout(10000);
    let offline = false;
    await page.route('**/*', (route) => {
      const r = route.request(),
        url = r.url();
      if (offline || !url.startsWith(base) || r.method() !== 'GET') return route.abort();
      if (online) return route.continue();
      const name = new URL(url).pathname.slice(1) || 'index.html';
      assert.match(name, /^[a-z]+\.(js|css|html|json|svg|wasm)$/);
      return route.fulfill({ path: 'docs/' + name });
    });
    // File-only replay must not blend a past chain with a new index tick.
    const data = JSON.parse(fs.readFileSync(file));
    await page.clock.setFixedTime(new Date(data.received_at ?? data.timestamp));
    await page.goto(base + '?v=gex1#options');
    await page.locator('#equivalent table').waitFor();
    offline = true;
    await page.locator('#contracts').setInputFiles(file);
    const status = page.locator('#file-status');
    await status.filter({ hasText: 'dxFeed' }).waitFor();
    const rows = page.locator('#chain-risk .risk > .scroll tbody tr');
    await rows.first().waitFor();
    assert.equal(await rows.count(), 7);
    assert.match(
      await page.locator('#chain-risk').innerText(),
      new RegExp(data.data.options.length.toLocaleString('en-US')),
    );
    const zero = await rows.nth(3).locator('td').allTextContents();
    const down = await rows.nth(1).locator('td').allTextContents();
    console.log('baseline, -2%', zero, down);
    assert.equal(zero.length, 1);
    assert.equal(await page.locator('#alignment').count(), 0);
    await page.locator('#expiry-risk').filter({ hasText: '遠期' }).waitFor();
    const rendered = await page.locator('#quotes-body').innerText();
    assert.match(rendered, /0\.\d{7}/);
    for (const width of [1280, 390, 320]) {
      await page.setViewportSize({ width, height: 900 });
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    }
    async function nav(key) {
      await page.locator('nav a[href="#' + key + '"]').click();
      await page.locator('nav [aria-current][href="#' + key + '"]').waitFor();
    }
    await nav('overview');
    assert.equal(await page.locator('.risk-stats b').first().innerText(), zero[0]);
    await nav('stress');
    assert.equal(await page.locator('.risk-stats b').first().innerText(), down[0]);
    await page.locator('[data-control="漲跌"][data-value="0"]').click();
    assert.equal(await page.locator('.risk-stats b').first().innerText(), zero[0]);
    await page.locator('#discard-risk').click();
    assert.equal(await page.locator('#chain-risk').count(), 0);
    assert.deepEqual(errors, []);
    console.log('Chain, IV, Gamma, GEX, overview, shocks, clearing and mobile OK');
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
