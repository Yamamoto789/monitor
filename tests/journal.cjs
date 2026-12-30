const test = require('node:test');
const assert = require('node:assert/strict');
const j = require('../docs/journal.js');
const calendar = require('../config/market_holidays.json').US_EQUITY;
const time = '2026-12-24T15:49:00Z';
const frame = {
  series: 'spx',
  archived: '2026-12-24T16:04:00Z',
  observed: time,
  engine: '1'.repeat(40),
  fixture: { name: '2026-12-24-160400123456.json.gz', sha256: 'a'.repeat(64) },
  metrics: {
    net: 1,
    time: Date.parse(time),
    coverage: 0.95,
    count: 3,
    used: 2,
    eligible: true,
    surface: [],
    curves: Array.from({ length: 7 }, (_, i) => ({ shock: i - 3, call: 2 * i + 1, put: 6 })),
  },
};
const read = (...rows) => j.read({ '2026-12.jsonl': rows.map((r) => JSON.stringify(r)).join('\n') });
test('archive accepts genuine shape and rejects mismatched or unsafe rows', () => {
  assert.equal(read(frame).frames.length, 1);
  assert.throws(() => read(frame, frame));
  for (const change of [
    { time: 0 },
    { net: 0 },
    { coverage: 2 },
    { surface: [['<script>', 1, 2, 3, 4, 5, 6]] },
  ]) {
    assert.throws(() => read({ ...frame, metrics: { ...frame.metrics, ...change } }));
  }
  assert.throws(() => read({ ...frame, fixture: { ...frame.fixture, name: '../payload.json.gz' } }));
  assert.throws(() => j.read({ '2026-11.jsonl': JSON.stringify(frame) }));
});
test('Gamma zero interpolation reports multiple crossings and no extrapolation', () => {
  assert.deepEqual(j.flip(frame.metrics.curves), [-0.5]);
  assert.deepEqual(
    j.flip([
      { shock: 0, call: 1, put: 1 },
      { shock: 1, call: 0, put: 1 },
      { shock: 2, call: 1, put: 0 },
    ]),
    [0, 1.5],
  );
  assert.deepEqual(j.flip([{ shock: 1, call: 3, put: 1 }]), []);
});
test('slots handle early close, closed days, skipped intervals and final slot', () => {
  const frames = ['2026-12-24T17:48Z', '2026-12-24T17:58Z', '2026-12-28T14:48Z', '2026-12-28T15:17Z'].map(
    (archived) => ({ archived }),
  );
  assert.deepEqual(j.slots(frames, calendar), [
    { day: '2026-12-24', observed: 2, expected: 2, missing: [] },
    { day: '2026-12-28', observed: 2, expected: 3, missing: ['10:00'] },
  ]);
});
test('replay uses only revisions available by the selected frame', () => {
  const rows = ['2026-12-22', '2026-12-23', '2026-12-24'].map((archived) => ({
    archived,
    observed: '2026-12-21',
  }));
  assert.equal(j.asOf(rows, Date.parse('2026-12-23')), rows[1]);
  assert.equal(j.asOf(rows, 0), undefined);
});
test('prospective forecasts keep the first version and start after UTC ingestion', () => {
  const daily = [100, 110, 100, 90].map((close, i) => ({
    observed: '2026-12-' + (21 + i),
    metrics: { close },
  }));
  const forecast = {
    observed: '2026-12-21',
    archived: '2026-12-21T23:45:00-05:00',
    metrics: { base: 10, candidate: 12 },
  };
  const book = { daily, forecasts: [forecast, { ...forecast, metrics: { base: 89, candidate: 99 } }] };
  assert.equal(j.outcomes(book, 5).length, 0);
  const [result] = j.outcomes(book, 1);
  assert.equal(result.start, '2026-12-23');
  assert.equal(result.r, forecast);
  assert.ok(Math.abs(result.loss - 10) < 1e-9 && Math.abs(result.ret + 10) < 1e-9);
});
test('external EOD data stays separate and deduplicates by day and contract', () => {
  const row = {
    option_symbol: 'SPXW261231C06000000',
    date: '2026-12-30',
    underlying_symbol: 'SPX',
    open_interest: 12,
    gamma: 0.02,
  };
  const file = (...arr) => arr.map((r) => JSON.stringify(r)).join('\n');
  const put = { ...row, option_symbol: 'SPXW261231P06000000', open_interest: 7 };
  const [[date, { gamma, ...totals }]] = j.eod(file(row, put));
  assert.equal(date, '2026-12-30');
  assert.deepEqual(totals, { legs: 2, calls: 12, puts: 7, usable: 2 });
  assert.ok(Math.abs(gamma - 10) < 1e-10);
  assert.throws(() => j.eod(file(row, row)));
  assert.throws(() => j.eod(file({ ...row, underlying_symbol: 'BAD' })));
  assert.throws(() => j.eod(file({ ...row, date: '2027-01-01' })));
  assert.throws(() => j.eod(file({ ...row, open_interest: -1 })));
});
