'use strict';
// Generated as docs/greeks.js. Keep the classic script and CommonJS entry points.
// European options on the expiry-specific implied forward. All clocks are UTC milliseconds.
const SpxRisk = (() => {
    const year = 365 * 86400000, tenors = [1 / 12, 0.25, 0.5, 1, 2, 3, 5, 7, 10, 20, 30], multiplier = 100;
    const ny = new Intl.DateTimeFormat('en-US', {
        timeZone: 'America/New_York',
        hour: '2-digit',
        hourCycle: 'h23',
    });
    const shortDays = new Set(['2026-11-27', '2026-12-24', '2027-11-26']);
    function settlement(key) {
        const [date, root] = key.split(' ');
        const noon = Date.parse(date + 'T12:00:00Z');
        const hour = root === 'SPX' ? 9.5 : shortDays.has(date) ? 13 : 16;
        return noon + (hour - Number(ny.format(noon))) * 3600000;
    }
    const density = (x) => Math.exp(-0.5 * x * x) / Math.sqrt(2 * Math.PI);
    // Normal CDF, Abramowitz & Stegun 26.2.17.
    function cdf(x) {
        const t = 1 / (1 + 0.2316419 * Math.abs(x));
        const tail = density(x) *
            t *
            (0.31938153 + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))));
        return x < 0 ? tail : 1 - tail;
    }
    function invert(mid, f, k, t, discount, sign) {
        if (!(t > 0 && f > 0 && k > 0 && discount > 0 && mid > 0))
            return null;
        const target = mid / discount;
        if (target <= Math.max(0, sign * (f - k)) || target >= (sign === 1 ? f : k))
            return null;
        const m = Math.log(f / k), root = Math.sqrt(t);
        function price(v) {
            const d = m / v + v / 2;
            return sign * (f * cdf(sign * d) - k * cdf(sign * (d - v)));
        }
        let lo = 0.0001 * root, hi = 5 * root;
        if (target <= price(lo) || target >= price(hi))
            return null;
        for (let i = 0; i < 34; i++) {
            const v = (lo + hi) / 2;
            if (price(v) < target)
                lo = v;
            else
                hi = v;
        }
        const v = (lo + hi) / 2;
        return { iv: v / root, gamma: (discount * density(m / v + v / 2)) / (f * v) };
    }
    // Used on the main thread and whenever a worker cannot initialize WebAssembly.
    const priceLeg = (mid, f, k, t, discount, sign, oi) => {
        const greek = invert(mid, f, k, t, discount, sign);
        if (!greek)
            return null;
        const v = greek.iv * Math.sqrt(t);
        const amounts = [];
        for (let shock = -3; shock <= 3; shock++) {
            const shifted = f * (1 + shock / 100);
            const gamma = (discount * density(Math.log(shifted / k) / v + v / 2)) / (shifted * v);
            amounts.push(gamma * shifted ** 2 * multiplier * 0.01 * oi);
        }
        return { iv: greek.iv, gamma: greek.gamma, amounts };
    };
    function olderSide(pair, side) {
        return Math.min(pair[10 + side] ?? NaN, pair[12 + side] ?? NaN);
    }
    function midpoint(pair, side, cutoff) {
        const offset = side * 5, bid = pair[offset], ask = pair[offset + 1];
        const older = olderSide(pair, side);
        if (bid == null || ask == null || !(bid > 0 && ask >= bid && older >= cutoff && ask - bid <= (bid + ask) / 4))
            return null;
        return (bid + ask) / 2;
    }
    function interpolate(x, a, b, v, w) {
        return v + ((x - a) / (b - a)) * (w - v);
    }
    function rateCurve(rows, time) {
        // Only earlier observation dates, even for a quote after today's close.
        const date = new Date(time).toISOString().slice(0, 10);
        const row = (Array.isArray(rows) ? rows : [])
            .filter((r) => Array.isArray(r) &&
            r.length === tenors.length + 1 &&
            /^\d{4}-\d\d-\d\d$/.test(r[0]) &&
            r[0] < date &&
            time - Date.parse(r[0]) < 8 * 86400000 &&
            r.slice(1).every((y) => Number.isFinite(y) && y > -10 && y < 50))
            .sort((a, b) => a[0].localeCompare(b[0]))
            .at(-1);
        return {
            date: row?.[0] ?? null,
            at(t) {
                if (!row)
                    return 0.045;
                const i = tenors.findIndex((n) => n >= t);
                const y = i < 0
                    ? row.at(-1)
                    : i === 0
                        ? row[1]
                        : interpolate(t, tenors[i - 1], tenors[i], row[i], row[i + 1]);
                return y / 100;
            },
        };
    }
    // OTM smile, without extrapolating through large holes or past the last quote.
    function smile(strikes, f) {
        const points = [];
        for (const [k, legs] of strikes) {
            const iv = legs[k < f ? 1 : 0]?.iv;
            if (iv)
                points.push([k / f, iv]);
        }
        points.sort((a, b) => a[0] - b[0]);
        return [0.9, 0.95, 1, 1.05, 1.1].map((x) => {
            const i = points.findIndex((p) => p[0] >= x);
            if (i < 0)
                return null;
            const [b, w] = points[i];
            if (x === b)
                return w;
            if (!i)
                return null;
            const [a, v] = points[i - 1];
            if (b - a > 0.03)
                return null;
            return interpolate(Math.log(x), Math.log(a), Math.log(b), v, w);
        });
    }
    function analyze({ groups, time, count, priced, licensed, indices }, rates, engine) {
        const synchronized = Boolean(licensed && indices);
        const cutoff = time - (synchronized ? 60000 : 900000);
        const curve = rateCurve(rates, time);
        const curves = Array.from({ length: 7 }, (_, i) => ({ shock: i - 3, call: 0, put: 0 }));
        const series = new Map();
        // Each licensed root needs both rights. Use the newest usable pair for each, then the oldest of those four.
        const evidence = new Map();
        let totalOI = 0, usedOI = 0, used = 0;
        let packed = new Float64Array(0);
        for (const [key, group] of groups) {
            const t = (settlement(key) - time) / year;
            const rate = curve.at(t);
            const discount = Math.exp(-rate * t);
            const candidates = [];
            // Reuse the same staging area across expiries, preserving Map iteration order.
            const batch = engine?.active ? engine : undefined;
            if (batch && packed.length < group.size * 5)
                packed = new Float64Array(group.size * 5);
            let cursor = 0;
            for (const [k, pair] of group) {
                totalOI += (pair[2] ?? 0) + (pair[7] ?? 0);
                const c = midpoint(pair, 0, cutoff), p = midpoint(pair, 1, cutoff);
                if (batch) {
                    packed[cursor++] = k;
                    packed[cursor++] = c ?? 0;
                    packed[cursor++] = pair[2] ?? -1;
                    packed[cursor++] = p ?? 0;
                    packed[cursor++] = pair[7] ?? -1;
                }
                if (c && p)
                    candidates.push({ diff: Math.abs(c - p), f: k + (c - p) / discount });
            }
            if (t <= 0 || candidates.length < 3)
                continue;
            const anchors = candidates
                .sort((a, b) => a.diff - b.diff)
                .slice(0, 7)
                .map((x) => x.f)
                .sort((a, b) => a - b);
            const f = anchors[Math.floor(anchors.length / 2)];
            if (!(f > 0) || anchors.filter((x) => Math.abs(x / f - 1) <= 0.005).length <= anchors.length / 2)
                continue;
            const data = { f, net: 0, used: 0, strikes: new Map() };
            let output;
            let start = 0, end = 0, index = 0;
            for (const [k, pair] of group) {
                if (batch && index === end) {
                    start = index;
                    end = Math.min(start + batch.capacity, group.size);
                    output = batch.run(packed.subarray(start * 5, end * 5), f, t, discount);
                }
                const legs = [null, null];
                for (let side = 0; side <= 1; side++) {
                    const oi = pair[side * 5 + 2];
                    if (oi == null || !Number.isSafeInteger(oi))
                        continue;
                    const sign = side === 0 ? 1 : -1;
                    let iv, gamma;
                    let amounts;
                    let offset = 0;
                    if (output) {
                        const pos = (index - start) * 18 + side * 9;
                        iv = output[pos];
                        if (!iv)
                            continue;
                        gamma = output[pos + 1];
                        amounts = output;
                        offset = pos + 2;
                    }
                    else {
                        // Also covers a failed batch. No exposure is accumulated until its full result validates.
                        const mid = midpoint(pair, side, cutoff);
                        if (mid === null)
                            continue;
                        const greek = priceLeg(mid, f, k, t, discount, sign, oi);
                        if (!greek)
                            continue;
                        ({ iv, gamma, amounts } = greek);
                    }
                    if (synchronized) {
                        const leg = key.split(' ')[1] + side;
                        const observed = olderSide(pair, side);
                        evidence.set(leg, Math.max(evidence.get(leg) || 0, observed));
                    }
                    for (let i = 0; i < curves.length; i++)
                        curves[i][side === 0 ? 'call' : 'put'] += amounts[offset + i];
                    const gex = sign * amounts[offset + 3];
                    data.net += gex;
                    legs[side] = { iv, gamma, gex };
                    used++;
                    data.used++;
                    usedOI += oi;
                }
                data.strikes.set(k, legs);
                index++;
            }
            if (data.used)
                series.set(key, { ...data, rate, smile: smile(data.strikes, f) });
        }
        const coverage = totalOI ? usedOI / totalOI : 0;
        const roots = new Set([...series.keys()].map((k) => k.split(' ')[1]));
        const eligible = roots.size === 2 &&
            (!synchronized || evidence.size === 4) &&
            count === priced &&
            coverage >= 0.5 &&
            curves.every((r) => [r.call, r.put].every((v) => Number.isFinite(v) && v > 0));
        return {
            series,
            summary: {
                time,
                synchronized,
                evidenceTime: synchronized && evidence.size === 4 ? Math.min(...evidence.values()) : undefined,
                indices: synchronized ? indices : undefined,
                rateDate: curve.date,
                surface: [...series]
                    .sort(([a], [b]) => a.localeCompare(b))
                    .map(([key, v]) => [key, v.rate, ...v.smile]),
                curves,
                used,
                count,
                coverage,
                eligible,
                groups: groups.size,
                solved: series.size,
            },
        };
    }
    function aligned(summary, date, now) {
        if (!summary?.eligible || !/^\d{4}-\d\d-\d\d$/.test(date) || !Number.isFinite(Date.parse(date)))
            return false;
        const age = now - summary.time, gap = summary.time - settlement(date + ' SPXW');
        return (age >= 0 && age <= 3600000 && gap >= 0 && new Date(summary.time).toISOString().slice(0, 10) === date);
    }
    function adjust({ shock, call, put }, base, old, weight) {
        const share = (100 * put) / (call + put);
        const forced = (3 * old + share) / 4;
        return { shock, base, old, share, forced, score: base + weight * (forced - old), net: call - put };
    }
    function local(summary, base, now = Date.now()) {
        if (!base || !aligned(summary, base.date, now) ||
            ![base.score, base.forced].every((x) => Number.isFinite(x) && x >= 0 && x <= 100) ||
            !Number.isFinite(base.weight) ||
            base.weight <= 0 ||
            base.weight > 1)
            return null;
        return adjust(summary.curves[3], base.score, base.forced, base.weight);
    }
    function rank(sample, value) {
        return (sample.reduce((n, x) => n + (x < value ? 1 : x === value ? 0.5 : 0), 0) * 100) / sample.length;
    }
    // Append one hypothetical close to the n-1 known log returns, as in mechanical.price.
    function trend(params, ratio) {
        const r = Math.log(ratio);
        let signal = 0;
        for (const [n, sum, squares, weight] of params.windows) {
            const total = sum + r;
            const variance = Math.max(0, (squares + r * r) / n - (total / n) ** 2);
            signal += weight * Math.tanh((params.k * total) / Math.max(params.floor, Math.sqrt(252 * variance)));
        }
        return (1 - signal) * 50;
    }
    function expiresAt(summary) {
        const stamps = ['SPX', 'VIX'].map((k) => summary.indices?.Trade?.[k]?.time).filter((t) => Number.isSafeInteger(t));
        return Math.min(summary.time, summary.evidenceTime ?? summary.time, ...stamps) + (summary.synchronized ? 60000 : 1800000);
    }
    function overlay(summary, baseline, now = Date.now()) {
        const p = baseline?.intraday, row = baseline?.rows?.at(-1);
        if (!summary?.eligible ||
            !p ||
            !row ||
            baseline.fallback ||
            p.anchor !== row[0] ||
            ![p.anchor, p.session, p.fundingDay].every((d) => /^\d{4}-\d\d-\d\d$/.test(d)) ||
            p.anchor >= p.session ||
            p.fundingDay >= p.session ||
            ![p.sales, p.volatility].every((x) => Array.isArray(x) && x.length === 252 && x.every(Number.isFinite)) ||
            !Array.isArray(p.windows) ||
            p.windows.length !== 3 ||
            !p.windows.every((w) => Array.isArray(w) && w.length === 4 && w.every(Number.isFinite)) ||
            !Array.isArray(p.weights) ||
            p.weights.length !== 7 ||
            !p.weights.every(Number.isFinite) ||
            ![p.funding, p.weak, row[5], row[6], row[7]].every((x) => Number.isFinite(x) && x >= 0 && x <= 100))
            return null;
        const open = settlement(p.session + ' SPX'), close = settlement(p.session + ' SPXW');
        const session = Date.parse(p.session) / 86400000, previous = Date.parse(p.anchor) / 86400000;
        const times = [summary.time], ratios = [];
        for (const name of ['SPX', 'VIX']) {
            const t = summary.indices?.Trade?.[name], ref = summary.indices?.Summary?.[name];
            if (t?.eventSymbol !== name ||
                ref?.eventSymbol !== name ||
                t.extendedTradingHours ||
                t.dayId !== session ||
                ref.dayId !== session ||
                ref.prevDayId !== previous ||
                typeof t.time !== 'number' ||
                typeof t.price !== 'number' || typeof ref.prevDayClosePrice !== 'number' ||
                ![t.price, ref.prevDayClosePrice].every((x) => Number.isFinite(x) && x > 0))
                return null;
            times.push(t.time);
            ratios.push(t.price / ref.prevDayClosePrice);
        }
        const skew = Math.max(...times) - Math.min(...times);
        if (skew > 60000 ||
            now > expiresAt(summary) ||
            !times.every((t) => Number.isSafeInteger(t) && open <= t && t <= close && t <= now))
            return null;
        const vol = rank(p.volatility, Number(ratios[1].toFixed(8)));
        const scores = summary.curves.map((curve) => {
            const ratio = ratios[0] * (1 + curve.shock / 100);
            const cta = trend(p, ratio), etf = ratio < 1 ? rank(p.sales, 1 - ratio) : 0;
            const forced = (vol + p.weak + etf) / 3;
            const parts = [cta, etf, p.funding, row[5], row[6], row[7], forced];
            const base = parts.reduce((sum, x, i) => sum + x * p.weights[i], 0);
            return { ...adjust(curve, base, forced, p.weights[6]), cta, etf, vol, skew };
        });
        return scores.every((r) => [r.base, r.score].every((x) => Number.isFinite(x) && x >= 0 && x <= 100))
            ? scores
            : null;
    }
    return { settlement, invert, priceLeg, analyze, overlay, expiresAt, local, rateCurve, smile };
})();
if (typeof module !== 'undefined')
    module.exports = SpxRisk;
