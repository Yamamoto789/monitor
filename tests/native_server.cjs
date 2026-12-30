// Exercise an installed release with no source checkout, Python, curl or provider credentials.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {tmpdir} = require('node:os');
const {resolve,join} = require('node:path');
const {execFileSync, spawn} = require('node:child_process');
const {once} = require('node:events');
const {createInterface} = require('node:readline');
const {routes, assets} = require('./fixtures/http-contract.json');
const calendar = require('../config/market_holidays.json').US_EQUITY;
const binary = resolve(process.argv[2] || 'rust/monitor/target/release/macro-monitor');
const iso = date => date.toISOString().slice(0,10);
const ny = (instant,format) => new Intl.DateTimeFormat('en-US',{...format,timeZone:'America/New_York'}).format(instant);
function completed(at) {
  const date = new Date(ny(at,{year:'numeric',month:'2-digit',day:'2-digit'})+' UTC');
  const clock = ny(at,{hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  if (clock < (calendar.early_close[iso(date)] || '16:00')) date.setUTCDate(date.getUTCDate()-1);
  while ([0,6].includes(date.getUTCDay()) || calendar.closed.includes(iso(date))) date.setUTCDate(date.getUTCDate()-1);
  return iso(date);
}
test('standalone release without provider executables', {timeout:45000}, async t=>{
  const cwd = fs.mkdtempSync(join(tmpdir(),'native-monitor-'));
  t.after(()=>fs.rmSync(cwd,{recursive:true,force:true}));
  for (const dir of ['config','examples','docs','viz'])
    fs.cpSync(resolve(dir),join(cwd,dir),{recursive:true,filter:p=>!/(market\.json|series\.json|\.zip)$/.test(p)});
  const env = {PATH:join(cwd,'empty'),MONITOR_ROOT:cwd};
  const cli=(args,input)=>JSON.parse(execFileSync(binary,args,{cwd,env,input:JSON.stringify(input),maxBuffer:16*1024*1024}));
  assert.deepEqual(Object.fromEntries(cli(['routes'])),routes);
  const report=cli(['analyze'],{raw:require('../examples/scene_dte.json')});
  assert.equal(cli(['decay'],{report}).scenarios.length,3);
  const raw=require('../examples/scene_dte.json');
  const leg=raw.options.find(o=>o.expiration>'2026-07-10');
  const trade={...leg,timestamp:'2026-07-10T14:59:58Z',price:leg.ask,size:3,trade_id:'a',exchange:'SIM'};
  const episode_store=join(cwd,'episodes.json');
  const req={raw:{...raw,trades:[trade],pit_mode:'STRICT_RESEARCH_PIT'},episode_store,
    query:{trade_provider:'thetadata',playbook:'long_call',capital:'50000'}};
  const advanced=cli(['analyze'],req);
  assert.equal(advanced.strategy_plan.status,'ready');
  const intel=advanced.options_intelligence;
  assert.equal(intel.premium_flow.classifier_side.session.ncp_usd,360);
  assert.equal(intel.forward_options.episode_store.status,'CAPTURED');
  assert.equal(cli(['analyze'],req).options_intelligence.forward_options.episode_store.record_id,
    intel.forward_options.episode_store.record_id);
  assert.equal(JSON.parse(fs.readFileSync(episode_store)).records.length,1);
  const pit={path:episode_store,kind:'episode',operation:'query',instrument_id:'US_EQUITY:TEST'};
  assert.deepEqual(cli(['pit'],{...pit,cutoff:'2026-07-10T14:59:59Z'}),[]);
  assert.equal(cli(['pit'],{...pit,cutoff:raw.timestamp}).length,1);
  const combined=cli(['combine'],{timestamp:raw.timestamp,mechanical:{cta_score:55}});
  assert.equal(combined.cta_score,55);
  assert.equal(combined.macro_stress,null);
  const chain={...raw,symbol:'BTC',market:'CRYPTO',source:'deribit'};
  const checked=cli(['analyze'],{raw:chain,peer:{...chain,source:'okx'}});
  assert.equal(checked.cross_check.consistency,'ok');
  assert.equal(checked.cross_check.avg_abs_iv_diff,0);
  const macro=cli(['backtest'],{operation:'macro_snapshots',price_bars:[{date:'2026-01-02',close:100}],series:{}});
  assert.equal(macro[0].spot,100);
  const server=spawn(binary,['serve','--host','127.0.0.1','--port','0'],{cwd,env,stdio:['ignore','ignore','pipe']});
  const closed=once(server,'close');
  const lines=createInterface({input:server.stderr});
  try {
    const [first]=await Promise.race([once(lines,'line',{signal:AbortSignal.timeout(10000)}),
      closed.then(()=>{throw Error('Server did not start')})]);
    assert.match(first,/^Monitor http:\/\/127\.0\.0\.1:\d+\/monitor$/);
    const origin=first.split(' ')[1].replace('/monitor','');
    const tested=new Set();
    async function get(path,status=200,body,headers={}) {
      const res=await fetch(origin+path,{method:body===undefined?'GET':'POST',body,headers,signal:AbortSignal.timeout(8000)});
      const type=res.headers.get('content-type') || '';
      const data=await res.text();
      assert.equal(res.status,status,path+' '+data.slice(0,150));
      assert.equal(res.headers.get('x-monitor-engine'),status===501?'unsupported':'rust');
      if(/^\/api\/options\/spx-(csv|test)/.test(path)) assert.equal(res.headers.get('cache-control'),'no-store');
      if(status===200 && body===undefined) tested.add(path.split('?')[0]);
      if(path.endsWith('.js')) assert.match(type,/javascript/);
      return type.includes('application/json') ? JSON.parse(data) : data;
    }
    const health=await get('/health');
    assert.equal(health.compatibility_enabled,false);
    assert.equal(health.engine,'rust');
    const page=await get('/monitor');
    for(const token of ['data-app="monitor"','type="module" src="/viz/app_boot.js"','/spx-test','127.0.0.1:8787/options'])
      assert.ok(page.includes(token),token);
    assert.match(await get('/lab/research.html'),/研究中心/);
    assert.match(await get('/lab/index.html'),/connections.js/);
    for(const file of ['journal.js','research.js','connections.js','research.css','connections.css'])
      assert.equal(await get('/lab/'+file),fs.readFileSync('docs/'+file,'utf8'));
    assert.deepEqual(await get('/lab/calendar.json'),calendar);
    for(const path of ['/lab/runtime/research.html','/lab/records/status.json','/lab/history.cts','/lab/market.json'])
      await get(path,404);
    for(const [path,file] of Object.entries(assets)) assert.equal(await get(path),fs.readFileSync(file,'utf8'));
    for(const [path,required] of Object.entries(routes)) if(required) await get(path,400);
    for(const path of ['/config/server_params.json','/runtime/private','/viz/../server.py','/options','/api/options/spx-test'])
      await get(path,404);
    await get('/api/options/diff?symbol=..%2FX',400);
    for(const bad of ['nan','inf','-1','101']) await get('/api/options/macro-liquidity?fetch=0&mechanical_score='+bad,400);
    assert.equal((await get('/api/options/macro-liquidity?fetch=0&mechanical_score=23')).score,null);
    for(const path in routes) {
      if(path.startsWith('/api/market-structure/')) await get(path+'?fetch=false');
      if(path.startsWith('/api/v1/leverage/')) await get(path+'?as_of=2025-08-01T21:00:00Z&underlying=SPX');
    }
    await get('/api/market-structure/channel/us_margin?fetch=0');
    await get('/api/market-structure/channel/unknown?fetch=0',400);
    for(const market of ['US_EQUITY','KR_EQUITY']) await get('/api/options/positioning?market='+market+'&fetch=no');
    await get('/api/options/leverage-series?market=OTHER');
    await get('/api/options/mechanical-flow?symbol=XYZ');
    for(const name of ['occ','spx-estimate']) await get('/api/options/'+name+'?symbol=XYZ',400);
    const demo='?symbol=SPX-DEMO&source=demo';
    for(const name of ['levels','market-history','calibration','fingerprint','diff','similar','forecast','dte-scenarios'])
      await get('/api/options/'+name+demo);
    for(const path in routes) if(path.startsWith('/api/v1/options')||path.endsWith('/forward-options')) await get(path+demo);
    const intel='/api/options/intelligence';
    await get(intel+demo+'&dte=0',400);
    await get('/api/options/dte-scenarios'+demo+'&hours=1,nan',400);
    assert.equal((await get('/api/options/export'+demo)).symbol,'SPX-DEMO');
    assert.match(await get('/api/options/export'+demo+'&format=html'),/<!doctype html>/i);
    assert.match(await get('/api/options/export'+demo+'&format=csv'),/price/);
    await get('/api/options/export'+demo+'&format=raw',400);
    const headers={Origin:origin,'Content-Type':'text/csv'};
    const csv='/api/options/spx-csv';
    await get(csv,403,'bad',{...headers,Origin:'https://foreign.invalid'});
    await get(csv,415,'bad',{...headers,'Content-Type':'text/plain'});
    await get(csv,413,'',headers);
    await get(csv,400,'bad',headers);
    await get('/api/options/spx-test',400,'bad',{...headers,'X-Monitor-Test':'SPX'});
    const queries=await Promise.all(Array.from({length:24},()=>get(intel+demo)));
    for(const v of queries) assert.equal(v.symbol,'SPX-DEMO');
    assert.equal(fs.existsSync(join(cwd,'runtime')),false);
    const now=new Date(Date.now()-2000),expiry=new Date(+now+15*86400000);
    const stamp=ny(now,{month:'long',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit',timeZoneName:'short'}).replace(' at ', ', ');
    const short=iso(expiry).slice(2).replaceAll('-','');
    const data={symbol:'SPX',current_price:6000,open:5990,low:5920,high:6100,close:6000,prev_day_close:5980,options:[]};
    const side='Last Sale,Net,Bid,Ask,Volume,IV,Delta,Gamma,Open Interest';
    const rows=['Standard & Poors 500 Index,Last: 6002','"Date: '+stamp+'"','Expiration Date,Calls,'+side+',Strike,Puts,'+side];
    for(let k=5900;k<=6100;k+=10){
      const id=right=>'SPXW'+short+right+String(k*1000).padStart(8,'0');
      for(const right of ['C','P']) data.options.push({option:id(right),volume:300,open_interest:500,bid:49,ask:51,iv:.21});
      const quote=[49,0,49,51,300,'21%',0,0];
      rows.push([expiry.toUTCString().slice(5,16).replace(/(\d+) (\w+)/,'$2 $1'),id('C'),...quote,500,k,id('P'),...quote,430].join(','));
    }
    const file=join(cwd,'runtime/cboe/SPX.json'),url=intel+'?symbol=SPX&source=cboe&fetch=0';
    fs.mkdirSync(join(cwd,'runtime/cboe'),{recursive:true});
    const write=()=>{fs.writeFileSync(file+'.tmp',JSON.stringify({timestamp:now.toISOString(),data}));fs.renameSync(file+'.tmp',file)};
    write();
    await get(url+'&trade_provider=thetadata',400);
    await get(url+'&cross_check=1',400);
    await get(url+'&playbook=long_call',400);
    await get(intel+'?symbol=9988.HK&source=ibkr',400);
    await get(intel+'?symbol=SPX&source=futu',400);
    const planned=await get(url+'&playbook=long_call&capital=50000');
    assert.equal(planned.strategy_plan.playbook,'long_call');
    const snapshot=await get(url);
    assert.equal(snapshot.strategy_plan,undefined);
    assert.equal(snapshot.underlying_price,6000);
    assert.equal(snapshot.options_intelligence.shared_snapshot.contracts.length,42);
    assert.equal((await get(url.replace('intelligence','dte-scenarios')+'&hours=1,24')).scenarios.length,2);
    data.current_price=6001; write();
    assert.equal((await get(url)).underlying_price,6001);
    const body=rows.join('\n')+'\n';
    fs.writeFileSync(file.replace('.json','.csv'),body);
    await get(url,400);
    fs.unlinkSync(file);
    const imported=await get(url);
    assert.equal(imported.underlying_price,6002);
    assert.equal(imported.provenance.source_metadata.timestamp_kind,'export_header');
    assert.equal(imported.provenance.source_metadata.analysis_price.intraday_eligible,false);
    const upload=await get(csv,200,body,headers);
    assert.equal(upload.exposure.gex_scenario_curve.length,7);
    for(const key in upload.exposure) assert.deepEqual(upload.exposure[key],imported.exposure[key],key);
    assert.equal(fs.existsSync(join(cwd,'snapshots')),false);
    const day=completed(now);
    const archive=join(cwd,'runtime/validation/occ_oi');
    fs.mkdirSync(archive,{recursive:true});
    const oi={symbol:'SPX',source:'OCC Series Search',excluded_expirations_through:day,series:['SPX','SPXW'].map(root=>({
      root,expiration:iso(expiry),strike:6000,rights:'CP',call_oi:500,put_oi:430}))};
    fs.writeFileSync(join(archive,day+'.json'),JSON.stringify({records:[{entity:'SPX',dataset:'occ_oi',
      observation_date:day,fetched_at:now.toISOString(),revision:1,data:oi}]}));
    assert.ok((await get('/api/options/occ')).oi.archived);
    assert.equal((await get('/api/options/spx-estimate')).kind,'OI_ONLY');
    const previous={cta:{status:'AVAILABLE'},as_of:day,current_mechanical_state:{score:61}};
    const saved=join(cwd,'runtime/mechanical_flow_last_success.json');
    fs.writeFileSync(saved,JSON.stringify(previous));
    const stale=await get('/api/options/mechanical-flow?symbol=SPX');
    assert.equal(stale.stale_fallback,true);
    assert.equal(stale.current_mechanical_state.score,null);
    assert.deepEqual(JSON.parse(fs.readFileSync(saved)),previous);
    assert.equal((await get('/api/v1/momentum')).status,'UNAVAILABLE');
    for(const name of ['events','leadership','sectors']) await get('/api/v1/momentum/'+name);
    await get('/api/v1/market-structure/evidence'+demo);
    assert.deepEqual(Object.keys(routes).filter(p=>!tested.has(p)),[]);
    t.diagnostic(Object.keys(routes).length+' GET endpoints, '+Object.keys(assets).length+' assets and guarded POSTs passed');
  } finally {
    lines.close();
    server.kill();
    await closed;
  }
});
