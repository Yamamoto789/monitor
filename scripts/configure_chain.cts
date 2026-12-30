// Run with Node's native TypeScript support. No provider calls or public-page credentials.
const fs: typeof import('node:fs') = require('node:fs');
const { join, resolve }: typeof import('node:path') = require('node:path');
const { execFileSync }: typeof import('node:child_process') = require('node:child_process');

const members = ['manifest.json', 'worker.js', 'bridge.js'] as const;
const feedPath = /^https:\/\/((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})\/[A-Za-z0-9_./-]+\.(?:json|csv)$/;

function configure(html: string, url: string, seconds = ''): string {
  if (!url) return html;
  const match = feedPath.exec(url);
  if (!match || match[0] !== url || match[1].length > 253 || new URL(url).href !== url)
    throw Error('Expected a public HTTPS .json or .csv path without credentials or query');
  const interval = seconds || '900';
  if (!/^[0-9]{1,3}$/.test(interval) || Number(interval) < 5 || Number(interval) > 900)
    throw Error('Expected SPX_PUBLIC_FEED_SECONDS between 5 and 900');

  const policy = /connect-src 'self'(?: https:\/\/demo\.dxfeed\.com)?;/;
  if (!policy.test(html) || html.split('connect-src ').length !== 2 ||
      html.split('</head>').length !== 2 || html.includes('spx-public-feed'))
    throw Error('Unexpected template');
  return html
    .replace(policy, (current) => current.slice(0, -1) + ' https://' + match[1] + ';')
    .replace('</head>', `<meta name="spx-public-feed" content="${url}" data-seconds="${Number(interval)}">\n  </head>`);
}

function directory(...parts: string[]): string {
  const path = join(...parts);
  if (!fs.lstatSync(path).isDirectory()) throw Error('Expected a regular directory');
  return path;
}

function readFile(path: string): Buffer {
  if (!fs.lstatSync(path).isFile()) throw Error('Expected a regular file');
  const fd = fs.openSync(path, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
  try {
    if (!fs.fstatSync(fd).isFile()) throw Error('Expected a regular file');
    return fs.readFileSync(fd);
  } finally {
    fs.closeSync(fd);
  }
}

function publish(root: string, env?: NodeJS.ProcessEnv): void {
  directory(root);
  const docs = directory(root, 'docs');
  const extension = directory(directory(root, 'extension'), 'occ');
  const page = join(docs, 'index.html');
  const output = join(docs, 'occ-monitor.zip');
  const previous = fs.lstatSync(output, { throwIfNoEntry: false });
  if (previous && !previous.isFile()) throw Error('Expected a regular archive destination');

  // Validate all inputs before replacing either artifact. Stage a fresh ZIP so obsolete
  // entries cannot survive an update and zip never reads other files in the checkout.
  const html = env && readFile(page).toString('utf8');
  const rendered = env && html !== undefined
    ? configure(html, env.SPX_PUBLIC_FEED_URL ?? '', env.SPX_PUBLIC_FEED_SECONDS)
    : undefined;
  const updatePage = rendered !== undefined && rendered !== html;
  const stage = fs.mkdtempSync(join(docs, '.chain-'));
  try {
    for (const name of members) {
      const copy = join(stage, name);
      fs.writeFileSync(copy, readFile(join(extension, name)), { flag: 'wx' });
      fs.chmodSync(copy, 0o644);
      fs.utimesSync(copy, 946684800, 946684800);
    }
    if (updatePage)
      fs.writeFileSync(join(stage, 'index.html'), rendered, { flag: 'wx' });
    execFileSync('zip', ['-q', '-X', 'occ-monitor.zip', ...members], {
      cwd: stage, env: { PATH: process.env.PATH, TZ: 'UTC' }, stdio: 'pipe',
    });
    fs.renameSync(join(stage, 'occ-monitor.zip'), output);
    if (updatePage) fs.renameSync(join(stage, 'index.html'), page);
  } finally {
    fs.rmSync(stage, { recursive: true, force: true });
  }
}

function packageExtension(root: string): void {
  publish(root);
}

if (require.main === module) {
  try {
    publish(resolve(__dirname, '..'), process.env);
  } catch (error) {
    // Never echo the supplied feed URL.
    console.error(error instanceof Error ? error.message : 'Failed to configure public feed');
    process.exitCode = 1;
  }
}

module.exports = { configure, package: packageExtension };
