// Opt-in live integration test: use --direct for the default C1 flow, --extension or an OCC file for backups.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const online = process.argv.includes('--online');
const direct = process.argv.includes('--direct');
const extension = process.argv.includes('--extension');
const base = online || extension ? 'https://yamamoto789.github.io/monitor/' : 'https://monitor.test/';
(async () => {
  const folder = require('node:path').resolve('extension/occ');
  const browser = extension
    ? await chromium.launchPersistentContext('', {
        channel: 'chromium',
        headless: true,
        chromiumSandbox: true,
        args: ['--disable-extensions-except=' + folder, '--load-extension=' + folder],
      })
    : await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 870 } });
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('requestfailed', (r) => {
      if (r.url().includes('dxfeed') && r.resourceType() !== 'eventsource') console.log(r.failure());
    });
    let count = 0,
      compact = 0;
    await page.route('**/*', (route) => {
      const r = route.request();
      if (direct && r.url().startsWith('https://demo.dxfeed.com/webservice/rest/eventSource.json?')) {
        const args = new URL(r.url()).searchParams;
        assert.equal(args.get('events'), 'Quote');
        assert.equal(args.get('symbols').split(',').length, 2);
        return route.continue();
      }
      if (r.url() === 'https://demo.dxfeed.com/webservice/rest/events.json') {
        const args = new URLSearchParams(r.postData());
        // The index request starts before series.json resolves, even on the
        // file-import path. Keep it separate from the option batch count.
        if (args.get('events') === 'Trade,Summary') {
          assert.equal(args.get('symbols'), 'SPX,VIX');
          return direct ? route.continue() : route.abort();
        }
        if (direct && args.get('events') === 'Quote') compact++;
        else assert.equal(args.get('events'), direct ? 'Quote,Summary' : 'Quote');
        assert.deepEqual([...args.keys()], ['events', 'symbols', 'timeout']);
        assert.ok(
          args
            .get('symbols')
            .split(',')
            .every((s) => /^\.SPXW?\d{6}[CP]\d+(\.\d+)?$/.test(s)),
        );
        count++;
        return route.continue();
      }
      if (!r.url().startsWith(base) || r.method() !== 'GET') return route.abort();
      if (!direct && r.url() === base + 'series.json') return route.abort();
      if (online) return route.continue();
      const file = new URL(r.url()).pathname.slice(new URL(base).pathname.length) || 'index.html';
      assert.match(file, /^[a-z]+\.(html|js|css|json|svg|wasm)$/);
      if (file === 'market.json' && process.env.MONITOR_TEST_MARKET)
        return route.fulfill({ path: process.env.MONITOR_TEST_MARKET });
      return route.fulfill({ path: 'docs/' + file });
    });
    const start = Date.now();
    await page.goto(base + '#options');
    await page.locator('#equivalent table').waitFor();
    if (!direct) {
      assert.equal(count, 0);
      await page.locator('#quotes > details > summary').click();
      if (extension) await page.locator('#occ-auto').click({ timeout: 7000 });
      else await page.locator('#occ-test').setInputFiles(process.argv[2]);
    }
    await page.waitForFunction(
      () => document.querySelector('#file-status').textContent.match(/失敗|重試|重新下載|最新一側/),
      null,
      { timeout: 160000 },
    );
    console.log('loaded ms', Date.now() - start, 'checked', new Date().toISOString());
    console.log(count, await page.locator('#file-status').innerText());
    assert.ok(count > 0);
    if (direct) {
      const text = await page.locator('#file-status').innerText();
      assert.match(text, /C1 目錄 .*中有買賣價 ([0-9,]+) \/ \1 ·/);
    }
    await page.locator('#expiry-risk').waitFor({ timeout: 3000 });
    async function checkAlignment() {
      if (!process.argv.includes('--aligned')) return;
      console.log(
        'aligned',
        await page
          .locator('#chain-risk')
          .innerText()
          .then((t) => t.slice(0, 440)),
      );
      assert.match(await page.locator('#alignment').innerText({ timeout: 3000 }), /盤中同步/);
      assert.equal(await page.locator('#chain-risk .risk > .scroll tbody tr').count(), 7);
    }
    await checkAlignment();
    if (direct && process.argv.includes('--follow')) {
      const initial = await page.locator('#file-status').innerText();
      await page.locator('#focus span').first().filter({ hasText: 'UTC' }).waitFor({ timeout: 15000 });
      console.log('pair', await page.locator('#focus').innerText());
      const age = await page.locator('#quote-age').innerText();
      console.log('age', age);
      if (process.argv.includes('--aligned'))
        assert.match(age, /全鏈最新一側距今 \d+ 分 \d+ 秒 · SPX \d+ 分 \d+ 秒 · VIX \d+ 分 \d+ 秒/);
      await page.waitForFunction(
        (previous) => {
          const status = document.querySelector('#file-status').textContent;
          return status.includes('最新一側') && !status.includes('保留前次') && status !== previous;
        },
        initial,
        { timeout: 90000 },
      );
      console.log('next', new Date().toISOString(), compact, await page.locator('#file-status').innerText());
      assert.ok(compact > 0);
      await checkAlignment();
      console.log('pair', await page.locator('#focus').innerText());
    }
    console.log((await page.locator('#chain-risk').innerText()).slice(0, 300));
    assert.match(await page.locator('#chain-risk').innerText(), /美債期限插值/);
    await page.locator('#chain-risk details summary').first().click();
    assert.ok((await page.locator('#chain-risk details tbody tr').count()) > 1);
    if (process.argv.includes('--aligned')) {
      const scenario = page.locator('#chain-risk .risk > .scroll tbody tr');
      const down = await scenario.nth(1).locator('td').nth(2).innerText();
      await page.locator('nav [href="#stress"]').click();
      await page.locator('#chain-risk[data-shock="-2"]').waitFor({ timeout: 3500 });
      assert.equal(await page.locator('.risk-stats b').last().innerText(), down);
    }
    await page.locator('nav [href="#overview"]').click();
    await page.locator('#forward-study').waitFor();
    console.log((await page.locator('#forward-study').innerText()).slice(0, 320));
    await page.locator('#forward-study summary').first().click();
    assert.equal(await page.locator('#forward-study tbody tr').count(), 24);
    await page.locator('#weight-test summary').click();
    assert.equal(await page.locator('#weight-test tbody tr').count(), 15);
    assert.doesNotMatch(await page.locator('#weight-test').innerText(), /NaN|undefined/);
    for (const width of [320, 390, 1280]) {
      await page.setViewportSize({ width, height: 870 });
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
