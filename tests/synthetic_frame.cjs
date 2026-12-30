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
module.exports = frame;
