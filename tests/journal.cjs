const test = require('node:test');
const assert = require('node:assert/strict');
const j = require('../docs/journal.js');
const calendar = require('../config/market_holidays.json').US_EQUITY;
const frame = require('./synthetic_frame.cjs');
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
  assert.equal(j.evaluate(book, 5, calendar).outcomes.length, 0);
  const [result] = j.evaluate(book, 1, calendar).outcomes;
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
test('calendar anchors survive holidays and never jump over a missing session', () => {
  const daily = ['2026-12-24', '2026-12-28', '2026-12-30'].map((observed) => ({
    observed,
    metrics: { close: 100 },
  }));
  const forecasts = ['22', '23', '24', '28', '30'].map((d) => ({
    observed: '2026-12-' + d,
    archived: '2026-12-' + (d === '22' ? '23' : d) + 'T16:00Z',
  }));
  const { outcomes, reasons } = j.evaluate({ daily, forecasts }, 1, calendar);
  assert.deepEqual(
    outcomes.map((x) => [x.start, x.end]),
    [['2026-12-24', '2026-12-28']],
  );
  assert.match(reasons.get(forecasts[0]), /合併/);
  for (const i of [2, 3]) assert.match(reasons.get(forecasts[i]), /缺收盤 2026-12-29/);
  assert.match(reasons.get(forecasts[4]), /待結算至 2027-01-04/);
  assert.equal(j.evaluate({ daily, forecasts }, 1, { ...calendar, years_covered: [] }).outcomes.length, 0);
});
const { synchronize } = require('../scripts/research_report.cts');
const { createHash } = require('node:crypto');
const { validate, inspect } = require('../scripts/pages_guard.cts');
test('read-only synchronization pins a commit, verifies blob sizes and contents, rejects missing files', () => {
  const files = {
    '2026-12.jsonl': JSON.stringify(frame) + '\n',
    'status.json': JSON.stringify({
      spx: { result: { observed: frame.observed } },
      evaluation: { result: { observed: '2026-12-23' } },
    }),
    'model-study.json': '{"baselineEnd":"2026-12-23"}',
  };
  const entries = Object.entries(files).map(([name, value]) => {
    const size = Buffer.byteLength(value);
    return {
      name,
      size,
      type: 'file',
      sha: createHash('sha1')
        .update('blob ' + size + '\0' + value)
        .digest('hex'),
    };
  });
  const revision = 'b'.repeat(40);
  function fake(cmd, route) {
    assert.equal(cmd, 'api');
    if (route.endsWith('/commits/main')) return JSON.stringify({ sha: revision });
    if (route.endsWith('/contents/records?ref=' + revision)) return JSON.stringify(entries);
    const file = entries.find((x) => route.endsWith('/git/blobs/' + x.sha));
    return JSON.stringify({ content: Buffer.from(files[file.name]).toString('base64'), encoding: 'base64' });
  }
  assert.deepEqual(synchronize(fake), { files, revision });
  files['2026-12.jsonl'] = files['2026-12.jsonl'].replace('0.95', '0.91');
  assert.throws(() => synchronize(fake), /blob/);
  entries.shift();
  assert.throws(() => synchronize(fake), /snapshot/);
});
test('publication gate rejects extra files, credentials, journals and embedded reports', (t) => {
  const fs = require('fs'),
    path = require('path'),
    os = require('os');
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'public-gate-'));
  t.after(() => fs.rmSync(temp, { recursive: true, force: true }));
  fs.mkdirSync(path.join(temp, 'docs'));
  fs.writeFileSync(path.join(temp, 'docs', 'private.jsonl'), '{}');
  assert.throws(() => inspect(temp), /file list/);
  assert.throws(
    () =>
      validate(
        'research.html',
        Buffer.from('<script type="application/json" id="seed">{"files":{}}</script>'),
      ),
    /preload/,
  );
  for (const x of ['{"archived":"2026-12-24"}', 'ghp_' + 'a'.repeat(36)])
    assert.throws(() => validate('app.js', Buffer.from(x)), /private/);
});
test('regime and contribution study ignores later revisions and respects minimum sample', () => {
  const dates = Array.from({ length: 31 }, (_, i) => new Date(Date.UTC(2026, 11, i + 1)))
    .filter((d) => d.getUTCDay() % 6)
    .map((d) => d.toISOString().slice(0, 10))
    .filter((d) => !calendar.closed.includes(d));
  const daily = dates.map((observed, i) => ({
    observed,
    archived: observed + 'T21:00Z',
    metrics: { close: 100 + i, score: 80 },
  }));
  daily.push({ ...daily.at(-1), archived: '2027-01-03T20:00Z', metrics: { close: 50, score: 80 } });
  const r = { observed: dates.at(-1), archived: '2026-12-31T22:00Z', metrics: { base: 80, candidate: 75 } };
  const [x] = j.diagnostics({ daily }, [{ r, vol: 1, loss: 0 }], calendar);
  assert.equal(x.rising, true);
  assert.equal(x.factors, undefined);
  const sample = Array.from({ length: 20 }, (_, i) => [i, -i]);
  assert.equal(j.correlation(sample.slice(1)), undefined);
  assert.equal(j.correlation(sample), -1);
});
test('unavailable sync leaves previous offline report untouched', (t) => {
  const fs = require('fs'), path = require('path'), os = require('os');
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'research-retain-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  for (const dir of ['runtime', 'docs', 'scripts']) fs.mkdirSync(path.join(root, dir));
  for (const file of ['docs/journal.js', 'scripts/research_report.cts'])
    fs.copyFileSync(path.resolve(__dirname, '..', file), path.join(root, file));
  const prior = path.join(root, 'runtime', 'research-latest.html');
  const seed = { files: { '2026-12.jsonl': JSON.stringify(frame) } };
  const body = '<script id="seed">' + JSON.stringify(seed) + '</script>';
  fs.writeFileSync(prior, body);
  const result = require('node:child_process').spawnSync(process.execPath, ['scripts/research_report.cts', '--sync'], {
    cwd: root, encoding: 'utf8', env: { PATH: root },
  });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /保留舊報告/);
  assert.equal(fs.readFileSync(prior, 'utf8'), body);
});
