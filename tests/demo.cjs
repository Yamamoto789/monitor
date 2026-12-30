// Exercise all four analysis routes against a real market.json, never a bundled sample.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const online = process.argv.includes('--online');
const capture = process.argv.includes('--capture');
const base = online ? 'https://yamamoto789.github.io/monitor/' : 'https://monitor.test/';
// The UI rounds decimal scores with Intl. Binary toFixed can round 68.85 down to 68.8.
const score = new Intl.NumberFormat('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
assert.equal(score.format(68.85), '68.9');
async function checkFile(page) {
  const input = page.locator('#contracts');
  const file = (body) =>
    input.setInputFiles({ name: 'SPX.csv', mimeType: 'text/csv', buffer: Buffer.from(body) });
  const header = `Standard & Poors 500 Index,Last: 7000.0,Change: 1.2
"Date: December 24, 2026, 1:15 PM EST",Bid: 6998,Ask: 7001
Expiration Date,Calls,Last Sale,Net,Bid,Ask,Volume,IV,Delta,Gamma,Open Interest,Strike,Puts,Last Sale,Net,Bid,Ask,Volume,IV,Delta,Gamma,Open Interest
`;
  const pair =
    'Mon Dec 28 2026,SPXW261228C07000000,8,0,10,12,12,20%,0.5,0.1,15,7000,SPXW261228P07000000,6,0,9,11,15,0.22,-0.5,0.1,7';
  await file(header + pair);
  await page.locator('#quotes-body tr').waitFor();
  assert.match(await page.locator('#quotes-body').innerText(), /20\.00.*22\.00/);
  await page.locator('#strike-input').fill('7001');
  await page.locator('#strike-input').blur();
  await page.locator('#quotes-body .chosen').waitFor();
  await file(header + pair.replace('P07000000', 'P07100000'));
  await page.locator('#file-status').filter({ hasText: '無法讀取' }).waitFor();
  assert.equal(await page.locator('#quotes-body').count(), 0);
}
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1320, height: 1040 } });
    const errors = [];
    page.on('pageerror', (e) => {
      console.error(e);
      errors.push(e.message);
    });
    const indexUrl = 'https://demo.dxfeed.com/webservice/rest/events.json';
    // The index leg starts independently of series.json. Validate and block it before network I/O.
    await page.route(indexUrl, (route) => {
      const request = route.request();
      assert.equal(request.method(), 'POST');
      assert.deepEqual([...new URLSearchParams(request.postData())], [
        ['events', 'Trade,Summary'], ['symbols', 'SPX,VIX'], ['timeout', '5'],
      ]);
      return route.abort();
    });
    if (!online) await page.route('https://gammatape.com/**', (route) => route.abort());
    page.on('request', (r) => {
      if (r.url() === indexUrl) return;
      if (!r.url().startsWith(base) && !r.url().startsWith('https://gammatape.com/')) errors.push(r.url());
      if (r.method() !== 'GET' || r.url().includes('samples.js')) errors.push(r.url());
    });
    page.setDefaultTimeout(8000);
    if (!online)
      await page.route(base + '**', (route) => {
        const name = new URL(route.request().url()).pathname.slice(1) || 'index.html';
        assert.match(name, /^[a-z]+\.(html|js|css|svg|json|wasm)$/);
        return route.fulfill({ path: 'docs/' + name });
      });
    // Keep layout and file tests offline. personal.cjs --direct exercises the live service.
    await page.route(base + 'series.json', (route) => route.abort());
    const res = page.waitForResponse(base + 'market.json');
    await page.goto(base + '#overview');
    const data = await (await res).json();
    const last = data.seven.rows.at(-1);
    console.log(data.checked, last[0], last[1], data.combined?.rows[0][0]);
    const click = async (selector) => {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.locator(selector).click();
    };
    for (const width of [1320, 820, 390, 320]) {
      await page.setViewportSize({ width, height: 1040 });
      for (const tab of ['overview', 'stress', 'macro', 'options']) {
        await click('nav a[href="#' + tab + '"]');
        await page.locator('nav [aria-current][href="#' + tab + '"]').waitFor();
        await page.locator(tab === 'options' ? '#equivalent table' : '.plot svg').waitFor();
        if (tab === 'overview') {
          assert.match(await page.locator('.provenance').innerText(), new RegExp(last[0]));
          assert.equal(await page.locator('.big').evaluate(el => el.firstChild.textContent.trim()), score.format(last[1]));
        }
        if (tab === 'macro') {
          const bars = await page.locator('.factor .bar i').evaluateAll((items) =>
            items.map((element) => parseFloat(element.style.width)));
          const [, assets, treasury, repo] = data.liquidity.rows.at(-1);
          const values = [assets - treasury - repo, assets, treasury, repo];
          assert.equal(bars.length, 4);
          values.forEach((value, i) =>
            assert.ok(Math.abs(bars[i] - 100 * value / Math.max(...values)) < 0.001));
        }
        if (tab === 'options') {
          assert.equal(
            await page.locator('#equivalent strong').innerText(),
            (data.combined.rows[0][3] - data.positions.rows[0][3]).toLocaleString('en-US', {
              signDisplay: 'exceptZero',
            }),
          );
        }
        if (capture && width === 1320) {
          await page.mouse.move(1, 1);
          await page.evaluate(() => {
            document.activeElement.blur();
            window.scrollTo(0, 0);
          });
          if (tab === 'options')
            await page.locator('#equivalent').locator('..').screenshot({ path: 'assets/options.png' });
          else await page.screenshot({ path: 'assets/' + tab + '.png', fullPage: true });
        }
        if (tab === 'overview' || tab === 'stress') {
          const selectModel = (v) => page.locator('[data-control="模型"][data-value="' + v + '"]');
          await selectModel(0).click();
          assert.equal(await page.locator('.factor').count(), 4);
          await selectModel(1).click();
          assert.equal(await page.locator('.factor').count(), 7);
        }
        for (const b of await page.locator('[data-control]:not([data-control="模型"])').all()) {
          await b.click();
          if (tab === 'stress') {
            const i = Number(await b.getAttribute('data-value')) + 3;
            assert.equal(
              await page.locator('.big').evaluate(el => el.firstChild.textContent.trim()),
              score.format(last[9 + i * 8]),
            );
          }
        }
        if (tab !== 'options') {
          await page.locator('.plot').press('ArrowLeft');
          await page.locator('.tip').waitFor();
        } else if (width === 1320) await checkFile(page);
        assert.doesNotMatch(await page.locator('#panel').innerText(), /模擬|合成|undefined|NaN|Infinity/);
        assert.ok(
          await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
          tab + ' overflow ' + width,
        );
      }
      console.log(width, 'OK');
    }
    await page.route(base + 'market.json', (r) =>
      r.fulfill({ json: { ...data, seven: null, combined: null } }),
    );
    await click('#reload');
    await page.locator('#equivalent').filter({ hasText: '暫不計算' }).waitFor();
    await click('nav a[href="#stress"]');
    await page.locator('#panel').filter({ hasText: '資料暫缺' }).waitFor();
    assert.equal(await page.locator('.plot').count(), 0);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
