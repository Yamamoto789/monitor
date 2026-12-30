// Optional Playwright smoke test. No provider requests or external navigation.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { pathToFileURL } = require('node:url');
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
  try {
    const page = await browser.newPage();
    const errors = [],
      outbound = [];
    page.on('requestfailed', (r) => console.log('request failed', path.basename(r.url()).slice(0, 50)));
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('console', (m) => {
      if (m.type() === 'error') errors.push(m.text().slice(0, 150));
    });
    page.setDefaultTimeout(5000);
    const base = 'https://monitor.test/';
    await page.route('**/*', (route) => {
      const url = route.request().url();
      if (url.startsWith('file:')) return route.continue();
      if (!url.startsWith(base)) {
        outbound.push(url.split('?')[0]);
        return route.abort();
      }
      const name = path.basename(new URL(url).pathname);
      const file = path.join('docs', name);
      if (!fs.existsSync(file)) return route.fulfill({ json: {} });
      return route.fulfill({ path: file });
    });
    await page.goto(base + 'research.html');
    await page.locator('#view article').first().waitFor();
    await page.locator('#tabs a[href="#performance"]').click();
    await page.selectOption('#horizon', '10');
    assert.match(await page.locator('#view').innerText(), /10 日視窗/);
    await page.setInputFiles('#files', {
      name: '2026-01.jsonl',
      mimeType: 'application/json',
      buffer: Buffer.from('{"bad":true}'),
    });
    await page.getByText(/載入失敗/).waitFor();
    await page.locator('#tabs a[href="#gamma"]').click();
    await page.setInputFiles('#end-file', {
      name: 'daily.ndjson',
      mimeType: 'application/x-ndjson',
      buffer: Buffer.from(
        JSON.stringify({
          date: '2026-12-30',
          underlying_symbol: 'SPX',
          option_symbol: 'SPXW261231C06000000',
          open_interest: 10,
          gamma: 0.002,
        }),
      ),
    });
    await page.locator('#eod tbody tr').waitFor();
    await page.click('#forget-eod');
    assert.equal(await page.locator('#eod tbody tr').count(), 0);
    if (process.argv.includes('--private')) {
      await page.goto(pathToFileURL(path.resolve('runtime/research.html')).href);
      await page.getByText(/筆 SPX ·/).waitFor();
      await page.locator('#tabs a[href="#gamma"]').click();
      await page.selectOption('#compare', 'prior');
      await page.locator('#back').click();
      await page.locator('#next').click();
      await page.locator('#tabs a[href="#replay"]').click();
      await page.waitForFunction(() => document.querySelector('#verify')?.innerText.match(/已核對|拒絕/));
      assert.match(await page.locator('#verify').innerText(), /^已核對/);
      assert.ok((await page.locator('#quotes-body tr').count()) > 0);
      await page.setViewportSize({ width: 390, height: 844 });
      for (const tab of ['health', 'gamma', 'performance', 'replay']) {
        await page.locator('#tabs a[href="#' + tab + '"]').click();
        assert.equal(
          await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
          true,
          tab,
        );
      }
      await page.click('#clear');
      assert.equal(await page.locator('#quotes-body').count(), 0);
    }
    assert.deepEqual(outbound, []);
    assert.deepEqual(errors, []);
    console.log('Research UI passed. No external traffic.');
  } catch (err) {
    console.error(err.message.slice(0, 480));
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
