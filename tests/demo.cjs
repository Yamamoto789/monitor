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
async function checkOptions(page) {
  const cards = page.locator('.kpi strong');
  const details = page.locator('#strike-details');
  const rows = details.locator('tbody tr');
  const strike = page.getByRole('spinbutton', { name: '定位履約價' });
  const button = (name) => page.getByRole('button', { name, exact: true });
  const snapshot = await cards.allTextContents();
  assert.deepEqual(snapshot, ['1,118,415', '1,190,425', '-72.42', '86.2%']);
  assert.equal(await rows.count(), 3);
  assert.match(await rows.nth(0).innerText(), /17\.11%/);
  for (const days of [7, 30, 90]) {
    await button(days + ' 天').click();
    assert.equal(await rows.count(), 1);
    assert.match(await rows.innerText(), days === 30 ? /SPX ·/ : /SPXW ·/);
    assert.notEqual(await cards.nth(2).textContent(), snapshot[2]);
    assert.equal(await details.locator('.strike').innerText(), '9,750');
  }
  await button('全部').click();
  await button('僅未平倉量').click();
  assert.deepEqual(await cards.allTextContents(), [...snapshot.slice(0, 2), '—', '—']);
  assert.equal(await rows.locator('td').getByText('—', { exact: true }).count(), 9);
  await button('含 IV 曲面').click();
  assert.deepEqual(await cards.allTextContents(), snapshot);
  await strike.fill('9160');
  await strike.press('Enter');
  assert.equal(await strike.inputValue(), '9150');
  assert.match(await details.innerText(), /超出/);
  assert.equal(await rows.first().locator('td').last().textContent(), '—');
  await page.locator('.plot svg').click({ position: { x: 1, y: 50 } });
  assert.equal(await strike.inputValue(), '9150');
  await page.locator('.plot').press('ArrowRight');
  assert.equal(await strike.inputValue(), '9200');
  await page.locator('.plot [data-strike="12"]').click();
  assert.equal(await strike.inputValue(), '9750');
  assert.match(await details.innerText(), /17\.11%/);
}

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
      await page.goto(base + '#options');
      await page.locator('#strike-details tr').first().waitFor();
      assert.equal(await page.locator('#strike-input').inputValue(), '9750');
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
        if (tab === 'options') await checkOptions(page);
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
