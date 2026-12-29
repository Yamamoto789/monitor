// Exercise the actual renderers and controller without network or browser dependencies.
const assert = require('node:assert/strict');
async function testDashboard(macroFirst) {
  let momentum;
  let draws = 0;
  const context = {};
  const contextButton = { addEventListener: (_, handler) => (listeners.context = handler) };
  const listeners = {},
    pending = new Map(),
    requests = [];
  const toggle = {
    addEventListener: (_, handler) => (listeners.toggle = handler),
    getAttribute(key) {
      return this[key];
    },
    setAttribute(key, value) {
      this[key] = value;
    },
  };
  const leverage = {
    set innerHTML(value) {
      draws++;
      this.html = value;
      momentum = value.includes('id="momentum-leadership"')
        ? { innerHTML: '', querySelectorAll: () => [], querySelector: () => null }
        : null;
    },
    querySelector: () => null,
    querySelectorAll: (selector) =>
      selector.startsWith('[data-leverage-')
        ? [
            {
              dataset: { leverageMarket: 'US_EQUITY', leverageRange: '1y' },
              addEventListener: (_, listener) => (listeners[selector] = listener),
            },
          ]
        : [],
  };
  const macro = { innerHTML: '' };
  const warnings = {};
  let now = Date.parse('2026-12-28T15:30Z');
  Date.now = () => now;
  Object.defineProperty(globalThis, 'localStorage', { value: { getItem: () => null } });
  Object.assign(globalThis, {
    URLSearchParams,
    URL,
    location: { search: '' },
    console,
    requestAnimationFrame: () => {},
    window: { matchMedia: () => ({ addEventListener() {} }), addEventListener() {} },
    document: {
      addEventListener: (type, handler) => (listeners[`document:${type}`] = handler),
      documentElement: { dataset: { app: 'monitor' }, removeAttribute() {} },
      querySelectorAll: () => [],
      querySelector: () => null,
      getElementById: (id) =>
        ({
          leverage,
          'feed-warnings': warnings,
          macro,
          'directory-toggle': toggle,
          'monitor-context-load': contextButton,
          'monitor-option-context': context,
          'momentum-leadership': momentum,
        })[id] || null,
    },
    fetch(url) {
      requests.push(url);
      return new Promise((resolve) =>
        pending.set(url, (data) =>
          resolve({
            ok: !!data,
            status: data ? 200 : 503,
            json: async () => data,
          }),
        ),
      );
    },
  });
  const { loadMacroSections, loadMechanicalFlow, loadMomentumOptions } =
    await import('../viz/monitor_controller.js');
  const { renderMechanicalFlow } = await import('../viz/mechanical.js');
  assert.equal(typeof listeners['document:toggle'], 'function');
  await import('../viz/app_boot.js');
  const { renderOCC } = await import('../viz/occ.js');
  const report = renderOCC({
    symbol: 'SPX',
    errors: { oi: '<failed>' },
    oi: {
      archived: true,
      received_at: '2026-12-28T00:00:00Z',
      top_calls: [],
      top_puts: [],
      call_oi: 111,
      put_oi: 222,
    },
  });
  assert.match(report, /本機快照/);
  assert.match(report, /&lt;failed&gt;/);
  assert.throws(() => renderOCC({ symbol: 'SPY' }));
  listeners.toggle();
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
  listeners.toggle();
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');
  assert.match(contextButton.textContent, /SPX/);
  assert(!requests.some((url) => url.includes('intelligence')));
  const { signedNumber, num, pct } = await import('../viz/elements.js');
  const { flowRiskState, flowUsd, flowPctLabel } = await import('../viz/flow_metrics.js');
  for (const invalid of [null, undefined, '', '  ', NaN, Infinity, false, [], {}]) {
    for (const format of [signedNumber, num, pct, flowUsd, flowPctLabel])
      assert.equal(format(invalid), '—', format.name);
    assert.equal(flowRiskState(invalid), 'UNAVAILABLE');
  }
  assert.equal(signedNumber(0), '+0');
  assert.equal(pct('0'), '0.0%');
  const ready = loadMacroSections();
  assert.equal(loadMechanicalFlow(), loadMechanicalFlow());
  assert.equal(requests.filter((url) => url.includes('mechanical-flow')).length, 1);
  assert(!requests.some((url) => url.includes('forward-options')));
  const flow = require('./flow_fixture.cjs');
  const optionData = {
    exposure: {
      gex_scenario_curve: [{ scenario_pct: -2, dealer_gamma_risk: { amplification_risk_score: 95.7 } }],
    },
  };
  for (const data of [null, optionData]) {
    const html = renderMechanicalFlow(flow, null, data);
    assert.match(html, /· 51\.8<\/strong>/);
    assert.match(html, /· 72\.4<\/strong>/);
    assert.doesNotMatch(html, /· 13\.4<\/strong>/);
    if (data) assert.match(html, /95\.7/);
    else assert.match(html, /尚未載入期權鏈/);
  }
  const feeds = [
    ['mechanical-flow', flow],
    ['macro-liquidity', { score: 60, status: 'PARTIAL' }],
  ];
  for (const [name, data] of macroFirst ? feeds.reverse() : feeds) {
    pending.get(requests.find((url) => url.includes(name)))(data);
    await new Promise((resolve) => setImmediate(resolve));
  }
  // All other providers are still pending.
  assert.match(leverage.html, /flow-score [^>]+>51\.8/);
  assert.match(leverage.html, /連鎖放大風險/);
  assert.match(macro.innerHTML, /連鎖放大風險/);
  const beforeBatch = draws;
  for (const finish of pending.values()) finish(null);
  const results = await ready;
  for (const result of results) assert.equal(result.status, 'fulfilled', String(result.reason));
  assert.equal(draws - beforeBatch, 1);
  assert.match(momentum.innerHTML, /NVDA/);
  const { dashboard } = await import('../viz/state.js');
  const { renderMomentumRoot } = await import('../viz/momentum.js');
  dashboard.options = {
    symbol: 'SPX',
    options_intelligence: { momentum_cross_strategy: { agent_event: { event: 'SPX_ONLY' } } },
  };
  dashboard.momentumSelected = 'REMOVED';
  renderMomentumRoot();
  assert.equal(dashboard.momentumSelected, 'NVDA');
  assert.doesNotMatch(momentum.innerHTML, /SPX_ONLY/);
  assert.match(momentum.innerHTML, /aria-selected="true"/);
  dashboard.options = null;
  const loadContext = listeners.context();
  const contextUrl = requests.find((url) => url.includes('intelligence'));
  assert.match(contextUrl, /symbol=SPX/);
  pending.get(contextUrl)({ symbol: 'NDX' });
  await loadContext;
  assert.match(context.innerHTML, /非 SPX/);
  assert.equal(contextButton.disabled, false);
  assert.match(leverage.html, /flow-score [^>]+>51\.8/);
  listeners['[data-leverage-range]']();
  assert.match(momentum.innerHTML, /NVDA/);
  assert.match(renderMechanicalFlow({ stale_fallback: true }, null, null), /停用當前評分/);
  const button = {};
  const options = loadMomentumOptions({ currentTarget: button });
  pending.get(requests.find((url) => url.includes('forward-options')))({ symbols: {} });
  await options;
  assert.equal(button.disabled, false);
  const refreshed = [];
  globalThis.fetch = async (url) => {
    refreshed.push(url);
    if (url.includes('macro-liquidity') || url.includes('mechanical-flow')) throw Error('offline');
    return { ok: true, json: async () => ({ status: 'AVAILABLE' }) };
  };
  await listeners['document:monitor-tab']();
  assert.deepEqual(refreshed, []);
  now += 1800000;
  document.hidden = true;
  await listeners['document:visibilitychange']();
  assert.deepEqual(refreshed, []);
  document.hidden = false;
  await Promise.all([listeners['document:visibilitychange'](), listeners['document:monitor-tab']()]);
  for (const feed of ['macro-liquidity', 'mechanical-flow'])
    assert.equal(refreshed.filter((url) => url.includes(feed)).length, 1);
  assert.ok(!refreshed.some((url) => url.includes('forward-options')));
  assert.match(warnings.textContent, /2026-12-28T15:30:00/);
  assert.doesNotMatch(leverage.html, /flow-score [^>]+>51\.8/);
  assert.doesNotMatch(macro.innerHTML, /flow-score [^>]+>60/);
  refreshed.length = 0;
  now += 30000;
  await loadMacroSections();
  assert.equal(refreshed.length, 2);
  globalThis.fetch = () => Promise.reject('offline');
  await loadMomentumOptions({ currentTarget: button });
  assert.match(button.textContent, /offline/);
  assert.equal(button.disabled, false);
}

// Each simulated page starts with a fresh module graph and its own state.
if (process.argv[2]) {
  testDashboard(process.argv[2] === 'macro').catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
} else {
  for (const first of ['macro', 'mechanical']) {
    require('node:child_process').execFileSync(process.execPath, [__filename, first], { stdio: 'inherit' });
  }
  console.log('Monitor UI regression tests passed in both load orders.');
}
