const $ = (selector: string) => document.querySelector(selector);
const fmt = (value: number, digits: number) =>
  value.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
connectChain(async () => {
  // Only download the public model. No quotes or derived results leave the browser.
  const base = fetch('https://yamamoto789.github.io/monitor/market.json', {
    credentials: 'omit',
    referrerPolicy: 'no-referrer',
    cache: 'no-store',
    signal: AbortSignal.timeout(10000),
  })
    .then((r) => r.json() as Promise<MarketSnapshot>)
    .then((snapshot) => {
      riskBaseline = snapshot.seven;
      riskRates = snapshot.rates?.curves;
      paintRisk();
    })
    .catch(() => {
      riskBaseline = null;
      paintRisk();
    });
  const response = await fetch('/api/options/spx-test', {
    method: 'POST',
    headers: { 'X-Monitor-Test': 'SPX' },
    cache: 'no-store',
    redirect: 'error',
    signal: AbortSignal.timeout(180000),
  });
  if (!response.ok) throw Error();
  await base;
  return response.blob();
});
