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
// Recalculate all seven shocks independently using Python daily math and the same partial session.
const [intraday, reference] = JSON.parse(
  execFileSync('python3', [
    '-B',
    '-c',
    `
import sys,json,math
from datetime import date,timedelta
sys.path.insert(0,'src')
from mechanical.pages_factors import intraday_inputs,CONFIG,calculate_cta,WEIGHTS,midrank_ratio
day=date(2026,12,24)
prices=[100+math.sin(i/11)+i/25 for i in range(252)]
vix=[10+i/25 for i in range(252)]
sales=[max(0,i-80)/1000 for i in range(252)]
funding=[(day+timedelta(days=i-252)).isoformat() for i in range(254)]
p=intraday_inputs(day,prices,vix,sales,5,funding,list(range(254)),30)
out=[]
for shock in range(-3,4):
    ratio=.99*(1+shock/100)
    cta=calculate_cta(prices+[prices[-1]*ratio],CONFIG["cta"])["sell_pressure_score"]
    sale=5*(1-ratio)
    etf=100*midrank_ratio(sale,sales) if sale>0 else 0
    vol=100*midrank_ratio(vix[-1]*.9,vix)
    forced=(vol+30+etf)/3
    base=sum(w*v for w,v in zip(WEIGHTS,[cta,etf,100,40,40,40,forced]))
    out.append([cta,etf,vol,base,base+.025*(100/3-forced)])
print(json.dumps([p,out]))
`,
  ]),
);
assert.equal(intraday.session, '2026-12-28');
const baseline = { rows: [['2026-12-24', ...Array(64).fill(40)]], intraday };
const dayId = Date.parse(intraday.session) / 86400000,
  prevDayId = Date.parse(intraday.anchor) / 86400000;
