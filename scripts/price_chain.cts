// Source for the standalone collector script. Regenerate with
// node_modules/.bin/tsc --module nodenext --target es2022 --strict --erasableSyntaxOnly scripts/price_chain.cts
// The browser modules own input validation, quote filters, rates and pricing.
// Keep the Node boundary limited to the fields used by the collector.
const { readFileSync }: typeof import('node:fs') = require('node:fs');

interface DelayedChain {
  dx?: boolean;
  count: number;
  priced: number;
}
interface Summary {
  rateDate: string | null;
  curves: Array<{ call: number; put: number }>;
}

const { jsonChain }: { jsonChain: (snapshot: unknown) => DelayedChain } = require('../docs/options.js');
const { analyze }: { analyze: (chain: DelayedChain, rates: unknown) => { summary: Summary } } =
  require('../docs/greeks.js');

function price(input: unknown) {
  if (!input || typeof input !== 'object' || !('snapshot' in input)) throw Error('Expected a chain snapshot');
  const chain = jsonChain(input.snapshot);
  if (!chain.dx || chain.count !== chain.priced) throw Error('Incomplete delayed chain');
  const rates = 'rates' in input ? input.rates : undefined;
  if (rates != null && !Array.isArray(rates)) throw Error('Expected rate rows');
  const { summary } = analyze(chain, rates);
  const { call, put } = summary.curves[3];
  const curve = rates?.find((row: unknown) => Array.isArray(row) && row[0] === summary.rateDate);
  return { ...summary, curve, net: call - put, method: 'forward-v2' };
}

function main(): void {
  try {
    process.stdout.write(JSON.stringify(price(JSON.parse(readFileSync(0, 'utf8')))));
  } catch (error) {
    // Malformed JSON can include raw input in the parser message. Keep it out of logs.
    console.error(error instanceof Error && error.message === 'Incomplete delayed chain'
      ? error.message : 'Invalid chain input');
    process.exitCode = 1;
  }
}

if (require.main === module) main();
module.exports = { main, price };
