const $ = (id) => document.getElementById(id);

/** @param {string} selector @param {ParentNode} [parent] @returns {NodeListOf<HTMLElement>} */
function htmlNodes(selector, parent = document) {
  return parent.querySelectorAll(selector);
}

const esc = (v) =>
  String(v ?? '—').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );

/** @param {unknown} value @returns {number | null} */
function finiteNumber(value) {
  if (typeof value === 'string' && value.trim()) value = Number(value);
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function num(value, digits = 2) {
  const n = finiteNumber(value);
  return n === null ? '—' : n.toLocaleString('en-US', { maximumFractionDigits: digits });
}

function pct(value, digits = 1) {
  const n = finiteNumber(value);
  return n === null ? '—' : (n * 100).toFixed(digits) + '%';
}

function card(label, value, sub = '', cls = '') {
  return `<article class="card ${cls}"><div class="label">${esc(label)}</div><div class="value">${value}</div>${sub ? `<div class="sub">${esc(sub)}</div>` : ''}</article>`;
}

function rows(items, columns) {
  if (!items?.length) return '<div class="empty">目前沒有可顯示資料</div>';
  const header = columns.map((column) => {
    const label = column.help ? indicatorTitle(column.label, column.help) : esc(column.label);
    return `<th class="${column.num ? 'num' : ''}">${label}</th>`;
  });
  const body = items.map((item) => {
    const cells = columns.map((column) => {
      const content = column.render ? column.render(item) : esc(item[column.key]);
      return `<td class="${column.num ? 'num' : ''}">${content}</td>`;
    });
    return `<tr>${cells.join('')}</tr>`;
  });
  return `<div class="scroll"><table><thead><tr>${header.join('')}</tr></thead><tbody>${body.join('')}</tbody></table></div>`;
}

function signedNumber(value, d = 2) {
  const n = finiteNumber(value);
  return n === null ? '—' : `${n >= 0 ? '+' : '−'}${num(Math.abs(n), d)}`;
}

function helpTip(text, label = '指標說明') {
  return `<span class="indicator-help tooltip-action" tabindex="0" role="note" data-tooltip="${esc(text)}" aria-label="${esc(label)}：${esc(text)}">?</span>`;
}

function indicatorTitle(label, help) {
  return `<span class="indicator-title">${esc(label)}${helpTip(help, label)}</span>`;
}

export { $, htmlNodes, card, esc, finiteNumber, indicatorTitle, num, pct, rows, signedNumber };

/** @param {unknown} error */
export function errorMessage(error) {
  return error instanceof Error ? error.message : String(error);
}
