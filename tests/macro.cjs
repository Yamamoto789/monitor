// Render a synthetic snapshot through the real router and macro view without network or a DOM library.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const panel = { replaceChildren() {} };
const context = vm.createContext({
  location: { hash: '#macro' },
  window: { addEventListener() {} },
  openMarket() {},
  releaseChain: undefined,
  document: {
    querySelector: (name) => {
      if (name === '#panel') return panel;
      return ['#eyebrow', 'h1', '.badge'].includes(name) ? {} : null;
    },
    querySelectorAll: () => [],
    addEventListener() {},
  },
});
const source = fs.readFileSync(require.resolve('../docs/app.js'), 'utf8');
vm.runInContext(source, context);
for (const [assets, treasury, repo, expected] of [
  [6000, 3000, 1000, [100 / 3, 100, 50, 100 / 6]],
  [0, 0, 0, [0, 0, 0, 0]],
]) {
  const snapshot = { liquidity: { rows: [
    ['2026-12-02', 4000, 2000, 1000], ['2026-12-09', assets, treasury, repo],
  ] } };
  context.paintAnalysis(snapshot, () => '2026-12-09');
  const widths = [...panel.innerHTML.matchAll(/style="width:([^%]+)%"/g)].map((m) => Number(m[1]));
  assert.equal(widths.length, 4);
  expected.forEach((value, i) => assert.ok(Math.abs(value - widths[i]) < 1e-10));
}
console.log('Macro breakdown uses numeric amounts only and handles zero totals');
