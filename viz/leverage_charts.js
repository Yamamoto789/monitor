import { esc, finiteNumber, indicatorTitle, num } from './elements.js';
import { dashboard } from './state.js';
function leverageDate(value) {
    const s = String(value || '');
    return /^\d{8}$/.test(s) ? Date.UTC(+s.slice(0, 4), +s.slice(4, 6) - 1, +s.slice(6, 8)) : Date.parse(s);
}
function leverageDateLabel(value) {
    const s = String(value || '');
    return /^\d{8}$/.test(s) ? `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}` : s || '—';
}
function leverageRows(columns = {}) {
    const dates = Array.isArray(columns.d) ? columns.d : [], keys = Object.keys(columns).filter((k) => Array.isArray(columns[k]));
    return dates.map((d, i) => Object.fromEntries([
        ['d', d],
        ...keys
            .filter((k) => k !== 'd')
            .map((k) => [k, finiteNumber(columns[k][i])]),
    ]));
}
function leverageWindow(rows, range = dashboard.leverageRange) {
    if (!rows.length || range === 'all')
        return rows;
    const years = Number(String(range).replace('y', ''));
    if (!Number.isFinite(years))
        return rows;
    const last = leverageDate(rows.at(-1).d), cutoff = last - years * 365.25 * 864e5;
    return rows.filter((row) => leverageDate(row.d) >= cutoff);
}
function leverageSample(rows, max = 520, priority) {
    if (rows.length <= max)
        return rows;
    const step = Math.ceil(rows.length / max), out = [];
    for (let i = 0; i < rows.length; i += step) {
        const bucket = rows.slice(i, i + step);
        out.push(priority
            ? bucket.reduce((best, row) => Math.abs(row[priority] || 0) > Math.abs(best[priority] || 0) ? row : best, bucket[0])
            : bucket.at(-1));
    }
    return out;
}
function leverageExtent(rows, keys, extra = []) {
    const values = [...extra];
    rows.forEach((row) => keys.forEach((key) => {
        if (finiteNumber(row[key]) !== null)
            values.push(Number(row[key]));
    }));
    if (!values.length)
        return [0, 1];
    let lo = Math.min(...values), hi = Math.max(...values);
    if (lo === hi) {
        lo -= Math.abs(lo || 1) * 0.1;
        hi += Math.abs(hi || 1) * 0.1;
    }
    const pad = (hi - lo) * 0.08;
    return [lo - pad, hi + pad];
}
function leveragePath(rows, key, x, y) {
    let started = false, d = '';
    rows.forEach((row, i) => {
        const value = finiteNumber(row[key]);
        if (value === null) {
            started = false;
            return;
        }
        d += `${started ? 'L' : 'M'}${x(i).toFixed(1)},${y(value).toFixed(1)}`;
        started = true;
    });
    return d;
}
function leverageLegend(items) {
    return `<div class="leverage-chart-legend">${items.map((item) => `<span><i class="${item.tone || ''}" style="${item.color ? `background:${item.color}` : ''}"></i>${esc(item.label)}</span>`).join('')}</div>`;
}
function leverageRangeButtons() {
    return `<div class="leverage-ranges" role="group" aria-label="歷史窗口">${[
        ['all', '全部'],
        ['10y', '10年'],
        ['5y', '5年'],
        ['3y', '3年'],
        ['1y', '1年'],
    ]
        .map(([value, label]) => `<button type="button" data-leverage-range="${value}" aria-pressed="${String(dashboard.leverageRange === value)}">${label}</button>`)
        .join('')}</div>`;
}
function leverageComboSvg(inputRows, config = {}) {
    const rows = leverageSample(inputRows, 560, config.priority), W = 760, L = 48, R = 18, plotW = W - L - R, hasBottom = config.bottomLines?.length || config.bottomBars?.length, topY = 18, topH = hasBottom ? 174 : 190, bottomY = 224, bottomH = hasBottom ? 72 : 0, H = hasBottom ? 320 : 230, x = (i) => L + (rows.length <= 1 ? 0 : i / (rows.length - 1)) * plotW;
    if (!rows.length)
        return '<div class="empty">此窗口沒有可繪製資料</div>';
    const topKeys = [...(config.topLines || []).map((x) => x.key), ...(config.topBars || []).map((x) => x.key)], bottomKeys = [
        ...(config.bottomLines || []).map((x) => x.key),
        ...(config.bottomBars || []).map((x) => x.key),
    ], topExtent = leverageExtent(rows, topKeys, config.topThresholds || []), bottomExtent = hasBottom ? leverageExtent(rows, bottomKeys, config.bottomThresholds || []) : [0, 1], yTop = (v) => topY + topH - ((v - topExtent[0]) / (topExtent[1] - topExtent[0])) * topH, yBottom = (v) => bottomY + bottomH - ((v - bottomExtent[0]) / (bottomExtent[1] - bottomExtent[0])) * bottomH;
    const grid = (y0, h, extent, label) => [0, 0.5, 1]
        .map((t) => {
        const y = y0 + h * t, value = extent[1] - (extent[1] - extent[0]) * t;
        return `<line class="gridline" x1="${L}" x2="${W - R}" y1="${y}" y2="${y}"/><text class="axis-label" x="${L - 6}" y="${y + 3}" text-anchor="end">${num(value, config.decimals ?? 1)}</text>`;
    })
        .join('') + `<text class="axis-label" x="4" y="${y0 + 7}">${esc(label || '')}</text>`;
    const bars = (defs, y, extent) => defs
        .map((def) => {
        const zero = Math.max(extent[0], Math.min(extent[1], 0)), base = y(zero), barW = Math.max(0.7, (plotW / rows.length) * 0.78);
        return rows
            .map((row, i) => {
            const value = finiteNumber(row[def.key]);
            if (value === null)
                return '';
            const yy = y(value), color = def.colorBySign
                ? value >= 0
                    ? 'var(--red)'
                    : 'var(--blue)'
                : def.color || 'var(--ink-2)';
            return `<rect x="${(x(i) - barW / 2).toFixed(1)}" y="${Math.min(base, yy).toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, Math.abs(base - yy)).toFixed(1)}" fill="${color}" opacity="${def.opacity || 0.58}"/>`;
        })
            .join('');
    })
        .join('');
    const lines = (defs, y) => defs
        .map((def) => `<path d="${leveragePath(rows, def.key, x, y)}" fill="none" stroke="${def.color || 'var(--blue)'}" stroke-width="${def.width || 1.7}" opacity="${def.opacity || 1}" vector-effect="non-scaling-stroke"/>`)
        .join('');
    const thresholds = (values, y, x2) => values
        .map((value) => `<line class="threshold" x1="${L}" x2="${x2}" y1="${y(value)}" y2="${y(value)}"/><text class="threshold-label" x="${x2 - 2}" y="${y(value) - 4}" text-anchor="end">${num(value, 1)}${config.thresholdSuffix || ''}</text>`)
        .join('');
    const dateTicks = [0, Math.floor((rows.length - 1) / 2), rows.length - 1]
        .map((i, n) => `<text class="axis-label" x="${x(i)}" y="${H - 5}" text-anchor="${n === 0 ? 'start' : n === 2 ? 'end' : 'middle'}">${esc(leverageDateLabel(rows[i].d).slice(0, 7))}</text>`)
        .join('');
    return /* HTML */ `<div class="chart-plot">
    <svg
      class="leverage-svg"
      viewBox="0 0 ${W} ${H}"
      role="img"
      aria-label="${esc(config.aria || '槓桿歷史圖')}"
    >
      ${grid(topY, topH, topExtent, config.topLabel)}${bars(config.topBars || [], yTop, topExtent)}${thresholds(config.topThresholds || [], yTop, W - R)}${lines(config.topLines || [], yTop)}${hasBottom ? `${grid(bottomY, bottomH, bottomExtent, config.bottomLabel)}${bars(config.bottomBars || [], yBottom, bottomExtent)}${thresholds(config.bottomThresholds || [], yBottom, W - R)}${lines(config.bottomLines || [], yBottom)}` : ''}${dateTicks}
    </svg>
  </div>`;
}
function leverageRolling(rows, key, window = 5) {
    return rows.map((row, i) => {
        const values = rows
            .slice(Math.max(0, i - window + 1), i + 1)
            .map((x) => finiteNumber(x[key]))
            .filter((x) => x !== null);
        return {
            ...row,
            [`${key}Mean${window}`]: values.length ? values.reduce((a, b) => a + b, 0) / values.length : null,
        };
    });
}
function leverageLatest(series, key) {
    const values = series?.[key];
    if (!Array.isArray(values))
        return null;
    for (let i = values.length - 1; i >= 0; i--) {
        const value = finiteNumber(values[i]);
        if (value !== null)
            return value;
    }
    return null;
}
function leverageKpi(label, value, foot = '', alert = false, help = '') {
    return `<div class="leverage-kpi ${alert ? 'alert' : ''}"><div class="label">${help ? indicatorTitle(label, help) : esc(label)}</div><div class="value">${value}</div><div class="leverage-kpi-foot">${foot}</div></div>`;
}
function leverageMicro(rows) {
    const specs = {
        composition: {
            title: '融資構成',
            legend: [
                { label: 'KOSPI 融資', tone: '' },
                { label: 'KOSDAQ 融資', tone: 'red' },
            ],
            topLines: [
                { key: 'finKospi', color: 'var(--blue)' },
                { key: 'finKosdaq', color: 'var(--red)' },
            ],
            label: '兆 KRW',
        },
        funding: {
            title: '資金分母',
            legend: [
                { label: '投資者存管金', tone: 'green' },
                { label: '衍生品存管金', tone: 'amber' },
                { label: 'RP', tone: '' },
            ],
            topLines: [
                { key: 'dep', color: 'var(--green)' },
                { key: 'derivDep', color: 'var(--amber)' },
                { key: 'rp', color: 'var(--blue)' },
            ],
            label: '兆 KRW',
        },
        intensity: {
            title: '融資／市值強度',
            legend: [
                { label: 'KOSPI', tone: '' },
                { label: 'KOSDAQ', tone: 'red' },
            ],
            topLines: [
                { key: 'r1p', color: 'var(--blue)' },
                { key: 'r1q', color: 'var(--red)' },
            ],
            label: '%',
        },
        valuation: {
            title: '估值 · KOSPI 市值／GDP',
            legend: [{ label: '市值／GDP', tone: 'red' }],
            topLines: [{ key: 'mg', color: 'var(--red)' }],
            label: '%',
        },
        capacity: {
            title: '信用供給／券商自本',
            legend: [{ label: '額度利用率', tone: 'amber' }],
            topLines: [{ key: 'util', color: 'var(--amber)' }],
            label: '%',
        },
    };
    const spec = specs[dashboard.leverageMicro] || specs.composition;
    return /* HTML */ `<div class="leverage-micro-head">
      <strong>${esc(spec.title)}</strong>
      <div class="leverage-tabs">
        ${[
        ['composition', '融資構成'],
        ['funding', '資金分母'],
        ['intensity', '融資／市值'],
        ['valuation', '市值／GDP'],
        ['capacity', '額度利用率'],
    ]
        .map(([value, label]) => `<button type="button" data-leverage-micro="${value}" aria-pressed="${String(dashboard.leverageMicro === value)}">${label}</button>`)
        .join('')}
      </div>
    </div>
    ${leverageLegend(spec.legend)}${leverageComboSvg(rows, { topLines: spec.topLines, topLabel: spec.label, aria: spec.title })}`;
}
export { leverageComboSvg, leverageKpi, leverageLatest, leverageLegend, leverageMicro, leverageRangeButtons, leverageRolling, leverageRows, leverageWindow, };
