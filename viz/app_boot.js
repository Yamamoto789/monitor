(function bootDashboardApp(){
  initLanguage();
  initTheme();
  const initial=new URLSearchParams(location.search);
  const firstTab=document.querySelector('nav button')?.dataset.tab;
  const requestedTab=initial.get('tab');
  if(firstTab){
    const validTab=requestedTab&&document.querySelector(`nav button[data-tab="${CSS.escape(requestedTab)}"]`)?requestedTab:firstTab;
    activateDashboardTab(validTab,{updateUrl:false});
  }

  function bootOptions(){
    const loadButton=$('load');
    if(!loadButton)return;
    loadButton.onclick=load;
    const retiredSource=['demo','ibkr'].includes(initial.get('source'));
    if(initial.get('symbol'))$('symbol').value=initial.get('symbol');
    if(initial.get('source')&&!retiredSource&&$('source').querySelector(`option[value="${CSS.escape(initial.get('source'))}"]`))$('source').value=initial.get('source');
    else if(retiredSource)$('source').value='cboe';
    if(initial.get('dealer_model'))$('dealer').value=initial.get('dealer_model')==='heuristic_dealer_short_options'?'heuristic_dealer_long_call_short_put':initial.get('dealer_model');
    if(initial.has('expiration')){$('dte-scope').value='exact';$('dte-expiry').value=initial.get('expiration')}
    else if(initial.has('min_dte')||initial.has('max_dte')){$('dte-scope').value='custom';$('dte-min').value=initial.get('min_dte')||'';$('dte-max').value=initial.get('max_dte')||''}
    else if(initial.has('dte_bucket')&&Array.from($('dte-scope').options).some(o=>o.value===initial.get('dte_bucket')))$('dte-scope').value=initial.get('dte_bucket');
    clearInactiveDteInputs();updateDteControls();
    $('dealer').addEventListener('change',renderDealerModelGuide);
    $('dte-scope').addEventListener('change',()=>{clearInactiveDteInputs();updateDteControls();if(!['exact','custom'].includes($('dte-scope').value))load()});
    renderDealerModelGuide();
    if(initial.get('symbol'))load();
  }

  function bootMonitor(){
    const contextButton=$('monitor-context-load');
    if(contextButton){
      const symbol=(initial.get('symbol')||'SPX').toUpperCase(),source=initial.get('source')||'cboe',dealer=initial.get('dealer_model')||'heuristic_dealer_long_call_short_put';
      contextButton.textContent=symbol==='SPX'?`載入 ${symbol} · ${source} 期權脈絡`:`期權脈絡僅支援 SPX（目前 ${symbol}）`;
      contextButton.title=`可選期權脈絡：${symbol} / ${source} / ${dealer}`;
    }
    loadMechanicalFlow();
    loadMacroLiquidity();
    contextButton?.addEventListener('click',loadMonitorOptionContext);
  }

  let monitorContextRequest=0;
  async function loadMonitorOptionContext(){
    const requestId=++monitorContextRequest,symbol=(initial.get('symbol')||'SPX').toUpperCase(),source=initial.get('source')||'cboe',dealer=initial.get('dealer_model')||'heuristic_dealer_long_call_short_put',host=$('monitor-option-context'),button=$('monitor-context-load');
    if(!host)return;
    if(button)button.disabled=true;
    host.innerHTML='<div class="empty">正在載入可選期權脈絡…</div>';
    try{
      if(symbol!=='SPX')throw new Error(`期權脈絡目前僅支援 SPX；${symbol} 不會套入 SPX 機械情境。`);
      const response=await fetch(`/api/options/intelligence?${new URLSearchParams({symbol,source,dealer_model:dealer})}`),payload=await response.json();
      if(!response.ok)throw new Error(payload.error||response.statusText);
      if(String(payload.symbol||symbol).toUpperCase()!=='SPX')throw new Error('期權脈絡回傳非 SPX，已拒絕套入 SPX 機械情境。');
      if(requestId!==monitorContextRequest)return;
      DATA=payload;
      const provenance=payload.provenance||{},quality=payload.data_quality||{},freshness=quality.as_of||payload.as_of||provenance.source_timestamp||provenance.as_of||'—',provenanceSource=provenance.source||provenance.provider||source;
      host.innerHTML=`<div class="leverage-source-note"><strong>期權脈絡已接入</strong> · ${esc(payload.symbol||symbol)} · ${esc(provenanceSource)} · ${esc(dealer)} · ${esc(quality.status||'AVAILABLE')} · ${esc(freshness)}<br>Dealer Gamma 與 GEX 僅作可選背景，資金與宏觀主流程仍可獨立運作。</div>`;
      renderLeverageRoot();
      renderMacroRoot();
    }catch(error){
      if(requestId!==monitorContextRequest)return;
      DATA=null;
      host.innerHTML=`<div class="empty">期權脈絡不可用：${esc(error.message)}。資金與宏觀資料仍可獨立閱讀。</div>`;
      renderLeverageRoot();
      renderMacroRoot();
    }finally{if(requestId===monitorContextRequest&&button)button.disabled=false}
  }
  window.loadMonitorOptionContext=loadMonitorOptionContext;

  if(APP_MODE==='options')bootOptions();
  else if(APP_MODE==='monitor')bootMonitor();
  else {
    const legacyLoad=$('load');
    if(legacyLoad)legacyLoad.onclick=load;
    const retiredSource=['demo','ibkr'].includes(initial.get('source'));
    if(initial.get('symbol'))$('symbol').value=initial.get('symbol');
    if(initial.get('source')&&!retiredSource&&$('source')?.querySelector(`option[value="${CSS.escape(initial.get('source'))}"]`))$('source').value=initial.get('source');
    else if(retiredSource&&$('source'))$('source').value='cboe';
    if(initial.get('dealer_model'))$('dealer').value=initial.get('dealer_model')==='heuristic_dealer_short_options'?'heuristic_dealer_long_call_short_put':initial.get('dealer_model');
    if(initial.has('expiration')){$('dte-scope').value='exact';$('dte-expiry').value=initial.get('expiration')}
    else if(initial.has('min_dte')||initial.has('max_dte')){$('dte-scope').value='custom';$('dte-min').value=initial.get('min_dte')||'';$('dte-max').value=initial.get('max_dte')||''}
    else if(initial.has('dte_bucket')&&Array.from($('dte-scope').options).some(o=>o.value===initial.get('dte_bucket')))$('dte-scope').value=initial.get('dte_bucket');
    clearInactiveDteInputs();updateDteControls();
    $('dealer').addEventListener('change',renderDealerModelGuide);
    $('dte-scope').addEventListener('change',()=>{clearInactiveDteInputs();updateDteControls();if(!['exact','custom'].includes($('dte-scope').value))load()});
    renderDealerModelGuide();
    loadMacroSections();
    if(initial.get('symbol'))load();
  }
})();
