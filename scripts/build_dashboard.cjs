// Build the local dashboard and browser extension scripts, or compare them without changing files.
const { existsSync, readFileSync, readdirSync, writeFileSync } = require('node:fs');
const { basename, join, resolve } = require('node:path');
const ts = require('typescript');

const root = resolve(__dirname, '..');
const check = process.argv.includes('--check');
const read = (path) => readFileSync(join(root, path), 'utf8');

// The projects share a target, so each library file is parsed only once.
const libraries = new Map();
function compile(config) {
  const messages = {
    getCanonicalFileName: (name) => name,
    getCurrentDirectory: () => root,
    getNewLine: () => '\n',
  };
  const report = (diagnostics) => {
    if (!diagnostics.length) return;
    console.error(ts.formatDiagnosticsWithColorAndContext(diagnostics, messages));
    throw new Error('TypeScript failed for ' + config);
  };
  const { fileNames, options, errors } = ts.getParsedCommandLineOfConfigFile(join(root, config), { noEmit: false }, {
    ...ts.sys,
    onUnRecoverableConfigFileDiagnostic: (diagnostic) => report([diagnostic]),
  });
  report(errors);
  const host = ts.createCompilerHost(options);
  const parse = host.getSourceFile;
  host.getSourceFile = (name, ...rest) => {
    if (!/^lib\..*d\.ts$/.test(basename(name))) return parse(name, ...rest);
    if (!libraries.has(name)) libraries.set(name, parse(name, ...rest));
    return libraries.get(name);
  };
  const scripts = new Map();
  const program = ts.createProgram(fileNames, options, host);
  report(ts.getPreEmitDiagnostics(program));
  report(program.emit(undefined, (name, text) => scripts.set(basename(name), text.replace(/[ \t]+$/gm, ''))).diagnostics);
  return scripts;
}

// The test page keeps its script inline, so it needs no additional asset route.
function inlinePage(path, script) {
  const parts = read(path).split(/(<script>\n)[\s\S]*?(\n *<\/script>)/);
  if (parts.length !== 4) throw new Error('Expected one inline script in ' + path);
  if (/<\/script|<!--/i.test(script)) throw new Error('Unsafe inline script for ' + path);
  return parts[0] + parts[1] + script.trimEnd() + parts[2] + parts[3];
}

function build() {
  const modules = compile('dashboard/viz/tsconfig.json');
  const stray = readdirSync(join(root, 'viz')).filter((file) => file.endsWith('.js') && !modules.has(file));
  if (stray.length) throw new Error('No TypeScript source for viz/' + stray.join(', viz/'));

  const assets = new Map([...modules].map(([file, text]) => ['viz/' + file, text]));
  for (const config of ['tsconfig.json', 'tsconfig.worker.json'])
    for (const [file, text] of compile('dashboard/extension/' + config)) assets.set('extension/occ/' + file, text);
  const page = compile('dashboard/spx-test/tsconfig.json').get('page.js');
  assets.set('viz/spx_test.html', inlinePage('viz/spx_test.html', page));

  const outdated = [...assets].filter(([path, text]) => !existsSync(join(root, path)) || read(path) !== text);
  if (check && outdated.length) {
    const names = outdated.map(([path]) => path).join(', ');
    throw new Error('Outdated ' + names + '. Run node scripts/build_dashboard.cjs.');
  }
  for (const [path, text] of outdated) writeFileSync(join(root, path), text);
  console.log(check ? 'Verified' : 'Built', assets.size, 'dashboard and extension assets');
}

try {
  build();
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
