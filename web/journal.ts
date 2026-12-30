// Research workspace. The archive is read as data only, including when opened offline.
namespace Journal {
  export type Obj = Record<string, unknown>;
  export type Row = { series: string; observed: string; archived: string; metrics: Obj; engine: string };
  export type Frame = Row & {
    metrics: RiskSummary & { net: number; curve?: unknown };
    fixture: { name: string; sha256: string };
  };
  export type Book = {
    frames: Frame[];
    daily: Row[];
    forecasts: Row[];
    extended: Row[];
    report: Obj;
    status: Obj;
  };
  export type Calendar = { years_covered: number[]; closed: string[]; early_close: Record<string, string> };
  export function obj(value: unknown): Obj {
    return value && typeof value === 'object' && !Array.isArray(value) ? (value as Obj) : {};
  }
  export function valid(ok: unknown): asserts ok {
    if (!ok) throw Error('Invalid archive');
  }
  export const day = (v: unknown): v is string =>
    typeof v === 'string' &&
    /^\d{4}-\d\d-\d\d$/.test(v) &&
    Number.isFinite(Date.parse(v)) &&
    new Date(v).toISOString().slice(0, 10) === v;
  export const stamp = (v: unknown): v is string =>
    typeof v === 'string' &&
    day(v.slice(0, 10)) &&
    /^.{10}T\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(v) &&
    Number.isFinite(Date.parse(v));
  const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
  const score = (v: unknown) => finite(v) && v >= 0 && v <= 100;
  export function read(files: Record<string, string>): Book {
    const data: Book = { frames: [], daily: [], forecasts: [], extended: [], status: {}, report: {} };
    const seen = new Set<string>();
    for (const name of Object.keys(files).sort()) {
      const body = files[name];
      if (name === 'status.json' || name === 'model-study.json') {
        const doc = obj(JSON.parse(body));
        valid(name === 'status.json' ? 'spx' in doc || 'daily' in doc : day(doc.baselineEnd));
        if (name === 'status.json') data.status = doc;
        else data.report = doc;
        continue;
      }
      valid(/^\d{4}-(?:0[1-9]|1[012])\.jsonl$/.test(name) && body.trim());
      for (const line of body.trim().split(/\r?\n/)) {
        const row: Row = JSON.parse(line),
          m = row.metrics;
        valid(
          stamp(row.archived) &&
            name === row.archived.slice(0, 7) + '.jsonl' &&
            /^[0-9a-f]{40}$/.test(row.engine) &&
            Object.keys(obj(m)).length,
        );
        if (row.series === 'spx') {
          const f = row as Frame,
            p = f.metrics;
          valid(
            stamp(row.observed) &&
              Date.parse(row.observed) === p.time &&
              !seen.has(row.observed) &&
              p.time <= Date.parse(row.archived) + 5000 &&
              finite(p.net) &&
              finite(p.coverage) &&
              p.coverage >= 0 &&
              p.coverage <= 1 &&
              typeof p.eligible === 'boolean' &&
              Number.isSafeInteger(p.used) &&
              Number.isSafeInteger(p.count) &&
              p.used >= 0 &&
              p.count >= p.used &&
              p.count > 0 &&
              Array.isArray(p.curves) &&
              p.curves.length === 7 &&
              p.curves.every(
                (x, i) => x.shock === i - 3 && finite(x.call) && finite(x.put) && x.call >= 0 && x.put >= 0,
              ) &&
              Math.abs(p.net - (p.curves[3].call - p.curves[3].put)) < 0.01 &&
              Array.isArray(p.surface) &&
              p.surface.every(
                (x) =>
                  Array.isArray(x) &&
                  x.length === 7 &&
                  /^\d{4}-\d\d-\d\d SPXW?$/.test(x[0]) &&
                  finite(x[1]) &&
                  x.slice(2).every((y) => y === null || finite(y)),
              ) &&
              (p.rateDate == null || day(p.rateDate)) &&
              /^\d{4}-\d\d-\d\d-[0-9Z+-]{6,16}\.json\.gz$/.test(f.fixture.name) &&
              /^[a-f0-9]{64}$/.test(f.fixture.sha256),
          );
          seen.add(row.observed);
          data.frames.push(f);
        } else if (row.series === 'seven') {
          valid(
            day(row.observed) && m.day === row.observed && finite(m.close) && m.close > 0 && score(m.score),
          );
          data.daily.push(row);
        } else if (row.series === 'forecast') {
          valid(day(row.observed) && score(m.base) && score(m.candidate));
          data.forecasts.push(row);
        } else if (row.series === 'extended') {
          valid(typeof row.observed === 'string' && day(row.observed.slice(0, 10)) && score(m.score));
          data.extended.push(row);
        } else valid(row.series === 'study');
      }
    }
    for (const rows of [data.daily, data.forecasts, data.extended, data.frames])
      rows.sort((a, b) => Date.parse(a.archived) - Date.parse(b.archived));
    valid(data.frames.every((r, i) => !i || r.metrics.time > data.frames[i - 1].metrics.time));
    return data;
  }
  // External end-of-day records have no trustworthy per-side clock. Never upgrade to live.
  export function eod(body: string) {
    const sessions = new Map<
      string,
      { calls: number; puts: number; legs: number; gamma: number; usable: number }
    >();
    const seen = new Set<string>();
    for (const line of body.trim().split(/\r?\n/)) {
      const {
        date,
        option_symbol: code,
        open_interest: oi,
        gamma,
        underlying_symbol: root,
      } = obj(JSON.parse(line));
      valid(
        day(date) &&
          typeof code === 'string' &&
          typeof root === 'string' &&
          ['SPX', 'SPXW', '_SPX'].includes(root),
      );
      const match = /^SPXW?(\d{6})([CP])\d{8}$/.exec(code);
      valid(match && !seen.has(date + code) && finite(oi) && Number.isSafeInteger(oi) && oi >= 0);
      const expiry = '20' + match[1].slice(0, 2) + '-' + match[1].slice(2, 4) + '-' + match[1].slice(4);
      valid(day(expiry) && date <= expiry);
      seen.add(date + code);
      const row = sessions.get(date) ?? { calls: 0, puts: 0, legs: 0, gamma: 0, usable: 0 };
      const call = match[2] === 'C';
      row.legs++;
      if (call) row.calls += oi;
      else row.puts += oi;
      if (gamma != null) {
        valid(finite(gamma) && gamma >= 0);
        row.usable++;
        row.gamma += (call ? 1 : -1) * gamma * oi * 100;
      }
      valid(Number.isFinite(row.gamma) && Number.isSafeInteger(row.calls) && Number.isSafeInteger(row.puts));
      sessions.set(date, row);
    }
    return [...sessions].sort(([a], [b]) => a.localeCompare(b));
  }
  export function asOf(rows: Row[], time: number) {
    let latest: Row | undefined;
    for (const r of rows) {
      if (Date.parse(r.archived) > time) break;
      if (!latest || r.observed >= latest.observed) latest = r;
    }
    return latest;
  }
  export function flip(curves: Shock[]) {
    const roots: number[] = [];
    curves.forEach((c, i) => {
      const v = c.call - c.put;
      if (v === 0) roots.push(c.shock);
      if (i) {
        const prev = curves[i - 1].call - curves[i - 1].put;
        if (prev * v < 0) roots.push(c.shock - prev / (prev - v));
      }
    });
    return roots;
  }
  // Calendar-based anchors prevent a missing month from extending a forecast.
  function sessionAfter(date: string, calendar: Calendar) {
    let ms = Date.parse(date);
    for (let i = 0; i < 15; i++) {
      const d = new Date((ms += 86400000));
      if (!calendar.years_covered.includes(d.getUTCFullYear())) return;
      const day = d.toISOString().slice(0, 10);
      if (d.getUTCDay() % 6 && !calendar.closed.includes(day)) return day;
    }
  }
  export function evaluate(book: Book, n: number, calendar: Calendar) {
    valid([1, 5, 10, 20].includes(n));
    const prices = new Map(book.daily.map((r) => [r.observed, Number(r.metrics.close)]));
    const dates = [...prices.keys()].sort(),
      latest = dates.at(-1);
    const reasons = new Map<Row, string>(),
      seen = new Set<string>(),
      anchors = new Map<string, Row>();
    for (const r of book.forecasts) {
      if (seen.has(r.observed)) continue;
      seen.add(r.observed);
      const cutoff = [r.observed, new Date(r.archived).toISOString().slice(0, 10)].sort()[1];
      const start = sessionAfter(cutoff, calendar);
      if (!start) {
        reasons.set(r, '日曆未覆蓋');
        continue;
      }
      const prior = anchors.get(start);
      if (prior) reasons.set(prior, '同起點已合併');
      anchors.set(start, r);
    }
    const outcomes = [...anchors].flatMap(([start, r]) => {
      const dates = [start];
      while (dates.length <= n) {
        const next = sessionAfter(dates[dates.length - 1], calendar);
        if (!next) {
          reasons.set(r, '日曆未覆蓋');
          return [];
        }
        dates.push(next);
      }
      const missing = dates.find((d) => !prices.has(d));
      if (missing) {
        reasons.set(r, latest && missing <= latest ? '缺收盤 ' + missing : '待結算至 ' + dates[n]);
        return [];
      }
      const p = dates.map((d) => prices.get(d)!);
      let sum = 0,
        peak = p[0],
        loss = 0;
      for (let j = 1; j < p.length; j++) {
        sum += Math.log(p[j] / p[j - 1]) ** 2;
        peak = Math.max(peak, p[j]);
        loss = Math.max(loss, 100 * (1 - p[j] / peak));
      }
      return {
        r,
        start,
        end: dates[n],
        vol: 100 * Math.sqrt((sum * 252) / n),
        ret: 100 * (p[n] / p[0] - 1),
        loss,
      };
    });
    return { outcomes, reasons };
  }
  // Only use revisions available by the archived forecast, including its market regime.
  export function diagnostics(
    book: Book,
    outcomes: ReturnType<typeof evaluate>['outcomes'],
    calendar: Calendar,
  ) {
    const keys = [
      'cta',
      'leveraged_etf_current_day',
      'liquidity',
      'momentum_unwind',
      'leadership_rotation',
      'leverage_stock',
      'forced_flow_confirmation',
    ];
    const observations = outcomes.map(({ r, vol, loss }) => {
      const known = new Map<string, Row>();
      for (const d of book.daily) {
        if (Date.parse(d.archived) > Date.parse(r.archived)) break;
        if (d.observed <= r.observed) known.set(d.observed, d);
      }
      const metrics = known.get(r.observed)?.metrics;
      const values = keys.map((k) => obj(metrics?.factors)[k]);
      const factors =
        metrics?.score === r.metrics.base && values.every(score) ? (values as number[]) : undefined;
      const dates = [...known.keys()].sort().slice(-21);
      const close = dates.map((d) => Number(known.get(d)!.metrics.close));
      const contiguous =
        dates.length === 21 &&
        dates[20] === r.observed &&
        dates.slice(1).every((d, i) => sessionAfter(dates[i], calendar) === d);
      const priorVol = contiguous
        ? 100 * Math.sqrt((252 / 20) * close.slice(1).reduce((s, x, i) => s + Math.log(x / close[i]) ** 2, 0))
        : undefined;
      return {
        observed: r.observed,
        base: Number(r.metrics.base),
        trial: Number(r.metrics.candidate),
        vol,
        loss,
        priorVol,
        rising: contiguous ? close[20] >= close[0] : undefined,
        factors,
      };
    });
    return observations;
  }
  export function correlation(pairs: number[][]) {
    if (pairs.length < 20) return;
    const mean = (k: number) => pairs.reduce((s, p) => s + p[k], 0) / pairs.length;
    const x = mean(0),
      y = mean(1);
    let a = 0,
      b = 0,
      c = 0;
    for (const [u, v] of pairs) {
      a += (u - x) ** 2;
      b += (v - y) ** 2;
      c += (u - x) * (v - y);
    }
    return a * b > 0 ? c / Math.sqrt(a * b) : undefined;
  }
  const ny = new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'America/New_York',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  });
  export const eastern = (time: number) => ny.format(time);
  // Count only fully elapsed, scheduled slots within the archive's observed span.
  export function slots(frames: Frame[], calendar: Calendar) {
    const stamps = frames.map((f) => eastern(Date.parse(f.archived)));
    const result: { day: string; expected: number; observed: number; missing: string[] }[] = [];
    if (!stamps.length) return result;
    const end = stamps.at(-1)!;
    for (let d = Date.parse(stamps[0].slice(0, 10)); d <= Date.parse(end.slice(0, 10)); d += 86400000) {
      const dt = new Date(d),
        date = dt.toISOString().slice(0, 10);
      if (
        !calendar.years_covered.includes(dt.getUTCFullYear()) ||
        ![1, 2, 3, 4, 5].includes(dt.getUTCDay()) ||
        calendar.closed.includes(date)
      )
        continue;
      const close = calendar.early_close[date] === '13:00' ? 780 : 960;
      const time = (m: number) =>
        date + ' ' + String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
      const missing: string[] = [];
      let expected = 0,
        observed = 0;
      for (let t = 585; t < close; t = Math.min(t + 15, t < close - 5 ? close - 5 : close)) {
        const stop = time(Math.min(t + 15, t < close - 5 ? close - 5 : close));
        if (stop <= stamps[0] || time(t) > end) continue;
        const got = stamps.some((s) => s >= time(t) && s < stop);
        if (!got && stop > end) continue;
        expected++;
        if (got) observed++;
        else missing.push(time(t).slice(-5));
      }
      result.push({ day: date, expected, observed, missing });
    }
    return result;
  }
}
if (typeof module !== 'undefined') module.exports = Journal;
