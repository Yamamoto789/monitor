'use strict';
importScripts('./greeks.js?v=spx3', './delayed.js?v=spx3', './options.js?v=lab1');
async function loadPricing() {
    if (typeof WebAssembly === 'undefined')
        return;
    try {
        const response = await fetch('./pricing.wasm?v=2', {
            credentials: 'omit',
            redirect: 'error',
            signal: AbortSignal.timeout(2500),
        });
        if (!response.ok)
            return;
        const { instance } = await WebAssembly.instantiate(await response.arrayBuffer(), {
            pricing: { exp: Math.exp, log: Math.log },
        });
        const { memory, batch_input, batch_output, batch_capacity, price_batch_v2: price, } = instance.exports;
        if (!(memory instanceof WebAssembly.Memory) || typeof batch_input !== 'function' ||
            typeof batch_output !== 'function' || typeof batch_capacity !== 'function' ||
            typeof price !== 'function')
            return;
        const capacity = batch_capacity();
        if (!Number.isSafeInteger(capacity) || capacity !== 1024)
            return;
        const readAt = batch_input(), writeAt = batch_output();
        if (![readAt, writeAt].every((n) => Number.isSafeInteger(n) && n > 0 && n % 8 === 0))
            return;
        const input = new Float64Array(memory.buffer, readAt, capacity * 5);
        const output = new Float64Array(memory.buffer, writeAt, capacity * 18);
        if (input.byteOffset < output.byteOffset + output.byteLength &&
            output.byteOffset < input.byteOffset + input.byteLength)
            return;
        let active = true;
        const batch = {
            capacity,
            get active() { return active; },
            run(rows, f, t, discount) {
                const count = rows.length / 5;
                if (!active || !Number.isInteger(count) || count <= 0 || count > capacity)
                    return;
                try {
                    input.set(rows);
                    // Poison old values to catch an incomplete or incompatible module before aggregation.
                    output.fill(NaN, 0, count * 18);
                    if (price(count, f, t, discount) !== count || output.buffer !== memory.buffer)
                        throw Error('Invalid batch length');
                    for (let i = 0; i < count * 18; i++) {
                        if (!Number.isFinite(output[i]) || output[i] < 0)
                            throw Error('Invalid batch output');
                    }
                    return output.subarray(0, count * 18);
                }
                catch {
                    // Reprice this chunk and all subsequent chunks in TypeScript without refetching.
                    active = false;
                    return;
                }
            },
        };
        // Verify both rights and a rejected row before allowing a module to process quotes.
        const probe = batch.run(new Float64Array([101, 3, 12, 4, 7, 100, 0, 3, 0, 1]), 100, 0.1, 1);
        if (!probe || probe.subarray(18, 36).some((x) => x !== 0))
            return;
        for (const side of [0, 1]) {
            const reference = SpxRisk.priceLeg(3 + side, 100, 101, 0.1, 1, side ? -1 : 1, side ? 7 : 12);
            if (!reference || [reference.iv, reference.gamma, ...reference.amounts]
                .some((x, i) => probe[side * 9 + i] !== x))
                return;
        }
        return batch;
    }
    catch {
        // A missing asset, CSP restriction or unsupported runtime must not hide the chain.
        return;
    }
}
const cache = {};
const pricingReady = loadPricing();
self.onmessage = async ({ data }) => {
    try {
        const progress = (done, total) => self.postMessage({ progress: [done, total] });
        self.postMessage(await calculateChain(new AbortController().signal, progress, cache, data.rates, pricingReady));
    }
    catch (error) {
        self.postMessage({ error: error instanceof Error && error.message === 'C1' ? 'C1' : 'DX' });
    }
};
