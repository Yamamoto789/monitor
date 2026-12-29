// Optional Playwright test. The browser uses an isolated profile, with all requests intercepted.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const flow = require('./flow_fixture.cjs');

function get(url) {
  if (url.includes('/options/spx-estimate'))
    return {
      symbol: 'SPX',
      kind: 'MODEL_ESTIMATE',
      quote_chain: false,
      estimated_gex_usd_per_pct: 450000000,
      oi_coverage: 0.81,
      series_used: 99,
      series_total: 110,
      surface_as_of: '2026-12-24T18:15:00+00:00',
      oi_received_at: '2026-12-24T18:28:00+00:00',
      nearest_included_expiry: '2026-12-28',
      expirations: ['2026-12-28'],
      expiration: '2026-12-28',
      spot: 7000,
      series: [
        {
          root: 'SPXW',
          strike: 7000,
          call_oi: 280,
          put_oi: 200,
          estimated_iv: 0.14,
          estimated_gamma: 0.001,
          estimated_gex_usd_per_pct: 24000,
        },
        {
          root: 'SPXW',
          strike: 7100,
          call_oi: 200,
          put_oi: 210,
          estimated_iv: null,
          estimated_gamma: null,
          estimated_gex_usd_per_pct: null,
        },
      ],
    };
  if (url.includes('/options/spx-csv'))
    return {
      symbol: 'SPX',
      timestamp: '2026-12-24T18:15:00Z',
      exposure: { total_gex_usd_per_pct: 240000 },
      provenance: {
        source_metadata: { transport: 'manual_csv', contracts_kept: 500, contracts_received: 700 },
      },
    };
  if (url.includes('/options/occ'))
    return {
      symbol: 'SPX',
      oi: {
        excluded_expirations_through: '2026-12-24',
        received_at: '2026-12-28T00:00:00Z',
        call_oi: 123,
        put_oi: 456,
        top_calls: [[7000, 112]],
        top_puts: [[7500, 200]],
      },
      volume: {
        session: '2026-12-24',
        account_quantities: {
          C: { call: 45, put: 57 },
          F: { call: 34, put: 45 },
          M: { call: 80, put: 102 },
        },
      },
    };
  if (url.includes('mechanical-flow')) return { ...flow, as_of: '2026-12-24' };
  if (url.includes('macro-liquidity')) return { score: 60, status: 'PARTIAL' };
  if (url.includes('market-structure')) {
    const participant = url.includes('KR_EQUITY') ? 'KR fixture' : 'US fixture';
    return {
      status: 'PARTIAL',
      data: { channels: [{ participant, channel_name: 'ETF', status: 'proxy', current_value: 42 }] },
    };
  }
  return { status: 'UNAVAILABLE' };
}

