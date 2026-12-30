// User-facing CLI. Rust owns analytics and records; TypeScript owns file and terminal I/O.
const fs:typeof import('node:fs')=require('node:fs');
const path:typeof import('node:path')=require('node:path');
const {spawnSync}:typeof import('node:child_process')=require('node:child_process');
const files:import('./monitor_files.cjs').FileHelpers=require('./monitor_files.cts');
const {flow}:import('./monitor_flow.cjs').FlowHelpers=require('./monitor_flow.cts');
const project=path.resolve(__dirname,'..');
type Query=Record<string,string>;
type Report=Record<string,unknown>;
const usage=`node scripts/monitor.cts [input.json] [--export-dir DIR]
  --csv FILE [--dealer-model MODEL] [--export-dir DIR]
  --live SYMBOL [--source SOURCE] [--trade-provider thetadata] [--cross-check] [--with-flow] [--snapshot]
  --scan WATCHLIST|SYM,SYM [--source SOURCE]
  --flow BTC|ETH [--count N]
  --diff SYMBOL | --similar SYMBOL [--top N]
  --positioning MARKET [--symbol SYMBOL] [--input CSV] [--market-cap USD] [--no-fetch]
  --calibrate JSON|JSONL
  --record-forecast REPORT [--out FORECAST]
  --settle-forecast FORECAST --actual-close N --post-high N --post-low N [--out JSONL]
  離線比對 --peer FILE    時點觀察紀錄 --episode-store FILE
  分析參數 --playbook NAME --capital N [--underlying-units N] [--contracts N] [--target-dte N]`;

