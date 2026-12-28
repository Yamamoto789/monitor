'use strict';

// Personal browser integration test. Never send file contents, open interest or user data.
const DelayedTest = (() => {
  function inventory(text, now) {
    const lines = text.trim().split(/\r?\n/);
    if (lines[0] !== 'Series Search Results for SPX') throw Error();
    const start = lines.findIndex((l) =>
      /^ProductSymbol\s+year\s+Month\s+Day\s+Integer\s+Dec\s+C\/P\s+Call\s+Put\b/.test(l),
    );
    if (start < 0) throw Error();
    const rows = new Map(),
      sides = new Set();
    for (const line of lines.slice(start + 1)) {
      const parts = line
        .split('\t')
        .map((s) => s.trim())
        .filter(Boolean);
      const [root, y, m, d, whole, frac, rights] = parts;
      if (!['SPX', 'SPXW'].includes(root)) continue;
      if (
        parts.length !== 10 ||
        !/^20\d{2}$/.test(y) ||
        !/^\d{3}$/.test(frac) ||
        !/^(C|P|C\s+P)$/.test(rights) ||
        ![m, d, whole, parts[7], parts[8]].every((s) => /^\d+$/.test(s))
      )
        throw Error();
      const date = [y, m.padStart(2, '0'), d.padStart(2, '0')].join('-');
      if (new Date(date).toISOString().slice(0, 10) !== date) throw Error();
      if (SpxRisk.settlement(date + ' SPXW') <= now) continue;
      const strike = Number(whole) * 1000 + Number(frac);
      if (!(strike > 0 && strike < 1e8)) throw Error();
      for (const side of rights.split(/\s+/)) {
        const prefix = root + date.replaceAll('-', '').slice(2) + side;
        const key = '.' + prefix + strike / 1000;
        const oi = Number(parts[side === 'C' ? 7 : 8]);
        if (rows.has(key) || !Number.isSafeInteger(oi)) throw Error();
        rows.set(key, { option: prefix + String(strike).padStart(8, '0'), open_interest: oi });
        sides.add(root + side);
      }
    }
    if (sides.size !== 4 || rows.size > 60000) throw Error();
    return rows;
  }

  async function quotes(names, signal) {
    const response = await fetch('https://demo.dxfeed.com/webservice/rest/events.json', {
      method: 'POST',
      body: new URLSearchParams({ events: 'Quote', symbols: names.join(','), timeout: '5' }),
      cache: 'no-store',
      credentials: 'omit',
      referrerPolicy: 'no-referrer',
      redirect: 'error',
      signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
    });
    if (!response.ok) throw Error();
    const payload = await response.json();
    if (!['OK', 'TIMED_OUT'].includes(payload.status) || !payload.Quote) throw Error();
    return payload.Quote;
  }

  async function request(file, signal, progress) {
    const now = Date.now();
    const day = (ms) => new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' }).format(ms);
    if (
      !file.size ||
      file.size > 12000000 ||
      day(file.lastModified) !== day(now) ||
      file.lastModified > now + 60000
    )
      throw Error('OCC_DATE');
    const rows = inventory(await file.text(), now);
    if (!rows.size) throw Error();
    const names = Array.from(rows.keys());
    let latest = 0,
      valid = 0;
    for (let i = 0; i < names.length; i += 4000) {
      const batch = names.slice(i, i + 4000);
      const events = await quotes(batch, signal);
      const missing = batch.filter((k) => !events[k]);
      if (missing.length) Object.assign(events, await quotes(missing, signal));
      for (const name of batch) {
        const e = events[name];
        if (
          e?.eventSymbol !== name ||
          !Number.isFinite(e.bidPrice) ||
          !Number.isFinite(e.askPrice) ||
          e.bidPrice < 0 ||
          e.askPrice <= 0 ||
          e.bidPrice > e.askPrice ||
          ![e.bidTime, e.askTime].every((t) => Number.isSafeInteger(t) && t > 0 && t <= Date.now() + 5000)
        )
          throw Error();
        if (e.bidPrice > 0) valid++;
        latest = Math.max(latest, e.bidTime, e.askTime);
        Object.assign(rows.get(name), {
          bid: e.bidPrice,
          ask: e.askPrice,
          bid_time: e.bidTime,
          ask_time: e.askTime,
        });
      }
      progress(i + batch.length, rows.size);
    }
    return new Blob([
      JSON.stringify({
        source: 'dxfeed-demo',
        timestamp: new Date(latest).toISOString(),
        coverage: { requested: rows.size, received: rows.size, priced: rows.size, valid },
        data: { symbol: 'SPX', options: [...rows.values()] },
      }),
    ]);
  }
  function fromExtension(signal) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => finish(), 25000);
      const abort = () => finish();
      function finish(event) {
        clearTimeout(timer);
        document.removeEventListener('monitor-occ-report', finish);
        signal.removeEventListener('abort', abort);
        const data = event?.detail;
        if (
          typeof data?.text !== 'string' ||
          !Number.isSafeInteger(data.received) ||
          Math.abs(Date.now() - data.received) > 30000
        )
          return reject(Error('OCC_READ'));
        resolve(new File([data.text], 'OCC.txt', { lastModified: data.received }));
      }
      document.addEventListener('monitor-occ-report', finish);
      signal.addEventListener('abort', abort, { once: true });
      document.dispatchEvent(new Event('monitor-occ-read'));
    });
  }
  return { inventory, request, fromExtension };
})();
if (typeof module !== 'undefined') module.exports = DelayedTest;
