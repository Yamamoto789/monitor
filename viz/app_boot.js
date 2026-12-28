import {
  loadMacroSections,
  loadMomentumOptions,
  renderLeverageRoot,
  renderMacroRoot,
} from './monitor_controller.js';
import { $, esc, errorMessage } from './elements.js';
import { dashboard } from './state.js';
import { activateDashboardTab, initNavigation } from './navigation.js';
import { initTheme } from './theme.js';
import { initLanguage, flowCopy } from './language.js';
import { initOCC } from './occ.js';

initLanguage();
initOCC();
initNavigation();
initTheme();
const initial = new URLSearchParams(location.search);
const symbol = (initial.get('symbol') || 'SPX').toUpperCase();
const source = initial.get('source') || 'cboe';
const dealer = initial.get('dealer_model') || 'heuristic_dealer_long_call_short_put';
const firstTab = document.querySelector('nav button')?.getAttribute('data-tab');
const requestedTab = initial.get('tab');
if (firstTab) {
  const validTab =
    requestedTab && document.querySelector(`nav button[data-tab="${CSS.escape(requestedTab)}"]`)
      ? requestedTab
      : firstTab;
  activateDashboardTab(validTab, { updateUrl: false });
}

const contextButton = /** @type {HTMLButtonElement | null} */ ($('monitor-context-load'));
if (contextButton) {
  contextButton.textContent =
    symbol === 'SPX'
      ? flowCopy(`載入 SPX 授權期權鏈 · ${source}`, `Load licensed SPX chain · ${source}`)
      : `期權脈絡僅支援 SPX（目前 ${symbol}）`;
  contextButton.title = `可選期權脈絡：${symbol} / ${source} / ${dealer}`;
}
loadMacroSections();
contextButton?.addEventListener('click', loadMonitorOptionContext);
$('momentum-options-load')?.addEventListener('click', loadMomentumOptions);

let monitorContextRequest = 0;
async function loadMonitorOptionContext() {
  const requestId = ++monitorContextRequest,
    host = $('monitor-option-context'),
    button = contextButton;
  if (!host) return;
  if (button) button.disabled = true;
  host.innerHTML = '<div class="empty">正在載入可選期權脈絡…</div>';
  try {
    if (symbol !== 'SPX') throw new Error(`期權脈絡目前僅支援 SPX；${symbol} 不會套入 SPX 機械情境。`);
    const response = await fetch(
        `/api/options/intelligence?${new URLSearchParams({ symbol, source, dealer_model: dealer })}`,
      ),
      payload = await response.json();
    if (!response.ok) throw new Error(payload.error || response.statusText);
    if (String(payload.symbol || symbol).toUpperCase() !== 'SPX')
      throw new Error('期權脈絡回傳非 SPX，已拒絕套入 SPX 機械情境。');
    if (requestId !== monitorContextRequest) return;
    dashboard.options = payload;
    const provenance = payload.provenance || {},
      quality = payload.data_quality || {},
      freshness = quality.as_of || payload.as_of || provenance.source_timestamp || provenance.as_of || '—',
      provenanceSource = provenance.source || provenance.provider || source;
    host.innerHTML = `<div class="leverage-source-note"><strong>期權脈絡已接入</strong> · ${esc(payload.symbol || symbol)} · ${esc(provenanceSource)} · ${esc(dealer)} · ${esc(quality.status || 'AVAILABLE')} · ${esc(freshness)}<br>Dealer Gamma 與 GEX 僅作可選背景，資金與宏觀主流程仍可獨立運作。</div>`;
    renderLeverageRoot();
    renderMacroRoot();
  } catch (error) {
    if (requestId !== monitorContextRequest) return;
    dashboard.options = null;
    host.innerHTML = `<div class="empty">期權脈絡不可用：${esc(errorMessage(error))}。資金與宏觀資料仍可獨立閱讀。</div>`;
    renderLeverageRoot();
    renderMacroRoot();
  } finally {
    if (requestId === monitorContextRequest && button) button.disabled = false;
  }
}