function native(root:string,mode:string,body:unknown):string {
  const exe=process.env.MONITOR_BIN || path.join(project,'rust/monitor/target/release/macro-monitor');
  const run=spawnSync(exe,[mode],{input:JSON.stringify(body),encoding:'utf8',maxBuffer:128*1024*1024,
    env:{...process.env,MONITOR_ROOT:root}});
  if(run.error) throw Error((run.error as NodeJS.ErrnoException).code==='ENOENT'?'Build macro-monitor with npm run build:native or set MONITOR_BIN':run.error.message);
  if(run.status!==0) throw Error(run.stderr.trim() || 'macro-monitor '+mode+' failed');
  return run.stdout;
}
function bundle(root:string,dir:string,report:Report){
  const stem=String(report.symbol??'options')+'-'+String(report.timestamp??'snapshot').slice(0,10);
  if(stem.includes('/')||stem.includes('\\')||stem.includes('\0')) throw Error('Invalid report export name');
  const paths={json:path.join(dir,stem+'.json'),csv:path.join(dir,stem+'-levels.csv'),html:path.join(dir,stem+'.html')};
  // Generate all formats before replacing any existing export.
  const contents={json:JSON.stringify(report,null,2),csv:native(root,'export',{report,format:'csv'}),html:native(root,'export',{report,format:'html'})};
  fs.mkdirSync(dir,{recursive:true});
  for(const key of ['json','csv','html'] as const)files.atomic(paths[key],contents[key]);
  console.error('匯出完成: '+JSON.stringify(paths));
}
const namedModes=new Set(['--csv','--live','--flow','--scan','--diff','--similar','--positioning','--calibrate','--record-forecast','--settle-forecast']);
const optionNames:Record<string,string>={
  '--episode-store':'episode_store','--peer':'peer','--source':'source','--dealer-model':'dealer_model','--trade-provider':'trade_provider','--playbook':'playbook',
  '--capital':'capital','--underlying-units':'underlying_units','--contracts':'quantity','--target-dte':'target_dte',
  '--count':'count','--top':'top','--symbol':'symbol','--input':'input','--market-cap':'market_cap','--out':'out',
  '--actual-close':'actual_close','--post-high':'post_high','--post-low':'post_low','--export-dir':'export_dir',
  '--expiration':'expiration','--exact-expiry':'exact_expiry','--dte':'dte','--dte-bucket':'dte_bucket','--min-dte':'min_dte','--max-dte':'max_dte'
};
const switches:Record<string,string>={'--snapshot':'snapshot','--with-flow':'with_flow','--cross-check':'cross_check','--no-fetch':'no_fetch'};
function parse(args:string[]){
  const tokens=[...args];
  const mode=namedModes.has(tokens[0])?tokens.shift()!:'file';
  const input=tokens[0]&&!tokens[0].startsWith('--')?tokens.shift():undefined;
  if(mode!=='file'&&!input)throw Error('Missing argument for '+mode);
  const flags:Query={};
  while(tokens.length){
    const token=tokens.shift()!;
    const key=Object.hasOwn(optionNames,token)?optionNames[token]:undefined;
    if(key){
      const value=tokens.shift();
      if(!value || value.startsWith('--'))throw Error(token+' 缺少值');
      flags[key]=value;
    }else if(Object.hasOwn(switches,token))flags[switches[token]]='1';
    else throw Error('Unknown argument '+token);
  }
  if(flags.playbook&&!flags.capital)throw Error('--playbook 必須同時提供 --capital');
  return {mode,input,flags};
}
async function main(args:string[],root=path.resolve(process.env.MONITOR_ROOT||project)){
  if(args.length===1&&['--help','-h'].includes(args[0]))return usage;
  const {mode,input,flags}=parse(args);
  const pick=(names:string[])=>Object.fromEntries(names.filter(k=>flags[k]!==undefined).map(k=>[k,flags[k]]));
  const query=pick(['source','dealer_model','trade_provider','playbook','capital','underlying_units','quantity','target_dte',
    'cross_check','expiration','exact_expiry','dte','dte_bucket','min_dte','max_dte']);
  const invoke=(op:string,body:unknown)=>{
    const report=JSON.parse(native(root,op,body));
    if(report===null)throw Error('No report available for '+op);
    return report;
  };
  if(flags.peer && mode!=='file' && mode!=='--csv')throw Error('--peer needs a local chain');
  if(flags.episode_store && !['file','--csv','--live'].includes(mode))throw Error('--episode-store needs a single chain');
  if(flags.no_fetch && mode!=='--positioning'){
    if(!['--live','--scan'].includes(mode)|| (query.source??'cboe').toLowerCase()!=='cboe' || flags.with_flow)
      throw Error('--no-fetch requires positioning or a local Cboe chain');
    query.source='cboe';
    query.fetch='false';
  }
  const archive=flags.episode_store?{episode_store:flags.episode_store}:{};
  const offline={...archive,...(flags.peer?{peer:files.jsonFile(flags.peer)}:{})};
  const snapshot=(symbol:string,extra:Query={})=>invoke('snapshot',{...archive,query:{...query,...extra,symbol}});
  const records=(extra:Query={})=>invoke('records',{operation:mode.slice(2),query:extra});
  const tradeFlow=(currency:string)=>flow(currency,Number(flags.count??1000),files.jsonFile(path.join(root,'config/flow_params.json')));
  let report;
  switch(mode){
    case '--positioning': return records({...pick(['symbol','input','market_cap']),market:input!,...(flags.no_fetch?{fetch:'false'}:{})});
    case '--diff':case '--similar': return records({...pick(['top']),symbol:input!.toUpperCase()});
    case '--calibrate':case '--record-forecast':case '--settle-forecast':
      return records({...pick(['out','actual_close','post_high','post_low']),input:input!});
    case '--scan': return files.scan(root,files.tickers(root,input!),(s:string)=>snapshot(s,{source:query.source||'cboe'}));
    case '--flow': return tradeFlow(input!);
    case '--live':{
      if(flags.with_flow && (query.source?query.source.toLowerCase()!=='deribit':!['BTC','ETH'].includes(input!.toUpperCase())))
        throw Error('--with-flow 目前只支援 --source deribit');
      report=snapshot(input!);
      if(flags.with_flow)report.flow=await tradeFlow(input!);
      if(flags.snapshot)console.error('快照已存到: '+files.snapshot(root,report));
      break;
    }
    case '--csv': report=invoke('analyze',{...offline,raw:files.csv(input!),query:{...query,source:'local_csv'}});break;
    default:{
      const raw=files.jsonFile(input??path.join(root,'examples/scene_normal.json'));
      report=invoke('analyze',{...offline,raw,query});break;
    }
  }
  if(flags.export_dir)bundle(root,flags.export_dir,report);
  return report;
}
module.exports={main,parse};
if(require.main===module)main(process.argv.slice(2))
  .then(result=>console.log(typeof result==='string'?result:JSON.stringify(result,null,2)))
  .catch(error=>{console.error(error instanceof Error?error.message:'Unable to run monitor');process.exitCode=1;});
