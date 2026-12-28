// Run from repository root. --capture refreshes the README illustrations.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const { pathToFileURL } = require('node:url');
const { resolve } = require('node:path');
const online = process.argv.includes('--online');
const capture = process.argv.includes('--capture');
const base = online
  ? 'https://yamamoto789.github.io/monitor/'
  : pathToFileURL(resolve('docs/index.html')).href;
(async () => {
  const browser = await chromium.launch({
    channel: 'chrome',
    headless: true,
    chromiumSandbox: true,
    args: ['--disable-background-networking', '--disable-sync', '--no-first-run'],
  });
  try {
    const errors = [];
    for (const width of [1320, 390, 320, 820]) {
      const page = await browser.newPage({
        viewport: { width, height: 940 },
        deviceScaleFactor: 1,
        serviceWorkers: 'block',
      });
      page.setDefaultTimeout(5000);
      page.on('pageerror', (err) => errors.push(err.message));
      page.on('request', (req) => {
        if (!req.url().startsWith(new URL('.', base).href)) errors.push(req.url());
      });
      await page.goto(base);
      await page.locator('.plot svg').waitFor();
      await page.evaluate(() => document.fonts.ready);
      for (const tab of ['overview', 'stress', 'options', 'macro']) {
        await page.locator('nav a[href="#' + tab + '"]').click();
        await page.locator('nav a[aria-current][href="#' + tab + '"]').waitFor();
        const graph = page.locator('.plot');
        await graph.waitFor();
        if (tab === 'overview') {
          await page.getByRole('button', { name: '3M' }).click();
          assert.match(await page.locator('.big').innerText(), /39.4/);
        }
        if (tab === 'stress') {
          await page.locator('[data-value="-2"]').click();
          assert.match(await page.locator('.big').innerText(), /51.6/);
        }
        if (tab === 'macro') await page.getByRole('button', { name: '6M' }).click();
        if (capture && width === 1320) {
          await page.mouse.move(1, 1);
          await page.evaluate(() => {
            document.activeElement.blur();
            window.scrollTo(0, 0);
          });
          const bottom = await page.evaluate(() => {
            const n = document.querySelector('#panel > :last-child');
            return Math.ceil(n.getBoundingClientRect().bottom + 24);
          });
          await page.screenshot({
            path: 'assets/' + tab + '.png',
            clip: { x: 0, y: 0, width, height: bottom },
            fullPage: true,
          });
        }
        for (const m of [1, 2, 0]) {
          await page.locator('[data-mode="' + m + '"]').click();
          const dims = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
          assert.ok(dims[0] <= dims[1] + 1, tab + ' overflow ' + dims);
          assert.doesNotMatch(await page.locator('#panel').innerText(), /undefined|NaN|Infinity/);
        }
        for (const b of await page.locator('#panel button').all()) {
          await b.click();
          assert.equal(
            await page
              .locator(
                '#panel button[data-control="' +
                  (await b.getAttribute('data-control')) +
                  '"][aria-pressed="true"]',
              )
              .count(),
            1,
          );
        }
        await graph.focus();
        await page.keyboard.press('ArrowLeft');
        await graph.locator('.tip').waitFor();
      }
      await page.close();
      console.log(width + 'px OK');
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
