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
function fixture(row: { name: string; sha256: string }) {
  const repo = 'Yamamoto789/monitor-history';
  const gh = (...args: string[]) =>
    execFileSync('gh', args, {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...process.env, GH_HOST: 'github.com' },
    }).trim();
  if (gh('api', 'user', '--jq', '.login') !== 'Yamamoto789') throw Error('GitHub owner not verified');
  const target = JSON.parse(gh('api', 'repos/' + repo));
  if (target.full_name !== repo || !target.private || !target.permissions?.pull || target.id !== 1515402226)
    throw Error('Wrong private repository');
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
    if (hash(body).digest('hex') !== row.sha256) throw Error('Replay digest mismatch');
    return { name: row.name, encoded: body.toString('base64') };
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}
function build() {
  for (const p of [runtime, path.dirname(records), records])
    if (!fs.lstatSync(p).isDirectory()) throw Error('Invalid records directory');
  const files: Record<string, string> = {};
  for (const name of fs.readdirSync(records)) {
    if (/^(?:\d{4}-\d{2}\.jsonl|status\.json|model-study\.json)$/.test(name))
      files[name] = read(path.join(records, name)).toString();
  }
  const book = journal.read(files);
  if (!book.frames.length) throw Error('No SPX records');
  const args = process.argv.slice(2);
  const replay = args[0] === '--fixture' && args.length === 2;
  if (args.length && !replay) throw Error('Use --fixture latest or --fixture NAME.json.gz');
  const selected =
    args[1] === 'latest'
      ? book.frames.at(-1)
      : book.frames.find((f: { fixture: { name: string } }) => f.fixture.name === args[1]);
  if (replay && !selected) throw Error('Unknown replay name');
  const optional = (name: string) =>
    fs.existsSync(path.join(root, 'docs', name)) ? JSON.parse(asset(name)) : undefined;
  const seed = JSON.stringify({
    files,
    calendar: JSON.parse(asset('calendar.json')),
    market: optional('market.json'),
    directory: optional('series.json')?.date,
    fixture: replay ? fixture(selected.fixture) : undefined,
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
  const output = path.join(runtime, 'research.html');
  try {
    fs.writeFileSync(path.join(tmp, 'report'), html, { flag: 'wx', mode: 0o600 });
    fs.renameSync(path.join(tmp, 'report'), output);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  console.log('Private report:', output, 'SPX frames:', book.frames.length);
}
try {
  build();
} catch {
  console.error(
    'Report was not updated. Verify local records, build assets and optional private replay access.',
  );
  process.exitCode = 1;
}
