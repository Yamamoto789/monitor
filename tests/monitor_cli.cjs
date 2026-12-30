const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {spawnSync} = require('node:child_process');
const {csvRows,csv,tickers,scan} = require('../scripts/monitor_files.cts');
const {flow} = require('../scripts/monitor_flow.cts');
const cli = path.resolve(__dirname,'../scripts/monitor.cts');
function temp(t){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'macro-cli-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  return dir;
}
function adapter(t){
  const root=temp(t), exe=path.join(root,'synthetic-host');
  fs.writeFileSync(exe, '#!'+process.execPath+'\n'+`const fs=require('node:fs');
const mode=process.argv[2], req=JSON.parse(fs.readFileSync(0,'utf8'));
if(mode==='export')process.stdout.write(req.format==='csv'?'price\\n100\\n':'<html></html>');
else if(mode==='records')console.log(JSON.stringify(req));
else console.log(JSON.stringify({symbol:req.query.symbol??req.raw.symbol,timestamp:'2026-07-01T00:00:00Z',
  underlying_price:100,summary:{tail_risk:'normal',market_expectation:'flat',skew_direction:'neutral',volatility_regime:'normal'},
  signals:[],req}));`, {mode:0o700});
  const run=(...args)=>spawnSync(process.execPath,[cli,...args],{cwd:root,encoding:'utf8',env:{...process.env,MONITOR_ROOT:root,MONITOR_BIN:exe}});
  return {root,run};
}
test('CSV honours quoting, common identity, optional greeks and UTF-8 BOM',t=>{
  assert.deepEqual(csvRows('a,b\r\n"x\n""y",z\r\n'),[['a','b'],['x\n"y','z']]);
  const file=path.join(temp(t),'chain.csv');
  const header='symbol,market,underlying_price,timestamp,expiration,strike,type,bid,ask,iv,volume,open_interest,dealer_sign';
  const row='TEST,US_EQUITY,100,2026-07-01T00:00:00Z,2026-07-31,99,Put,1,2,.3,5,6,-1';
  fs.writeFileSync(file,'\uFEFF'+header+'\r\n'+row+'\r\n');
  const raw=csv(file);
  assert.deepEqual(raw.options[0],{expiration:'2026-07-31',strike:99,type:'put',bid:1,ask:2,iv:.3,
    volume:5,open_interest:6,greeks:{delta:null},dealer_sign:-1});
  fs.appendFileSync(file,row.replace('TEST','OTHER'));
  assert.throws(()=>csv(file),/must share/);
});
test('scan reads a watchlist, ranks successful reports, and writes isolated snapshot folders',t=>{
  const root=temp(t);
  fs.mkdirSync(path.join(root,'config/watchlists'),{recursive:true});
  fs.writeFileSync(path.join(root,'config/watchlists/list.json'),JSON.stringify({tickers:['LOW','HIGH','../invalid']}));
  const list=tickers(root,'list');
  assert.deepEqual(tickers(root,' x, y ,, '),['X','Y']);
  const report=symbol=>({symbol,underlying_price:100,signals:[],summary:{market_expectation:'flat',
    tail_risk:symbol==='HIGH'?'high':'normal',skew_direction:'neutral',volatility_regime:'normal'}});
  const output=scan(root,list,report);
  assert.ok(output.indexOf('HIGH')<output.indexOf('LOW'));
  scan(root,list,report);
  const runs=fs.readdirSync(path.join(root,'snapshots'));
  assert.equal(runs.length,2);
  const data=JSON.parse(fs.readFileSync(path.join(root,'snapshots',runs[0],'_scan_summary.json')));
  assert.deepEqual(data.ranked.map(r=>r.symbol),['HIGH','LOW']);
  assert.equal(data.failed[0].symbol,'../invalid');
});
test('CLI dispatches live, writes complete snapshots and exports, validates options',t=>{
  const {root,run}=adapter(t);
  const result=run('--live','TEST','--source','ibkr','--snapshot','--export-dir','output','--cross-check',
    '--trade-provider','thetadata','--dealer-model','unsigned_absolute_gamma','--playbook','long_call','--capital','1000','--contracts','2');
  assert.equal(result.status,0,result.stderr);
  const {req}=JSON.parse(result.stdout);
  assert.deepEqual(req.query,{source:'ibkr',dealer_model:'unsigned_absolute_gamma',trade_provider:'thetadata',
    playbook:'long_call',capital:'1000',quantity:'2',cross_check:'1',symbol:'TEST'});
  assert.equal(fs.readFileSync(path.join(root,'output/TEST-2026-07-01-levels.csv'),'utf8'),'price\n100\n');
  assert.ok(fs.existsSync(path.join(root,'snapshots',fs.readdirSync(path.join(root,'snapshots'))[0],'TEST.json')));
  assert.notEqual(run('--live','TEST','--with-flow').status,0);
  assert.notEqual(run('--csv','fixture','--playbook','long_call').status,0);
  assert.notEqual(run('--similar','TEST','--top').status,0);
  const records=run('--positioning','KR_EQUITY','--market-cap','100','--input','in.csv','--no-fetch');
  assert.deepEqual(JSON.parse(records.stdout),{operation:'positioning',query:{market_cap:'100',input:'in.csv',market:'KR_EQUITY',fetch:'false'}});
});
test('Deribit flow uses one public bounded request, taker side, vwap and block attribution',async()=>{
  const config={top_contracts:10,deep_otm_moneyness:.2};
  const report=await flow('btc',9999,config,async(url,opts)=>{
    assert.equal(url.searchParams.get('count'),'1000');
    assert.equal(url.searchParams.get('currency'),'BTC');
    assert.equal(opts.redirect,'error');
    return Response.json({result:{trades:[
      {instrument_name:'BTC-31JUL26-70-P',amount:2,direction:'buy',iv:30,index_price:100,block_trade_id:'x',timestamp:1000},
      {instrument_name:'BTC-31JUL26-70-P',amount:1,direction:'sell',iv:60,index_price:100,timestamp:2000},
      {instrument_name:'BAD',amount:5,direction:'buy'}]}});
  });
  assert.equal(report.trade_count,2);
  assert.equal(report.tail_flow.left_tail_deep_otm_put.net,1);
  assert.equal(report.top_net_buys[0].vwap_iv,.4);
  assert.equal(report.totals.block_volume,2);
  assert.match(report.description,/遠虛值 Put/);
});
