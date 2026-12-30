// Inspect the final upload directory, including hidden entries and extension members.
const fs: typeof import('node:fs') = require('node:fs');
const { execFileSync }: typeof import('node:child_process') = require('node:child_process');
const { createHash }: typeof import('node:crypto') = require('node:crypto');
const path: typeof import('node:path') = require('node:path');
const names =
  '.nojekyll app.js calendar.json connections.css connections.js delayed.js focus.js greeks.js index.html journal.js mark.svg market.js options.js pricing.js pricing.wasm research.css research.html research.js style.css market.json series.json occ-monitor.zip'
    .split(' ')
    .sort();
function validate(name: string, body: Buffer) {
  const text = body.toString('utf8');
  if (
    name === 'research.html' &&
    (!text.includes('<script type="application/json" id="seed">{}</script>') ||
      text.split('id="seed"').length !== 2 ||
      text.includes('data:image/svg+xml;base64'))
  )
    throw Error('Unexpected research preload');
  if (
    /(?:github_pat_[\w]{32,}|gh[pousr]_[a-zA-Z0-9]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|Bearer\s+[\w.-]{22,}|"(?:api_key|access_token|refresh_token|client_secret|chain_gzip|archived)"\s*:|\d{4}-\d{2}-\d{2}-\d{6,16}\.json\.gz)/i.test(
      text,
    )
  )
    throw Error('Potential private content in ' + name);
}
function inspect(root: string) {
  const dir = path.join(root, 'docs');
  if (!fs.lstatSync(dir).isDirectory() || fs.readdirSync(dir).sort().join('\0') !== names.join('\0'))
    throw Error('Unexpected Pages file list');
  const manifest: Record<string, string> = {};
  for (const name of names) {
    const file = path.join(dir, name),
      stat = fs.lstatSync(file);
    if (!stat.isFile() || stat.nlink !== 1) throw Error('Expected ordinary public file');
    const bytes = fs.readFileSync(file);
    if (name === 'occ-monitor.zip') {
      const members = ['bridge.js', 'manifest.json', 'worker.js'];
      if (
        execFileSync('unzip', ['-Z1', file], { encoding: 'utf8' }).trim().split('\n').sort().join() !==
        members.join()
      )
        throw Error('Unexpected extension entries');
      for (const member of members) {
        const data = execFileSync('unzip', ['-p', file, member]);
        if (!data.equals(fs.readFileSync(path.join(root, 'extension', 'occ', member))))
          throw Error('Extension mismatch');
        validate(member, data);
      }
    } else validate(name, bytes);
    if (!name.startsWith('.')) manifest[name] = createHash('sha256').update(bytes).digest('hex');
  }
  for (const name of ['market', 'series'])
    execFileSync(
      path.join(root, 'rust/monitor/target/release/macro-monitor'),
      ['pages', 'validate-' + name, path.join(dir, name + '.json')],
      { stdio: 'pipe' },
    );
  return manifest;
}
async function live(manifest: Record<string, string>) {
  if (Object.keys(manifest).length !== names.length - 1) throw Error('Incomplete manifest');
  await Promise.all(
    names
      .filter((n) => n !== '.nojekyll')
      .map(async (name) => {
        const base = 'https://yamamoto789.github.io/monitor/';
        for (let i = 0; i < 6; i++) {
          try {
            const r = await fetch(
              base + (name === 'index.html' ? '' : name) + '?verify=' + manifest[name].slice(0, 12) + '-' + i,
              { redirect: 'error', signal: AbortSignal.timeout(15000) },
            );
            if (
              r.ok &&
              createHash('sha256')
                .update(new Uint8Array(await r.arrayBuffer()))
                .digest('hex') === manifest[name]
            )
              return;
          } catch {
            /* wait for the CDN */
          }
          if (i < 5) await new Promise((resolve) => setTimeout(resolve, 10000));
        }
        throw Error('Deployment check failed for ' + name);
      }),
  );
}
module.exports = { validate, inspect };
if (require.main === module) {
  if (process.argv.includes('--live'))
    live(JSON.parse(process.env.PAGES_MANIFEST!)).catch((e) => {
      console.error(e.message);
      process.exitCode = 1;
    });
  else {
    const manifest = inspect(path.resolve(__dirname, '..'));
    if (process.env.GITHUB_OUTPUT)
      fs.appendFileSync(process.env.GITHUB_OUTPUT, 'manifest=' + JSON.stringify(manifest) + '\n');
    console.log('Pages allowlist, empty seed, extension and public snapshots verified');
  }
}
