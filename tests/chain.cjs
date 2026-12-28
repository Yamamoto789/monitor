// Intercept the CORS feed and file handle. No quote data leaves the browser.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const base = 'https://monitor.test/',
  feed = 'https://feed.example/SPX.json';
const chain = (time, bid = 12) =>
  JSON.stringify({
    timestamp: '2026-12-28T' + time + 'Z',
    data: {
      symbol: 'SPX',
      options: [
        { option: 'SPXW270115C07000000', bid, ask: 15, open_interest: 21, iv: 0.2 },
        { option: 'SPXW270115P07000000', bid: 10, ask: 11, open_interest: 37, iv: 0.23 },
        { option: 'SPX270115P07050000', bid: 11, ask: 14, open_interest: 37, iv: 0.23 },
      ],
    },
  });
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, chromiumSandbox: true });
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.setDefaultTimeout(5000);
    await page.clock.install({ time: new Date('2026-12-28T10:00:00Z') });
    const html = require('node:child_process').execFileSync(
      'python3',
      [
        '-B',
        '-c',
        "from scripts.configure_chain import configure;print(configure(open('docs/index.html').read(),'" +
          feed +
          "'))",
      ],
      { encoding: 'utf8' },
    );
    let reads = 0,
      payload = chain('09:50:00');
    await page.route('**/*', (route) => {
      const request = route.request(),
        url = request.url();
      if (url === feed) {
        reads++;
        assert.equal(request.method(), 'GET');
        assert.equal(request.headers().authorization, undefined);
        return route.fulfill({
          body: payload,
          headers: { 'Access-Control-Allow-Origin': base.slice(0, -1) },
        });
      }
      if (!url.startsWith(base)) return route.abort();
      if (url === base) return route.fulfill({ contentType: 'text/html', body: html });
      const file = new URL(url).pathname.slice(1);
      assert.match(file, /^[a-z]+\.(js|css|svg|json)$/);
      return route.fulfill({ path: 'docs/' + file });
    });
    await page.goto(base + '#options');
    const status = (s) => page.locator('#file-status').filter({ hasText: s }).waitFor();
    await status('09:50:00');
    await page.selectOption('#expiry', { index: 1 });
    await page.fill('#strike-input', '7000');
    payload = chain('09:55:00', 13);
    await page.clock.runFor(900001);
    await status('09:55:00');
    assert.match(await page.locator('#quotes-body').innerText(), /13\.00/);
    assert.equal(await page.inputValue('#strike-input'), '7000');
    payload = chain('09:49:00');
    await page.clock.runFor(900001);
    await status('保留前次');
    assert.match(await page.locator('#quotes-body').innerText(), /13\.00/);
    await page.evaluate((text) => {
      window.localText = text;
      window.showOpenFilePicker = async () => [
        { getFile: async () => new File([window.localText], 'SPX.json') },
      ];
    }, chain('09:56:00'));
    await page.click('#watch');
    await status('09:56:00');
    await page.evaluate((s) => (window.localText = s), chain('09:57:00'));
    await page.clock.runFor(60001);
    await status('09:57:00');
    const local = (data) =>
      page.locator('#contracts').setInputFiles({
        name: 'quotes.json',
        mimeType: 'application/json',
        buffer: Buffer.from(JSON.stringify(data)),
      });
    const eod = JSON.parse(chain('09:58:00'));
    eod.source = 'theta-eod';
    eod.data.options.push({ option: 'SPX270115C07050000', bid: null, ask: null });
    await local(eod);
    await status('ThetaData 日終');
    await status('3 / 4');
    await status('未核對全市場清單');
    assert.doesNotMatch(await page.locator('#chain-view').innerText(), /Gamma/);
    const live = { ...eod, source: 'theta-snapshot', verified: true };
    for (const item of live.data.options) item.quoted_at = live.timestamp;
    await local(live);
    await status('已核對同日報價清單');
    assert.match(await page.locator('#quotes-body').innerText(), /09:58:00/);
    const occ = {
      source: 'occ-series',
      timestamp: live.timestamp,
      data: {
        symbol: 'SPX',
        options: live.data.options.map(({ option }) => ({ option, open_interest: 23 })),
      },
    };
    await local(occ);
    await status('僅未平倉量');
    assert.doesNotMatch(await page.locator('#chain-view').innerText(), /Bid|Ask/);
    occ.data.options[0].bid = 1;
    await local(occ);
    await status('無法讀取');
    if (process.argv[3]) {
      const data = JSON.parse(require('node:fs').readFileSync(process.argv[3], 'utf8'));
      await page.clock.setSystemTime(new Date(data.timestamp));
      await page.locator('#contracts').setInputFiles(process.argv[3]);
      await status('OCC 清單');
      console.log(await page.locator('#file-status').innerText());
      assert.ok((await page.locator('#expiry option').count()) > 2);
    }
    if (process.argv[4]) {
      const data = JSON.parse(require('node:fs').readFileSync(process.argv[4], 'utf8'));
      await page.clock.setSystemTime(new Date(data.received_at));
      await page.locator('#contracts').setInputFiles(process.argv[4]);
      await status('dxFeed 延遲測試');
      await status('有效雙向報價 ' + data.coverage.valid.toLocaleString('en-US'));
      console.log(await page.locator('#file-status').innerText());
      assert.match(await page.locator('#chain-view').innerText(), /買價 UTC/);
    }
    if (process.argv[2]) {
      await page.locator('#contracts').setInputFiles(process.argv[2]);
      await status('歷史檢視');
      console.log(await page.locator('#file-status').innerText());
      assert.equal(await page.locator('#expiry option').count(), 49);
    }
    await page.click('#clear-chain');
    await page.clock.runFor(900001);
    assert.equal(await page.locator('#quotes-body').count(), 0);
    assert.equal(reads, 3);
    assert.deepEqual(errors, []);
    console.log('SPX JSON, refresh, timestamp regression, file tracking, stop OK');
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
