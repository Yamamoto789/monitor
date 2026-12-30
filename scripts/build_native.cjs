// The browser WASM crate has its own target and release profile.
const { execFileSync } = require('node:child_process');
const { readdirSync, existsSync } = require('node:fs');
const { join, resolve } = require('node:path');
const rust = resolve(__dirname, '../rust');
const target = join(rust, 'monitor/target');
const crates = readdirSync(rust).filter(name => existsSync(join(rust, name, 'Cargo.toml')));
const mode = process.argv[2] || 'build';
const binaries = ['collector', 'models', 'macro', 'records', 'monitor'];
const run = (name, args) => execFileSync('cargo', args, {
  cwd: join(rust, name),
  stdio: 'inherit',
  env: { ...process.env, CARGO_TARGET_DIR: target, CARGO_PROFILE_DEV_DEBUG: '0', CARGO_PROFILE_TEST_DEBUG: '0' },
});
if (mode === 'build') {
  for (const name of binaries) run(name, ['build', '--locked', '--release']);
} else if (mode === 'test' || mode === 'lint') {
  for (const name of crates) {
    if (mode === 'lint') {
      run(name, ['fmt', '--check']);
      run(name, ['clippy', '--locked', '--all-targets', '--', '-D', 'warnings']);
    } else {
      run(name, ['test', '--locked']);
    }
  }
} else {
  throw new Error('Expected build, lint or test');
}
