import { loadMacroSections, loadMomentumOptions, renderLeverageRoot, renderMacroRoot, } from './monitor_controller.js';
import { $, esc, errorMessage } from './elements.js';
import { dashboard } from './state.js';
import { activateDashboardTab, initNavigation } from './navigation.js';
import { initTheme } from './theme.js';
import { initLanguage, flowCopy } from './language.js';
import { initEstimate } from './spx.js';
import { flowUsd } from './flow_metrics.js';
import { initOCC } from './occ.js';
initLanguage();
initOCC();
initNavigation();
initTheme();
const initial = new URLSearchParams(location.search);
const symbol = (initial.get('symbol') || 'SPX').toUpperCase();
if (symbol === 'SPX')
    initEstimate();
const source = initial.get('source') || 'cboe';
const dealer = initial.get('dealer_model') || 'heuristic_dealer_long_call_short_put';
const firstTab = document.querySelector('nav button')?.getAttribute('data-tab');
const requestedTab = initial.get('tab');
if (firstTab) {
    const validTab = requestedTab && document.querySelector(`nav button[data-tab="${CSS.escape(requestedTab)}"]`)
        ? requestedTab
        : firstTab;
    activateDashboardTab(validTab, { updateUrl: false });
}
const contextButton = $('monitor-context-load');
if (contextButton) {
    contextButton.textContent =
        symbol === 'SPX'
            ? flowCopy(`載入 SPX 授權期權鏈 · ${source}`, `Load licensed SPX chain · ${source}`)
            : `期權脈絡僅支援 SPX（目前 ${symbol}）`;
    contextButton.title = `可選期權脈絡：${symbol} / ${source} / ${dealer}`;
}
function resumeDashboard() {
    if (!document.hidden)
        return loadMacroSections();
}
document.addEventListener('monitor-tab', resumeDashboard);
document.addEventListener('visibilitychange', resumeDashboard);
window.addEventListener('focus', resumeDashboard);
window.addEventListener('pageshow', resumeDashboard);
resumeDashboard();
contextButton?.addEventListener('click', () => loadMonitorOptionContext());
const choose = $('spx-import');
const input = $('spx-file');
if (choose && input && symbol === 'SPX' && ['127.0.0.1', 'localhost'].includes(location.hostname)) {
    choose.hidden = false;
    choose.textContent = flowCopy('匯入 SPX CSV', 'Import SPX CSV');
    choose.addEventListener('click', () => input.click());
    input.addEventListener('change', () => {
        const file = input.files?.[0];
        input.value = '';
        if (file)
            loadMonitorOptionContext(file);
    });
}
$('momentum-options-load')?.addEventListener('click', loadMomentumOptions);
let monitorContextRequest = 0;
async function loadMonitorOptionContext(file) {
    const requestId = ++monitorContextRequest, host = $('monitor-option-context'), button = contextButton;
    if (!host)
        return;
    if (button)
        button.disabled = true;
    if (choose)
        choose.disabled = true;
    host.innerHTML = '<div class="empty">正在載入可選期權脈絡…</div>';
    try {
        if (symbol !== 'SPX')
            throw new Error(`期權脈絡目前僅支援 SPX；${symbol} 不會套入 SPX 機械情境。`);
        if (file && (!file.size || file.size > 12 * 1024 * 1024))
            throw new Error('CSV must be 1 byte to 12 MiB');
        const response = file
            ? await fetch('/api/options/spx-csv', {
                method: 'POST',
                body: file,
                redirect: 'error',
                headers: { 'Content-Type': 'text/csv', 'X-Dealer-Model': dealer },
            })
            : await fetch(`/api/options/intelligence?${new URLSearchParams({ symbol, source, dealer_model: dealer })}`), payload = (await response.json());
        if (!response.ok)
            throw new Error(payload.error || response.statusText);
        if (String(payload.symbol || '').toUpperCase() !== 'SPX')
            throw new Error('期權脈絡回傳非 SPX，已拒絕套入 SPX 機械情境。');
        if (requestId !== monitorContextRequest)
            return;
        dashboard.options = payload;
        const provenance = payload.provenance || {}, quality = payload.data_quality || {}, freshness = quality.source_timestamp ||
            payload.timestamp ||
            quality.as_of ||
            payload.as_of ||
            provenance.source_timestamp ||
            provenance.as_of ||
            '—', metadata = provenance.source_metadata || {}, provenanceSource = metadata.transport === 'manual_csv'
            ? 'Cboe CSV'
            : provenance.source || provenance.provider || source;
        const detail = metadata.contracts_received
            ? `<br>${flowCopy('可用合約', 'Usable contracts')} ${esc(metadata.contracts_kept)} / ${esc(metadata.contracts_received)} · ${esc((metadata.roots || []).join(' + '))} · GEX ${flowUsd(payload.exposure?.total_gex_usd_per_pct)} / 1% · ${flowCopy('僅依提供範圍計算，未驗證全市場覆蓋。', 'Scope limited to supplied rows. Full coverage unverified.')}`
            : '';
        host.innerHTML = `<div class="leverage-source-note"><strong>期權脈絡已接入</strong> · ${esc(payload.symbol || symbol)} · ${esc(provenanceSource)} · ${esc(dealer)} · ${esc(quality.status || 'AVAILABLE')} · ${metadata.transport === 'manual_csv' ? flowCopy('匯出時間 ', 'Exported ') : ''}${esc(freshness)}${detail}<br>Dealer Gamma 與 GEX 僅作可選背景，資金與宏觀主流程仍可獨立運作。</div>`;
        renderLeverageRoot();
        renderMacroRoot();
    }
    catch (error) {
        if (requestId !== monitorContextRequest)
            return;
        dashboard.options = null;
        host.innerHTML = `<div class="empty">期權脈絡不可用：${esc(errorMessage(error))}。資金與宏觀資料仍可獨立閱讀。</div>`;
        renderLeverageRoot();
        renderMacroRoot();
    }
    finally {
        if (requestId === monitorContextRequest && button)
            button.disabled = false;
        if (requestId === monitorContextRequest && choose)
            choose.disabled = false;
    }
}