(async () => {
  const browser = await chromium.launch({
    channel: 'chrome',
    headless: true,
    args: ['--disable-background-networking', '--disable-sync', '--disable-default-apps', '--no-first-run'],
    chromiumSandbox: true,
  });
  try {
    const issues = [];
    for (const [width, lang] of [
      [1440, 'zh-Hant'],
      [390, 'zh-Hant'],
      [1440, 'en'],
      [390, 'en'],
    ]) {
      const page = await browser.newPage({ viewport: { width, height: 880 }, serviceWorkers: 'block' });
      page.setDefaultTimeout(4500);
      page.on('pageerror', (e) => issues.push(e.message));
      await page.route('**/*', (route) => {
        const url = new URL(route.request().url()),
          name = url.pathname;
        if (url.href === 'https://yamamoto789.github.io/monitor/market.json') {
          assert.equal(route.request().method(), 'GET');
          return route.fulfill({
            headers: { 'Access-Control-Allow-Origin': '*' },
            json: { seven: { rows: [['2026-12-23', 40.78, 48.44, 0, 81.15, 34.03, 57.14, 45.24, 16.53]] } },
          });
        }
        if (url.origin !== 'http://127.0.0.1:8788') return route.abort();
        if (name.startsWith('/api/')) return route.fulfill({ json: get(name + url.search) });
        if (name === '/monitor') return route.fulfill({ path: 'viz/monitor.html' });
        if (/^\/viz\/[a-z_]+\.(js|css)$/.test(name)) return route.fulfill({ path: name.slice(1) });
        return route.abort();
      });
      await page.goto('http://127.0.0.1:8788/monitor?lang=' + lang);
      await page.locator('.flow-score').first().waitFor();
      await page.locator('#shared-baseline summary').first().click();
      await page.locator('#shared-baseline tbody').first().waitFor();
      assert.match(await page.locator('#shared-baseline').first().innerText(), /40.78/);
      assert.equal(await page.locator('#shared-baseline tbody tr').count(), 8);
      await page.locator('#spx-estimate summary').click();
      assert.match(await page.locator('#spx-estimate').innerText(), /81%/);
      await page.locator('#spx-estimate tr[aria-current][data-strike="7000"]').waitFor();
      await page.locator('#spx-estimate input').fill('7100');
      assert.match(await page.locator('#spx-estimate tr[aria-current]').innerText(), /—/);
      await page
        .locator('#spx-file')
        .setInputFiles({ name: 'SPX.csv', mimeType: 'text/csv', buffer: Buffer.from('fixture') });
      await page
        .locator('#monitor-option-context')
        .getByText(/500 \/ 700/)
        .waitFor();
      assert.match(await page.locator('#monitor-option-context').innerText(), /2026-12-24T18:15:00Z/);
      await page.locator('#occ-load').click();
      await page.locator('#occ-context').getByText('OCC · SPX + SPXW').waitFor();
      assert.match(await page.locator('#occ-context').innerText(), /Call 123/);
      const buttons = page.locator('.momentum-select');
      await buttons.first().focus();
      await page.keyboard.press('Tab');
      await page.keyboard.press('Enter');
      assert.equal(await buttons.nth(1).getAttribute('aria-pressed'), 'true');
      assert.match(await page.locator('#momentum-leadership').innerText(), /AMD · Forward Options Detail/i);
      assert.match(await page.locator('.momentum-table thead').innerText(), /SPY/);
      assert.equal(await buttons.nth(1).evaluate((b) => b.matches(':focus-visible')), true);
      await page.keyboard.press('Shift+Tab');
      await page.keyboard.press('Space');
      assert.equal(await buttons.first().getAttribute('aria-pressed'), 'true');
      await page.evaluate(async () => (await import('/viz/monitor_controller.js')).renderLeverageRoot());
      assert.equal(await buttons.first().evaluate((b) => b.matches(':focus-visible')), true);
      await page.locator('#momentum-leadership summary').first().click();
      await page
        .locator('#momentum-leadership .formula-expression')
        .getByText(/Raw3M = P_t/)
        .waitFor();
      if (width === 390) {
        const area = page.locator('#momentum-leadership');
        await area.evaluate((el) => (el.style.zoom = '2'));
        for (const selector of ['.sub', 'td', '.principal-metrics strong', '.method-block p']) {
          const size = await area
            .locator(selector)
            .first()
            .evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
          assert.ok(size >= 14, selector + ' too small: ' + size);
        }
        assert.match(await area.innerText(), /2026-12-28/);
        assert.ok(await area.evaluate((el) => el.scrollWidth <= el.clientWidth + 1), 'zoom overflow');
        await area.evaluate((el) => (el.style.zoom = ''));
      }
      for (const key of ['US_EQUITY', 'KR_EQUITY', 'macro']) {
        const selector = key === 'macro' ? 'nav [data-tab=macro]' : '[data-leverage-market=' + key + ']';
        await page.locator(selector).first().click();
        const section = key === 'macro' ? '#macro' : '#leverage';
        await page.locator(section).waitFor();
        if (key !== 'macro')
          assert.equal(await page.locator(selector).first().getAttribute('aria-pressed'), 'true');
        await page.evaluate(() => document.fonts.ready);
        const pageWidth = await page.evaluate(() => document.documentElement.scrollWidth);
        assert.ok(pageWidth <= width + 1, `${lang} ${key} exceeds ${width}px at ${pageWidth}px`);
        if (key === 'macro') {
          assert.equal(parseFloat(await page.locator('#macro .flow-score').first().innerText()), 60);
        } else {
          await page
            .locator('#leverage table')
            .getByText(key === 'KR_EQUITY' ? 'KR fixture' : 'US fixture')
            .waitFor();
          if (key === 'KR_EQUITY') {
            const heading = await page.locator('.leverage-heading h2').innerText();
            assert.match(heading, lang === 'en' ? /Korean flows/ : /韓國資金流/);
          }
        }
      }
      if (width === 390) {
        await page.locator('#directory-toggle').click();
        assert.equal(await page.locator('#directory-toggle').getAttribute('aria-expanded'), 'true');
        await page.locator('#directory-close').click();
        assert.equal(await page.locator('#directory-toggle').getAttribute('aria-expanded'), 'false');
        await page.locator('#directory-toggle').click();
        await page.keyboard.press('Escape');
        assert.equal(await page.locator('#directory-toggle').getAttribute('aria-expanded'), 'false');
        assert.equal(await page.evaluate(() => document.activeElement.id), 'directory-toggle');
      }
      if (width === 1440) {
        await page.evaluate(() => {
          const grid = document.querySelector('#macro > .grid');
          grid.innerHTML =
            Array.from(
              { length: 13 },
              (_, i) => `<article style="height:160px"><h2>Section ${i + 1}</h2></article>`,
            ).join('') +
            '<article><h2>Section 13</h2></article><article hidden><h2>Hidden 13</h2></article><article style="display:none"><h2>CSS 13</h2></article>';
        });
        const search = page.locator('#directory-search');
        const entries = page.locator('[data-directory-target]');
        await search.fill('13');
        assert.equal(await entries.count(), 1);
        await entries.click();
        assert.equal(await entries.getAttribute('aria-current'), 'true');
        await page.locator('#directory-macro-13').waitFor();
        await search.fill('');
        assert.equal(await entries.count(), 12);
        assert.equal(await entries.last().textContent(), 'Section 12');
      }
      await page.close();
    }
    assert.deepEqual(issues, []);
    console.log('Layout, navigation and focus checks passed for 12 views.');
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
