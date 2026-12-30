// Offline CLI coverage. Run only the temporary copy of the publisher.
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const { test } = require('node:test');
const { configure, package: packageExtension } = require('../scripts/configure_chain.cts');
const { jsonChain } = require('../docs/options.js');
const { analyze } = require('../docs/greeks.js');
const script = (file) => join(__dirname, '..', 'scripts', file);
const template = "<head>connect-src 'self' https://demo.dxfeed.com;</head>";
const feed = 'https://quotes.example/feed/SPX.json';
const members = ['manifest.json', 'worker.js', 'bridge.js'];

test('only public feed paths and bounded integer refresh intervals can enter CSP', () => {
  assert.equal(configure(template, ''), template);
  assert.equal(configure(template, feed),
    `<head>connect-src 'self' https://demo.dxfeed.com https://quotes.example;` +
    `<meta name="spx-public-feed" content="${feed}" data-seconds="900">\n  </head>`);
  const legacy = "<head>connect-src 'self';</head>";
  assert.match(configure(legacy, 'https://x.example/a.csv', '005'), /data-seconds="5"/);
  assert.match(configure(legacy, feed, '900'), /data-seconds="900"/);
  for (const seconds of ['4', '901', '-1', '5.5', '5">', '5 ', '5\n', '1e2'])
    assert.throws(() => configure(template, feed, seconds));
  for (const url of [
    'http://x.example/a.csv', 'https://localhost/a.csv', 'https://x.example:443/a.csv',
    'https://user@example.org/feed.csv','https://x.example/../a.csv','https://x.example/a.zip',
    'https://-invalid.example/a.json','https://x.example/"><script>.csv',
    feed+'?key=synthetic',feed+'#section',feed+'\n',
  ]) assert.throws(() => configure(template, url));
  for (const html of ['', template + template, template + '</head>', configure(template, feed)])
    assert.throws(() => configure(html, feed));
});

