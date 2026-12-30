'use strict';

// Types only. Provider fields stay unknown until directory(), inventory() or usable() accepts them.
declare namespace DelayedTest {
  type Untrusted<T> = { [K in keyof T]?: unknown };
  type Progress = (done: number, total: number) => void;

  interface Quote {
    eventSymbol: string;
    bidPrice: number;
    askPrice: number;
    bidTime: number;
    askTime: number;
  }
  interface Summary {
    eventSymbol: string;
    openInterest: number;
  }
  interface Payload {
    status?: unknown;
    Quote?: Record<string, Untrusted<Quote> | undefined>;
    Summary?: Record<string, Untrusted<Summary> | undefined>;
    Trade?: Record<string, Record<string, unknown> | undefined>;
  }

  interface Directory {
    date: string;
    count: number;
    series: Record<string, number[]>;
    occ?: Directory;
  }
  interface Contract {
    option: string;
    open_interest?: number | undefined;
    bid?: number;
    ask?: number;
    bid_time?: number;
    ask_time?: number;
  }
  type Rows = Map<string, Contract>;
  interface Cache {
    date?: string;
    day?: string;
    loaded?: number;
    fallbackKey?: string;
    oi?: Map<string, number | undefined>;
  }

  interface Snapshot {
    source: 'dxfeed-demo';
    directoryDate: string | undefined;
    c1Count?: number;
    timestamp: string;
    coverage: { requested: number; received: number; priced: number; valid: number };
    data: { symbol: 'SPX'; options: Contract[] };
  }
  interface Report {
    text: string;
    received: number;
  }
}

