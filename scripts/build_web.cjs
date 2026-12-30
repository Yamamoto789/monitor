// Build the checked-in Pages assets, or compare them without changing docs/.
const { execFileSync } = require('node:child_process');
const { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');

const root = resolve(__dirname, '..');
const check = process.argv.includes('--check');
const rustOnly = process.argv.includes('--wasm-only');
const output = mkdtempSync(join(tmpdir(), 'monitor-web-'));

function publish(name, source) {
  const destination = join(root, 'docs', name);
  const built = readFileSync(source);
  if (check) {
    if (!built.equals(readFileSync(destination)))
      throw new Error('Outdated docs/' + name + '. Run npm run build.');
  } else {
    writeFileSync(destination, built);
  }
}

try {
  if (!rustOnly) {
    execFileSync(process.execPath, [require.resolve('typescript/bin/tsc'), '-p', 'tsconfig.json', '--outDir', output],
      { cwd: root, stdio: 'inherit' });
  }
  const crate = join(root, 'rust', 'pricing');
  const target = 'wasm32-unknown-unknown';
  execFileSync('cargo', ['build', '--locked', '--release', '--target', target, '--target-dir', 'target'],
    { cwd: crate, stdio: 'inherit' });
  publish('pricing.wasm', join(crate, 'target', target, 'release', 'spx_pricing.wasm'));
  const calendar = JSON.parse(readFileSync(join(root, 'config/market_holidays.json'), 'utf8')).US_EQUITY;
  writeFileSync(join(output, 'calendar.json'), JSON.stringify(calendar) + '\n');
  publish('calendar.json', join(output, 'calendar.json'));
  const scripts = readdirSync(output).filter((file) => file.endsWith('.js'));
  for (const file of scripts) publish(file, join(output, file));
  console.log(check ? 'Verified' : 'Built', scripts.length, 'scripts and pricing.wasm');
} finally {
  rmSync(output, { recursive: true, force: true });
}
