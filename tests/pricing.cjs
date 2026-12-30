// Exercise the real classic worker loader, including the WebAssembly ABI and failure paths.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const risk = require('../docs/greeks.js');
const read = (name) => readFileSync(join(__dirname, '..', 'docs', name));
const bytes = read('pricing.wasm');

async function load(fetch, wasm = WebAssembly) {
  const context = vm.createContext({
    self: {}, SpxRisk: risk, AbortSignal, WebAssembly: wasm === null ? undefined : wasm, fetch,
    importScripts() {}, // The tests supply the actual compiled SpxRisk via CommonJS.
  });
  vm.runInContext(read('pricing.js').toString(), context);
  return vm.runInContext('pricingReady', context);
}

const ready = (wasm = WebAssembly) => load(async (url, init) => {
  assert.equal(url, './pricing.wasm?v=2');
  assert.equal(init.credentials, 'omit');
  assert.equal(init.redirect, 'error');
  return new Response(bytes);
}, wasm);

test('batch ABI accepts both rights, rejects invalid legs and never reuses prior results', async () => {
  const batch = await ready();
  assert.ok(batch?.active);
  assert.equal(batch.capacity, 1024);
  let solved = 0;
  for (const t of [0.00005, 1 / 365, 0.2, 1, 3]) {
    const discount = Math.exp(-0.045 * t);
    for (const k of [5000, 6950, 7000, 7100, 8300])
      for (const mid of [0.001, 3, 30, 100, 300, 0, 8000, NaN])
        for (const oi of [0, 31, 155000]) {
          const row = new Float64Array([k, mid, oi, mid, oi]);
          const actual = batch.run(row, 7000, t, discount);
          assert.equal(actual.length, 18);
          for (const [side, sign] of [[0, 1], [1, -1]]) {
            const leg = risk.priceLeg(mid, 7000, k, t, discount, sign, oi);
            if (leg) solved++;
            const want = leg ? [leg.iv, leg.gamma, ...leg.amounts] : Array(9).fill(0);
            assert.deepEqual([...actual.subarray(side * 9, side * 9 + 9)], want);
          }
        }
  }
  assert.ok(solved > 300);
  for (const size of [0, 4, 5 * (batch.capacity + 1)])
    assert.equal(batch.run(new Float64Array(size), 7000, 0.1, 1), undefined);
  const { instance } = await WebAssembly.instantiate(bytes, { pricing: { log: Math.log, exp: Math.exp } });
  const wasm = instance.exports;
  for (const count of [0, -1, batch.capacity + 1])
    assert.equal(wasm.price_batch_v2(count, 7000, 0.1, 1), 0);
});

function fixture() {
  const time = Date.parse('2026-12-28T15:15Z');
  const groups = new Map();
  for (const key of ['2027-01-15 SPX', '2027-01-15 SPXW']) {
    const group = new Map();
    for (let i = 0; i < 2063; i++) {
      const k = 6750 + i / 4;
      const c = 25 + Math.max(0, 7000 - k), p = 25 + Math.max(0, k - 7000);
      group.set(k, [c - 0.1, c + 0.1, 30, null, null, p - 0.1, p + 0.1, 25, null, null,
        time, time, time, time]);
    }
    group.get(7000)[0] = 0;
    group.get(6800)[11] -= 900001;
    group.get(7050)[7] = null;
    groups.set(key, group);
  }
  return { groups, time, count: 8252, priced: 8252 };
}

// Interpose on the actual module for deterministic faults between valid batches.
function instrument(intercept) {
  return {
    Memory: WebAssembly.Memory,
    async instantiate(binary, imports) {
      const { instance } = await WebAssembly.instantiate(binary, imports);
      const exports = instance.exports;
      return { instance: { exports: {
        ...exports, price_batch_v2: (...args) => intercept(exports, args),
      } } };
    },
  };
}

test('two roots, multiple full batches and a partial tail preserve exact curves and evidence', async () => {
  const counts = [];
  const batch = await ready(instrument((wasm, args) => {
    counts.push(args[0]);
    return wasm.price_batch_v2(...args);
  }));
  assert.ok(batch?.active);
  const input = fixture();
  const actual = risk.analyze(input, undefined, batch);
  assert.deepEqual(counts, [2, 1024, 1024, 15, 1024, 1024, 15]);
  assert.equal(actual.summary.used, 8246);
  assert.equal(actual.summary.eligible, true);
  assert.deepEqual(actual, risk.analyze(input));
  input.licensed = true;
  input.indices = {};
  assert.deepEqual(risk.analyze(input, undefined, batch), risk.analyze(input));
  assert.ok(batch.active);
});

test('a trap, short write, invalid value or memory change falls back once, without double counting', async () => {
  const input = fixture();
  const reference = risk.analyze(input);
  const faults = [
    () => { throw new WebAssembly.RuntimeError('test trap'); },
    (_, [count]) => count - 1,
    (_, [count]) => count, // no write, must not reuse prior results
    (wasm, args) => {
      const count = wasm.price_batch_v2(...args);
      new Float64Array(wasm.memory.buffer, wasm.batch_output())[5] = -1;
      return count;
    },
    (wasm, args) => {
      const count = wasm.price_batch_v2(...args);
      wasm.memory.grow(1);
      return count;
    },
  ];
  for (const fault of faults) {
    let calls = 0;
    const batch = await ready(instrument((wasm, args) => {
      if (++calls === 3) return fault(wasm, args);
      return wasm.price_batch_v2(...args);
    }));
    assert.ok(batch?.active);
    assert.deepEqual(risk.analyze(input, undefined, batch), reference);
    assert.equal(batch.active, false);
    assert.deepEqual(risk.analyze(input, undefined, batch), reference);
    assert.equal(calls, 3);
  }
});

test('missing, blocked, corrupt and incompatible modules use the TS fallback', async () => {
  const broken = [
    async () => new Response(null, { status: 404 }),
    async () => { throw Error('blocked'); },
    async () => new Response('bad binary'),
    async () => new Response(bytes.subarray(0, 8)), // valid, empty Wasm module
  ];
  for (const fetch of broken) assert.equal(await load(fetch), undefined);
  assert.equal(await load(() => {}, null), undefined);
  assert.equal(await ready(instrument((wasm, args) => {
    const count = wasm.price_batch_v2(...args);
    new Float64Array(wasm.memory.buffer, wasm.batch_output())[4] += 1;
    return count;
  })), undefined);
});