// Personal browser integration test. Never send file contents, open interest or user data.
const DelayedTest = (() => {
  type Untrusted<T> = DelayedTest.Untrusted<T>;

  const integer = (value: unknown): value is number => Number.isSafeInteger(value);
  const finite = (value: unknown): value is number => Number.isFinite(value);

  function inventory(text: string, now: number): DelayedTest.Rows {
    const lines = text.trim().split(/\r?\n/);
    if (lines[0] !== 'Series Search Results for SPX') throw Error();
    const start = lines.findIndex((l) =>
      /^ProductSymbol\s+year\s+Month\s+Day\s+Integer\s+Dec\s+C\/P\s+Call\s+Put\b/.test(l),
    );
    if (start < 0) throw Error();
    const rows: DelayedTest.Rows = new Map(),
      sides = new Set<string>();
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
        if (rows.has(key) || !integer(oi)) throw Error();
        rows.set(key, { option: prefix + String(strike).padStart(8, '0'), open_interest: oi });
        sides.add(root + side);
      }
    }
    if (sides.size !== 4 || rows.size > 60000) throw Error();
    return rows;
  }

  function nyDay(now: number): string {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone: 'America/New_York',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).formatToParts(now);
    return ['year', 'month', 'day'].map((k) => parts.find((p) => p.type === k)?.value).join('-');
  }

  function catalog(
    data: Untrusted<DelayedTest.Directory>,
    now: number,
  ): { date: string; rows: DelayedTest.Rows } {
    const { date, count, series } = data;
    if (typeof date !== 'string') throw Error('C1');
    const age = Date.parse(nyDay(now)) - Date.parse(date);
    if (
      !/^20\d\d-\d\d-\d\d$/.test(date) ||
      new Date(date).toISOString().slice(0, 10) !== date ||
      !(age >= 0 && age <= 6 * 86400000) ||
      !integer(count) ||
      count < 10000 ||
      count > 60000
    )
      throw Error('C1');
    const entries = Object.entries(series as Record<string, unknown>);
    const rows: DelayedTest.Rows = new Map(),
      roots = new Set<string>();
    let listed = 0;
    for (const [key, strikes] of entries) {
      if (!/^SPXW?\d{6}$/.test(key) || !Array.isArray(strikes) || !strikes.length) throw Error('C1');
      const root = key.slice(0, -6);
      const expiry = '20' + key.slice(-6, -4) + '-' + key.slice(-4, -2) + '-' + key.slice(-2);
      if (expiry < date || new Date(expiry).toISOString().slice(0, 10) !== expiry) throw Error('C1');
      const expired = SpxRisk.settlement(expiry + ' ' + root) <= now;
      let previous = 0;
      for (const strike of strikes as unknown[]) {
        if (!integer(strike) || strike <= previous || strike >= 1e8) throw Error('C1');
        previous = strike;
        listed += 2;
        if (expired) continue;
        roots.add(root);
        for (const side of ['C', 'P']) {
          rows.set('.' + key + side + strike / 1000, {
            option: key + side + String(strike).padStart(8, '0'),
          });
        }
      }
    }
    if (listed !== count || roots.size !== 2 || entries.length < 30) throw Error('C1');
    return { date, rows };
  }

  function directory(data: Untrusted<DelayedTest.Directory>, now: number): DelayedTest.Rows {
    return catalog(data, now).rows;
  }

  // Keep OI only for this connection. Any directory change requires another full Summary.
  async function automatic(
    signal: AbortSignal,
    progress: DelayedTest.Progress,
    cache?: DelayedTest.Cache,
  ): Promise<DelayedTest.Snapshot> {
    let listing: ReturnType<typeof catalog>;
    let occ: DelayedTest.Rows | undefined, fallbackKey: string | undefined;
    try {
      const response = await fetch('./series.json', {
        cache: 'no-cache',
        credentials: 'omit',
        redirect: 'error',
        signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
      });
      if (!response.ok || Number(response.headers.get('content-length')) > 1000000) throw Error();
      const data: Untrusted<DelayedTest.Directory> = await response.json();
      listing = catalog(data, Date.now());
      if (data.occ && listing.date === nyDay(Date.now())) {
        // The second list is fixed before any quotes arrive. Never infer a
        // tradable universe by removing individual symbols that fail to load.
        try {
          const scope = catalog(data.occ as Untrusted<DelayedTest.Directory>, Date.now());
          if (scope.date === listing.date && scope.rows.size < listing.rows.size &&
              scope.rows.size * 10 >= listing.rows.size * 9 &&
              [...scope.rows.keys()].every(name => listing.rows.has(name))) {
            occ = scope.rows;
            fallbackKey = JSON.stringify(data);
          }
        } catch {
          // An invalid optional list cannot authorize a smaller chain.
        }
      }
    } catch {
      throw Error('C1');
    }
    const { date } = listing;
    const now = Date.now();
    const loaded = cache?.loaded,
      oi = cache?.oi;
    const previous = cache?.fallbackKey && cache.fallbackKey === fallbackKey && occ ? occ : listing.rows;
    const reuse =
      cache?.date === date &&
      cache.day === nyDay(now) &&
      loaded !== undefined &&
      now >= loaded &&
      now - loaded < 900000 &&
      oi !== undefined &&
      oi.size === previous.size &&
      [...previous.keys()].every((name) => oi.has(name));
    const rows = reuse ? previous : listing.rows;
    if (reuse) {
      for (const [name, row] of rows) row.open_interest = oi.get(name);
    }
    const snapshot = await price(rows, signal, progress, date, !reuse, occ);
    const fallback = rows.size < listing.rows.size || snapshot.coverage.priced < listing.rows.size;
    if (fallback) {
      if (!occ || snapshot.coverage.priced !== occ.size || nyDay(Date.now()) !== date) throw Error('DX');
      snapshot.c1Count = listing.rows.size;
    }
    if (cache && !reuse && !signal.aborted) {
      cache.date = date;
      cache.day = nyDay(now);
      cache.loaded = now;
      cache.fallbackKey = fallback ? fallbackKey : undefined;
      const selected = fallback ? occ! : rows;
      cache.oi = new Map([...selected.keys()].map(name => [name, rows.get(name)!.open_interest]));
    }
    // A quote-only round may have switched from C1 to OCC. Recheck the
    // entire directory with fresh OI on the next poll in that case.
    if (fallback && reuse && rows === listing.rows && cache) cache.oi = undefined;
    return snapshot;
  }

  async function events(
    names: string[],
    signal: AbortSignal,
    types: string,
    timeout = 30000,
  ): Promise<DelayedTest.Payload> {
    const response = await fetch('https://demo.dxfeed.com/webservice/rest/events.json', {
      method: 'POST',
      body: new URLSearchParams({
        events: types,
        symbols: names.join(','),
        timeout: '5',
      }),
      cache: 'no-store',
      credentials: 'omit',
      referrerPolicy: 'no-referrer',
      redirect: 'error',
      signal: AbortSignal.any([signal, AbortSignal.timeout(timeout)]),
    });
    if (!response.ok) throw Error();
    const payload: DelayedTest.Payload = await response.json();
    if (payload.status !== 'OK' && payload.status !== 'TIMED_OUT') throw Error();
    return payload;
  }

  function quotes(names: string[], signal: AbortSignal, summary: boolean): Promise<DelayedTest.Payload> {
    return events(names, signal, summary ? 'Quote,Summary' : 'Quote');
  }

  function indices(signal: AbortSignal): Promise<DelayedTest.Payload | null> {
    // Separate from contract batches and the OI cache. A failed leg must not discard the chain.
    return events(['SPX', 'VIX'], signal, 'Trade,Summary', 8000).catch(() => null);
  }

  async function request(file: File, signal: AbortSignal, progress: DelayedTest.Progress): Promise<Blob> {
    const now = Date.now();
    if (
      !file.size ||
      file.size > 12000000 ||
      nyDay(file.lastModified) !== nyDay(now) ||
      file.lastModified > now + 60000
    )
      throw Error('OCC_DATE');
    const rows = inventory(await file.text(), now);
    if (!rows.size) throw Error();
    const snapshot = await price(rows, signal, progress);
    return new Blob([JSON.stringify(snapshot)]);
  }

  function usable(
    name: string,
    quote?: Untrusted<DelayedTest.Quote>,
    summary?: Untrusted<DelayedTest.Summary>,
    requireOI?: boolean,
  ): quote is DelayedTest.Quote {
    return (
      quote?.eventSymbol === name &&
      finite(quote.bidPrice) &&
      finite(quote.askPrice) &&
      quote.bidPrice >= 0 &&
      quote.askPrice > 0 &&
      quote.bidPrice <= quote.askPrice &&
      [quote.bidTime, quote.askTime].every((t) => integer(t) && t > 0 && t <= Date.now() + 5000) &&
      (!requireOI ||
        (summary?.eventSymbol === name && integer(summary.openInterest) && summary.openInterest >= 0))
    );
  }

  async function price(
    rows: DelayedTest.Rows,
    signal: AbortSignal,
    progress: DelayedTest.Progress,
    directoryDate?: string,
    requireOI = false,
    occ?: DelayedTest.Rows,
  ): Promise<DelayedTest.Snapshot> {
    const names = [...rows.keys()];
    const stop = new AbortController();
    const task = AbortSignal.any([signal, stop.signal]);
    let useOCC = false,
      next = 0,
      done = 0;
    async function worker(): Promise<void> {
      while (next < names.length) {
        const batch = names.slice(next, next + 4000);
        next += batch.length;
        const { Quote: events = {}, Summary: summaries = {} } = await quotes(batch, task, requireOI);
        const missing = batch.filter((k) => !usable(k, events[k], summaries[k], requireOI));
        if (missing.length) {
          const retry = await quotes(missing, task, requireOI);
          Object.assign(events, retry.Quote);
          Object.assign(summaries, retry.Summary);
        }
        task.throwIfAborted();
        for (const name of batch) {
          const e = events[name],
            oi = summaries[name]?.openInterest,
            row = rows.get(name);
          if (!row || !usable(name, e, summaries[name], requireOI)) {
            if (!occ || occ.has(name)) throw Error('DX');
            useOCC = true;
            continue;
          }
          if (requireOI && integer(oi)) row.open_interest = oi;
          Object.assign(row, {
            bid: e.bidPrice,
            ask: e.askPrice,
            bid_time: e.bidTime,
            ask_time: e.askTime,
          });
        }
        done += batch.length;
        progress(done, rows.size);
      }
    }
    try {
      await Promise.all(Array.from({ length: directoryDate ? 3 : 1 }, worker));
    } finally {
      stop.abort();
    }
    // Recompute all metrics on the same complete universe, including the
    // latest clock. A newer C1-only tick must not freshen the OCC snapshot.
    const options = useOCC ? [...occ!.keys()].map(name => rows.get(name)!) : [...rows.values()];
    let latest = 0, valid = 0;
    for (const row of options) {
      latest = Math.max(latest, row.bid_time!, row.ask_time!);
      if (row.bid! > 0) valid++;
    }
    const count = options.length;
    return {
      source: 'dxfeed-demo',
      directoryDate,
      timestamp: new Date(latest).toISOString(),
      coverage: { requested: count, received: count, priced: count, valid },
      data: { symbol: 'SPX', options },
    };
  }

  function fromExtension(signal: AbortSignal): Promise<File> {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => finish(), 25000);
      const abort = () => finish();
      function finish(event?: Event): void {
        clearTimeout(timer);
        document.removeEventListener('monitor-occ-report', finish);
        signal.removeEventListener('abort', abort);
        const data = (event as CustomEvent<Untrusted<DelayedTest.Report> | null> | undefined)?.detail;
        if (
          typeof data?.text !== 'string' ||
          !integer(data.received) ||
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
  return { inventory, request, fromExtension, directory, automatic, indices, nyDay, usable };
})();
if (typeof module !== 'undefined') module.exports = DelayedTest;
