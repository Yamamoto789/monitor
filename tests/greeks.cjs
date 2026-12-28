// Compare Black-76 inversion with Python's independent BSM implementation using synthetic spot = D*F.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const risk = require('../docs/greeks.js');
const rows = JSON.parse(
  execFileSync('python3', [
    '-B',
    '-c',
    `
import sys,json,math
sys.path.insert(0,'src')
from data_sources.iv_inversion import bsm_price
def example(t,iv,f,k,side):
    d=math.exp(-0.045*t)
    price=lambda x:bsm_price(d*x,k,t,iv,0.045,side)
    h=0.05
    gamma=(price(f+h)-2*price(f)+price(f-h))/h**2
    return [price(f),f,k,t,d,1 if side=='call' else -1,iv,gamma]
print(json.dumps([example(t,iv,7400,k,s) for s in ('call','put') for t,iv,k in [(0.5,.25,7090),(1/365,.15,7400),(3,.20,8200),(.03,.32,7540)]]))
`,
  ]),
);
for (const [p, f, k, t, d, sign, iv, gamma] of rows) {
  const leg = risk.invert(p, f, k, t, d, sign);
  assert.ok(Math.abs(leg.iv - iv) < 0.00002);
  assert.ok(Math.abs(leg.gamma / gamma - 1) < 0.0001);
}
for (const p of [0, 1, 10001, NaN]) assert.equal(risk.invert(p, 100, 90, 0.2, 0.98, 1), null);
for (const [key, at] of [
  ['2026-12-24 SPXW', '2026-12-24T18:00Z'],
  ['2027-03-19 SPX', '2027-03-19T13:30Z'],
  ['2027-03-19 SPXW', '2027-03-19T20:00Z'],
])
  assert.equal(risk.settlement(key), Date.parse(at));
const time = Date.parse('2026-12-28T15:15Z');
const groups = new Map();
for (const key of ['2027-01-15 SPX', '2027-01-15 SPXW']) {
  const d = Math.exp((-0.045 * (risk.settlement(key) - time)) / 31536000000);
  const group = new Map();
  for (const k of [99, 100, 101]) {
    const call = 3 + (100 - k) * d;
    group.set(k, [call - 0.1, call + 0.1, 2, null, null, 2.9, 3.1, 1, null, null, time, time, time, time]);
  }
  groups.set(key, group);
}
const input = { groups, time, count: 12, priced: 12 };
const { summary, series } = risk.analyze(input);
assert.equal(summary.used, 12);
assert.equal(summary.coverage, 1);
assert.equal(summary.eligible, true);
assert.equal(series.get('2027-01-15 SPX').f, 100);
const legs = series.get('2027-01-15 SPX').strikes.get(100);
assert.equal(legs[0].gex, -2 * legs[1].gex);
assert.equal(legs[0].gex, legs[0].gamma * 100 ** 2 * 100 * 0.01 * 2);
const base = ['2026-12-24', ...Array(64).fill(40)];
const scores = risk.overlay(summary, base, time);
assert.equal(scores.length, 7);
assert.ok(Math.abs(scores[3].score - (40 + (100 / 3 - 40) * 0.025)) < 1e-6);
assert.equal(
  scores[3].score,
  risk.local(summary, { date: base[0], score: 40, forced: 40, weight: 0.1 }, time).score,
);
assert.notEqual(scores[0].net, scores[3].net);
assert.equal(risk.overlay(summary, base, time + 3600001), null);
assert.equal(risk.overlay(summary, ['2026-12-29', ...base.slice(1)], time), null);
assert.equal(risk.analyze({ ...input, priced: 11 }).summary.eligible, false);
groups.get('2027-01-15 SPX').get(100)[10] -= 900001;
assert.equal(risk.analyze(input).summary.eligible, false);
assert.equal(risk.analyze({ ...input, time: Date.parse('2028-01-01') }).summary.used, 0);
console.log(
  'Independent IV and finite-difference Gamma, GEX sign/scale, clocks, coverage and seven-factor scenarios OK',
);
