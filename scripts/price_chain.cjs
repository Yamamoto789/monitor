const { jsonChain } = require('../docs/options.js');
const { analyze } = require('../docs/greeks.js');
const { snapshot, rates } = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const chain = jsonChain(snapshot);
if (!chain.dx || chain.count !== chain.priced) throw Error('Incomplete delayed chain');
const { summary } = analyze(chain, rates);
const { call, put } = summary.curves[3];
const curve = rates?.find((r) => r[0] === summary.rateDate);
process.stdout.write(JSON.stringify({ ...summary, curve, net: call - put, method: 'forward-v2' }));
