// Build a private single-file report from the local history checkout. No network by default.
const fs: typeof import('node:fs') = require('node:fs');
const path: typeof import('node:path') = require('node:path');
const { createHash }: typeof import('node:crypto') = require('node:crypto');
const { execFileSync }: typeof import('node:child_process') = require('node:child_process');
const { tmpdir }: typeof import('node:os') = require('node:os');
const root = path.resolve(__dirname, '..'),
  runtime = path.join(root, 'runtime');
const records = path.join(runtime, 'monitor-history', 'records');
const journal = require('../docs/journal.js');
function read(p: string) {
  const s = fs.lstatSync(p);
  if (!s.isFile() || s.size > 96 * 1024 * 1024) throw Error('Expected a regular data file');
  return fs.readFileSync(p);
}
const asset = (name: string) => read(path.join(root, 'docs', name)).toString();
const hash = (data: string | Buffer) => createHash('sha256').update(data);
const repo = 'Yamamoto789/monitor-history';
function authorized() {
  const gh = (...args: string[]) =>
    execFileSync('gh', args, {
      encoding: 'utf8',
      maxBuffer: 145 * 1024 * 1024,
      timeout: 90000,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...process.env, GH_HOST: 'github.com' },
    }).trim();
  if (gh('api', 'user', '--jq', '.login') !== 'Yamamoto789') throw Error('GitHub owner not verified');
  const target = JSON.parse(gh('api', 'repos/' + repo));
  if (target.full_name !== repo || !target.private || !target.permissions?.pull || target.id !== 1515402226)
    throw Error('Wrong private repository');
  return gh;
}
function synchronize(gh = authorized()) {
  const api = (route: string) => JSON.parse(gh('api', 'repos/' + repo + '/' + route));
  const revision = api('commits/main').sha;
  if (!/^[a-f0-9]{40}$/.test(revision)) throw Error('Invalid history head');
  const entries = api('contents/records?ref=' + revision);
  if (!Array.isArray(entries) || entries.length >= 1000) throw Error('Incomplete directory');
  const files: Record<string, string> = {};
  let total = 0;
  for (const { name, sha, type, size } of entries) {
    if (!/^(?:\d{4}-(?:0[1-9]|1[012])\.jsonl|status\.json|model-study\.json)$/.test(name)) continue;
    if (
      type !== 'file' ||
      !Number.isSafeInteger(size) ||
      size < 1 ||
      !/^[a-f0-9]{40}$/.test(sha) ||
      (total += size) > 96 * 1024 * 1024 ||
      name in files
    )
      throw Error('Invalid records');
    const blob = api('git/blobs/' + sha);
    const bytes = Buffer.from(blob.content, 'base64');
    if (
      blob.encoding !== 'base64' ||
      bytes.length !== size ||
      createHash('sha1')
        .update('blob ' + size + String.fromCharCode(0))
        .update(bytes)
        .digest('hex') !== sha
    )
      throw Error('Invalid history blob');
    files[name] = bytes.toString('utf8');
  }
  const book = journal.read(files);
  if (
    !files['status.json'] ||
    !files['model-study.json'] ||
    !book.frames.length ||
    book.status.spx?.result?.observed !== book.frames.at(-1).observed ||
    book.status.evaluation?.result?.observed !== book.report.baselineEnd
  )
    throw Error('Incomplete snapshot');
  return { files, revision };
}
function fixture(row: { name: string; sha256: string }) {
  const gh = authorized();
  const tmp = fs.mkdtempSync(path.join(tmpdir(), 'monitor-research-'));
  try {
    gh(
      'release',
      'download',
      'replay-' + row.name.slice(0, 7),
      '--pattern',
      row.name,
      '--dir',
      tmp,
      '--repo',
      'github.com/' + repo,
    );
    const body = read(path.join(tmp, row.name));
    if (body.length > 32 * 1024 * 1024 || hash(body).digest('hex') !== row.sha256)
      throw Error('Replay digest mismatch');
    return { name: row.name, encoded: body.toString('base64') };
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}
function build() {
  const args = process.argv.slice(2);
  const sync = args.length === 1 && args[0] === '--sync';
  if (!fs.existsSync(runtime)) fs.mkdirSync(runtime, { mode: 0o700 });
  for (const p of sync ? [runtime] : [runtime, path.dirname(records), records])
    if (!fs.lstatSync(p).isDirectory()) throw Error('Invalid records directory');
  const { files, revision } = sync
    ? synchronize()
    : { files: {} as Record<string, string>, revision: undefined };
  if (!sync)
    for (const name of fs.readdirSync(records)) {
      if (/^(?:\d{4}-\d{2}\.jsonl|status\.json|model-study\.json)$/.test(name))
        files[name] = read(path.join(records, name)).toString();
    }
  const book = journal.read(files);
  if (!book.frames.length) throw Error('No SPX records');
  const replay = args[0] === '--fixture' && args.length === 2;
  if (args.length && !replay && !sync) throw Error('Use --fixture latest or --fixture NAME.json.gz');
  const selected =
    args[1] === 'latest'
      ? book.frames.at(-1)
      : book.frames.find((f: { fixture: { name: string } }) => f.fixture.name === args[1]);
  if (replay && !selected) throw Error('Unknown replay name');
  // Public requests use fixed paths only. No browser state, private names or tokens.
  const optional = (name: 'market.json' | 'series.json') => {
    if (!sync) return fs.existsSync(path.join(root, 'docs', name)) ? JSON.parse(asset(name)) : undefined;
    const data = execFileSync(
      'curl',
      ['-q', '-fsS', '--max-time', '25', 'https://yamamoto789.github.io/monitor/' + name],
      { encoding: 'utf8', maxBuffer: 16 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] },
    );
    const snapshot = JSON.parse(data);
    if (name === 'market.json' ? !journal.stamp(snapshot.checked) : !journal.day(snapshot.date))
      throw Error('Invalid public snapshot');
    return snapshot;
  };

  const output = path.join(runtime, sync ? 'research-latest.html' : 'research.html');
  const latest = book.frames.at(-1);
  const previous = book.frames
    .slice()
    .reverse()
    .find(
      (f: any) =>
        journal.eastern(f.metrics.time).slice(0, 10) < journal.eastern(latest.metrics.time).slice(0, 10),
    );
  let added = book.frames.length;
  if (sync && fs.existsSync(output)) {
    const old = JSON.parse(read(output).toString().split('id="seed">')[1].split('</script>')[0]);
    for (const [name, body] of Object.entries(old.files))
      if (name.endsWith('.jsonl') && !files[name]?.startsWith(String(body)))
        throw Error('Archive lost revisions');
    added -= journal.read(old.files).frames.length;
  }
  const fixtures = sync
    ? [latest, previous].filter(Boolean).map((f) => fixture(f.fixture))
    : replay
      ? [fixture(selected.fixture)]
      : [];
  const seed = JSON.stringify({
    revision,

    files,
    calendar: JSON.parse(asset('calendar.json')),
    market: optional('market.json'),
    directory: optional('series.json')?.date,
    fixtures,
  }).replaceAll('<', '\\u003c');
  const hashes: string[] = [];
  const scripts: string[] = [];
  const html = asset('research.html')
    .replace(/<script defer src="\.\/([\w.-]+)"><\/script>/g, (_, name: string) => {
      const body = asset(name).replace(/\r\n/g, '\n');
      if (/<\/script/i.test(body)) throw Error('Cannot inline script');
      hashes.push("'sha256-" + hash(body).digest('base64') + "'");
      scripts.push('<script>' + body + '</script>');
      return '';
    })
    .replace(
      /<link rel="stylesheet" href="\.\/([\w.-]+)">/g,
      (_, name: string) => '<style>' + asset(name) + '</style>',
    )
    .replace('<link rel="icon" href="./mark.svg">', '')
    .replace("connect-src 'self'", "connect-src 'none'")
    .replace("script-src 'self'", 'script-src ' + hashes.join(' '))
    .replaceAll('./index.html', 'https://yamamoto789.github.io/monitor/')
    .replace("img-src 'self'", 'img-src data:')
    .replace(
      'src="./mark.svg"',
      'src="data:image/svg+xml;base64,' + Buffer.from(asset('mark.svg')).toString('base64') + '"',
    )
    .replace('id="seed">{}</script>', () => 'id="seed">' + seed + '</script>' + scripts.join('\n'));
  const tmp = fs.mkdtempSync(path.join(runtime, '.research-'));

  try {
    fs.writeFileSync(path.join(tmp, 'report'), html, { flag: 'wx', mode: 0o600 });
    fs.renameSync(path.join(tmp, 'report'), output);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  const slots = journal.slots(book.frames, JSON.parse(asset('calendar.json')));
  console.log(
    '私人報告',
    output,
    '入庫截至',
    journal.eastern(Date.parse(latest.archived)),
    'ET',
    'SPX',
    book.frames.length,
    '新增',
    sync ? added : '—',
    '時段缺口',
    slots.reduce((n: number, s: any) => n + s.missing.length, 0),
  );
}
module.exports = { synchronize };
if (require.main === module)
  try {
    build();
  } catch {
    const prior = path.join(
      runtime,
      process.argv.includes('--sync') ? 'research-latest.html' : 'research.html',
    );
    try {
      const saved = JSON.parse(read(prior).toString().split('id="seed">')[1].split('</script>')[0]);
      console.error(
        '保留舊報告，入庫截至',
        journal.eastern(Date.parse(journal.read(saved.files).frames.at(-1).archived)),
        'ET',
      );
    } catch {
      console.error('無可核對的舊報告');
    }
    console.error(
      'Report was not updated. Verify local records, build assets and optional private replay access.',
    );
    process.exitCode = 1;
  }
