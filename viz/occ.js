import { $, errorMessage, esc, num } from './elements.js';
import { flowCopy } from './language.js';

/**
 * @typedef {{received_at:string, archived?:boolean}} Receipt
 * @typedef {Array<[number,number]>} RankedStrikes
 * @typedef {Receipt & {excluded_expirations_through:string,call_oi:number,put_oi:number,top_calls:RankedStrikes,top_puts:RankedStrikes}} Interest
 * @typedef {Receipt & {session:string, account_quantities:Record<string,{call:number,put:number}>}} Volume
 */

/** @param {Interest} data */
function openInterest(data) {
  /** @param {RankedStrikes} entries */
  const strikes = (entries) =>
    entries.map(([strike, size]) => `${num(strike)} (${num(size, 0)})`).join(' · ');
  return [
    `<strong>${flowCopy('未平倉量', 'Open interest')}</strong> · Call ${num(data.call_oi, 0)} · Put ${num(data.put_oi, 0)}`,
    `${flowCopy('按履約價合計，口數最高前三名', 'Largest strikes by open interest')} · Call ${strikes(data.top_calls)} · Put ${strikes(data.top_puts)}`,
    `${flowCopy('僅含到期日晚於', 'Expirations after')} ${esc(data.excluded_expirations_through)} · ${flowCopy('結算日期未提供，擷取時間', 'Settlement date unavailable, retrieved')} ${esc(data.received_at)}`,
  ].join('<br>');
}

/** @param {Volume} data */
function accountVolume(data) {
  const names = {
    C: flowCopy('客戶', 'Customer'),
    F: flowCopy('自營', 'Firm'),
    M: flowCopy('做市商', 'Market maker'),
  };
  const values = Object.entries(names).map(([key, label]) => {
    const row = data.account_quantities[key];
    return `${label} · Call ${num(row.call, 0)} / Put ${num(row.put, 0)}`;
  });
  return `<strong>${esc(data.session)} ${flowCopy('帳戶別成交口數', 'Volume by account')}</strong> · ${values.join(' · ')}`;
}

/** @param {{symbol:string,oi?:Interest,volume?:Volume,errors?:Record<string,string>}} payload */
export function renderOCC(payload) {
  if (payload.symbol !== 'SPX') throw new Error('Expected SPX');
  const lines = ['<strong>OCC · SPX + SPXW</strong>'];
  /** @param {Receipt} data @param {string} markup */
  function addReport(data, markup) {
    if (data.archived) {
      lines.push(
        flowCopy('更新失敗，顯示本機快照', 'Refresh failed, showing local snapshot') +
          ' · ' +
          esc(data.received_at),
      );
    }
    lines.push(markup);
  }
  if (payload.oi) addReport(payload.oi, openInterest(payload.oi));
  if (payload.volume) addReport(payload.volume, accountVolume(payload.volume));
  for (const [key, error] of Object.entries(payload.errors || {})) {
    lines.push(`${esc(key)} · ${esc(error)}`);
  }
  lines.push(
    flowCopy(
      '各帳戶數量不加總為單邊成交量。此表無買賣方向或報價，不計算 Gamma／GEX。',
      'Account quantities are separate. No trade direction, quotes or Gamma/GEX estimates.',
    ),
  );
  return lines.join('<br>');
}

export function initOCC() {
  const button = /** @type {HTMLButtonElement | null} */ ($('occ-load'));
  const host = $('occ-context');
  if (!button || !host) return;
  button.textContent = flowCopy('查看 SPX 未平倉量與成交量', 'SPX open interest and volume');
  button.addEventListener('click', async () => {
    button.disabled = true;
    host.textContent = flowCopy('正在讀取 OCC 報表…', 'Loading OCC reports…');
    try {
      const response = await fetch('/api/options/occ?symbol=SPX');
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      host.innerHTML = renderOCC(await response.json());
    } catch (error) {
      host.textContent = `OCC · ${errorMessage(error)}`;
    } finally {
      button.disabled = false;
    }
  });
}
