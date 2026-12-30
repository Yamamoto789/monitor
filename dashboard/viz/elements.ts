const $ = (id: string) => document.getElementById(id);

function htmlNodes(selector: string, parent: ParentNode = document): NodeListOf<HTMLElement> {
  return parent.querySelectorAll(selector);
}

const esc = (v: unknown) =>
  String(v ?? '—').replace(
    /[&<>"']/g,
    (c) => (({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }) as Record<string, string>)[c],
  );

function finiteNumber(value: unknown): number | null {
  if (typeof value === 'string' && value.trim()) value = Number(value);
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function num(value: unknown, digits = 2): string {
  const n = finiteNumber(value);
  return n === null ? '—' : n.toLocaleString('en-US', { maximumFractionDigits: digits });
}

function pct(value: unknown, digits = 1): string {
  const n = finiteNumber(value);
  return n === null ? '—' : (n * 100).toFixed(digits) + '%';
}

function card(label: string, value: string, sub = '', cls = ''): string {
  return `<article class="card ${cls}"><div class="label">${esc(label)}</div><div class="value">${value}</div>${sub ? `<div class="sub">${esc(sub)}</div>` : ''}</article>`;
}

interface ColumnBase {
  label: string;
  help?: string;
  num?: boolean;
}
/** A column either renders an item or names the property to escape and print. */
export type Column<T> = ColumnBase &
  ({ render: (item: T) => string; key?: undefined } | { key: keyof T; render?: undefined });

function rows<T>(items: readonly T[] | null | undefined, columns: ReadonlyArray<Column<T>>): string {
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

function signedNumber(value: unknown, d = 2): string {
  const n = finiteNumber(value);
  return n === null ? '—' : `${n >= 0 ? '+' : '−'}${num(Math.abs(n), d)}`;
}

function helpTip(text: string, label = '指標說明'): string {
  return `<span class="indicator-help tooltip-action" tabindex="0" role="note" data-tooltip="${esc(text)}" aria-label="${esc(label)}：${esc(text)}">?</span>`;
}

function indicatorTitle(label: string, help: string): string {
  return `<span class="indicator-title">${esc(label)}${helpTip(help, label)}</span>`;
}

export { $, htmlNodes, card, esc, finiteNumber, indicatorTitle, num, pct, rows, signedNumber };

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