function fixture(t) {
  const root = fs.mkdtempSync(join(tmpdir(), 'chain-publish-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const extension = join(root, 'extension', 'occ');
  const docs = join(root, 'docs');
  const page = join(docs, 'index.html');
  const archive = join(docs, 'occ-monitor.zip');
  const entry = join(root, 'scripts', 'configure_chain.cts');
  fs.mkdirSync(extension, { recursive: true });
  fs.mkdirSync(docs);
  fs.mkdirSync(join(root, 'scripts'));
  fs.copyFileSync(script('configure_chain.cts'), entry);
  fs.writeFileSync(page, template);
  for (const name of [...members, 'ignore.txt']) fs.writeFileSync(join(extension, name), 'fixture-' + name);
  execFileSync('zip', ['-q', archive, 'ignore.txt'], { cwd: extension, env: { PATH: process.env.PATH } });
  function run(url = feed, seconds = '5') {
    return spawnSync(process.execPath, [entry], {
      cwd: root, encoding: 'utf8', env: {
        PATH: process.env.PATH, ZIPOPT: '-h', SPX_PUBLIC_FEED_URL: url, SPX_PUBLIC_FEED_SECONDS: seconds,
      },
    });
  }
  return { root, extension, docs, page, archive, run };
}

test('fresh reproducible ZIP contains exactly three flat files and never stale archive entries', (t) => {
  const { root, extension, docs, page, archive, run } = fixture(t);
  const cli = run();
  assert.equal(cli.status, 0, cli.stderr);
  assert.equal(fs.readFileSync(page, 'utf8'), configure(template, feed, '5'));
  assert.deepEqual(execFileSync('unzip', ['-Z1', archive], { encoding: 'utf8' }).trim().split('\n'), members);
  for (const name of members) {
    assert.deepEqual(execFileSync('unzip', ['-p', archive, name]), fs.readFileSync(join(extension, name)));
  }
  const before = fs.readFileSync(archive);
  packageExtension(root);
  assert.deepEqual(fs.readFileSync(archive), before);
  assert.deepEqual(fs.readdirSync(docs).sort(), ['index.html', 'occ-monitor.zip']);
});

test('bad configuration leaves both artifacts untouched, without logging supplied data', (t) => {
  const { page, archive, run } = fixture(t);
  const before = fs.readFileSync(archive);
  for (const cli of [run(feed + '?key=synthetic'), run(feed, '901')]) {
    assert.notEqual(cli.status, 0);
    assert.doesNotMatch(cli.stderr, /synthetic|quotes\.example/);
    assert.deepEqual(fs.readFileSync(archive), before);
    assert.equal(fs.readFileSync(page, 'utf8'), template);
  }
  const empty = run('');
  assert.equal(empty.status, 0, empty.stderr);
  assert.equal(fs.readFileSync(page, 'utf8'), template);
});

test('publisher refuses symlinked inputs, parents, page and ZIP destinations', (t) => {
  const { root, extension, docs, page, archive, run } = fixture(t);
  const before = fs.readFileSync(archive);
  for (const path of [join(root, 'extension'), extension, ...members.map((n) => join(extension, n)), docs, page, archive]) {
    const target = path + '-target';
    fs.renameSync(path, target);
    fs.symlinkSync(target, path);
    const result = run();
    assert.notEqual(result.status, 0, path);
    assert.equal(fs.lstatSync(path).isSymbolicLink(), true);
    fs.unlinkSync(path);
    fs.renameSync(target, path);
    assert.deepEqual(fs.readFileSync(archive), before);
    assert.equal(fs.readFileSync(page, 'utf8'), template);
    assert.deepEqual(fs.readdirSync(docs).sort(), ['index.html', 'occ-monitor.zip']);
  }
});

test('standalone pricing artifact matches the typed source for collector installs', () => {
  const ts = require('typescript');
  const fileName = script('price_chain.cts');
  const built = ts.transpileModule(fs.readFileSync(fileName, 'utf8'), {
    fileName,
    compilerOptions: {
      module: ts.ModuleKind.NodeNext, target: ts.ScriptTarget.ES2022, strict: true,
      erasableSyntaxOnly: true, newLine: ts.NewLineKind.LineFeed,
    },
  });
  assert.equal(fs.readFileSync(script('price_chain.cjs'), 'utf8'), built.outputText);
});

function pricingInput() {
  const timestamp = '2026-12-28T15:15:00Z';
  const time = Date.parse(timestamp);
  const options = [];
  for (const root of ['SPX', 'SPXW']) {
    for (const strike of [99, 100, 101]) {
      for (const side of ['C', 'P']) {
        const mid = side === 'C' ? 3 + 100 - strike : 3;
        options.push({ option: root + '270115' + side + String(strike * 1000).padStart(8, '0'),
          bid: mid - 0.1, ask: mid + 0.1, open_interest: side === 'C' ? 2 : 1, bid_time: time, ask_time: time });
      }
    }
  }
  return {
    snapshot: { source: 'dxfeed-demo', timestamp, data: { symbol: 'SPX', options },
      coverage: { requested: 12, received: 12, priced: 12, valid: 12 } },
    rates: [['2026-12-24', ...Array(11).fill(4.5)], ['2026-12-28', ...Array(11).fill(9)]],
  };
}

function runPrice(name, input) {
  return spawnSync(process.execPath, [script(name)], {
    input: typeof input === 'string' ? input : JSON.stringify(input), encoding: 'utf8',
  });
}

test('legacy and typed pricing CLIs preserve exact browser summary and prior-day rate selection', () => {
  for (const useRates of [true, false]) {
    const request = pricingInput();
    if (!useRates) delete request.rates;
    const { summary } = analyze(jsonChain(request.snapshot), request.rates);
    assert.equal(summary.used, 12);
    assert.equal(summary.eligible, true);
    const { call, put } = summary.curves[3];
    const expected = JSON.stringify({ ...summary, curve: request.rates?.[0], net: call - put, method: 'forward-v2' });
    for (const file of ['price_chain.cjs', 'price_chain.cts']) {
      const cli = runPrice(file, request);
      assert.equal(cli.status, 0, cli.stderr);
      assert.equal(cli.stdout, expected);
    }
  }
});

test('malformed, non-delayed and incomplete snapshots produce no pricing output', () => {
  const incomplete = pricingInput();
  const { snapshot } = incomplete;
  snapshot.coverage.priced = snapshot.coverage.valid = 11;
  Object.assign(snapshot.data.options[0], { bid: null, ask: null, bid_time: null, ask_time: null });
  const unsupported = pricingInput();
  delete unsupported.snapshot.source;
  for (const input of ['synthetic-private-data', {}, incomplete, unsupported]) {
    const result = runPrice('price_chain.cjs', input);
    assert.notEqual(result.status, 0);
    assert.equal(result.stdout, '');
    assert.doesNotMatch(result.stderr, /synthetic-private-data/);
    if (input === incomplete) assert.match(result.stderr, /Incomplete delayed chain/);
  }
});