const indices = { Trade: {}, Summary: {} };
for (const eventSymbol of ['SPX', 'VIX']) {
  indices.Trade[eventSymbol] = { eventSymbol, dayId, time, price: eventSymbol === 'SPX' ? 99 : 9 };
  indices.Summary[eventSymbol] = {
    eventSymbol,
    dayId,
    prevDayId,
    prevDayClosePrice: eventSymbol === 'SPX' ? 100 : 10,
  };
}
const live = { ...summary, indices };
const licensed = risk.analyze({ ...input, licensed: true, indices }).summary;
assert.equal(risk.overlay(licensed, baseline, time + 30000).length, 7);
assert.equal(risk.overlay(licensed, baseline, time + 900000), null);
const aging = structuredClone(input);
for (const pair of aging.groups.get('2027-01-15 SPXW').values()) pair[11] -= 45000;
const agingSummary = risk.analyze({ ...aging, licensed: true, indices }).summary;
assert.equal(risk.expiresAt(agingSummary), time + 15000);
assert.equal(risk.overlay(agingSummary, baseline, time + 15000).length, 7);
assert.equal(risk.overlay(agingSummary, baseline, time + 15001), null);
assert.equal(risk.overlay(licensed, baseline, time + 60000).length, 7);
assert.equal(risk.overlay(licensed, baseline, time + 60001), null);
assert.equal(risk.overlay(live, baseline, time + 900000).length, 7);
indices.Trade.VIX.time -= 12000;
assert.equal(risk.expiresAt(licensed), time + 48000);
assert.equal(risk.overlay(licensed, baseline, time + 48001), null);
indices.Trade.VIX.time = time;
const sample = groups.get('2027-01-15 SPX').get(100);
sample[10] -= 60001;
assert.equal(risk.analyze({ ...input, licensed: true, indices }).summary.eligible, false);
assert.equal(risk.analyze(input).summary.eligible, true);
sample[10] = time;
const scores = risk.overlay(live, baseline, time);
assert.equal(scores.length, 7);
scores.forEach(({ cta, etf, vol, base, score }, i) =>
  [cta, etf, vol, base, score].forEach((x, j) => assert.ok(Math.abs(x - reference[i][j]) < 1e-8)),
);
assert.notEqual(scores[0].net, scores[3].net);
assert.equal(risk.overlay(summary, baseline, time), null);
assert.equal(risk.overlay(live, baseline, time + 1800001), null);
assert.equal(risk.overlay(live, { ...baseline, fallback: true }, time), null);
assert.equal(risk.overlay(live, { ...baseline, rows: [['2026-12-23']] }, time), null);
for (const field of [
  { dayId: dayId + 1 },
  { price: 0 },
  { price: NaN },
  { time: time - 60001 },
  { time: time + 1 },
  { extendedTradingHours: true },
]) {
  const trade = { ...indices.Trade, VIX: { ...indices.Trade.VIX, ...field } };
  assert.equal(risk.overlay({ ...live, indices: { ...indices, Trade: trade } }, baseline, time), null);
}
indices.Summary.SPX.prevDayId--;
assert.equal(risk.overlay(live, baseline, time), null);
const saved = { date: '2026-12-24', score: 40, forced: 40, weight: 0.1 };
assert.equal(risk.local(summary, saved, time), null);
const closing = Date.parse('2026-12-24T18:00Z');
assert.ok(risk.local({ ...summary, time: closing }, saved, closing));
assert.equal(risk.analyze({ ...input, priced: 11 }).summary.eligible, false);
groups.get('2027-01-15 SPX').get(100)[10] -= 900001;
assert.equal(risk.analyze(input).summary.eligible, false);
assert.equal(risk.analyze({ ...input, time: Date.parse('2028-01-01') }).summary.used, 0);
console.log(
  'Independent IV and finite-difference Gamma, GEX sign/scale, clocks, coverage and seven-factor scenarios OK',
);
const rates = [
  ['2026-12-24', 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13],
  ['2026-12-28', ...Array(11).fill(9)],
];
const curve = risk.rateCurve(rates, time);
assert.equal(curve.date, '2026-12-24');
assert.equal(curve.at(0.001), 0.03);
assert.equal(curve.at(1.5), 0.065);
assert.equal(curve.at(35), 0.13);
assert.equal(risk.rateCurve(rates, time + 86400000 * 10).date, null);
const smile = risk.smile(
  new Map([
    [99, [null, { iv: 0.3 }]],
    [101, [{ iv: 0.2 }, null]],
    [110, [{ iv: 0.18 }, null]],
  ]),
  100,
);
assert.equal(smile[1], null);
assert.ok(smile[2] > 0.24 && smile[2] < 0.26);
assert.equal(smile[3], null);
assert.equal(smile[4], 0.18);
const { jsonChain } = require('../docs/options.js');
const fixture = {
  source: 'licensed-spx-v1',
  timestamp: new Date(time).toISOString(),
  data: {
    symbol: 'SPX',
    options: [
      { option: 'SPX270115C07000000', bid: 2, ask: 3, open_interest: 5, bid_time: time, ask_time: time },
    ],
  },
  coverage: { requested: 1, received: 1, priced: 1, valid: 1 },
};
assert.equal(jsonChain(fixture).licensed, true);
assert.equal(jsonChain({ ...fixture, indices }).indices, indices);
assert.equal(jsonChain({ ...fixture, indices, source: 'dxfeed-demo' }).indices, undefined);
fixture.coverage.requested = 2;
assert.throws(() => jsonChain(fixture));
global.SpxRisk = risk;
const { inventory } = require('../docs/delayed.js');
const lines =
  'Series Search Results for SPX\nProductSymbol year Month Day Integer Dec C/P Call Put Position Limit\n' +
  ['SPX', 'SPXW'].map((root) => root + '\t2027\t1\t15\t7100\t125\tC P\t2\t3\t0').join('\n');
assert.equal(inventory(lines, time).get('.SPXW270115P7100.125').open_interest, 3);
assert.throws(() => inventory(lines.replace('SPXW', 'XSP'), time));
assert.throws(() => inventory(lines.replace('7100', '-100'), time));
console.log('Curve, OTM smile, licensed schema and OCC direct test parser OK');

const { directory } = require('../docs/delayed.js');
const c1Series = {};
for (let i = 1; i <= 30; i++) {
  const key = (i === 15 ? 'SPX' : 'SPXW') + '2701' + String(i).padStart(2, '0');
  c1Series[key] = Array.from({ length: 170 }, (_, j) => 7000125 + j * 5000);
}
const catalog = { date: '2026-12-28', count: 10200, series: c1Series };
const ref = Date.parse('2026-12-28T15:00Z');
assert.equal(directory(catalog, ref).get('.SPX270115C7000.125').option, 'SPX270115C07000125');
assert.throws(() => directory({ ...catalog, count: 10202 }, ref));
assert.throws(() => directory(catalog, ref + 7 * 86400000));
c1Series.SPX270115[1] = c1Series.SPX270115[0];
assert.throws(() => directory(catalog, ref));
console.log('C1 symbol conversion, size, age and duplicate checks OK');
